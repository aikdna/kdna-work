//! A local, offline speech-to-text engine with multilingual Whisper model registry.
//!
//! This crate deliberately has no Tauri, UI, clipboard, or global-shortcut dependency. Hosts
//! own their own UX and permission flows; they use [`Dictation`] for microphone capture,
//! model provisioning, language selection, and final transcription.

use std::{
    fs,
    io::{Read, Write},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        mpsc::{self, Receiver, Sender},
        Arc, Mutex,
    },
    thread,
};

use cpal::{
    traits::{DeviceTrait, HostTrait, StreamTrait},
    SampleFormat, Stream, StreamConfig,
};
use serde::Serialize;
use sha2::{Digest, Sha256};
use whisper_rs::{FullParams, SamplingStrategy, WhisperContext, WhisperContextParameters};

/// Static metadata for one supported local Whisper GGML model artifact.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct WhisperModelSpec {
    pub id: &'static str,
    pub file_name: &'static str,
    pub display_name: &'static str,
    pub url: &'static str,
    pub bytes: u64,
    pub sha256: &'static str,
    pub multilingual: bool,
}

/// Runtime availability snapshot for one model in [`WHISPER_MODELS`].
#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct WhisperModelStatus {
    pub id: &'static str,
    pub file_name: &'static str,
    pub display_name: &'static str,
    pub bytes: u64,
    pub multilingual: bool,
    pub installed: bool,
    pub verified: bool,
    pub active: bool,
}

/// Multilingual Whisper Base model — default local speech recognition model (~141 MiB).
pub const MODEL_BASE_MULTILINGUAL: WhisperModelSpec = WhisperModelSpec {
    id: "ggml-base.bin",
    file_name: "ggml-base.bin",
    display_name: "Whisper Base Multilingual (local)",
    url: "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.bin",
    bytes: 147_951_465,
    sha256: "60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe",
    multilingual: true,
};

/// Multilingual Whisper Small model — higher multilingual accuracy (~465 MiB).
pub const MODEL_SMALL_MULTILINGUAL: WhisperModelSpec = WhisperModelSpec {
    id: "ggml-small.bin",
    file_name: "ggml-small.bin",
    display_name: "Whisper Small Multilingual (local)",
    url: "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.bin",
    bytes: 487_601_967,
    sha256: "1be3a9b2063867b937e64e2ec7483364a79917e157fa98c5d94b5c1fffea987b",
    multilingual: true,
};

/// Multilingual Whisper Large Turbo model — upstream whisper.cpp artifact name (~1.51 GiB).
pub const MODEL_LARGE_TURBO_MULTILINGUAL: WhisperModelSpec = WhisperModelSpec {
    id: "ggml-large-v3-turbo.bin",
    file_name: "ggml-large-v3-turbo.bin",
    display_name: "Whisper Large Turbo Multilingual (local)",
    url: "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin",
    bytes: 1_624_555_275,
    sha256: "1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69",
    multilingual: true,
};

/// Legacy English-only Whisper Base model, kept as an explicit option and preserved if already installed.
pub const MODEL_BASE_EN: WhisperModelSpec = WhisperModelSpec {
    id: "ggml-base.en.bin",
    file_name: "ggml-base.en.bin",
    display_name: "Whisper Base English (local)",
    url: "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin",
    bytes: 147_964_211,
    sha256: "a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002",
    multilingual: false,
};

/// Ordered catalog of supported offline Whisper models.
pub const WHISPER_MODELS: &[WhisperModelSpec] = &[
    MODEL_BASE_MULTILINGUAL,
    MODEL_SMALL_MULTILINGUAL,
    MODEL_LARGE_TURBO_MULTILINGUAL,
    MODEL_BASE_EN,
];

/// Default multilingual model constants (replaces legacy English-only default).
pub const DEFAULT_MODEL_FILE: &str = MODEL_BASE_MULTILINGUAL.file_name;
pub const DEFAULT_MODEL_URL: &str = MODEL_BASE_MULTILINGUAL.url;
pub const DEFAULT_MODEL_BYTES: u64 = MODEL_BASE_MULTILINGUAL.bytes;
pub const DEFAULT_MODEL_SHA256: &str = MODEL_BASE_MULTILINGUAL.sha256;
pub const DEFAULT_LANGUAGE: &str = "auto";

const WHISPER_SAMPLE_RATE: u32 = 16_000;
const PREFS_FILE_NAME: &str = "stt-prefs.txt";

/// Resolve a model specification by filename or short alias (e.g. `ggml-large-v3-turbo`).
pub fn find_model(id_or_alias: &str) -> Option<&'static WhisperModelSpec> {
    let trimmed = id_or_alias.trim();
    if trimmed.is_empty() {
        return None;
    }
    let low = trimmed.to_ascii_lowercase();
    for spec in WHISPER_MODELS {
        if spec.id.eq_ignore_ascii_case(&low) || spec.file_name.eq_ignore_ascii_case(&low) {
            return Some(spec);
        }
        let stem = spec.file_name.trim_end_matches(".bin");
        if stem.eq_ignore_ascii_case(&low) {
            return Some(spec);
        }
        let short = stem.trim_start_matches("ggml-");
        if short.eq_ignore_ascii_case(&low) {
            return Some(spec);
        }
    }
    None
}

/// Normalize and validate a Whisper decoding language (`"auto"`, `"zh"`, `"en"`, or ISO 639-1).
pub fn normalize_language(raw: &str) -> Result<String, String> {
    let low = raw.trim().to_ascii_lowercase();
    if low.is_empty() || low == "auto" {
        return Ok("auto".to_owned());
    }
    if low == "zh" || low.starts_with("zh-") || low.starts_with("zh_") || low == "chinese" {
        return Ok("zh".to_owned());
    }
    if low == "en" || low.starts_with("en-") || low.starts_with("en_") || low == "english" {
        return Ok("en".to_owned());
    }
    if low.len() == 2 && low.bytes().all(|b| b.is_ascii_lowercase()) {
        return Ok(low);
    }
    Err(format!(
        "Unsupported dictation language {raw:?}. Use \"auto\", \"zh\", \"en\", or a 2-letter ISO code."
    ))
}

/// Compute the `FullParams::set_language` argument for `(model, configured_language)`.
///
/// English-only models always decode with `Some("en")`; multilingual models pass `None`
/// for automatic language detection (`"auto"`) or `Some(lang)` for explicit decoding.
pub fn effective_whisper_language<'a>(
    spec: &WhisperModelSpec,
    configured_language: &'a str,
) -> Option<&'a str> {
    if !spec.multilingual {
        return Some("en");
    }
    match configured_language.trim() {
        "" | "auto" => None,
        explicit => Some(explicit),
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct DictationStatus {
    pub recording: bool,
    pub model_installed: bool,
    pub model_verified: bool,
    pub test_passed: bool,
    pub download_in_progress: bool,
    pub model_id: &'static str,
    pub model_name: &'static str,
    pub model_bytes: u64,
    pub language: String,
    pub multilingual: bool,
    pub available_models: Vec<WhisperModelStatus>,
}

#[derive(Debug, Clone, Copy, Serialize)]
pub struct DownloadProgress {
    pub downloaded_bytes: u64,
    pub total_bytes: u64,
}

struct Recording {
    stream: Stream,
    samples: Arc<Mutex<Vec<f32>>>,
    sample_rate: u32,
}

#[derive(Debug, Clone)]
struct SttConfig {
    model: &'static WhisperModelSpec,
    language: String,
}

/// A reusable single-microphone dictation session manager.
///
/// It records only while a host has explicitly started a session; audio is held in memory for
/// that session and is never persisted. The downloaded recognition model(s) and selection prefs
/// are the only data kept under `model_dir`.
pub struct Dictation {
    model_dir: PathBuf,
    config: Mutex<SttConfig>,
    commands: Sender<Command>,
    recording: Arc<Mutex<bool>>,
    // Live handle onto the in-flight recording's sample buffer (set by the capture worker
    // for the duration of a session) so hosts can meter input loudness for UI feedback.
    live: Arc<Mutex<Option<(Arc<Mutex<Vec<f32>>>, u32)>>>,
    download_in_progress: AtomicBool,
    cancel_download: AtomicBool,
}

enum Command {
    Start(Sender<Result<(), String>>),
    Stop(Sender<Result<RecordedAudio, String>>),
    Cancel(Sender<()>),
}

struct RecordedAudio {
    samples: Vec<f32>,
    sample_rate: u32,
}

/// Output of a local offline voice capture: transcript + encoded audio clip bytes.
#[derive(Debug, Clone)]
pub struct TranscribedAudio {
    pub text: String,
    pub audio_bytes: Vec<u8>,
    pub audio_ext: &'static str,
    pub duration_ms: u64,
}

/// Encode mono f32 PCM samples (`-1.0..=1.0`) into a 16-bit PCM WAV byte buffer.
pub fn encode_pcm_wav(samples: &[f32], sample_rate: u32) -> Vec<u8> {
    let rate = sample_rate.max(8_000);
    let data_len = (samples.len() * 2) as u32;
    let riff_len = 36_u32.saturating_add(data_len);
    let byte_rate = rate.saturating_mul(2);
    let mut buf = Vec::with_capacity(44 + data_len as usize);
    buf.extend_from_slice(b"RIFF");
    buf.extend_from_slice(&riff_len.to_le_bytes());
    buf.extend_from_slice(b"WAVE");
    buf.extend_from_slice(b"fmt ");
    buf.extend_from_slice(&16_u32.to_le_bytes()); // PCM chunk size
    buf.extend_from_slice(&1_u16.to_le_bytes()); // PCM format
    buf.extend_from_slice(&1_u16.to_le_bytes()); // mono
    buf.extend_from_slice(&rate.to_le_bytes());
    buf.extend_from_slice(&byte_rate.to_le_bytes());
    buf.extend_from_slice(&2_u16.to_le_bytes()); // block align
    buf.extend_from_slice(&16_u16.to_le_bytes()); // bits per sample
    buf.extend_from_slice(b"data");
    buf.extend_from_slice(&data_len.to_le_bytes());
    for &sample in samples {
        let clamped = sample.clamp(-1.0, 1.0);
        let pcm = (clamped * i16::MAX as f32).round() as i16;
        buf.extend_from_slice(&pcm.to_le_bytes());
    }
    buf
}

/// Encode captured samples offline into `.m4a` (AAC via macOS `afconvert`) or `.wav` fallback.
pub fn encode_local_audio(samples: &[f32], sample_rate: u32) -> (Vec<u8>, &'static str) {
    let wav = encode_pcm_wav(samples, sample_rate);
    #[cfg(target_os = "macos")]
    {
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let pid = std::process::id();
        let tmp_dir = std::env::temp_dir();
        let wav_path = tmp_dir.join(format!("kdna-stt-{pid}-{stamp}.wav"));
        let m4a_path = tmp_dir.join(format!("kdna-stt-{pid}-{stamp}.m4a"));
        if fs::write(&wav_path, &wav).is_ok() {
            let status = std::process::Command::new("/usr/bin/afconvert")
                .args(["-f", "m4af", "-d", "aac"])
                .arg(&wav_path)
                .arg(&m4a_path)
                .status();
            let encoded = if status.map(|s| s.success()).unwrap_or(false) {
                fs::read(&m4a_path).ok().filter(|b| !b.is_empty())
            } else {
                None
            };
            let _ = fs::remove_file(&wav_path);
            let _ = fs::remove_file(&m4a_path);
            if let Some(m4a_bytes) = encoded {
                return (m4a_bytes, "m4a");
            }
        }
    }
    (wav, "wav")
}

impl Dictation {
    pub fn new(model_dir: impl Into<PathBuf>) -> Self {
        // CPAL's CoreAudio stream is intentionally !Send. Keep it on one dedicated owner thread
        // rather than unsafely forcing it through Tauri's Send + Sync application state.
        let (commands, receiver) = mpsc::channel();
        let recording = Arc::new(Mutex::new(false));
        let live = Arc::new(Mutex::new(None));
        let worker_recording = recording.clone();
        let worker_live = live.clone();
        thread::spawn(move || capture_worker(receiver, worker_recording, worker_live));
        let model_dir = model_dir.into();
        let initial = load_initial_config(&model_dir);
        Self {
            model_dir,
            config: Mutex::new(initial),
            commands,
            recording,
            live,
            download_in_progress: AtomicBool::new(false),
            cancel_download: AtomicBool::new(false),
        }
    }

    fn current_config(&self) -> SttConfig {
        self.config
            .lock()
            .map(|guard| guard.clone())
            .unwrap_or_else(|_| SttConfig {
                model: &MODEL_BASE_MULTILINGUAL,
                language: DEFAULT_LANGUAGE.to_owned(),
            })
    }

    fn model_paths(&self, spec: &WhisperModelSpec) -> (PathBuf, PathBuf, PathBuf) {
        let model_path = self.model_dir.join(spec.file_name);
        let verified_marker_path = model_path.with_extension("bin.verified");
        let ready_marker_path = model_path.with_extension("bin.ready");
        (model_path, verified_marker_path, ready_marker_path)
    }

    pub fn available_models(&self) -> Vec<WhisperModelStatus> {
        let active_id = self.current_config().model.id;
        WHISPER_MODELS
            .iter()
            .map(|spec| {
                let (path, verified_marker, _) = self.model_paths(spec);
                let installed = path.is_file();
                let verified =
                    installed && model_verification_marker_matches(&path, &verified_marker, spec);
                WhisperModelStatus {
                    id: spec.id,
                    file_name: spec.file_name,
                    display_name: spec.display_name,
                    bytes: spec.bytes,
                    multilingual: spec.multilingual,
                    installed,
                    verified,
                    active: spec.id == active_id,
                }
            })
            .collect()
    }

    pub fn active_model(&self) -> &'static WhisperModelSpec {
        self.current_config().model
    }

    pub fn language(&self) -> String {
        self.current_config().language
    }

    pub fn set_model(&self, model_id: &str) -> Result<DictationStatus, String> {
        let spec = find_model(model_id)
            .ok_or_else(|| format!("Unknown local voice model: {model_id:?}."))?;
        if self.recording.lock().map(|r| *r).unwrap_or(false) {
            return Err("Stop recording before switching the local voice model.".to_owned());
        }
        if self.download_in_progress.load(Ordering::SeqCst) {
            return Err(
                "Wait for or cancel the active download before switching the local voice model."
                    .to_owned(),
            );
        }
        let next = {
            let mut guard = self
                .config
                .lock()
                .map_err(|_| "Could not update voice model preference.".to_owned())?;
            guard.model = spec;
            guard.clone()
        };
        save_prefs(&self.model_dir, &next)?;
        Ok(self.status())
    }

    pub fn set_language(&self, language: &str) -> Result<DictationStatus, String> {
        let normalized = normalize_language(language)?;
        let next = {
            let mut guard = self
                .config
                .lock()
                .map_err(|_| "Could not update dictation language preference.".to_owned())?;
            guard.language = normalized;
            guard.clone()
        };
        save_prefs(&self.model_dir, &next)?;
        Ok(self.status())
    }

    pub fn status(&self) -> DictationStatus {
        let cfg = self.current_config();
        let (model_path, verified_marker_path, ready_marker_path) = self.model_paths(cfg.model);
        let model_installed = model_path.is_file();
        let model_verified = model_installed
            && model_verification_marker_matches(&model_path, &verified_marker_path, cfg.model);
        DictationStatus {
            recording: self.recording.lock().map(|r| *r).unwrap_or(false),
            model_installed,
            model_verified,
            test_passed: model_verified && ready_marker_path.is_file(),
            download_in_progress: self.download_in_progress.load(Ordering::SeqCst),
            model_id: cfg.model.id,
            model_name: cfg.model.display_name,
            model_bytes: cfg.model.bytes,
            language: cfg.language,
            multilingual: cfg.model.multilingual,
            available_models: self.available_models(),
        }
    }

    pub fn model_path(&self) -> PathBuf {
        self.model_dir.join(self.current_config().model.file_name)
    }

    /// Downloads the currently active model atomically. Hosts should call this only after an
    /// explicit user action because it is a sizeable download.
    pub fn install_default_model(&self) -> Result<(), String> {
        self.install_default_model_with_progress(|_| {})
    }

    /// Downloads and verifies the currently active model atomically, reporting byte progress.
    /// A canceled/failed transfer never replaces a previously verified model.
    pub fn install_default_model_with_progress(
        &self,
        on_progress: impl FnMut(DownloadProgress),
    ) -> Result<(), String> {
        let spec = self.current_config().model;
        self.install_spec_with_progress(spec, on_progress)
    }

    /// Selects (if valid) and downloads a specific model by id or alias.
    pub fn install_model_with_progress(
        &self,
        model_id: &str,
        on_progress: impl FnMut(DownloadProgress),
    ) -> Result<(), String> {
        let spec = find_model(model_id)
            .ok_or_else(|| format!("Unknown local voice model: {model_id:?}."))?;
        self.install_spec_with_progress(spec, on_progress)
    }

    fn install_spec_with_progress(
        &self,
        spec: &'static WhisperModelSpec,
        mut on_progress: impl FnMut(DownloadProgress),
    ) -> Result<(), String> {
        let (model_path, verified_marker_path, ready_marker_path) = self.model_paths(spec);
        if model_path.is_file()
            && model_verification_marker_matches(&model_path, &verified_marker_path, spec)
        {
            return Ok(());
        }
        if self
            .download_in_progress
            .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
            .is_err()
        {
            return Err("The local voice model is already downloading.".to_owned());
        }
        self.cancel_download.store(false, Ordering::SeqCst);

        let result = (|| {
            let parent = model_path
                .parent()
                .ok_or_else(|| "Could not determine the local model directory.".to_owned())?;
            fs::create_dir_all(parent)
                .map_err(|e| format!("Could not create model directory: {e}"))?;

            let partial = model_path.with_extension("bin.part");
            // Per-read timeout, not overall: a large model transfer legitimately takes minutes,
            // but a stalled connection must surface as an error so Cancel stays responsive.
            let agent = ureq::AgentBuilder::new()
                .timeout_connect(std::time::Duration::from_secs(30))
                .timeout_read(std::time::Duration::from_secs(30))
                .build();
            let response = agent
                .get(spec.url)
                .call()
                .map_err(|e| format!("Could not download the local voice model: {e}"))?;
            let mut input = response.into_reader();
            let mut output = fs::File::create(&partial)
                .map_err(|e| format!("Could not save the local voice model: {e}"))?;
            let mut downloaded = 0_u64;
            let mut last_reported = 0_u64;
            let mut buffer = [0_u8; 64 * 1024];
            on_progress(DownloadProgress {
                downloaded_bytes: 0,
                total_bytes: spec.bytes,
            });
            loop {
                if self.cancel_download.load(Ordering::SeqCst) {
                    drop(output);
                    let _ = fs::remove_file(&partial);
                    return Err("Voice model download canceled.".to_owned());
                }
                let count = input
                    .read(&mut buffer)
                    .map_err(|e| format!("Could not download the local voice model: {e}"))?;
                if count == 0 {
                    break;
                }
                output
                    .write_all(&buffer[..count])
                    .map_err(|e| format!("Could not save the local voice model: {e}"))?;
                downloaded += count as u64;
                if downloaded.saturating_sub(last_reported) >= 512 * 1024
                    || downloaded == spec.bytes
                {
                    last_reported = downloaded;
                    on_progress(DownloadProgress {
                        downloaded_bytes: downloaded,
                        total_bytes: spec.bytes,
                    });
                }
            }
            output
                .flush()
                .map_err(|e| format!("Could not finish saving the local voice model: {e}"))?;
            drop(output);

            verify_model_file(&partial, spec)?;
            if model_path.exists() {
                fs::remove_file(&model_path)
                    .map_err(|e| format!("Could not replace the local voice model: {e}"))?;
            }
            fs::rename(&partial, &model_path)
                .map_err(|e| format!("Could not install the local voice model: {e}"))?;
            write_verification_marker(&model_path, &verified_marker_path, spec)?;
            let _ = fs::remove_file(&ready_marker_path);
            on_progress(DownloadProgress {
                downloaded_bytes: spec.bytes,
                total_bytes: spec.bytes,
            });
            Ok(())
        })();

        self.download_in_progress.store(false, Ordering::SeqCst);
        self.cancel_download.store(false, Ordering::SeqCst);
        result
    }

    /// Verifies the currently active model (including installs made by older app versions).
    pub fn verify_default_model(&self) -> Result<(), String> {
        let spec = self.current_config().model;
        self.verify_spec(spec)
    }

    /// Verifies a specific model by id or alias.
    pub fn verify_model(&self, model_id: &str) -> Result<(), String> {
        let spec = find_model(model_id)
            .ok_or_else(|| format!("Unknown local voice model: {model_id:?}."))?;
        self.verify_spec(spec)
    }

    fn verify_spec(&self, spec: &WhisperModelSpec) -> Result<(), String> {
        let (model_path, verified_marker_path, _) = self.model_paths(spec);
        verify_model_file(&model_path, spec)?;
        write_verification_marker(&model_path, &verified_marker_path, spec)
    }

    pub fn cancel_model_download(&self) {
        self.cancel_download.store(true, Ordering::SeqCst);
    }

    pub fn mark_test_passed(&self) -> Result<(), String> {
        let status = self.status();
        if !status.model_verified {
            return Err("Verify the local voice model before testing it.".to_owned());
        }
        let (_, _, ready_marker_path) = self.model_paths(self.current_config().model);
        fs::write(&ready_marker_path, b"ready")
            .map_err(|e| format!("Could not save the voice input test result: {e}"))
    }

    pub fn delete_default_model(&self) -> Result<(), String> {
        let spec = self.current_config().model;
        self.delete_spec(spec)
    }

    pub fn delete_model(&self, model_id: &str) -> Result<(), String> {
        let spec = find_model(model_id)
            .ok_or_else(|| format!("Unknown local voice model: {model_id:?}."))?;
        self.delete_spec(spec)
    }

    fn delete_spec(&self, spec: &WhisperModelSpec) -> Result<(), String> {
        self.cancel_model_download();
        self.cancel();
        let (model_path, verified_marker_path, ready_marker_path) = self.model_paths(spec);
        for path in [
            model_path.clone(),
            model_path.with_extension("bin.part"),
            verified_marker_path,
            ready_marker_path,
        ] {
            if path.exists() {
                fs::remove_file(&path)
                    .map_err(|e| format!("Could not remove {}: {e}", path.display()))?;
            }
        }
        Ok(())
    }

    /// Begins microphone capture. A host must call [`stop_and_transcribe`](Self::stop_and_transcribe)
    /// or [`cancel`](Self::cancel) before a new recording can start.
    pub fn start(&self) -> Result<(), String> {
        if !self.status().model_verified {
            return Err("Set up and verify Voice Input in Settings first.".to_owned());
        }
        let (reply, result) = mpsc::channel();
        self.commands
            .send(Command::Start(reply))
            .map_err(|_| "Dictation is unavailable because its audio worker stopped.".to_owned())?;
        result
            .recv()
            .map_err(|_| "Dictation is unavailable because its audio worker stopped.".to_owned())?
    }

    /// Stops capture and returns a final local transcript. This is intentionally synchronous so
    /// hosts can run it off their UI thread and decide how to present completion/error states.
    pub fn stop_and_transcribe(&self) -> Result<String, String> {
        let (reply, result) = mpsc::channel();
        self.commands
            .send(Command::Stop(reply))
            .map_err(|_| "Dictation is unavailable because its audio worker stopped.".to_owned())?;
        let RecordedAudio {
            samples,
            sample_rate,
        } = result.recv().map_err(|_| {
            "Dictation is unavailable because its audio worker stopped.".to_owned()
        })??;
        if samples.len() < (sample_rate as usize / 4) {
            return Ok(String::new());
        }
        let cfg = self.current_config();
        let (model_path, _, _) = self.model_paths(cfg.model);
        transcribe(
            &model_path,
            cfg.model,
            &cfg.language,
            &resample_mono(&samples, sample_rate),
        )
    }

    /// Stops capture and returns BOTH the local offline transcript and encoded `.m4a`/`.wav`
    /// audio bytes for local-only playback in Creation Studio (never uploaded to cloud).
    pub fn stop_and_transcribe_with_audio(&self) -> Result<TranscribedAudio, String> {
        let (reply, result) = mpsc::channel();
        self.commands
            .send(Command::Stop(reply))
            .map_err(|_| "Dictation is unavailable because its audio worker stopped.".to_owned())?;
        let RecordedAudio {
            samples,
            sample_rate,
        } = result.recv().map_err(|_| {
            "Dictation is unavailable because its audio worker stopped.".to_owned()
        })??;
        let duration_ms = if sample_rate > 0 {
            ((samples.len() as u64) * 1000) / (sample_rate as u64)
        } else {
            0
        };
        if samples.len() < (sample_rate as usize / 4) {
            return Ok(TranscribedAudio {
                text: String::new(),
                audio_bytes: Vec::new(),
                audio_ext: "m4a",
                duration_ms,
            });
        }
        let cfg = self.current_config();
        let (model_path, _, _) = self.model_paths(cfg.model);
        let text = transcribe(
            &model_path,
            cfg.model,
            &cfg.language,
            &resample_mono(&samples, sample_rate),
        )?;
        let (audio_bytes, audio_ext) = encode_local_audio(&samples, sample_rate);
        Ok(TranscribedAudio {
            text,
            audio_bytes,
            audio_ext,
            duration_ms,
        })
    }

    /// Instantaneous input loudness of the in-flight recording, 0.0..=1.0 — RMS over the
    /// most recent ~100ms, scaled so conversational speech spans most of the range. 0.0
    /// while not recording. Cheap enough to poll at UI frame-ish rates.
    pub fn input_level(&self) -> f32 {
        let live = match self.live.lock() {
            Ok(guard) => guard,
            Err(_) => return 0.0,
        };
        let Some((samples, sample_rate)) = live.as_ref() else {
            return 0.0;
        };
        let Ok(samples) = samples.lock() else {
            return 0.0;
        };
        let window = (*sample_rate as usize / 10).max(1);
        let tail = &samples[samples.len().saturating_sub(window)..];
        if tail.is_empty() {
            return 0.0;
        }
        let mean_square: f32 = tail.iter().map(|s| s * s).sum::<f32>() / tail.len() as f32;
        (mean_square.sqrt() * 8.0).clamp(0.0, 1.0)
    }

    /// Discards the current in-memory recording without retaining or transcribing it.
    pub fn cancel(&self) {
        let (reply, done) = mpsc::channel();
        if self.commands.send(Command::Cancel(reply)).is_ok() {
            let _ = done.recv();
        }
    }
}

fn load_initial_config(model_dir: &Path) -> SttConfig {
    let prefs_path = model_dir.join(PREFS_FILE_NAME);
    if let Ok(content) = fs::read_to_string(&prefs_path) {
        let mut model: Option<&'static WhisperModelSpec> = None;
        let mut language = DEFAULT_LANGUAGE.to_owned();
        for line in content.lines() {
            let Some((key, val)) = line.split_once('=') else {
                continue;
            };
            match key.trim() {
                "model" => {
                    if let Some(found) = find_model(val) {
                        model = Some(found);
                    }
                }
                "language" => {
                    if let Ok(norm) = normalize_language(val) {
                        language = norm;
                    }
                }
                _ => {}
            }
        }
        if let Some(selected) = model {
            return SttConfig {
                model: selected,
                language,
            };
        }
    }

    // Preserve a previously installed legacy English-only model if the new multilingual
    // default is not yet installed locally; fresh installs start on multilingual ggml-base.bin.
    let multilingual_default = model_dir.join(MODEL_BASE_MULTILINGUAL.file_name);
    let legacy_en = model_dir.join(MODEL_BASE_EN.file_name);
    if !multilingual_default.is_file() && legacy_en.is_file() {
        return SttConfig {
            model: &MODEL_BASE_EN,
            language: "en".to_owned(),
        };
    }

    SttConfig {
        model: &MODEL_BASE_MULTILINGUAL,
        language: DEFAULT_LANGUAGE.to_owned(),
    }
}

fn save_prefs(model_dir: &Path, cfg: &SttConfig) -> Result<(), String> {
    fs::create_dir_all(model_dir)
        .map_err(|e| format!("Could not create voice model directory: {e}"))?;
    let prefs_path = model_dir.join(PREFS_FILE_NAME);
    let body = format!("model={}\nlanguage={}\n", cfg.model.id, cfg.language);
    fs::write(&prefs_path, body)
        .map_err(|e| format!("Could not save voice input preferences: {e}"))
}

fn verify_model_file(path: &Path, spec: &WhisperModelSpec) -> Result<(), String> {
    let metadata =
        fs::metadata(path).map_err(|e| format!("Could not read the local voice model: {e}"))?;
    if metadata.len() != spec.bytes {
        return Err(format!(
            "The local voice model is incomplete ({} of {} bytes).",
            metadata.len(),
            spec.bytes
        ));
    }
    let mut file =
        fs::File::open(path).map_err(|e| format!("Could not read the local voice model: {e}"))?;
    let mut hasher = Sha256::new();
    let mut buffer = [0_u8; 128 * 1024];
    loop {
        let count = file
            .read(&mut buffer)
            .map_err(|e| format!("Could not verify the local voice model: {e}"))?;
        if count == 0 {
            break;
        }
        hasher.update(&buffer[..count]);
    }
    let actual = format!("{:x}", hasher.finalize());
    if actual != spec.sha256 {
        return Err(
            "The local voice model failed its checksum. Repair the download in Settings."
                .to_owned(),
        );
    }
    Ok(())
}

fn model_modified_millis(path: &Path) -> Option<u128> {
    fs::metadata(path)
        .ok()?
        .modified()
        .ok()?
        .duration_since(std::time::UNIX_EPOCH)
        .ok()
        .map(|duration| duration.as_millis())
}

fn write_verification_marker(
    model_path: &Path,
    marker_path: &Path,
    spec: &WhisperModelSpec,
) -> Result<(), String> {
    let modified = model_modified_millis(model_path)
        .ok_or_else(|| "Could not read the installed voice model timestamp.".to_owned())?;
    fs::write(marker_path, format!("{}\n{modified}\n", spec.sha256))
        .map_err(|e| format!("Could not record voice model verification: {e}"))
}

fn model_verification_marker_matches(
    model_path: &Path,
    marker_path: &Path,
    spec: &WhisperModelSpec,
) -> bool {
    let Ok(metadata) = fs::metadata(model_path) else {
        return false;
    };
    if metadata.len() != spec.bytes {
        return false;
    }
    let Ok(marker) = fs::read_to_string(marker_path) else {
        return false;
    };
    let mut lines = marker.lines();
    let hash_matches = lines.next() == Some(spec.sha256);
    let marker_modified = lines.next().and_then(|value| value.parse::<u128>().ok());
    hash_matches && marker_modified == model_modified_millis(model_path)
}

fn capture_worker(
    receiver: Receiver<Command>,
    recording_status: Arc<Mutex<bool>>,
    live: Arc<Mutex<Option<(Arc<Mutex<Vec<f32>>>, u32)>>>,
) {
    let mut recording: Option<Recording> = None;
    let set_live = |value: Option<(Arc<Mutex<Vec<f32>>>, u32)>| {
        if let Ok(mut guard) = live.lock() {
            *guard = value;
        }
    };
    for command in receiver {
        match command {
            Command::Start(reply) => {
                if recording.is_some() {
                    let _ = reply.send(Err("Dictation is already recording.".to_owned()));
                    continue;
                }
                match start_recording() {
                    Ok(next) => {
                        set_live(Some((next.samples.clone(), next.sample_rate)));
                        recording = Some(next);
                        if let Ok(mut active) = recording_status.lock() {
                            *active = true;
                        }
                        let _ = reply.send(Ok(()));
                    }
                    Err(error) => {
                        let _ = reply.send(Err(error));
                    }
                }
            }
            Command::Stop(reply) => {
                set_live(None);
                let result = recording
                    .take()
                    .ok_or_else(|| "Dictation is not recording.".to_owned())
                    .and_then(finish_recording);
                if let Ok(mut active) = recording_status.lock() {
                    *active = false;
                }
                let _ = reply.send(result);
            }
            Command::Cancel(reply) => {
                set_live(None);
                recording.take();
                if let Ok(mut active) = recording_status.lock() {
                    *active = false;
                }
                let _ = reply.send(());
            }
        }
    }
}

fn start_recording() -> Result<Recording, String> {
    let host = cpal::default_host();
    let device = host
        .default_input_device()
        .ok_or_else(|| "No microphone is available. Check your Mac sound settings.".to_owned())?;
    let supported = device
        .default_input_config()
        .map_err(|e| format!("Could not open the microphone: {e}"))?;
    let config: StreamConfig = supported.clone().into();
    let samples = Arc::new(Mutex::new(Vec::new()));
    let stream = build_stream(&device, &config, supported.sample_format(), samples.clone())?;
    stream
        .play()
        .map_err(|e| format!("Could not start microphone recording: {e}"))?;
    Ok(Recording {
        stream,
        samples,
        sample_rate: config.sample_rate.0,
    })
}

fn finish_recording(recording: Recording) -> Result<RecordedAudio, String> {
    let Recording {
        stream,
        samples,
        sample_rate,
    } = recording;
    drop(stream);
    let samples = samples
        .lock()
        .map_err(|_| "Could not read the recorded audio.".to_owned())?
        .clone();
    Ok(RecordedAudio {
        samples,
        sample_rate,
    })
}

fn build_stream(
    device: &cpal::Device,
    config: &StreamConfig,
    sample_format: SampleFormat,
    samples: Arc<Mutex<Vec<f32>>>,
) -> Result<Stream, String> {
    let channels = config.channels as usize;
    let on_error = |error| eprintln!("[kdnawork-stt] microphone stream error: {error}");
    match sample_format {
        SampleFormat::F32 => device
            .build_input_stream(
                config,
                move |data: &[f32], _| append_frames(&samples, data, channels, |sample| sample),
                on_error,
                None,
            )
            .map_err(|e| format!("Could not create microphone stream: {e}")),
        SampleFormat::I16 => device
            .build_input_stream(
                config,
                move |data: &[i16], _| {
                    append_frames(&samples, data, channels, |sample| {
                        sample as f32 / i16::MAX as f32
                    })
                },
                on_error,
                None,
            )
            .map_err(|e| format!("Could not create microphone stream: {e}")),
        SampleFormat::U16 => device
            .build_input_stream(
                config,
                move |data: &[u16], _| {
                    append_frames(&samples, data, channels, |sample| {
                        (sample as f32 / u16::MAX as f32) * 2.0 - 1.0
                    })
                },
                on_error,
                None,
            )
            .map_err(|e| format!("Could not create microphone stream: {e}")),
        other => Err(format!("Unsupported microphone sample format: {other:?}")),
    }
}

fn append_frames<T>(
    target: &Arc<Mutex<Vec<f32>>>,
    data: &[T],
    channels: usize,
    convert: impl Fn(T) -> f32,
) where
    T: Copy,
{
    let Ok(mut output) = target.lock() else {
        return;
    };
    output.reserve(data.len() / channels.max(1));
    for frame in data.chunks(channels.max(1)) {
        let sum: f32 = frame.iter().copied().map(&convert).sum();
        output.push(sum / frame.len() as f32);
    }
}

fn resample_mono(input: &[f32], source_rate: u32) -> Vec<f32> {
    if source_rate == WHISPER_SAMPLE_RATE {
        return input.to_vec();
    }
    let output_len =
        (input.len() as u64 * WHISPER_SAMPLE_RATE as u64 / source_rate as u64) as usize;
    let ratio = source_rate as f64 / WHISPER_SAMPLE_RATE as f64;
    (0..output_len)
        .map(|i| {
            let position = i as f64 * ratio;
            let left = position.floor() as usize;
            let right = (left + 1).min(input.len().saturating_sub(1));
            let fraction = (position - left as f64) as f32;
            input[left] * (1.0 - fraction) + input[right] * fraction
        })
        .collect()
}

fn transcribe(
    model_path: &Path,
    spec: &WhisperModelSpec,
    configured_language: &str,
    samples: &[f32],
) -> Result<String, String> {
    if !model_path.is_file() {
        return Err("The local voice model is not installed yet.".to_owned());
    }
    let context = WhisperContext::new_with_params(
        model_path
            .to_str()
            .ok_or_else(|| "The local voice model path is not valid text.".to_owned())?,
        WhisperContextParameters::default(),
    )
    .map_err(|e| format!("Could not load the local voice model: {e}"))?;
    let mut state = context
        .create_state()
        .map_err(|e| format!("Could not prepare transcription: {e}"))?;
    let mut params = FullParams::new(SamplingStrategy::Greedy { best_of: 1 });
    let lang = effective_whisper_language(spec, configured_language);
    params.set_language(lang);
    params.set_translate(false);
    params.set_print_progress(false);
    params.set_print_special(false);
    params.set_print_realtime(false);
    params.set_suppress_blank(true);
    state
        .full(params, samples)
        .map_err(|e| format!("Could not transcribe the recording: {e}"))?;

    let mut text = String::new();
    for segment in state.as_iter() {
        let segment = segment
            .to_str()
            .map_err(|e| format!("Could not read the transcript: {e}"))?;
        text.push_str(segment);
    }
    Ok(text.trim().to_owned())
}

#[cfg(test)]
mod tests {
    use std::{
        fs,
        time::{SystemTime, UNIX_EPOCH},
    };

    use super::{
        effective_whisper_language, find_model, normalize_language, resample_mono,
        write_verification_marker, Dictation, DEFAULT_LANGUAGE, DEFAULT_MODEL_BYTES,
        DEFAULT_MODEL_FILE, MODEL_BASE_EN, MODEL_BASE_MULTILINGUAL, MODEL_LARGE_TURBO_MULTILINGUAL,
        MODEL_SMALL_MULTILINGUAL, WHISPER_MODELS,
    };

    fn unique_dir(label: &str) -> std::path::PathBuf {
        let unique = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("kdnawork-stt-{label}-{unique}"));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn resampling_preserves_a_16khz_stream() {
        let input = vec![0.0, 0.5, -0.5];
        assert_eq!(resample_mono(&input, 16_000), input);
    }

    #[test]
    fn resampling_converts_duration() {
        let input = vec![0.0; 48_000];
        assert_eq!(resample_mono(&input, 48_000).len(), 16_000);
    }

    #[test]
    fn default_model_is_multilingual_base_and_registry_has_all_four_models() {
        assert_eq!(DEFAULT_MODEL_FILE, "ggml-base.bin");
        assert_eq!(DEFAULT_MODEL_BYTES, 147_951_465);
        assert_eq!(DEFAULT_LANGUAGE, "auto");
        assert_eq!(WHISPER_MODELS.len(), 4);
        assert!(MODEL_BASE_MULTILINGUAL.multilingual);
        assert!(MODEL_SMALL_MULTILINGUAL.multilingual);
        assert!(MODEL_LARGE_TURBO_MULTILINGUAL.multilingual);
        assert!(!MODEL_BASE_EN.multilingual);
        assert_eq!(find_model("ggml-base.bin"), Some(&MODEL_BASE_MULTILINGUAL));
        assert_eq!(find_model("ggml-small.bin"), Some(&MODEL_SMALL_MULTILINGUAL));
        assert_eq!(
            find_model("ggml-large-v3-turbo"),
            Some(&MODEL_LARGE_TURBO_MULTILINGUAL)
        );
        assert_eq!(
            find_model("ggml-large-v3-turbo.bin"),
            Some(&MODEL_LARGE_TURBO_MULTILINGUAL)
        );
        assert_eq!(find_model("ggml-base.en.bin"), Some(&MODEL_BASE_EN));
        assert_eq!(find_model("unknown-model"), None);
    }

    #[test]
    fn language_normalization_and_whisper_decoding_mapping() {
        assert_eq!(normalize_language("").unwrap(), "auto");
        assert_eq!(normalize_language("auto").unwrap(), "auto");
        assert_eq!(normalize_language("ZH-CN").unwrap(), "zh");
        assert_eq!(normalize_language("en-US").unwrap(), "en");
        assert_eq!(normalize_language("ja").unwrap(), "ja");
        assert!(normalize_language("not-a-lang-code").is_err());

        // Multilingual model passes None for auto-detect and explicit code for zh/en.
        assert_eq!(
            effective_whisper_language(&MODEL_BASE_MULTILINGUAL, "auto"),
            None
        );
        assert_eq!(
            effective_whisper_language(&MODEL_BASE_MULTILINGUAL, "zh"),
            Some("zh")
        );
        assert_eq!(
            effective_whisper_language(&MODEL_BASE_MULTILINGUAL, "en"),
            Some("en")
        );
        // English-only model always decodes as "en".
        assert_eq!(
            effective_whisper_language(&MODEL_BASE_EN, "auto"),
            Some("en")
        );
        assert_eq!(effective_whisper_language(&MODEL_BASE_EN, "zh"), Some("en"));
    }

    #[test]
    fn readiness_requires_a_verified_model_and_persists_after_a_test() {
        let dir = unique_dir("readiness");
        let model = dir.join(DEFAULT_MODEL_FILE);
        fs::File::create(&model)
            .unwrap()
            .set_len(DEFAULT_MODEL_BYTES)
            .unwrap();
        let dictation = Dictation::new(&dir);
        let status = dictation.status();
        assert_eq!(status.model_id, "ggml-base.bin");
        assert_eq!(status.language, "auto");
        assert!(status.multilingual);
        assert!(!status.model_verified);
        let verified_marker = model.with_extension("bin.verified");
        write_verification_marker(&model, &verified_marker, &MODEL_BASE_MULTILINGUAL).unwrap();
        assert!(dictation.status().model_verified);
        assert!(!dictation.status().test_passed);
        dictation.mark_test_passed().unwrap();
        assert!(dictation.status().test_passed);
        dictation.delete_default_model().unwrap();
        assert!(!dictation.status().model_installed);
        drop(dictation);
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn model_and_language_selection_persist_across_restarts_and_adopt_legacy_en() {
        let legacy_dir = unique_dir("legacy-en");
        let legacy_file = legacy_dir.join(MODEL_BASE_EN.file_name);
        fs::File::create(&legacy_file)
            .unwrap()
            .set_len(MODEL_BASE_EN.bytes)
            .unwrap();
        let legacy_dict = Dictation::new(&legacy_dir);
        assert_eq!(legacy_dict.status().model_id, "ggml-base.en.bin");
        assert!(!legacy_dict.status().multilingual);

        // Switching to multilingual small + zh persists cleanly across restarts.
        let next = legacy_dict.set_model("ggml-small.bin").unwrap();
        assert_eq!(next.model_id, "ggml-small.bin");
        assert!(next.multilingual);
        let next = legacy_dict.set_language("zh").unwrap();
        assert_eq!(next.language, "zh");
        drop(legacy_dict);

        let reopened = Dictation::new(&legacy_dir);
        let st = reopened.status();
        assert_eq!(st.model_id, "ggml-small.bin");
        assert_eq!(st.language, "zh");
        assert!(st.multilingual);
        assert_eq!(st.available_models.len(), 4);
        assert!(st
            .available_models
            .iter()
            .any(|m| m.id == "ggml-base.en.bin" && m.installed && !m.active));
        drop(reopened);
        fs::remove_dir_all(legacy_dir).unwrap();
    }

    #[test]
    fn encodes_local_offline_audio_as_valid_m4a_or_wav() {
        let samples: Vec<f32> = (0..8_000)
            .map(|i| ((i as f32) * 440.0 * std::f32::consts::TAU / 16_000.0).sin() * 0.25)
            .collect();
        let wav = crate::encode_pcm_wav(&samples, 16_000);
        assert!(wav.starts_with(b"RIFF"));
        assert_eq!(&wav[8..12], b"WAVE");
        let (bytes, ext) = crate::encode_local_audio(&samples, 16_000);
        assert!(!bytes.is_empty());
        assert!(ext == "m4a" || ext == "wav");
        #[cfg(target_os = "macos")]
        assert_eq!(ext, "m4a");
        if ext == "m4a" {
            assert!(bytes.len() > 16);
            assert_eq!(&bytes[4..8], b"ftyp");
        }
    }
}

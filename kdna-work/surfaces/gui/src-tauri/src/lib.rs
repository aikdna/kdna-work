//! kdna work desktop shell.
//!
//! Tauri is a thin native window over the existing React SPA. It:
//!   1. picks a free localhost port and starts the Python `kdna-work-server` as a managed
//!      sidecar on that port (so it never clashes with a hand-run server on 8765);
//!   2. injects the sidecar HTTP/WS addresses and per-launch authentication token before the
//!      SPA loads (single codebase — the browser build still hits 8765);
//!   3. lives in the system tray: closing the window hides it (keeps MyHelper + the scheduler
//!      running); only tray → Quit stops the sidecar;
//!   4. exposes native commands: folder picker, autostart (open-at-login), and keep-awake
//!      (caffeinate, so scheduled tasks fire while the Mac is idle).
//!
//! The sidecar inherits this process's environment, so a shell-launched `npm run tauri dev`
//! passes `OPENAI_API_KEY` through. A Finder-launched app has no shell env — there the key
//! comes from the SecretStore (Settings tab), see `coworker.providers.resolve_api_key`.

use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
#[cfg(target_os = "windows")]
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

use kdnawork_stt::{Dictation, DownloadProgress, WhisperModelStatus};
use serde::Serialize;
use tauri::{
    menu::{Menu, MenuItem},
    tray::TrayIconBuilder,
    Emitter, Manager, RunEvent, WebviewUrl, WebviewWindowBuilder, WindowEvent,
};
use tauri_plugin_autostart::ManagerExt;
use uuid::Uuid;

mod updater;
mod dictation_owner;
#[cfg(target_os = "macos")]
mod rehearsal_scope;
use dictation_owner::DictationOwner;
type VoiceOwner = Arc<Mutex<DictationOwner>>;
pub mod sidecar_watch;
// Public because the pty path is proven by a real test that needs no GUI or webview
// (`tests/terminal_pty.rs`) — the browser gates can only ever see the no-terminal panel.
pub mod terminal;
// Safe `.kdna` cold/hot open handover queue, opaque selection_id leases, and atomic original export.
pub mod kdna_file_io;
// Native OS biometric/passcode authentication IPC for Soul KDNA fork export.
pub mod os_auth;
// macOS NSWorkspaceDidWakeNotification observer to immediately reconnect IM channels on wake.
pub mod wake_observer;

const DEFAULT_QUICK_ASK_SHORTCUT: &str = "CommandOrControl+Shift+Space";

fn read_quick_ask_shortcut_pref(state: &Path) -> String {
    if let Ok(env_val) = std::env::var("KDNAWORK_QUICK_ASK_SHORTCUT") {
        let trimmed = env_val.trim();
        if !trimmed.is_empty() {
            return trimmed.to_string();
        }
    }
    std::fs::read_to_string(state.join("desktop.json"))
        .ok()
        .and_then(|s| serde_json::from_str::<serde_json::Value>(&s).ok())
        .and_then(|v| {
            v.get("quick_ask_shortcut")
                .and_then(|s| s.as_str())
                .map(|s| s.trim().to_string())
        })
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| DEFAULT_QUICK_ASK_SHORTCUT.to_string())
}

fn trigger_quick_ask(app: &tauri::AppHandle) {
    show_main(app);
    let _ = app.emit("coworker:quick-ask", ());
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.eval("window.dispatchEvent(new CustomEvent('coworker:quick-ask'))");
    }
}

/// The owner of the sidecar child and its restart worker.
type ServerProcess = sidecar_watch::SidecarWatch<Child>;
/// The active keep-awake guard while keep-awake is on (None when off). Dropping the guard
/// releases the hold (kills `caffeinate` on macOS, clears the execution state on Windows).
struct KeepAwake(Mutex<Option<KeepAwakeGuard>>);
pub(crate) struct DesktopStateDir(pub(crate) PathBuf);

struct TrayItems {
    quick_ask: MenuItem<tauri::Wry>,
    open: MenuItem<tauri::Wry>,
    settings: MenuItem<tauri::Wry>,
    quit: MenuItem<tauri::Wry>,
}

fn tray_labels(is_zh: bool) -> (&'static str, &'static str, &'static str, &'static str) {
    if is_zh {
        ("快速提问 / 捕获", "打开 KDNA Work", "设置", "退出")
    } else {
        ("Quick Ask / Capture", "Open KDNA Work", "Settings", "Quit")
    }
}

fn os_prefers_zh() -> bool {
    for var in ["LC_ALL", "LC_MESSAGES", "LANG"] {
        if let Ok(val) = std::env::var(var) {
            let trimmed = val.trim().to_ascii_lowercase();
            if !trimmed.is_empty() {
                return trimmed.starts_with("zh");
            }
        }
    }
    #[cfg(target_os = "macos")]
    {
        if let Ok(output) = Command::new("defaults")
            .args(["read", "-g", "AppleLanguages"])
            .output()
        {
            if output.status.success() {
                let stdout = String::from_utf8_lossy(&output.stdout).to_ascii_lowercase();
                if let Some(first_quote) = stdout.find('"') {
                    let rest = &stdout[first_quote + 1..];
                    if let Some(end_quote) = rest.find('"') {
                        return rest[..end_quote].starts_with("zh");
                    }
                }
            }
        }
    }
    false
}

#[tauri::command]
fn set_tray_language(app: tauri::AppHandle, lang: String) -> Result<(), String> {
    let Some(state) = app.try_state::<TrayItems>() else {
        return Ok(());
    };
    let is_zh = lang.trim().to_ascii_lowercase().starts_with("zh");
    let (quick_ask, open, settings, quit) = tray_labels(is_zh);
    state
        .quick_ask
        .set_text(quick_ask)
        .map_err(|e| e.to_string())?;
    state.open.set_text(open).map_err(|e| e.to_string())?;
    state
        .settings
        .set_text(settings)
        .map_err(|e| e.to_string())?;
    state.quit.set_text(quit).map_err(|e| e.to_string())?;
    Ok(())
}

fn free_port() -> u16 {
    std::net::TcpListener::bind("127.0.0.1:0")
        .and_then(|l| l.local_addr())
        .map(|a| a.port())
        .unwrap_or(8765)
}

fn launch_token() -> String {
    format!("{}{}", Uuid::new_v4().simple(), Uuid::new_v4().simple())
}

/// Path to the server entrypoint. Resolution order:
///   1. `COWORKER_SERVER_BIN` env override.
///   2. The bundled onedir sidecar shipped via Tauri `resources` (production): the
///      `sidecar/` folder lands in Contents/Resources on macOS and in the install dir
///      (next to the app exe) on Windows.
///   3. Legacy onefile slot: `kdna-work-server[.exe]` next to the app binary (pre-onedir
///      builds used Tauri externalBin).
///   4. Dev fallback: the repo venv, relative to this crate (`src-tauri` → `platform/.venv`;
///      `bin/` on POSIX, `Scripts\` on Windows).
fn server_bin() -> PathBuf {
    if let Ok(p) = std::env::var("COWORKER_SERVER_BIN") {
        return PathBuf::from(p);
    }
    let exe_name = if cfg!(windows) {
        "kdna-work-server.exe"
    } else {
        "kdna-work-server"
    };
    let mut frozen: Option<PathBuf> = None;
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            // macOS: Contents/MacOS/<app> → Contents/Resources/sidecar/; Windows: resources
            // unpack next to the exe, so <install>/sidecar/.
            let mut candidates = vec![dir.join("sidecar").join(exe_name)];
            if let Some(contents) = dir.parent() {
                candidates.push(contents.join("Resources").join("sidecar").join(exe_name));
            }
            candidates.push(dir.join(exe_name)); // legacy onefile externalBin slot
            for c in candidates {
                if c.exists() {
                    frozen = Some(c);
                    break;
                }
            }
        }
    }
    let venv = venv_server_bin();
    if let Some(f) = frozen {
        // A PyInstaller-frozen sidecar staged by an earlier packaging/build_dmg.sh run is
        // copied by `tauri dev` into the debug target (binaries/sidecar → target/debug/sidecar/)
        // and SHADOWS the venv source: `kdna-work-server` resolves here before step 4, so
        // backend `.py` edits silently never take effect. Warn when the bundle is stale
        // relative to the source tree instead of letting the dev sit on a frozen binary.
        warn_stale_frozen_sidecar(&f, &venv);
        return f;
    }
    venv
}

/// The dev venv console script (step 4 of `server_bin`).
fn venv_server_bin() -> PathBuf {
    let mut p = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    if cfg!(windows) {
        p.push("../../../.venv/Scripts/kdna-work-server.exe");
    } else {
        p.push("../../../.venv/bin/kdna-work-server");
    }
    p
}

/// Newest modification time under `coworker/` (the Python source the venv console
/// script imports). Bounded: only walked when a frozen sidecar was actually selected.
fn newest_source_mtime(dir: &Path) -> Option<std::time::SystemTime> {
    let mut newest: Option<std::time::SystemTime> = None;
    let entries = std::fs::read_dir(dir).ok()?;
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            if let Some(t) = newest_source_mtime(&path) {
                if newest.map_or(true, |n| t > n) {
                    newest = Some(t);
                }
            }
            continue;
        }
        if let Some(t) = entry.metadata().and_then(|m| m.modified()).ok() {
            if newest.map_or(true, |n| t > n) {
                newest = Some(t);
            }
        }
    }
    newest
}

/// Warn (dev only) when a frozen sidecar is selected but the Python source tree is
/// newer — the dev is editing `.py` files that the frozen bundle will never run.
fn warn_stale_frozen_sidecar(frozen: &Path, venv: &Path) {
    if !cfg!(debug_assertions) {
        return; // release: the bundled sidecar is the intended runtime
    }
    if !venv.exists() {
        return; // no source fallback to compare against — nothing to shadow
    }
    let source = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../coworker");
    let source_newest = newest_source_mtime(&source);
    let bundle_mtime = std::fs::metadata(frozen)
        .and_then(|m| m.modified())
        .ok();
    let stale = match (source_newest, bundle_mtime) {
        (Some(s), Some(b)) => s > b,
        // Unknown age → warn rather than silently run a frozen binary.
        _ => true,
    };
    if !stale {
        return;
    }
    eprintln!(
        "\n[WARNING] A frozen sidecar is shadowing the venv Python source.\n\
         \x20 found:  {}\n\
         \x20 the venv source (which it hides): {}\n\
         \x20 Reason: `build_dmg.sh` staged a PyInstaller bundle at \
         src-tauri/binaries/sidecar, and `tauri dev` copies it to the debug target.\n\
         \x20 Backend .py edits will NOT take effect until it is removed.\n\
         \x20 Fix: rm -rf src-tauri/binaries/sidecar (and target/debug) — or set \
         COWORKER_SERVER_BIN to the venv path to force source mode.",
        frozen.display(),
        venv.display(),
    );
}

/// Mirror of `coworker.secrets.state_dir()` so the shell and server agree on `desktop.json`.
/// Windows: `%APPDATA%\kdnawork`; POSIX: `~/.kdnawork/state` (inside the app's base space).
/// `COWORKER_STATE_DIR` overrides.
fn state_dir() -> PathBuf {
    if let Ok(d) = std::env::var("COWORKER_STATE_DIR") {
        return PathBuf::from(d);
    }
    #[cfg(windows)]
    {
        if let Ok(appdata) = std::env::var("APPDATA") {
            return PathBuf::from(appdata).join("kdnawork");
        }
    }
    let home = std::env::var("HOME").unwrap_or_else(|_| ".".into());
    PathBuf::from(home).join(".kdnawork").join("state")
}

/// The sidecar's log file: `<state_dir>/logs/kdna-work-server.log`, fresh per
/// launch with the previous run kept as `.old`. None (→ /dev/null) only if the
/// directory can't be created — logging must never block startup.
fn server_log_file(state: &Path) -> Option<std::fs::File> {
    let dir = state.join("logs");
    std::fs::create_dir_all(&dir).ok()?;
    let path = dir.join("kdna-work-server.log");
    if path.exists() {
        let _ = std::fs::rename(&path, dir.join("kdna-work-server.log.old"));
    }
    std::fs::File::create(&path).ok()
}

fn read_keep_awake_pref(state: &Path) -> bool {
    std::fs::read_to_string(state.join("desktop.json"))
        .ok()
        .and_then(|s| serde_json::from_str::<serde_json::Value>(&s).ok())
        .and_then(|v| v.get("keep_awake").and_then(|b| b.as_bool()))
        .unwrap_or(false)
}

fn write_keep_awake_pref(state: &Path, enabled: bool) {
    let _ = std::fs::create_dir_all(state);
    let mut obj = std::fs::read_to_string(state.join("desktop.json"))
        .ok()
        .and_then(|s| serde_json::from_str::<serde_json::Value>(&s).ok())
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_default();
    obj.insert("keep_awake".to_string(), serde_json::Value::Bool(enabled));
    let _ = std::fs::write(
        state.join("desktop.json"),
        serde_json::Value::Object(obj).to_string(),
    );
}

#[cfg(target_os = "macos")]
fn rehearsal_home(uid: libc::uid_t) -> Result<PathBuf, &'static str> {
    use std::ffi::{CStr, OsStr};
    use std::os::unix::ffi::OsStrExt;

    let mut account = std::mem::MaybeUninit::<libc::passwd>::uninit();
    let mut storage = [0u8; 16 * 1024];
    let mut result = std::ptr::null_mut();
    // Read the OS account home independently of HOME, which a test may override.
    let status = unsafe {
        libc::getpwuid_r(
            uid,
            account.as_mut_ptr(),
            storage.as_mut_ptr().cast(),
            storage.len(),
            &mut result,
        )
    };
    if status != 0 || result.is_null() {
        return Err("could not resolve the local account home directory");
    }
    // A successful lookup returns an initialized record and strings in storage.
    let home = unsafe { account.assume_init() }.pw_dir;
    if home.is_null() {
        return Err("could not resolve the local account home directory");
    }
    let home = PathBuf::from(OsStr::from_bytes(unsafe { CStr::from_ptr(home) }.to_bytes()));
    if !home.is_absolute() {
        return Err("could not resolve the local account home directory");
    }
    Ok(home)
}

#[cfg(target_os = "macos")]
fn rehearsal_environment() -> Result<rehearsal_scope::Scope, &'static str> {
    let state = std::env::var_os("COWORKER_STATE_DIR");
    let library = std::env::var_os("COWORKER_LIBRARY_DIR");
    let uid = unsafe { libc::geteuid() };
    let mut homes = vec![rehearsal_home(uid)?];
    if let Some(home) = std::env::var_os("HOME").map(PathBuf::from) {
        if home.is_absolute() && home != homes[0] {
            homes.push(home);
        }
    }
    rehearsal_scope::Scope::validate(state.as_deref(), library.as_deref(), &homes, uid)
}

// -- keep-awake: hold off idle + system sleep so the scheduler keeps firing -------------------
// Cross-platform behind a uniform `start_keep_awake() -> Option<KeepAwakeGuard>`; dropping the
// guard releases the hold. macOS uses the built-in `caffeinate`; Windows uses the
// SetThreadExecutionState API (a dedicated thread holds ES_CONTINUOUS so the state survives
// regardless of which Tauri worker thread toggled it); other platforms are a no-op.

#[cfg(target_os = "macos")]
struct KeepAwakeGuard(Child);

#[cfg(target_os = "macos")]
impl Drop for KeepAwakeGuard {
    fn drop(&mut self) {
        let _ = self.0.kill();
    }
}

#[cfg(target_os = "macos")]
fn start_keep_awake() -> Option<KeepAwakeGuard> {
    Command::new("caffeinate")
        .args(["-i", "-s"])
        .spawn()
        .ok()
        .map(KeepAwakeGuard)
}

#[cfg(target_os = "windows")]
extern "system" {
    fn SetThreadExecutionState(es_flags: u32) -> u32;
}

#[cfg(target_os = "windows")]
const ES_CONTINUOUS: u32 = 0x8000_0000;
#[cfg(target_os = "windows")]
const ES_SYSTEM_REQUIRED: u32 = 0x0000_0001;

#[cfg(target_os = "windows")]
struct KeepAwakeGuard {
    stop: Arc<AtomicBool>,
    handle: Option<std::thread::JoinHandle<()>>,
}

#[cfg(target_os = "windows")]
impl Drop for KeepAwakeGuard {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::SeqCst);
        if let Some(h) = self.handle.take() {
            let _ = h.join();
        }
    }
}

#[cfg(target_os = "windows")]
fn start_keep_awake() -> Option<KeepAwakeGuard> {
    let stop = Arc::new(AtomicBool::new(false));
    let stop_thread = stop.clone();
    let handle = std::thread::spawn(move || {
        // SetThreadExecutionState is thread-affine and the ES_CONTINUOUS hold is dropped when
        // the setting thread exits — so keep this thread alive, re-asserting periodically,
        // until asked to stop, then clear the hold from this same thread.
        unsafe { SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED) };
        while !stop_thread.load(Ordering::SeqCst) {
            unsafe { SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED) };
            std::thread::sleep(std::time::Duration::from_secs(30));
        }
        unsafe { SetThreadExecutionState(ES_CONTINUOUS) };
    });
    Some(KeepAwakeGuard {
        stop,
        handle: Some(handle),
    })
}

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
struct KeepAwakeGuard;

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
fn start_keep_awake() -> Option<KeepAwakeGuard> {
    // No portable built-in inhibitor on Linux; keep-awake is a no-op (the toggle still reflects
    // state so the UI behaves, but the OS sleep policy is left to the user).
    Some(KeepAwakeGuard)
}

// -- native commands (invoked from the SPA via window.__TAURI__.core.invoke) -----------------

/// Native macOS folder picker for the workspace gate.
#[tauri::command]
async fn pick_folder(app: tauri::AppHandle) -> Option<String> {
    use tauri_plugin_dialog::DialogExt;
    let (tx, rx) = std::sync::mpsc::channel();
    app.dialog().file().pick_folder(move |p| {
        let _ = tx.send(p);
    });
    rx.recv().ok().flatten().map(|fp| fp.to_string())
}

/// Native macOS file picker for importing a protected judgment (F4-2b2b).
/// Same shape as `pick_folder`; the `.kdna` filter is advisory, and the import
/// still inspects and refuses whatever is actually chosen.
#[tauri::command]
async fn pick_file(app: tauri::AppHandle) -> Option<String> {
    use tauri_plugin_dialog::DialogExt;
    let (tx, rx) = std::sync::mpsc::channel();
    app.dialog().file().add_filter("KDNA judgment", &["kdna"]).pick_file(move |p| {
        let _ = tx.send(p);
    });
    rx.recv().ok().flatten().map(|fp| fp.to_string())
}

#[tauri::command]
fn get_autostart(app: tauri::AppHandle) -> bool {
    app.autolaunch().is_enabled().unwrap_or(false)
}

#[tauri::command]
fn set_autostart(app: tauri::AppHandle, enabled: bool) -> bool {
    let m = app.autolaunch();
    let _ = if enabled { m.enable() } else { m.disable() };
    m.is_enabled().unwrap_or(false)
}

#[tauri::command]
fn get_keep_awake(state: tauri::State<KeepAwake>) -> bool {
    state.0.lock().unwrap().is_some()
}

#[tauri::command]
fn set_keep_awake(
    state: tauri::State<KeepAwake>,
    desktop_state: tauri::State<DesktopStateDir>,
    enabled: bool,
) -> bool {
    let mut guard = state.0.lock().unwrap();
    if enabled {
        if guard.is_none() {
            *guard = start_keep_awake();
        }
    } else {
        // Dropping the taken guard releases the hold (kills caffeinate / clears the
        // Windows execution state).
        drop(guard.take());
    }
    let on = guard.is_some();
    write_keep_awake_pref(&desktop_state.inner().0, on);
    on
}

#[tauri::command]
fn start_window_drag(window: tauri::WebviewWindow) -> bool {
    window.start_dragging().is_ok()
}

// -- local dictation ---------------------------------------------------------------------------
// The actual microphone/model code lives in the Tauri-free `kdnawork-stt` crate. This shell owns the
// macOS permission prompt and translates the reusable API into React-friendly Tauri commands.

#[derive(Clone, Serialize)]
struct VoiceInputStatus {
    recording: bool,
    owner: Option<String>,
    phase: &'static str,
    model_installed: bool,
    model_verified: bool,
    test_passed: bool,
    download_in_progress: bool,
    model_id: &'static str,
    model_name: &'static str,
    model_bytes: u64,
    language: String,
    multilingual: bool,
    available_models: Vec<WhisperModelStatus>,
    supported: bool,
    device_summary: String,
    compatibility_reason: Option<String>,
}

fn voice_input_status(dictation: &Dictation, ownership: &Mutex<DictationOwner>) -> VoiceInputStatus {
    let ownership = ownership.lock().unwrap();
    let status = dictation.status();
    let (supported, device_summary, compatibility_reason) = voice_input_compatibility();
    VoiceInputStatus {
        recording: status.recording,
        owner: ownership.owner(),
        phase: ownership.phase(),
        model_installed: status.model_installed,
        model_verified: status.model_verified,
        test_passed: status.test_passed,
        download_in_progress: status.download_in_progress,
        model_id: status.model_id,
        model_name: status.model_name,
        model_bytes: status.model_bytes,
        language: status.language,
        multilingual: status.multilingual,
        available_models: status.available_models,
        supported,
        device_summary,
        compatibility_reason,
    }
}

#[cfg(target_os = "macos")]
fn voice_input_compatibility() -> (bool, String, Option<String>) {
    let version = Command::new("/usr/bin/sw_vers")
        .arg("-productVersion")
        .output()
        .ok()
        .filter(|output| output.status.success())
        .map(|output| String::from_utf8_lossy(&output.stdout).trim().to_owned())
        .unwrap_or_else(|| "unknown version".to_owned());
    let major = version
        .split('.')
        .next()
        .and_then(|part| part.parse::<u32>().ok())
        .unwrap_or(0);
    let apple_silicon = std::env::consts::ARCH == "aarch64";
    let supported = apple_silicon && major >= 12;
    let architecture = if apple_silicon {
        "Apple Silicon"
    } else {
        "Intel"
    };
    let summary = format!("macOS {version} · {architecture}");
    let reason = if !apple_silicon {
        Some("Voice Input currently requires an Apple Silicon Mac (M1 or newer).".to_owned())
    } else if major < 12 {
        Some("Voice Input requires macOS 12 or newer.".to_owned())
    } else {
        None
    };
    (supported, summary, reason)
}

#[cfg(target_os = "windows")]
fn voice_input_compatibility() -> (bool, String, Option<String>) {
    let version = Command::new("cmd")
        .args(["/C", "ver"])
        .output()
        .ok()
        .map(|output| String::from_utf8_lossy(&output.stdout).trim().to_owned())
        .unwrap_or_else(|| "Windows (unknown version)".to_owned());
    let build = version
        .split(|character: char| !character.is_ascii_digit() && character != '.')
        .find(|part| part.matches('.').count() >= 2)
        .and_then(|part| part.split('.').nth(2))
        .and_then(|part| part.parse::<u32>().ok())
        .unwrap_or(0);
    let x64 = std::env::consts::ARCH == "x86_64";
    let supported = x64 && build >= 19_045;
    let reason = if !x64 {
        Some("Voice Input currently requires a 64-bit x64 Windows PC.".to_owned())
    } else if build < 19_045 {
        Some("Voice Input requires Windows 10 22H2 or Windows 11.".to_owned())
    } else {
        None
    };
    (supported, format!("{version} · x64"), reason)
}

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
fn voice_input_compatibility() -> (bool, String, Option<String>) {
    (
        false,
        format!("{} · {}", std::env::consts::OS, std::env::consts::ARCH),
        Some("Voice Input is currently supported on macOS and Windows.".to_owned()),
    )
}

#[tauri::command]
fn get_dictation_status(state: tauri::State<Arc<Dictation>>, ownership: tauri::State<VoiceOwner>) -> VoiceInputStatus {
    voice_input_status(&state, &ownership)
}

#[tauri::command]
async fn start_dictation(state: tauri::State<'_, Arc<Dictation>>, ownership: tauri::State<'_, VoiceOwner>, owner: String) -> Result<VoiceInputStatus, String> {
    let (supported, _, reason) = voice_input_compatibility();
    if !supported { return Err(reason.unwrap_or_else(|| "Voice Input is not supported on this device.".into())); }
    // Never adopt an ownerless microphone already opened outside this protocol.
    if state.status().recording { return Err("Voice input is already recording.".into()); }
    ownership.lock().unwrap().start(owner.clone())?;
    let dictation = state.inner().clone();
    let ownership = ownership.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let result = dictation.start();
        ownership.lock().unwrap().started(&owner, result.is_ok())?;
        result?;
        Ok(voice_input_status(&dictation, &ownership))
    }).await.map_err(|e| format!("Dictation failed to start: {e}"))?

}

#[tauri::command]
async fn stop_dictation(state: tauri::State<'_, Arc<Dictation>>, ownership: tauri::State<'_, VoiceOwner>, owner: String) -> Result<VoiceInputStatus, String> {
    ownership.lock().unwrap().stop(&owner)?;
    let dictation = state.inner().clone();
    let ownership = ownership.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let result = dictation.stop_and_transcribe();
        ownership.lock().unwrap().complete(&owner, result)?;
        Ok(voice_input_status(&dictation, &ownership))
    }).await.map_err(|e| format!("Dictation stopped unexpectedly: {e}"))?

}

#[derive(Serialize)]
struct StudioVoiceResult {
    text: String,
    audio_b64: String,
    audio_ext: String,
    duration_ms: u64,
    status: VoiceInputStatus,
}

#[tauri::command]
async fn stop_studio_dictation(
    state: tauri::State<'_, Arc<Dictation>>,
    ownership: tauri::State<'_, VoiceOwner>,
    owner: String,
) -> Result<StudioVoiceResult, String> {
    ownership.lock().unwrap().stop(&owner)?;
    let dictation = state.inner().clone();
    let ownership = ownership.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let result = dictation.stop_and_transcribe_with_audio();
        let _ = ownership.lock().unwrap().finish_direct(&owner);
        let captured = result?;
        use base64::Engine as _;
        let audio_b64 = if captured.audio_bytes.is_empty() {
            String::new()
        } else {
            base64::engine::general_purpose::STANDARD.encode(&captured.audio_bytes)
        };
        Ok(StudioVoiceResult {
            text: captured.text,
            audio_b64,
            audio_ext: captured.audio_ext.to_owned(),
            duration_ms: captured.duration_ms,
            status: voice_input_status(&dictation, &ownership),
        })
    })
    .await
    .map_err(|e| format!("Studio dictation stopped unexpectedly: {e}"))?
}

#[derive(Serialize)]
struct VoiceResult { id: u64, text: Option<String>, error: Option<String> }
#[tauri::command]
fn dictation_result(ownership: tauri::State<VoiceOwner>, owner: String) -> Result<VoiceResult, String> {
    let (id, result) = ownership.lock().unwrap().result(&owner)?;
    Ok(match result { Ok(text) => VoiceResult {id,text:Some(text),error:None}, Err(error) => VoiceResult {id,text:None,error:Some(error)} })
}
#[tauri::command]
fn acknowledge_dictation_result(ownership: tauri::State<VoiceOwner>, owner: String, id: u64) -> Result<(), String> {
    ownership.lock().unwrap().acknowledge(&owner,id)
}
#[tauri::command]
fn cancel_dictation(state: tauri::State<Arc<Dictation>>, ownership: tauri::State<VoiceOwner>, owner: String) -> Result<(), String> {
    let mut lock = ownership.lock().unwrap();
    lock.cancel(&owner)?;
    state.cancel();
    Ok(())
}

#[tauri::command]
fn list_dictation_models(state: tauri::State<Arc<Dictation>>) -> Vec<WhisperModelStatus> {
    state.available_models()
}

#[tauri::command]
fn set_dictation_model(
    state: tauri::State<Arc<Dictation>>,
    ownership: tauri::State<VoiceOwner>,
    model_id: String,
) -> Result<VoiceInputStatus, String> {
    let lock = ownership.lock().unwrap();
    lock.idle()?;
    state.set_model(&model_id)?;
    drop(lock);
    Ok(voice_input_status(&state, &ownership))
}

#[tauri::command]
fn set_dictation_language(
    state: tauri::State<Arc<Dictation>>,
    ownership: tauri::State<VoiceOwner>,
    language: String,
) -> Result<VoiceInputStatus, String> {
    state.set_language(&language)?;
    Ok(voice_input_status(&state, &ownership))
}

#[tauri::command]
async fn download_dictation_model(
    app: tauri::AppHandle,
    state: tauri::State<'_, Arc<Dictation>>,
    ownership: tauri::State<'_, VoiceOwner>,
    model_id: Option<String>,
) -> Result<VoiceInputStatus, String> {
    let dictation = state.inner().clone();
    let ownership = ownership.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let on_progress = |progress: DownloadProgress| {
            let _ = app.emit("dictation-download-progress", progress);
        };
        if let Some(id) = model_id.as_deref().filter(|s| !s.trim().is_empty()) {
            dictation.install_model_with_progress(id, on_progress)?;
        } else {
            dictation.install_default_model_with_progress(on_progress)?;
        }
        Ok::<VoiceInputStatus, String>(voice_input_status(&dictation, &ownership))
    })
    .await
    .map_err(|e| format!("Voice model download stopped unexpectedly: {e}"))?
}

#[tauri::command]
fn cancel_dictation_model_download(state: tauri::State<Arc<Dictation>>) {
    state.cancel_model_download();
}

#[tauri::command]
async fn verify_dictation_model(
    state: tauri::State<'_, Arc<Dictation>>,
    ownership: tauri::State<'_, VoiceOwner>,
    model_id: Option<String>,
) -> Result<VoiceInputStatus, String> {
    let dictation = state.inner().clone();
    let ownership = ownership.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        if let Some(id) = model_id.as_deref().filter(|s| !s.trim().is_empty()) {
            dictation.verify_model(id)?;
        } else {
            dictation.verify_default_model()?;
        }
        Ok::<VoiceInputStatus, String>(voice_input_status(&dictation, &ownership))
    })
    .await
    .map_err(|e| format!("Voice model verification stopped unexpectedly: {e}"))?
}

#[tauri::command]
fn mark_dictation_test_passed(
    state: tauri::State<Arc<Dictation>>,
    ownership: tauri::State<'_, VoiceOwner>,
    owner: String, id: u64,
) -> Result<VoiceInputStatus, String> {
    let lock = ownership.lock().unwrap();
    let (result_id, result) = lock.result(&owner)?;
    if owner != "settings:voice-test" || result_id != id || result?.trim().is_empty() {
        return Err("Complete this microphone test before marking it ready.".into());
    }
    state.mark_test_passed()?;
    drop(lock);
    Ok(voice_input_status(&state, &ownership))
}

#[tauri::command]
fn delete_dictation_model(
    state: tauri::State<Arc<Dictation>>,
    ownership: tauri::State<VoiceOwner>,
    model_id: Option<String>,
) -> Result<VoiceInputStatus, String> {
    let lock = ownership.lock().unwrap();
    lock.idle()?;
    if let Some(id) = model_id.as_deref().filter(|s| !s.trim().is_empty()) {
        state.delete_model(id)?;
    } else {
        state.delete_default_model()?;
    }
    drop(lock);
    Ok(voice_input_status(&state, &ownership))
}

/// Instantaneous mic loudness (0..1) while a dictation is recording — the composer polls
/// this to draw a real input-driven waveform instead of decorative bars (owner catch,
/// DMG #28 walkthrough).
#[tauri::command]
fn dictation_level(state: tauri::State<Arc<Dictation>>) -> f32 {
    state.input_level()
}

fn show_main(app: &tauri::AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.unminimize();
        let _ = w.show();
        let _ = w.set_focus();
    }
}

pub fn run() {
    let context = tauri::generate_context!();
    // The Tauri packaging override sets both the bundle and compiled context identifier.
    // Refuse an unscoped rehearsal before Tauri, the sidecar or any state files start.
    #[cfg(target_os = "macos")]
    let rehearsal = if context.config().identifier == rehearsal_scope::IDENTIFIER {
        match rehearsal_environment() {
            Ok(scope) => Some(scope),
            Err(reason) => {
                eprintln!("KDNA Work rehearsal did not start ({reason}).");
                std::process::exit(78);
            }
        }
    } else {
        None
    };
    #[cfg(target_os = "macos")]
    let state = rehearsal
        .as_ref()
        .map(|scope| scope.state.clone())
        .unwrap_or_else(state_dir);
    #[cfg(not(target_os = "macos"))]
    let state = state_dir();

    let port = free_port();
    let api_token = launch_token();
    let http = format!("http://127.0.0.1:{port}");
    let ws = format!("ws://127.0.0.1:{port}");
    // Debug-format yields a quoted JS string literal.
    let inject = format!(
        "window.__COWORKER_HTTP__={http:?};window.__COWORKER_WS__={ws:?};window.__COWORKER_API_TOKEN__={api_token:?};window.__OCW_PLATFORM__={:?};",
        std::env::consts::OS
    );

    tauri::Builder::default()
        .manage(DesktopStateDir(state))
        .manage(os_auth::AuthSecret(api_token.clone()))
        .manage(kdna_file_io::KdnaFileState::default())
        // MUST be the first plugin: when a second launch happens (e.g. the user relaunches
        // while the window is closed-to-tray, or double-clicks a `.kdna` file on Windows/Linux),
        // this fires in the ALREADY-running instance to stage any `.kdna` arguments, surface its
        // healthy window, and let the second process exit before it can spawn a duplicate sidecar.
        .plugin(tauri_plugin_single_instance::init(|app, argv, cwd| {
            let base = if cwd.is_empty() {
                None
            } else {
                Some(Path::new(&cwd))
            };
            let kdna_paths = kdna_file_io::collect_cli_kdna_paths(
                argv.iter().skip(1).map(std::ffi::OsString::from),
                base,
            );
            if !kdna_paths.is_empty() {
                if let Some(state) = app.try_state::<kdna_file_io::KdnaFileState>() {
                    let staged = state.stage_pending_paths(&kdna_paths, "single-instance");
                    if !staged.is_empty() {
                        let _ = app.emit("kdna:pending-open", &staged);
                    }
                }
            }
            show_main(app);
        }))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_autostart::init(
            tauri_plugin_autostart::MacosLauncher::LaunchAgent,
            None,
        ))
        // Self-controlled auto-update (A1): the plugin provides the check/verify/
        // install machinery; the channel + feed are ours (see src/updater.rs).
        .plugin(tauri_plugin_updater::Builder::new().build())
        // System-wide Quick Capture hotkey (`⌘⇧Space` / `Ctrl+Shift+Space`), active even
        // when unfocused or hidden to the system tray.
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(|app, _shortcut, event| {
                    if event.state() == tauri_plugin_global_shortcut::ShortcutState::Pressed {
                        trigger_quick_ask(app);
                    }
                })
                .build(),
        )
        .invoke_handler(tauri::generate_handler![
            updater::check_for_update,
            updater::apply_update,
            updater::current_update_channel,
            os_auth::authenticate_os_user,
            pick_folder,
            pick_file,
            get_autostart,
            set_autostart,
            get_keep_awake,
            set_keep_awake,
            set_tray_language,
            start_window_drag,
            get_dictation_status,
            list_dictation_models,
            set_dictation_model,
            set_dictation_language,
            start_dictation,
            stop_dictation,
            stop_studio_dictation,
            dictation_result,
            acknowledge_dictation_result,
            cancel_dictation,
            download_dictation_model,
            cancel_dictation_model_download,
            verify_dictation_model,
            mark_dictation_test_passed,
            delete_dictation_model,
            dictation_level,
            terminal::terminal_spawn,
            terminal::terminal_write,
            terminal::terminal_resize,
            terminal::terminal_kill,
            kdna_file_io::take_pending_open_kdna,
            kdna_file_io::claim_kdna_dialog,
            kdna_file_io::read_claimed_kdna_bytes,
            kdna_file_io::release_kdna_selection,
            kdna_file_io::save_kdna_original,
            kdna_file_io::list_bundled_samples,
            kdna_file_io::select_bundled_sample,
            kdna_file_io::list_recent_kdna_assets,
            kdna_file_io::record_recent_kdna_asset,
            kdna_file_io::remove_recent_kdna_asset,
        ])
        .setup(move |app| {
            let desktop_state = &app.state::<DesktopStateDir>().inner().0;
            // Stage any `.kdna` file paths passed on cold launch argv before the webview mounts;
            // the SPA drains them via `take_pending_open_kdna` once mounted.
            let cli_kdna_paths = kdna_file_io::collect_cli_kdna_paths(
                std::env::args_os().skip(1),
                std::env::current_dir().ok().as_deref(),
            );
            if !cli_kdna_paths.is_empty() {
                let state = app.state::<kdna_file_io::KdnaFileState>();
                let _ = state.stage_pending_paths(&cli_kdna_paths, "cli-launch");
            }

            // 1. Start and supervise the sidecar using this launch's command each time.
            let mut server_cmd = Command::new(server_bin());
            server_cmd
                .args(["--host", "127.0.0.1", "--port", &port.to_string()])
                // The sidecar self-exits if we die abruptly (dev-watcher restart, crash) —
                // belt-and-suspenders alongside the RunEvent::ExitRequested kill below.
                // The explicit PID matters: under PyInstaller onefile the python process is a
                // *grandchild* (bootloader in between), so getppid() never points at us and a
                // reparenting check alone leaks both processes on quit.
                .env("COWORKER_EXIT_WITH_PARENT", "1")
                .env("COWORKER_PARENT_PID", std::process::id().to_string())
                .env("COWORKER_API_TOKEN", &api_token)
                // This GUI app has no console, so a console-subsystem child would inherit
                // invalid std handles and crash a few seconds in when uvicorn writes its logs
                // (the "Starting coworker…" freeze on Windows). Hand it real handles: the
                // server's output goes to a log file so field issues are debuggable at all
                // ("relay off, no messages" was undiagnosable with everything on /dev/null).
                // One file per launch, previous run kept as .old.
                .stdin(Stdio::null());
            #[cfg(target_os = "macos")]
            if let Some(scope) = &rehearsal {
                server_cmd
                    .env("COWORKER_STATE_DIR", &scope.state)
                    .env("COWORKER_LIBRARY_DIR", &scope.library)
                    .env("KDNWORK_WALL_VAULT", "file")
                    .env_remove("KDNWORK_WALL_VAULT_FILE");
            }
            match server_log_file(desktop_state) {
                Some(log) => {
                    if let Ok(err_clone) = log.try_clone() {
                        server_cmd
                            .stdout(Stdio::from(log))
                            .stderr(Stdio::from(err_clone));
                    } else {
                        server_cmd.stdout(Stdio::from(log)).stderr(Stdio::null());
                    }
                }
                None => {
                    server_cmd.stdout(Stdio::null()).stderr(Stdio::null());
                }
            }
            // CREATE_NO_WINDOW: the sidecar is a console binary; without this a console window
            // would flash when the GUI app spawns it on Windows.
            #[cfg(windows)]
            {
                use std::os::windows::process::CommandExt;
                server_cmd.creation_flags(0x0800_0000);
            }
            app.manage(ServerProcess::start(
                move || server_cmd.spawn(),
                sidecar_watch::RestartPolicy::default(),
            ));

            // 1b. macOS sleep/wake observer: notify the local sidecar (`POST /v1/channels/wake`)
            // when the Mac wakes so Feishu WS / Telegram long-poll / Slack Socket reconnect right away.
            if let Some(wake_guard) = wake_observer::install(port, api_token.clone()) {
                app.manage(wake_guard);
            }

            // Restore keep-awake from the last session.
            let ka = if read_keep_awake_pref(desktop_state) {
                start_keep_awake()
            } else {
                None
            };
            app.manage(KeepAwake(Mutex::new(ka)));
            // Voice recordings are transient; only the explicitly installed local Whisper model
            // lives in the existing application state directory.
            app.manage(Arc::new(Dictation::new(desktop_state.join("models"))));
            app.manage(Arc::new(Mutex::new(DictationOwner::default())));
            // 终端 (D32): every pty this run opens, so teardown can end them all. The pty is a
            // real local shell with the user's own authority — see `terminal.rs` for the
            // boundaries that DO hold (login shell, space root, dies with the app, output goes
            // to the webview and nowhere else).
            app.manage(terminal::TerminalState::default());

            // 2. Build the window, injecting the sidecar endpoints before the SPA loads.
            //    Overlay title bar (macOS): traffic lights float over the edge-to-edge UI.
            let mut builder =
                WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                    .title("KDNA Work")
                    .inner_size(1360.0, 900.0)
                    .min_inner_size(980.0, 640.0)
                    // Let the WEBVIEW receive OS file drags: Tauri's own drag-drop handler
                    // otherwise intercepts them, so the composer's HTML5 onDrop (attach by
                    // dragging a file in) never fired in the desktop shell — browser dev
                    // worked, DMGs didn't. main.tsx guards against drops outside the
                    // composer navigating the page.
                    .disable_drag_drop_handler()
                    .initialization_script(&inject);
            #[cfg(target_os = "macos")]
            {
                builder = builder
                    .title_bar_style(tauri::TitleBarStyle::Overlay)
                    .hidden_title(true)
                    // Nudge the traffic lights down + in so they sit vertically centered in a
                    // roomier top strip, aligned with the sidebar toggle and title rather than
                    // jammed against the top edge.
                    .traffic_light_position(tauri::LogicalPosition::new(19.0, 24.0));
            }
            let win = builder.build()?;

            // Close-to-tray: hide instead of quitting so the sidecar keeps running.
            let w = win.clone();
            win.on_window_event(move |event| {
                if let WindowEvent::CloseRequested { api, .. } = event {
                    let _ = w.hide();
                    api.prevent_close();
                }
            });

            // 3. System tray: Quick Ask / Open / Settings / Quit.
            // Initialized from the OS locale and updated live via `set_tray_language`
            // whenever the UI switches between English and Simplified Chinese.
            let (quick_ask_label, open_label, settings_label, quit_label) =
                tray_labels(os_prefers_zh());
            let quick_ask_i =
                MenuItem::with_id(app, "quick-ask", quick_ask_label, true, None::<&str>)?;
            let open_i = MenuItem::with_id(app, "open", open_label, true, None::<&str>)?;
            let settings_i = MenuItem::with_id(app, "settings", settings_label, true, None::<&str>)?;
            let quit_i = MenuItem::with_id(app, "quit", quit_label, true, None::<&str>)?;
            app.manage(TrayItems {
                quick_ask: quick_ask_i.clone(),
                open: open_i.clone(),
                settings: settings_i.clone(),
                quit: quit_i.clone(),
            });
            let menu = Menu::with_items(app, &[&quick_ask_i, &open_i, &settings_i, &quit_i])?;

            // A monochrome template icon (black + alpha, raw RGBA 44×44) so the menu bar tints
            // it for light/dark automatically — not the full-color app icon.
            let tray_icon = tauri::image::Image::new(include_bytes!("../icons/tray.rgba"), 44, 44);
            TrayIconBuilder::new()
                .tooltip("KDNA Work")
                .icon(tray_icon)
                .icon_as_template(true)
                .menu(&menu)
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "quick-ask" => trigger_quick_ask(app),
                    "open" => show_main(app),
                    "settings" => {
                        show_main(app);
                        if let Some(w) = app.get_webview_window("main") {
                            let _ = w.eval(
                                "window.dispatchEvent(new CustomEvent('coworker:open-settings'))",
                            );
                        }
                    }
                    "quit" => app.exit(0),
                    _ => {}
                })
                .build(app)?;

            // 3b. Register system-wide global shortcut (`CommandOrControl+Shift+Space` by default,
            // configurable via `desktop.json` `quick_ask_shortcut` or `KDNAWORK_QUICK_ASK_SHORTCUT`).
            // Failure to grab a taken hotkey is logged, never fatal to desktop startup.
            {
                use tauri_plugin_global_shortcut::GlobalShortcutExt;
                let shortcut_spec = read_quick_ask_shortcut_pref(desktop_state);
                if let Err(err) = app.global_shortcut().register(shortcut_spec.as_str()) {
                    eprintln!(
                        "[kdna-work] global shortcut {shortcut_spec:?} could not be registered: {err}"
                    );
                }
            }

            // 4. Auto-update: check this build's channel feed a few seconds in
            //    (deferred so startup isn't slowed by the network round-trip).
            updater::spawn_auto_check(app.handle());

            Ok(())
        })
        .build(context)
        .expect("error while building the kdna work desktop app")
        .run(|app, event| {
            // macOS/iOS: a file opened from Finder — "Open With ▸ kdna work" or a
            // double-click on a `.kdna` (the type declared in tauri.conf.json
            // bundle.fileAssociations) — arrives as an Apple Event, not as argv.
            // Forward the paths to the SPA, which shows the received-file notice.
            // Nothing is validated, installed or activated here: activation is
            // user-confirmed by contract (a third-party asset must never be
            // activated silently), so the app only surfaces what arrived.
            #[cfg(any(target_os = "macos", target_os = "ios"))]
            if let RunEvent::Opened { urls } = &event {
                let kdna_paths = kdna_file_io::collect_opened_kdna_urls(urls);
                if !kdna_paths.is_empty() {
                    let staged = if let Some(state) = app.try_state::<kdna_file_io::KdnaFileState>() {
                        state.stage_pending_paths(&kdna_paths, "os-opened")
                    } else {
                        Vec::new()
                    };
                    show_main(app);
                    // Cold-start events emitted before the SPA subscribes are drained via
                    // `take_pending_open_kdna`; hot launches receive `kdna:pending-open`
                    // immediately with sanitized opaque `selection_id` leases only.
                    if !staged.is_empty() {
                        let _ = app.emit("kdna:pending-open", &staged);
                    }
                }
            }
            // Also on Exit: belt-and-suspenders in case a quit path reaches teardown without
            // a preceding ExitRequested (observed with macOS Cmd+Q under the tray setup).
            if matches!(event, RunEvent::ExitRequested { .. } | RunEvent::Exit) {
                if let Some(state) = app.try_state::<ServerProcess>() {
                    state.shutdown();
                }
                if let Some(state) = app.try_state::<kdna_file_io::KdnaFileState>() {
                    state.clear();
                }
                if let Some(state) = app.try_state::<KeepAwake>() {
                    // Dropping the guard releases the hold (caffeinate kill / execution-state clear).
                    drop(state.0.lock().unwrap().take());
                }
                // 终端: the promise is "it dies with the app". Kill every pty (and its process
                // group) here, before the process goes away — never leave a shell running.
                if let Some(state) = app.try_state::<terminal::TerminalState>() {
                    state.kill_all();
                }
            }
        });
}

//! Safe `.kdna` file staging, opaque `selection_id` byte leases, and atomic original export.
//!
//! Security boundaries:
//! - The webview never gains arbitrary host filesystem read access. OS-opened files
//!   (`RunEvent::Opened`, cold-start CLI argv, `single_instance` forwarded argv) and
//!   dialog-picked files are validated and registered behind opaque `selection_id` tokens
//!   whose serialized metadata contains zero host directory paths.
//! - Every file intake validates the `.kdna` extension (case-insensitive), refuses symlinks
//!   and directories (including `O_NOFOLLOW` on Unix to close symlink races), and enforces
//!   `1 <= bytes <= MAX_FILE_BYTES` (16 MiB).
//! - Leases expire after 24 hours (`LEASE_DURATION`), and all in-memory bytes are cleared on
//!   app exit or explicit release.
//! - Original export (`write_atomic_original`) refuses symlink/directory destinations, writes
//!   a unique sibling `.tmp` file with `create_new(true)`, calls `sync_all()`, re-checks the
//!   destination for TOCTOU symlink/dir replacement, and atomically renames into place.

use std::collections::HashMap;
use std::ffi::OsString;
use std::fs;
use std::io::{Read, Write};
use std::path::{Component, Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use base64::engine::general_purpose::STANDARD;
use base64::Engine as _;
use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Manager, WebviewWindow};
use tauri_plugin_dialog::{DialogExt, FilePath};
use uuid::Uuid;

/// Hard upper bound for a `.kdna` file read or exported through the desktop shell (16 MiB).
pub const MAX_FILE_BYTES: usize = 16 * 1024 * 1024;
/// Maximum number of OS-opened `.kdna` files buffered in `pending_open` at one time.
pub const MAX_PENDING_OPEN: usize = 32;
/// Maximum number of `.kdna` files accepted from one native open dialog.
pub const MAX_DIALOG_FILES: usize = 32;
/// Maximum number of active in-memory `.kdna` byte leases.
pub const MAX_ACTIVE_LEASES: usize = 128;
/// Lease lifetime for a claimed `.kdna` selection (24 hours).
pub const LEASE_DURATION: Duration = Duration::from_secs(24 * 60 * 60);

/// Pinned SHA-256 digests for the bundled bilingual KDNA Whitepaper 2.2.1 editions.
pub const WHITEPAPER_ZH_SLUG: &str = "kdna-whitepaper";
pub const WHITEPAPER_EN_SLUG: &str = "kdna-whitepaper-en";
pub const WHITEPAPER_ZH_SHA256: &str =
    "sha256:3173893dccceea709fcc646ccdb53431c3d706644056c92a102d2cdbaf7f552a";
pub const WHITEPAPER_EN_SHA256: &str =
    "sha256:9c9ea5fd8228679e2ada5b19cad01a22f1d756d313582e0d27985da910c65ef3";

const RECENT_ASSETS_DIR: &str = "recent-assets";
const RECENT_ASSETS_INDEX: &str = "index.json";
const MAX_RECENT_ASSETS: usize = 48;
const MAX_RECENT_INDEX_BYTES: usize = 128 * 1024;

const SELECTION_PREFIX: &str = "kdna-sel-";
const MAX_FILENAME_CHARS: usize = 160;

#[derive(Clone)]
struct LeasedKdnaFile {
    file_name: String,
    extension: String,
    bytes: Vec<u8>,
    sha256: String,
    modified_at_ms: Option<u64>,
    source: String,
    created_at: Instant,
    expires_at: Instant,
    expires_at_ms: u64,
}

#[derive(Default)]
struct InnerState {
    generation: u64,
    serial: u64,
    dialog_open: bool,
    leases: HashMap<String, LeasedKdnaFile>,
    pending_open: Vec<ClaimedKdnaFile>,
}

/// Thread-safe state managed by Tauri for `.kdna` open queues and opaque byte leases.
#[derive(Clone, Default)]
pub struct KdnaFileState(Arc<Mutex<InnerState>>);

/// Sanitized descriptor returned to the webview for an OS-opened, dialog-picked, or claimed
/// `.kdna` file. Carries zero host filesystem paths.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ClaimedKdnaFile {
    pub selection_id: String,
    pub file_name: String,
    pub size_bytes: usize,
    pub sha256: String,
    pub expires_at_ms: u64,
    pub source: String,
}

/// Path-free metadata bundled alongside base64 container bytes.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SanitizedKdnaMetadata {
    pub file_name: String,
    pub extension: String,
    pub size_bytes: usize,
    pub sha256: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub modified_at_ms: Option<u64>,
    pub source: String,
    pub expires_at_ms: u64,
}

/// Base64 payload + sanitized metadata returned by `read_claimed_kdna_bytes`.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ClaimedKdnaBytes {
    pub selection_id: String,
    pub file_name: String,
    pub size_bytes: usize,
    pub sha256: String,
    pub bytes_base64: String,
    pub expires_at_ms: u64,
    pub metadata: SanitizedKdnaMetadata,
}

/// Result of `save_kdna_original`. Never leaks the host save directory path.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SaveKdnaOriginalResult {
    pub saved: bool,
    pub cancelled: bool,
    pub written_bytes: usize,
    pub file_name: String,
    pub handoff: &'static str,
}

struct DialogGuard {
    state: KdnaFileState,
}

impl Drop for DialogGuard {
    fn drop(&mut self) {
        if let Ok(mut inner) = self.state.0.lock() {
            inner.dialog_open = false;
        }
    }
}

fn now_millis() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis().min(u64::MAX as u128) as u64)
        .unwrap_or(0)
}

fn system_time_to_millis(ts: SystemTime) -> Option<u64> {
    ts.duration_since(UNIX_EPOCH)
        .ok()
        .map(|d| d.as_millis().min(u64::MAX as u128) as u64)
}

/// Minimal FIPS 180-4 SHA-256 so the desktop shell needs no extra Cargo crate.
pub(crate) fn sha256_prefixed(data: &[u8]) -> String {
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4,
        0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe,
        0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f,
        0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
        0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
        0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
        0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116,
        0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
        0xc67178f2,
    ];
    let mut h: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
        0x5be0cd19,
    ];
    let bit_len = (data.len() as u64).wrapping_mul(8);
    let mut padded = Vec::with_capacity(((data.len() + 9 + 63) / 64) * 64);
    padded.extend_from_slice(data);
    padded.push(0x80);
    while (padded.len() % 64) != 56 {
        padded.push(0);
    }
    padded.extend_from_slice(&bit_len.to_be_bytes());

    let mut w = [0u32; 64];
    for chunk in padded.chunks_exact(64) {
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                chunk[i * 4],
                chunk[i * 4 + 1],
                chunk[i * 4 + 2],
                chunk[i * 4 + 3],
            ]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut hh] = h;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let temp1 = hh
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let temp2 = s0.wrapping_add(maj);

            hh = g;
            g = f;
            f = e;
            e = d.wrapping_add(temp1);
            d = c;
            c = b;
            b = a;
            a = temp1.wrapping_add(temp2);
        }
        h[0] = h[0].wrapping_add(a);
        h[1] = h[1].wrapping_add(b);
        h[2] = h[2].wrapping_add(c);
        h[3] = h[3].wrapping_add(d);
        h[4] = h[4].wrapping_add(e);
        h[5] = h[5].wrapping_add(f);
        h[6] = h[6].wrapping_add(g);
        h[7] = h[7].wrapping_add(hh);
    }

    let mut out = String::with_capacity(7 + 64);
    out.push_str("sha256:");
    for word in h {
        use std::fmt::Write as _;
        let _ = write!(&mut out, "{word:08x}");
    }
    out
}

fn has_kdna_extension(path: &Path) -> bool {
    path.extension()
        .and_then(|ext| ext.to_str())
        .is_some_and(|ext| ext.eq_ignore_ascii_case("kdna"))
}

fn sanitize_kdna_file_name(raw: Option<&str>, fallback: &str) -> String {
    let base = raw
        .and_then(|s| s.rsplit(['/', '\\']).next())
        .map(str::trim)
        .unwrap_or("");
    let cleaned: String = base
        .chars()
        .filter(|c| !c.is_control() && *c != '/' && *c != '\\' && *c != '\0')
        .take(MAX_FILENAME_CHARS)
        .collect();
    let cleaned = cleaned.trim().trim_matches('.');
    if cleaned.is_empty() || cleaned.contains("..") {
        return fallback.to_owned();
    }
    if cleaned.to_ascii_lowercase().ends_with(".kdna") && cleaned.len() > 5 {
        cleaned.to_owned()
    } else {
        format!("{cleaned}.kdna")
    }
}

fn is_macos_system_root_symlink(prefix: &Path) -> bool {
    #[cfg(target_os = "macos")]
    {
        if let Ok(target) = fs::read_link(prefix) {
            return matches!(
                (prefix.to_str(), target.to_str()),
                (Some("/tmp"), Some("private/tmp") | Some("/private/tmp"))
                    | (Some("/var"), Some("private/var") | Some("/private/var"))
                    | (Some("/etc"), Some("private/etc") | Some("/private/etc"))
            );
        }
        false
    }
    #[cfg(not(target_os = "macos"))]
    {
        let _ = prefix;
        false
    }
}

/// Reject any symlink component or parent-traversal segment in `path`'s ancestor chain.
/// On macOS, only canonical root system links (`/tmp`, `/var`, `/etc` -> `/private/...`)
/// are exempt so user temp/home paths work while intermediate attacker symlinks fail closed.
fn reject_ancestor_symlinks(path: &Path, err_code: &str) -> Result<(), String> {
    let Some(parent) = path.parent() else {
        return Ok(());
    };
    let mut cursor = PathBuf::new();
    for comp in parent.components() {
        match comp {
            Component::ParentDir => return Err(err_code.to_owned()),
            Component::CurDir => continue,
            Component::Prefix(p) => cursor.push(p.as_os_str()),
            Component::RootDir => cursor.push(comp.as_os_str()),
            Component::Normal(seg) => {
                cursor.push(seg);
                if let Ok(meta) = fs::symlink_metadata(&cursor) {
                    if meta.file_type().is_symlink() && !is_macos_system_root_symlink(&cursor) {
                        return Err(err_code.to_owned());
                    }
                }
            }
        }
    }
    Ok(())
}

fn is_regular_non_symlink_kdna(path: &Path) -> bool {
    if !has_kdna_extension(path) {
        return false;
    }
    if reject_ancestor_symlinks(path, "kdna.symlink-refused").is_err() {
        return false;
    }
    match fs::symlink_metadata(path) {
        Ok(meta) => meta.is_file() && !meta.file_type().is_symlink(),
        Err(_) => false,
    }
}

/// Filter OS CLI / single-instance arguments strictly to existing, non-symlink `.kdna` files.
pub fn collect_cli_kdna_paths<I: IntoIterator<Item = OsString>>(
    args: I,
    base_cwd: Option<&Path>,
) -> Vec<PathBuf> {
    let mut out = Vec::new();
    for arg in args {
        let Some(raw) = arg.to_str() else {
            continue;
        };
        let trimmed = raw.trim();
        if trimmed.is_empty() || trimmed.starts_with('-') || trimmed.contains('\0') {
            continue;
        }
        let candidate = if let Ok(url) = url::Url::parse(trimmed) {
            if url.scheme() == "file" {
                match url.to_file_path() {
                    Ok(p) => p,
                    Err(()) => continue,
                }
            } else {
                continue;
            }
        } else {
            let p = PathBuf::from(trimmed);
            if p.is_absolute() {
                p
            } else if let Some(cwd) = base_cwd {
                cwd.join(p)
            } else {
                p
            }
        };
        if is_regular_non_symlink_kdna(&candidate) {
            out.push(candidate);
        }
    }
    out
}

/// Filter `RunEvent::Opened` URLs strictly to existing, non-symlink `.kdna` files.
pub fn collect_opened_kdna_urls(urls: &[url::Url]) -> Vec<PathBuf> {
    urls.iter()
        .filter(|u| u.scheme() == "file")
        .filter_map(|u| u.to_file_path().ok())
        .filter(|p| is_regular_non_symlink_kdna(p))
        .collect()
}

fn open_regular_no_follow(path: &Path) -> Result<fs::File, String> {
    let mut opts = fs::OpenOptions::new();
    opts.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.custom_flags(libc::O_NOFOLLOW);
    }
    opts.open(path).map_err(|err| {
        #[cfg(unix)]
        if err.raw_os_error() == Some(libc::ELOOP) {
            return "kdna.symlink-refused".to_owned();
        }
        let _ = err;
        "kdna.file-unavailable".to_owned()
    })
}

fn validate_and_read_kdna_path(
    path: &Path,
    source: &str,
    lease_duration: Duration,
) -> Result<LeasedKdnaFile, String> {
    if path.as_os_str().is_empty() || path.to_string_lossy().contains('\0') {
        return Err("kdna.invalid-path".to_owned());
    }
    if !has_kdna_extension(path) {
        return Err("kdna.invalid-extension".to_owned());
    }
    reject_ancestor_symlinks(path, "kdna.symlink-refused")?;
    let meta = fs::symlink_metadata(path).map_err(|_| "kdna.file-unavailable".to_owned())?;
    if meta.file_type().is_symlink() {
        return Err("kdna.symlink-refused".to_owned());
    }
    if meta.is_dir() {
        return Err("kdna.directory-refused".to_owned());
    }
    if !meta.is_file() {
        return Err("kdna.file-unavailable".to_owned());
    }
    if meta.len() == 0 {
        return Err("kdna.file-empty".to_owned());
    }
    if meta.len() > MAX_FILE_BYTES as u64 {
        return Err("kdna.file-size-limit".to_owned());
    }

    let file = open_regular_no_follow(path)?;
    let fmeta = file.metadata().map_err(|_| "kdna.file-unavailable".to_owned())?;
    if !fmeta.is_file() {
        return Err("kdna.file-unavailable".to_owned());
    }

    let mut bytes = Vec::with_capacity(meta.len().min(MAX_FILE_BYTES as u64) as usize);
    file.take((MAX_FILE_BYTES + 1) as u64)
        .read_to_end(&mut bytes)
        .map_err(|_| "kdna.file-unavailable".to_owned())?;
    if bytes.is_empty() {
        return Err("kdna.file-empty".to_owned());
    }
    if bytes.len() > MAX_FILE_BYTES {
        return Err("kdna.file-size-limit".to_owned());
    }

    let file_name = sanitize_kdna_file_name(
        path.file_name().and_then(|n| n.to_str()),
        "opened.kdna",
    );
    let extension = path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("kdna")
        .to_ascii_lowercase();
    let sha256 = sha256_prefixed(&bytes);
    let modified_at_ms = fmeta.modified().ok().and_then(system_time_to_millis);
    let created_at = Instant::now();
    let expires_at = created_at + lease_duration;
    let ttl_ms = lease_duration.as_millis().min(u64::MAX as u128) as u64;
    let expires_at_ms = now_millis().saturating_add(ttl_ms);

    Ok(LeasedKdnaFile {
        file_name,
        extension,
        bytes,
        sha256,
        modified_at_ms,
        source: source.to_owned(),
        created_at,
        expires_at,
        expires_at_ms,
    })
}

fn next_selection_id(inner: &mut InnerState) -> String {
    inner.serial = inner.serial.wrapping_add(1);
    format!(
        "{SELECTION_PREFIX}{}-{}-{}",
        inner.generation,
        inner.serial,
        Uuid::new_v4().simple()
    )
}

fn purge_expired(inner: &mut InnerState, now: Instant) {
    inner.leases.retain(|_, entry| now < entry.expires_at);
    inner
        .pending_open
        .retain(|item| inner.leases.contains_key(&item.selection_id));
}

fn insert_lease(inner: &mut InnerState, leased: LeasedKdnaFile) -> ClaimedKdnaFile {
    let now = Instant::now();
    purge_expired(inner, now);
    while inner.leases.len() >= MAX_ACTIVE_LEASES {
        let oldest = inner
            .leases
            .iter()
            .min_by_key(|(_, v)| v.created_at)
            .map(|(k, _)| k.clone());
        match oldest {
            Some(key) => {
                inner.leases.remove(&key);
                inner.pending_open.retain(|item| item.selection_id != key);
            }
            None => break,
        }
    }
    let selection_id = next_selection_id(inner);
    let summary = ClaimedKdnaFile {
        selection_id: selection_id.clone(),
        file_name: leased.file_name.clone(),
        size_bytes: leased.bytes.len(),
        sha256: leased.sha256.clone(),
        expires_at_ms: leased.expires_at_ms,
        source: leased.source.clone(),
    };
    inner.leases.insert(selection_id, leased);
    summary
}

impl KdnaFileState {
    /// Stage valid `.kdna` paths into the opaque lease table and `pending_open` handover queue.
    pub fn stage_pending_paths(&self, paths: &[PathBuf], source: &str) -> Vec<ClaimedKdnaFile> {
        self.stage_pending_paths_with_ttl(paths, source, LEASE_DURATION)
    }

    pub(crate) fn stage_pending_paths_with_ttl(
        &self,
        paths: &[PathBuf],
        source: &str,
        lease_duration: Duration,
    ) -> Vec<ClaimedKdnaFile> {
        let mut ready = Vec::new();
        for path in paths.iter().take(MAX_PENDING_OPEN) {
            if let Ok(leased) = validate_and_read_kdna_path(path, source, lease_duration) {
                ready.push(leased);
            }
        }
        if ready.is_empty() {
            return Vec::new();
        }
        let mut inner = self.0.lock().unwrap();
        let mut staged = Vec::with_capacity(ready.len());
        for leased in ready {
            let summary = insert_lease(&mut inner, leased);
            staged.push(summary);
        }
        inner.pending_open.extend(staged.iter().cloned());
        if inner.pending_open.len() > MAX_PENDING_OPEN {
            let excess = inner.pending_open.len() - MAX_PENDING_OPEN;
            inner.pending_open.drain(0..excess);
        }
        staged
    }

    /// Drain all currently pending OS-opened `.kdna` selections (called once on SPA mount).
    pub fn take_pending_open(&self) -> Vec<ClaimedKdnaFile> {
        let mut inner = self.0.lock().unwrap();
        purge_expired(&mut inner, Instant::now());
        std::mem::take(&mut inner.pending_open)
    }

    /// Validate a local `.kdna` path and issue a 24-hour opaque `selection_id` lease.
    pub fn claim_path(&self, path: &Path, source: &str) -> Result<ClaimedKdnaFile, String> {
        self.claim_path_with_ttl(path, source, LEASE_DURATION)
    }

    pub(crate) fn claim_path_with_ttl(
        &self,
        path: &Path,
        source: &str,
        lease_duration: Duration,
    ) -> Result<ClaimedKdnaFile, String> {
        let leased = validate_and_read_kdna_path(path, source, lease_duration)?;
        let mut inner = self.0.lock().unwrap();
        Ok(insert_lease(&mut inner, leased))
    }

    /// Stage already-verified in-memory `.kdna` bytes (e.g. SHA-256-verified bundled
    /// Whitepaper editions) behind an opaque `selection_id` lease with zero host paths.
    pub fn stage_verified_bytes(
        &self,
        file_name: &str,
        bytes: Vec<u8>,
        sha256: String,
        source: &str,
    ) -> Result<ClaimedKdnaFile, String> {
        if bytes.is_empty() || bytes.len() > MAX_FILE_BYTES {
            return Err("kdna.file-size-invalid".to_owned());
        }
        let safe_name = sanitize_kdna_file_name(Some(file_name), "asset.kdna");
        let created_at = Instant::now();
        let expires_at = created_at + LEASE_DURATION;
        let expires_at_ms = now_millis().saturating_add(LEASE_DURATION.as_millis() as u64);
        let leased = LeasedKdnaFile {
            file_name: safe_name,
            extension: "kdna".to_owned(),
            bytes,
            sha256,
            modified_at_ms: None,
            source: source.to_owned(),
            created_at,
            expires_at,
            expires_at_ms,
        };
        let mut inner = self.0.lock().unwrap();
        Ok(insert_lease(&mut inner, leased))
    }

    /// Read base64 bytes and sanitized metadata for a previously claimed `selection_id`.
    /// Never accepts raw filesystem paths.
    pub fn read_claimed_bytes(&self, selection_id: &str) -> Result<ClaimedKdnaBytes, String> {
        if !selection_id.starts_with(SELECTION_PREFIX) {
            return Err("kdna.selection-unavailable".to_owned());
        }
        let mut inner = self.0.lock().unwrap();
        let now = Instant::now();
        let expired = inner
            .leases
            .get(selection_id)
            .is_some_and(|entry| now >= entry.expires_at);
        if expired {
            inner.leases.remove(selection_id);
            inner
                .pending_open
                .retain(|item| item.selection_id != selection_id);
            return Err("kdna.selection-expired".to_owned());
        }
        let Some(entry) = inner.leases.get(selection_id).cloned() else {
            return Err("kdna.selection-unavailable".to_owned());
        };
        inner
            .pending_open
            .retain(|item| item.selection_id != selection_id);
        drop(inner);

        let bytes_base64 = STANDARD.encode(&entry.bytes);
        let size_bytes = entry.bytes.len();
        Ok(ClaimedKdnaBytes {
            selection_id: selection_id.to_owned(),
            file_name: entry.file_name.clone(),
            size_bytes,
            sha256: entry.sha256.clone(),
            bytes_base64,
            expires_at_ms: entry.expires_at_ms,
            metadata: SanitizedKdnaMetadata {
                file_name: entry.file_name,
                extension: entry.extension,
                size_bytes,
                sha256: entry.sha256,
                modified_at_ms: entry.modified_at_ms,
                source: entry.source,
                expires_at_ms: entry.expires_at_ms,
            },
        })
    }

    /// Resolve either an active `selection_id` lease or raw base64 `.kdna` bytes for atomic save.
    pub fn resolve_save_payload(
        &self,
        selection_id_or_bytes_b64: &str,
        suggested_filename: Option<&str>,
    ) -> Result<(Vec<u8>, String), String> {
        let trimmed = selection_id_or_bytes_b64.trim();
        if trimmed.is_empty() {
            return Err("kdna.save-payload-empty".to_owned());
        }
        if trimmed.starts_with(SELECTION_PREFIX) {
            let mut inner = self.0.lock().unwrap();
            let now = Instant::now();
            let expired = inner
                .leases
                .get(trimmed)
                .is_some_and(|entry| now >= entry.expires_at);
            if expired {
                inner.leases.remove(trimmed);
                inner.pending_open.retain(|item| item.selection_id != trimmed);
                return Err("kdna.selection-expired".to_owned());
            }
            let Some(entry) = inner.leases.get(trimmed) else {
                return Err("kdna.selection-unavailable".to_owned());
            };
            let bytes = entry.bytes.clone();
            let safe_name = sanitize_kdna_file_name(
                suggested_filename.filter(|s| !s.trim().is_empty()),
                &entry.file_name,
            );
            return Ok((bytes, safe_name));
        }

        let compact: String = trimmed.chars().filter(|c| !c.is_ascii_whitespace()).collect();
        let max_b64_len = ((MAX_FILE_BYTES + 2) / 3) * 4;
        if compact.is_empty() {
            return Err("kdna.save-payload-empty".to_owned());
        }
        if compact.len() > max_b64_len {
            return Err("kdna.file-size-limit".to_owned());
        }
        let bytes = STANDARD
            .decode(compact.as_bytes())
            .map_err(|_| "kdna.save-payload-invalid-base64".to_owned())?;
        if bytes.is_empty() {
            return Err("kdna.file-empty".to_owned());
        }
        if bytes.len() > MAX_FILE_BYTES {
            return Err("kdna.file-size-limit".to_owned());
        }
        let safe_name = sanitize_kdna_file_name(suggested_filename, "export.kdna");
        Ok((bytes, safe_name))
    }

    /// Release one opaque lease early (e.g. when a reader tab closes).
    pub fn release(&self, selection_id: &str) -> bool {
        let mut inner = self.0.lock().unwrap();
        inner
            .pending_open
            .retain(|item| item.selection_id != selection_id);
        inner.leases.remove(selection_id).is_some()
    }

    /// Drop all queued files and active byte leases (called on app teardown).
    pub fn clear(&self) {
        let mut inner = self.0.lock().unwrap();
        inner.generation = inner.generation.wrapping_add(1);
        inner.pending_open.clear();
        inner.leases.clear();
    }

    fn try_begin_dialog(&self) -> Option<(u64, DialogGuard)> {
        let mut inner = self.0.lock().unwrap();
        if inner.dialog_open {
            return None;
        }
        inner.dialog_open = true;
        let gen = inner.generation;
        Some((gen, DialogGuard { state: self.clone() }))
    }

    fn generation(&self) -> u64 {
        self.0.lock().unwrap().generation
    }
}

/// Atomically write original `.kdna` bytes to a user-confirmed destination path.
///
/// Mirrors KDNA Reader `file_io.rs:908-951`: refuses symlink and directory destinations,
/// writes a unique sibling temp file with `create_new(true)`, flushes with `sync_all()`,
/// re-checks destination metadata against TOCTOU replacement, and atomically renames into place.
pub fn write_atomic_original(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    if bytes.is_empty() || bytes.len() > MAX_FILE_BYTES {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            "invalid-export-byte-length",
        ));
    }
    if !has_kdna_extension(path) {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            "kdna.invalid-extension",
        ));
    }
    let parent = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .ok_or_else(|| {
            std::io::Error::new(std::io::ErrorKind::InvalidInput, "missing-parent-dir")
        })?;
    reject_ancestor_symlinks(path, "unsafe-save-destination")
        .map_err(|msg| std::io::Error::new(std::io::ErrorKind::InvalidInput, msg))?;
    if let Ok(meta) = fs::symlink_metadata(path) {
        if meta.file_type().is_symlink() || meta.is_dir() {
            return Err(std::io::Error::new(
                std::io::ErrorKind::InvalidInput,
                "unsafe-save-destination",
            ));
        }
    }
    let temp_path = parent.join(format!(
        ".kdna-save-{}-{}.tmp",
        std::process::id(),
        Uuid::new_v4().simple()
    ));
    let write_res = (|| -> std::io::Result<()> {
        let mut temp_file = fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&temp_path)?;
        temp_file.write_all(bytes)?;
        temp_file.sync_all()?;
        drop(temp_file);
        reject_ancestor_symlinks(path, "unsafe-save-destination")
            .map_err(|msg| std::io::Error::new(std::io::ErrorKind::InvalidInput, msg))?;
        if let Ok(meta) = fs::symlink_metadata(path) {
            if meta.file_type().is_symlink() || meta.is_dir() {
                return Err(std::io::Error::new(
                    std::io::ErrorKind::InvalidInput,
                    "unsafe-save-destination",
                ));
            }
        }
        fs::rename(&temp_path, path)
    })();
    if write_res.is_err() {
        let _ = fs::remove_file(&temp_path);
    }
    write_res
}

fn ensure_main_window(window: &WebviewWindow) -> Result<(), String> {
    if window.label() != "main" {
        return Err("kdna.window-denied".to_owned());
    }
    Ok(())
}

// -- Tauri commands ---------------------------------------------------------------------------

/// Drain OS-opened `.kdna` files queued during cold or hot launch.
/// Returns sanitized opaque `selection_id` records (never raw host paths).
#[tauri::command]
pub fn take_pending_open_kdna(
    window: WebviewWindow,
    state: tauri::State<'_, KdnaFileState>,
) -> Result<Vec<ClaimedKdnaFile>, String> {
    ensure_main_window(&window)?;
    Ok(state.take_pending_open())
}

/// Open the native OS file picker filtered to `.kdna`, validate the selection, and return
/// opaque `selection_id` leases (empty list when cancelled).
#[tauri::command]
pub async fn claim_kdna_dialog(
    window: WebviewWindow,
    state: tauri::State<'_, KdnaFileState>,
) -> Result<Vec<ClaimedKdnaFile>, String> {
    ensure_main_window(&window)?;
    let state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let Some((generation, _guard)) = state.try_begin_dialog() else {
            return Ok(Vec::new());
        };
        let picked = window
            .dialog()
            .file()
            .set_parent(&window)
            .set_title("KDNA Work — Open .kdna")
            .add_filter("KDNA", &["kdna"])
            .blocking_pick_files();
        if state.generation() != generation {
            return Ok(Vec::new());
        }
        let Some(paths) = picked else {
            return Ok(Vec::new());
        };
        if paths.is_empty() {
            return Ok(Vec::new());
        }
        if paths.len() > MAX_DIALOG_FILES {
            return Err("kdna.file-count-limit".to_owned());
        }
        let mut ready = Vec::with_capacity(paths.len());
        for fp in paths {
            let FilePath::Path(path) = fp else {
                return Err("kdna.file-unavailable".to_owned());
            };
            ready.push(validate_and_read_kdna_path(&path, "native-dialog", LEASE_DURATION)?);
        }
        let mut inner = state.0.lock().unwrap();
        if inner.generation != generation {
            return Ok(Vec::new());
        }
        let mut out = Vec::with_capacity(ready.len());
        for leased in ready {
            out.push(insert_lease(&mut inner, leased));
        }
        Ok(out)
    })
    .await
    .map_err(|_| "kdna.dialog-failed".to_owned())?
}

/// Read base64 bytes and sanitized metadata for an active opaque `selection_id` lease.
#[tauri::command]
pub fn read_claimed_kdna_bytes(
    window: WebviewWindow,
    state: tauri::State<'_, KdnaFileState>,
    selection_id: String,
) -> Result<ClaimedKdnaBytes, String> {
    ensure_main_window(&window)?;
    state.read_claimed_bytes(&selection_id)
}

/// Release a previously claimed `selection_id` lease early.
#[tauri::command]
pub fn release_kdna_selection(
    window: WebviewWindow,
    state: tauri::State<'_, KdnaFileState>,
    selection_id: String,
) -> Result<bool, String> {
    ensure_main_window(&window)?;
    Ok(state.release(&selection_id))
}

/// Prompt the user with a native save dialog and atomically write original `.kdna` bytes.
/// Accepts either an active `selection_id` lease or base64-encoded `.kdna` bytes.
#[tauri::command]
pub async fn save_kdna_original(
    window: WebviewWindow,
    state: tauri::State<'_, KdnaFileState>,
    selection_id_or_bytes_b64: String,
    suggested_filename: Option<String>,
) -> Result<SaveKdnaOriginalResult, String> {
    ensure_main_window(&window)?;
    let state = state.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let (bytes, safe_name) = state.resolve_save_payload(
            &selection_id_or_bytes_b64,
            suggested_filename.as_deref(),
        )?;
        let Some((generation, _guard)) = state.try_begin_dialog() else {
            return Ok(SaveKdnaOriginalResult {
                saved: false,
                cancelled: true,
                written_bytes: 0,
                file_name: safe_name,
                handoff: "native-file-save",
            });
        };
        let dest = window
            .dialog()
            .file()
            .set_parent(&window)
            .set_title("KDNA Work — Save .kdna")
            .set_file_name(&safe_name)
            .add_filter("KDNA", &["kdna"])
            .blocking_save_file();
        if state.generation() != generation {
            return Ok(SaveKdnaOriginalResult {
                saved: false,
                cancelled: true,
                written_bytes: 0,
                file_name: safe_name,
                handoff: "native-file-save",
            });
        }
        let Some(FilePath::Path(path)) = dest else {
            return Ok(SaveKdnaOriginalResult {
                saved: false,
                cancelled: true,
                written_bytes: 0,
                file_name: safe_name,
                handoff: "native-file-save",
            });
        };
        write_atomic_original(&path, &bytes).map_err(|_| "kdna.save-failed".to_owned())?;
        let final_name = sanitize_kdna_file_name(
            path.file_name().and_then(|n| n.to_str()),
            &safe_name,
        );
        Ok(SaveKdnaOriginalResult {
            saved: true,
            cancelled: false,
            written_bytes: bytes.len(),
            file_name: final_name,
            handoff: "native-file-save",
        })
    })
    .await
    .map_err(|_| "kdna.save-failed".to_owned())?
}

// -- Bundled bilingual KDNA Whitepaper v1.0.2 samples & sanitized recent-assets ---------------

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct BundledSampleEntry {
    pub slug: String,
    pub title: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub title_en: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub author: Option<String>,
    pub version: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub license: Option<String>,
    pub language: String,
    pub file_name: String,
    #[serde(default)]
    pub featured: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub size_bytes: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub sha256: Option<String>,
}

#[derive(Deserialize)]
struct SampleIndexDocument {
    samples: Vec<BundledSampleEntry>,
}

/// Sanitized recently-opened `.kdna` record persisted in `recent-assets/index.json`.
/// Never stores or returns raw host directory paths.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct RecentKdnaAssetItem {
    pub item_id: String,
    pub title: String,
    pub file_name: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub sample_slug: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub asset_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub version: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub sha256: Option<String>,
    pub last_opened_at: u64,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct RecentAssetsDocument {
    schema: String,
    items: Vec<RecentKdnaAssetItem>,
}

pub fn expected_bundled_sample_sha256(slug: &str) -> Option<&'static str> {
    match slug {
        WHITEPAPER_ZH_SLUG => Some(WHITEPAPER_ZH_SHA256),
        WHITEPAPER_EN_SLUG => Some(WHITEPAPER_EN_SHA256),
        _ => None,
    }
}

fn is_safe_sample_rel_name(name: &str) -> bool {
    !name.is_empty()
        && !name.contains('/')
        && !name.contains('\\')
        && !name.contains("..")
        && !name.contains('\0')
}

pub fn parse_sample_index(raw: &[u8]) -> Vec<BundledSampleEntry> {
    let Ok(doc) = serde_json::from_slice::<SampleIndexDocument>(raw) else {
        return Vec::new();
    };
    doc.samples
        .into_iter()
        .filter(|entry| {
            !entry.slug.trim().is_empty()
                && is_safe_sample_rel_name(&entry.file_name)
                && entry.file_name.to_ascii_lowercase().ends_with(".kdna")
        })
        .map(|mut entry| {
            entry.file_name = sanitize_kdna_file_name(Some(&entry.file_name), "sample.kdna");
            if let Some(expected) = expected_bundled_sample_sha256(&entry.slug) {
                entry.sha256 = Some(expected.to_owned());
            }
            entry
        })
        .collect()
}

/// Verify bundled sample container bytes against ZIP magic, size cap, and pinned SHA-256.
pub fn verify_bundled_sample_bytes(slug: &str, bytes: &[u8]) -> Result<String, String> {
    let expected = expected_bundled_sample_sha256(slug)
        .ok_or_else(|| "kdna.sample-unknown".to_owned())?;
    if bytes.len() < 4 || bytes.len() > MAX_FILE_BYTES || !bytes.starts_with(b"PK\x03\x04") {
        return Err("kdna.sample-integrity-failed".to_owned());
    }
    let actual = sha256_prefixed(bytes);
    if actual != expected {
        return Err("kdna.sample-integrity-failed".to_owned());
    }
    Ok(actual)
}

fn read_sample_file_from_dir(dir: &Path, rel_name: &str) -> Option<Vec<u8>> {
    if !is_safe_sample_rel_name(rel_name) {
        return None;
    }
    let path = dir.join(rel_name);
    let meta = fs::symlink_metadata(&path).ok()?;
    if !meta.is_file() || meta.file_type().is_symlink() || meta.len() as usize > MAX_FILE_BYTES {
        return None;
    }
    fs::read(&path).ok()
}

fn resolve_bundled_sample_raw(app: &AppHandle, rel_name: &str) -> Option<Vec<u8>> {
    if !is_safe_sample_rel_name(rel_name) {
        return None;
    }
    // 1. Tauri embedded asset resolver (primary path when assets are compiled into frontendDist).
    if let Some(asset) = app.asset_resolver().get(format!("samples/{rel_name}")) {
        return Some(asset.bytes);
    }
    // 2. Tauri bundle resource directory (`bundle.resources`: `../../../coworker/data/samples/* -> samples/`).
    if let Ok(res_dir) = app.path().resource_dir() {
        if let Some(bytes) = read_sample_file_from_dir(&res_dir.join("samples"), rel_name) {
            return Some(bytes);
        }
    }
    // 3. Dev / Cargo manifest local fallback (canonical `coworker/data/samples/`, then legacy `resources/samples/`).
    let canonical_dev_dir = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("..")
        .join("coworker")
        .join("data")
        .join("samples");
    if let Some(bytes) = read_sample_file_from_dir(&canonical_dev_dir, rel_name) {
        return Some(bytes);
    }
    let legacy_dev_dir = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("resources")
        .join("samples");
    read_sample_file_from_dir(&legacy_dev_dir, rel_name)
}

/// List verified bundled bilingual KDNA Whitepaper v1.0.2 editions.
#[tauri::command]
pub fn list_bundled_samples(
    window: WebviewWindow,
    app: AppHandle,
) -> Result<Vec<BundledSampleEntry>, String> {
    ensure_main_window(&window)?;
    let Some(index_bytes) = resolve_bundled_sample_raw(&app, "index.json") else {
        return Ok(Vec::new());
    };
    let mut entries = parse_sample_index(&index_bytes);
    entries.retain_mut(|entry| {
        if let Some(bytes) = resolve_bundled_sample_raw(&app, &entry.file_name) {
            if let Ok(digest) = verify_bundled_sample_bytes(&entry.slug, &bytes) {
                entry.size_bytes = Some(bytes.len());
                entry.sha256 = Some(digest);
                return true;
            }
        }
        false
    });
    Ok(entries)
}

/// Stage a SHA-256-verified bundled Whitepaper edition behind an opaque `selection_id`.
#[tauri::command]
pub fn select_bundled_sample(
    window: WebviewWindow,
    app: AppHandle,
    state: tauri::State<'_, KdnaFileState>,
    slug: String,
) -> Result<ClaimedKdnaFile, String> {
    ensure_main_window(&window)?;
    let trimmed = slug.trim();
    let index_bytes = resolve_bundled_sample_raw(&app, "index.json")
        .ok_or_else(|| "kdna.sample-unavailable".to_owned())?;
    let entry = parse_sample_index(&index_bytes)
        .into_iter()
        .find(|row| row.slug == trimmed)
        .ok_or_else(|| "kdna.sample-unknown".to_owned())?;
    let bytes = resolve_bundled_sample_raw(&app, &entry.file_name)
        .ok_or_else(|| "kdna.sample-unavailable".to_owned())?;
    let digest = verify_bundled_sample_bytes(&entry.slug, &bytes)?;
    state.stage_verified_bytes(&entry.file_name, bytes, digest, "bundled-sample")
}

fn sanitize_recent_title(raw: &str, fallback_file_name: &str) -> String {
    let base = raw
        .rsplit(['/', '\\'])
        .next()
        .map(str::trim)
        .unwrap_or("");
    let cleaned: String = base
        .chars()
        .filter(|c| !c.is_control() && *c != '/' && *c != '\\' && *c != '\0')
        .take(MAX_FILENAME_CHARS)
        .collect();
    let trimmed = cleaned.trim();
    if trimmed.is_empty() {
        fallback_file_name
            .strip_suffix(".kdna")
            .unwrap_or(fallback_file_name)
            .to_owned()
    } else {
        trimmed.to_owned()
    }
}

fn sanitize_optional_token(raw: Option<&str>, max_len: usize) -> Option<String> {
    let value = raw?.trim();
    if value.is_empty() {
        return None;
    }
    let cleaned: String = value
        .chars()
        .filter(|c| !c.is_control() && *c != '/' && *c != '\\' && *c != '\0')
        .take(max_len)
        .collect();
    let trimmed = cleaned.trim();
    if trimmed.is_empty() {
        None
    } else {
        Some(trimmed.to_owned())
    }
}

fn recent_assets_paths(state_root: &Path) -> (PathBuf, PathBuf) {
    let dir = state_root.join(RECENT_ASSETS_DIR);
    let file = dir.join(RECENT_ASSETS_INDEX);
    (dir, file)
}

/// Read sanitized recent-asset records from `<state_root>/recent-assets/index.json`.
pub fn read_recent_assets_index(state_root: &Path) -> Result<Vec<RecentKdnaAssetItem>, String> {
    let (dir, index_path) = recent_assets_paths(state_root);
    if !index_path.exists() {
        return Ok(Vec::new());
    }
    reject_ancestor_symlinks(&index_path, "kdna.recent-symlink-refused")?;
    let dir_meta = fs::symlink_metadata(&dir).map_err(|_| "kdna.recent-read-failed".to_owned())?;
    if dir_meta.file_type().is_symlink() || !dir_meta.is_dir() {
        return Err("kdna.recent-symlink-refused".to_owned());
    }
    let meta =
        fs::symlink_metadata(&index_path).map_err(|_| "kdna.recent-read-failed".to_owned())?;
    if meta.file_type().is_symlink() || !meta.is_file() {
        return Err("kdna.recent-symlink-refused".to_owned());
    }
    if meta.len() as usize > MAX_RECENT_INDEX_BYTES {
        return Err("kdna.recent-size-exceeded".to_owned());
    }
    let bytes = fs::read(&index_path).map_err(|_| "kdna.recent-read-failed".to_owned())?;
    if bytes.len() > MAX_RECENT_INDEX_BYTES {
        return Err("kdna.recent-size-exceeded".to_owned());
    }
    let Ok(doc) = serde_json::from_slice::<RecentAssetsDocument>(&bytes) else {
        return Ok(Vec::new());
    };
    Ok(doc
        .items
        .into_iter()
        .take(MAX_RECENT_ASSETS)
        .map(|item| {
            let file_name = sanitize_kdna_file_name(Some(&item.file_name), "asset.kdna");
            let title = sanitize_recent_title(&item.title, &file_name);
            RecentKdnaAssetItem {
                item_id: sanitize_optional_token(Some(&item.item_id), 96)
                    .unwrap_or_else(|| format!("recent-{}", Uuid::new_v4().simple())),
                title,
                file_name,
                sample_slug: sanitize_optional_token(item.sample_slug.as_deref(), 96),
                asset_id: sanitize_optional_token(item.asset_id.as_deref(), 128),
                version: sanitize_optional_token(item.version.as_deref(), 64),
                sha256: sanitize_optional_token(item.sha256.as_deref(), 96),
                last_opened_at: item.last_opened_at,
            }
        })
        .collect())
}

/// Atomically persist sanitized recent-asset records to `<state_root>/recent-assets/index.json`
/// using mode `0o700` directory, mode `0o600` temp file, `sync_all()`, and atomic rename.
pub fn write_recent_assets_index(
    state_root: &Path,
    items: &[RecentKdnaAssetItem],
) -> Result<(), String> {
    let (dir, index_path) = recent_assets_paths(state_root);
    reject_ancestor_symlinks(&dir, "kdna.recent-symlink-refused")?;
    if let Ok(meta) = fs::symlink_metadata(&dir) {
        if meta.file_type().is_symlink() || !meta.is_dir() {
            return Err("kdna.recent-symlink-refused".to_owned());
        }
    } else {
        fs::create_dir_all(&dir).map_err(|_| "kdna.recent-write-failed".to_owned())?;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&dir, fs::Permissions::from_mode(0o700));
    }

    if let Ok(meta) = fs::symlink_metadata(&index_path) {
        if meta.file_type().is_symlink() || meta.is_dir() {
            return Err("kdna.recent-symlink-refused".to_owned());
        }
    }

    let doc = RecentAssetsDocument {
        schema: "kdna-work.recent-assets/1".to_owned(),
        items: items.iter().take(MAX_RECENT_ASSETS).cloned().collect(),
    };
    let encoded =
        serde_json::to_vec_pretty(&doc).map_err(|_| "kdna.recent-write-failed".to_owned())?;
    if encoded.len() > MAX_RECENT_INDEX_BYTES {
        return Err("kdna.recent-size-exceeded".to_owned());
    }

    let temp_path = dir.join(format!(".index.{}.tmp", Uuid::new_v4().simple()));
    let write_res = (|| -> std::io::Result<()> {
        let mut opts = fs::OpenOptions::new();
        opts.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            opts.mode(0o600);
        }
        let mut file = opts.open(&temp_path)?;
        file.write_all(&encoded)?;
        file.sync_all()?;
        drop(file);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = fs::set_permissions(&temp_path, fs::Permissions::from_mode(0o600));
        }
        if let Ok(meta) = fs::symlink_metadata(&index_path) {
            if meta.file_type().is_symlink() || meta.is_dir() {
                return Err(std::io::Error::new(
                    std::io::ErrorKind::InvalidInput,
                    "kdna.recent-symlink-refused",
                ));
            }
        }
        fs::rename(&temp_path, &index_path)
    })();
    if write_res.is_err() {
        let _ = fs::remove_file(&temp_path);
        return Err("kdna.recent-write-failed".to_owned());
    }
    Ok(())
}

pub fn record_recent_asset_entry(
    state_root: &Path,
    title: &str,
    file_name: &str,
    sample_slug: Option<&str>,
    asset_id: Option<&str>,
    version: Option<&str>,
    sha256: Option<&str>,
) -> Result<RecentKdnaAssetItem, String> {
    let safe_file = sanitize_kdna_file_name(Some(file_name), "asset.kdna");
    let safe_title = sanitize_recent_title(title, &safe_file);
    let clean_slug = sanitize_optional_token(sample_slug, 96);
    let clean_asset_id = sanitize_optional_token(asset_id, 128);
    let clean_version = sanitize_optional_token(version, 64);
    let clean_sha = sanitize_optional_token(sha256, 96);

    let dedupe_key = clean_slug
        .as_deref()
        .map(|s| format!("sample:{s}"))
        .or_else(|| {
            clean_asset_id.as_deref().map(|id| {
                format!(
                    "asset:{id}@{}",
                    clean_version.as_deref().unwrap_or("")
                )
            })
        })
        .or_else(|| clean_sha.as_deref().map(|d| format!("sha:{d}")))
        .unwrap_or_else(|| format!("file:{safe_file}"));

    let mut items = read_recent_assets_index(state_root)?;
    let existing_id = items
        .iter()
        .find(|row| {
            let row_key = row
                .sample_slug
                .as_deref()
                .map(|s| format!("sample:{s}"))
                .or_else(|| {
                    row.asset_id.as_deref().map(|id| {
                        format!(
                            "asset:{id}@{}",
                            row.version.as_deref().unwrap_or("")
                        )
                    })
                })
                .or_else(|| row.sha256.as_deref().map(|d| format!("sha:{d}")))
                .unwrap_or_else(|| format!("file:{}", row.file_name));
            row_key == dedupe_key
        })
        .map(|row| row.item_id.clone());

    let item_id = existing_id.unwrap_or_else(|| format!("recent-{}", Uuid::new_v4().simple()));
    items.retain(|row| row.item_id != item_id);

    let next_item = RecentKdnaAssetItem {
        item_id,
        title: safe_title,
        file_name: safe_file,
        sample_slug: clean_slug,
        asset_id: clean_asset_id,
        version: clean_version,
        sha256: clean_sha,
        last_opened_at: now_millis(),
    };
    items.insert(0, next_item.clone());
    items.truncate(MAX_RECENT_ASSETS);
    write_recent_assets_index(state_root, &items)?;
    Ok(next_item)
}

pub fn remove_recent_asset_entry(state_root: &Path, item_id: &str) -> Result<bool, String> {
    let target = item_id.trim();
    if target.is_empty() {
        return Ok(false);
    }
    let mut items = read_recent_assets_index(state_root)?;
    let before = items.len();
    items.retain(|row| row.item_id != target);
    if items.len() == before {
        return Ok(false);
    }
    write_recent_assets_index(state_root, &items)?;
    Ok(true)
}

#[tauri::command]
pub fn list_recent_kdna_assets(
    window: WebviewWindow,
    app: AppHandle,
) -> Result<Vec<RecentKdnaAssetItem>, String> {
    ensure_main_window(&window)?;
    let root = &app.state::<crate::DesktopStateDir>().inner().0;
    read_recent_assets_index(root)
}

#[tauri::command]
pub fn record_recent_kdna_asset(
    window: WebviewWindow,
    app: AppHandle,
    title: String,
    file_name: String,
    sample_slug: Option<String>,
    asset_id: Option<String>,
    version: Option<String>,
    sha256: Option<String>,
) -> Result<RecentKdnaAssetItem, String> {
    ensure_main_window(&window)?;
    let root = &app.state::<crate::DesktopStateDir>().inner().0;
    record_recent_asset_entry(
        root,
        &title,
        &file_name,
        sample_slug.as_deref(),
        asset_id.as_deref(),
        version.as_deref(),
        sha256.as_deref(),
    )
}

#[tauri::command]
pub fn remove_recent_kdna_asset(
    window: WebviewWindow,
    app: AppHandle,
    item_id: String,
) -> Result<bool, String> {
    ensure_main_window(&window)?;
    let root = &app.state::<crate::DesktopStateDir>().inner().0;
    remove_recent_asset_entry(root, &item_id)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_test_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "kdna-work-{tag}-{}-{}",
            std::process::id(),
            Uuid::new_v4().simple()
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn sha256_matches_fips_vectors() {
        assert_eq!(
            sha256_prefixed(b""),
            "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        assert_eq!(
            sha256_prefixed(b"abc"),
            "sha256:ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
    }

    #[test]
    fn pending_open_queue_filters_cli_args_and_drains_without_exposing_paths() {
        let dir = temp_test_dir("pending-open");
        let secret_parent = dir.join("private-host-folder");
        fs::create_dir_all(&secret_parent).unwrap();
        let valid_a = secret_parent.join("alpha.kdna");
        let valid_b = secret_parent.join("BETA.KDNA");
        let non_kdna = secret_parent.join("notes.txt");
        let dir_with_ext = secret_parent.join("fake.kdna");
        let empty_kdna = secret_parent.join("empty.kdna");
        fs::write(&valid_a, b"PK\x03\x04alpha-bytes").unwrap();
        fs::write(&valid_b, b"PK\x03\x04beta-bytes").unwrap();
        fs::write(&non_kdna, b"plain").unwrap();
        fs::create_dir_all(&dir_with_ext).unwrap();
        fs::write(&empty_kdna, b"").unwrap();

        #[cfg(unix)]
        let symlink_kdna = {
            let link = secret_parent.join("linked.kdna");
            std::os::unix::fs::symlink(&valid_a, &link).unwrap();
            link
        };

        let file_url = url::Url::from_file_path(&valid_b).unwrap().to_string();
        let mut raw_args: Vec<OsString> = vec![
            OsString::from("-psn_0_12345"),
            OsString::from("--flag"),
            OsString::from("alpha.kdna"),
            OsString::from(file_url),
            non_kdna.as_os_str().to_owned(),
            dir_with_ext.as_os_str().to_owned(),
            secret_parent.join("missing.kdna").as_os_str().to_owned(),
        ];
        #[cfg(unix)]
        raw_args.push(symlink_kdna.as_os_str().to_owned());

        let collected = collect_cli_kdna_paths(raw_args, Some(&secret_parent));
        assert_eq!(collected, vec![valid_a.clone(), valid_b.clone()]);

        let state = KdnaFileState::default();
        let staged = state.stage_pending_paths(&collected, "cli-launch");
        assert_eq!(staged.len(), 2);
        assert_eq!(staged[0].file_name, "alpha.kdna");
        assert_eq!(staged[1].file_name, "BETA.KDNA");

        // Serialized payload must never leak host directory paths.
        let staged_json = serde_json::to_string(&staged).unwrap();
        assert!(!staged_json.contains("private-host-folder"));
        assert!(staged[0].selection_id.starts_with(SELECTION_PREFIX));

        // First drain returns both; second drain is empty.
        let drained = state.take_pending_open();
        assert_eq!(drained, staged);
        assert!(state.take_pending_open().is_empty());

        // Reading claimed bytes returns exact base64 and sanitized metadata.
        let payload = state.read_claimed_bytes(&drained[0].selection_id).unwrap();
        assert_eq!(
            STANDARD.decode(&payload.bytes_base64).unwrap(),
            b"PK\x03\x04alpha-bytes"
        );
        assert_eq!(payload.size_bytes, 15);
        assert_eq!(payload.sha256, sha256_prefixed(b"PK\x03\x04alpha-bytes"));
        let payload_json = serde_json::to_string(&payload).unwrap();
        assert!(!payload_json.contains("private-host-folder"));

        // Reading a raw path directly is always denied.
        assert_eq!(
            state.read_claimed_bytes(valid_a.to_str().unwrap()),
            Err("kdna.selection-unavailable".to_owned())
        );

        // Reading a staged selection removes it from pending_open to prevent double-open.
        let again = state.stage_pending_paths(&[valid_a], "os-opened");
        let _ = state.read_claimed_bytes(&again[0].selection_id).unwrap();
        assert!(state.take_pending_open().is_empty());

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn selection_lease_enforces_extension_size_symlink_and_expiry() {
        let dir = temp_test_dir("lease-guards");
        let valid = dir.join("ok.kdna");
        fs::write(&valid, b"PK\x03\x04valid-payload").unwrap();

        let wrong_ext = dir.join("secret.txt");
        fs::write(&wrong_ext, b"not kdna").unwrap();

        let empty = dir.join("empty.kdna");
        fs::write(&empty, b"").unwrap();

        let subdir = dir.join("folder.kdna");
        fs::create_dir_all(&subdir).unwrap();

        assert_eq!(MAX_FILE_BYTES, 16 * 1024 * 1024);

        let mid_sized = dir.join("nine-mib.kdna");
        {
            let f = fs::File::create(&mid_sized).unwrap();
            f.set_len((9 * 1024 * 1024) as u64).unwrap();
        }

        let oversized = dir.join("huge.kdna");
        {
            let f = fs::File::create(&oversized).unwrap();
            f.set_len((MAX_FILE_BYTES + 1) as u64).unwrap();
        }

        let state = KdnaFileState::default();
        assert_eq!(
            state.claim_path(&wrong_ext, "test"),
            Err("kdna.invalid-extension".to_owned())
        );
        assert_eq!(
            state.claim_path(&empty, "test"),
            Err("kdna.file-empty".to_owned())
        );
        assert_eq!(
            state.claim_path(&subdir, "test"),
            Err("kdna.directory-refused".to_owned())
        );
        assert!(state.claim_path(&mid_sized, "test").is_ok());
        assert_eq!(
            state.claim_path(&oversized, "test"),
            Err("kdna.file-size-limit".to_owned())
        );

        #[cfg(unix)]
        {
            let link = dir.join("alias.kdna");
            std::os::unix::fs::symlink(&valid, &link).unwrap();
            assert_eq!(
                state.claim_path(&link, "test"),
                Err("kdna.symlink-refused".to_owned())
            );
        }

        // Valid claim succeeds and honors 24h expiry.
        let claimed = state
            .claim_path_with_ttl(&valid, "test", Duration::from_secs(60))
            .unwrap();
        assert!(state.read_claimed_bytes(&claimed.selection_id).is_ok());

        // Force lease expiry -> both read and save fail closed with kdna.selection-expired.
        {
            let mut inner = state.0.lock().unwrap();
            inner.leases.get_mut(&claimed.selection_id).unwrap().expires_at =
                Instant::now() - Duration::from_millis(1);
        }
        assert_eq!(
            state.read_claimed_bytes(&claimed.selection_id),
            Err("kdna.selection-expired".to_owned())
        );
        assert_eq!(
            state.resolve_save_payload(&claimed.selection_id, None),
            Err("kdna.selection-unavailable".to_owned())
        );

        // Freshly expired lease checked directly through resolve_save_payload also fails closed.
        let claimed2 = state
            .claim_path_with_ttl(&valid, "test", Duration::from_secs(60))
            .unwrap();
        {
            let mut inner = state.0.lock().unwrap();
            inner.leases.get_mut(&claimed2.selection_id).unwrap().expires_at =
                Instant::now() - Duration::from_millis(1);
        }
        assert_eq!(
            state.resolve_save_payload(&claimed2.selection_id, None),
            Err("kdna.selection-expired".to_owned())
        );

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn write_atomic_original_writes_replaces_and_refuses_symlinks_and_dirs() {
        let dir = temp_test_dir("atomic-save");
        let dest = dir.join("exported.kdna");
        let first = b"PK\x03\x04first-original-bytes";
        let second = b"PK\x03\x04second-replaced-bytes-exact";

        write_atomic_original(&dest, first).unwrap();
        assert_eq!(fs::read(&dest).unwrap(), first);

        write_atomic_original(&dest, second).unwrap();
        assert_eq!(fs::read(&dest).unwrap(), second);

        // Empty payload is refused.
        assert!(write_atomic_original(&dest, b"").is_err());

        // Directory destination is refused.
        let dest_dir = dir.join("dir-target.kdna");
        fs::create_dir_all(&dest_dir).unwrap();
        assert!(write_atomic_original(&dest_dir, first).is_err());

        // Symlink destination is refused and target file remains untouched.
        #[cfg(unix)]
        {
            let innocent = dir.join("innocent.txt");
            fs::write(&innocent, b"do-not-clobber").unwrap();
            let symlink_dest = dir.join("symlink-target.kdna");
            std::os::unix::fs::symlink(&innocent, &symlink_dest).unwrap();
            assert!(write_atomic_original(&symlink_dest, first).is_err());
            assert_eq!(fs::read(&innocent).unwrap(), b"do-not-clobber");
        }

        // Resolve save payload works for both selection_id and raw base64, and sanitizes filename.
        let state = KdnaFileState::default();
        let claimed = state.claim_path(&dest, "test").unwrap();
        let (from_sel, name_sel) = state
            .resolve_save_payload(&claimed.selection_id, Some("../../weird/copy"))
            .unwrap();
        assert_eq!(from_sel, second);
        assert_eq!(name_sel, "copy.kdna");

        let b64 = STANDARD.encode(first);
        let (from_b64, name_b64) = state
            .resolve_save_payload(&b64, Some("public-asset.kdna"))
            .unwrap();
        assert_eq!(from_b64, first);
        assert_eq!(name_b64, "public-asset.kdna");

        // No temporary `.kdna-save-*.tmp` leftovers remain.
        let leftovers: Vec<_> = fs::read_dir(&dir)
            .unwrap()
            .filter_map(Result::ok)
            .filter(|e| e.file_name().to_string_lossy().starts_with(".kdna-save-"))
            .collect();
        assert!(leftovers.is_empty());

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn opened_urls_bounds_release_clear_and_save_payload_validation() {
        let dir = temp_test_dir("urls-and-bounds");
        let valid = dir.join("doc.kdna");
        fs::write(&valid, b"PK\x03\x04doc-bytes").unwrap();
        let other = dir.join("readme.md");
        fs::write(&other, b"hello").unwrap();

        let mut urls = vec![
            url::Url::parse("https://example.com/remote.kdna").unwrap(),
            url::Url::from_file_path(&other).unwrap(),
            url::Url::from_file_path(&valid).unwrap(),
        ];
        #[cfg(unix)]
        {
            let link = dir.join("sym.kdna");
            std::os::unix::fs::symlink(&valid, &link).unwrap();
            urls.push(url::Url::from_file_path(&link).unwrap());
        }
        let filtered = collect_opened_kdna_urls(&urls);
        assert_eq!(filtered, vec![valid.clone()]);

        // Release invalidates only its own selection; clear invalidates everything.
        let state = KdnaFileState::default();
        let a = state.claim_path(&valid, "test").unwrap();
        let b = state.claim_path(&valid, "test").unwrap();
        assert!(state.release(&a.selection_id));
        assert!(state.read_claimed_bytes(&a.selection_id).is_err());
        assert!(state.read_claimed_bytes(&b.selection_id).is_ok());

        let _ = state.stage_pending_paths(&[valid.clone()], "os-opened");
        state.clear();
        assert!(state.take_pending_open().is_empty());
        assert!(state.read_claimed_bytes(&b.selection_id).is_err());

        // Invalid & oversized base64 payloads are rejected cleanly.
        assert_eq!(
            state.resolve_save_payload("", None),
            Err("kdna.save-payload-empty".to_owned())
        );
        assert_eq!(
            state.resolve_save_payload("!!!not-base64!!!", Some("x.kdna")),
            Err("kdna.save-payload-invalid-base64".to_owned())
        );
        let huge_b64 = "A".repeat(((MAX_FILE_BYTES + 2) / 3) * 4 + 4);
        assert_eq!(
            state.resolve_save_payload(&huge_b64, Some("huge.kdna")),
            Err("kdna.file-size-limit".to_owned())
        );

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn intermediate_directory_symlinks_and_non_kdna_save_destinations_are_refused() {
        let dir = temp_test_dir("ancestor-symlink-and-ext");
        let real_subdir = dir.join("real-dir");
        fs::create_dir_all(&real_subdir).unwrap();
        let real_file = real_subdir.join("doc.kdna");
        fs::write(&real_file, b"PK\x03\x04valid-kdna-bytes").unwrap();

        // Non-.kdna save destination must fail closed without creating a file.
        let non_kdna_dest = dir.join("export.txt");
        let ext_err = write_atomic_original(&non_kdna_dest, b"PK\x03\x04payload").unwrap_err();
        assert_eq!(ext_err.kind(), std::io::ErrorKind::InvalidInput);
        assert!(!non_kdna_dest.exists());

        #[cfg(unix)]
        {
            let sym_dir = dir.join("symdir");
            std::os::unix::fs::symlink(&real_subdir, &sym_dir).unwrap();
            let via_sym_dir = sym_dir.join("doc.kdna");

            // Reading via an intermediate symlink directory must be refused.
            let state = KdnaFileState::default();
            assert_eq!(
                state.claim_path(&via_sym_dir, "test").unwrap_err(),
                "kdna.symlink-refused"
            );
            // URL intake also filters out intermediate symlink directories.
            let url_via_sym = url::Url::from_file_path(&via_sym_dir).unwrap();
            assert!(collect_opened_kdna_urls(&[url_via_sym]).is_empty());

            // Saving into an intermediate symlink directory must fail closed without writing.
            let save_via_sym = sym_dir.join("out.kdna");
            let save_err = write_atomic_original(&save_via_sym, b"PK\x03\x04save").unwrap_err();
            assert_eq!(save_err.kind(), std::io::ErrorKind::InvalidInput);
            assert!(!real_subdir.join("out.kdna").exists());
        }

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn bundled_whitepapers_match_pinned_sha256_and_reject_tampering() {
        let samples_dir = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("..")
            .join("..")
            .join("..")
            .join("coworker")
            .join("data")
            .join("samples");
        let index_bytes = fs::read(samples_dir.join("index.json")).unwrap();
        let entries = parse_sample_index(&index_bytes);
        assert_eq!(entries.len(), 2);

        let state = KdnaFileState::default();
        for entry in &entries {
            let bytes = fs::read(samples_dir.join(&entry.file_name)).unwrap();
            let digest = verify_bundled_sample_bytes(&entry.slug, &bytes).unwrap();
            if entry.slug == WHITEPAPER_ZH_SLUG {
                assert_eq!(bytes.len(), 5_328_835);
                assert_eq!(digest, WHITEPAPER_ZH_SHA256);
            } else if entry.slug == WHITEPAPER_EN_SLUG {
                assert_eq!(bytes.len(), 5_440_175);
                assert_eq!(digest, WHITEPAPER_EN_SHA256);
            } else {
                panic!("unexpected sample slug: {}", entry.slug);
            }

            let staged = state
                .stage_verified_bytes(&entry.file_name, bytes.clone(), digest.clone(), "bundled-sample")
                .unwrap();
            assert!(staged.selection_id.starts_with(SELECTION_PREFIX));
            assert_eq!(staged.sha256, digest);
            let json = serde_json::to_string(&staged).unwrap();
            assert!(!json.contains("resources/samples"));

            // Tampering a single byte must fail verification closed.
            let mut tampered = bytes;
            let last_idx = tampered.len() - 1;
            tampered[last_idx] ^= 0x01;
            assert_eq!(
                verify_bundled_sample_bytes(&entry.slug, &tampered).unwrap_err(),
                "kdna.sample-integrity-failed"
            );
        }

        assert_eq!(
            verify_bundled_sample_bytes("unknown-slug", b"PK\x03\x04dummy").unwrap_err(),
            "kdna.sample-unknown"
        );
    }

    #[test]
    fn recent_assets_index_persists_atomically_at_0600_without_paths() {
        let dir = temp_test_dir("recent-assets");

        let recorded = record_recent_asset_entry(
            &dir,
            "/secret/private-dir/KDNA Whitepaper",
            "/secret/private-dir/kdna-whitepaper-2.2.1.zh-CN.kdna",
            Some(WHITEPAPER_ZH_SLUG),
            Some("kdna-whitepaper"),
            Some("2.2.1"),
            Some(WHITEPAPER_ZH_SHA256),
        )
        .unwrap();
        assert_eq!(recorded.title, "KDNA Whitepaper");
        assert_eq!(recorded.file_name, "kdna-whitepaper-2.2.1.zh-CN.kdna");

        let index_path = dir.join("recent-assets").join("index.json");
        assert!(index_path.is_file());
        assert_eq!(
            index_path.parent().and_then(|p| p.file_name()).and_then(|n| n.to_str()),
            Some("recent-assets")
        );
        let raw_text = fs::read_to_string(&index_path).unwrap();
        assert!(!raw_text.contains("private-dir"));

        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let file_mode = fs::metadata(&index_path).unwrap().permissions().mode() & 0o777;
            assert_eq!(file_mode, 0o600);
            let dir_mode = fs::metadata(dir.join("recent-assets"))
                .unwrap()
                .permissions()
                .mode()
                & 0o777;
            assert_eq!(dir_mode, 0o700);
        }

        // Recording the same sample again deduplicates and preserves item_id.
        let again = record_recent_asset_entry(
            &dir,
            "KDNA 白皮书",
            "kdna-whitepaper-2.2.1.zh-CN.kdna",
            Some(WHITEPAPER_ZH_SLUG),
            Some("kdna-whitepaper"),
            Some("2.2.1"),
            Some(WHITEPAPER_ZH_SHA256),
        )
        .unwrap();
        assert_eq!(again.item_id, recorded.item_id);
        let list = read_recent_assets_index(&dir).unwrap();
        assert_eq!(list.len(), 1);
        assert_eq!(list[0].title, "KDNA 白皮书");

        // Removal works cleanly.
        assert!(remove_recent_asset_entry(&dir, &recorded.item_id).unwrap());
        assert!(read_recent_assets_index(&dir).unwrap().is_empty());

        #[cfg(unix)]
        {
            let target = dir.join("outside.json");
            fs::write(&target, b"{}").unwrap();
            let _ = fs::remove_file(&index_path);
            std::os::unix::fs::symlink(&target, &index_path).unwrap();
            assert_eq!(
                read_recent_assets_index(&dir).unwrap_err(),
                "kdna.recent-symlink-refused"
            );
            assert_eq!(
                write_recent_assets_index(&dir, &[]).unwrap_err(),
                "kdna.recent-symlink-refused"
            );
        }

        let _ = fs::remove_dir_all(&dir);
    }
}

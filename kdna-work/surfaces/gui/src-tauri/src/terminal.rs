//! The right-rail 终端 tab — a REAL local shell on this machine.
//!
//! Owner decision (2026-09-18, option **A** of the three-option boundary paper): give the
//! terminal the maximum authority — a true interactive shell running AS THIS APP'S PROCESS
//! USER, with **no sandbox, no command allow-list and no model approval**. That is a
//! deliberate capability, not an oversight, so the boundaries that DO hold are the ones this
//! module is responsible for:
//!
//!   · the shell is the user's **login shell** (`$SHELL -l`, falling back zsh → bash → sh),
//!     started in the **current space root** (falling back to `$HOME` when that is not a dir);
//!   · the environment is **rebuilt, not inherited** (Owner alignment round, 2026-09-18): this
//!     terminal is for a human, so it has to behave like a new window in the system terminal,
//!     not like a child of this app. [`sanitize_env`] keeps system/session variables only and
//!     drops every key/token-shaped name, so whatever the app was launched with (`OPENAI_API_KEY`,
//!     `COWORKER_*`, `VITE_*`, …) never lands in the user's shell. The user's own exports still
//!     work, because they come from `$SHELL -l` reading the user's rc files — that is what "same
//!     as the system terminal" means here. `ZDOTDIR` is deliberately NOT passed: with it gone the
//!     shell looks for rc files in `$HOME`'s default location, exactly as a fresh system terminal
//!     does (a caller-injected `ZDOTDIR` would silently point the terminal at someone else's rc);
//!   · it dies with the app — window/app teardown kills every session and its whole process
//!     group, so nothing is left running in the background;
//!   · output goes to the webview as an event and nowhere else. It is never written to the
//!     repository, never to a log file, and never into the conversation history.
//!
//! Why this is a pty and not a pipe: a terminal has to be one. `cargo`/`git`/`vim`/`sudo` and
//! every prompt decide what to do by asking whether stdout is a tty; a pipe turns a shell into
//! a non-interactive program and the tab would be a fake console. `portable-pty` gives us the
//! real thing (a ConPTY on Windows, `openpty` + `setsid` on unix) behind one API.
//!
//! Testability: everything below the Tauri command layer is a plain library type
//! ([`PtySession`]) that takes a [`PtySink`] instead of an `AppHandle`, so
//! `tests/terminal_pty.rs` starts a real shell, writes to it, reads the echo back and proves
//! the child is gone after `kill()` — with no GUI and no webview in the loop.

use std::collections::HashMap;
use std::io::{Read, Write};
use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use base64::Engine as _;
use portable_pty::{native_pty_system, Child, CommandBuilder, MasterPty, PtySize};
use serde::Serialize;
use tauri::{AppHandle, Emitter, State};
use uuid::Uuid;

// -- environment rebuild (Owner alignment round, 2026-09-18) -----------------------------------

/// The whole allow-list a terminal session may start with: **system/session variables only**.
///
/// The list is flat and explicit on purpose — auditability beats cleverness here. Names that do
/// not exist on the current platform (`DISPLAY` on macOS, `USERPROFILE` on unix, …) simply never
/// show up in the parent environment, so carrying one list is safe and keeps the contract in one
/// readable place. Locale selectors are additionally matched by name shape in
/// [`is_allowed_env_key`], so `LC_TIME`/`LC_NUMERIC`/… survive like any other `LC_*`.
pub const ENV_ALLOWLIST: &[&str] = &[
    // POSIX / session
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TMPDIR",
    "TZ",
    "TERM",
    "COLORTERM",
    // The ssh agent socket is a path, not a secret; without it the terminal cannot `git push`
    // over ssh, while a system terminal window can (it gets this from the session).
    "SSH_AUTH_SOCK",
    // Locale (the three the dispatch names; other `LC_*` are matched by shape below)
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "LC_MESSAGES",
    // Linux/BSD desktop session
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XDG_RUNTIME_DIR",
    // Windows session (compiled but unverified — see the evidence document's 未验范围)
    "COMSPEC",
    "PATHEXT",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "USERNAME",
    "USERDOMAIN",
    "APPDATA",
    "LOCALAPPDATA",
    "TEMP",
    "TMP",
    "PROCESSOR_ARCHITECTURE",
];

/// `PATH` is not optional for a usable session, and a GUI-launched app may legitimately have none.
/// This is deliberately the conservative system default rather than anything app-specific: a login
/// shell rebuilds `PATH` itself from its rc files (`path_helper` on macOS, `/etc/profile` on Linux),
/// so the fallback only has to cover the moment before the rc files run.
pub const PATH_FALLBACK: &str = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin";

/// The value a session gets when the parent has no usable `TERM`. A real terminal answers `$TERM`;
/// without it every full-screen program (vim, less, htop) falls back to dumb-terminal behaviour in
/// a tab that IS a terminal. `TERM=dumb` is treated as "no usable TERM" for the same reason.
pub const TERM_DEFAULT: &str = "xterm-256color";

/// Key/token-shaped names a session must never see, **independent of the allow-list**.
///
/// The allow-list already drops everything it does not name, so this is the second, belt-and-braces
/// net: if someone later widens the allow-list with a pattern, a credential still cannot ride in
/// through it. It is also what the unit tests state the contract against, key shape by key shape.
pub fn is_denied_env_key(key: &str) -> bool {
    let upper = key.trim().to_ascii_uppercase();
    if upper.is_empty() {
        // An empty name is junk, not a session variable.
        return true;
    }
    if upper.starts_with("__") {
        // Double-underscore names are a tooling/agent convention (`__KDNAWORK_TERMINAL__`), not
        // something a session-terminal window is given.
        return true;
    }
    const DENIED_SUFFIXES: &[&str] = &[
        "_TOKEN",
        "_KEY",
        "_SECRET",
        "_SECRETS",
        "_PASSWORD",
        "_PASSWD",
        "_PASS",
        "_CREDENTIAL",
        "_CREDENTIALS",
    ];
    if DENIED_SUFFIXES.iter().any(|suffix| upper.ends_with(suffix)) {
        return true;
    }
    if upper.contains("CREDENTIAL") {
        return true;
    }
    // Provider / tool namespaces whose variables are credentials or app-injected config. `AWS_*` is
    // denied as a family: the AWS CLI reads its credentials from `~/.aws`, so nothing is lost, and
    // an allow-listed `AWS_REGION` would not have been worth the risk of missing a key-shaped one.
    // `PIP_*` is here because an index URL can embed credentials.
    const DENIED_PREFIXES: &[&str] = &[
        "AWS_",
        "NPM_",
        "PYPI_",
        "PIP_",
        "OPENAI_",
        "ANTHROPIC_",
        "COWORKER_",
        "KDNA",
        "KDNWORK",
        "VITE_",
        "GH_",
        "GITHUB_",
    ];
    DENIED_PREFIXES.iter().any(|prefix| upper.starts_with(prefix))
}

/// Is this name a system/session variable (allow-list, by exact name or locale shape)?
pub fn is_allowed_env_key(key: &str) -> bool {
    let trimmed = key.trim();
    if trimmed.is_empty() {
        return false;
    }
    if ENV_ALLOWLIST.iter().any(|allowed| allowed.eq_ignore_ascii_case(trimmed)) {
        return true;
    }
    // Any `LC_*` is a locale selector and never a secret; a session that sets `LC_TIME` expects it
    // to survive, and so does the system terminal's window.
    let upper = trimmed.to_ascii_uppercase();
    upper.starts_with("LC_") && upper.len() > "LC_".len()
}

/// The environment a pty session is spawned with — a **pure function** of the parent environment,
/// so the whole contract is unit-testable without spawning anything.
///
/// Kept: the allow-listed system/session variables ([`is_allowed_env_key`]) that are not
/// key-shaped ([`is_denied_env_key`]), plus `PATH` and `TERM` defaults when the parent has none.
/// Dropped: everything else — in particular every credential-bearing and app-injected name, and
/// `ZDOTDIR` (see the module header: dropping it is what makes rc lookup match a fresh system
/// terminal window).
pub fn sanitize_env(parent: &[(String, String)]) -> Vec<(String, String)> {
    let mut kept: Vec<(String, String)> = Vec::new();
    for (key, value) in parent {
        let key = key.trim();
        if !is_allowed_env_key(key) || is_denied_env_key(key) {
            continue;
        }
        kept.push((key.to_owned(), value.clone()));
    }
    match kept.iter_mut().find(|(key, _)| key.eq_ignore_ascii_case("PATH")) {
        Some((_, value)) if value.trim().is_empty() => *value = PATH_FALLBACK.to_owned(),
        Some(_) => {}
        None => kept.push(("PATH".to_owned(), PATH_FALLBACK.to_owned())),
    }
    match kept.iter_mut().find(|(key, _)| key.eq_ignore_ascii_case("TERM")) {
        Some((_, value)) if value.trim().is_empty() || value.trim().eq_ignore_ascii_case("dumb") => {
            *value = TERM_DEFAULT.to_owned();
        }
        Some(_) => {}
        None => kept.push(("TERM".to_owned(), TERM_DEFAULT.to_owned())),
    }
    kept
}

/// Terminal output chunk → frontend. `data` is base64 because it is a byte stream: an escape
/// sequence or a UTF-8 character split across two reads must survive the trip intact.
pub const EVENT_DATA: &str = "terminal:data";
/// The shell has exited (its own `exit`, or a kill). Carries the exit code when we have one.
pub const EVENT_EXIT: &str = "terminal:exit";

/// Where a session's output goes. The desktop shell emits Tauri events; the Rust test records
/// bytes in memory. Keeping this a trait is what makes the pty path testable without a GUI.
pub trait PtySink: Send + Sync + 'static {
    fn on_data(&self, session_id: &str, data: &[u8]);
    fn on_exit(&self, session_id: &str, exit_code: Option<i32>);
}

/// The default sink in the app: chunk → `terminal:data`, exit → `terminal:exit`.
struct TauriSink {
    app: AppHandle,
}

#[derive(Clone, Serialize)]
struct DataPayload {
    session_id: String,
    data: String,
}

#[derive(Clone, Serialize)]
struct ExitPayload {
    session_id: String,
    exit_code: Option<i32>,
}

impl PtySink for TauriSink {
    fn on_data(&self, session_id: &str, data: &[u8]) {
        let _ = self.app.emit(
            EVENT_DATA,
            DataPayload {
                session_id: session_id.to_owned(),
                data: base64::engine::general_purpose::STANDARD.encode(data),
            },
        );
    }

    fn on_exit(&self, session_id: &str, exit_code: Option<i32>) {
        let _ = self.app.emit(
            EVENT_EXIT,
            ExitPayload {
                session_id: session_id.to_owned(),
                exit_code,
            },
        );
    }
}

/// What a caller may pin when opening a session. Every field is optional: the defaults are the
/// product defaults (the user's login shell, in the space root they are working in).
#[derive(Clone, Debug)]
pub struct SpawnOptions {
    /// An explicit shell to run. `None` → [`resolve_shell`] (the user's login shell).
    pub shell: Option<String>,
    /// The directory to start in. `None`/not-a-directory → `$HOME`.
    pub cwd: Option<String>,
    pub cols: u16,
    pub rows: u16,
}

impl Default for SpawnOptions {
    fn default() -> Self {
        Self {
            shell: None,
            cwd: None,
            cols: 80,
            rows: 24,
        }
    }
}

/// What the frontend gets back: the session handle plus the REAL shell path and cwd it started
/// with — the status line has to state facts, so the facts come from here and are never guessed
/// in the UI.
#[derive(Clone, Serialize)]
pub struct TerminalSpawn {
    pub session_id: String,
    pub shell: String,
    pub cwd: String,
    pub pid: Option<u32>,
}

/// Strict allowlist of shell executables permitted by `terminal_spawn`.
///
/// Prevents a compromised webview or untrusted caller from invoking arbitrary
/// binaries (such as `curl`, `python3`, or `/tmp/...`) through the PTY IPC.
/// When `requested` is `None`/blank, falls back to [`resolve_shell`] and still
/// verifies the resolved path against this allowlist.
#[cfg(not(windows))]
const ALLOWED_UNIX_SHELL_NAMES: &[&str] = &[
    "zsh", "bash", "sh", "fish", "dash", "ksh", "tcsh", "csh", "nu", "pwsh",
];

#[cfg(not(windows))]
const ALLOWED_UNIX_SHELL_DIRS: &[&str] = &[
    "/bin",
    "/usr/bin",
    "/usr/local/bin",
    "/opt/homebrew/bin",
    "/opt/local/bin",
    "/run/current-system/sw/bin",
];

#[cfg(windows)]
const ALLOWED_WINDOWS_SHELL_NAMES: &[&str] = &[
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "bash.exe",
];

/// Validate a requested shell path against the platform's strict shell allowlist.
pub fn validate_allowed_shell(requested: &str) -> Result<String, String> {
    let trimmed = requested.trim();
    if trimmed.is_empty()
        || trimmed.chars().any(|c| c.is_control())
        || trimmed.contains('\0')
    {
        return Err("shell_not_allowed: shell path is empty or contains control characters".to_owned());
    }
    let path = Path::new(trimmed);
    for comp in path.components() {
        if matches!(comp, std::path::Component::ParentDir) {
            return Err(format!("shell_not_allowed: parent traversal rejected in '{trimmed}'"));
        }
    }

    #[cfg(not(windows))]
    {
        if !path.is_absolute() {
            return Err(format!("shell_not_allowed: absolute shell path required, got '{trimmed}'"));
        }
        let file_name = path
            .file_name()
            .and_then(|n| n.to_str())
            .ok_or_else(|| format!("shell_not_allowed: invalid shell name '{trimmed}'"))?;
        if !ALLOWED_UNIX_SHELL_NAMES.contains(&file_name) {
            return Err(format!("shell_not_allowed: executable '{file_name}' is not an allowlisted shell"));
        }
        let parent_str = path
            .parent()
            .and_then(|p| p.to_str())
            .unwrap_or("");
        let in_allowed_dir = ALLOWED_UNIX_SHELL_DIRS.contains(&parent_str);
        let in_etc_shells = std::fs::read_to_string("/etc/shells")
            .ok()
            .map(|contents| {
                contents
                    .lines()
                    .map(str::trim)
                    .any(|line| !line.is_empty() && !line.starts_with('#') && line == trimmed)
            })
            .unwrap_or(false);
        if !in_allowed_dir && !in_etc_shells {
            return Err(format!(
                "shell_not_allowed: '{trimmed}' is outside trusted shell directories and /etc/shells"
            ));
        }
        if !path.is_file() {
            return Err(format!("shell_not_allowed: shell binary does not exist at '{trimmed}'"));
        }
        Ok(trimmed.to_owned())
    }

    #[cfg(windows)]
    {
        let file_name = path
            .file_name()
            .and_then(|n| n.to_str())
            .map(|s| s.to_ascii_lowercase())
            .ok_or_else(|| format!("shell_not_allowed: invalid shell name '{trimmed}'"))?;
        if !ALLOWED_WINDOWS_SHELL_NAMES.contains(&file_name.as_str()) {
            return Err(format!("shell_not_allowed: executable '{file_name}' is not an allowlisted shell"));
        }
        if path.is_absolute() && !path.is_file() {
            return Err(format!("shell_not_allowed: shell binary does not exist at '{trimmed}'"));
        }
        Ok(trimmed.to_owned())
    }
}

/// The login shell to run when the caller did not pin one.
///
/// `$SHELL` first (that is the user's own choice), then the unix fallback chain zsh → bash → sh.
/// Windows has none of those; `%COMSPEC%` (else `powershell.exe`) is the honest analogue there.
/// The result is only returned when the path exists — a `$SHELL` pointing at a deleted binary
/// must not silently become a session that dies at the first prompt.
pub fn resolve_shell() -> String {
    let mut candidates: Vec<String> = Vec::new();
    #[cfg(windows)]
    {
        if let Ok(comspec) = std::env::var("COMSPEC") {
            if !comspec.trim().is_empty() {
                candidates.push(comspec);
            }
        }
        candidates.push("powershell.exe".to_owned());
    }
    #[cfg(not(windows))]
    {
        if let Ok(shell) = std::env::var("SHELL") {
            let shell = shell.trim().to_owned();
            if !shell.is_empty() {
                candidates.push(shell);
            }
        }
        for fallback in ["/bin/zsh", "/bin/bash", "/bin/sh"] {
            candidates.push(fallback.to_owned());
        }
    }
    for candidate in &candidates {
        if Path::new(candidate).is_file() {
            return candidate.clone();
        }
    }
    // Nothing on disk matched (a stripped container, an exotic box): hand back the first
    // candidate and let the spawn report the real error instead of inventing a path here.
    candidates
        .into_iter()
        .next()
        .unwrap_or_else(|| "/bin/sh".to_owned())
}

/// The directory a session starts in: the space root the caller passed, else `$HOME`, else `/`.
/// Only a directory that really exists wins — a stale space path must not fail the spawn.
pub fn resolve_cwd(requested: Option<&str>) -> String {
    if let Some(dir) = requested {
        let dir = dir.trim();
        if !dir.is_empty() && Path::new(dir).is_dir() {
            return dir.to_owned();
        }
    }
    if let Ok(home) = std::env::var("HOME") {
        if !home.trim().is_empty() && Path::new(home.trim()).is_dir() {
            return home.trim().to_owned();
        }
    }
    #[cfg(windows)]
    {
        if let Ok(profile) = std::env::var("USERPROFILE") {
            if !profile.trim().is_empty() && Path::new(profile.trim()).is_dir() {
                return profile.trim().to_owned();
            }
        }
    }
    std::env::current_dir()
        .map(|p| p.to_string_lossy().into_owned())
        .unwrap_or_else(|_| "/".to_owned())
}

/// One live interactive shell. Dropping the session closes the pty master; the reader thread
/// exits on EOF and reaps the child.
pub struct PtySession {
    id: String,
    shell: String,
    cwd: String,
    pid: Option<u32>,
    // Both halves need the Mutex: `MasterPty` is `Send` but not `Sync`, and Tauri state has to
    // be `Send + Sync` because the commands can run on any of its worker threads.
    master: Mutex<Box<dyn MasterPty + Send>>,
    writer: Mutex<Box<dyn Write + Send>>,
    child: Arc<Mutex<Box<dyn Child + Send + Sync>>>,
}

impl PtySession {
    /// Open a pty, start the shell on it, and stream output to `sink` from a reader thread.
    pub fn spawn(opts: SpawnOptions, sink: Arc<dyn PtySink>) -> Result<Self, String> {
        let shell = match opts.shell.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
            Some(explicit) => validate_allowed_shell(explicit)?,
            None => {
                let resolved = resolve_shell();
                validate_allowed_shell(&resolved).unwrap_or(resolved)
            }
        };
        let cwd = resolve_cwd(opts.cwd.as_deref());
        let size = PtySize {
            rows: opts.rows.max(2),
            cols: opts.cols.max(2),
            pixel_width: 0,
            pixel_height: 0,
        };
        let pair = native_pty_system()
            .openpty(size)
            .map_err(|e| format!("could not open a pty: {e}"))?;
        let mut command = CommandBuilder::new(&shell);
        // A LOGIN shell, so the user's own PATH and rc files are what they are in Terminal.app.
        // `-l` is unix shell syntax; Windows shells take the login environment from the system.
        #[cfg(not(windows))]
        command.arg("-l");
        command.cwd(&cwd);
        // Rebuild the environment instead of inheriting the app's. `env_clear()` drops the
        // inherited base environment that `CommandBuilder::new` captured, then the sanitized
        // pairs are set one by one — so nothing reaches the shell that `sanitize_env` did not
        // explicitly keep (see that function and the module header; the user's own exports arrive
        // later, from `$SHELL -l` reading the user's rc files).
        command.env_clear();
        for (key, value) in sanitize_env(&std::env::vars().collect::<Vec<_>>()) {
            command.env(key, value);
        }
        let child = pair
            .slave
            .spawn_command(command)
            .map_err(|e| format!("could not start {shell}: {e}"))?;
        // Drop the slave handle: while it is open the master never reports EOF, so the reader
        // thread would never learn that the shell exited.
        drop(pair.slave);
        let mut reader = pair
            .master
            .try_clone_reader()
            .map_err(|e| format!("could not read the pty: {e}"))?;
        let writer = pair
            .master
            .take_writer()
            .map_err(|e| format!("could not write to the pty: {e}"))?;
        let child = Arc::new(Mutex::new(child));
        let pid = child.lock().unwrap().process_id();
        let id = Uuid::new_v4().to_string();
        let session_id = id.clone();
        let reaper = child.clone();
        std::thread::Builder::new()
            .name(format!("kdna-pty-{}", &session_id[..8.min(session_id.len())]))
            .spawn(move || {
                let mut buffer = [0u8; 8192];
                loop {
                    match reader.read(&mut buffer) {
                        Ok(0) | Err(_) => break,
                        Ok(n) => sink.on_data(&session_id, &buffer[..n]),
                    }
                }
                // The shell is done: reap it so it leaves the process table (a zombie would
                // make "the process is gone" a claim nobody could check).
                let code = reap(&reaper, Duration::from_secs(5));
                sink.on_exit(&session_id, code);
            })
            .map_err(|e| format!("could not start the pty reader thread: {e}"))?;
        Ok(Self {
            id,
            shell,
            cwd,
            pid,
            master: Mutex::new(pair.master),
            writer: Mutex::new(writer),
            child,
        })
    }

    pub fn id(&self) -> &str {
        &self.id
    }

    /// The shell this session really runs (an absolute path wherever one was found).
    pub fn shell(&self) -> &str {
        &self.shell
    }

    /// The directory this session really started in.
    pub fn cwd(&self) -> &str {
        &self.cwd
    }

    pub fn process_id(&self) -> Option<u32> {
        self.pid
    }

    pub fn describe(&self) -> TerminalSpawn {
        TerminalSpawn {
            session_id: self.id.clone(),
            shell: self.shell.clone(),
            cwd: self.cwd.clone(),
            pid: self.pid,
        }
    }

    /// Bytes the user typed (or pasted) go straight to the pty — no inspection, no filtering:
    /// they are already running a shell they can put anything into.
    pub fn write(&self, data: &str) -> Result<(), String> {
        let mut writer = self.writer.lock().map_err(|_| "terminal writer is poisoned")?;
        writer
            .write_all(data.as_bytes())
            .and_then(|()| writer.flush())
            .map_err(|e| format!("could not write to the pty: {e}"))
    }

    /// Tell the kernel (and therefore the programs inside) that the window changed size.
    pub fn resize(&self, cols: u16, rows: u16) -> Result<(), String> {
        let master = self.master.lock().map_err(|_| "terminal pty is poisoned")?;
        master
            .resize(PtySize {
                rows: rows.max(2),
                cols: cols.max(2),
                pixel_width: 0,
                pixel_height: 0,
            })
            .map_err(|e| format!("could not resize the pty: {e}"))
    }

    /// End the session: hang up the shell's whole process group, escalate to SIGKILL if it is
    /// still there, and leave the reap to the reader thread. Idempotent — calling it twice (the
    /// tab's own kill button, then app teardown) is not an error.
    pub fn kill(&self) -> Result<(), String> {
        #[cfg(unix)]
        signal_group(self.pid, libc::SIGHUP);
        if !self.wait_gone(Duration::from_millis(1500)) {
            if let Ok(mut child) = self.child.lock() {
                // portable-pty: SIGHUP on unix, TerminateProcess on Windows.
                let _ = child.kill();
            }
            if !self.wait_gone(Duration::from_millis(1500)) {
                #[cfg(unix)]
                signal_group(self.pid, libc::SIGKILL);
                self.wait_gone(Duration::from_millis(1500));
            }
        }
        Ok(())
    }

    /// Poll the child until it has exited (or the grace period runs out). The reader thread may
    /// reap it concurrently — `try_wait` reports an already-reaped status rather than failing.
    fn wait_gone(&self, grace: Duration) -> bool {
        let deadline = Instant::now() + grace;
        loop {
            {
                let Ok(mut child) = self.child.lock() else {
                    return true;
                };
                match child.try_wait() {
                    Ok(Some(_)) => return true,
                    Ok(None) => {}
                    Err(_) => return true,
                }
            }
            if Instant::now() >= deadline {
                return false;
            }
            std::thread::sleep(Duration::from_millis(25));
        }
    }
}

/// Signal the whole process group of `pid`. portable-pty calls `setsid` in its spawn hook, so
/// the shell is a session leader and its pid IS its process-group id — this is what reaches the
/// jobs the user started (and stops them outliving the window).
#[cfg(unix)]
fn signal_group(pid: Option<u32>, signal: i32) {
    if let Some(pid) = pid {
        unsafe {
            libc::kill(-(pid as i32), signal);
        }
    }
}

/// Reap a finished child, bounded: if the shell ignores everything we send, give up rather than
/// park the reader thread forever on a `wait` nobody can interrupt.
fn reap(child: &Arc<Mutex<Box<dyn Child + Send + Sync>>>, within: Duration) -> Option<i32> {
    let deadline = Instant::now() + within;
    loop {
        {
            let Ok(mut child) = child.lock() else {
                return None;
            };
            match child.try_wait() {
                Ok(Some(status)) => return Some(status.exit_code() as i32),
                Ok(None) => {}
                Err(_) => return None,
            }
        }
        if Instant::now() >= deadline {
            return None;
        }
        std::thread::sleep(Duration::from_millis(25));
    }
}

/// Every terminal this run has open. Held in Tauri state so app teardown can end them all.
#[derive(Default)]
pub struct TerminalState {
    sessions: Mutex<HashMap<String, Arc<PtySession>>>,
}

impl TerminalState {
    pub fn insert(&self, session: Arc<PtySession>) {
        if let Ok(mut sessions) = self.sessions.lock() {
            sessions.insert(session.id().to_owned(), session);
        }
    }

    pub fn get(&self, session_id: &str) -> Option<Arc<PtySession>> {
        self.sessions
            .lock()
            .ok()
            .and_then(|sessions| sessions.get(session_id).cloned())
    }

    pub fn remove(&self, session_id: &str) -> Option<Arc<PtySession>> {
        self.sessions
            .lock()
            .ok()
            .and_then(|mut sessions| sessions.remove(session_id))
    }

    /// How many sessions are open (tests / diagnostics only).
    pub fn len(&self) -> usize {
        self.sessions.lock().map(|s| s.len()).unwrap_or(0)
    }

    /// End every session. Called from the run loop on `ExitRequested` / `Exit` — "the terminal
    /// dies with the app" is enforced here, not promised in a comment.
    pub fn kill_all(&self) {
        let sessions: Vec<Arc<PtySession>> = match self.sessions.lock() {
            Ok(mut sessions) => sessions.drain().map(|(_, session)| session).collect(),
            Err(_) => return,
        };
        for session in sessions {
            let _ = session.kill();
        }
    }
}

// -- native commands (invoked from the SPA via window.__TAURI__.core.invoke) ------------------

/// Open a terminal. Returns the session handle plus the shell and cwd it ACTUALLY started with.
#[tauri::command(rename_all = "snake_case")]
pub fn terminal_spawn(
    app: AppHandle,
    state: State<TerminalState>,
    shell: Option<String>,
    cwd: Option<String>,
    cols: Option<u16>,
    rows: Option<u16>,
) -> Result<TerminalSpawn, String> {
    let session = PtySession::spawn(
        SpawnOptions {
            shell,
            cwd,
            cols: cols.unwrap_or(80),
            rows: rows.unwrap_or(24),
        },
        Arc::new(TauriSink { app }),
    )?;
    let described = session.describe();
    state.insert(Arc::new(session));
    Ok(described)
}

#[tauri::command(rename_all = "snake_case")]
pub fn terminal_write(
    state: State<TerminalState>,
    session_id: String,
    data: String,
) -> Result<(), String> {
    session(&state, &session_id)?.write(&data)
}

#[tauri::command(rename_all = "snake_case")]
pub fn terminal_resize(
    state: State<TerminalState>,
    session_id: String,
    cols: u16,
    rows: u16,
) -> Result<(), String> {
    session(&state, &session_id)?.resize(cols, rows)
}

/// End one session and forget it. The exit event follows from the reader thread.
#[tauri::command(rename_all = "snake_case")]
pub fn terminal_kill(state: State<TerminalState>, session_id: String) -> Result<(), String> {
    match state.remove(&session_id) {
        Some(session) => session.kill(),
        // Already gone (a shell that exited on its own was still in the map; a double click on
        // 结束 comes second). Nothing to do is not a failure.
        None => Ok(()),
    }
}

fn session(state: &State<TerminalState>, session_id: &str) -> Result<Arc<PtySession>, String> {
    state
        .get(session_id)
        .ok_or_else(|| format!("no such terminal session: {session_id}"))
}

/// Unit tests for the environment contract. These spawn nothing: `sanitize_env` is a pure function
/// of the parent environment, which is exactly why it is shaped that way. The real-process proof
/// (poison the test process, spawn a real shell, look inside it) lives in
/// `tests/terminal_env.rs`; the evidence document records both plus the red control.
#[cfg(test)]
mod env_tests {
    use super::*;
    use std::collections::BTreeMap;

    fn pairs(list: &[(&str, &str)]) -> Vec<(String, String)> {
        list.iter().map(|(key, value)| ((*key).to_owned(), (*value).to_owned())).collect()
    }

    fn as_map(env: &[(String, String)]) -> BTreeMap<String, String> {
        env.iter().cloned().collect()
    }

    fn value_of<'a>(env: &'a [(String, String)], key: &str) -> Option<&'a str> {
        env.iter()
            .find(|(candidate, _)| candidate.as_str() == key)
            .map(|(_, value)| value.as_str())
    }

    #[test]
    fn every_credential_shaped_parent_variable_is_dropped() {
        // A parent environment of the kind that actually exists: an app started from a shell
        // carries credentials and app-injected config; a session terminal must not.
        let parent = pairs(&[
            ("OPENAI_API_KEY", "sk-test-poison"),
            ("ANTHROPIC_API_KEY", "sk-test-poison"),
            ("AWS_SECRET_ACCESS_KEY", "poison"),
            ("AWS_ACCESS_KEY_ID", "poison"),
            ("GITHUB_TOKEN", "poison"),
            ("GH_TOKEN", "poison"),
            ("COWORKER_API_TOKEN", "poison"),
            ("COWORKER_STATE_DIR", "/tmp/state"),
            ("KDNA_ASSET_PATH", "/tmp/assets"),
            ("VITE_BACKEND_URL", "http://127.0.0.1:8700"),
            ("MY_SESSION_SECRET", "poison"),
            ("SERVICE_PASSWORD", "poison"),
            ("DB_PASSWD", "poison"),
            ("CLIENT_CREDENTIAL_FILE", "/tmp/creds"),
            ("__KDNAWORK_TERMINAL__", "poison"),
            // Not a secret, still not a session variable: the allow-list is not a blacklist.
            ("EDITOR", "vim"),
            // The session variables in the same environment must survive.
            ("PATH", "/usr/bin:/bin"),
            ("HOME", "/Users/example"),
            ("SHELL", "/bin/zsh"),
            ("TERM", "xterm-256color"),
            ("SSH_AUTH_SOCK", "/tmp/ssh-agent.sock"),
        ]);
        let kept = sanitize_env(&parent);

        for (key, value) in &parent {
            if is_denied_env_key(key) || !is_allowed_env_key(key) {
                assert!(value_of(&kept, key).is_none(), "{key} must not reach the session");
                assert!(
                    !kept.iter().any(|(_, kept_value)| kept_value == value),
                    "the value carried by {key} must not reach the session under another name",
                );
            }
        }

        // The exact surviving set: the five session variables, nothing else, values intact.
        assert_eq!(
            as_map(&kept),
            BTreeMap::from([
                ("PATH".to_owned(), "/usr/bin:/bin".to_owned()),
                ("HOME".to_owned(), "/Users/example".to_owned()),
                ("SHELL".to_owned(), "/bin/zsh".to_owned()),
                ("TERM".to_owned(), "xterm-256color".to_owned()),
                ("SSH_AUTH_SOCK".to_owned(), "/tmp/ssh-agent.sock".to_owned()),
            ]),
        );
    }

    #[test]
    fn the_deny_predicate_covers_every_shape_the_alignment_names() {
        for key in [
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "AWS_SECRET_ACCESS_KEY",
            "AWS_ACCESS_KEY_ID",
            "GITHUB_TOKEN",
            "GH_TOKEN",
            "COWORKER_API_TOKEN",
            "MY_APP_SECRET",
            "SESSION_SECRETS",
            "SOME_KEY",
            "DB_PASSWORD",
            "ROOT_PASSWD",
            "SERVICE_PASS",
            "CLIENT_CREDENTIAL",
            "CLIENT_CREDENTIALS",
            "NPM_CONFIG_REGISTRY",
            "PYPI_TOKEN_REGISTRY",
            "PIP_INDEX_URL",
            "VITE_BACKEND_URL",
            "KDNA_MCP_TOKEN",
            "KDNWORK_RC_MARKER",
            "__KDNAWORK_TERMINAL__",
        ] {
            assert!(is_denied_env_key(key), "{key} must be denied by shape");
        }
        // Case does not matter: environments are not case-consistent.
        assert!(is_denied_env_key("openai_api_key"));
        assert!(is_denied_env_key("gh_token"));
        // And the names that are genuinely session variables are not caught by shape.
        for key in ["PATH", "HOME", "SHELL", "TERM", "SSH_AUTH_SOCK", "LANG", "LC_TIME", "TZ"] {
            assert!(is_allowed_env_key(key), "{key} is a session variable");
            assert!(!is_denied_env_key(key), "{key} must not be caught by the deny net");
        }
        // `ZDOTDIR` is not denied as a secret, it is simply not allow-listed (see the test below).
        assert!(!is_allowed_env_key("ZDOTDIR"));
    }

    #[test]
    fn defaults_fill_in_and_zdotdir_is_deliberately_not_passed() {
        // A bare parent: the session still gets a usable PATH and a real TERM.
        let bare = sanitize_env(&pairs(&[("ZDOTDIR", "/some/other/rc"), ("EDITOR", "vim")]));
        assert_eq!(value_of(&bare, "PATH"), Some(PATH_FALLBACK));
        assert_eq!(value_of(&bare, "TERM"), Some(TERM_DEFAULT));
        assert!(
            value_of(&bare, "ZDOTDIR").is_none(),
            "ZDOTDIR must be dropped: the shell then looks for rc files in $HOME, like a fresh \
             system terminal window",
        );
        assert_eq!(
            value_of(&sanitize_env(&[("PATH".to_owned(), "   ".to_owned())]), "PATH"),
            Some(PATH_FALLBACK),
            "a blank PATH is not a PATH",
        );

        // A dumb terminal is treated as no terminal at all — vim/less/htop must not degrade.
        assert_eq!(
            value_of(&sanitize_env(&pairs(&[("TERM", "dumb")])), "TERM"),
            Some(TERM_DEFAULT),
        );

        // Locale selectors survive, including the ones the dispatch did not enumerate.
        let locales = sanitize_env(&pairs(&[("LANG", "en_US.UTF-8"), ("LC_TIME", "de_DE.UTF-8")]));
        assert_eq!(value_of(&locales, "LANG"), Some("en_US.UTF-8"));
        assert_eq!(value_of(&locales, "LC_TIME"), Some("de_DE.UTF-8"));
    }

    #[cfg(not(windows))]
    #[test]
    fn shell_allowlist_accepts_standard_shells_and_rejects_arbitrary_binaries() {
        assert_eq!(validate_allowed_shell("/bin/sh").as_deref(), Ok("/bin/sh"));
        if Path::new("/bin/zsh").is_file() {
            assert_eq!(validate_allowed_shell("/bin/zsh").as_deref(), Ok("/bin/zsh"));
        }
        if Path::new("/bin/bash").is_file() {
            assert_eq!(validate_allowed_shell("/bin/bash").as_deref(), Ok("/bin/bash"));
        }
        for rejected in [
            "",
            "   ",
            "sh",
            "zsh",
            "/usr/bin/python3",
            "/usr/bin/curl",
            "/bin/rm",
            "/tmp/zsh",
            "/bin/../usr/bin/python3",
            "/bin/sh\n--evil",
        ] {
            let err = validate_allowed_shell(rejected).unwrap_err();
            assert!(
                err.starts_with("shell_not_allowed:"),
                "expected shell_not_allowed for '{rejected}', got '{err}'",
            );
        }
    }
}

//! 终端 pty evidence — a REAL shell, no GUI, no webview, no fake console.
//!
//! The desktop shell's terminal (D32, option A: full local authority) is a pty running the
//! user's login shell. The browser gates can only ever see the honest "this window has no
//! terminal" panel — a browser has no local shell — so the real path is proven HERE, against
//! `portable_pty` itself:
//!
//!   · a shell really starts on a pty, in a directory that exists;
//!   · bytes written to the session reach the shell and its output comes back (the echo proves
//!     the whole loop: write → pty → shell → pty → reader thread → sink);
//!   · `kill()` ends it and the process LEAVES the process table (the reader thread reaps it,
//!     so this is checkable from outside rather than asserted about ourselves);
//!   · the default resolution picks the user's `$SHELL` (login shell) and a directory that is
//!     really there, instead of a name the UI could have hard-coded.
//!
//! The tests are unix-only: `resolve_shell`'s fallback chain (zsh → bash → sh) is unix shell
//! vocabulary, and `kill -0` is how "the process is gone" is checked. Windows compiles (the
//! shell resolves to `%COMSPEC%`/powershell and portable-pty uses a ConPTY) but is NOT verified
//! by this file — see the evidence document's 未验范围.
#![cfg(unix)]

use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::{Condvar, Mutex};
use std::time::{Duration, Instant};

use kdna_work_desktop_lib::terminal::{PtySession, PtySink, SpawnOptions};

/// Everything a session sent back. One mutex and one condvar for both directions, so a waiter
/// can never be parked on a lock nobody will signal.
#[derive(Default)]
struct Recorded {
    bytes: Vec<u8>,
    exited: Option<Option<i32>>,
}

/// Records what a session sends back, so the test can wait for real output instead of sleeping
/// and hoping.
#[derive(Default)]
struct Recorder {
    state: Mutex<Recorded>,
    changed: Condvar,
}

impl Recorder {
    fn text(&self) -> String {
        String::from_utf8_lossy(&self.state.lock().unwrap().bytes).into_owned()
    }

    /// Wait until `needle` has appeared `count` times.
    ///
    /// The count matters and is not decoration: a tty ECHOES what is typed, so the marker shows
    /// up once the moment it is written. Requiring it twice is what proves the shell actually
    /// interpreted the line and printed the command's own output.
    fn wait_for_marker(&self, needle: &str, count: usize, within: Duration) -> bool {
        let deadline = Instant::now() + within;
        let mut state = self.state.lock().unwrap();
        loop {
            let seen = String::from_utf8_lossy(&state.bytes).matches(needle).count();
            if seen >= count {
                return true;
            }
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return false;
            }
            let (guard, _) = self
                .changed
                .wait_timeout(state, left.min(Duration::from_millis(100)))
                .unwrap();
            state = guard;
        }
    }

    /// Wait until the session reported that the shell exited. `None` on timeout; `Some(None)`
    /// when the shell went away without a code we could read.
    fn wait_for_exit(&self, within: Duration) -> Option<Option<i32>> {
        let deadline = Instant::now() + within;
        let mut state = self.state.lock().unwrap();
        loop {
            if let Some(code) = state.exited {
                return Some(code);
            }
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return None;
            }
            let (guard, _) = self
                .changed
                .wait_timeout(state, left.min(Duration::from_millis(100)))
                .unwrap();
            state = guard;
        }
    }
}

impl PtySink for Recorder {
    fn on_data(&self, _session_id: &str, data: &[u8]) {
        self.state.lock().unwrap().bytes.extend_from_slice(data);
        self.changed.notify_all();
    }

    fn on_exit(&self, _session_id: &str, exit_code: Option<i32>) {
        self.state.lock().unwrap().exited = Some(exit_code);
        self.changed.notify_all();
    }
}

/// A private directory for one test, removed when the guard drops.
struct TempDir(PathBuf);

impl TempDir {
    fn new(label: &str) -> Self {
        let dir = std::env::temp_dir().join(format!(
            "kdna-pty-test-{}-{}-{label}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0),
        ));
        std::fs::create_dir_all(&dir).expect("create the test directory");
        Self(dir)
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

/// Is this pid still in the process table? `kill -0` says yes for a zombie too, which is why
/// the assertions below wait for the exit callback (the reap) before asking.
fn process_exists(pid: u32) -> bool {
    unsafe { libc::kill(pid as i32, 0) == 0 }
}

#[test]
fn a_shell_echoes_what_is_written_and_leaves_no_process_behind_after_kill() {
    let dir = TempDir::new("echo");
    let sink = std::sync::Arc::new(Recorder::default());
    let session = PtySession::spawn(
        SpawnOptions {
            shell: Some("/bin/sh".to_owned()),
            cwd: Some(dir.0.to_string_lossy().into_owned()),
            cols: 100,
            rows: 30,
        },
        sink.clone(),
    )
    .expect("a real shell should start on a pty");

    // The session reports the shell and cwd it REALLY used — the same two facts the status line
    // shows, so a wrong value here would be a wrong value on screen.
    assert_eq!(session.cwd(), dir.0.to_string_lossy());
    assert_eq!(session.shell(), "/bin/sh");
    assert!(Path::new(session.shell()).is_file(), "the shell must be a real binary");
    let pid = session.process_id().expect("a pty child has a pid");
    assert!(process_exists(pid), "the shell should be running");

    // resize goes through the same path the tab's window resize uses.
    session.resize(120, 40).expect("the pty should accept a resize");

    // The echo proves the whole loop, not just that a process exists.
    let marker = format!("kdna-pty-echo-{}", std::process::id());
    session
        .write(&format!("echo {marker}\n"))
        .expect("writing to the pty should work");
    // Twice: once as the tty's echo of what was typed, once as the shell's own output.
    assert!(
        sink.wait_for_marker(&marker, 2, Duration::from_secs(20)),
        "the shell never ran the command (expected the tty echo AND the command's output); \
         output was {:?}",
        sink.text(),
    );

    session.kill().expect("kill should not fail");
    assert!(
        sink.wait_for_exit(Duration::from_secs(10)).is_some(),
        "the session never reported its exit after kill()",
    );
    assert!(
        !process_exists(pid),
        "pid {pid} is still in the process table after kill()",
    );
}

#[test]
fn the_default_session_is_the_users_login_shell_in_a_directory_that_exists() {
    // Resolution first: whatever the environment says, the answer must be a file on disk.
    let shell = kdna_work_desktop_lib::terminal::resolve_shell();
    assert!(Path::new(&shell).is_file(), "resolve_shell returned {shell:?}, which is not a file");

    // `$SHELL` wins when it is real — that is "the user's own choice".
    if let Ok(from_env) = std::env::var("SHELL") {
        if !from_env.trim().is_empty() && Path::new(from_env.trim()).is_file() {
            assert_eq!(shell, from_env.trim(), "$SHELL should be used when it points at a real shell");
        }
    }

    // A cwd that does not exist must not become the session's cwd (a stale space path is a
    // normal thing to be handed); the fallback has to be a directory that is really there.
    assert_eq!(
        kdna_work_desktop_lib::terminal::resolve_cwd(Some("/nonexistent/kdna-pty-space")),
        kdna_work_desktop_lib::terminal::resolve_cwd(None),
    );
    assert!(Path::new(&kdna_work_desktop_lib::terminal::resolve_cwd(None)).is_dir());

    // And the default path really starts a session (not just a resolved string): the production
    // default is the login shell in the space root, so the test drives exactly that — pinning
    // only the cwd, letting the shell come from the same resolution the app uses.
    let dir = TempDir::new("default");
    let sink = std::sync::Arc::new(Recorder::default());
    let session = PtySession::spawn(
        SpawnOptions {
            shell: None,
            cwd: Some(dir.0.to_string_lossy().into_owned()),
            cols: 80,
            rows: 24,
        },
        sink.clone(),
    )
    .expect("the default shell should start on a pty");
    assert_eq!(session.shell(), shell);
    assert_eq!(session.cwd(), dir.0.to_string_lossy());

    let marker = format!("kdna-pty-login-{}", std::process::id());
    session
        .write(&format!("echo {marker}\n"))
        .expect("writing to the pty should work");
    assert!(
        sink.wait_for_marker(&marker, 2, Duration::from_secs(30)),
        "the login shell never ran the command; output was {:?}",
        sink.text(),
    );
    let pid = session.process_id().expect("a pty child has a pid");
    session.kill().expect("kill should not fail");
    assert!(sink.wait_for_exit(Duration::from_secs(10)).is_some());
    assert!(!process_exists(pid), "pid {pid} outlived kill()");
}

#[test]
fn a_session_that_exits_on_its_own_is_reported_and_killing_it_again_is_harmless() {
    let dir = TempDir::new("exit");
    let sink = std::sync::Arc::new(Recorder::default());
    let session = PtySession::spawn(
        SpawnOptions {
            shell: Some("/bin/sh".to_owned()),
            cwd: Some(dir.0.to_string_lossy().into_owned()),
            ..SpawnOptions::default()
        },
        sink.clone(),
    )
    .expect("a real shell should start on a pty");
    let pid = session.process_id().expect("a pty child has a pid");
    session.write("exit 3\n").expect("writing to the pty should work");
    let code = sink.wait_for_exit(Duration::from_secs(15));
    assert!(code.is_some(), "the shell's own exit was never reported");
    assert_eq!(code, Some(Some(3)), "the shell exited with 3 — the event must carry that code");
    assert!(!process_exists(pid), "pid {pid} survived its own exit");
    // The tab can be closed after the shell already quit; that must not be an error.
    session.kill().expect("kill after the shell exited should be harmless");
}

/// Keep the compiler honest about the helpers' shapes without depending on `ps` output parsing.
#[test]
fn process_probe_matches_the_os_view() {
    let mut child = Command::new("/bin/sh").arg("-c").arg("sleep 30").spawn().expect("spawn sleep");
    let pid = child.id();
    assert!(process_exists(pid));
    let _ = child.kill();
    let _ = child.wait();
    assert!(!process_exists(pid));
}

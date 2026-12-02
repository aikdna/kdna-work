//! 终端 environment evidence — the REAL spawn path, with the parent environment poisoned.
//!
//! Owner alignment round (2026-09-18): the 终端 tab stays a real local shell (option A), but its
//! environment is **rebuilt like a new system-terminal window** instead of inheriting this app's
//! process environment. The contract has two halves and both are proven here against a real shell
//! on a real pty (no GUI, no webview, no fake console):
//!
//!   · `src/terminal.rs`'s `env_tests` prove the pure function (`sanitize_env`) key by key;
//!   · THIS file proves the function is really wired into `PtySession::spawn`. The test process
//!     first sets `OPENAI_API_KEY` / `AWS_SECRET_ACCESS_KEY` / `GITHUB_TOKEN` / `COWORKER_API_TOKEN`
//!     (and a non-secret app-injected name) to a test poison, then starts a shell through the
//!     production path and looks inside it with `printenv` and `env`. If the sanitizing step were
//!     removed — or bypassed by a test-only shortcut — these tests go red and name the variables
//!     that leaked. That red control was really run; both raw runs are quoted in
//!     `docs/checkpoints/general-agent-closure/evidence/UI_STEP18_20260918.md`, 环境对齐一节;
//!   · the login-shell + user-rc half is proven in the other direction: `HOME` points at a temp
//!     directory holding rc files that export a marker, and the marker must come back out of the
//!     shell. Dropping the rc files would be a different product (a shell that cannot see the
//!     user's own exports); it is not what this change does.
//!
//! `ZDOTDIR` is set to a nonexistent directory in the test process as part of that proof: it is not
//! on the allow-list, so the shell has to look for rc files under `$HOME`, where the marker lives.
//!
//! Reading the output without racing the shell: every sentinel is **computed inside the shell**
//! (`printf 'ENVBEGIN%d\n' "$((11+11))"` → `ENVBEGIN22`), so the string that is waited for cannot
//! appear in the echo or redraw of what was typed. Waiting for it is therefore waiting for the
//! command's own output, with no "it must appear twice" counting.
//!
//! Safety: the shell runs with an isolated `HOME` (no rc file of the user's is in play), so the
//! dumped environment holds the allow-listed session variables and nothing else — this file still
//! never prints a whole environment. Failure messages name keys, never values.
//!
//! Unix-only, like `terminal_pty.rs`: the login-shell fallback chain is unix vocabulary. Windows
//! compiles but is NOT verified here (see the evidence document's 未验范围).
#![cfg(unix)]

use std::path::PathBuf;
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use kdna_work_desktop_lib::terminal::{is_denied_env_key, PtySession, PtySink, SpawnOptions};

/// The literal poison values. Test constants, never real credentials.
const POISON: &str = "sk-test-poison";
const POISON_TOKEN: &str = "token-test-poison";
const APP_INJECTED: &str = "app-injected-test-value";

/// Sentinels the shell computes for itself (see the header). `ENVBEGIN22` can only come from the
/// shell's own output, never from the echo of the line that asked for it.
const BEGIN_SENTINEL: &str = "ENVBEGIN22";
const END_SENTINEL: &str = "ENVEND42";
const BEGIN_PRINT: &str = "printf 'ENVBEGIN%d\\n' \"$((11+11))\"; ";
const END_PRINT: &str = "printf 'ENVEND%d\\n' \"$((31+11))\"";

/// These tests mutate the TEST PROCESS environment (that is the whole point: the production spawn
/// path must be shown to ignore it), so they take turns instead of racing each other.
static ENV_LOCK: Mutex<()> = Mutex::new(());

/// Sets environment variables for the duration of a test and puts the process back afterwards.
struct EnvGuard {
    saved: Vec<(String, Option<String>)>,
}

impl EnvGuard {
    fn set(pairs: &[(&str, &str)]) -> Self {
        let mut saved = Vec::new();
        for (key, value) in pairs {
            saved.push(((*key).to_owned(), std::env::var(key).ok()));
            std::env::set_var(key, value);
        }
        Self { saved }
    }
}

impl Drop for EnvGuard {
    fn drop(&mut self) {
        for (key, previous) in &self.saved {
            match previous {
                Some(value) => std::env::set_var(key, value),
                None => std::env::remove_var(key),
            }
        }
    }
}

/// A private directory for one test, removed when the guard drops.
struct TempDir(PathBuf);

impl TempDir {
    fn new(label: &str) -> Self {
        let dir = std::env::temp_dir().join(format!(
            "kdna-pty-env-{}-{}-{label}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0),
        ));
        std::fs::create_dir_all(&dir).expect("create the test directory");
        Self(dir)
    }

    fn as_str(&self) -> &str {
        self.0.to_str().expect("the temp path is valid UTF-8")
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

/// Everything a session sent back, exactly as in `terminal_pty.rs`.
#[derive(Default)]
struct Recorded {
    bytes: Vec<u8>,
    exited: Option<Option<i32>>,
}

#[derive(Default)]
struct Recorder {
    state: Mutex<Recorded>,
    changed: Condvar,
}

impl Recorder {
    fn text(&self) -> String {
        String::from_utf8_lossy(&self.state.lock().unwrap().bytes).into_owned()
    }

    /// Wait until `needle` has appeared (once is enough: the sentinels are shell-computed).
    fn wait_for_marker(&self, needle: &str, within: Duration) -> bool {
        let deadline = Instant::now() + within;
        let mut state = self.state.lock().unwrap();
        loop {
            if String::from_utf8_lossy(&state.bytes).contains(needle) {
                return true;
            }
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return false;
            }
            let (guard, _) = self
                .changed
                .wait_timeout(state, left.min(Duration::from_millis(50)))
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

/// Drop CSI escape sequences — a prompt or a line editor paints them anywhere, and they must not
/// confuse a line-oriented reading of what the shell printed.
fn strip_ansi(text: &str) -> String {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut index = 0;
    while index < bytes.len() {
        if bytes[index] == 0x1b && index + 1 < bytes.len() {
            let mut cursor = index + 1;
            if bytes[cursor] == b'[' {
                cursor += 1;
                while cursor < bytes.len() && !(0x40..=0x7e).contains(&bytes[cursor]) {
                    cursor += 1;
                }
                index = (cursor + 1).min(bytes.len());
                continue;
            }
            // Two-byte escapes (`\x1b=` / `\x1b>`) and anything unknown: skip the ESC only.
            index += 2;
            continue;
        }
        out.push(bytes[index]);
        index += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// What the shell itself printed between the two sentinels.
fn payload(text: &str, begin: &str, end: &str) -> String {
    let text = strip_ansi(text);
    let Some(from) = text.find(begin).map(|i| i + begin.len()) else {
        panic!("the shell never printed {begin}: it is not usable");
    };
    let Some(to) = text[from..].find(end).map(|i| from + i) else {
        panic!("the shell printed {begin} but never {end}: the command did not finish");
    };
    text[from..to].to_owned()
}

/// `KEY=VALUE` lines of an `env` dump, carriage returns removed.
fn env_map(section: &str) -> Vec<(String, String)> {
    let mut entries = Vec::new();
    for line in section.split('\n') {
        let line = line.trim_matches(|c| c == '\r' || c == ' ');
        let Some((key, value)) = line.split_once('=') else {
            continue;
        };
        let mut chars = key.chars();
        let valid = matches!(chars.next(), Some(c) if c.is_ascii_alphabetic() || c == '_')
            && chars.all(|c| c.is_ascii_alphanumeric() || c == '_');
        if valid {
            entries.push((key.to_owned(), value.to_owned()));
        }
    }
    entries
}

fn value_of<'a>(entries: &'a [(String, String)], key: &str) -> Option<&'a str> {
    entries
        .iter()
        .find(|(candidate, _)| candidate == key)
        .map(|(_, value)| value.as_str())
}

/// Poison the parent environment, spawn the production default shell, and look inside it.
#[test]
fn poisoned_secret_variables_never_reach_the_shell() {
    let _turn = ENV_LOCK.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    // An isolated HOME with no rc files: nothing the user's own setup exports can mix in, so what
    // the shell sees is exactly what the sanitizing step let through. It is also what keeps real
    // credentials out of this run's environment entirely.
    let home = TempDir::new("home");
    let dir = TempDir::new("cwd");
    let _env = EnvGuard::set(&[
        ("HOME", home.as_str()),
        ("OPENAI_API_KEY", POISON),
        ("ANTHROPIC_API_KEY", POISON),
        ("AWS_SECRET_ACCESS_KEY", POISON),
        ("AWS_ACCESS_KEY_ID", POISON),
        ("GITHUB_TOKEN", POISON_TOKEN),
        ("GH_TOKEN", POISON_TOKEN),
        ("COWORKER_API_TOKEN", POISON_TOKEN),
        ("MY_SESSION_SECRET", POISON),
        ("APP_INJECTED_MARKER", APP_INJECTED),
    ]);

    let sink = Arc::new(Recorder::default());
    let session = PtySession::spawn(
        SpawnOptions {
            shell: None,
            cwd: Some(dir.as_str().to_owned()),
            cols: 400,
            rows: 50,
        },
        sink.clone(),
    )
    .expect("the production default shell should start on a pty");

    // Every name the dispatch requires is asked for by itself: `printenv NAME` exits 1 exactly when
    // the shell does not have it, and that exit code is what the assertions read.
    const PROBED: &[&str] = &[
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "GITHUB_TOKEN",
        "COWORKER_API_TOKEN",
        "MY_SESSION_SECRET",
        "APP_INJECTED_MARKER",
    ];
    let probes = PROBED
        .iter()
        .map(|key| format!("printenv {key} >/dev/null 2>&1; echo \"{key}:rc=$?\"; "))
        .collect::<String>();
    session
        .write(&format!("{BEGIN_PRINT}{probes}env; {END_PRINT}\n"))
        .expect("writing to the pty should work");
    assert!(
        sink.wait_for_marker(END_SENTINEL, Duration::from_secs(40)),
        "the shell never finished the probe; it is not usable",
    );
    let body = payload(&sink.text(), BEGIN_SENTINEL, END_SENTINEL);

    // ① Each poisoned name, one by one: the shell does not have it (`printenv` exit code 1).
    let leaked: Vec<&str> = PROBED
        .iter()
        .copied()
        .filter(|key| !body.contains(&format!("{key}:rc=1")))
        .collect();
    assert!(
        leaked.is_empty(),
        "these variables reached the shell and must be rebuilt away: {leaked:?}",
    );

    // ② The dump itself: no credential-shaped name, no poison value under any name.
    let entries = env_map(&body);
    let denied: Vec<&str> = entries
        .iter()
        .map(|(key, _)| key.as_str())
        .filter(|key| is_denied_env_key(key))
        .collect();
    assert!(
        denied.is_empty(),
        "credential-shaped variables are present in the shell environment: {denied:?}",
    );
    for poison in [POISON, POISON_TOKEN, APP_INJECTED] {
        assert!(
            !body.contains(poison),
            "a value from the app's environment survived into the shell (the value itself is \
             withheld from this message on purpose); find the key that still holds it",
        );
    }
    assert!(
        value_of(&entries, "APP_INJECTED_MARKER").is_none(),
        "a name that is neither a secret nor a session variable reached the shell",
    );

    // ③ The session variables are intact, so this is a usable terminal and not an empty one.
    assert_eq!(
        value_of(&entries, "HOME"),
        Some(home.as_str()),
        "the session's HOME must be the parent's HOME, passed through",
    );
    assert_eq!(
        value_of(&entries, "SHELL"),
        Some(session.shell()),
        "the session's SHELL must be the shell it really runs",
    );
    for key in ["PATH", "TERM"] {
        assert!(
            value_of(&entries, key).is_some_and(|value| !value.trim().is_empty()),
            "{key} must be present and non-empty in a usable terminal",
        );
    }
    assert!(session.process_id().is_some(), "a real shell has a pid");
    session.kill().expect("kill should not fail");
}

/// The other direction: sanitizing must not cost the user their own login-shell setup.
#[test]
fn the_login_shell_still_reads_the_users_rc_files() {
    let _turn = ENV_LOCK.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    let home = TempDir::new("rc-home");
    let marker = format!("kdna-rc-marker-{}", std::process::id());
    // Every name a login shell might use, so the assertion holds whatever `$SHELL` is: a
    // login+interactive zsh reads .zshenv/.zprofile/.zshrc, bash reads .bash_profile/.profile.
    for name in [
        ".zshenv",
        ".zprofile",
        ".zshrc",
        ".zlogin",
        ".bash_profile",
        ".bash_login",
        ".bashrc",
        ".profile",
    ] {
        std::fs::write(
            home.0.join(name),
            format!("export KDNWORK_RC_MARKER={marker}\n"),
        )
        .expect("write the rc file");
    }
    // `HOME` is what the shell must use (it is on the allow-list). `ZDOTDIR` is set to a directory
    // that does not exist precisely because it must NOT be passed through — if it were, the shell
    // would look for rc files there and the marker would never appear.
    let _env = EnvGuard::set(&[
        ("HOME", home.as_str()),
        ("ZDOTDIR", "/nonexistent/kdna-zdotdir"),
    ]);

    let sink = Arc::new(Recorder::default());
    let session = PtySession::spawn(
        SpawnOptions {
            shell: None,
            cwd: Some(home.as_str().to_owned()),
            cols: 400,
            rows: 50,
        },
        sink.clone(),
    )
    .expect("the production default shell should start on a pty");

    // The value of the marker is only knowable inside the shell, so waiting for `MARK=<marker>`
    // cannot be satisfied by an echo of what was typed.
    session
        .write(&format!(
            "{BEGIN_PRINT}printf 'MARK=%s\\n' \"$KDNWORK_RC_MARKER\"; {END_PRINT}\n"
        ))
        .expect("writing to the pty should work");
    assert!(
        sink.wait_for_marker(END_SENTINEL, Duration::from_secs(40)),
        "the login shell never finished the probe; it is not usable",
    );
    let body = payload(&sink.text(), BEGIN_SENTINEL, END_SENTINEL);
    assert!(
        body.contains(&format!("MARK={marker}")),
        "the login shell did not run the user's rc file from HOME: the sanitized environment broke \
         the `$SHELL -l` path (the marker was never exported)",
    );
    assert!(
        session.process_id().is_some(),
        "a real login shell has a pid",
    );
    session.kill().expect("kill should not fail");
}

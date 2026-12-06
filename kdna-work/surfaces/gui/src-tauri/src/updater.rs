//! Self-controlled, strictly one-shot auto-update channel.
//!
//! Packaged releases select their HTTPS manifest directory at build time.
//! Stable and test builds have separate settings. Source builds can leave both unset.
//!
//! Update checks are strictly one-shot: once on startup (after a short settle
//! delay) or on explicit manual user click. There is NO periodic timer, loop,
//! or background heartbeat polling.

use serde::Serialize;
use std::time::{Duration, Instant};
use tauri::{async_runtime::Mutex, ipc::Channel, AppHandle, Emitter};
use tauri_plugin_updater::{Update, UpdaterExt};
use url::Url;

const CHANNEL_UNAVAILABLE: &str = "update_channel_unavailable";
const PROGRESS_INTERVAL: Duration = Duration::from_millis(150);
static APPLY_LOCK: Mutex<()> = Mutex::const_new(());

/// The channel this build serves. Build-time value (baked via build.rs) with a
/// runtime env override so a test channel can be exercised without a rebuild.
pub fn channel() -> String {
    let configured = std::env::var("KDNAWORK_UPDATE_CHANNEL")
        .unwrap_or_else(|_| env!("KDNAWORK_UPDATE_CHANNEL").to_string());
    if configured.is_empty() {
        "stable".to_string()
    } else {
        configured
    }
}

fn is_valid_channel_segment(channel: &str) -> bool {
    !channel.is_empty()
        && channel.len() <= 32
        && channel
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
}

fn resolve_feed_url(channel: &str, configured_base: Option<&str>) -> Result<Url, String> {
    if !is_valid_channel_segment(channel) {
        return Err(CHANNEL_UNAVAILABLE.to_string());
    }
    let base = configured_base
        .map(str::trim)
        .filter(|base| {
            !base.is_empty()
                && !base.eq_ignore_ascii_case("none")
                && !base.eq_ignore_ascii_case("disabled")
        })
        .ok_or_else(|| CHANNEL_UNAVAILABLE.to_string())?;
    let invalid_feed = || "The update feed must be an HTTPS manifest directory URL".to_string();
    let mut endpoint = Url::parse(base).map_err(|_| invalid_feed())?;
    if endpoint.scheme() != "https"
        || !endpoint.has_host()
        || !endpoint.username().is_empty()
        || endpoint.password().is_some()
        || endpoint.query().is_some()
        || endpoint.fragment().is_some()
    {
        return Err(invalid_feed());
    }
    let manifest = match channel {
        "stable" => "latest.json".to_string(),
        other => format!("latest-{other}.json"),
    };
    endpoint
        .path_segments_mut()
        .map_err(|_| invalid_feed())?
        .pop_if_empty()
        .push(&manifest);
    Ok(endpoint)
}

fn resolve_channel_feed(
    channel: &str,
    default_feed: Option<&str>,
    test_feed: Option<&str>,
) -> Result<Url, String> {
    let feed = if channel == "test" {
        test_feed
    } else {
        default_feed
    };
    resolve_feed_url(channel, feed)
}

fn feed_url(channel: &str) -> Result<Url, String> {
    resolve_channel_feed(
        channel,
        option_env!("KDNAWORK_UPDATE_FEED_BASE_URL"),
        option_env!("KDNAWORK_UPDATE_TEST_FEED_BASE_URL"),
    )
}

/// Shape of an available update, relayed to the SPA as the `updater:update-*`
/// event payload / command return value.
#[derive(Clone, Serialize)]
pub struct UpdateInfo {
    pub version: String,
    pub date: Option<String>,
    pub body: Option<String>,
    pub channel: String,
    pub feed_url: String,
}

#[derive(Serialize)]
pub struct UpdateChannelInfo {
    pub version: String,
    pub channel: String,
    pub feed_url: Option<String>,
}

fn to_info(update: &Update, channel: &str, endpoint: &Url) -> UpdateInfo {
    UpdateInfo {
        version: update.version.clone(),
        date: update.date.map(|d| d.to_string()),
        body: update.body.clone(),
        channel: channel.to_string(),
        feed_url: endpoint.to_string(),
    }
}

fn updater(app: &AppHandle, endpoint: &Url) -> Result<tauri_plugin_updater::Updater, String> {
    let builder = app
        .updater_builder()
        .endpoints(vec![endpoint.clone()])
        .map_err(|e| format!("updater config failed: {e}"))?;
    builder
        .build()
        .map_err(|e| format!("updater init failed: {e}"))
}

/// Ask the feed whether a newer version exists. `Ok(None)` = up to date.
async fn check_now(
    app: &AppHandle,
    channel: &str,
    endpoint: &Url,
) -> Result<Option<UpdateInfo>, String> {
    let updater = updater(app, endpoint)?;
    match updater.check().await {
        Ok(Some(update)) => Ok(Some(to_info(&update, channel, endpoint))),
        Ok(None) => Ok(None),
        Err(e) => Err(format!("update check failed: {e}")),
    }
}

/// Manual "check for updates" from the Settings UI. When an update exists it is
/// announced through the same event as the auto-check, so the banner appears
/// either way and the user has one install path.
#[tauri::command]
pub async fn check_for_update(app: AppHandle) -> Result<Option<UpdateInfo>, String> {
    let channel = channel();
    let endpoint = feed_url(&channel)?;
    let info = check_now(&app, &channel, &endpoint).await?;
    if let Some(info) = &info {
        let _ = app.emit("updater:update-available", info.clone());
    }
    Ok(info)
}

/// The channel + feed this build serves (for the Settings UI to display).
#[tauri::command]
pub fn current_update_channel(app: AppHandle) -> UpdateChannelInfo {
    let channel = channel();
    let feed_url = feed_url(&channel).ok().map(|endpoint| endpoint.to_string());
    UpdateChannelInfo {
        version: app.package_info().version.to_string(),
        channel,
        feed_url,
    }
}

#[derive(Serialize)]
#[serde(tag = "phase", rename_all = "snake_case")]
pub enum UpdateProgress {
    Downloading {
        downloaded_bytes: u64,
        total_bytes: Option<u64>,
    },
    Verifying,
    Installing,
    Restarting,
}

#[derive(Default)]
struct DownloadCounter {
    downloaded_bytes: u64,
    last_report: Option<Instant>,
}

impl DownloadCounter {
    fn record(
        &mut self,
        chunk_len: usize,
        content_length: Option<u64>,
        now: Instant,
    ) -> Option<(u64, Option<u64>)> {
        if chunk_len == 0 {
            return None;
        }
        self.downloaded_bytes = self.downloaded_bytes.saturating_add(chunk_len as u64);
        let total = content_length.filter(|&bytes| bytes >= self.downloaded_bytes);
        let complete = total == Some(self.downloaded_bytes);
        let due = self
            .last_report
            .is_none_or(|last| now.duration_since(last) >= PROGRESS_INTERVAL);
        if complete || due {
            self.last_report = Some(now);
            Some((self.downloaded_bytes, total))
        } else {
            None
        }
    }
}

#[derive(Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ApplyUpdateOutcome {
    UpToDate,
    Restarting,
}

/// Download and validate the update, then install and restart. Progress belongs
/// to the calling webview's invocation.
#[tauri::command]
pub async fn apply_update(
    app: AppHandle,
    progress: Channel<UpdateProgress>,
) -> Result<ApplyUpdateOutcome, String> {
    let _install = APPLY_LOCK
        .try_lock()
        .map_err(|_| "update already in progress")?;
    let endpoint = feed_url(&channel())?;
    let updater = updater(&app, &endpoint)?;
    let Some(update) = updater
        .check()
        .await
        .map_err(|e| format!("update check failed: {e}"))?
    else {
        return Ok(ApplyUpdateOutcome::UpToDate);
    };

    let _ = progress.send(UpdateProgress::Downloading {
        downloaded_bytes: 0,
        total_bytes: None,
    });
    let mut counter = DownloadCounter::default();
    let bytes = update
        .download(
            |chunk_len, content_length| {
                if let Some((downloaded_bytes, total_bytes)) =
                    counter.record(chunk_len, content_length, Instant::now())
                {
                    let _ = progress.send(UpdateProgress::Downloading {
                        downloaded_bytes,
                        total_bytes,
                    });
                }
            },
            || {
                // The pinned updater calls this at EOF, before signature verification.
                let _ = progress.send(UpdateProgress::Verifying);
            },
        )
        .await
        .map_err(|e| format!("update download or verification failed: {e}"))?;

    let _ = progress.send(UpdateProgress::Installing);
    // Use the public installer entry point, which validates the signed package again.
    update
        .install(bytes)
        .map_err(|e| format!("update install failed: {e}"))?;

    let _ = progress.send(UpdateProgress::Restarting);
    // Let Tauri stop the sidecar and release the single-instance socket before reopening.
    // Windows installers exit the process themselves.
    #[cfg(not(target_os = "windows"))]
    app.request_restart();
    Ok(ApplyUpdateOutcome::Restarting)
}

/// One-shot deferred startup check: give the app a few seconds to settle
/// (sidecar up, UI drawn) before a single network call, then notify the SPA if
/// a newer release exists. Exits immediately afterwards — never loops or polls.
pub fn spawn_auto_check(app: &AppHandle) {
    let channel = channel();
    let Ok(endpoint) = feed_url(&channel) else {
        return;
    };
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(std::time::Duration::from_secs(5)).await;
        match check_now(&app, &channel, &endpoint).await {
            Ok(Some(info)) => {
                let _ = app.emit("updater:update-available", info);
            }
            Ok(None) => {}
            // Feed unreachable (offline, or a test-channel window where the newest
            // release only serves its own channel's manifest) is expected and
            // SILENT — never a user-facing error on the quiet auto-check.
            Err(e) => eprintln!("[updater] auto-check (quiet): {e}"),
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn download_progress_accumulates_even_between_reports() {
        let mut progress = DownloadCounter::default();
        let start = Instant::now();
        let total = Some(100_000);
        assert_eq!(progress.record(100, total, start), Some((100, total)));
        assert_eq!(progress.record(900, total, start), None);
        let next = start + PROGRESS_INTERVAL;
        assert_eq!(progress.record(4_000, total, next), Some((5_000, total)));
        assert_eq!(progress.record(95_000, total, next), Some((100_000, total)));
    }

    #[test]
    fn download_progress_does_not_invent_a_total() {
        let mut progress = DownloadCounter::default();
        let start = Instant::now();
        assert_eq!(progress.record(0, Some(100), start), None);
        assert_eq!(progress.record(12, None, start), Some((12, None)));
        assert_eq!(
            progress.record(4, Some(0), start + PROGRESS_INTERVAL),
            Some((16, None))
        );
        assert_eq!(
            progress.record(1, Some(5), start + PROGRESS_INTERVAL * 2),
            Some((17, None))
        );
    }

    #[test]
    fn source_builds_have_no_default_feed() {
        assert_eq!(
            resolve_feed_url("stable", None).unwrap_err(),
            CHANNEL_UNAVAILABLE
        );
        assert_eq!(
            resolve_feed_url("stable", Some(" ")).unwrap_err(),
            CHANNEL_UNAVAILABLE
        );
        let tauri_conf: serde_json::Value =
            serde_json::from_str(include_str!("../tauri.conf.json"))
                .expect("tauri.conf.json must parse");
        let endpoints = tauri_conf["plugins"]["updater"]["endpoints"]
            .as_array()
            .expect("plugins.updater.endpoints must be an array");
        assert!(endpoints.is_empty());
    }

    #[test]
    fn test_channel_uses_only_its_own_feed() {
        let stable = Some("https://stable.example.com/work/releases/latest/download");
        let test = Some("https://updates.example.com/work-test/");
        assert_eq!(
            resolve_channel_feed("stable", stable, test)
                .unwrap()
                .as_str(),
            "https://stable.example.com/work/releases/latest/download/latest.json"
        );
        assert_eq!(
            resolve_channel_feed("test", stable, test).unwrap().as_str(),
            "https://updates.example.com/work-test/latest-test.json"
        );
        for (channel, default_feed, test_feed) in [
            ("test", stable, None),
            ("test", stable, Some("disabled")),
            ("stable", None, test),
        ] {
            assert_eq!(
                resolve_channel_feed(channel, default_feed, test_feed).unwrap_err(),
                CHANNEL_UNAVAILABLE
            );
        }
        assert!(resolve_channel_feed("test", stable, Some("http://localhost")).is_err());
    }

    #[test]
    fn custom_channel_and_override_validation() {
        let beta = resolve_feed_url("beta", Some("https://updates.example.com/releases"))
            .expect("beta channel should resolve");
        assert_eq!(
            beta.as_str(),
            "https://updates.example.com/releases/latest-beta.json"
        );

        let custom = resolve_feed_url("stable", Some("https://updates.example.com/releases/"))
            .expect("custom https feed should resolve");
        assert_eq!(
            custom.as_str(),
            "https://updates.example.com/releases/latest.json"
        );

        assert_eq!(
            resolve_feed_url("stable", Some("none")).unwrap_err(),
            CHANNEL_UNAVAILABLE
        );
        assert_eq!(
            resolve_feed_url("stable", Some("disabled")).unwrap_err(),
            CHANNEL_UNAVAILABLE
        );

        // Reject insecure schemes, credentials, queries, fragments, and unsafe channels.
        assert!(resolve_feed_url("stable", Some("http://example.com/releases")).is_err());
        assert!(
            resolve_feed_url("stable", Some("https://user:pass@example.com/releases")).is_err()
        );
        assert!(resolve_feed_url("stable", Some("https://example.com/releases?x=1")).is_err());
        assert!(resolve_feed_url("stable", Some("https://example.com/releases#frag")).is_err());
        assert!(resolve_feed_url("../evil", None).is_err());
        assert!(resolve_feed_url("", None).is_err());
    }
}

//! macOS system sleep/wake observer (`NSWorkspaceDidWakeNotification`).
//!
//! When the user's Mac wakes from sleep (e.g. lid opened), long-lived IM WebSockets
//! (Feishu / Slack) and Telegram long-poll HTTP sockets can sit half-open until TCP
//! timeouts fire minutes later. This module subscribes to AppKit's shared workspace
//! notification center using the existing `objc2` / `block2` crates (zero new dependencies)
//! and posts `POST http://127.0.0.1:<port>/v1/channels/wake` with the per-launch
//! `X-Kdna-Work-Token` header on a background thread so every channel reconnects cleanly.

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::time::{Duration, Instant};

const WAKE_DEBOUNCE: Duration = Duration::from_secs(3);
const NETWORK_SETTLE_DELAY: Duration = Duration::from_millis(1500);
const RETRY_DELAY: Duration = Duration::from_secs(2);
const HTTP_TIMEOUT: Duration = Duration::from_secs(8);

/// Format the loopback HTTP/1.1 request to wake the local `kdna-work-server` channels.
pub fn build_wake_http_request(port: u16, api_token: &str) -> String {
    format!(
        "POST /v1/channels/wake HTTP/1.1\r\n\
         Host: 127.0.0.1:{port}\r\n\
         X-Kdna-Work-Token: {api_token}\r\n\
         Content-Type: application/json\r\n\
         Content-Length: 2\r\n\
         Connection: close\r\n\
         \r\n\
         {{}}"
    )
}

/// Send one loopback `POST /v1/channels/wake` over TCP (never touches non-loopback addresses).
pub fn post_channels_wake(port: u16, api_token: &str) -> std::io::Result<bool> {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream = TcpStream::connect_timeout(&addr, HTTP_TIMEOUT)?;
    let _ = stream.set_read_timeout(Some(HTTP_TIMEOUT));
    let _ = stream.set_write_timeout(Some(HTTP_TIMEOUT));
    let req = build_wake_http_request(port, api_token);
    stream.write_all(req.as_bytes())?;
    let _ = stream.flush();
    let mut buf = [0u8; 256];
    let n = stream.read(&mut buf).unwrap_or(0);
    let head = String::from_utf8_lossy(&buf[..n]);
    Ok(head.starts_with("HTTP/1.1 200") || head.starts_with("HTTP/1.0 200"))
}

fn should_fire_debounced(last_fired: &mut Option<Instant>, now: Instant) -> bool {
    if let Some(prev) = *last_fired {
        if now.duration_since(prev) < WAKE_DEBOUNCE {
            return false;
        }
    }
    *last_fired = Some(now);
    true
}

#[cfg(target_os = "macos")]
mod platform {
    use super::*;
    use std::ptr::NonNull;
    use std::sync::{Arc, Mutex};

    use block2::RcBlock;
    use objc2::rc::Retained;
    use objc2::runtime::{AnyClass, AnyObject};
    use objc2::msg_send;
    use objc2_foundation::NSString;

    #[link(name = "AppKit", kind = "framework")]
    extern "C" {}

    /// Owns the registered `NSWorkspaceDidWakeNotification` observer for the app lifetime.
    /// Dropping removes the observer from `NSWorkspace.sharedWorkspace.notificationCenter`.
    pub struct WakeObserverGuard {
        // Held as raw pointers behind a Mutex so the struct is Send + Sync for Tauri `app.manage`.
        // `Drop` releases both the observer registration and retained objects cleanly.
        inner: Mutex<Option<MacObserver>>,
    }

    struct MacObserver {
        notification_center: Retained<AnyObject>,
        observer_token: Retained<AnyObject>,
        _block: RcBlock<dyn Fn(NonNull<AnyObject>)>,
    }

    // SAFETY: `MacObserver` is only mutated on creation/drop and AppKit's notification center
    // handles thread-safe dispatch of `removeObserver:`.
    unsafe impl Send for MacObserver {}

    impl Drop for WakeObserverGuard {
        fn drop(&mut self) {
            if let Ok(mut slot) = self.inner.lock() {
                if let Some(obs) = slot.take() {
                    unsafe {
                        let _: () = msg_send![
                            &*obs.notification_center,
                            removeObserver: &*obs.observer_token
                        ];
                    }
                }
            }
        }
    }

    pub fn install(port: u16, api_token: String) -> Option<WakeObserverGuard> {
        let ws_cls = AnyClass::get(c"NSWorkspace")?;
        unsafe {
            let ws: *mut AnyObject = msg_send![ws_cls, sharedWorkspace];
            if ws.is_null() {
                return None;
            }
            let nc_raw: *mut AnyObject = msg_send![ws, notificationCenter];
            let nc = Retained::retain(nc_raw)?;

            let wake_name = NSString::from_str("NSWorkspaceDidWakeNotification");
            let last_fired = Arc::new(Mutex::new(None::<Instant>));
            let token_for_block = api_token;

            let block = RcBlock::new(move |_notification: NonNull<AnyObject>| {
                if let Ok(mut guard) = last_fired.lock() {
                    if !should_fire_debounced(&mut guard, Instant::now()) {
                        return;
                    }
                }
                let tok = token_for_block.clone();
                std::thread::spawn(move || {
                    // Brief pause for macOS Wi-Fi/DNS interface bring-up after wake.
                    std::thread::sleep(NETWORK_SETTLE_DELAY);
                    if post_channels_wake(port, &tok).is_err() {
                        std::thread::sleep(RETRY_DELAY);
                        let _ = post_channels_wake(port, &tok);
                    }
                });
            });

            let nil_obj: *mut AnyObject = std::ptr::null_mut();
            let nil_queue: *mut AnyObject = std::ptr::null_mut();
            let token_raw: *mut AnyObject = msg_send![
                &*nc,
                addObserverForName: &*wake_name,
                object: nil_obj,
                queue: nil_queue,
                usingBlock: &*block
            ];
            let observer_token = Retained::retain(token_raw)?;

            Some(WakeObserverGuard {
                inner: Mutex::new(Some(MacObserver {
                    notification_center: nc,
                    observer_token,
                    _block: block,
                })),
            })
        }
    }
}

#[cfg(not(target_os = "macos"))]
mod platform {
    pub struct WakeObserverGuard;

    pub fn install(_port: u16, _api_token: String) -> Option<WakeObserverGuard> {
        None
    }
}

pub use platform::WakeObserverGuard;

/// Install the platform sleep/wake observer (macOS `NSWorkspaceDidWakeNotification`).
pub fn install(port: u16, api_token: String) -> Option<WakeObserverGuard> {
    platform::install(port, api_token)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    #[test]
    fn build_request_sets_loopback_host_and_sidecar_token() {
        let req = build_wake_http_request(18765, "tok-abc123");
        assert!(req.starts_with("POST /v1/channels/wake HTTP/1.1\r\n"));
        assert!(req.contains("Host: 127.0.0.1:18765\r\n"));
        assert!(req.contains("X-Kdna-Work-Token: tok-abc123\r\n"));
        assert!(req.ends_with("\r\n\r\n{}"));
    }

    #[test]
    fn debounce_suppresses_burst_wakes_and_allows_after_window() {
        let mut last = None;
        let t0 = Instant::now();
        assert!(should_fire_debounced(&mut last, t0));
        assert!(!should_fire_debounced(&mut last, t0 + Duration::from_secs(1)));
        assert!(should_fire_debounced(&mut last, t0 + WAKE_DEBOUNCE));
    }

    #[test]
    fn post_channels_wake_hits_loopback_server_with_auth_header() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind loopback");
        let port = listener.local_addr().unwrap().port();
        let handle = std::thread::spawn(move || {
            let (mut sock, _) = listener.accept().expect("accept");
            let mut buf = [0u8; 1024];
            let n = sock.read(&mut buf).unwrap_or(0);
            let received = String::from_utf8_lossy(&buf[..n]).to_string();
            let _ = sock.write_all(
                b"HTTP/1.1 200 OK\r\nContent-Length: 11\r\nConnection: close\r\n\r\n{\"ok\":true}",
            );
            received
        });
        let ok = post_channels_wake(port, "secret-wake-token").expect("post wake");
        assert!(ok);
        let received = handle.join().expect("server thread");
        assert!(received.starts_with("POST /v1/channels/wake HTTP/1.1"));
        assert!(received.contains("X-Kdna-Work-Token: secret-wake-token"));
    }
}

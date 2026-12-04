//! Native OS user authentication IPC (`authenticate_os_user`) for Soul KDNA Fork Export.
//!
//! * **macOS**: native `LocalAuthentication` (`LAContext` `evaluatePolicy` with
//!   `LAPolicyDeviceOwnerAuthentication` = Touch ID / Apple Watch / macOS user password).
//!   Detects headless / unavailable sessions cleanly and returns `fallback_required: true`.
//! * **Windows**: cfg-gated fallback reporting `fallback_required: true` when Windows Hello
//!   interactive consent is unavailable so the backend can verify explicit local passphrase.
//! * **Linux**: cfg-gated polkit/headless fallback reporting `fallback_required: true` when
//!   no interactive desktop agent is present.
//!
//! On successful OS verification, signs a single-use HMAC-SHA256 receipt using the launch
//! `COWORKER_API_TOKEN` shared exclusively between this Tauri host and its Python sidecar.
//! The Python backend verifies this receipt in `coworker.soul_kdna.verify_os_auth_receipt`.

use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use tauri::Manager;
use uuid::Uuid;

/// Per-launch secret shared exclusively with the Python sidecar (`COWORKER_API_TOKEN`).
pub struct AuthSecret(pub String);

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct OsAuthResult {
    pub authenticated: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub receipt: Option<String>,
    pub method: String,
    pub fallback_required: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

/// RFC 2104 HMAC-SHA256 matching Python `hmac.new(key, msg, hashlib.sha256).hexdigest()`.
pub fn hmac_sha256_hex(key: &[u8], msg: &[u8]) -> String {
    const BLOCK_SIZE: usize = 64;
    let mut key_block = [0u8; BLOCK_SIZE];
    if key.len() > BLOCK_SIZE {
        let hashed = Sha256::digest(key);
        key_block[..hashed.len()].copy_from_slice(&hashed);
    } else {
        key_block[..key.len()].copy_from_slice(key);
    }

    let mut ipad = [0x36u8; BLOCK_SIZE];
    let mut opad = [0x5cu8; BLOCK_SIZE];
    for i in 0..BLOCK_SIZE {
        ipad[i] ^= key_block[i];
        opad[i] ^= key_block[i];
    }

    let mut inner = Sha256::new();
    inner.update(ipad);
    inner.update(msg);
    let inner_digest = inner.finalize();

    let mut outer = Sha256::new();
    outer.update(opad);
    outer.update(inner_digest);
    let final_digest = outer.finalize();

    let mut hex = String::with_capacity(64);
    for byte in final_digest {
        hex.push_str(&format!("{byte:02x}"));
    }
    hex
}

/// Sign an OS authentication receipt verifiable by `coworker.soul_kdna.verify_os_auth_receipt`.
pub fn sign_os_auth_receipt(secret: &str, method: &str, ts: u64, nonce: &str) -> String {
    let clean_method: String = method
        .to_ascii_lowercase()
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '_' || *c == '-')
        .collect();
    let method_name = if clean_method.is_empty() {
        "biometric"
    } else {
        clean_method.as_str()
    };
    let payload = format!("kdna.work.os_auth:{method_name}:{ts}:{nonce}");
    let sig = hmac_sha256_hex(secret.as_bytes(), payload.as_bytes());
    format!("osauth:{method_name}:{ts}:{nonce}:{sig}")
}

fn unix_now_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

fn fresh_nonce() -> String {
    let hex = Uuid::new_v4().simple().to_string();
    hex[..24].to_string()
}

fn fallback_result(error: impl Into<String>) -> OsAuthResult {
    OsAuthResult {
        authenticated: false,
        receipt: None,
        method: "none".to_string(),
        fallback_required: true,
        error: Some(error.into()),
    }
}

fn denied_result(error: impl Into<String>) -> OsAuthResult {
    OsAuthResult {
        authenticated: false,
        receipt: None,
        method: "none".to_string(),
        fallback_required: false,
        error: Some(error.into()),
    }
}

#[cfg(target_os = "macos")]
mod platform {
    use super::*;
    use std::sync::{mpsc, Mutex};
    use std::time::Duration;

    use block2::RcBlock;
    use objc2::rc::Retained;
    use objc2::runtime::{AnyClass, AnyObject, Bool};
    use objc2::{msg_send, sel};
    use objc2_foundation::{NSError, NSString};

    #[link(name = "LocalAuthentication", kind = "framework")]
    extern "C" {}

    // LAPolicy constants from LocalAuthentication/LAPolicy.h
    const LA_POLICY_DEVICE_OWNER_AUTH_WITH_BIOMETRICS: isize = 1;
    const LA_POLICY_DEVICE_OWNER_AUTHENTICATION: isize = 2;

    pub fn evaluate_os_auth(reason: &str, secret: &str) -> OsAuthResult {
        if std::env::var("KDNAWORK_OS_AUTH_HEADLESS").as_deref() == Ok("1") {
            return fallback_result("headless_mode_fallback_required");
        }
        let Some(cls) = AnyClass::get(c"LAContext") else {
            return fallback_result("local_authentication_framework_unavailable");
        };

        unsafe {
            let raw_ctx: *mut AnyObject = msg_send![cls, new];
            let Some(ctx) = Retained::from_raw(raw_ctx) else {
                return fallback_result("la_context_allocation_failed");
            };

            let mut can_err: *mut NSError = std::ptr::null_mut();
            let can_auth: Bool = msg_send![
                &*ctx,
                canEvaluatePolicy: LA_POLICY_DEVICE_OWNER_AUTHENTICATION,
                error: &mut can_err
            ];
            if !can_auth.as_bool() {
                let err_msg = if !can_err.is_null() {
                    let desc: Retained<NSString> = msg_send![can_err, localizedDescription];
                    desc.to_string()
                } else {
                    "device_owner_authentication_unavailable".to_string()
                };
                return fallback_result(err_msg);
            }

            let mut bio_err: *mut NSError = std::ptr::null_mut();
            let has_bio: Bool = msg_send![
                &*ctx,
                canEvaluatePolicy: LA_POLICY_DEVICE_OWNER_AUTH_WITH_BIOMETRICS,
                error: &mut bio_err
            ];
            let method = if has_bio.as_bool() {
                "biometric"
            } else {
                "device_passcode"
            };

            let prompt_text = if reason.trim().is_empty() {
                "验证本机身份以安全导出 Soul KDNA 分叉副本"
            } else {
                reason.trim()
            };
            let ns_reason = NSString::from_str(prompt_text);

            let (tx, rx) = mpsc::channel::<Result<(), String>>();
            let tx_guard = Mutex::new(Some(tx));
            let block = RcBlock::new(move |success: Bool, eval_err: *mut NSError| {
                let outcome = if success.as_bool() {
                    Ok(())
                } else if !eval_err.is_null() {
                    let desc: Retained<NSString> = msg_send![eval_err, localizedDescription];
                    Err(desc.to_string())
                } else {
                    Err("authentication_cancelled".to_string())
                };
                if let Ok(mut slot) = tx_guard.lock() {
                    if let Some(sender) = slot.take() {
                        let _ = sender.send(outcome);
                    }
                }
            });

            // Suppress unused import lint if sel! isn't needed explicitly
            let _ = sel!(evaluatePolicy:localizedReason:reply:);
            let _: () = msg_send![
                &*ctx,
                evaluatePolicy: LA_POLICY_DEVICE_OWNER_AUTHENTICATION,
                localizedReason: &*ns_reason,
                reply: &*block
            ];

            match rx.recv_timeout(Duration::from_secs(90)) {
                Ok(Ok(())) => {
                    let receipt =
                        sign_os_auth_receipt(secret, method, unix_now_secs(), &fresh_nonce());
                    OsAuthResult {
                        authenticated: true,
                        receipt: Some(receipt),
                        method: method.to_string(),
                        fallback_required: false,
                        error: None,
                    }
                }
                Ok(Err(msg)) => denied_result(msg),
                Err(_) => denied_result("authentication_timed_out"),
            }
        }
    }
}

#[cfg(target_os = "windows")]
mod platform {
    use super::*;

    pub fn evaluate_os_auth(_reason: &str, _secret: &str) -> OsAuthResult {
        // Honest fallback until native WinRT UserConsentVerifier HWND binding is present:
        // instructs the frontend/backend to require explicit local passphrase verification.
        fallback_result("windows_hello_fallback_required")
    }
}

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
mod platform {
    use super::*;

    pub fn evaluate_os_auth(_reason: &str, _secret: &str) -> OsAuthResult {
        // Headless Linux or desktop without interactive polkit agent: fail closed into
        // explicit local passphrase fallback verified by the sidecar.
        fallback_result("polkit_fallback_required")
    }
}

/// Evaluate OS-level biometric / passcode authentication for Soul KDNA fork export.
#[tauri::command]
pub async fn authenticate_os_user(
    app: tauri::AppHandle,
    reason: String,
) -> Result<OsAuthResult, String> {
    let secret = app
        .try_state::<AuthSecret>()
        .map(|s| s.0.clone())
        .unwrap_or_default();
    if secret.is_empty() {
        return Ok(fallback_result("auth_secret_unavailable"));
    }
    tauri::async_runtime::spawn_blocking(move || platform::evaluate_os_auth(&reason, &secret))
        .await
        .map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hmac_sha256_matches_rfc_4231_test_case_2() {
        // RFC 4231 Test Case 2: key = "Jefe", data = "what do ya want for nothing?"
        let digest = hmac_sha256_hex(b"Jefe", b"what do ya want for nothing?");
        assert_eq!(
            digest,
            "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"
        );
    }

    #[test]
    fn sign_receipt_format_and_determinism() {
        let receipt = sign_os_auth_receipt("test-token-123", "biometric", 1_700_000_000, "abc123");
        let parts: Vec<&str> = receipt.split(':').collect();
        assert_eq!(parts.len(), 5);
        assert_eq!(parts[0], "osauth");
        assert_eq!(parts[1], "biometric");
        assert_eq!(parts[2], "1700000000");
        assert_eq!(parts[3], "abc123");
        assert_eq!(parts[4].len(), 64);
        assert!(parts[4].chars().all(|c| c.is_ascii_hexdigit()));
        // Re-signing identical inputs produces identical HMAC
        assert_eq!(
            receipt,
            sign_os_auth_receipt("test-token-123", "biometric", 1_700_000_000, "abc123")
        );
        // Different secret produces different HMAC
        assert_ne!(
            receipt,
            sign_os_auth_receipt("other-token", "biometric", 1_700_000_000, "abc123")
        );
    }

    #[test]
    fn fallback_result_shape_matches_contract() {
        let res = fallback_result("headless");
        assert!(!res.authenticated);
        assert!(res.receipt.is_none());
        assert_eq!(res.method, "none");
        assert!(res.fallback_required);
        assert_eq!(res.error.as_deref(), Some("headless"));
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn macos_headless_env_returns_honest_fallback() {
        std::env::set_var("KDNAWORK_OS_AUTH_HEADLESS", "1");
        let res = platform::evaluate_os_auth("test export", "secret");
        std::env::remove_var("KDNAWORK_OS_AUTH_HEADLESS");
        assert!(!res.authenticated);
        assert!(res.fallback_required);
        assert_eq!(res.method, "none");
    }
}

"""Region-bound PKCE login with active-session checks and pinned offline receipts.

Passwords stay at the account gateway. Tokens and independent rollback anchors
live in OS secure storage; explicit file mode is for hermetic tests. Presence
of a stored token is never proof of identity. Online checks establish an
in-process lease; offline GRACE requires a pinned Ed25519 signature, exact
account/app/region/session binding and an intact secure high-water anchor.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import logging
import math
import os
import re
import secrets
import stat
import sys
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Optional

from datetime import datetime, timezone

import httpx

from . import activation_receipt
from .activation_receipt import ActivationReceiptError, VerifiedActivation
from .offline_session import MAX_GRACE, OfflineSessionError, pin_status as offline_pin_status
from .secrets import explicit_state_dir, state_dir, write_private_text

logger = logging.getLogger(__name__)

STANDARD_APP_ID = "kdna-work"
APP_ID = STANDARD_APP_ID
STANDARD_CALLBACK_PATH = "/account/callback"

CONTRACT_PURE_KDNA = "pure_kdna"
_CONTRACT_ALIASES = {
    "pure_kdna": CONTRACT_PURE_KDNA,
    "standard": CONTRACT_PURE_KDNA,
}

# Account gateway contract & override env vars.
# Standardizes both packaged and source builds on ``pure_kdna``
# (``app_id="kdna-work"``, ``/account/callback``, unified ``/api/v1/*`` paths,
# and ``X-App-Id`` header).
ENV_ACCOUNT_CONTRACT = "KDNA_ACCOUNT_CONTRACT"  # "pure_kdna" | "standard"
ENV_ACCOUNT_APP_ID = "KDNA_ACCOUNT_APP_ID"
ENV_ACCOUNT_CALLBACK_PATH = "KDNA_ACCOUNT_CALLBACK_PATH"

_APP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_CALLBACK_PATH_RE = re.compile(r"^/[A-Za-z0-9/_-]{1,127}$")

_KNOWN_GATEWAY_ERRORS = frozenset({
    "unknown_app",
    "invalid_authorize_request",
    "redirect_uri_not_allowed",
    "invalid_redirect_uri",
    "app_id_required",
    "invalid_code_challenge",
    "invalid_code_challenge_method",
    "invalid_state",
    "invalid_grant",
    "invalid_code",
    "invalid_code_verifier",
    "phone_verification_required",
    "entitlement_required",
    "session_revoked",
    "unauthorized",
    "forbidden",
    "invalid_request",
})

WALL_SERVICE = "kdna-work.wall"  # keyring service name
WALL_ACCOUNT = "session"  # keyring account name
_VAULT_KEY = "kdnawork.wall.session"
_PENDING_TTL = 600.0
_TIMEOUT = 15.0
_SHORT_ONLINE_LEASE = 300.0
_REFRESH_LEAD = 60.0
_RESUME_DELAY = 30.0
_RECONNECT_DEBOUNCE = 5.0
_RETRY_INITIAL = 30.0
_RETRY_LIMIT = 300.0

# Env overrides (config.toml is the primary source; these let a hermetic test
# or a staged deployment point the wall at a different gateway without editing
# the global config).
ENV_BASE_URL = "KDNWORK_ACCOUNT_BASE_URL"
ENV_VAULT = "KDNWORK_WALL_VAULT"  # "keyring" (default) | "file"
ENV_FILE_VAULT = "KDNWORK_WALL_VAULT_FILE"  # explicit path; else state_dir/wall-session.json
# Seconds one keyring (OS secure storage) call may take before we give up on it
# and degrade to signed-out. Env-tunable so a slow-but-working keychain on an
# unusual setup can be given more room without a code change.
ENV_KEYRING_TIMEOUT = "KDNWORK_WALL_KEYRING_TIMEOUT"
_KEYRING_TIMEOUT_DEFAULT = 5.0
# Authentication mode controls (local-first optional login by default):
#   * ``KDNWORK_AUTH_MODE`` ∈ {"optional", "required", "disabled"}
#     Defaults to "optional" in BOTH packaged builds (``sys.frozen``) and source
#     runs: users may skip sign-in and use all single-machine features locally,
#     while optional AIKDNA ID sign-in enables cross-device features (mobile relay
#     pairing, remote dispatch, future permissions/sync).
#   * Legacy ``KDNWORK_WALL_ENABLED`` remains supported for backward compatibility:
#     "1" maps to "required" (mandatory wall), "0" maps to "optional".
#   * ``KDNWORK_CLOUD_SIGNIN_ENABLED`` gates live cloud sign-in/registration
#     endpoints in "optional" mode (default OFF until gateway anti-abuse
#     hardening completes; ON automatically when ``auth_mode() == "required"``).
AUTH_MODE_OPTIONAL = "optional"
AUTH_MODE_REQUIRED = "required"
AUTH_MODE_DISABLED = "disabled"
_VALID_AUTH_MODES = frozenset({AUTH_MODE_OPTIONAL, AUTH_MODE_REQUIRED, AUTH_MODE_DISABLED})
ENV_AUTH_MODE = "KDNWORK_AUTH_MODE"
ENV_CLOUD_SIGNIN_ENABLED = "KDNWORK_CLOUD_SIGNIN_ENABLED"
ENV_ENABLED = "KDNWORK_WALL_ENABLED"

@dataclasses.dataclass(frozen=True)
class _Verification:
    checked_at: float
    expires_at: float
    check_at: float
    signed: bool = False
    failures: int = 0
    last_reconnect: float | None = None


_pending_logins: dict[str, dict[str, Any]] = {}
_pending_lock = threading.RLock()
_online: dict[str, _Verification] = {}
_last_offline_diagnostics: dict[str, dict[str, Any]] = {}
_activation_email_hints: dict[str, str] = {}
_refresh_flights: dict[tuple[int, str], Future] = {}
_rescue = False
_epoch = 0
_revoked: set[str] = set()
_keyring_mutation_lock = threading.Lock()
_intent_unavailable = False
_intent_boundaries: dict[Path, Path] = {}
_region_cache: dict[str, Any] | None = None
_region_cache_lock = threading.Lock()
_REGION_CACHE_TTL = 300.0


@dataclasses.dataclass(frozen=True)
class AccountContract:
    """Resolved dual-region account gateway contract profile."""

    profile: str
    app_id: str
    callback_path: str
    domestic_unified_api: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "app_id": self.app_id,
            "callback_path": self.callback_path,
            "domestic_unified_api": self.domestic_unified_api,
        }


class _GatewayDiagnosticError(ValueError):
    """Internal non-secret error carrying a structured gateway diagnostic."""

    def __init__(self, code: str, diagnostic: dict[str, Any]) -> None:
        super().__init__(code)
        self.diagnostic = diagnostic


def default_account_contract() -> str:
    """Default gateway contract when ``KDNA_ACCOUNT_CONTRACT`` is unset.

    Both packaged builds and source checkouts use ``pure_kdna``
    (``app_id="kdna-work"``, ``/account/callback``, unified ``/api/v1/*`` paths,
    and ``X-App-Id``).
    """
    return CONTRACT_PURE_KDNA


def resolve_account_contract(
    *,
    contract: str | None = None,
    app_id: str | None = None,
    callback_path: str | None = None,
) -> AccountContract:
    """Resolve the active gateway contract from explicit args or env vars.

    * Explicit ``contract`` / ``KDNA_ACCOUNT_CONTRACT`` always wins
      (``pure_kdna`` / ``standard``).
    * When unset: defaults to ``pure_kdna`` (``app_id="kdna-work"``,
      ``callback_path="/account/callback"``, unified ``/api/v1/*`` paths and
      ``X-App-Id``).
    * Explicit ``KDNA_ACCOUNT_APP_ID`` / ``KDNA_ACCOUNT_CALLBACK_PATH`` overrides
      are validated strictly and win over profile defaults.
    """
    raw_contract = (
        os.environ.get(ENV_ACCOUNT_CONTRACT, "") if contract is None else contract
    ).strip().lower()
    if not raw_contract:
        profile = default_account_contract()
    else:
        profile = _CONTRACT_ALIASES.get(raw_contract)
        if profile is None:
            raise ValueError("invalid_account_contract")

    raw_app_id = (
        os.environ.get(ENV_ACCOUNT_APP_ID, "") if app_id is None else app_id
    ).strip()
    if raw_app_id:
        if not _APP_ID_RE.fullmatch(raw_app_id):
            raise ValueError("invalid_account_app_id")
        resolved_app_id = raw_app_id
    else:
        resolved_app_id = STANDARD_APP_ID

    raw_callback = (
        os.environ.get(ENV_ACCOUNT_CALLBACK_PATH, "")
        if callback_path is None
        else callback_path
    ).strip()
    if raw_callback:
        if (
            not _CALLBACK_PATH_RE.fullmatch(raw_callback)
            or "//" in raw_callback
            or ".." in raw_callback
        ):
            raise ValueError("invalid_account_callback_path")
        resolved_callback = raw_callback
    else:
        resolved_callback = STANDARD_CALLBACK_PATH

    return AccountContract(
        profile=profile,
        app_id=resolved_app_id,
        callback_path=resolved_callback,
        domestic_unified_api=True,
    )


def account_contract() -> AccountContract:
    """Return the currently active account gateway contract."""
    return resolve_account_contract()


def active_app_id() -> str:
    """Return the active ``app_id`` for the current account contract."""
    return account_contract().app_id


def callback_path() -> str:
    """Return the active loopback callback path for the current account contract."""
    return account_contract().callback_path


def _extract_gateway_error_code(response: httpx.Response) -> str:
    """Extract only an allowlisted machine error slug; never echo provider bodies or tokens."""
    try:
        data = response.json()
    except (ValueError, TypeError):
        return ""
    if not isinstance(data, dict):
        return ""
    candidates: list[Any] = [data.get("error"), data.get("code")]
    err_obj = data.get("error")
    if isinstance(err_obj, dict):
        candidates.append(err_obj.get("code"))
    for raw in candidates:
        if isinstance(raw, str):
            norm = raw.strip().lower()
            if norm in _KNOWN_GATEWAY_ERRORS:
                return norm
    return ""


def diagnose_gateway_error(
    status_code: int,
    error_code: str = "",
    *,
    region: str = "overseas",
    app_id: str | None = None,
    callback_path: str | None = None,
) -> dict[str, Any]:
    """Build a token-free, actionable diagnostic for an account gateway HTTP error."""
    try:
        current = account_contract()
        eff_app_id = app_id or current.app_id
        eff_callback = callback_path or current.callback_path
    except ValueError:
        eff_app_id = app_id or APP_ID
        eff_callback = callback_path or STANDARD_CALLBACK_PATH

    norm_error = error_code.strip().lower() if isinstance(error_code, str) else ""
    if norm_error not in _KNOWN_GATEWAY_ERRORS:
        norm_error = ""

    code = "account_gateway_error"
    hint = f"Account gateway returned HTTP {int(status_code)} for region '{region}'."

    if status_code == 400 and norm_error == "unknown_app":
        code = "account_app_unregistered_or_disabled"
        if eff_app_id != STANDARD_APP_ID:
            hint = (
                f"Gateway rejected app_id '{eff_app_id}' (400 unknown_app). "
                f"Set KDNA_ACCOUNT_CONTRACT=pure_kdna to use app_id '{STANDARD_APP_ID}' and callback '{STANDARD_CALLBACK_PATH}', "
                f"and verify '{STANDARD_APP_ID}' has enabled=true in public.apps for region '{region}'."
            )
        else:
            hint = (
                f"Gateway rejected app_id '{eff_app_id}' (400 unknown_app). "
                f"Verify '{eff_app_id}' is registered with enabled=true in public.apps for region '{region}'."
            )
    elif status_code == 400 and norm_error == "invalid_authorize_request":
        code = "account_authorize_request_rejected"
        if eff_app_id != STANDARD_APP_ID:
            hint = (
                f"Gateway rejected the authorize request for app_id '{eff_app_id}' (400 invalid_authorize_request). "
                f"Domestic public.apps enforces app_id LIKE 'kdna-%' and rejects legacy '{eff_app_id}'; "
                f"set KDNA_ACCOUNT_CONTRACT=pure_kdna ('{STANDARD_APP_ID}' + '{STANDARD_CALLBACK_PATH}') and ensure enabled=true."
            )
        else:
            hint = (
                f"Gateway rejected the authorize request for app_id '{eff_app_id}' (400 invalid_authorize_request). "
                f"Verify '{eff_app_id}' has enabled=true in public.apps for region '{region}' and PKCE S256 parameters are intact."
            )
    elif status_code == 400 and norm_error in {"redirect_uri_not_allowed", "invalid_redirect_uri"}:
        code = "account_redirect_uri_mismatch"
        hint = (
            f"Gateway rejected loopback callback path '{eff_callback}' (400 {norm_error}). "
            f"Production '{STANDARD_APP_ID}' registers 'http://127.0.0.1:*{STANDARD_CALLBACK_PATH}'; "
            f"set KDNA_ACCOUNT_CONTRACT=pure_kdna or KDNA_ACCOUNT_CALLBACK_PATH={STANDARD_CALLBACK_PATH}."
        )
    elif status_code == 400 and norm_error == "phone_verification_required":
        code = "account_phone_verification_required"
        hint = (
            "Domestic account sign-in requires a verified +86 mobile number on the account before exchanging an app token."
        )
    elif status_code in {400, 403} and norm_error == "entitlement_required":
        code = "account_entitlement_required"
        hint = (
            f"Account does not hold an active entitlement for '{eff_app_id}' in region '{region}'."
        )
    elif status_code == 400:
        code = "account_gateway_request_rejected"
        hint = (
            f"Gateway rejected the request with HTTP 400 for app_id '{eff_app_id}' (region '{region}', callback '{eff_callback}'). "
            "Check KDNA_ACCOUNT_CONTRACT, public.apps registration, and loopback callback alignment."
        )
    elif status_code in {401, 403}:
        code = "account_session_unauthorized"
        hint = "Gateway rejected or revoked the current session; sign in again."

    return {
        "diagnostic_code": code,
        "gateway_error": norm_error,
        "http_status": int(status_code),
        "region": region,
        "app_id": eff_app_id,
        "callback_path": eff_callback,
        "hint": hint,
    }


def diagnose_gateway_response(
    response: httpx.Response,
    *,
    region: str = "overseas",
    app_id: str | None = None,
    callback_path: str | None = None,
) -> dict[str, Any]:
    """Classify an ``httpx.Response`` into a token-free diagnostic dictionary."""
    return diagnose_gateway_error(
        response.status_code,
        _extract_gateway_error_code(response),
        region=region,
        app_id=app_id,
        callback_path=callback_path,
    )


def diagnose_offline_session_missing(
    *,
    region: str = "overseas",
    has_activation_receipt: bool = False,
) -> dict[str, Any]:
    """Explain why offline GRACE is unavailable when the gateway omitted ``offline_session``."""
    if region == "domestic" or has_activation_receipt:
        hint = (
            "Gateway token response omitted 'offline_session' (domestic gateway currently issues 'activation_receipt' only). "
            "Online sign-in works with a short lease, while 7-day offline GRACE requires a gateway-signed "
            "kdna-offline-session+jwt receipt and pinned regional Ed25519 public keys."
        )
    else:
        hint = (
            f"Gateway token response for region '{region}' omitted 'offline_session'. "
            "Online sign-in works with a short lease, while 7-day offline GRACE requires a signed "
            "kdna-offline-session+jwt receipt and pinned regional Ed25519 public keys."
        )
    return {
        "diagnostic_code": "offline_session_missing_from_gateway",
        "region": region,
        "offline_grace_available": False,
        "has_activation_receipt": bool(has_activation_receipt),
        "hint": hint,
    }


def account_readiness(region: str | None = None) -> dict[str, Any]:
    """Return a non-secret snapshot of contract configuration and offline pin readiness."""
    contract = account_contract()
    targets = [region] if region is not None else ["overseas", "domestic"]
    regions_info: dict[str, dict[str, Any]] = {}
    for target in targets:
        base = account_base_url(target)
        regions_info[target] = {
            "base_url": base,
            "offline_pins": offline_pin_status(target, issuer=base),
            "activation_pins": activation_receipt.pin_status(target, issuer=base),
        }
    return {
        "contract": contract.as_dict(),
        "regions": regions_info,
    }


def auth_mode() -> str:
    """Resolve the active authentication mode: ``optional`` | ``required`` | ``disabled``.

    Precedence:
    1. Explicit ``KDNWORK_AUTH_MODE`` (if set to a valid mode).
    2. Legacy ``KDNWORK_WALL_ENABLED`` (``"1"`` -> ``"required"``, ``"0"`` -> ``"optional"``).
    3. Default ``"optional"`` in BOTH packaged builds (``sys.frozen``) and source runs.
    """
    raw_mode = os.environ.get(ENV_AUTH_MODE, "").strip().lower()
    if raw_mode in _VALID_AUTH_MODES:
        return raw_mode
    raw_legacy = os.environ.get(ENV_ENABLED, "").strip()
    if raw_legacy:
        return AUTH_MODE_REQUIRED if raw_legacy == "1" else AUTH_MODE_OPTIONAL
    return AUTH_MODE_OPTIONAL


def wall_required() -> bool:
    """Whether a signed-in AIKDNA ID is mandatory before local API/WS use."""
    return auth_mode() == AUTH_MODE_REQUIRED


def wall_enabled() -> bool:
    """Backward-compatible alias for :func:`wall_required`."""
    return wall_required()


def auth_available() -> bool:
    """Whether AIKDNA ID sign-in endpoints are exposed (optional or required mode)."""
    return auth_mode() in (AUTH_MODE_OPTIONAL, AUTH_MODE_REQUIRED)


def cloud_signin_enabled() -> bool:
    """Whether live cloud sign-in/registration calls are enabled.

    Precedence (zero network calls):
    1. ``auth_mode() == "disabled"`` -> ``False``.
    2. Explicit ``KDNWORK_CLOUD_SIGNIN_ENABLED`` env var (``1/true/yes/on`` vs ``0/false/no/off``).
    3. ``auth_mode() == "required"`` -> ``True``.
    4. Active ``product.json`` overlay ``cloudIdentity.enabled`` (default ``False`` in OSS).
    """
    mode = auth_mode()
    if mode == AUTH_MODE_DISABLED:
        return False
    raw = os.environ.get(ENV_CLOUD_SIGNIN_ENABLED, "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    if mode == AUTH_MODE_REQUIRED:
        return True
    from .product_config import product_cloud_identity_enabled

    return product_cloud_identity_enabled()


def account_base_url(region: str = "overseas") -> str:
    """The gateway base URL. Env override first, then product.json overlay, then regional default."""
    from .product_config import product_provider_base_url

    if region == "domestic":
        env_url = (os.environ.get("KDNWORK_DOMESTIC_ACCOUNT_BASE_URL") or "").strip()
        if env_url:
            return env_url.rstrip("/")
        overlay_url = product_provider_base_url("domestic")
        if overlay_url:
            return overlay_url.rstrip("/")
        return "https://account.aikdna.cn"
    if region != "overseas":
        raise ValueError("invalid_region")
    env_url = (os.environ.get(ENV_BASE_URL) or "").strip()
    if env_url:
        return env_url.rstrip("/")
    overlay_url = product_provider_base_url("overseas")
    if overlay_url:
        return overlay_url.rstrip("/")
    return "https://account.aikdna.com"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _now() -> float:
    return time.time()


# -- token vault ----------------------------------------------------------------


class VaultReadTimeout(RuntimeError):
    """A keyring call did not answer within its time budget.

    Raised instead of waiting forever. The call is abandoned (its worker thread
    is a daemon), so callers must treat the vault as *unread*, never as
    "signed in" — reporting a session we could not read would fabricate one.
    """


@dataclasses.dataclass(frozen=True)
class VaultRead:
    """Outcome of one vault read.

    ``unavailable`` separates "the store could not be read" (stuck or missing
    backend) from "the store answered: no session". Both are signed out; only
    the first is worth surfacing as a diagnosable signal.
    """

    session: Optional[dict[str, Any]] = None
    unavailable: bool = False
    reason: str = ""


def keyring_timeout() -> float:
    """Seconds one OS-secure-storage call may take (env-tunable).

    Default 5s: a healthy keychain answers in milliseconds, so this is orders
    of magnitude of headroom, while still keeping ``GET /v1/wall/status``
    bounded instead of pending forever.
    """
    raw = os.environ.get(ENV_KEYRING_TIMEOUT, "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            return _KEYRING_TIMEOUT_DEFAULT
        if value > 0:
            return value
    return _KEYRING_TIMEOUT_DEFAULT


def _import_keyring():
    """Deferred keyring import: the desktop always has it; CI installs it."""
    import keyring

    return keyring


def _bounded_keyring_call(call, *, label: str, mutation: bool = False):
    """Run one keyring call under a hard deadline; abandon it on timeout.

    The decision is deliberately NOT cached: a user who grants Keychain access
    after the fact gets a working read on the very next call. ``call`` runs on
    a daemon thread (including the deferred ``import keyring`` — backend
    discovery can block in a no-GUI context too), so an unresponsive backend
    can never wedge the HTTP handler that is waiting on it.
    """
    timeout = keyring_timeout()
    deadline = time.monotonic() + timeout
    box: list[tuple[str, Any]] = []

    def run() -> None:
        try:
            if mutation:
                # The lock lives inside the abandoned worker: a late OS set or
                # delete must finish before a newer mutation can reach the OS.
                # Expired queued calls are discarded, never executed later.
                if not _keyring_mutation_lock.acquire(timeout=max(0, deadline - time.monotonic())):
                    raise VaultReadTimeout("secure_storage_unavailable")
                try:
                    if time.monotonic() >= deadline:
                        raise VaultReadTimeout("secure_storage_unavailable")
                    value = call()
                finally:
                    _keyring_mutation_lock.release()
            else:
                value = call()
            box.append(("ok", value))
        except BaseException as exc:  # noqa: BLE001 — re-raised on the caller's thread
            box.append(("error", (exc, exc.__traceback__)))

    worker = threading.Thread(target=run, name=f"wall-keyring-{label}", daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        logger.warning(
            "login-wall keyring %s did not answer within %.1fs "
            "(KDNWORK_WALL_KEYRING_TIMEOUT) — degrading to signed-out",
            label,
            timeout,
        )
        raise VaultReadTimeout(f"keyring {label} did not answer within {timeout:g}s")
    state, payload = box[0]
    if state == "error":
        exc, traceback = payload
        raise exc.with_traceback(traceback)
    return payload


def _intent_location() -> tuple[Path, Path]:
    explicit = explicit_state_dir()
    if explicit is not None:
        directory = explicit.absolute()
        boundary = _intent_boundaries.get(directory)
        if boundary is None:
            boundary = directory.parent
            while not boundary.is_dir() and boundary != boundary.parent:
                boundary = boundary.parent
            # An explicit isolated state may live outside HOME (e.g. tests),
            # but must not require syncing the filesystem root or HOME's parents.
            if boundary == boundary.parent or boundary in Path.home().parents:
                raise OSError("invalid_account_state_boundary")
            _intent_boundaries[directory] = boundary
    else:
        # state_dir may create default directories during legacy migration.
        # HOME (or Windows APPDATA) is the existing ownership boundary, so that
        # side effect cannot make newly created entries bypass directory sync.
        boundary = Path(os.environ["APPDATA"]) if sys.platform == "win32" and os.environ.get("APPDATA") else Path.home()
        directory = state_dir().absolute()
        directory.relative_to(boundary.absolute())
        boundary = boundary.absolute()
    return directory / "wall-session.intent", boundary


def _read_intent() -> dict | None:
    """Non-secret permission to restore exactly one local vault generation.

    A missing file is the legacy migration case only. All new stores create a
    denied generation before touching the keyring, so a late write cannot use
    that exception. Malformed or unreadable intent always fails closed.
    """
    path, _ = _intent_location()
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError("invalid_account_intent")
        data = json.loads(handle.read(512))
    if (not isinstance(data, dict) or set(data) != {"state", "generation"}
            or data["state"] not in {"allow", "deny"}
            or not isinstance(data["generation"], str) or len(data["generation"]) != 48
            or any(c not in "0123456789abcdef" for c in data["generation"])):
        raise OSError("invalid_account_intent")
    return data


def _sync_directory(path: Path) -> None:
    if os.name == "nt":
        return  # Windows does not support fsync on a directory descriptor.
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_intent(value: str, generation: str) -> None:
    """Atomic durable non-secret intent; never a credential fallback file."""
    path, boundary = _intent_location()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Retain the bounded ancestor across retries: mkdir may have succeeded
    # before a failed parent sync. Never walk into system directories above it.
    directories = [path.parent]
    while directories[-1] != boundary:
        directories.append(directories[-1].parent)
    for directory in reversed(directories):
        _sync_directory(directory)
    temporary = path.with_name(path.name + "." + secrets.token_hex(12) + ".tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"state": value, "generation": generation}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _forget_locally() -> bool:
    """Deny before waiting on OS storage, including when credentials are unread."""
    global _epoch, _rescue, _intent_unavailable
    _epoch += 1
    _online.clear()
    _last_offline_diagnostics.clear()
    _activation_email_hints.clear()
    _rescue = False
    _intent_unavailable = True
    try:
        _write_intent("deny", secrets.token_hex(24))
    except Exception:
        activation_receipt.delete_activation_file()
        logger.warning("login-wall local account intent unavailable")
        return False
    _intent_unavailable = False
    return activation_receipt.delete_activation_file()


def _is_password_delete_error(exc: BaseException) -> bool:
    """``keyring.errors.PasswordDeleteError`` = "nothing to delete" (success),
    checked by name so a missing/odd keyring install is not a hard failure."""
    try:
        from keyring.errors import PasswordDeleteError
    except Exception:
        return False
    return isinstance(exc, PasswordDeleteError)


class WallVault:
    """Token persistence. ``keyring`` (OS secure storage) by default; the
    ``KDNWORK_WALL_VAULT=file`` mode is a 0600 file under the state dir for
    hermetic tests and headless CI where no keyring backend is available.

    Every keyring call is deadline-bounded (see ``_bounded_keyring_call``)."""

    def __init__(self) -> None:
        self._file_mode = os.environ.get(ENV_VAULT, "").strip() == "file"
        self._file_path = (
            Path(os.environ.get(ENV_FILE_VAULT, "").strip())
            if os.environ.get(ENV_FILE_VAULT, "").strip()
            else state_dir() / "wall-session.json"
        )

    def read(self) -> VaultRead:
        """Bounded, lossless read: the session, or an honest "could not read"."""
        try:
            if _intent_unavailable:
                return VaultRead(unavailable=True, reason="secure_storage_unavailable")
            intent = _read_intent()
            if intent and intent["state"] != "allow":
                return VaultRead()
        except Exception:
            return VaultRead(unavailable=True, reason="secure_storage_unavailable")
        outcome = self._read_stored()
        data = outcome.session
        if data is not None:
            if intent is None and "local_generation" in data:
                return VaultRead()  # only records predating intent may migrate
            if intent is not None and data.get("local_generation") != intent["generation"]:
                return VaultRead()
        return outcome

    def _read_stored(self) -> VaultRead:
        """Raw storage for deletion/revocation only; never grants permission."""
        try:
            raw = self._load_raw()
        except VaultReadTimeout as exc:
            return VaultRead(unavailable=True, reason=str(exc))
        except Exception as exc:
            # No backend / access denied / undecryptable entry: same contract as
            # an empty vault (signed out), but reported as unavailable so the
            # caller can tell the two apart.
            logger.warning("login-wall vault read unavailable")
            return VaultRead(unavailable=True, reason="secure_storage_unavailable")
        if not raw:
            return VaultRead()
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return VaultRead(reason="session_corrupt")
        if not isinstance(data, dict) or not isinstance(data.get("access_token"), str) or not data["access_token"]:
            return VaultRead(reason="session_corrupt")
        return VaultRead(session=data)

    def load(self) -> Optional[dict[str, Any]]:
        """The stored session, or None when there is none / none readable.

        Presence-only view of :meth:`read` — callers that need to tell "no
        session" from "vault unavailable" use ``read()``.
        """
        return self.read().session

    def _load_raw(self) -> str:
        if self._file_mode:
            try:
                return self._file_path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return ""
        return _bounded_keyring_call(
            lambda: _import_keyring().get_password(WALL_SERVICE, WALL_ACCOUNT) or "",
            label="read",
        )

    def save(self, data: dict[str, Any]) -> None:
        payload = json.dumps(data)
        if self._file_mode:
            self._file_path.parent.mkdir(parents=True, exist_ok=True)
            write_private_text(self._file_path, payload)
            return
        _bounded_keyring_call(
            lambda: _import_keyring().set_password(WALL_SERVICE, WALL_ACCOUNT, payload),
            label="write", mutation=True,
        )

    def clear(self) -> bool:
        """Drop the stored session. Returns False when the backend did not
        answer — the OS entry may still be there, so the caller says so instead
        of pretending the local record is gone."""
        if self._file_mode:
            try:
                self._file_path.unlink(missing_ok=True)
            except OSError:
                return False
            return True
        try:
            _bounded_keyring_call(
                lambda: _import_keyring().delete_password(WALL_SERVICE, WALL_ACCOUNT),
                label="delete", mutation=True,
            )
        except VaultReadTimeout as exc:
            logger.warning("login-wall vault delete timed out: %s", exc)
            return False
        except Exception as exc:
            if _is_password_delete_error(exc):
                return True  # nothing was stored — already cleared
            logger.warning("login-wall vault delete unavailable")
            return False
        return True


# -- Region-bound PKCE and verified identity ------------------------------------


def _fingerprint(session: dict) -> str:
    return hashlib.sha256(json.dumps(session, sort_keys=True).encode()).hexdigest()


def _session_app_id(session: dict) -> str:
    app_id = session.get("app_id")
    if isinstance(app_id, str) and app_id.strip():
        return app_id.strip()
    try:
        return active_app_id()
    except ValueError:
        return APP_ID


def _session_uses_unified_domestic(session: dict) -> bool:
    return True


def _route(session: dict, kind: str) -> str:
    paths = {
        "token": "/api/v1/app/token",
        "refresh": "/api/v1/auth/refresh",
        "logout": "/api/v1/auth/logout",
        "verify": "/api/v1/me",
    }
    return session["account_base"] + paths[kind]


def _headers(session: dict) -> dict:
    return {
        "Authorization": "Bearer " + session.get("access_token", ""),
        "X-App-Id": _session_app_id(session),
    }


def _configured(session: dict) -> bool:
    try:
        contract = account_contract()
        if session.get("account_base") != account_base_url(session.get("region", "overseas")):
            return False
        if session.get("app_id", APP_ID) != contract.app_id:
            return False
        session_contract = session.get("account_contract")
        if session_contract and session_contract != contract.profile:
            return False
        return True
    except ValueError:
        return False


def begin_login(region: str = "overseas", lang: str = "zh", *, screen: str | None = None) -> dict[str, Any]:
    global _epoch
    if region not in {"domestic", "overseas"} or lang not in {"zh", "en"} or screen not in (None, "login", "signup"):
        return {"ok": False, "error": "invalid_login_options"}
    try:
        contract = account_contract()
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    redirect_uri = f"http://127.0.0.1:{os.environ.get('COWORKER_PORT') or '8765'}{contract.callback_path}"
    state = secrets.token_urlsafe(24)
    base = account_base_url(region)
    from urllib.parse import urlencode
    params = {"app_id": contract.app_id, "redirect_uri": redirect_uri,
              "code_challenge": challenge, "code_challenge_method": "S256", "state": state, "lang": lang}
    if screen is not None:
        params["screen"] = screen
    url = f"{base}/app/authorize?" + urlencode(params)
    with _pending_lock:
        _epoch += 1
        for pending in _pending_logins.values():
            pending["cancelled"].set()
        _pending_logins.clear()  # one current attempt; retries invalidate old tabs
        _pending_logins[state] = {
            "verifier": verifier,
            "created": _now(),
            "redirect_uri": redirect_uri,
            "callback_path": contract.callback_path,
            "region": region,
            "lang": lang,
            "account_base": base,
            "app_id": contract.app_id,
            "account_contract": contract.profile,
            "authorize_url": url,
            "exchanging": False,
            "cancelled": threading.Event(),
            "epoch": _epoch,
        }
    return {
        "ok": True,
        "authorize_url": url,
        "state": state,
        "attempt_id": state,
        "region": region,
        "lang": lang,
        "app_id": contract.app_id,
        "redirect_uri": redirect_uri,
        "contract": contract.profile,
    }


def cancel_login(attempt_id: str = "") -> dict:
    # Set intent before taking the commit lock: a bounded OS write may be in
    # progress, and cancellation must be observed before that commit is used.
    cancelled = []
    for key, pending in list(_pending_logins.items()):
        if not attempt_id or key == attempt_id:
            pending["cancelled"].set()
            cancelled.append(pending)
    with _pending_lock:
        # The callback may have timed out and removed itself while we waited.
        # Only a matching current attempt can cancel a newer successful login.
        forget_ok = True
        if any(p["epoch"] == _epoch for p in cancelled):
            forget_ok = _forget_locally()
        if attempt_id:
            _pending_logins.pop(attempt_id, None)
        else:
            for key, pending in list(_pending_logins.items()):
                if any(pending is value for value in cancelled):
                    _pending_logins.pop(key, None)
    if not forget_ok:
        return {"ok": False, "error": "secure_storage_unavailable"}
    return {"ok": True}


def pending_attempt() -> dict | None:
    with _pending_lock:
        for key, value in list(_pending_logins.items()):
            if value["created"] + _PENDING_TTL <= _now():
                _pending_logins.pop(key, None)
            else:
                return {"attempt_id": key, "region": value["region"], "lang": value["lang"],
                        "authorize_url": value["authorize_url"], "expires_at": value["created"] + _PENDING_TTL}
    return None


def attempt_language(state: str) -> str:
    with _pending_lock:
        return _pending_logins.get(state, {}).get("lang", "zh")


def _verify_online(session: dict) -> dict:
    """A successful app-specific active-session check establishes identity."""
    if not (_configured(session) or _configured_native_session(session)):
        raise ValueError("account_configuration_changed")
    expected_app_id = _session_app_id(session)
    response = httpx.get(_route(session, "verify"), headers=_headers(session), timeout=_TIMEOUT)
    if response.status_code in {401, 403}:
        raise PermissionError("session_revoked")
    if response.status_code != 200:
        diag = diagnose_gateway_response(
            response,
            region=session.get("region", "overseas"),
            app_id=expected_app_id,
        )
        raise _GatewayDiagnosticError("account_unavailable", diag)
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("account_response_invalid")
    user = data.get("user", {})
    if not isinstance(user, dict) or not isinstance(user.get("id"), str) or not user["id"]:
        raise ValueError("account_response_invalid")
    if session.get("user_id") and session["user_id"] != user["id"]:
        raise PermissionError("account_identity_changed")
    binding = data.get("session")
    if (not isinstance(binding, dict) or binding.get("app_id") != expected_app_id
            or not isinstance(binding.get("session_id"), str) or not binding["session_id"].strip()
            or (session.get("session_id") and session["session_id"] != binding["session_id"])):
        raise PermissionError("account_identity_changed")
    session.update(user_id=user["id"], email=str(user.get("email") or ""), last_verified_at=_now())
    session["session_id"] = binding["session_id"]
    return session


def _receipt_claims(session: dict, now: float | None = None) -> dict:
    from .offline_session import verify
    return verify(
        session.get("offline_session", ""),
        region=session["region"],
        issuer=session["account_base"],
        subject=session["user_id"],
        app_id=_session_app_id(session),
        session_id=session.get("session_id", ""),
        now=_now() if now is None else now,
    )


def _anchor_raw() -> str:
    vault = WallVault()
    if vault._file_mode:
        try:
            return vault._file_path.with_suffix(".anchor.json").read_text()
        except FileNotFoundError:
            return ""
    return _bounded_keyring_call(lambda: _import_keyring().get_password(WALL_SERVICE, WALL_ACCOUNT + ".anchor") or "", label="anchor-read")


def _anchor_save(data: dict) -> None:
    payload = json.dumps(data)
    vault = WallVault()
    if vault._file_mode:
        write_private_text(vault._file_path.with_suffix(".anchor.json"), payload)
    else:
        _bounded_keyring_call(lambda: _import_keyring().set_password(WALL_SERVICE, WALL_ACCOUNT + ".anchor", payload), label="anchor-write", mutation=True)


def _session_binding_key(session: dict) -> str:
    # Server-confirmed identifiers, independent of mutable cache timestamps.
    return json.dumps([session.get("region"), session.get("user_id"), session.get("session_id")], separators=(",", ":"))


def _revoke_anchor(session: dict) -> None:
    anchor = json.loads(_anchor_raw() or "{}")
    anchor.pop("_active", None)
    if session.get("session_id"):
        anchor.setdefault("_blocked_sessions", {})[_session_binding_key(session)] = True
    _anchor_save(anchor)


def _prepared_anchor_checked(
    session: dict,
    *,
    interactive: bool = False,
    has_activation_receipt: bool = False,
) -> tuple[dict, dict[str, Any]]:
    """Retain per-identity high-water marks, returning ``(anchor, offline_diagnostic)``."""
    raw = _anchor_raw()
    anchor = json.loads(raw) if raw else {}
    blocked = anchor.setdefault("_blocked_sessions", {})
    binding = _session_binding_key(session)
    if interactive:
        blocked.pop(binding, None)  # only a fresh explicit PKCE flow can reauthorize
    elif blocked.get(binding):
        raise PermissionError("session_cancelled")
    anchor.pop("_active", None)
    region = session.get("region", "overseas")
    if not session.get("offline_session"):
        return anchor, diagnose_offline_session_missing(
            region=region,
            has_activation_receipt=has_activation_receipt,
        )
    try:
        claims = _receipt_claims(session)
        identity = f"{session['region']}:{session['user_id']}"
        old = anchor.get(identity, {})
        if claims["iat"] < old.get("iat", 0):
            raise OfflineSessionError(
                "offline_session_rollback",
                "Received an offline_session older than the locally recorded high-water timestamp.",
            )
        # A same-second online-confirmed issue may have a new random JTI;
        # offline use still requires the exact single active receipt/cache.
        session["session_id"] = claims["sid"]
        fingerprint = _fingerprint(session)
        anchor[identity] = {"iat": claims["iat"], "jti": claims["jti"], "hash": fingerprint, "clock": _now()}
        anchor["_active"] = {"identity": identity, "hash": fingerprint}
        return anchor, {
            "diagnostic_code": "ok",
            "region": region,
            "offline_grace_available": True,
            "hint": "",
        }
    except OfflineSessionError as exc:
        session.pop("offline_session", None)
        return anchor, {
            "diagnostic_code": exc.diagnostic_code,
            "region": region,
            "offline_grace_available": False,
            "hint": exc.hint,
        }
    except ValueError:
        session.pop("offline_session", None)
        return anchor, {
            "diagnostic_code": "offline_session_invalid",
            "region": region,
            "offline_grace_available": False,
            "hint": "offline_session verification failed; offline GRACE is disabled for this session.",
        }


def _prepared_anchor(session: dict, *, interactive: bool = False) -> dict:
    """Retain per-identity high-water marks, but only one current offline grant."""
    anchor, _diag = _prepared_anchor_checked(session, interactive=interactive)
    return anchor


def _diagnose_offline_state(session: dict, now: float) -> dict[str, Any]:
    """Produce a token-free explanation of why offline GRACE is unavailable."""
    region = session.get("region", "overseas")
    issuer = session.get("account_base") or None
    if session.get("offline_session"):
        try:
            _receipt_claims(session, now)
        except OfflineSessionError as exc:
            return {
                "diagnostic_code": exc.diagnostic_code,
                "region": region,
                "offline_grace_available": False,
                "hint": exc.hint,
            }
        except Exception:
            return {
                "diagnostic_code": "offline_session_invalid",
                "region": region,
                "offline_grace_available": False,
                "hint": "offline_session could not be verified locally.",
            }
        return {
            "diagnostic_code": "offline_anchor_invalid",
            "region": region,
            "offline_grace_available": False,
            "hint": "Local rollback anchor or clock check rejected offline GRACE; sign in online to refresh.",
        }
    pin_info = offline_pin_status(region, issuer=issuer)
    if not pin_info["configured"]:
        return {
            "diagnostic_code": pin_info["diagnostic_code"],
            "region": region,
            "offline_grace_available": False,
            "hint": pin_info["hint"],
        }
    return diagnose_offline_session_missing(region=region)


def _offline_expires_at(session: dict, now: float, *, checkpoint: bool = False) -> float:
    if not session.get("offline_session"):
        return 0
    try:
        claims = _receipt_claims(session, now)
        anchors = json.loads(_anchor_raw())
        identity = f"{session['region']}:{session['user_id']}"
        anchor = anchors[identity]
        if anchors.get("_active") != {"identity": identity, "hash": _fingerprint(session)}:
            return 0
        verified_at = float(session["last_verified_at"])
        expires_at = min(claims["exp"], verified_at + MAX_GRACE)
        valid = (anchor["hash"] == _fingerprint(session) and anchor["iat"] == claims["iat"]
                and anchor["jti"] == claims["jti"] and now + 60 >= anchor["clock"]
                and verified_at <= now < expires_at)
        if not valid:
            return 0
        if checkpoint and now > anchor["clock"] + 60:
            anchor["clock"] = now
            _anchor_save(anchors)
        return expires_at
    except Exception:
        return 0


def _access_expires_at(session: dict) -> float:
    try:
        value = float(session.get("expires_at") or 0)
        return value if math.isfinite(value) else 0
    except (ValueError, TypeError):
        return 0


def _renewal_at(session: dict, grace_until: float) -> float:
    limit = _access_expires_at(session)
    if grace_until:
        limit = min(limit, grace_until)
    lifetime = int(session.get("expires_in") or 3600)
    return limit - min(_REFRESH_LEAD, max(0, lifetime / 2))


def _remember_online(session: dict, checked_at: float, grace_until: float, last_reconnect: float | None) -> None:
    if grace_until:
        expires_at = min(_access_expires_at(session), grace_until)
        next_check = _renewal_at(session, grace_until)
    else:
        expires_at = min(checked_at + _SHORT_ONLINE_LEASE, _access_expires_at(session))
        next_check = min(checked_at + _SHORT_ONLINE_LEASE - 15, _renewal_at(session, 0))
    _online.clear()
    _online[_fingerprint(session)] = _Verification(checked_at, expires_at, next_check, bool(grace_until),
                                                   last_reconnect=last_reconnect)


def _store_verified(
    session: dict,
    *,
    interactive: bool = False,
    pending: dict | None = None,
    last_reconnect: float | None = None,
    has_activation_receipt: bool = False,
) -> dict[str, Any]:
    global _rescue, _intent_unavailable
    intent = None if interactive else _read_intent()
    if interactive or intent is None:
        # New login and online-verified legacy migration deny restore BEFORE
        # any OS write. A failed/timed-out store can never become permission.
        generation = secrets.token_hex(24)
        _intent_unavailable = True
        _write_intent("deny", generation)
        _intent_unavailable = False
        session["local_generation"] = generation
        intent = {"state": "deny", "generation": generation}
    elif intent["state"] != "allow" or session.get("local_generation") != intent["generation"]:
        raise PermissionError("session_cancelled")
    anchor, offline_diag = _prepared_anchor_checked(
        session,
        interactive=interactive,
        has_activation_receipt=has_activation_receipt,
    )
    WallVault().save(session)
    _anchor_save(anchor)
    if pending is not None and (pending["cancelled"].is_set()
            or _pending_logins.get(session["login_attempt"]) is not pending
            or pending["created"] + _PENDING_TTL <= _now()):
        _forget_locally()
        raise PermissionError("session_cancelled")
    if _read_intent() != intent:
        raise PermissionError("session_cancelled")
    if intent["state"] == "deny":
        _intent_unavailable = True
        try:
            _write_intent("allow", intent["generation"])
        except Exception:
            _forget_locally()
            raise
        _intent_unavailable = False
    now = _now()
    _remember_online(session, now, _offline_expires_at(session, now), last_reconnect)
    _last_offline_diagnostics.clear()
    _last_offline_diagnostics[_fingerprint(session)] = dict(offline_diag)
    _rescue = False
    return offline_diag


def native_app_id() -> str:
    """App ID for Reader-parity native auth and activation receipts (default ``kdna-work``)."""
    raw_override = os.environ.get(ENV_ACCOUNT_APP_ID, "").strip()
    if raw_override:
        return account_contract().app_id
    return STANDARD_APP_ID


def _activation_expected_app_id() -> str | set[str]:
    raw_override = os.environ.get(ENV_ACCOUNT_APP_ID, "").strip()
    if raw_override:
        return account_contract().app_id
    return {STANDARD_APP_ID, account_contract().app_id}


def _activation_fingerprint(raw_jws: str) -> str:
    return hashlib.sha256(raw_jws.strip().encode("ascii", errors="ignore")).hexdigest()


def _configured_native_session(session: dict) -> bool:
    try:
        raw_contract = os.environ.get(ENV_ACCOUNT_CONTRACT, "").strip().lower()
        if raw_contract and _CONTRACT_ALIASES.get(raw_contract) != CONTRACT_PURE_KDNA:
            return False
        region = session.get("region", "overseas")
        if region not in {"domestic", "overseas"}:
            return False
        return (
            session.get("account_contract") == CONTRACT_PURE_KDNA
            and session.get("account_base") == account_base_url(region)
            and session.get("app_id") == native_app_id()
        )
    except ValueError:
        return False


def _store_activation_verified(
    verified: VerifiedActivation,
    *,
    session: dict[str, Any] | None = None,
    interactive: bool = True,
    pending: dict | None = None,
    email_hint: str = "",
) -> dict[str, Any]:
    """Persist verified ``activation.jws`` (0o600, Keychain-decoupled) and allow intent."""
    global _rescue, _intent_unavailable
    intent = None if interactive else _read_intent()
    if interactive or intent is None or intent.get("state") != "allow":
        generation = secrets.token_hex(24)
        _intent_unavailable = True
        _write_intent("deny", generation)
        _intent_unavailable = False
        intent = {"state": "deny", "generation": generation}
    else:
        generation = intent["generation"]

    activation_receipt.write_activation_file(verified.raw_jws)

    if session and isinstance(session.get("access_token"), str) and session["access_token"]:
        session["local_generation"] = generation
        try:
            WallVault().save(session)
        except Exception:
            # Activation is Keychain-decoupled: a locked or unavailable Keychain
            # must never block offline-permanent activation.
            logger.warning("login-wall optional token vault write skipped; activation.jws persisted")

    if pending is not None and (
        pending["cancelled"].is_set()
        or _pending_logins.get(session["login_attempt"] if session else "") is not pending
        or pending["created"] + _PENDING_TTL <= _now()
    ):
        _forget_locally()
        raise PermissionError("session_cancelled")
    if _read_intent() != intent:
        activation_receipt.delete_activation_file()
        raise PermissionError("session_cancelled")
    if intent["state"] == "deny":
        _intent_unavailable = True
        try:
            _write_intent("allow", generation)
        except Exception:
            _forget_locally()
            raise
        _intent_unavailable = False

    act_fp = _activation_fingerprint(verified.raw_jws)
    _revoked.discard(act_fp)
    _activation_email_hints.clear()
    display_email = verified.email_masked or email_hint or (session.get("email", "") if session else "")
    if display_email:
        _activation_email_hints[act_fp] = display_email
    _last_offline_diagnostics.clear()
    _rescue = False
    return {
        "diagnostic_code": "ok",
        "region": verified.region,
        "offline_grace_available": True,
        "offline_permanent": True,
        "hint": "",
    }


def _read_verified_local_activation() -> tuple[VerifiedActivation | None, dict[str, Any] | None]:
    """Read and Ed25519-verify ``state_dir()/activation.jws`` with zero network/Keychain."""
    try:
        raw = activation_receipt.read_activation_file()
    except ActivationReceiptError as exc:
        return None, {
            "diagnostic_code": exc.diagnostic_code,
            "region": "",
            "offline_grace_available": False,
            "offline_permanent": False,
            "hint": exc.hint,
        }
    if not raw:
        return None, None
    act_fp = _activation_fingerprint(raw)
    if act_fp in _revoked:
        return None, {
            "diagnostic_code": "activation_revoked",
            "region": "",
            "offline_grace_available": False,
            "offline_permanent": False,
            "hint": "Local activation has been revoked; sign in again.",
        }
    try:
        expected_app_id = _activation_expected_app_id()
        verified = activation_receipt.verify_receipt(raw, expected_app_id=expected_app_id)
        if verified.issuer != account_base_url(verified.region):
            raise ActivationReceiptError(
                "activation_issuer_mismatch",
                "activation_receipt issuer does not match configured regional account base URL.",
            )
        return verified, None
    except ActivationReceiptError as exc:
        return None, {
            "diagnostic_code": exc.diagnostic_code,
            "region": "",
            "offline_grace_available": False,
            "offline_permanent": False,
            "hint": exc.hint,
        }
    except ValueError:
        return None, {
            "diagnostic_code": "activation_receipt_invalid",
            "region": "",
            "offline_grace_available": False,
            "offline_permanent": False,
            "hint": "activation_receipt verification failed.",
        }


def complete_login(code: str, state: str) -> dict:
    with _pending_lock:
        pending = _pending_logins.get(state)
        if not pending or pending["exchanging"] or pending["created"] + _PENDING_TTL <= _now():
            return {"ok": False, "error": "login_attempt_expired"}
        pending["exchanging"] = True
    try:
        app_id = pending.get("app_id", APP_ID)
        cb_path = pending.get("callback_path", STANDARD_CALLBACK_PATH)
        post_kwargs: dict[str, Any] = {
            "json": {
                "app_id": app_id,
                "code": code,
                "code_verifier": pending["verifier"],
                "redirect_uri": pending["redirect_uri"],
            },
            "timeout": _TIMEOUT,
        }
        if pending.get("account_contract") == CONTRACT_PURE_KDNA:
            post_kwargs["headers"] = {"X-App-Id": app_id}
        resp = httpx.post(_route(pending, "token"), **post_kwargs)
        if resp.status_code != 200:
            diag = diagnose_gateway_response(
                resp,
                region=pending["region"],
                app_id=app_id,
                callback_path=cb_path,
            )
            logger.warning(
                "login-wall token exchange rejected status=%s diagnostic=%s region=%s app_id=%s",
                resp.status_code,
                diag["diagnostic_code"],
                pending["region"],
                app_id,
            )
            raise _GatewayDiagnosticError("login_exchange_failed", diag)
        body = resp.json()
        if not isinstance(body, dict) or not isinstance(body.get("access_token"), str) or not body["access_token"]:
            raise ValueError("account_response_invalid")
        expires = int(body.get("expires_in") or 3600)
        raw_offline = body.get("offline_session", "")
        raw_activation = body.get("activation_receipt", "")
        has_activation_receipt = bool(raw_activation)
        verified_activation: VerifiedActivation | None = None
        if isinstance(raw_activation, str) and raw_activation.strip():
            try:
                verified_activation = activation_receipt.verify_receipt(
                    raw_activation,
                    expected_region=pending["region"],
                    expected_issuer=pending["account_base"],
                    expected_app_id=app_id,
                )
            except ActivationReceiptError:
                verified_activation = None
        session: dict[str, Any] = {
            "access_token": body["access_token"],
            "refresh_token": body.get("refresh_token", ""),
            "expires_at": _now() + expires,
            "expires_in": expires,
            "user_id": str((body.get("user") or {}).get("id") or ""),
            "region": pending["region"],
            "account_base": pending["account_base"],
            "app_id": app_id,
            "offline_session": raw_offline if isinstance(raw_offline, str) else "",
            "login_attempt": state,
        }
        if pending.get("account_contract"):
            session["account_contract"] = pending["account_contract"]
        _verify_online(session)
        if verified_activation is not None and verified_activation.sub != session["user_id"]:
            verified_activation = None
        with _pending_lock:
            if _pending_logins.get(state) is not pending or pending["cancelled"].is_set() or pending["created"] + _PENDING_TTL <= _now():
                return {"ok": False, "error": "login_attempt_expired"}
            if verified_activation is not None:
                offline_diag = _store_activation_verified(
                    verified_activation,
                    session=session,
                    interactive=True,
                    pending=pending,
                    email_hint=session.get("email", ""),
                )
            else:
                offline_diag = _store_verified(
                    session,
                    interactive=True,
                    pending=pending,
                    has_activation_receipt=has_activation_receipt,
                )
            if pending["cancelled"].is_set():
                _forget_locally()
                _revoked.add(_fingerprint(session))
                if verified_activation is not None:
                    _revoked.add(_activation_fingerprint(verified_activation.raw_jws))
                try:
                    _revoke_anchor(session)
                except Exception:
                    pass
                WallVault().clear()
                return {"ok": False, "error": "login_attempt_expired"}
            current_status = _status_locked()
        return {
            "ok": True,
            "session": _session_view(session),
            "status": current_status,
            "offline_diagnostic": offline_diag,
        }
    except httpx.HTTPError:
        return {"ok": False, "error": "account_unreachable"}
    except _GatewayDiagnosticError as exc:
        return {"ok": False, "error": "login_verification_failed", "diagnostic": exc.diagnostic}
    except (ValueError, TypeError, PermissionError):
        return {"ok": False, "error": "login_verification_failed"}
    except Exception:
        logger.warning("login-wall session could not be stored securely")
        return {"ok": False, "error": "secure_storage_unavailable"}
    finally:
        with _pending_lock:
            if _pending_logins.get(state) is pending:
                _pending_logins.pop(state, None)


def _session_view(session: dict) -> dict:
    expires_at = _access_expires_at(session)
    return {"user_id": session.get("user_id", ""), "email": session.get("email", ""),
            "region": session.get("region", "overseas"), "access_expires_at": expires_at,
            "access_expired": expires_at <= _now()}


def status() -> dict:
    # Serialize cache/anchor reads and high-water updates with identity commits.
    with _pending_lock:
        return _status_locked()


@dataclasses.dataclass(frozen=True)
class CompanionAccountSession:
    account_id: str
    session_id: str
    binding: str


def companion_account_session() -> CompanionAccountSession | None:
    """Locate this Work login without returning its access or renewal credential."""
    with _pending_lock:
        state = _status_locked()
        if state.get("signed_in") is not True:
            return None
        session = WallVault().load()
        if (not session or session.get("user_id") != state.get("user_id")
                or (session.get("region") or "overseas") != state.get("region")):
            return None
        session_id = session.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            return None
        digest = hashlib.sha256(_fingerprint(_with_account_route(session)).encode()).hexdigest()
        return CompanionAccountSession(state["user_id"], session_id, digest)


def _auth_status_fields(signed_in: bool) -> dict[str, Any]:
    req = wall_enabled()
    return {
        "enabled": req,
        "auth_mode": AUTH_MODE_REQUIRED if req else auth_mode(),
        "wall_required": req,
        "auth_available": auth_available(),
        "cloud_signin_enabled": cloud_signin_enabled(),
        "local_mode": (not signed_in and not req),
    }


def _status_locked(outcome: VaultRead | None = None) -> dict:
    # Step 1: check explicit deny/forget intent first (<0.1ms, zero Keychain).
    intent_error = False
    intent: dict | None = None
    if _intent_unavailable:
        intent_error = True
    else:
        try:
            intent = _read_intent()
        except Exception:
            intent_error = True

    if intent_error:
        return {
            **_auth_status_fields(False),
            "vault_unavailable": True,
            "vault_error": "secure_storage_unavailable",
            "signed_in": False,
            "user_id": "",
            "email": "",
            "access_expires_at": 0,
            "access_expired": False,
            "offline": True,
            "offline_permanent": False,
            "identity_state": "RESCUE" if _rescue else "UNVERIFIED",
            "attempt": pending_attempt(),
            "next_check_at": None,
            "resume_check_at": None,
        }

    if intent is not None and intent["state"] != "allow":
        # Explicit deny/forget intent immediately suppresses activation.jws and Keychain.
        return {
            **_auth_status_fields(False),
            "vault_unavailable": False,
            "signed_in": False,
            "user_id": "",
            "email": "",
            "access_expires_at": 0,
            "access_expired": False,
            "offline": True,
            "offline_permanent": False,
            "identity_state": "RESCUE" if _rescue else "UNVERIFIED",
            "attempt": pending_attempt(),
            "next_check_at": None,
            "resume_check_at": None,
        }

    # Step 2: pure-local <1ms Ed25519 verification of state_dir()/activation.jws
    # (zero network, zero Keychain, no 7-day expiry, no 300s short lease).
    verified_act, act_diag = _read_verified_local_activation()
    if verified_act is not None:
        act_fp = _activation_fingerprint(verified_act.raw_jws)
        email = verified_act.email_masked or _activation_email_hints.get(act_fp, "")
        return {
            **_auth_status_fields(True),
            "vault_unavailable": False,
            "signed_in": True,
            "user_id": verified_act.sub,
            "email": email,
            "email_masked": verified_act.email_masked or "",
            "region": verified_act.region,
            "tier": verified_act.tier,
            "access_expires_at": 0,
            "access_expired": False,
            "offline": True,
            "offline_permanent": True,
            "identity_state": "ACTIVATED_LOCAL",
            "attempt": pending_attempt(),
            "next_check_at": None,
            "resume_check_at": None,
            "offline_diagnostic": {
                "diagnostic_code": "ok",
                "region": verified_act.region,
                "offline_grace_available": True,
                "offline_permanent": True,
                "hint": "",
            },
        }

    # Step 3: transitional compatibility with legacy offline_session / WallVault sessions.
    if outcome is None:
        outcome = WallVault().read()
    session = outcome.session
    now = _now()
    result = {**_auth_status_fields(False), "vault_unavailable": outcome.unavailable, "signed_in": False,
              "user_id": "", "email": "", "access_expires_at": 0, "access_expired": False,
              "offline": True, "offline_permanent": False, "identity_state": "UNVERIFIED",
              "attempt": pending_attempt(), "next_check_at": None, "resume_check_at": None}
    if outcome.reason == "session_corrupt":
        result["identity_state"] = "EXPIRED"
    if outcome.unavailable:
        result["vault_error"] = "secure_storage_unavailable"
    if session:
        result.update(_session_view(session), identity_state="EXPIRED")
        fingerprint = _fingerprint(session)
        check = _online.get(fingerprint)
        configured = _configured(session) or _configured_native_session(session)
        if configured and fingerprint not in _revoked:
            active = check is not None and check.checked_at <= now < check.expires_at
            grace_until = 0 if active and not check.signed else _offline_expires_at(session, now, checkpoint=not active)
            if active and (not check.signed or grace_until):
                result.update(signed_in=True, offline=False, identity_state="VERIFIED_ONLINE")
            elif grace_until:
                result.update(signed_in=True, identity_state="GRACE")
            if result["identity_state"] == "GRACE" or (
                result["identity_state"] == "VERIFIED_ONLINE" and check is not None and check.signed
            ):
                result["offline_diagnostic"] = {
                    "diagnostic_code": "ok",
                    "region": session.get("region", "overseas"),
                    "offline_grace_available": True,
                    "hint": "",
                }
            elif fingerprint in _last_offline_diagnostics:
                result["offline_diagnostic"] = dict(_last_offline_diagnostics[fingerprint])
            else:
                result["offline_diagnostic"] = _diagnose_offline_state(session, now)
        if result["enabled"] and not _rescue and not result["attempt"] and fingerprint not in _revoked:
            # A pre-region vault can reauthenticate against the legacy overseas
            # issuer. A cache for another issuer remains gated and is never sent.
            if _configured(_with_account_route(session)):
                due = now if check is None or (check.signed and not result["signed_in"]) else check.check_at
                result.update(next_check_at=due, resume_check_at=check.checked_at + _RESUME_DELAY if check else now)
    elif act_diag is not None:
        result["offline_diagnostic"] = act_diag
    if _rescue and not result["signed_in"]:
        result["identity_state"] = "RESCUE"
    result["local_mode"] = (not bool(result.get("signed_in"))) and (not bool(result.get("wall_required")))
    return result


def enter_rescue() -> dict:
    global _rescue
    _rescue = True
    return {"ok": True, **status()}


def maintenance_reason(state: dict, *, resumed: bool = False) -> str | None:
    """Decide when the desktop's local account watcher should start outbound work."""
    due = state.get("next_check_at")
    now = _now()
    if due is None:
        return None
    if now >= due:
        return "scheduled"
    if resumed and now >= state["resume_check_at"]:
        return "resume"
    return None


def _with_account_route(session: dict) -> dict:
    # A pre-region overseas vault may migrate only after an actual online check.
    routed = session.copy()
    routed.setdefault("region", "overseas")
    routed.setdefault("account_base", account_base_url("overseas"))
    routed.setdefault("app_id", APP_ID)
    return routed


def refresh(reason: str = "manual") -> dict:
    """Verify at most once for the current local identity and token generation."""
    with _pending_lock:
        epoch = _epoch
        current = _status_locked()
        if current.get("identity_state") == "ACTIVATED_LOCAL" and current.get("offline_permanent"):
            if reason != "manual":
                return {"ok": True, **current, "refreshed": False, "token_rotated": False}
            outcome = WallVault().read()
            if not outcome.session:
                return {"ok": True, **current, "refreshed": False, "token_rotated": False}
            session = outcome.session
        else:
            outcome = WallVault().read()
            session = outcome.session
            if not session:
                return {"ok": False, **_status_locked(outcome), "error": "no_session"}
        original = _fingerprint(session)
        if original in _revoked:
            return {"ok": False, **_status_locked(outcome), "error": "session_revoked"}
        routed_session = _with_account_route(session)
        if not (_configured(routed_session) or _configured_native_session(session)):
            return {"ok": False, **_status_locked(outcome), "error": "account_configuration_changed"}
        flight_key = (epoch, original)
        flight = _refresh_flights.get(flight_key)
        leader = flight is None
        check = _online.get(original)
        reconnect_at = check.last_reconnect if check else None
        if leader:
            if reason != "manual":
                state = _status_locked(outcome)
                now = _now()
                due = maintenance_reason(state, resumed=reason == "resume")
                reconnect = (reason == "reconnect" and state["next_check_at"] is not None
                             and (reconnect_at is None or now - reconnect_at >= _RECONNECT_DEBOUNCE)
                             and (check is None or check.failures or now - check.checked_at >= _RECONNECT_DEBOUNCE))
                if due is None and not reconnect:
                    return {"ok": True, **state, "refreshed": False, "token_rotated": False}
                if reconnect:
                    reconnect_at = now
            flight = Future()
            _refresh_flights[flight_key] = flight
    if leader:
        try:
            result = _refresh_session(session, epoch, original, check, reconnect_at)
            flight.set_result(result)
        except BaseException as exc:
            flight.set_exception(exc)
            raise
        finally:
            with _pending_lock:
                _refresh_flights.pop(flight_key, None)
    result_epoch, fields = flight.result()
    with _pending_lock:
        if result_epoch != _epoch or fields.get("error") == "account_changed":
            return {"ok": False, "signed_in": False, "error": "account_changed"}
        return {**_status_locked(), **fields}


def _same_session(epoch: int, fingerprint: str) -> bool:
    if epoch != _epoch:
        return False
    current = WallVault().load()
    return bool(current and _fingerprint(current) == fingerprint)


def _retain_unchecked_rotation(previous: dict, rotated: dict, now: float) -> str:
    """Preserve the replacement credentials when only their verification failed."""
    rotated["pending_offline_session"] = rotated.pop("offline_session", "")
    if _offline_expires_at(previous, now):
        # Once disconnected, only the original signed grant still knows this
        # user. Preserve its original scope, verification time and expiration.
        rotated["offline_session"] = previous["offline_session"]
    anchor = _prepared_anchor(rotated)
    WallVault().save(rotated)
    _anchor_save(anchor)
    return _fingerprint(rotated)


def _refresh_session(original_session: dict, epoch: int, original: str, check: _Verification | None,
                     reconnect_at: float | None) -> tuple[int, dict]:
    session = _with_account_route(original_session)
    rotated = False
    verified = False
    has_activation_receipt = False
    rotated_activation: VerifiedActivation | None = None
    try:
        now = _now()
        grace_until = 0 if "pending_offline_session" in session else _offline_expires_at(original_session, now)
        if now >= _renewal_at(session, grace_until):
            session_app_id = _session_app_id(session)
            body = {"refresh_token": session.get("refresh_token", "")}
            if session["region"] == "domestic":
                body["app_id"] = session_app_id
            resp = httpx.post(_route(session, "refresh"), json=body, headers=_headers(session), timeout=_TIMEOUT)
            if resp.status_code in {401, 403}:
                raise PermissionError("session_revoked")
            if resp.status_code != 200:
                diag = diagnose_gateway_response(
                    resp,
                    region=session["region"],
                    app_id=session_app_id,
                )
                raise _GatewayDiagnosticError("account_unavailable", diag)
            data = resp.json()
            if not isinstance(data, dict) or not isinstance(data.get("access_token"), str) or not data["access_token"]:
                raise ValueError("account_response_invalid")
            expires_in = int(data.get("expires_in") or 3600)
            raw_activation = data.get("activation_receipt", "")
            has_activation_receipt = bool(raw_activation)
            if isinstance(raw_activation, str) and raw_activation.strip():
                try:
                    rotated_activation = activation_receipt.verify_receipt(
                        raw_activation,
                        expected_region=session["region"],
                        expected_issuer=session["account_base"],
                        expected_app_id=session_app_id,
                    )
                except ActivationReceiptError:
                    rotated_activation = None
            raw_offline = data.get("offline_session", "")
            session.update(
                access_token=data["access_token"],
                refresh_token=data.get("refresh_token") or session.get("refresh_token", ""),
                expires_at=_now() + expires_in,
                expires_in=expires_in,
                offline_session=raw_offline if isinstance(raw_offline, str) else "",
            )
            rotated = True
        _verify_online(session)
        verified = True
        if rotated_activation is not None and rotated_activation.sub != session["user_id"]:
            rotated_activation = None
        if "pending_offline_session" in session:
            pending = session.pop("pending_offline_session")
            if not rotated:
                session["offline_session"] = pending
        with _pending_lock:
            if not _same_session(epoch, original):
                return epoch, {"ok": False, "error": "account_changed"}
            if rotated_activation is not None:
                _store_activation_verified(
                    rotated_activation,
                    session=session,
                    interactive=False,
                    email_hint=session.get("email", ""),
                )
                return epoch, {"ok": True, "refreshed": True, "token_rotated": rotated}
            now = _now()
            grace_until = _offline_expires_at(original_session, now)
            same_material = {**session, "last_verified_at": original_session.get("last_verified_at")} == original_session
            if same_material and (grace_until or not original_session.get("offline_session")):
                # An active-session GET doesn't issue a new offline receipt.
                # Keep the exact durable grant and update only the online lease.
                _remember_online(original_session, now, grace_until, reconnect_at)
            else:
                _store_verified(
                    session,
                    last_reconnect=reconnect_at,
                    has_activation_receipt=has_activation_receipt,
                )
            return epoch, {"ok": True, "refreshed": True, "token_rotated": rotated}
    except PermissionError:
        with _pending_lock:
            if not _same_session(epoch, original):
                return epoch, {"ok": False, "error": "account_changed"}
            _revoked.add(original)
            _forget_locally()
            # Retain revocation even when physical vault deletion fails.
            try:
                _revoke_anchor(original_session)
            except Exception:
                pass
            WallVault().clear()
            return _epoch, {"ok": False, "error": "session_revoked"}
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        if verified:
            return epoch, {"ok": False, "error": "secure_storage_unavailable"}
        with _pending_lock:
            if not _same_session(epoch, original):
                return epoch, {"ok": False, "error": "account_changed"}
            now = _now()
            failures = min(5, 1 + (check.failures if check else 0))
            delay = min(_RETRY_LIMIT, _RETRY_INITIAL * 2 ** (failures - 1))
            stored_rotation = False
            if rotated and original_session.get("local_generation") and original_session.get("session_id"):
                try:
                    replacement = _retain_unchecked_rotation(original_session, session, now)
                except Exception:
                    return epoch, {"ok": False, "error": "secure_storage_unavailable"}
                _online.pop(original, None)
                original = replacement
                stored_rotation = True
            _online[original] = _Verification(now, 0, now + delay, failures=failures, last_reconnect=reconnect_at)
            out: dict[str, Any] = {
                "ok": False,
                "refreshed": False,
                "token_rotated": stored_rotation,
                "error": "account_unreachable",
            }
            if isinstance(exc, _GatewayDiagnosticError):
                out["diagnostic"] = exc.diagnostic
            return epoch, out
    except Exception:
        return epoch, {"ok": False, "error": "secure_storage_unavailable"}


def logout() -> dict:
    for pending in list(_pending_logins.values()):
        pending["cancelled"].set()
    with _pending_lock:
        had_activation = activation_receipt.activation_file_path().exists()
        intent_ok = _forget_locally()
        _pending_logins.clear()
        # Record explicit intent before a possibly blocked read. Reading here
        # serves provider revocation only, and never reestablishes permission.
        session = WallVault()._read_stored().session
        cleared = WallVault().clear()
        if session:
            _revoked.add(_fingerprint(session))
            try:
                _revoke_anchor(session)
            except Exception:
                # Durable intent independently denies restoration; a blocked
                # secure anchor write cannot undo explicit sign-out.
                pass
    if session:
        session.setdefault("region", "overseas")
        session.setdefault("account_base", account_base_url("overseas"))
        if _configured(session) or _configured_native_session(session):
            try:
                httpx.post(
                    _route(session, "logout"),
                    headers=_headers(session),
                    json={"refresh_token": session.get("refresh_token", "")},
                    timeout=_TIMEOUT,
                )
            except httpx.HTTPError:
                pass
    was_signed_in = bool(session or had_activation)
    if not intent_ok or (not cleared and not (had_activation and session is None)):
        return {"ok": False, "was_signed_in": was_signed_in, "vault_unavailable": True, "error": "secure_storage_unavailable"}
    return {"ok": True, "was_signed_in": was_signed_in}


def production_allowed() -> bool:
    return not wall_enabled() or status()["signed_in"] is True


def request_allowed(method: str, path: str) -> bool:
    public_get = {
        "/v1/health",
        "/v1/capabilities",
        "/v1/auth/status",
        "/v1/wall/status",
        "/v1/wall/resolve-region",
        "/v1/wall/rescue/assets",
        "/v1/wall/rescue/export",
        "/callback",
        "/wall/callback",
        "/account/callback",
    }
    try:
        public_get.add(account_contract().callback_path)
    except ValueError:
        pass
    public = {
        "GET": public_get,
        "POST": {
            "/v1/wall/login",
            "/v1/wall/open",
            "/v1/wall/cancel",
            "/v1/wall/refresh",
            "/v1/wall/logout",
            "/v1/wall/rescue",
            "/v1/wall/rescue/delete",
            "/v1/wall/password-login",
            "/v1/wall/register/precheck",
            "/v1/wall/register/phone-otp/send",
            "/v1/wall/register/email-otp/send",
            "/v1/wall/register/complete",
            "/v1/wall/bind-phone/send",
            "/v1/wall/bind-phone/complete",
        },
    }
    if method == "OPTIONS" or path in public.get(method, set()):
        return True
    if not path.startswith(("/v1/", "/mobile/")):
        return True
    return production_allowed()


def browser_destination(destination: str, *, region: str = "overseas", lang: str = "zh", attempt_id: str = "") -> dict:
    """Resolve only known account pages; never accept a caller-supplied URL."""
    if destination == "authorize":
        attempt = pending_attempt()
        if not attempt or attempt["attempt_id"] != attempt_id:
            return {"ok": False, "error": "login_attempt_expired"}
        return {"ok": True, "url": attempt["authorize_url"]}
    if destination not in {"profile", "terms", "privacy", "reset"} or region not in {"domestic", "overseas"} or lang not in {"zh", "en"}:
        return {"ok": False, "error": "invalid_account_page"}
    if destination == "reset":
        if region == "domestic":
            path = "/zh/reset"
        elif lang == "zh":
            path = "/zh/reset-password"
        else:
            path = "/reset-password"
        return {"ok": True, "url": f"{account_base_url(region)}{path}?lang={lang}"}
    prefix = "/zh" if region == "overseas" and lang == "zh" else ""
    page = "me" if destination == "profile" else destination
    return {"ok": True, "url": f"{account_base_url(region)}{prefix}/{page}?lang={lang}"}


# -- Reader-parity dual-region native auth client (zero secret leakage) ---------

_MAINLAND_TIMEZONES = frozenset({
    "Asia/Shanghai",
    "Asia/Chongqing",
    "Asia/Harbin",
    "Asia/Urumqi",
    "PRC",
})

_NATIVE_ERROR_MESSAGES: dict[str, str] = {
    "step_up_required": "Additional verification is required. Please continue in your browser.",
    "phone_binding_required": "A verified +86 mobile number is required for this account.",
    "invalid_credentials": "Incorrect email/phone or password.",
    "email_taken": "This email address is already registered.",
    "phone_taken": "This phone number is already bound to another account.",
    "invalid_phone": "Please enter a valid 11-digit China mainland mobile number.",
    "invalid_email": "Please enter a valid email address.",
    "identifier_invalid": "Please enter a valid email address or China mainland mobile number.",
    "invalid_password": "Password must be 8 to 32 characters (at most 72 UTF-8 bytes).",
    "invalid_otp": "Verification code is invalid or expired.",
    "invalid_region": "Unsupported account region.",
    "password_signup_required": "Please complete password sign-up first.",
    "email_not_confirmed": "Email address has not been confirmed yet.",
    "rate_limited": "Too many requests. Please wait before trying again.",
    "app_unavailable": "Account service is not currently enabled for this application.",
    "service_unavailable": "Account service is temporarily unavailable. Please try again later.",
    "network_error": "Unable to reach the account service. Check your network connection.",
    "activation_invalid": "Account activation receipt could not be verified locally.",
    "response_invalid": "Received an unexpected response from the account service.",
    "request_rejected": "The account service rejected this request.",
}

_UPSTREAM_CODE_MAP: dict[str, tuple[str, int]] = {
    "step_up_required": ("step_up_required", 428),
    "phone_binding_required": ("phone_binding_required", 403),
    "phone_verification_required": ("phone_binding_required", 403),
    "invalid_credentials": ("invalid_credentials", 401),
    "email_already_registered": ("email_taken", 409),
    "email_taken": ("email_taken", 409),
    "phone_already_bound": ("phone_taken", 409),
    "phone_taken": ("phone_taken", 409),
    "invalid_phone": ("invalid_phone", 400),
    "invalid_email": ("invalid_email", 400),
    "email_suppressed": ("invalid_email", 400),
    "invalid_password": ("invalid_password", 400),
    "weak_password": ("invalid_password", 400),
    "password_signup_required": ("password_signup_required", 400),
    "email_not_confirmed": ("email_not_confirmed", 403),
    "invalid_otp": ("invalid_otp", 400),
    "invalid_otp_code": ("invalid_otp", 400),
    "invalid_or_expired_otp": ("invalid_otp", 400),
    "otp_expired": ("invalid_otp", 400),
    "otp_attempts_exceeded": ("invalid_otp", 400),
    "otp_max_attempts": ("invalid_otp", 400),
    "rate_limited": ("rate_limited", 429),
    "otp_cooldown": ("rate_limited", 429),
    "too_many_requests": ("rate_limited", 429),
    "unknown_app": ("app_unavailable", 403),
    "app_disabled": ("app_unavailable", 403),
    "storage_unavailable": ("service_unavailable", 503),
    "sms_unavailable": ("service_unavailable", 503),
    "sms_delivery_failed": ("service_unavailable", 503),
    "mail_delivery_failed": ("service_unavailable", 503),
    "otp_unavailable": ("service_unavailable", 503),
    "otp_delivery_unavailable": ("service_unavailable", 503),
    "session_error": ("service_unavailable", 503),
}


def _native_error(
    code: str,
    status_code: int,
    *,
    challenge_token: str | None = None,
    cooldown_seconds: int | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "status_code": int(status_code),
        "code": code,
        "message": _NATIVE_ERROR_MESSAGES.get(code, _NATIVE_ERROR_MESSAGES["request_rejected"]),
    }
    if challenge_token:
        out["challenge_token"] = challenge_token
    if cooldown_seconds is not None:
        out["cooldown_seconds"] = cooldown_seconds
    return out


def _valid_text_token(value: Any, max_len: int) -> bool:
    if not isinstance(value, str) or not value or len(value) > max_len:
        return False
    return not any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7F for c in value)


def _valid_email(value: str) -> bool:
    if not isinstance(value, str):
        return False
    trimmed = value.strip()
    if len(trimmed) < 3 or len(trimmed) > 320 or not _valid_text_token(trimmed, 320):
        return False
    if trimmed.count("@") != 1:
        return False
    local, domain = trimmed.split("@", 1)
    return (
        bool(local)
        and bool(domain)
        and "." in domain
        and not domain.startswith(".")
        and not domain.endswith(".")
    )


def _valid_register_password(value: str) -> bool:
    if not isinstance(value, str):
        return False
    if not (8 <= len(value) <= 32):
        return False
    if len(value.encode("utf-8")) > 72:
        return False
    return not any(ord(c) < 0x20 or ord(c) == 0x7F for c in value)


def _valid_login_password(value: str) -> bool:
    if not isinstance(value, str) or not (1 <= len(value) <= 128):
        return False
    return not any(ord(c) < 0x20 or ord(c) == 0x7F for c in value)


def _normalize_cn_phone(raw: Any) -> Optional[str]:
    if not isinstance(raw, str):
        return None
    cleaned = "".join(ch for ch in raw.strip() if ch not in {" ", "-", "\u00a0"})
    if cleaned.startswith("+86"):
        stripped = cleaned[3:]
    elif cleaned.startswith("0086"):
        stripped = cleaned[4:]
    elif len(cleaned) == 13 and cleaned.startswith("861"):
        stripped = cleaned[2:]
    else:
        stripped = cleaned
    if (
        len(stripped) == 11
        and stripped.startswith("1")
        and stripped[1] in "3456789"
        and stripped.isascii()
        and stripped.isdigit()
    ):
        return stripped
    return None


def _normalize_login_identifier(region: str, raw: Any) -> tuple[Optional[str], Optional[str]]:
    if not isinstance(raw, str):
        return None, ("identifier_invalid" if region == "domestic" else "invalid_email")
    trimmed = raw.strip()
    if region == "domestic":
        phone = _normalize_cn_phone(trimmed)
        if phone is not None:
            return phone, None
        if _valid_email(trimmed):
            return trimmed, None
        return None, "identifier_invalid"
    if _valid_email(trimmed):
        return trimmed, None
    return None, "invalid_email"


def _valid_otp_code(code: Any) -> Optional[str]:
    if not isinstance(code, str):
        return None
    trimmed = code.strip()
    if len(trimmed) == 6 and trimmed.isascii() and trimmed.isdigit():
        return trimmed
    return None


def _extract_native_upstream_error(
    action: str,
    response: httpx.Response,
) -> dict[str, Any]:
    """Classify an upstream auth error response without echoing raw provider bodies."""
    status_code = int(response.status_code)
    upstream_code = ""
    challenge_token: Optional[str] = None
    cooldown_seconds: Optional[int] = None
    try:
        data = response.json()
    except (ValueError, TypeError):
        data = None
    if isinstance(data, dict):
        err_obj = data.get("error")
        candidates: list[Any] = [data.get("code"), err_obj]
        if isinstance(err_obj, dict):
            candidates.insert(0, err_obj.get("code"))
        for candidate in candidates:
            if isinstance(candidate, str) and candidate.strip():
                norm = candidate.strip().lower()
                if norm in _UPSTREAM_CODE_MAP:
                    upstream_code = norm
                    break
        raw_challenge = data.get("challenge_token")
        if raw_challenge is None and isinstance(err_obj, dict):
            raw_challenge = err_obj.get("challenge_token")
        if _valid_text_token(raw_challenge, 1024):
            challenge_token = raw_challenge
        raw_cooldown = data.get("cooldown_seconds")
        if raw_cooldown is None:
            raw_cooldown = data.get("retry_after")
        if type(raw_cooldown) is int and 0 < raw_cooldown <= 600:
            cooldown_seconds = raw_cooldown

    if upstream_code in _UPSTREAM_CODE_MAP:
        mapped_code, default_status = _UPSTREAM_CODE_MAP[upstream_code]
        eff_status = 428 if mapped_code == "step_up_required" else (
            403 if mapped_code == "phone_binding_required" else default_status
        )
        return _native_error(
            mapped_code,
            eff_status,
            challenge_token=challenge_token if mapped_code == "phone_binding_required" else None,
            cooldown_seconds=cooldown_seconds if mapped_code == "rate_limited" else None,
        )

    if status_code == 428:
        return _native_error("step_up_required", 428)
    if status_code == 429:
        return _native_error("rate_limited", 429, cooldown_seconds=cooldown_seconds)
    if 500 <= status_code <= 599:
        return _native_error("service_unavailable", 503)
    if action in {"register_complete", "bind_phone_complete"} and status_code in {400, 401, 422}:
        return _native_error("invalid_otp", 400)
    if action in {"login", "bind_phone_send"} and status_code == 401:
        return _native_error("invalid_credentials", 401)
    if action in {"register_precheck", "register_email_otp_send"} and status_code == 409:
        return _native_error("email_taken", 409)
    if action in {"register_phone_otp_send", "bind_phone_send"} and status_code == 409:
        return _native_error("phone_taken", 409)
    if status_code in {401, 403}:
        return _native_error("request_rejected", status_code)
    return _native_error("request_rejected", 400)


def _native_headers(app_id: str) -> dict[str, str]:
    return {
        "X-App-Id": app_id,
        "Accept": "application/json",
        "Cache-Control": "no-store",
    }


def _parse_iso_utc(raw: Any) -> Optional[float]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.timestamp()


def _fallback_region_from_local_signals() -> str:
    """Offline region heuristic matching Reader ``preferred_region_from_signals``."""
    def _is_mainland_tz(value: str) -> bool:
        trimmed = value.strip()
        return any(trimmed == zone or trimmed.endswith("/" + zone) for zone in _MAINLAND_TIMEZONES)

    tz = os.environ.get("TZ", "").strip()
    if tz:
        return "domestic" if _is_mainland_tz(tz) else "overseas"
    try:
        target = os.readlink("/etc/localtime")
        if target.strip():
            return "domestic" if _is_mainland_tz(target) else "overseas"
    except OSError:
        pass
    loc = (os.environ.get("LC_ALL") or os.environ.get("LANG") or "").strip().lower()
    if loc.startswith(("zh_cn", "zh-cn", "zh-hans")):
        return "domestic"
    return "overseas"


def _probe_service_profile(
    entry_region: str,
    *,
    app_id: str,
    lang: str,
    timeout: float,
) -> Optional[tuple[str, Optional[str]]]:
    base = account_base_url(entry_region)
    params = {"app_id": app_id, "locale": "en" if lang == "en" else "zh"}
    response: Optional[httpx.Response] = None
    for path in ("/.well-known/kdna-service-profile", "/.well-known/aikdna-service-profile"):
        try:
            candidate = httpx.get(
                f"{base}{path}",
                params=params,
                headers={"Accept": "application/json"},
                timeout=timeout,
            )
        except httpx.HTTPError:
            return None
        if candidate.status_code == 404 and path == "/.well-known/kdna-service-profile":
            continue
        response = candidate
        break
    if response is None or response.status_code != 200:
        return None
    try:
        data = response.json()
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    raw_region = data.get("region")
    if raw_region in {"cn", "domestic"}:
        resolved = "domestic"
    elif raw_region in {"com", "overseas"}:
        resolved = "overseas"
    else:
        return None
    profile_app = data.get("appId") or data.get("app_id")
    if profile_app is not None and profile_app != app_id:
        return None
    profile_issuer = data.get("issuer")
    if profile_issuer is not None and profile_issuer != account_base_url(resolved):
        return None
    expires_raw = data.get("expiresAt")
    if expires_raw is not None:
        exp_ts = _parse_iso_utc(expires_raw)
        if exp_ts is None or exp_ts <= _now():
            return None
    raw_country = data.get("country")
    country: Optional[str] = None
    if (
        isinstance(raw_country, str)
        and len(raw_country.strip()) == 2
        and raw_country.strip().isascii()
        and raw_country.strip().isalpha()
    ):
        country = raw_country.strip().upper()
    return resolved, country


def resolve_auth_region(lang: str = "zh", *, force: bool = False) -> dict[str, Any]:
    """Resolve user auth region via ``/.well-known/kdna-service-profile`` with 5-minute cache.

    When account auth is unavailable or cloud sign-in is disabled (the local-first
    open-source default), returns a deterministic local fallback immediately with
    zero outbound network probes.
    """
    if not auth_available() or not cloud_signin_enabled():
        return {
            "region": _fallback_region_from_local_signals(),
            "source": "fallback",
            "country": None,
        }
    global _region_cache
    eff_app_id = native_app_id()
    bases = (account_base_url("overseas"), account_base_url("domestic"), eff_app_id)
    now = _now()
    if not force:
        with _region_cache_lock:
            cached = _region_cache
            if (
                cached is not None
                and cached.get("bases") == bases
                and now - float(cached.get("cached_at", 0)) < _REGION_CACHE_TTL
            ):
                return {
                    "region": cached["region"],
                    "source": "cache",
                    "country": cached.get("country"),
                }

    # Probe international discovery first with a short timeout, then fall back to mainland origin.
    probed = _probe_service_profile("overseas", app_id=eff_app_id, lang=lang, timeout=2.5)
    if probed is None:
        probed = _probe_service_profile("domestic", app_id=eff_app_id, lang="zh", timeout=1.5)
    if probed is not None:
        resolved_region, country = probed
        with _region_cache_lock:
            _region_cache = {
                "region": resolved_region,
                "country": country,
                "cached_at": _now(),
                "bases": bases,
            }
        return {"region": resolved_region, "source": "ip", "country": country}

    return {
        "region": _fallback_region_from_local_signals(),
        "source": "fallback",
        "country": None,
    }


def _complete_native_auth_response(
    region: str,
    base: str,
    app_id: str,
    body: dict[str, Any],
    *,
    email_hint: str = "",
) -> dict[str, Any]:
    """Verify receipt/identity from a native auth response and persist local activation."""
    raw_activation = body.get("activation_receipt")
    access_token = body.get("access_token") if isinstance(body.get("access_token"), str) else ""
    refresh_token = body.get("refresh_token") if isinstance(body.get("refresh_token"), str) else ""
    try:
        expires_in = int(body.get("expires_in") or 3600)
    except (ValueError, TypeError):
        expires_in = 3600
    if expires_in <= 0:
        expires_in = 3600

    inline_user = body.get("user") if isinstance(body.get("user"), dict) else {}
    inline_session = body.get("session") if isinstance(body.get("session"), dict) else {}
    inline_uid = inline_user.get("id") if isinstance(inline_user.get("id"), str) else ""
    inline_email = (
        inline_user.get("email")
        or inline_user.get("email_masked")
        or email_hint
        or ""
    )
    if not isinstance(inline_email, str):
        inline_email = ""

    if raw_activation is not None:
        if not isinstance(raw_activation, str) or not raw_activation.strip():
            return _native_error("activation_invalid", 502)
        try:
            verified = activation_receipt.verify_receipt(
                raw_activation,
                expected_region=region,
                expected_issuer=base,
                expected_app_id=app_id,
                expected_subject=inline_uid or None,
            )
        except ActivationReceiptError:
            return _native_error("activation_invalid", 502)

        session: dict[str, Any] = {}
        if access_token:
            session = {
                "access_token": access_token,
                "refresh_token": refresh_token,
                "expires_at": _now() + expires_in,
                "expires_in": expires_in,
                "user_id": verified.sub,
                "email": verified.email_masked or inline_email,
                "region": region,
                "account_base": base,
                "app_id": app_id,
                "account_contract": CONTRACT_PURE_KDNA,
                "last_verified_at": _now(),
            }
            if isinstance(inline_session.get("session_id"), str) and inline_session["session_id"].strip():
                session["session_id"] = inline_session["session_id"].strip()

        with _pending_lock:
            try:
                _store_activation_verified(
                    verified,
                    session=session or None,
                    interactive=True,
                    email_hint=inline_email,
                )
            except Exception:
                return _native_error("service_unavailable", 503)
            current = _status_locked()
        return {"ok": True, "status_code": 200, "status": current}

    # Transitional fallback when upstream returns tokens without activation_receipt.
    if not access_token:
        return _native_error("response_invalid", 502)
    session = {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": _now() + expires_in,
        "expires_in": expires_in,
        "user_id": inline_uid,
        "email": inline_email,
        "region": region,
        "account_base": base,
        "app_id": app_id,
        "account_contract": CONTRACT_PURE_KDNA,
        "offline_session": body.get("offline_session", "") if isinstance(body.get("offline_session"), str) else "",
    }
    if (
        inline_uid
        and inline_session.get("app_id") == app_id
        and isinstance(inline_session.get("session_id"), str)
        and inline_session["session_id"].strip()
    ):
        session["session_id"] = inline_session["session_id"].strip()
        session["last_verified_at"] = _now()
    else:
        try:
            _verify_online(session)
        except httpx.HTTPError:
            return _native_error("network_error", 503)
        except (ValueError, PermissionError, _GatewayDiagnosticError):
            return _native_error("response_invalid", 502)

    with _pending_lock:
        try:
            _store_verified(session, interactive=True)
        except Exception:
            return _native_error("service_unavailable", 503)
        current = _status_locked()
    return {"ok": True, "status_code": 200, "status": current}


def password_login(
    region: str,
    identifier: str,
    password: str,
    *,
    lang: str = "zh",
) -> dict[str, Any]:
    """Direct in-app email/phone + password sign-in (aligned with Reader ``password_login``)."""
    if region not in {"domestic", "overseas"}:
        return _native_error("invalid_region", 400)
    normalized_id, id_err = _normalize_login_identifier(region, identifier)
    if id_err or not normalized_id:
        return _native_error(id_err or "identifier_invalid", 400)
    if not _valid_login_password(password):
        return _native_error("invalid_credentials", 401)
    try:
        app_id = native_app_id()
        base = account_base_url(region)
    except ValueError:
        return _native_error("app_unavailable", 400)

    payload: dict[str, Any] = {
        "app_id": app_id,
        "email": normalized_id,
        "password": password,
        "did_hash": activation_receipt.read_or_create_did_hash(),
    }
    try:
        resp = httpx.post(
            f"{base}/api/v1/auth/login",
            json=payload,
            headers=_native_headers(app_id),
            timeout=_TIMEOUT,
        )
    except httpx.HTTPError:
        return _native_error("network_error", 503)
    if resp.status_code != 200:
        return _extract_native_upstream_error("login", resp)
    try:
        body = resp.json()
    except (ValueError, TypeError):
        return _native_error("response_invalid", 502)
    if not isinstance(body, dict):
        return _native_error("response_invalid", 502)
    email_hint = normalized_id if "@" in normalized_id else ""
    return _complete_native_auth_response(region, base, app_id, body, email_hint=email_hint)


def register_precheck(
    region: str,
    email: str,
    password: str,
    *,
    marketing_opt_in: bool = False,
) -> dict[str, Any]:
    """Domestic Step 1 precheck for email & password before sending SMS OTP."""
    if region != "domestic":
        return _native_error("invalid_region", 400)
    if not _valid_email(email):
        return _native_error("invalid_email", 400)
    if not _valid_register_password(password):
        return _native_error("invalid_password", 400)
    try:
        app_id = native_app_id()
        base = account_base_url(region)
    except ValueError:
        return _native_error("app_unavailable", 400)
    _ = bool(marketing_opt_in)
    try:
        resp = httpx.post(
            f"{base}/api/v1/auth/register/precheck",
            json={"app_id": app_id, "email": email.strip(), "password": password},
            headers=_native_headers(app_id),
            timeout=_TIMEOUT,
        )
    except httpx.HTTPError:
        return _native_error("network_error", 503)
    if resp.status_code != 200:
        return _extract_native_upstream_error("register_precheck", resp)
    try:
        body = resp.json()
    except (ValueError, TypeError):
        return _native_error("response_invalid", 502)
    if not isinstance(body, dict) or body.get("ok") is False:
        return _native_error("request_rejected", 400)
    return {"ok": True, "status_code": 200}


def register_phone_otp_send(
    region: str,
    email: str,
    phone: str,
    *,
    lang: str = "zh",
) -> dict[str, Any]:
    """Domestic Step 2: send 6-digit SMS registration OTP to a +86 phone number."""
    if region != "domestic":
        return _native_error("invalid_region", 400)
    if not _valid_email(email):
        return _native_error("invalid_email", 400)
    phone_norm = _normalize_cn_phone(phone)
    if not phone_norm:
        return _native_error("invalid_phone", 400)
    try:
        app_id = native_app_id()
        base = account_base_url(region)
    except ValueError:
        return _native_error("app_unavailable", 400)
    locale = "en" if lang == "en" else "zh-CN"
    try:
        resp = httpx.post(
            f"{base}/api/v1/auth/register/phone-otp/send",
            json={
                "app_id": app_id,
                "email": email.strip(),
                "phone": phone_norm,
                "locale": locale,
            },
            headers=_native_headers(app_id),
            timeout=_TIMEOUT,
        )
    except httpx.HTTPError:
        return _native_error("network_error", 503)
    if resp.status_code != 200:
        return _extract_native_upstream_error("register_phone_otp_send", resp)
    try:
        body = resp.json()
    except (ValueError, TypeError):
        return _native_error("response_invalid", 502)
    if not isinstance(body, dict) or body.get("ok") is False:
        return _native_error("request_rejected", 400)
    raw_cd = body.get("cooldown_seconds")
    cooldown = min(600, raw_cd) if type(raw_cd) is int and raw_cd > 0 else 60
    out: dict[str, Any] = {"ok": True, "status_code": 200, "cooldown_seconds": cooldown}
    masked = body.get("phone_masked")
    if isinstance(masked, str) and masked and len(masked) <= 64:
        out["phone_masked"] = masked
    return out


def register_email_otp_send(
    region: str,
    email: str,
    password: str,
    *,
    marketing_opt_in: bool = False,
    lang: str = "zh",
) -> dict[str, Any]:
    """Overseas Step 1: send 6-digit email registration OTP."""
    if region != "overseas":
        return _native_error("invalid_region", 400)
    if not _valid_email(email):
        return _native_error("invalid_email", 400)
    if not _valid_register_password(password):
        return _native_error("invalid_password", 400)
    try:
        app_id = native_app_id()
        base = account_base_url(region)
    except ValueError:
        return _native_error("app_unavailable", 400)
    locale = "zh" if lang == "zh" else "en"
    try:
        resp = httpx.post(
            f"{base}/api/v1/auth/register/email-otp/send",
            json={
                "app_id": app_id,
                "email": email.strip(),
                "password": password,
                "product_updates_opt_in": bool(marketing_opt_in),
                "locale": locale,
            },
            headers=_native_headers(app_id),
            timeout=_TIMEOUT,
        )
    except httpx.HTTPError:
        return _native_error("network_error", 503)
    if resp.status_code != 200:
        return _extract_native_upstream_error("register_email_otp_send", resp)
    try:
        body = resp.json()
    except (ValueError, TypeError):
        return _native_error("response_invalid", 502)
    if not isinstance(body, dict) or body.get("ok") is False:
        return _native_error("request_rejected", 400)
    raw_cd = body.get("cooldown_seconds")
    cooldown = min(600, raw_cd) if type(raw_cd) is int and raw_cd > 0 else 45
    out: dict[str, Any] = {"ok": True, "status_code": 200, "cooldown_seconds": cooldown}
    masked = body.get("email_masked")
    if isinstance(masked, str) and masked and len(masked) <= 320:
        out["email_masked"] = masked
    return out


def register_complete(
    region: str,
    email: str,
    password: str,
    code: str,
    *,
    phone: str | None = None,
    marketing_opt_in: bool = False,
    lang: str = "zh",
) -> dict[str, Any]:
    """Complete domestic (SMS OTP) or overseas (email OTP) registration and activate locally."""
    if region not in {"domestic", "overseas"}:
        return _native_error("invalid_region", 400)
    if not _valid_email(email):
        return _native_error("invalid_email", 400)
    if not _valid_register_password(password):
        return _native_error("invalid_password", 400)
    code_norm = _valid_otp_code(code)
    if not code_norm:
        return _native_error("invalid_otp", 400)
    phone_norm: Optional[str] = None
    if region == "domestic":
        phone_norm = _normalize_cn_phone(phone)
        if not phone_norm:
            return _native_error("invalid_phone", 400)
    elif isinstance(phone, str) and phone.strip():
        phone_norm = _normalize_cn_phone(phone)

    try:
        app_id = native_app_id()
        base = account_base_url(region)
    except ValueError:
        return _native_error("app_unavailable", 400)

    locale = "zh-CN" if region == "domestic" else ("zh" if lang == "zh" else "en")
    payload: dict[str, Any] = {
        "app_id": app_id,
        "email": email.strip(),
        "password": password,
        "code": code_norm,
        "product_updates_opt_in": bool(marketing_opt_in),
        "locale": locale,
        "did_hash": activation_receipt.read_or_create_did_hash(),
    }
    if phone_norm:
        payload["phone"] = phone_norm

    try:
        resp = httpx.post(
            f"{base}/api/v1/auth/register/complete",
            json=payload,
            headers=_native_headers(app_id),
            timeout=_TIMEOUT,
        )
    except httpx.HTTPError:
        return _native_error("network_error", 503)
    if resp.status_code not in {200, 201}:
        return _extract_native_upstream_error("register_complete", resp)
    try:
        body = resp.json()
    except (ValueError, TypeError):
        return _native_error("response_invalid", 502)
    if not isinstance(body, dict):
        return _native_error("response_invalid", 502)
    return _complete_native_auth_response(region, base, app_id, body, email_hint=email.strip())


def bind_phone_send(
    phone: str,
    *,
    email: str = "",
    password: str = "",
    challenge_token: str = "",
    region: str = "domestic",
    lang: str = "zh",
) -> dict[str, Any]:
    """Send 6-digit SMS OTP for domestic legacy account phone binding (``403 phone_binding_required``)."""
    if region != "domestic":
        return _native_error("invalid_region", 400)
    phone_norm = _normalize_cn_phone(phone)
    if not phone_norm:
        return _native_error("invalid_phone", 400)
    has_challenge = _valid_text_token(challenge_token, 1024)
    if not has_challenge:
        if not _valid_email(email):
            return _native_error("invalid_email", 400)
        if not _valid_login_password(password):
            return _native_error("invalid_credentials", 401)
    try:
        app_id = native_app_id()
        base = account_base_url(region)
    except ValueError:
        return _native_error("app_unavailable", 400)

    payload: dict[str, Any] = {
        "app_id": app_id,
        "phone": phone_norm,
        "locale": "en" if lang == "en" else "zh-CN",
    }
    if email and _valid_email(email):
        payload["email"] = email.strip()
    if password and _valid_login_password(password):
        payload["password"] = password
    if has_challenge:
        payload["challenge_token"] = challenge_token.strip()

    try:
        resp = httpx.post(
            f"{base}/api/v1/auth/bind-phone/send",
            json=payload,
            headers=_native_headers(app_id),
            timeout=_TIMEOUT,
        )
    except httpx.HTTPError:
        return _native_error("network_error", 503)
    if resp.status_code != 200:
        return _extract_native_upstream_error("bind_phone_send", resp)
    try:
        body = resp.json()
    except (ValueError, TypeError):
        return _native_error("response_invalid", 502)
    if not isinstance(body, dict) or body.get("ok") is False:
        return _native_error("request_rejected", 400)
    raw_cd = body.get("cooldown_seconds")
    cooldown = min(600, raw_cd) if type(raw_cd) is int and raw_cd > 0 else 60
    out: dict[str, Any] = {"ok": True, "status_code": 200, "cooldown_seconds": cooldown}
    masked = body.get("phone_masked")
    if isinstance(masked, str) and masked and len(masked) <= 64:
        out["phone_masked"] = masked
    return out


def bind_phone_complete(
    phone: str,
    code: str,
    *,
    email: str = "",
    password: str = "",
    challenge_token: str = "",
    region: str = "domestic",
    lang: str = "zh",
) -> dict[str, Any]:
    """Complete domestic phone binding with SMS OTP and immediately activate locally."""
    if region != "domestic":
        return _native_error("invalid_region", 400)
    phone_norm = _normalize_cn_phone(phone)
    if not phone_norm:
        return _native_error("invalid_phone", 400)
    code_norm = _valid_otp_code(code)
    if not code_norm:
        return _native_error("invalid_otp", 400)
    has_challenge = _valid_text_token(challenge_token, 1024)
    if not has_challenge:
        if not _valid_email(email):
            return _native_error("invalid_email", 400)
        if not _valid_login_password(password):
            return _native_error("invalid_credentials", 401)
    try:
        app_id = native_app_id()
        base = account_base_url(region)
    except ValueError:
        return _native_error("app_unavailable", 400)

    payload: dict[str, Any] = {
        "app_id": app_id,
        "phone": phone_norm,
        "code": code_norm,
        "locale": "en" if lang == "en" else "zh-CN",
        "did_hash": activation_receipt.read_or_create_did_hash(),
    }
    if email and _valid_email(email):
        payload["email"] = email.strip()
    if password and _valid_login_password(password):
        payload["password"] = password
    if has_challenge:
        payload["challenge_token"] = challenge_token.strip()

    try:
        resp = httpx.post(
            f"{base}/api/v1/auth/bind-phone/complete",
            json=payload,
            headers=_native_headers(app_id),
            timeout=_TIMEOUT,
        )
    except httpx.HTTPError:
        return _native_error("network_error", 503)
    if resp.status_code not in {200, 201}:
        return _extract_native_upstream_error("bind_phone_complete", resp)
    try:
        body = resp.json()
    except (ValueError, TypeError):
        return _native_error("response_invalid", 502)
    if not isinstance(body, dict):
        return _native_error("response_invalid", 502)

    if body.get("activation_receipt") or body.get("access_token"):
        return _complete_native_auth_response(
            region,
            base,
            app_id,
            body,
            email_hint=email.strip() if email else "",
        )
    # Mirror Reader: if bind-phone/complete succeeded without inline tokens and
    # credentials are present, immediately perform password_login to activate.
    if email and password and _valid_email(email) and _valid_login_password(password):
        return password_login(region, email.strip(), password, lang=lang)
    return {"ok": True, "status_code": 200, "status": status()}

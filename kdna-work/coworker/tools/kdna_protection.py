"""F4-2a — backend lifecycle for password-protected personal judgments.

A protected judgment is a native ``.kdna`` container whose ``payload.kdnab`` is
encrypted. The public CLI read/source-open contracts reject that representation;
this module is the only Work path that creates, reads and revises it, through a
short-lived Node host that binds the fixed native core/read packages.

Security boundaries enforced here:

* the device key lives in the macOS Keychain (``keyring``); the recovery code is
  generated once and is never stored, indexed, logged or echoed by the host;
* secrets travel to the host on stdin only — never argv, environment or files;
* plaintext drafts and the intermediate normal container live in a dedicated
  ``0700`` root, are written ``0600``, and are removed on success and failure;
  a deletion failure is reported and rolls the operation back;
* the create order is key/code → Keychain → protect → install. Any failure
  rolls back the Keychain entry, unfinished files and index changes;
* the plaintext ``kdna.json`` carries only a fixed neutral title/summary and a
  neutral history; user draft titles, summaries and revision notes never enter
  it.

The host is invoked only from ``kdna_native.resolve_cli()``: no PATH/npx
fallback and no temporary CLI. A missing or mismatched toolchain fails closed
with ``KDNA_PROTECTION_TOOLCHAIN_UNAVAILABLE``.
"""

from __future__ import annotations

import base64
import copy
import functools
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from _thread import LockType
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional, Protocol

from ..secrets import state_dir
from . import kdna_native as _native
from .kdna_authoring import AuthoringError, authoring_from_draft
from .kdna_library import (
    KdnaLibrary,
    PROTECTED_IMPORT_NEUTRAL_TITLE,
    PROTECTED_NEUTRAL_SUMMARY,
    PROTECTED_NEUTRAL_TITLE,
    _native_manifest,
    _now_iso,
    _sha256,
)
from .kdna_revision import RevisionError, _merge_edits, _prepare

SERVICE = "kdna.work.protection"
NEUTRAL_TITLE = PROTECTED_NEUTRAL_TITLE
NEUTRAL_SUMMARY = PROTECTED_NEUTRAL_SUMMARY
NEUTRAL_HISTORY = "Encrypted personal judgment."
DEFAULT_KDF = "scrypt-sha256"
KDF_PROFILES = ("scrypt-sha256", "argon2id")
VISIBILITY_VALUES = ("visible", "hidden")
MAX_HOST_BYTES = 25 * 1024 * 1024
MAX_IMPORT_BYTES = 25 * 1024 * 1024
HOST_TIMEOUT = 180
MAX_PASSWORD_CHARS = 1024
MAX_LABEL_CHARS = 200
MAX_SELECTION_IDS = 256
MAX_PROTECTED_BUDGET = 1_000_000
READ_MODES = ("catalog", "whole_asset", "exact_selection", "expand")
UNLOCK_METHODS = ("device_key", "recovery_code", "password")
NEUTRAL_IMPORT_TITLE = PROTECTED_IMPORT_NEUTRAL_TITLE
PROTECTED_REPRESENTATION = "kdna.protected.logical-payload/0.1.0-candidate"
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_ASSET_ID_RE = re.compile(
    r"^asset:work:[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)


class ProtectionError(Exception):
    """Structured protection failure returned to callers."""

    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra

    def as_dict(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "error": self.message, **self.extra}


def _error(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return ProtectionError(code, message, **extra).as_dict()


class KeyStore(Protocol):
    """The minimal key-material port (Keychain in production, memory in tests)."""

    def get(self, service: str, account: str) -> Optional[str]: ...

    def set(self, service: str, account: str, value: str) -> None: ...

    def delete(self, service: str, account: str) -> None: ...


logger = logging.getLogger("coworker.kdna_protection")

ENV_KEYRING_TIMEOUT = "KDNA_PROTECTION_KEYRING_TIMEOUT"
_KEYRING_TIMEOUT_DEFAULT = 5.0
_keyring_mutation_lock = threading.Lock()


class KeyringTimeoutError(TimeoutError):
    """Raised when an OS keyring operation exceeds its hard deadline."""


class KeyringBusyError(RuntimeError):
    """Raised while a previous native request is still in progress."""


def keyring_timeout(override: Optional[float] = None, *, default: float = _KEYRING_TIMEOUT_DEFAULT) -> float:
    """Seconds one OS-keychain call may take before aborting (prevents headless hangs)."""
    if override is not None and override > 0:
        return float(override)
    raw = os.environ.get(ENV_KEYRING_TIMEOUT, "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            return default
        if value > 0:
            return value
    return default


def _import_keyring():
    """Deferred keyring import: backend discovery itself can hang on headless Linux."""
    import keyring

    return keyring


def _bounded_keyring_call(
    call,
    *,
    label: str,
    mutation: bool = False,
    timeout: Optional[float] = None,
    request_lock: Optional[LockType] = None,
):
    """Run one keyring call under a hard deadline on a daemon thread; abandon on timeout."""
    limit = keyring_timeout(timeout)
    deadline = time.monotonic() + limit
    box: list[tuple[str, Any, float]] = []

    def run() -> None:
        try:
            if mutation:
                wait = max(0.0, deadline - time.monotonic())
                if not _keyring_mutation_lock.acquire(timeout=wait):
                    raise KeyringTimeoutError(
                        f"keyring {label} timed out waiting for mutation lock"
                    )
                try:
                    if time.monotonic() >= deadline:
                        raise KeyringTimeoutError(
                            f"keyring {label} deadline expired before execution"
                        )
                    value = call()
                finally:
                    _keyring_mutation_lock.release()
            else:
                value = call()
            box.append(("ok", value, time.monotonic()))
        except BaseException as exc:  # noqa: BLE001 — re-raised on caller thread
            box.append(("error", (exc, exc.__traceback__), time.monotonic()))
        finally:
            if request_lock is not None:
                request_lock.release()

    worker = threading.Thread(target=run, name=f"kdna-keyring-{label}", daemon=True)
    if request_lock is not None and not request_lock.acquire(blocking=False):
        raise KeyringBusyError("a keyring request is already in progress")
    try:
        worker.start()
    except RuntimeError:
        if request_lock is not None:
            request_lock.release()
        raise
    worker.join(limit)
    if worker.is_alive() or (box and box[0][2] > deadline):
        logger.warning(
            "kdna-protection keyring %s did not answer within %.1fs (%s) — failing bounded",
            label,
            limit,
            ENV_KEYRING_TIMEOUT,
        )
        raise KeyringTimeoutError(
            f"keyring {label} did not answer within {limit:g}s"
        )
    if not box:
        raise KeyringTimeoutError(f"keyring {label} exited without result")
    state, payload, _completed_at = box[0]
    if state == "error":
        exc, tb = payload
        raise exc.with_traceback(tb)
    return payload


class KeyringKeyStore:
    """OS Keychain through ``keyring>=25`` with bounded timeout & mutation serialization."""

    def __init__(
        self,
        *,
        timeout: Optional[float] = None,
        keyring_module: Any = None,
        single_request: bool = False,
    ) -> None:
        self._timeout = timeout
        self._keyring = keyring_module
        self._request_lock = threading.Lock() if single_request else None

    def _resolve_keyring(self):
        if self._keyring is not None:
            return self._keyring
        return _import_keyring()

    def get(self, service: str, account: str) -> Optional[str]:
        def _op() -> Optional[str]:
            kr = self._resolve_keyring()
            return kr.get_password(service, account)

        return _bounded_keyring_call(
            _op, label="get", timeout=self._timeout, request_lock=self._request_lock
        )

    def set(self, service: str, account: str, value: str) -> None:
        def _op() -> None:
            kr = self._resolve_keyring()
            kr.set_password(service, account, value)

        _bounded_keyring_call(
            _op, label="set", mutation=True, timeout=self._timeout,
            request_lock=self._request_lock,
        )

    def delete(self, service: str, account: str) -> None:
        def _op() -> None:
            kr = self._resolve_keyring()
            try:
                kr.delete_password(service, account)
            except Exception as exc:  # keyring raises a provider-specific not-found error
                if exc.__class__.__name__ not in ("PasswordDeleteError", "KeyringError"):
                    raise
                if kr.get_password(service, account) is not None:
                    raise

        _bounded_keyring_call(
            _op, label="delete", mutation=True, timeout=self._timeout,
            request_lock=self._request_lock,
        )


class InMemoryKeyStore:
    """Test-only key store; never selected by the server."""

    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}

    def get(self, service: str, account: str) -> Optional[str]:
        return self.values.get((service, account))

    def set(self, service: str, account: str, value: str) -> None:
        self.values[(service, account)] = value

    def delete(self, service: str, account: str) -> None:
        self.values.pop((service, account), None)


def _default_key_store() -> KeyStore:
    return KeyringKeyStore()


def _token(bytes_count: int = 32) -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(bytes_count)).rstrip(b"=").decode("ascii")


def _recovery_code() -> str:
    """A 32-byte recovery secret as grouped base32 (RFC 4648 alphabet, no padding)."""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    raw = secrets.token_bytes(32)
    bits = "".join(f"{byte:08b}" for byte in raw)
    chars = [alphabet[int(bits[i:i + 5].ljust(5, "0"), 2)] for i in range(0, len(bits), 5)]
    return "-".join("".join(chars[i:i + 4]) for i in range(0, len(chars), 4))


def _account(asset_id: str, version: str, slot_index: int) -> str:
    return f"{asset_id}@{version}:slot{slot_index}"


def _key_ref(asset_id: str, version: str, slot_index: int) -> dict[str, Any]:
    return {
        "service": SERVICE,
        "account": _account(asset_id, version, slot_index),
        "slot_index": slot_index,
    }


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _input_error(code: str, message: str, field: str) -> dict[str, Any]:
    return _error(code, message, field=field, input_error=True)


def _validate_asset_id(value: Any, *, generate: bool) -> tuple[Optional[str], Optional[dict[str, Any]]]:
    if value is None:
        if generate:
            return f"asset:work:{uuid.uuid4()}", None
        return None, _input_error(
            "KDNA_PROTECTION_ASSET_ID_INVALID", "asset_id is required", "asset_id"
        )
    if not isinstance(value, str) or not value:
        return None, _input_error(
            "KDNA_PROTECTION_ASSET_ID_INVALID", "asset_id must be a string", "asset_id"
        )
    if not _ASSET_ID_RE.fullmatch(value):
        return None, _input_error(
            "KDNA_PROTECTION_ASSET_ID_INVALID",
            "asset_id must be a canonical asset:work:<uuid4>",
            "asset_id",
        )
    return value, None


def _validate_bool(
    value: Any, field: str, *, default: bool = False, allow_none: bool = False
) -> tuple[Optional[bool], Optional[dict[str, Any]]]:
    if value is None:
        if allow_none:
            return None, None
        return default, None
    if type(value) is not bool:
        return None, _input_error(
            "KDNA_PROTECTION_BOOLEAN_INVALID", f"{field} must be a boolean", field
        )
    return value, None


def _validate_int(
    value: Any,
    field: str,
    *,
    minimum: int,
    maximum: int,
    code: str = "KDNA_PROTECTION_NUMBER_INVALID",
) -> tuple[Optional[int], Optional[dict[str, Any]]]:
    if type(value) is not int or value < minimum or value > maximum:
        return None, _input_error(
            code,
            f"{field} must be an integer between {minimum} and {maximum}",
            field,
        )
    return value, None


def _validate_slot_index(
    value: Any, *, slots: Optional[list[dict[str, Any]]] = None
) -> tuple[Optional[int], Optional[dict[str, Any]]]:
    if value is None:
        return None, None
    if type(value) is not int or value < 0 or value > 15:
        return None, _input_error(
            "KDNA_PROTECTION_SLOT_INDEX_INVALID",
            "slot_index must be an integer between 0 and 15",
            "slot_index",
        )
    if slots is not None and value >= len(slots):
        return None, _input_error(
            "KDNA_PROTECTION_SLOT_INDEX_INVALID",
            "slot_index does not identify an inspected slot",
            "slot_index",
        )
    return value, None


def _validate_mode(value: Any) -> tuple[Optional[str], Optional[dict[str, Any]]]:
    if value not in READ_MODES:
        return None, _input_error(
            "KDNA_PROTECTION_MODE_INVALID",
            "mode must be catalog, whole_asset, exact_selection or expand",
            "mode",
        )
    return value, None


def _validate_selection(
    mode: str, value: Any
) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    if mode == "expand":
        if value is None:
            return None, None
        return _validate_selection("exact_selection", value)
    if mode != "exact_selection":
        if value is not None:
            return None, _input_error(
                "KDNA_PROTECTION_SELECTION_INVALID",
                "selection is only valid for exact_selection",
                "selection",
            )
        return None, None
    if not isinstance(value, dict) or set(value) != {
        "asset_id", "asset_version", "judgment_ids"
    }:
        return None, _input_error(
            "KDNA_PROTECTION_SELECTION_INVALID",
            "selection must contain exactly asset_id, asset_version and judgment_ids",
            "selection",
        )
    asset_id, asset_version, ids = (
        value.get("asset_id"), value.get("asset_version"), value.get("judgment_ids")
    )
    if not isinstance(asset_id, str) or not asset_id:
        return None, _input_error(
            "KDNA_PROTECTION_SELECTION_INVALID", "selection.asset_id is required", "selection.asset_id"
        )
    if not isinstance(asset_version, str) or not asset_version:
        return None, _input_error(
            "KDNA_PROTECTION_SELECTION_INVALID",
            "selection.asset_version is required",
            "selection.asset_version",
        )
    if (
        not isinstance(ids, list) or not ids or len(ids) > MAX_SELECTION_IDS
        or any(not isinstance(item, str) or not item for item in ids)
        or len(set(ids)) != len(ids)
    ):
        return None, _input_error(
            "KDNA_PROTECTION_SELECTION_INVALID",
            f"selection.judgment_ids must be a non-empty unique string list of at most {MAX_SELECTION_IDS}",
            "selection.judgment_ids",
        )
    return {
        "asset_id": asset_id,
        "asset_version": asset_version,
        "judgment_ids": list(ids),
    }, None


def _validate_expand_handle(
    mode: str,
    value: Any,
    selection: Optional[dict[str, Any]] = None,
) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    if mode != "expand":
        if value is not None:
            return None, _input_error(
                "KDNA_PROTECTION_HANDLE_INVALID",
                "handle is only valid for expand",
                "handle",
            )
        return None, None
    if not isinstance(value, dict):
        return None, _input_error(
            "KDNA_PROTECTION_HANDLE_INVALID",
            "handle must be an object for expand",
            "handle",
        )
    target = value.get("target")
    if (
        not isinstance(target, dict)
        or not isinstance(target.get("kind"), str)
        or not target.get("kind")
        or not isinstance(target.get("id"), str)
        or not target.get("id")
    ):
        return None, _input_error(
            "KDNA_PROTECTION_HANDLE_INVALID",
            "handle.target must contain non-empty kind and id strings",
            "handle.target",
        )
    anchor = value.get("anchor")
    anchor_kind = "asset"
    anchor_selection: Optional[dict[str, Any]] = None
    if anchor is not None:
        if not isinstance(anchor, dict) or anchor.get("kind") not in ("asset", "selection_set"):
            return None, _input_error(
                "KDNA_PROTECTION_HANDLE_INVALID",
                "handle.anchor.kind must be asset or selection_set",
                "handle.anchor",
            )
        anchor_kind = anchor["kind"]
        if anchor_kind == "selection_set":
            validated_anchor_sel, failure = _validate_selection(
                "exact_selection", anchor.get("selection")
            )
            if failure:
                return None, _input_error(
                    "KDNA_PROTECTION_HANDLE_INVALID",
                    "handle.anchor.selection is invalid",
                    "handle.anchor.selection",
                )
            anchor_selection = validated_anchor_sel
    if selection is not None:
        if anchor_kind != "selection_set" or selection != anchor_selection:
            return None, _input_error(
                "KDNA_PROTECTION_SELECTION_INVALID",
                "selection does not match handle.anchor.selection",
                "selection",
            )
    scope = value.get("scope")
    if scope is not None and (
        not isinstance(scope, list)
        or any(not isinstance(item, str) or not item for item in scope)
    ):
        return None, _input_error(
            "KDNA_PROTECTION_HANDLE_INVALID",
            "handle.scope must be a list of non-empty strings",
            "handle.scope",
        )
    sanitized: dict[str, Any] = {
        "target": {"kind": target["kind"], "id": target["id"]},
        "anchor": (
            {"kind": "selection_set", "selection": anchor_selection}
            if anchor_kind == "selection_set"
            else {"kind": "asset"}
        ),
    }
    for key in ("asset_id", "asset_version", "A", "C"):
        field_val = value.get(key)
        if not isinstance(field_val, str) or not field_val:
            return None, _input_error(
                "KDNA_PROTECTION_HANDLE_INVALID",
                f"handle.{key} must be a non-empty string",
                f"handle.{key}",
            )
        sanitized[key] = field_val
    handle_id = value.get("handle_id")
    if handle_id is not None:
        if not isinstance(handle_id, str) or not handle_id:
            return None, _input_error(
                "KDNA_PROTECTION_HANDLE_INVALID",
                "handle.handle_id must be a non-empty string",
                "handle.handle_id",
            )
        sanitized["handle_id"] = handle_id
    if scope is not None:
        sanitized["scope"] = list(scope)
    if "expires_at" in value and value["expires_at"] is not None:
        exp = value["expires_at"]
        if isinstance(exp, bool) or not isinstance(exp, (int, float)):
            return None, _input_error(
                "KDNA_PROTECTION_HANDLE_INVALID",
                "handle.expires_at must be a number",
                "handle.expires_at",
            )
        sanitized["expires_at"] = exp
    return sanitized, None


def _validate_import_path(value: Any) -> tuple[Optional[Path], Optional[dict[str, Any]]]:
    if not isinstance(value, str) or not value or "\x00" in value:
        return None, _input_error(
            "KDNA_PROTECTION_PATH_INVALID", "path must be a local .kdna file", "path"
        )
    try:
        path = Path(value).expanduser()
        if not path.is_absolute() or path.suffix != ".kdna":
            raise ValueError
        if path.is_symlink():
            raise ValueError
        stat = path.stat()
    except (OSError, ValueError):
        return None, _input_error(
            "KDNA_PROTECTION_PATH_INVALID", "path must be a local .kdna file", "path"
        )
    if not path.is_file() or stat.st_size < 1 or stat.st_size > MAX_IMPORT_BYTES:
        return None, _input_error(
            "KDNA_PROTECTION_PATH_INVALID",
            "path must be a regular .kdna file within the size limit",
            "path",
        )
    return path.resolve(), None


def _neutral_draft(draft: dict[str, Any], *, asset_id: str) -> dict[str, Any]:
    """Draft copy whose plaintext-visible metadata is fixed and non-identifying."""
    value = copy.deepcopy(draft)
    value["id"] = asset_id.rsplit(":", 1)[-1] or f"personal-{uuid.uuid4()}"
    value["title"] = NEUTRAL_TITLE
    value["summary"] = NEUTRAL_SUMMARY
    value["example"] = False
    return value


def _neutralize_manifest(manifest: dict[str, Any]) -> None:
    manifest["title"] = NEUTRAL_TITLE
    manifest["summary"] = NEUTRAL_SUMMARY
    history = manifest.get("history")
    if not isinstance(history, dict):
        history = {"coverage": "complete", "entries": []}
        manifest["history"] = history
    history["statement"] = NEUTRAL_HISTORY
    history["entries"] = []
    manifest.pop("creator", None)


def _neutral_revision_draft(draft: dict[str, Any], base_manifest: dict[str, Any]) -> dict[str, Any]:
    """Revision metadata cannot overwrite the protected plaintext narrative."""
    value = copy.deepcopy(draft)
    value["id"] = "personal-revision"
    value["title"] = _text(base_manifest.get("title")) or NEUTRAL_TITLE
    value["summary"] = ""
    value["example"] = False
    return value


def _read_bytes(path: Path) -> bytes:
    with path.open("rb") as handle:
        return handle.read()


def _write_private(path: Path, data: bytes | str) -> None:
    payload = data.encode("utf-8") if isinstance(data, str) else data
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags, 0o600)
    try:
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            view = view[written:]
    finally:
        os.close(fd)
    os.chmod(path, 0o600)


def _unlink_quiet(path: Path) -> bool:
    return _secure_wipe_and_unlink(path)


def _secure_wipe_and_unlink(path: Path) -> bool:
    """Overwrite a regular file with zero bytes and flush before unlinking."""
    try:
        if path.is_symlink():
            path.unlink()
            return True
        if not path.exists():
            return True
        if path.is_file():
            try:
                size = path.stat().st_size
                if size > 0:
                    chunk = b"\x00" * min(size, 65536)
                    with path.open("r+b", buffering=0) as handle:
                        remaining = size
                        while remaining > 0:
                            written = handle.write(chunk if remaining >= len(chunk) else b"\x00" * remaining)
                            remaining -= written
                        handle.flush()
                        os.fsync(handle.fileno())
            except OSError:
                # Best-effort wipe; still attempt deletion and report failure if unlink fails.
                pass
        path.unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return not path.exists()


def _remove_tree(path: Path) -> list[str]:
    """Remove a temp directory without following symlinks. Returns failure names."""
    failures: list[str] = []
    if not path.exists() and not path.is_symlink():
        return failures
    try:
        entries = list(os.scandir(path))
    except OSError:
        if path.is_symlink() or path.is_file():
            return [] if _secure_wipe_and_unlink(path) else [path.name]
        return [path.name]
    for entry in entries:
        try:
            entry_path = Path(entry.path)
            if entry.is_symlink():
                entry_path.unlink()
            elif entry.is_file(follow_symlinks=False):
                if not _secure_wipe_and_unlink(entry_path):
                    failures.append(entry.name)
            elif entry.is_dir(follow_symlinks=False):
                failures.extend(_remove_tree(entry_path))
            else:
                entry_path.unlink()
        except OSError:
            failures.append(entry.name)
    if not failures:
        try:
            path.rmdir()
        except OSError:
            failures.append(path.name)
    return failures


def _host_error(result: dict[str, Any]) -> dict[str, Any]:
    diagnostic = result.get("diagnostic") if isinstance(result.get("diagnostic"), dict) else None
    code = diagnostic.get("code") if diagnostic else None
    stage = diagnostic.get("stage") if diagnostic else result.get("stage")
    if code == "PROTECTION_AUTHENTICATION_FAILED":
        return _error(
            "KDNA_PROTECTION_AUTHENTICATION_FAILED",
            "the supplied key or recovery code does not open this judgment",
            stage=stage,
            diagnostic=code,
        )
    if code == "PROTECTION_CREDENTIAL_REQUIRED":
        return _error(
            "KDNA_PROTECTION_CREDENTIAL_REQUIRED",
            "a key or recovery code is required",
            stage=stage,
            diagnostic=code,
        )
    if code == "SOURCE_EXPECTED_ASSET_MISMATCH":
        return _error(
            "KDNA_PROTECTION_ASSET_CHANGED",
            "the protected file changed before it could be opened",
            stage=stage,
            diagnostic=code,
        )
    return _error(
        result.get("code") or "KDNA_PROTECTION_HOST_FAILED",
        "the protected judgment operation did not complete",
        stage=stage,
        diagnostic=code,
    )


def _read_projection(
    read: dict[str, Any], *, source: str, slot_index: int
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Project one host read into install coordinates and compact evidence."""
    call = read.get("result") if isinstance(read.get("result"), dict) else {}
    envelope = call.get("envelope") if isinstance(call.get("envelope"), dict) else {}
    admission = read.get("admission") if isinstance(read.get("admission"), dict) else {}
    observation = admission.get("observation") if isinstance(admission.get("observation"), dict) else {}
    digests = envelope.get("digests") if isinstance(envelope.get("digests"), dict) else {}
    receipt = envelope.get("receipt") if isinstance(envelope.get("receipt"), dict) else {}
    plaintext_digest = (
        observation.get("authenticated_plaintext_digest")
        or (admission.get("receipt") or {}).get("plaintext_digest")
    )
    last_read = {
        "snapshot_id": envelope.get("snapshot_id"),
        "receipt": receipt,
        "receipt_id": receipt.get("receipt_id"),
        "protection_receipt": admission.get("receipt"),
        "A": (digests.get("A") or {}).get("observed"),
        "C": (digests.get("C") or {}).get("observed"),
        "E": (digests.get("E") or {}).get("observed"),
        "plaintext_digest": plaintext_digest,
        "slot_index": slot_index,
        "at": _now_iso(),
        "source": source,
    }
    projection = {
        "status": envelope.get("status"),
        "channel": "protected",
        "snapshot_id": envelope.get("snapshot_id"),
        "tuple": envelope.get("tuple"),
        "budget": envelope.get("budget"),
        "diagnostics": envelope.get("diagnostics") or [],
        "envelope": envelope,
        "receipt": receipt,
        "digests": digests,
        "observation": observation,
        "plaintext_digest": plaintext_digest,
        "slot_index": slot_index,
        "source": source,
    }
    return projection, last_read


def _inspect_evidence(inspect: dict[str, Any], *, source: str) -> dict[str, Any]:
    digests = inspect.get("digests") if isinstance(inspect.get("digests"), dict) else {}
    slots = []
    for index, row in enumerate(inspect.get("slots") or []):
        if isinstance(row, dict):
            slots.append({
                "index": row.get("index", index),
                "slot": row.get("slot"),
                "kdf_profile": row.get("kdf_profile"),
            })
    def value(name: str):
        item = digests.get(name)
        return item.get("observed") if isinstance(item, dict) else item

    return {
        "A": value("A"),
        "C": value("C"),
        "E": value("E"),
        "slots": slots,
        "at": _now_iso(),
        "source": source,
    }


def _producer_evidence(revised: dict[str, Any]) -> dict[str, Any]:
    evidence = revised.get("evidence") if isinstance(revised.get("evidence"), dict) else {}
    output = evidence.get("output") if isinstance(evidence.get("output"), dict) else {}
    return {
        "A": output.get("A"),
        "C": output.get("C"),
        "E": output.get("E"),
        "source_A": evidence.get("source_A"),
        "plaintext_digest": evidence.get("payload_digest"),
        "at": _now_iso(),
        "source": "revision_produce",
    }


def _copy_private(source: Path, destination: Path) -> None:
    shutil.copyfile(source, destination)
    os.chmod(destination, 0o600)


def _next_version(value: str) -> Optional[str]:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", value or "")
    if not match:
        return None
    major, minor, patch = (int(part) for part in match.groups())
    return f"{major}.{minor}.{patch + 1}"


def _rekey_edits(
    manifest: dict[str, Any],
    payload: dict[str, Any],
    *,
    new_version: str,
    now: str,
) -> dict[str, Any]:
    """Bump one protected version without changing any judgment or draft text."""
    next_manifest = copy.deepcopy(manifest)
    next_payload = copy.deepcopy(payload)
    asset_id = _text(next_manifest.get("asset_id"))
    next_manifest["version"] = new_version
    next_manifest["judgment_version"] = new_version
    next_manifest["updated_at"] = now
    asset = next_payload.get("asset")
    if not isinstance(asset, dict):
        asset = {}
        next_payload["asset"] = asset
    asset["asset_version"] = new_version
    asset["judgment_version"] = new_version
    history = next_manifest.get("history")
    if not isinstance(history, dict):
        history = {"coverage": "complete", "statement": NEUTRAL_HISTORY, "entries": []}
        next_manifest["history"] = history
    entries = history.get("entries")
    if not isinstance(entries, list):
        entries = []
        history["entries"] = entries
    affected = _text(next_manifest.get("asset_uid")) or asset_id
    entries.append({
        "id": f"revision:{asset_id}:{new_version}",
        "version": new_version,
        "judgment_version": new_version,
        "at": now,
        "summary": "Revision",
        "affected_refs": [{"kind": "asset", "id": affected}],
        "actor_refs": [],
    })
    return {"manifest": next_manifest, "payload": next_payload}


def _serialized(method):
    """Serialize key/index/temp mutations; reads may still run concurrently."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._mutation_lock:
            return method(self, *args, **kwargs)

    return wrapper


class KdnaProtectionService:
    """Create/read/revise protected personal judgments."""

    def __init__(
        self,
        library: KdnaLibrary,
        *,
        key_store: Optional[KeyStore] = None,
        work_root: Optional[str | Path] = None,
    ) -> None:
        self.library = library
        self._key_store = key_store
        self._mutation_lock = threading.RLock()
        root = Path(work_root).expanduser() if work_root else (
            state_dir() / "kdna-protection-tmp"
        )
        self.work_root = Path(os.path.abspath(root))
        self._init_error: Optional[dict[str, Any]] = None
        try:
            self._prepare_root()
            failures = self._clean_stale()
            if failures:
                raise ProtectionError(
                    "KDNA_PROTECTION_TEMP_ROOT_UNSAFE",
                    "stale plaintext residue could not be removed at startup",
                    residue=True,
                )
        except ProtectionError as exc:
            self._init_error = exc.as_dict()
        except OSError:
            self._init_error = _error(
                "KDNA_PROTECTION_TEMP_ROOT_UNSAFE",
                "the protection temporary root is not usable",
            )

    # -- infrastructure -----------------------------------------------------

    @property
    def key_store(self) -> KeyStore:
        if self._key_store is None:
            self._key_store = _default_key_store()
        return self._key_store

    def _ready(self) -> Optional[dict[str, Any]]:
        return dict(self._init_error) if self._init_error else None

    def _toolchain_error(self) -> Optional[dict[str, Any]]:
        """Fail closed before any native step if the fixed trio is unavailable."""
        try:
            _native.resolve_cli()
        except _native.KdnaNativeError as exc:
            return _error(
                "KDNA_PROTECTION_TOOLCHAIN_UNAVAILABLE",
                "the fixed KDNA native toolchain is unavailable",
                cause=exc.code,
            )
        return None

    def _prepare_root(self) -> None:
        root = self.work_root
        if root.is_symlink():
            raise ProtectionError(
                "KDNA_PROTECTION_TEMP_ROOT_UNSAFE",
                "the protection temporary root must not be a symlink",
            )
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(root, 0o700)

    def _clean_stale(self) -> list[str]:
        failures: list[str] = []
        for entry in os.scandir(self.work_root):
            path = Path(entry.path)
            if entry.is_dir(follow_symlinks=False):
                failures.extend(_remove_tree(path))
            else:
                if not _unlink_quiet(path):
                    failures.append(entry.name)
        return failures

    def _workdir(self) -> Path:
        path = Path(tempfile.mkdtemp(prefix="op-", dir=str(self.work_root)))
        os.chmod(path, 0o700)
        return path

    def _cleanup(self, workdir: Path) -> list[str]:
        failures = _remove_tree(workdir)
        if failures:
            # One retry: a just-written file can briefly fail on some filesystems.
            failures = _remove_tree(workdir)
        return failures

    def _run_host(self, request: dict[str, Any]) -> dict[str, Any]:
        """Run the fixed host once. Secret bytes live only in the request JSON."""
        try:
            binding = _native.resolve_cli()
        except _native.KdnaNativeError as exc:
            return _error(
                "KDNA_PROTECTION_TOOLCHAIN_UNAVAILABLE",
                "the fixed KDNA native toolchain is unavailable",
                cause=exc.code,
            )
        host_path = Path(__file__).with_name("kdna_protection_host.js")
        core_dir = Path(binding["core_package"]).parent
        read_dir = Path(binding["read_package"]).parent
        binding_path = Path(binding["cli_dir"]) / "public-contract-binding.json"
        if not host_path.is_file() or not binding_path.is_file():
            return _error(
                "KDNA_PROTECTION_TOOLCHAIN_UNAVAILABLE",
                "the protection host or contract binding is missing",
            )
        command = [binding["node"], str(host_path), str(core_dir), str(read_dir), str(binding_path)]
        env = {
            key: os.environ[key]
            for key in ("HOME", "PATH", "TMPDIR", "LANG", "LC_ALL", "TZ")
            if key in os.environ
        }
        try:
            proc = subprocess.run(
                command,
                input=json.dumps(request, ensure_ascii=False),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="strict",
                timeout=HOST_TIMEOUT,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return _error(
                "KDNA_PROTECTION_HOST_TIMEOUT",
                "the protected judgment operation did not finish in time",
            )
        except (OSError, UnicodeError):
            return _error(
                "KDNA_PROTECTION_HOST_FAILED",
                "the protected judgment host could not be started",
            )
        stdout = proc.stdout or ""
        if len(stdout.encode("utf-8")) > MAX_HOST_BYTES:
            return _error(
                "KDNA_PROTECTION_HOST_FAILED",
                "the protected judgment host produced an oversized result",
            )
        try:
            value = json.loads(stdout)
        except ValueError:
            return _error(
                "KDNA_PROTECTION_HOST_FAILED",
                "the protected judgment host returned an invalid result",
            )
        if not isinstance(value, dict):
            return _error(
                "KDNA_PROTECTION_HOST_FAILED",
                "the protected judgment host returned an invalid result",
            )
        if value.get("ok") is not True:
            return _host_error(value)
        return value

    def _slot_index(self, protection: dict[str, Any], name: str) -> Optional[int]:
        if name == "recovery":
            marker = protection.get("recovery_slot_index")
            if isinstance(marker, int) and marker >= 0:
                return marker
        for position, row in enumerate(protection.get("slots") or []):
            if isinstance(row, dict) and row.get("slot") == name:
                index = row.get("index")
                return int(index) if isinstance(index, int) else position
        return None

    def _slot_name(self, protection: dict[str, Any], index: int) -> Optional[str]:
        if protection.get("recovery_slot_index") == index:
            return "recovery"
        for position, row in enumerate(protection.get("slots") or []):
            if isinstance(row, dict):
                row_index = row.get("index") if isinstance(row.get("index"), int) else position
                if row_index == index:
                    return row.get("slot")
        return None

    def _credential(
        self,
        protection: dict[str, Any],
        *,
        password: Optional[str],
        recovery_code: Optional[str],
        slot_index: Optional[int],
    ) -> tuple[Optional[str], int, bool]:
        """Resolve the credential password and its positional envelope slot.

        Slot indexes are positional, not semantic: a recovery-only revision has
        the recovery slot at index 0. The entry's descriptors are authoritative.
        """
        if recovery_code:
            if slot_index is not None:
                return recovery_code, int(slot_index), False
            index = self._slot_index(protection, "recovery")
            if index is None:
                return None, 0, True
            return recovery_code, index, False
        if password:
            if slot_index is not None:
                return password, int(slot_index), False
            index = self._slot_index(protection, "password")
            if index is None:
                index = self._slot_index(protection, "device")
            return password, index if index is not None else 0, False
        return None, 0, False

    # -- create -------------------------------------------------------------

    @_serialized
    def create_personal(
        self,
        draft: Any,
        *,
        language: Optional[str],
        asset_id: Optional[str] = None,
        choice: Optional[str] = None,
        recovery: bool = False,
        kdf_profile: str = DEFAULT_KDF,
        visibility: str = "hidden",
        label: Optional[str] = None,
        now: Optional[str] = None,
    ) -> dict[str, Any]:
        not_ready = self._ready()
        if not_ready:
            return not_ready
        toolchain = self._toolchain_error()
        if toolchain:
            return toolchain
        if not isinstance(draft, dict):
            return _input_error(
                "KDNA_PROTECTION_DRAFT_INVALID", "draft must be an object", "draft"
            )
        if kdf_profile not in KDF_PROFILES:
            return _input_error(
                "KDNA_PROTECTION_KDF_INVALID",
                "kdf_profile must be scrypt-sha256 or argon2id",
                "kdf_profile",
            )
        if visibility not in VISIBILITY_VALUES:
            return _input_error(
                "KDNA_PROTECTION_VISIBILITY_INVALID",
                "visibility must be visible or hidden",
                "visibility",
            )
        label_value = None
        if label is not None:
            if not isinstance(label, str) or len(label.strip()) > MAX_LABEL_CHARS:
                return _input_error(
                    "KDNA_PROTECTION_LABEL_INVALID",
                    f"label must be a string of at most {MAX_LABEL_CHARS} characters",
                    "label",
                )
            label_value = label.strip() or None
        recovery, failure = _validate_bool(recovery, "recovery", default=False)
        if failure:
            return failure
        resolved_asset_id, failure = _validate_asset_id(asset_id, generate=True)
        if failure:
            return failure
        neutral = _neutral_draft(draft, asset_id=resolved_asset_id)
        try:
            authored = authoring_from_draft(
                neutral,
                language=language,
                asset_id=resolved_asset_id,
                choice=choice,
                now=now,
            )
        except AuthoringError as exc:
            return exc.as_dict()
        _neutralize_manifest(authored["authored"]["manifest"])
        manifest = authored["authored"]["manifest"]
        version = _text(manifest.get("version"))
        if not version:
            return _error(
                "KDNA_PROTECTION_CREATE_FAILED",
                "the authored signal has no version",
                stage="mapping",
            )

        try:
            workdir = self._workdir()
        except OSError:
            return _error(
                "KDNA_PROTECTION_TEMP_ROOT_UNSAFE",
                "a private temporary directory could not be created",
                stage="temp",
            )
        authored_path = workdir / "authored.json"
        source_path = workdir / "source.kdna"
        protected_path = workdir / "protected.kdna"
        key_written = False
        key_ref_value: Optional[dict[str, Any]] = None
        installed: Optional[dict[str, Any]] = None
        recovery_code = _recovery_code() if recovery else None
        device_key = _token()
        slots: list[dict[str, Any]] = [
            {"slot": "device", "kdf_profile": kdf_profile, "password": device_key}
        ]
        if recovery_code:
            slots.append(
                {"slot": "recovery", "kdf_profile": kdf_profile, "password": recovery_code}
            )

        def rollback() -> list[str]:
            nonlocal installed
            failures: list[str] = []
            if installed is not None:
                removed = self.library.remove_installed(
                    installed["asset_id"], installed["version"]
                )
                if not removed.get("ok"):
                    failures.append("index")
                installed = None
            if key_written and key_ref_value:
                try:
                    self.key_store.delete(SERVICE, key_ref_value["account"])
                except Exception:
                    failures.append("keychain")
            cleanup = self._cleanup(workdir)
            if cleanup:
                failures.append("temp")
            return failures

        try:
            _write_private(
                authored_path,
                json.dumps(authored["authored"], ensure_ascii=False),
            )
            created = _native.create(str(authored_path), str(source_path))
            if created.get("ok") is not True:
                failures = rollback()
                result = _error(
                    "KDNA_PROTECTION_CREATE_FAILED",
                    "the native create step did not produce a source container",
                    stage="create",
                    status=created.get("status"),
                )
                if failures:
                    result["rollback_incomplete"] = True
                return result
            os.chmod(source_path, 0o600)
            source_manifest = _native_manifest(source_path)
            asset_uid = _text(source_manifest.get("asset_uid"))
            if not asset_uid:
                failures = rollback()
                result = _error(
                    "KDNA_PROTECTION_CREATE_FAILED",
                    "the source container has no asset_uid",
                    stage="create",
                )
                if failures:
                    result["rollback_incomplete"] = True
                return result

            key_ref_value = _key_ref(manifest["asset_id"], version, 0)
            # Never overwrite an existing key account. A stale account can mean
            # an already-installed asset whose index is temporarily unreadable,
            # or an earlier orphan from a failed create; deleting it later would
            # destroy the only device key for that asset.
            existing = self.library.entry(manifest["asset_id"], version)
            if existing.get("ok"):
                failures = rollback()
                result = _error(
                    "KDNA_PROTECTION_VERSION_EXISTS",
                    "this protected asset version already exists in the library",
                    asset_id=manifest["asset_id"],
                    version=version,
                )
                if failures:
                    result["rollback_incomplete"] = True
                return result
            try:
                existing_key = self.key_store.get(SERVICE, key_ref_value["account"])
            except Exception:
                failures = rollback()
                result = _error(
                    "KDNA_PROTECTION_KEYCHAIN_FAILED",
                    "the device-key account could not be checked in the Keychain",
                    stage="keychain",
                )
                if failures:
                    result["rollback_incomplete"] = True
                return result
            if existing_key is not None:
                failures = rollback()
                result = _error(
                    "KDNA_PROTECTION_KEY_ACCOUNT_EXISTS",
                    "a device key already exists for this asset version",
                    asset_id=manifest["asset_id"],
                    version=version,
                )
                if failures:
                    result["rollback_incomplete"] = True
                return result
            try:
                self.key_store.set(SERVICE, key_ref_value["account"], device_key)
                key_written = True
            except Exception:
                failures = rollback()
                result = _error(
                    "KDNA_PROTECTION_KEYCHAIN_FAILED",
                    "the device key could not be stored in the Keychain",
                    stage="keychain",
                )
                if failures:
                    result["rollback_incomplete"] = True
                return result

            protected = self._run_host({
                "op": "create",
                "input": str(source_path),
                "output": str(protected_path),
                "asset_uid": asset_uid,
                "slots": [
                    {"slot": row["slot"], "kdf_profile": row["kdf_profile"], "password": row["password"]}
                    for row in slots
                ],
            })
            if protected.get("ok") is not True:
                failures = rollback()
                return {**protected, "rollback_incomplete": bool(failures)} if failures else protected
            os.chmod(protected_path, 0o600)

            protected_manifest = _native_manifest(protected_path)
            violation = self._verify_manifest(
                protected_manifest,
                asset_id=manifest["asset_id"],
                version=version,
                neutral_title=NEUTRAL_TITLE,
                neutral_summary=NEUTRAL_SUMMARY,
            )
            if violation:
                rollback()
                return violation
            expected_sha = _sha256(protected_path)
            if protected.get("output_sha256") != expected_sha:
                rollback()
                return _error(
                    "KDNA_PROTECTION_CREATE_FAILED",
                    "the protected output does not match its producer evidence",
                    stage="verify",
                )

            read = self._run_host({
                "op": "read",
                "input": str(protected_path),
                "request_id": f"work-protection-install:{uuid.uuid4()}",
                "asset_id": manifest["asset_id"],
                "asset_version": version,
                "mode": "catalog",
                "budget_bytes": 1_000_000,
                "password": device_key,
                "slot_index": 0,
            })
            if read.get("ok") is not True:
                rollback()
                return read
            envelope = ((read.get("result") or {}).get("envelope")
                        if isinstance(read.get("result"), dict) else None)
            if not isinstance(envelope, dict):
                rollback()
                return _error(
                    "KDNA_PROTECTION_CREATE_FAILED",
                    "the protected install read returned no envelope",
                    stage="verify",
                )
            read_projection, last_read = _read_projection(
                read, source="install_read", slot_index=0
            )
            inspect_ev = _inspect_evidence(
                {"digests": read_projection.get("digests") or {}, "slots": slots},
                source="install_read",
            )

            # The plaintext authored JSON and normal container must be gone before
            # the protected file enters the library. A deletion failure aborts.
            plaintext_ok = _unlink_quiet(authored_path) and _unlink_quiet(source_path)
            if not plaintext_ok:
                failures = rollback()
                return _error(
                    "KDNA_PROTECTION_TEMP_CLEANUP_FAILED",
                    "plaintext temporary files could not be removed",
                    stage="cleanup",
                    residue="temp" in failures,
                    rollback_incomplete=bool(failures),
                )

            install_result = self.library.install_protected(
                str(protected_path),
                manifest=protected_manifest,
                read_result=read_projection,
                source="work-protected",
                key_ref=key_ref_value,
                slots=[
                    {
                        "index": index,
                        "slot": row["slot"],
                        "kdf_profile": row["kdf_profile"],
                    }
                    for index, row in enumerate(slots)
                ],
                visibility=visibility,
                lifecycle="user",
                label=label_value,
                protection_evidence={
                    "inspect": inspect_ev,
                    "last_read": last_read,
                },
            )
            if install_result.get("ok") is not True:
                failures = rollback()
                result = {
                    **install_result,
                    "code": install_result.get("code") or "KDNA_PROTECTION_INSTALL_FAILED",
                }
                if failures:
                    result["rollback_incomplete"] = True
                return result
            installed = install_result

            cleanup = self._cleanup(workdir)
            if cleanup:
                failures = rollback()
                return _error(
                    "KDNA_PROTECTION_TEMP_CLEANUP_FAILED",
                    "temporary protection files could not be removed",
                    stage="cleanup",
                    residue="temp" in failures,
                    rollback_incomplete=bool(failures),
                )
            result = {
                "ok": True,
                "protected": True,
                "target": "protected",
                "asset_id": manifest["asset_id"],
                "version": version,
                "entry": installed["entry"],
                "slots": [
                    {"index": index, "slot": row["slot"], "kdf_profile": row["kdf_profile"]}
                    for index, row in enumerate(slots)
                ],
                "last_read": last_read,
            }
            if recovery_code:
                result["recovery_code"] = recovery_code
            return result
        except ProtectionError as exc:
            rollback()
            return exc.as_dict()
        except Exception:
            rollback()
            return _error(
                "KDNA_PROTECTION_CREATE_FAILED",
                "the protected judgment could not be created",
                stage="internal",
            )

    # -- read ---------------------------------------------------------------

    def read_protected(
        self,
        asset_id: str,
        *,
        version: Optional[str] = None,
        mode: str = "catalog",
        selection: Optional[dict[str, Any]] = None,
        handle: Optional[dict[str, Any]] = None,
        budget: int = 1_000_000,
        password: Optional[str] = None,
        recovery_code: Optional[str] = None,
        slot_index: Optional[int] = None,
    ) -> dict[str, Any]:
        not_ready = self._ready()
        if not_ready:
            return not_ready
        if not isinstance(asset_id, str) or not asset_id:
            return _input_error(
                "KDNA_PROTECTION_ASSET_ID_INVALID", "asset_id is required", "asset_id"
            )
        if version is not None and (not isinstance(version, str) or not version):
            return _input_error(
                "KDNA_PROTECTION_VERSION_INVALID", "version must be a string", "version"
            )
        mode, failure = _validate_mode(mode)
        if failure:
            return failure
        selection, failure = _validate_selection(mode, selection)
        if failure:
            return failure
        validated_handle, failure = _validate_expand_handle(mode, handle, selection)
        if failure:
            return failure
        budget, failure = _validate_int(
            budget,
            "budget",
            minimum=1,
            maximum=MAX_PROTECTED_BUDGET,
            code="KDNA_PROTECTION_BUDGET_INVALID",
        )
        if failure:
            return failure
        if password is not None and recovery_code is not None:
            return _input_error(
                "KDNA_PROTECTION_CREDENTIAL_INVALID",
                "provide either password or recovery_code, not both",
                "credential",
            )
        for field, value in (("password", password), ("recovery_code", recovery_code)):
            if value is not None and (
                not isinstance(value, str) or not value or len(value) > MAX_PASSWORD_CHARS
            ):
                return _input_error(
                    "KDNA_PROTECTION_CREDENTIAL_INVALID",
                    f"{field} must be a non-empty string of at most {MAX_PASSWORD_CHARS} characters",
                    field,
                )
        slot_index, failure = _validate_slot_index(slot_index)
        if failure:
            return failure
        toolchain = self._toolchain_error()
        if toolchain:
            return toolchain
        entry_result = self.library.entry(asset_id, version)
        if not entry_result.get("ok"):
            return entry_result
        entry = entry_result["entry"]
        if not entry.get("protected"):
            return _error(
                "KDNA_PROTECTION_NOT_PROTECTED",
                "this judgment is not a protected judgment",
                asset_id=asset_id,
                version=entry.get("version"),
            )
        path = self._asset_path(entry)
        if path is None:
            return _error(
                "KDNA_PROTECTION_FILE_MISSING",
                "the protected file is missing from the library",
                asset_id=asset_id,
                version=entry.get("version"),
            )
        protection = entry.get("protection") or {}
        if slot_index is not None and protection.get("slots"):
            _, failure = _validate_slot_index(slot_index, slots=protection["slots"])
            if failure:
                return failure
        secret, resolved_slot, credential_error = self._credential(
            protection,
            password=password,
            recovery_code=recovery_code,
            slot_index=slot_index,
        )
        if credential_error:
            return _error(
                "KDNA_PROTECTION_AUTHENTICATION_FAILED",
                "this judgment has no recovery slot to open with a recovery code",
                stage="credential",
            )
        if secret is None:
            key_ref = protection.get("key_ref") or {}
            if not key_ref.get("account"):
                return _error(
                    "KDNA_PROTECTION_KEY_MISSING",
                    "this judgment has no device-key binding; use the recovery code",
                    asset_id=asset_id,
                    version=entry.get("version"),
                )
            try:
                secret = self.key_store.get(
                    key_ref.get("service") or SERVICE,
                    key_ref.get("account") or "",
                )
            except Exception:
                return _error(
                    "KDNA_PROTECTION_KEYCHAIN_FAILED",
                    "the device key could not be read from the Keychain",
                    stage="keychain",
                )
            if not secret:
                return _error(
                    "KDNA_PROTECTION_KEY_MISSING",
                    "the device key is not in the Keychain; use the recovery code",
                    asset_id=asset_id,
                    version=entry.get("version"),
                )
            resolved_slot = int(key_ref.get("slot_index") or 0)
        host_request: dict[str, Any] = {
            "op": "read",
            "input": str(path),
            "request_id": f"work-protection-read:{uuid.uuid4()}",
            "asset_id": entry["asset_id"],
            "asset_version": entry["version"],
            "mode": mode,
            "selection": selection,
            "budget_bytes": budget,
            "password": secret,
            "slot_index": resolved_slot,
        }
        if validated_handle is not None:
            host_request["handle"] = validated_handle
        result = self._run_host(host_request)
        if result.get("ok") is not True:
            return result
        call = result.get("result") or {}
        envelope = call.get("envelope") if isinstance(call, dict) else None
        if not isinstance(envelope, dict):
            return _error(
                "KDNA_PROTECTION_READ_FAILED",
                "the protected read returned no envelope",
                stage="read",
            )
        admission = result.get("admission") or {}
        observation = admission.get("observation") or {}
        content = envelope.get("content") if isinstance(envelope.get("content"), dict) else {}
        digests = envelope.get("digests") or {}
        plaintext_digest = (
            observation.get("authenticated_plaintext_digest")
            or (admission.get("receipt") or {}).get("plaintext_digest")
        )
        last_read = {
            "snapshot_id": envelope.get("snapshot_id"),
            "receipt_id": (envelope.get("receipt") or {}).get("receipt_id"),
            "A": (digests.get("A") or {}).get("observed"),
            "C": (digests.get("C") or {}).get("observed"),
            "E": (digests.get("E") or {}).get("observed"),
            "plaintext_digest": plaintext_digest,
            "slot_index": resolved_slot,
            "at": _now_iso(),
            "source": "protected_read",
        }
        recorded = self.library.record_protected_read(
            entry["asset_id"],
            entry["version"],
            {
                "ok": True,
                "status": envelope.get("status"),
                "channel": "protected",
                "snapshot_id": envelope.get("snapshot_id"),
                "tuple": envelope.get("tuple"),
                "budget": envelope.get("budget"),
                "diagnostics": envelope.get("diagnostics") or [],
                "envelope": envelope,
            },
            evidence=last_read,
        )
        response: dict[str, Any] = {
            "ok": True,
            "kind": "protected_read",
            "channel": "protected",
            "protected": True,
            "status": envelope.get("status"),
            "contract": envelope.get("contract"),
            "tuple": envelope.get("tuple"),
            "asset": envelope.get("asset"),
            "snapshot_id": envelope.get("snapshot_id"),
            "budget": envelope.get("budget"),
            "diagnostics": envelope.get("diagnostics") or [],
            "diagnostic_codes": [
                row.get("code") for row in (envelope.get("diagnostics") or [])
                if isinstance(row, dict) and row.get("code")
            ],
            "states": envelope.get("states"),
            "receipt": envelope.get("receipt"),
            "selection": content.get("selected"),
            "catalog": content.get("catalog"),
            "expansion_handles": content.get("expansion_handles"),
            "envelope": envelope,
            "digests": digests,
            "protected_snapshot": admission.get("snapshot_id"),
            "protected_receipt": admission.get("receipt"),
            "plaintext_digest": plaintext_digest,
            "slot_index": resolved_slot,
            "last_read": last_read,
            "read_recorded": recorded is not None,
            "entry": {
                "asset_id": entry.get("asset_id"),
                "version": entry.get("version"),
                "title": entry.get("title"),
                "file": entry.get("file"),
                "state": entry.get("state"),
                "visibility": entry.get("visibility", "visible"),
                "protected": True,
            },
        }
        if mode == "whole_asset":
            response["whole_asset"] = content
        elif mode == "expand":
            response["expanded"] = content
        return response

    @contextmanager
    def ephemeral_private_file(
        self, data: bytes | str, *, suffix: str = ".tmp"
    ) -> Iterator[Path]:
        """Write an ephemeral 0600 file inside the 0700 work root; wipe and unlink in finally."""
        not_ready = self._ready()
        if not_ready:
            raise ProtectionError(
                not_ready.get("code") or "KDNA_PROTECTION_TEMP_ROOT_UNSAFE",
                not_ready.get("error") or "the protection temporary root is not usable",
            )
        safe_suffix = re.sub(r"[^A-Za-z0-9._-]", "", suffix or ".tmp") or ".tmp"
        if not safe_suffix.startswith("."):
            safe_suffix = "." + safe_suffix
        try:
            workdir = self._workdir()
        except OSError as exc:
            raise ProtectionError(
                "KDNA_PROTECTION_TEMP_ROOT_UNSAFE",
                "a private temporary directory could not be created",
                stage="temp",
            ) from exc
        file_path = workdir / f"ephemeral{safe_suffix}"
        try:
            _write_private(file_path, data)
            yield file_path
        finally:
            wiped = _secure_wipe_and_unlink(file_path)
            cleanup_failures = self._cleanup(workdir)
            if not wiped or cleanup_failures:
                raise ProtectionError(
                    "KDNA_PROTECTION_TEMP_CLEANUP_FAILED",
                    "ephemeral protected temporary files could not be wiped and removed",
                    stage="cleanup",
                    residue=True,
                )

    def device_key_available(self, entry: dict[str, Any]) -> bool:
        """Report whether this device holds a Keychain device key without revealing it."""
        protection = entry.get("protection") if isinstance(entry, dict) else None
        if not isinstance(protection, dict):
            return False
        key_ref = protection.get("key_ref")
        if not isinstance(key_ref, dict) or not key_ref.get("account"):
            return False
        try:
            secret = self.key_store.get(
                key_ref.get("service") or SERVICE,
                key_ref.get("account") or "",
            )
            return bool(secret)
        except Exception:
            return False

    def read_protected_for_task(
        self,
        asset_id: str,
        *,
        version: str,
        judgment_ids: list[str],
        expected_asset_sha256: str,
        budget: int = MAX_PROTECTED_BUDGET,
        unlock_method: Optional[str] = None,
        password: Optional[str] = None,
        recovery_code: Optional[str] = None,
        slot_index: Optional[int] = None,
        record_read: bool = False,
    ) -> dict[str, Any]:
        """Single-task ephemeral exact_selection read with zero plaintext written to disk.

        Decryption runs purely in-memory through the pinned Node protection host
        (secrets arrive only on stdin and are zeroed in ``finally``). When
        ``record_read`` is false (the default), nothing is written to the library
        index or temporary root during the read window.
        """
        not_ready = self._ready()
        if not_ready:
            return not_ready
        if not isinstance(asset_id, str) or not asset_id.strip():
            return _input_error(
                "KDNA_PROTECTION_ASSET_ID_INVALID", "asset_id is required", "asset_id"
            )
        if not isinstance(version, str) or not version.strip():
            return _input_error(
                "KDNA_PROTECTION_VERSION_INVALID", "version is required", "version"
            )
        expected_sha = expected_asset_sha256.strip().lower() if isinstance(expected_asset_sha256, str) else ""
        if not _SHA256_RE.fullmatch(expected_sha):
            return _input_error(
                "KDNA_PROTECTION_DIGEST_INVALID",
                "expected_asset_sha256 must be a canonical sha256 digest",
                "expected_asset_sha256",
            )
        selection, failure = _validate_selection(
            "exact_selection",
            {"asset_id": asset_id, "asset_version": version, "judgment_ids": judgment_ids},
        )
        if failure:
            return failure
        budget, failure = _validate_int(
            budget,
            "budget",
            minimum=1,
            maximum=MAX_PROTECTED_BUDGET,
            code="KDNA_PROTECTION_BUDGET_INVALID",
        )
        if failure:
            return failure
        if password is not None and recovery_code is not None:
            return _input_error(
                "KDNA_PROTECTION_CREDENTIAL_INVALID",
                "provide either password or recovery_code, not both",
                "credential",
            )
        for field, value in (("password", password), ("recovery_code", recovery_code)):
            if value is not None and (
                not isinstance(value, str) or not value or len(value) > MAX_PASSWORD_CHARS
            ):
                return _input_error(
                    "KDNA_PROTECTION_CREDENTIAL_INVALID",
                    f"{field} must be a non-empty string of at most {MAX_PASSWORD_CHARS} characters",
                    field,
                )
        slot_index, failure = _validate_slot_index(slot_index)
        if failure:
            return failure
        if unlock_method is not None and unlock_method not in UNLOCK_METHODS:
            return _input_error(
                "KDNA_PROTECTION_UNLOCK_METHOD_INVALID",
                "unlock_method must be device_key, recovery_code or password",
                "unlock_method",
            )
        resolved_method = unlock_method or (
            "recovery_code" if recovery_code is not None
            else "password" if password is not None
            else "device_key"
        )
        if resolved_method == "device_key" and (password is not None or recovery_code is not None):
            return _input_error(
                "KDNA_PROTECTION_CREDENTIAL_INVALID",
                "device_key unlock does not accept password or recovery_code",
                "unlock_method",
            )
        if resolved_method == "recovery_code" and not recovery_code:
            return _input_error(
                "KDNA_PROTECTION_CREDENTIAL_REQUIRED",
                "recovery_code is required for recovery_code unlock",
                "recovery_code",
            )
        if resolved_method == "password" and not password:
            return _input_error(
                "KDNA_PROTECTION_CREDENTIAL_REQUIRED",
                "password is required for password unlock",
                "password",
            )
        toolchain = self._toolchain_error()
        if toolchain:
            return toolchain
        asset, failure = self.verify_task_asset(asset_id, version, expected_sha)
        if failure is not None:
            return failure
        assert asset is not None  # successful verification returns the checked ciphertext and metadata
        path, entry = asset
        protection = entry.get("protection") or {}
        if slot_index is not None and protection.get("slots"):
            _, failure = _validate_slot_index(slot_index, slots=protection["slots"])
            if failure:
                return failure
        secret: Optional[str] = None
        resolved_slot = 0
        try:
            if resolved_method == "device_key":
                key_ref = protection.get("key_ref") or {}
                if not key_ref.get("account"):
                    return _error(
                        "KDNA_PROTECTION_KEY_MISSING",
                        "this judgment has no device-key binding; use the recovery code",
                        asset_id=asset_id,
                        version=entry.get("version"),
                    )
                try:
                    secret = self.key_store.get(
                        key_ref.get("service") or SERVICE,
                        key_ref.get("account") or "",
                    )
                except Exception:
                    return _error(
                        "KDNA_PROTECTION_KEYCHAIN_FAILED",
                        "the device key could not be read from the Keychain",
                        stage="keychain",
                    )
                if not secret:
                    return _error(
                        "KDNA_PROTECTION_KEY_MISSING",
                        "the device key is not in the Keychain; use the recovery code",
                        asset_id=asset_id,
                        version=entry.get("version"),
                    )
                resolved_slot = (
                    int(slot_index) if slot_index is not None
                    else int(key_ref.get("slot_index") or 0)
                )
            else:
                secret, resolved_slot, credential_error = self._credential(
                    protection,
                    password=password if resolved_method == "password" else None,
                    recovery_code=recovery_code if resolved_method == "recovery_code" else None,
                    slot_index=slot_index,
                )
                if credential_error or not secret:
                    return _error(
                        "KDNA_PROTECTION_AUTHENTICATION_FAILED",
                        "the supplied credential cannot open this protected judgment",
                        stage="credential",
                    )
            result = self._run_host({
                "op": "read",
                "input": str(path),
                "request_id": f"work-protected-task:{uuid.uuid4()}",
                "asset_id": entry["asset_id"],
                "asset_version": entry["version"],
                "mode": "exact_selection",
                "selection": selection,
                "budget_bytes": budget,
                "password": secret,
                "slot_index": resolved_slot,
            })
        finally:
            secret = None
        if result.get("ok") is not True:
            return result
        call = result.get("result") or {}
        envelope = call.get("envelope") if isinstance(call, dict) else None
        if not isinstance(envelope, dict):
            return _error(
                "KDNA_PROTECTION_READ_FAILED",
                "the protected task read returned no envelope",
                stage="read",
            )
        admission = result.get("admission") or {}
        observation = admission.get("observation") or {}
        content = envelope.get("content") if isinstance(envelope.get("content"), dict) else {}
        digests = envelope.get("digests") or {}
        observed_sha = _text((digests.get("A") or {}).get("observed")).lower()
        if observed_sha != expected_sha:
            return _error(
                "KDNA_PROTECTION_ASSET_CHANGED",
                "the decrypted read digest does not match the authorized asset digest",
                stage="verify",
            )
        plaintext_digest = (
            observation.get("authenticated_plaintext_digest")
            or (admission.get("receipt") or {}).get("plaintext_digest")
        )
        body_bytes = result.get("body_bytes")
        if not isinstance(body_bytes, int) or isinstance(body_bytes, bool):
            body_bytes = len(json.dumps(content, ensure_ascii=False).encode("utf-8"))
        if record_read:
            last_read = {
                "snapshot_id": envelope.get("snapshot_id"),
                "receipt_id": (envelope.get("receipt") or {}).get("receipt_id"),
                "A": observed_sha,
                "C": (digests.get("C") or {}).get("observed"),
                "E": (digests.get("E") or {}).get("observed"),
                "plaintext_digest": plaintext_digest,
                "slot_index": resolved_slot,
                "at": _now_iso(),
                "source": "protected_task_read",
            }
            self.library.record_protected_read(
                entry["asset_id"],
                entry["version"],
                {
                    "ok": True,
                    "status": envelope.get("status"),
                    "channel": "protected",
                    "snapshot_id": envelope.get("snapshot_id"),
                    "tuple": envelope.get("tuple"),
                    "budget": envelope.get("budget"),
                    "diagnostics": envelope.get("diagnostics") or [],
                    "envelope": envelope,
                },
                evidence=last_read,
            )
        return {
            "ok": True,
            "kind": "protected_read",
            "channel": "protected",
            "protected": True,
            "status": envelope.get("status"),
            "contract": envelope.get("contract"),
            "tuple": envelope.get("tuple"),
            "asset": envelope.get("asset"),
            "snapshot_id": envelope.get("snapshot_id"),
            "budget": envelope.get("budget"),
            "diagnostics": envelope.get("diagnostics") or [],
            "diagnostic_codes": [
                row.get("code") for row in (envelope.get("diagnostics") or [])
                if isinstance(row, dict) and row.get("code")
            ],
            "states": envelope.get("states"),
            "receipt": envelope.get("receipt"),
            "selection": content.get("selected"),
            "envelope": envelope,
            "digests": digests,
            "asset_sha256": observed_sha,
            "body_bytes": body_bytes,
            "unlock_method": resolved_method,
            "slot_index": resolved_slot,
            "protected_snapshot": admission.get("snapshot_id"),
            "protected_receipt": admission.get("receipt"),
            "plaintext_digest": plaintext_digest,
        }

    # -- revise -------------------------------------------------------------

    @_serialized
    def revise_personal(
        self,
        draft: Any,
        *,
        asset_id: str,
        base_version: str,
        language: Optional[str],
        choice: Optional[str] = None,
        note: Optional[str] = None,
        password: Optional[str] = None,
        recovery_code: Optional[str] = None,
        slot_index: Optional[int] = None,
        use_device_key: Optional[bool] = None,
        now: Optional[str] = None,
    ) -> dict[str, Any]:
        not_ready = self._ready()
        if not_ready:
            return not_ready
        toolchain = self._toolchain_error()
        if toolchain:
            return toolchain
        if not isinstance(draft, dict):
            return _input_error(
                "KDNA_PROTECTION_DRAFT_INVALID", "draft must be an object", "draft"
            )
        if not isinstance(asset_id, str) or not asset_id:
            return _input_error(
                "KDNA_PROTECTION_ASSET_ID_INVALID", "asset_id is required", "asset_id"
            )
        if not isinstance(base_version, str) or not base_version:
            return _input_error(
                "KDNA_PROTECTION_VERSION_INVALID",
                "base_version is required",
                "base_version",
            )
        if password is not None and recovery_code is not None:
            return _input_error(
                "KDNA_PROTECTION_CREDENTIAL_INVALID",
                "provide either password or recovery_code, not both",
                "credential",
            )
        for field, value in (("password", password), ("recovery_code", recovery_code)):
            if value is not None and (
                not isinstance(value, str) or not value or len(value) > MAX_PASSWORD_CHARS
            ):
                return _input_error(
                    "KDNA_PROTECTION_CREDENTIAL_INVALID",
                    f"{field} must be a non-empty string of at most {MAX_PASSWORD_CHARS} characters",
                    field,
                )
        use_device_key, failure = _validate_bool(
            use_device_key, "use_device_key", allow_none=True
        )
        if failure:
            return failure
        slot_index, failure = _validate_slot_index(slot_index)
        if failure:
            return failure
        base_result = self.library.entry(asset_id, base_version)
        if not base_result.get("ok"):
            return base_result
        base = base_result["entry"]
        if not base.get("protected"):
            return _error(
                "KDNA_PROTECTION_NOT_PROTECTED",
                "this judgment is not a protected judgment",
                asset_id=asset_id,
                version=base_version,
            )
        path = self._asset_path(base)
        if path is None:
            return _error(
                "KDNA_PROTECTION_FILE_MISSING",
                "the protected file is missing from the library",
                asset_id=asset_id,
                version=base_version,
            )
        protection = base.get("protection") or {}
        if slot_index is not None and protection.get("slots"):
            _, failure = _validate_slot_index(slot_index, slots=protection["slots"])
            if failure:
                return failure
        has_recovery = bool(protection.get("has_recovery"))
        secret, resolved_slot, credential_error = self._credential(
            protection,
            password=password,
            recovery_code=recovery_code,
            slot_index=slot_index,
        )
        if credential_error:
            return _error(
                "KDNA_PROTECTION_AUTHENTICATION_FAILED",
                "this judgment has no recovery slot to open with a recovery code",
                stage="credential",
            )
        device_secret: Optional[str] = None
        key_ref = protection.get("key_ref") or {}
        # Prefer the Keychain device key when the caller is on the original
        # device, even if a recovery code was also supplied: that preserves both
        # slots. On a new device (no Keychain entry) the recovery code is used
        # and the revised version keeps only the recovery slot.
        lookup_device = use_device_key is not False and (
            secret is None or (recovery_code and not password)
        )
        if lookup_device and key_ref.get("account"):
            try:
                device_secret = self.key_store.get(
                    key_ref.get("service") or SERVICE,
                    key_ref.get("account") or "",
                )
            except Exception:
                if secret is None:
                    return _error(
                        "KDNA_PROTECTION_KEYCHAIN_FAILED",
                        "the device key could not be read from the Keychain",
                        stage="keychain",
                    )
                device_secret = None
        if secret is None:
            if not device_secret:
                return _error(
                    "KDNA_PROTECTION_KEY_MISSING",
                    "the device key is not in the Keychain; use the recovery code",
                    asset_id=asset_id,
                    version=base_version,
                )
            secret = device_secret
            resolved_slot = int(key_ref.get("slot_index") or 0)
        elif device_secret is not None and use_device_key is not False and not password:
            secret = device_secret
            resolved_slot = int(key_ref.get("slot_index") or 0)
        opened_slot = self._slot_name(protection, resolved_slot)
        if opened_slot == "device" or (opened_slot is None and not has_recovery):
            device_secret = device_secret or secret

        # A two-slot revision must preserve the recovery slot; silently dropping
        # it would destroy the only recovery route. Check before opening.
        if has_recovery and opened_slot != "recovery" and not recovery_code:
            return _error(
                "KDNA_PROTECTION_RECOVERY_CODE_REQUIRED",
                "this protected judgment has a recovery slot; enter the recovery code to revise it",
                stage="credential",
            )
        if has_recovery and opened_slot != "recovery" and recovery_code:
            # A recovery code that will be written into the new version must be
            # authenticated against the base first; otherwise a typo would
            # silently produce a version whose recovery slot is unusable.
            recovery_index = self._slot_index(protection, "recovery")
            if recovery_index is None:
                return _error(
                    "KDNA_PROTECTION_AUTHENTICATION_FAILED",
                    "this judgment has no recovery slot to verify the recovery code",
                    stage="credential",
                )
            verified = self._run_host({
                "op": "read",
                "input": str(path),
                "request_id": f"work-protection-verify:{uuid.uuid4()}",
                "asset_id": asset_id,
                "asset_version": base_version,
                "mode": "catalog",
                "budget_bytes": 1_000_000,
                "password": recovery_code,
                "slot_index": recovery_index,
            })
            if verified.get("ok") is not True:
                return verified

        opened = self._run_host({
            "op": "open",
            "input": str(path),
            "expected_a": base.get("asset_sha256") or base.get("sha256"),
            "password": secret,
            "slot_index": resolved_slot,
        })
        if opened.get("ok") is not True:
            return opened
        base_manifest = opened.get("manifest")
        base_payload = opened.get("payload")
        if not isinstance(base_manifest, dict) or not isinstance(base_payload, dict):
            return _error(
                "KDNA_PROTECTION_OPEN_FAILED",
                "the protected source did not return a manifest and payload",
                stage="open",
            )
        if _text(base_manifest.get("asset_id")) != asset_id or _text(base_manifest.get("version")) != base_version:
            return _error(
                "KDNA_PROTECTION_SOURCE_MISMATCH",
                "the opened source does not match the library entry",
                stage="open",
            )
        try:
            prepared = _prepare(
                _neutral_revision_draft(draft, base_manifest),
                asset_id=asset_id,
                base_version=base_version,
                language=language,
                choice=choice,
                now=now,
                note="Revision",
            )
            base_history_block = base_manifest.get("history")
            base_history_entries = (
                copy.deepcopy(base_history_block.get("entries"))
                if isinstance(base_history_block, dict)
                and isinstance(base_history_block.get("entries"), list)
                else []
            )
            base_history_statement = (
                _text(base_history_block.get("statement"))
                if isinstance(base_history_block, dict) else ""
            ) or NEUTRAL_HISTORY
            edits, _mapping = _merge_edits(
                {"manifest": base_manifest, "payload": base_payload},
                prepared,
                asset_id=asset_id,
                base_version=base_version,
            )
        except RevisionError as exc:
            return exc.as_dict()
        except AuthoringError as exc:
            return exc.as_dict()
        # Only the appended revision entry is sanitized; an imported asset's
        # existing history stays byte-identical to its source.
        affected_asset = _text(base_manifest.get("asset_uid")) or asset_id
        history = edits["manifest"].get("history")
        if isinstance(history, dict) and isinstance(history.get("entries"), list):
            for row in history["entries"][len(base_history_entries):]:
                if isinstance(row, dict):
                    row["summary"] = "Revision"
                    row["affected_refs"] = [{"kind": "asset", "id": affected_asset}]
                    row["actor_refs"] = []
        edits["manifest"]["title"] = base_manifest.get("title") or NEUTRAL_TITLE
        edits["manifest"]["summary"] = base_manifest.get("summary") or NEUTRAL_SUMMARY
        if prepared.get("summary"):
            # _prepare only receives an empty summary, so this is a deliberate guard.
            edits["manifest"]["summary"] = base_manifest.get("summary") or NEUTRAL_SUMMARY

        output_slots: list[dict[str, Any]] = []
        if has_recovery:
            if opened_slot == "recovery":
                output_slots = [
                    {"slot": "recovery", "kdf_profile": self._slot_kdf(protection, "recovery"), "password": secret}
                ]
            else:
                if not recovery_code:
                    return _error(
                        "KDNA_PROTECTION_RECOVERY_CODE_REQUIRED",
                        "this protected judgment has a recovery slot; enter the recovery code to revise it",
                        stage="credential",
                    )
                output_slots = [
                    {
                        "slot": "device",
                        "kdf_profile": self._slot_kdf(protection, "device"),
                        "password": device_secret or secret,
                    },
                    {
                        "slot": "recovery",
                        "kdf_profile": self._slot_kdf(protection, "recovery"),
                        "password": recovery_code,
                    },
                ]
        else:
            output_slots = [
                {
                    "slot": "device",
                    "kdf_profile": self._slot_kdf(protection, "device"),
                    "password": device_secret or secret,
                }
            ]

        new_version = _text(edits["manifest"].get("version"))
        existing = self.library.entry(asset_id, new_version)
        if existing.get("ok"):
            return _error(
                "KDNA_PROTECTION_VERSION_EXISTS",
                "this protected asset version already exists in the library",
                asset_id=asset_id,
                version=new_version,
            )
        if any(row["slot"] == "device" for row in output_slots):
            account = _account(asset_id, new_version, 0)
            try:
                existing_key = self.key_store.get(SERVICE, account)
            except Exception:
                return _error(
                    "KDNA_PROTECTION_KEYCHAIN_FAILED",
                    "the device-key account for the new version could not be checked",
                    stage="keychain",
                )
            if existing_key is not None:
                return _error(
                    "KDNA_PROTECTION_KEY_ACCOUNT_EXISTS",
                    "a device key already exists for the new version",
                    asset_id=asset_id,
                    version=new_version,
                )
        try:
            workdir = self._workdir()
        except OSError:
            return _error(
                "KDNA_PROTECTION_TEMP_ROOT_UNSAFE",
                "a private temporary directory could not be created",
                stage="temp",
            )
        output_path = workdir / "revised.kdna"
        installed: Optional[dict[str, Any]] = None
        new_key_ref: Optional[dict[str, Any]] = None

        def rollback() -> list[str]:
            nonlocal installed, new_key_ref
            failures: list[str] = []
            if installed is not None:
                removed = self.library.remove_installed(
                    installed["asset_id"], installed["version"]
                )
                if not removed.get("ok"):
                    failures.append("index")
                installed = None
            if new_key_ref is not None:
                try:
                    self.key_store.delete(SERVICE, new_key_ref["account"])
                except Exception:
                    failures.append("keychain")
                new_key_ref = None
            cleanup = self._cleanup(workdir)
            if cleanup:
                failures.append("temp")
            return failures

        try:
            revised = self._run_host({
                "op": "revise",
                "input": str(path),
                "output": str(output_path),
                "expected_a": base.get("asset_sha256") or base.get("sha256"),
                "asset_uid": _text(base_manifest.get("asset_uid")),
                "edits": edits,
                "password": secret,
                "slot_index": resolved_slot,
                "output_slots": [
                    {"slot": row["slot"], "kdf_profile": row["kdf_profile"], "password": row["password"]}
                    for row in output_slots
                ],
            })
            if revised.get("ok") is not True:
                failures = rollback()
                return {**revised, "rollback_incomplete": bool(failures)} if failures else revised
            os.chmod(output_path, 0o600)
            revised_manifest = _native_manifest(output_path)
            violation = self._verify_manifest(
                revised_manifest,
                asset_id=asset_id,
                version=new_version,
                neutral_title=base_manifest.get("title") or NEUTRAL_TITLE,
                neutral_summary=base_manifest.get("summary") or NEUTRAL_SUMMARY,
                history_statement=base_history_statement,
                base_history=base_history_entries,
            )
            if violation:
                rollback()
                return violation
            if revised.get("output_sha256") != _sha256(output_path):
                rollback()
                return _error(
                    "KDNA_PROTECTION_REVISE_FAILED",
                    "the revised output does not match its producer evidence",
                    stage="verify",
                )
            if any(row["slot"] == "device" for row in output_slots):
                new_key_ref = _key_ref(asset_id, new_version, 0)
                device_password = next(
                    row["password"] for row in output_slots if row["slot"] == "device"
                )
                try:
                    self.key_store.set(SERVICE, new_key_ref["account"], device_password)
                except Exception:
                    rollback()
                    return _error(
                        "KDNA_PROTECTION_KEYCHAIN_FAILED",
                        "the device key for the revised version could not be stored",
                        stage="keychain",
                    )
            producer_ev = _producer_evidence(revised)
            install_result = self.library.install_protected(
                str(output_path),
                manifest=revised_manifest,
                read_result=None,
                source="work-protected",
                key_ref=new_key_ref,
                slots=[
                    {
                        "index": index,
                        "slot": row["slot"],
                        "kdf_profile": row["kdf_profile"],
                    }
                    for index, row in enumerate(output_slots)
                ],
                visibility=base.get("visibility", "hidden"),
                lifecycle=base.get("lifecycle") or "user",
                index_title=base.get("title"),
                index_summary=base.get("summary"),
                index_keywords=base.get("keywords") or [],
                index_domain=base.get("domain") or "",
                label=base.get("label"),
                protection_evidence={"producer_evidence": producer_ev},
            )
            if install_result.get("ok") is not True:
                failures = rollback()
                result = {
                    **install_result,
                    "code": install_result.get("code") or "KDNA_PROTECTION_INSTALL_FAILED",
                }
                if failures:
                    result["rollback_incomplete"] = True
                return result
            installed = install_result
            cleanup = self._cleanup(workdir)
            if cleanup:
                failures = rollback()
                return _error(
                    "KDNA_PROTECTION_TEMP_CLEANUP_FAILED",
                    "temporary revision files could not be removed",
                    stage="cleanup",
                    residue="temp" in failures,
                    rollback_incomplete=bool(failures),
                )
            return {
                "ok": True,
                "protected": True,
                "target": "protected",
                "asset_id": asset_id,
                "base_version": base_version,
                "version": new_version,
                "entry": installed["entry"],
                "original": {
                    "asset_id": asset_id,
                    "version": base_version,
                    "sha256": base.get("sha256"),
                    "asset_sha256": base.get("asset_sha256"),
                },
                "created": {
                    "asset_id": asset_id,
                    "version": new_version,
                    "sha256": installed["entry"].get("sha256"),
                    "asset_sha256": installed["entry"].get("asset_sha256"),
                },
                "slots": [
                    {
                        "index": index,
                        "slot": row["slot"],
                        "kdf_profile": row["kdf_profile"],
                    }
                    for index, row in enumerate(output_slots)
                ],
                "recovery_slot": any(row["slot"] == "recovery" for row in output_slots),
            }
        except ProtectionError as exc:
            rollback()
            return exc.as_dict()
        except Exception:
            rollback()
            return _error(
                "KDNA_PROTECTION_REVISE_FAILED",
                "the protected judgment could not be revised",
                stage="internal",
            )

    # -- inspect / import / rekey -------------------------------------------

    def inspect_protected(self, path: Any) -> dict[str, Any]:
        """Passwordless inspection: identity, A/C/E, slots; no title/summary."""
        not_ready = self._ready()
        if not_ready:
            return not_ready
        toolchain = self._toolchain_error()
        if toolchain:
            return toolchain
        source_path, failure = _validate_import_path(path)
        if failure:
            return failure
        manifest = _native_manifest(source_path)
        if not manifest or not manifest.get("asset_id"):
            return _error(
                "KDNA_PROTECTION_INSPECT_UNSUPPORTED",
                "the container has no readable protected manifest",
                stage="inspect",
            )
        if (manifest.get("payload") or {}).get("encrypted") is not True:
            return _error(
                "KDNA_PROTECTION_NOT_PROTECTED",
                "this judgment is not a protected judgment",
                stage="inspect",
            )
        if manifest.get("representation_profile") != PROTECTED_REPRESENTATION:
            return _error(
                "KDNA_PROTECTION_INSPECT_UNSUPPORTED",
                "the container is not the protected logical-payload representation",
                stage="inspect",
            )
        result = self._run_host({"op": "inspect", "input": str(source_path)})
        if result.get("ok") is not True:
            return result
        if (
            result.get("protected") is not True
            or not isinstance(result.get("manifest"), dict)
            or not isinstance(result.get("digests"), dict)
            or not isinstance(result.get("slots"), list)
            or not result.get("slots")
        ):
            return _error(
                "KDNA_PROTECTION_INSPECT_UNSUPPORTED",
                "the protected inspection result has an unexpected shape",
                stage="inspect",
            )
        return result

    def inspect_path(self, path: str | Path) -> dict[str, Any]:
        """Reindex callback: inspect one protected file without a password."""
        return self.inspect_protected(str(path))

    def _resolve_device_key(
        self, entry: dict[str, Any]
    ) -> tuple[Optional[str], Optional[dict[str, Any]]]:
        protection = entry.get("protection") or {}
        key_ref = protection.get("key_ref") or {}
        if not key_ref.get("account"):
            return None, _error(
                "KDNA_PROTECTION_DEVICE_KEY_REQUIRED",
                "this judgment has no device-key binding on this device",
                stage="credential",
            )
        try:
            key = self.key_store.get(
                key_ref.get("service") or SERVICE, key_ref.get("account") or ""
            )
        except Exception:
            return None, _error(
                "KDNA_PROTECTION_KEYCHAIN_FAILED",
                "the device key could not be read from the Keychain",
                stage="keychain",
            )
        if not key:
            return None, _error(
                "KDNA_PROTECTION_DEVICE_KEY_REQUIRED",
                "the device key is not in the Keychain",
                stage="credential",
            )
        return key, None

    def _free_version(
        self, asset_id: str, base_version: str, *, device_account: bool = True
    ) -> tuple[Optional[str], Optional[dict[str, Any]]]:
        candidate = _next_version(base_version)
        if candidate is None:
            return None, _error(
                "KDNA_PROTECTION_VERSION_INVALID",
                "the base version is not a numeric x.y.z coordinate",
                field="base_version",
                input_error=True,
            )
        for _ in range(100):
            existing = self.library.entry(asset_id, candidate)
            if not existing.get("ok"):
                if not device_account:
                    return candidate, None
                account = _account(asset_id, candidate, 0)
                try:
                    current = self.key_store.get(SERVICE, account)
                except Exception:
                    return None, _error(
                        "KDNA_PROTECTION_KEYCHAIN_FAILED",
                        "the new version's key account could not be checked",
                        stage="keychain",
                    )
                if current is None:
                    return candidate, None
            candidate = _next_version(candidate)
            if candidate is None:
                break
        return None, _error(
            "KDNA_PROTECTION_VERSION_EXISTS",
            "no free patch version or key account is available for this asset",
            stage="version",
        )

    @_serialized
    def _rekey(
        self,
        *,
        mode: str,
        asset_id: str,
        base_version: str,
        recovery_code: Optional[str] = None,
        slot_index: Optional[int] = None,
        now: Optional[str] = None,
    ) -> dict[str, Any]:
        not_ready = self._ready()
        if not_ready:
            return not_ready
        toolchain = self._toolchain_error()
        if toolchain:
            return toolchain
        if not isinstance(asset_id, str) or not asset_id:
            return _input_error(
                "KDNA_PROTECTION_ASSET_ID_INVALID", "asset_id is required", "asset_id"
            )
        if not isinstance(base_version, str) or not base_version:
            return _input_error(
                "KDNA_PROTECTION_VERSION_INVALID",
                "base_version is required",
                "base_version",
            )
        if mode not in ("replace", "add", "bind"):
            return _input_error(
                "KDNA_PROTECTION_INPUT_INVALID", "unknown rekey mode", "mode"
            )
        if mode == "bind":
            if not isinstance(recovery_code, str) or not recovery_code or len(recovery_code) > MAX_PASSWORD_CHARS:
                return _input_error(
                    "KDNA_PROTECTION_CREDENTIAL_INVALID",
                    "recovery_code is required for binding this device",
                    "recovery_code",
                )
        else:
            if recovery_code is not None:
                return _input_error(
                    "KDNA_PROTECTION_CREDENTIAL_INVALID",
                    "replace/add recovery use the device key, not a recovery code",
                    "recovery_code",
                )
            if slot_index is not None:
                return _input_error(
                    "KDNA_PROTECTION_SLOT_INDEX_INVALID",
                    "slot_index is not used for device-key rekey",
                    "slot_index",
                )
        slot_index, failure = _validate_slot_index(slot_index)
        if failure:
            return failure
        base_result = self.library.entry(asset_id, base_version)
        if not base_result.get("ok"):
            return base_result
        base = base_result["entry"]
        if not base.get("protected"):
            return _error(
                "KDNA_PROTECTION_NOT_PROTECTED",
                "this judgment is not a protected judgment",
                asset_id=asset_id,
                version=base_version,
            )
        path = self._asset_path(base)
        if path is None:
            return _error(
                "KDNA_PROTECTION_FILE_MISSING",
                "the protected file is missing from the library",
                asset_id=asset_id,
                version=base_version,
            )
        protection = base.get("protection") or {}
        has_recovery = bool(protection.get("has_recovery"))
        if mode == "add" and has_recovery:
            return _error(
                "KDNA_PROTECTION_RECOVERY_ALREADY_PRESENT",
                "this judgment already has a recovery slot",
                asset_id=asset_id,
                version=base_version,
            )
        if mode == "replace" and not has_recovery:
            return _error(
                "KDNA_PROTECTION_RECOVERY_NOT_PRESENT",
                "this judgment has no recovery slot; use add_recovery",
                asset_id=asset_id,
                version=base_version,
            )
        device_secret: Optional[str] = None
        opened_slot: Optional[int] = None
        if mode == "bind":
            if not has_recovery:
                return _error(
                    "KDNA_PROTECTION_NO_RECOVERY_SLOT",
                    "this judgment has no recovery slot to bind with",
                    asset_id=asset_id,
                    version=base_version,
                )
            key_ref = protection.get("key_ref") or {}
            if key_ref.get("account"):
                try:
                    existing_device = self.key_store.get(
                        key_ref.get("service") or SERVICE, key_ref.get("account") or ""
                    )
                except Exception:
                    existing_device = None
                if existing_device:
                    return _error(
                        "KDNA_PROTECTION_DEVICE_ALREADY_BOUND",
                        "this device already holds the device key for this version",
                        asset_id=asset_id,
                        version=base_version,
                    )
            if slot_index is None:
                slot_index = self._slot_index(protection, "recovery")
            if slot_index is None:
                return _error(
                    "KDNA_PROTECTION_RECOVERY_SLOT_REQUIRED",
                    "choose the slot that contains the recovery code",
                    field="slot_index",
                    input_error=True,
                )
            _, failure = _validate_slot_index(slot_index, slots=protection.get("slots"))
            if failure:
                return failure
            opened_slot = slot_index
            secret = recovery_code
        else:
            device_secret, failure = self._resolve_device_key(base)
            if failure:
                return failure
            key_ref = protection.get("key_ref") or {}
            opened_slot = int(key_ref.get("slot_index") or 0)
            secret = device_secret

        opened = self._run_host({
            "op": "open",
            "input": str(path),
            "expected_a": base.get("asset_sha256") or base.get("sha256"),
            "password": secret,
            "slot_index": opened_slot,
        })
        if opened.get("ok") is not True:
            return opened
        base_manifest = opened.get("manifest")
        base_payload = opened.get("payload")
        if not isinstance(base_manifest, dict) or not isinstance(base_payload, dict):
            return _error(
                "KDNA_PROTECTION_OPEN_FAILED",
                "the protected source did not return a manifest and payload",
                stage="open",
            )
        if (
            _text(base_manifest.get("asset_id")) != asset_id
            or _text(base_manifest.get("version")) != base_version
        ):
            return _error(
                "KDNA_PROTECTION_SOURCE_MISMATCH",
                "the opened source does not match the library entry",
                stage="open",
            )
        new_version, failure = self._free_version(
            asset_id, base_version, device_account=True
        )
        if failure:
            return failure
        revision_now = now or _now_iso()
        edits = _rekey_edits(
            base_manifest, base_payload, new_version=new_version, now=revision_now
        )
        base_history_block = base_manifest.get("history")
        base_history_entries = (
            copy.deepcopy(base_history_block.get("entries"))
            if isinstance(base_history_block, dict)
            and isinstance(base_history_block.get("entries"), list)
            else []
        )
        base_history_statement = (
            _text(base_history_block.get("statement"))
            if isinstance(base_history_block, dict) else ""
        ) or NEUTRAL_HISTORY
        device_kdf = self._slot_kdf(protection, "device")
        recovery_kdf = self._slot_kdf(protection, "recovery")
        new_recovery: Optional[str] = None
        new_device: Optional[str] = None
        if mode == "bind":
            new_device = _token()
            output_slots = [
                {"slot": "device", "kdf_profile": device_kdf, "password": new_device},
                {"slot": "recovery", "kdf_profile": recovery_kdf, "password": secret},
            ]
            device_password = new_device
        else:
            new_recovery = _recovery_code()
            device_password = device_secret or secret
            output_slots = [
                {"slot": "device", "kdf_profile": device_kdf, "password": device_password},
                {"slot": "recovery", "kdf_profile": recovery_kdf, "password": new_recovery},
            ]
        try:
            workdir = self._workdir()
        except OSError:
            return _error(
                "KDNA_PROTECTION_TEMP_ROOT_UNSAFE",
                "a private temporary directory could not be created",
                stage="temp",
            )
        output_path = workdir / "rekey.kdna"
        new_key_ref = _key_ref(asset_id, new_version, 0)
        key_written = False
        installed: Optional[dict[str, Any]] = None

        def rollback() -> list[str]:
            nonlocal installed, key_written
            failures: list[str] = []
            if installed is not None:
                removed = self.library.remove_installed(
                    installed["asset_id"], installed["version"]
                )
                if not removed.get("ok"):
                    failures.append("index")
                installed = None
            if key_written:
                try:
                    self.key_store.delete(SERVICE, new_key_ref["account"])
                except Exception:
                    failures.append("keychain")
                key_written = False
            cleanup = self._cleanup(workdir)
            if cleanup:
                failures.append("temp")
            return failures

        try:
            account = new_key_ref["account"]
            try:
                existing_key = self.key_store.get(SERVICE, account)
            except Exception:
                failures = rollback()
                result = _error(
                    "KDNA_PROTECTION_KEYCHAIN_FAILED",
                    "the new version's key account could not be checked",
                    stage="keychain",
                )
                if failures:
                    result["rollback_incomplete"] = True
                return result
            if existing_key is not None:
                failures = rollback()
                result = _error(
                    "KDNA_PROTECTION_KEY_ACCOUNT_EXISTS",
                    "a device key already exists for the new version",
                    asset_id=asset_id,
                    version=new_version,
                )
                if failures:
                    result["rollback_incomplete"] = True
                return result
            try:
                self.key_store.set(SERVICE, account, device_password)
                key_written = True
            except Exception:
                failures = rollback()
                result = _error(
                    "KDNA_PROTECTION_KEYCHAIN_FAILED",
                    "the new version's device key could not be stored",
                    stage="keychain",
                )
                if failures:
                    result["rollback_incomplete"] = True
                return result
            revised = self._run_host({
                "op": "revise",
                "input": str(path),
                "output": str(output_path),
                "expected_a": base.get("asset_sha256") or base.get("sha256"),
                "asset_uid": _text(base_manifest.get("asset_uid")),
                "edits": edits,
                "password": secret,
                "slot_index": opened_slot,
                "output_slots": [
                    {
                        "slot": row["slot"],
                        "kdf_profile": row["kdf_profile"],
                        "password": row["password"],
                    }
                    for row in output_slots
                ],
            })
            if revised.get("ok") is not True:
                failures = rollback()
                return {**revised, "rollback_incomplete": bool(failures)} if failures else revised
            os.chmod(output_path, 0o600)
            revised_manifest = _native_manifest(output_path)
            violation = self._verify_manifest(
                revised_manifest,
                asset_id=asset_id,
                version=new_version,
                neutral_title=base_manifest.get("title") or NEUTRAL_TITLE,
                neutral_summary=base_manifest.get("summary") or NEUTRAL_SUMMARY,
                history_statement=base_history_statement,
                base_history=base_history_entries,
            )
            if violation:
                rollback()
                return violation
            if revised.get("output_sha256") != _sha256(output_path):
                rollback()
                return _error(
                    "KDNA_PROTECTION_REVISE_FAILED",
                    "the rekeyed output does not match its producer evidence",
                    stage="verify",
                )
            producer_ev = _producer_evidence(revised)
            install_result = self.library.install_protected(
                str(output_path),
                manifest=revised_manifest,
                read_result=None,
                source="work-protected",
                key_ref=new_key_ref,
                slots=[
                    {
                        "index": index,
                        "slot": row["slot"],
                        "kdf_profile": row["kdf_profile"],
                    }
                    for index, row in enumerate(output_slots)
                ],
                visibility=base.get("visibility", "hidden"),
                lifecycle=base.get("lifecycle") or "user",
                index_title=base.get("title"),
                index_summary=base.get("summary"),
                index_keywords=base.get("keywords") or [],
                index_domain=base.get("domain") or "",
                label=base.get("label"),
                protection_evidence={"producer_evidence": producer_ev},
            )
            if install_result.get("ok") is not True:
                failures = rollback()
                result = {
                    **install_result,
                    "code": install_result.get("code") or "KDNA_PROTECTION_INSTALL_FAILED",
                }
                if failures:
                    result["rollback_incomplete"] = True
                return result
            installed = install_result
            installed_entry = self.library.entry(asset_id, new_version)["entry"]
            installed_path = self._asset_path(installed_entry)
            if installed_path is None:
                failures = rollback()
                result = _error(
                    "KDNA_PROTECTION_FILE_MISSING",
                    "the rekeyed file disappeared after install",
                    stage="verify",
                )
                if failures:
                    result["rollback_incomplete"] = True
                return result
            verify_credentials: list[tuple[str, int, str]] = []
            if mode == "bind":
                verify_credentials = [
                    (new_device or "", 0, "device"),
                    (secret or "", 1, "recovery"),
                ]
            else:
                verify_credentials = [
                    (new_recovery or "", 1, "recovery"),
                    (device_password or "", 0, "device"),
                ]
            last_read: Optional[dict[str, Any]] = None
            for credential, index, _label in verify_credentials:
                read = self._run_host({
                    "op": "read",
                    "input": str(installed_path),
                    "request_id": f"work-protection-rekey-verify:{uuid.uuid4()}",
                    "asset_id": asset_id,
                    "asset_version": new_version,
                    "mode": "catalog",
                    "budget_bytes": MAX_PROTECTED_BUDGET,
                    "password": credential,
                    "slot_index": index,
                })
                if read.get("ok") is not True:
                    failures = rollback()
                    result = dict(read)
                    if failures:
                        result["rollback_incomplete"] = True
                    return result
                projection, last_read = _read_projection(
                    read, source="rekey_verify", slot_index=index
                )
                self.library.record_protected_read(
                    asset_id, new_version, projection, evidence=last_read
                )
            cleanup = self._cleanup(workdir)
            if cleanup:
                failures = rollback()
                result = _error(
                    "KDNA_PROTECTION_TEMP_CLEANUP_FAILED",
                    "temporary rekey files could not be removed",
                    stage="cleanup",
                    residue="temp" in failures,
                )
                if failures:
                    result["rollback_incomplete"] = True
                return result
            entry = self.library.entry(asset_id, new_version)["entry"]
            result = {
                "ok": True,
                "protected": True,
                "target": "protected",
                "asset_id": asset_id,
                "base_version": base_version,
                "version": new_version,
                "entry": entry,
                "slots": [
                    {
                        "index": index,
                        "slot": row["slot"],
                        "kdf_profile": row["kdf_profile"],
                    }
                    for index, row in enumerate(output_slots)
                ],
                "producer_evidence": producer_ev,
                "last_read": last_read,
                "original": {
                    "asset_id": asset_id,
                    "version": base_version,
                    "sha256": base.get("sha256"),
                    "asset_sha256": base.get("asset_sha256"),
                },
            }
            if mode == "bind":
                result["bound"] = True
            else:
                result["recovery_code"] = new_recovery
            return result
        except ProtectionError as exc:
            rollback()
            return exc.as_dict()
        except Exception:
            rollback()
            return _error(
                "KDNA_PROTECTION_REVISE_FAILED",
                "the protected judgment could not be rekeyed",
                stage="internal",
            )

    def replace_recovery(self, asset_id: str, base_version: str, *, now: Optional[str] = None) -> dict[str, Any]:
        return self._rekey(
            mode="replace", asset_id=asset_id, base_version=base_version, now=now
        )

    def add_recovery(self, asset_id: str, base_version: str, *, now: Optional[str] = None) -> dict[str, Any]:
        return self._rekey(
            mode="add", asset_id=asset_id, base_version=base_version, now=now
        )

    def bind_device(
        self,
        asset_id: str,
        base_version: str,
        *,
        recovery_code: str,
        slot_index: Optional[int] = None,
        now: Optional[str] = None,
    ) -> dict[str, Any]:
        return self._rekey(
            mode="bind",
            asset_id=asset_id,
            base_version=base_version,
            recovery_code=recovery_code,
            slot_index=slot_index,
            now=now,
        )

    @_serialized
    def import_protected(
        self,
        path: Any,
        *,
        recovery_code: Any = None,
        password: Any = None,
        slot_index: Any = None,
        visibility: Any = "hidden",
        label: Any = None,
        kdf_profile: Any = None,
        rewrap_to_vault: Any = None,
    ) -> dict[str, Any]:
        not_ready = self._ready()
        if not_ready:
            return not_ready
        toolchain = self._toolchain_error()
        if toolchain:
            return toolchain
        source_path, failure = _validate_import_path(path)
        if failure:
            return failure
        if password is not None and recovery_code is not None:
            return _input_error(
                "KDNA_PROTECTION_CREDENTIAL_INVALID",
                "provide either password or recovery_code, not both",
                "credential",
            )
        if password is not None:
            if not isinstance(password, str) or not password or len(password) > MAX_PASSWORD_CHARS:
                return _input_error(
                    "KDNA_PROTECTION_CREDENTIAL_INVALID",
                    "password must be a non-empty string",
                    "password",
                )
        else:
            if not isinstance(recovery_code, str) or not recovery_code or len(recovery_code) > MAX_PASSWORD_CHARS:
                return _input_error(
                    "KDNA_PROTECTION_CREDENTIAL_INVALID",
                    "recovery_code must be a non-empty string",
                    "recovery_code",
                )
        slot_index, failure = _validate_slot_index(slot_index)
        if failure:
            return failure
        if visibility not in VISIBILITY_VALUES:
            return _input_error(
                "KDNA_PROTECTION_VISIBILITY_INVALID",
                "visibility must be visible or hidden",
                "visibility",
            )
        if kdf_profile is not None and kdf_profile not in KDF_PROFILES:
            return _input_error(
                "KDNA_PROTECTION_KDF_INVALID",
                "kdf_profile must be scrypt-sha256 or argon2id",
                "kdf_profile",
            )
        rewrap_to_vault, failure = _validate_bool(
            rewrap_to_vault, "rewrap_to_vault", allow_none=True
        )
        if failure:
            return failure
        if label is not None:
            if not isinstance(label, str) or len(label.strip()) > MAX_LABEL_CHARS:
                return _input_error(
                    "KDNA_PROTECTION_LABEL_INVALID",
                    f"label must be a string of at most {MAX_LABEL_CHARS} characters",
                    "label",
                )
            label = label.strip() or None
        try:
            workdir = self._workdir()
        except OSError:
            return _error(
                "KDNA_PROTECTION_TEMP_ROOT_UNSAFE",
                "a private temporary directory could not be created",
                stage="temp",
            )
        copy_path = workdir / "import.kdna"
        installed: Optional[dict[str, Any]] = None

        def cleanup_only() -> list[str]:
            cleanup = self._cleanup(workdir)
            return ["temp"] if cleanup else []

        try:
            try:
                _copy_private(source_path, copy_path)
            except OSError:
                cleanup_only()
                return _error(
                    "KDNA_PROTECTION_IMPORT_FAILED",
                    "the selected file could not be copied",
                    stage="import",
                )
            copy_sha = _sha256(copy_path)
            inspect = self.inspect_protected(str(copy_path))
            if inspect.get("ok") is not True:
                cleanup_only()
                return inspect
            manifest_identity = inspect.get("manifest") or {}
            manifest = _native_manifest(copy_path)
            if (
                _text(manifest.get("asset_id")) != _text(manifest_identity.get("asset_id"))
                or _text(manifest.get("version")) != _text(manifest_identity.get("version"))
                or _sha256(copy_path) != copy_sha
                or (inspect.get("digests") or {}).get("A") != copy_sha
            ):
                cleanup_only()
                return _error(
                    "KDNA_PROTECTION_FILE_CHANGED",
                    "the selected file changed during import",
                    stage="import",
                )
            slots = list(inspect.get("slots") or [])
            is_single_password_slot = (
                len(slots) == 1 and slots[0].get("slot") != "recovery"
            )
            should_rewrap = (
                rewrap_to_vault is True
                or (
                    rewrap_to_vault is not False
                    and (
                        password is not None
                        or (is_single_password_slot and slot_index in (None, 0))
                    )
                )
            )
            if should_rewrap:
                source_secret = password if password is not None else recovery_code
                return self._import_rewrap_to_vault(
                    workdir=workdir,
                    copy_path=copy_path,
                    copy_sha=copy_sha,
                    manifest=manifest,
                    slots=slots,
                    source_secret=source_secret,
                    slot_index=slot_index,
                    visibility=visibility,
                    label=label,
                    kdf_profile=kdf_profile,
                )

            uses_password = password is not None
            if slot_index is None:
                slot_index = self._slot_index({"slots": slots}, "password" if uses_password else "recovery")
                if slot_index is None and uses_password and is_single_password_slot:
                    # Native exports can label their only password slot "primary".
                    slot_index = slots[0].get("index", 0)
            if slot_index is None:
                cleanup_only()
                if uses_password:
                    return _input_error(
                        "KDNA_PROTECTION_SLOT_INDEX_INVALID",
                        "choose the slot that matches the supplied password",
                        "slot_index",
                    )
                return _error(
                    "KDNA_PROTECTION_NO_RECOVERY_SLOT",
                    "this file has no recovery slot; choose a slot with the code",
                    asset_id=manifest.get("asset_id"),
                    version=manifest.get("version"),
                )
            _, failure = _validate_slot_index(slot_index, slots=slots)
            if failure:
                cleanup_only()
                return failure
            # Recovery imports use the caller's chosen recovery slot. A password
            # import preserves the original slot descriptors for later reads.
            recovery_slot = self._slot_index({"slots": slots}, "recovery") if uses_password else slot_index
            has_recovery = recovery_slot is not None
            read = self._run_host({
                "op": "read",
                "input": str(copy_path),
                "request_id": f"work-protection-import:{uuid.uuid4()}",
                "asset_id": manifest.get("asset_id"),
                "asset_version": manifest.get("version"),
                "mode": "catalog",
                "budget_bytes": MAX_PROTECTED_BUDGET,
                "password": password if uses_password else recovery_code,
                "slot_index": slot_index,
            })
            if read.get("ok") is not True:
                cleanup_only()
                return read
            if _sha256(copy_path) != copy_sha:
                cleanup_only()
                return _error(
                    "KDNA_PROTECTION_FILE_CHANGED",
                    "the selected file changed during import",
                    stage="import",
                )
            projection, last_read = _read_projection(
                read, source="import_read", slot_index=slot_index
            )
            inspect_ev = _inspect_evidence(inspect, source="passwordless_inspect")
            existing = self.library.entry(manifest["asset_id"], manifest["version"])
            if existing.get("ok"):
                entry = existing["entry"]
                if entry.get("sha256") != copy_sha:
                    cleanup_only()
                    return _error(
                        "KDNA_PROTECTION_VERSION_EXISTS",
                        "this asset version already exists with different bytes",
                        asset_id=manifest["asset_id"],
                        version=manifest["version"],
                    )
                repaired = self.library.repair_protection(
                    manifest["asset_id"],
                    manifest["version"],
                    slots=slots,
                    has_recovery=has_recovery,
                    evidence={"inspect": inspect_ev, "last_read": last_read},
                    visibility=None,
                    label=label,
                    recovery_slot_index=recovery_slot,
                )
                if repaired.get("ok") is not True:
                    cleanup_only()
                    return repaired
                self.library.record_protected_read(
                    manifest["asset_id"],
                    manifest["version"],
                    projection,
                    evidence=last_read,
                )
                cleanup = self._cleanup(workdir)
                if cleanup:
                    return _error(
                        "KDNA_PROTECTION_TEMP_CLEANUP_FAILED",
                        "temporary import files could not be removed",
                        stage="cleanup",
                        residue=True,
                    )
                entry = self.library.entry(
                    manifest["asset_id"], manifest["version"]
                )["entry"]
                return {
                    "ok": True,
                    "imported": True,
                    "already_present": True,
                    "protected": True,
                    "target": "protected",
                    "asset_id": manifest["asset_id"],
                    "version": manifest["version"],
                    "entry": entry,
                    "slots": slots,
                    "has_recovery": has_recovery,
                    "digests": inspect.get("digests"),
                    "last_read": last_read,
                    "needs_device_binding": has_recovery and not bool(
                        (entry.get("protection") or {}).get("key_ref")
                    ),
                }
            install_result = self.library.install_protected(
                str(copy_path),
                manifest=manifest,
                read_result=projection,
                source="work-protected-import",
                key_ref=None,
                slots=slots,
                visibility=visibility,
                lifecycle="user",
                index_title=label or NEUTRAL_IMPORT_TITLE,
                index_summary="",
                label=label,
                protection_evidence={
                    "inspect": inspect_ev,
                    "last_read": last_read,
                },
                recovery_slot_index=recovery_slot,
            )
            if install_result.get("ok") is not True:
                cleanup_only()
                return install_result
            installed = install_result
            cleanup = self._cleanup(workdir)
            if cleanup:
                removed = self.library.remove_installed(
                    manifest["asset_id"], manifest["version"]
                )
                result = _error(
                    "KDNA_PROTECTION_TEMP_CLEANUP_FAILED",
                    "temporary import files could not be removed",
                    stage="cleanup",
                    residue=True,
                )
                if not removed.get("ok"):
                    result["rollback_incomplete"] = True
                return result
            entry = self.library.entry(manifest["asset_id"], manifest["version"])["entry"]
            return {
                "ok": True,
                "imported": True,
                "already_present": False,
                "protected": True,
                "target": "protected",
                "asset_id": manifest["asset_id"],
                "version": manifest["version"],
                "entry": entry,
                "slots": slots,
                "has_recovery": has_recovery,
                "digests": inspect.get("digests"),
                "last_read": last_read,
                "needs_device_binding": has_recovery,
            }
        except ProtectionError as exc:
            cleanup_only()
            return exc.as_dict()
        except Exception:
            if installed is not None:
                self.library.remove_installed(
                    installed["asset_id"], installed["version"]
                )
            cleanup_only()
            return _error(
                "KDNA_PROTECTION_IMPORT_FAILED",
                "the protected judgment could not be imported",
                stage="internal",
            )

    def _import_rewrap_to_vault(
        self,
        *,
        workdir: Path,
        copy_path: Path,
        copy_sha: str,
        manifest: dict[str, Any],
        slots: list[dict[str, Any]],
        source_secret: str,
        slot_index: Optional[int],
        visibility: str,
        label: Optional[str],
        kdf_profile: Optional[str],
    ) -> dict[str, Any]:
        """Re-wrap an external password-protected container into Work's two-slot vault.

        Decryption and re-encryption happen purely in memory inside the Node host
        (`op: "rewrap"`); zero plaintext is ever written to disk and neither the
        external password nor the new vault credentials enter logs or library.json.
        """
        asset_id = _text(manifest.get("asset_id"))
        version = _text(manifest.get("version"))
        resolved_slot = slot_index
        if resolved_slot is None:
            if len(slots) == 1:
                resolved_slot = int(slots[0].get("index", 0))
            else:
                resolved_slot = self._slot_index({"slots": slots}, "password")
        if resolved_slot is None:
            self._cleanup(workdir)
            return _input_error(
                "KDNA_PROTECTION_SLOT_INDEX_INVALID",
                "choose the slot that matches the supplied password",
                "slot_index",
            )
        _, failure = _validate_slot_index(resolved_slot, slots=slots)
        if failure:
            self._cleanup(workdir)
            return failure

        existing = self.library.entry(asset_id, version)
        if existing.get("ok"):
            self._cleanup(workdir)
            return _error(
                "KDNA_PROTECTION_VERSION_EXISTS",
                "this asset version already exists in the library",
                asset_id=asset_id,
                version=version,
            )

        key_ref_value = _key_ref(asset_id, version, 0)
        try:
            existing_key = self.key_store.get(SERVICE, key_ref_value["account"])
        except Exception:
            self._cleanup(workdir)
            return _error(
                "KDNA_PROTECTION_KEYCHAIN_FAILED",
                "the device-key account could not be checked in the Keychain",
                stage="keychain",
            )
        if existing_key is not None:
            self._cleanup(workdir)
            return _error(
                "KDNA_PROTECTION_KEY_ACCOUNT_EXISTS",
                "a device key already exists for this asset version",
                asset_id=asset_id,
                version=version,
            )

        source_kdf = (
            slots[resolved_slot].get("kdf_profile")
            if resolved_slot < len(slots) and isinstance(slots[resolved_slot], dict)
            else None
        )
        target_kdf = (
            kdf_profile
            if kdf_profile in KDF_PROFILES
            else (source_kdf if source_kdf in KDF_PROFILES else DEFAULT_KDF)
        )
        device_key = _token()
        vault_recovery_code = _recovery_code()
        output_slots = [
            {"slot": "device", "kdf_profile": target_kdf, "password": device_key},
            {"slot": "recovery", "kdf_profile": target_kdf, "password": vault_recovery_code},
        ]
        rewrapped_path = workdir / "rewrapped.kdna"
        key_written = False
        installed: Optional[dict[str, Any]] = None

        def rollback() -> list[str]:
            nonlocal installed, key_written
            failures: list[str] = []
            if installed is not None:
                removed = self.library.remove_installed(
                    installed["asset_id"], installed["version"]
                )
                if not removed.get("ok"):
                    failures.append("index")
                installed = None
            if key_written:
                try:
                    self.key_store.delete(SERVICE, key_ref_value["account"])
                except Exception:
                    failures.append("keychain")
                key_written = False
            cleanup = self._cleanup(workdir)
            if cleanup:
                failures.append("temp")
            return failures

        try:
            rewrapped = self._run_host({
                "op": "rewrap",
                "input": str(copy_path),
                "output": str(rewrapped_path),
                "expected_a": copy_sha,
                "password": source_secret,
                "slot_index": resolved_slot,
                "output_slots": [
                    {
                        "slot": row["slot"],
                        "kdf_profile": row["kdf_profile"],
                        "password": row["password"],
                    }
                    for row in output_slots
                ],
                "neutral_manifest": {
                    "title": NEUTRAL_TITLE,
                    "summary": NEUTRAL_SUMMARY,
                    "history_statement": NEUTRAL_HISTORY,
                },
            })
            if rewrapped.get("ok") is not True:
                failures = rollback()
                return {**rewrapped, "rollback_incomplete": bool(failures)} if failures else rewrapped
            os.chmod(rewrapped_path, 0o600)

            rewrapped_manifest = _native_manifest(rewrapped_path)
            violation = self._verify_manifest(
                rewrapped_manifest,
                asset_id=asset_id,
                version=version,
                neutral_title=NEUTRAL_TITLE,
                neutral_summary=NEUTRAL_SUMMARY,
                history_statement=NEUTRAL_HISTORY,
            )
            if violation:
                rollback()
                return violation
            if rewrapped.get("output_sha256") != _sha256(rewrapped_path):
                rollback()
                return _error(
                    "KDNA_PROTECTION_REWRAP_FAILED",
                    "the re-wrapped output does not match its producer evidence",
                    stage="verify",
                )

            # Wipe the external source copy before installing the re-wrapped vault container.
            if not _unlink_quiet(copy_path):
                failures = rollback()
                return _error(
                    "KDNA_PROTECTION_TEMP_CLEANUP_FAILED",
                    "temporary import copy could not be wiped",
                    stage="cleanup",
                    residue="temp" in failures,
                    rollback_incomplete=bool(failures),
                )

            try:
                self.key_store.set(SERVICE, key_ref_value["account"], device_key)
                key_written = True
            except Exception:
                failures = rollback()
                result = _error(
                    "KDNA_PROTECTION_KEYCHAIN_FAILED",
                    "the device key could not be stored in the Keychain",
                    stage="keychain",
                )
                if failures:
                    result["rollback_incomplete"] = True
                return result

            # Verify both newly minted vault slots decrypt cleanly before committing to the library.
            read_projection: Optional[dict[str, Any]] = None
            last_read: Optional[dict[str, Any]] = None
            for verify_secret, verify_slot in ((vault_recovery_code, 1), (device_key, 0)):
                read = self._run_host({
                    "op": "read",
                    "input": str(rewrapped_path),
                    "request_id": f"work-protection-rewrap-verify:{uuid.uuid4()}",
                    "asset_id": asset_id,
                    "asset_version": version,
                    "mode": "catalog",
                    "budget_bytes": MAX_PROTECTED_BUDGET,
                    "password": verify_secret,
                    "slot_index": verify_slot,
                })
                if read.get("ok") is not True:
                    failures = rollback()
                    return {**read, "rollback_incomplete": bool(failures)} if failures else read
                read_projection, last_read = _read_projection(
                    read, source="rewrap_import_verify", slot_index=verify_slot
                )

            public_slots = [
                {"index": index, "slot": row["slot"], "kdf_profile": row["kdf_profile"]}
                for index, row in enumerate(output_slots)
            ]
            inspect_ev = _inspect_evidence(
                {"digests": (read_projection or {}).get("digests") or {}, "slots": public_slots},
                source="rewrap_import_verify",
            )
            producer_ev = _producer_evidence(rewrapped)
            install_result = self.library.install_protected(
                str(rewrapped_path),
                manifest=rewrapped_manifest,
                read_result=read_projection,
                source="work-protected",
                key_ref=key_ref_value,
                slots=public_slots,
                visibility=visibility,
                lifecycle="user",
                label=label,
                protection_evidence={
                    "inspect": inspect_ev,
                    "last_read": last_read,
                    "producer_evidence": producer_ev,
                },
            )
            if install_result.get("ok") is not True:
                failures = rollback()
                result = {
                    **install_result,
                    "code": install_result.get("code") or "KDNA_PROTECTION_INSTALL_FAILED",
                }
                if failures:
                    result["rollback_incomplete"] = True
                return result
            installed = install_result

            cleanup = self._cleanup(workdir)
            if cleanup:
                failures = rollback()
                return _error(
                    "KDNA_PROTECTION_TEMP_CLEANUP_FAILED",
                    "temporary re-wrap files could not be removed",
                    stage="cleanup",
                    residue="temp" in failures,
                    rollback_incomplete=bool(failures),
                )
            entry = self.library.entry(asset_id, version)["entry"]
            return {
                "ok": True,
                "imported": True,
                "rewrapped": True,
                "already_present": False,
                "protected": True,
                "target": "protected",
                "asset_id": asset_id,
                "version": version,
                "entry": entry,
                "slots": public_slots,
                "has_recovery": True,
                "recovery_code": vault_recovery_code,
                "digests": {
                    "A": (last_read or {}).get("A"),
                    "C": (last_read or {}).get("C"),
                    "E": (last_read or {}).get("E"),
                },
                "last_read": last_read,
                "needs_device_binding": False,
            }
        except ProtectionError as exc:
            rollback()
            return exc.as_dict()
        except Exception:
            rollback()
            return _error(
                "KDNA_PROTECTION_REWRAP_FAILED",
                "the protected judgment could not be re-wrapped into the vault",
                stage="internal",
            )

    # -- helpers ------------------------------------------------------------

    def verify_task_asset(
        self, asset_id: str, version: str, expected_sha: str,
    ) -> tuple[Optional[tuple[Path, dict[str, Any]]], Optional[dict[str, Any]]]:
        """Verify the exact protected library entry and ciphertext without a key lookup."""
        entry_result = self.library.entry(asset_id, version)
        if not entry_result.get("ok"):
            return None, entry_result
        entry = entry_result["entry"]
        coordinates = {"asset_id": asset_id, "version": entry.get("version")}
        if not entry.get("protected"):
            return None, _error("KDNA_PROTECTION_NOT_PROTECTED", "this judgment is not protected", **coordinates)
        if entry.get("state") != "enabled":
            return None, _error("KDNA_PROTECTION_ASSET_DISABLED", "the selected protected judgment is disabled", **coordinates)
        try:
            path = self._asset_path(entry)
            live_sha = _sha256(path).lower() if path else ""
        except (OSError, ValueError, RuntimeError):
            path = None
        if path is None:
            return None, _error("KDNA_PROTECTION_FILE_MISSING", "the protected file is unavailable", **coordinates)
        entry_sha = _text(entry.get("asset_sha256") or entry.get("sha256")).lower()
        if entry_sha != expected_sha or live_sha != expected_sha:
            return None, _error("KDNA_PROTECTION_ASSET_CHANGED",
                                "the protected file digest does not match the authorized asset digest", **coordinates)
        return (path, entry), None

    def _asset_path(self, entry: dict[str, Any]) -> Optional[Path]:
        path = (self.library.root / str(entry.get("file") or "")).resolve()
        try:
            path.relative_to(self.library.assets_dir.resolve())
        except ValueError:
            return None
        return path if path.is_file() else None

    def _slot_kdf(self, protection: dict[str, Any], slot: str) -> str:
        if slot == "recovery":
            marker = protection.get("recovery_slot_index")
            if isinstance(marker, int):
                for row in protection.get("slots") or []:
                    if isinstance(row, dict) and row.get("index") == marker:
                        kdf = row.get("kdf_profile")
                        if kdf in KDF_PROFILES:
                            return kdf
        for row in protection.get("slots") or []:
            if isinstance(row, dict) and row.get("slot") == slot:
                kdf = row.get("kdf_profile")
                if kdf in KDF_PROFILES:
                    return kdf
        return DEFAULT_KDF

    def _verify_manifest(
        self,
        manifest: dict[str, Any],
        *,
        asset_id: str,
        version: str,
        neutral_title: str,
        neutral_summary: str,
        history_statement: str = NEUTRAL_HISTORY,
        base_history: Optional[list[dict[str, Any]]] = None,
    ) -> Optional[dict[str, Any]]:
        if _text(manifest.get("asset_id")) != asset_id or _text(manifest.get("version")) != version:
            return _error(
                "KDNA_PROTECTION_VERIFY_FAILED",
                "the protected manifest does not match the requested coordinate",
                stage="verify",
            )
        if not (manifest.get("payload") or {}).get("encrypted"):
            return _error(
                "KDNA_PROTECTION_VERIFY_FAILED",
                "the produced container is not encrypted",
                stage="verify",
            )
        if _text(manifest.get("title")) != neutral_title or _text(manifest.get("summary")) != neutral_summary:
            return _error(
                "KDNA_PROTECTION_METADATA_LEAK",
                "the protected manifest did not keep the neutral title/summary",
                stage="verify",
            )
        history = manifest.get("history")
        if isinstance(history, dict):
            if _text(history.get("statement")) != history_statement:
                return _error(
                    "KDNA_PROTECTION_METADATA_LEAK",
                    "the protected manifest history statement changed",
                    stage="verify",
                )
            entries = history.get("entries") if isinstance(history.get("entries"), list) else []
            base = list(base_history or [])
            if entries[:len(base)] != base:
                return _error(
                    "KDNA_PROTECTION_METADATA_LEAK",
                    "the protected manifest changed existing history entries",
                    stage="verify",
                )
            for row in entries[len(base):]:
                if isinstance(row, dict) and _text(row.get("summary")) not in ("Revision", ""):
                    return _error(
                        "KDNA_PROTECTION_METADATA_LEAK",
                        "the new protected manifest history entry is not neutral",
                        stage="verify",
                    )
        return None

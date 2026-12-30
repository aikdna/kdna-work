"""Persistent local Master Vault for KDNA Creation Studio assets.

Each created or revised KDNA judgment file owns a durable local workspace under
``~/.coworker/kdna-workspaces/<asset_uid>/`` (or ``COWORKER_KDNA_WORKSPACES_DIR``
when explicitly overridden):

    <asset_uid>/
      project.json                 # Durable vault manifest (never deleted on publish)
      audio/*.m4a|*.wav            # Archived offline interview audio clips
      sources/<unit_id>.txt        # Normalized text snapshots (original files stay untouched)
      sources/<unit_id>.meta.json  # Provenance metadata, SHA-256, original_path, authority_rank
      staging/raw_claims.jsonl     # Resumable Map-Reduce extracted claims with verbatim quotes
      releases/vX.Y.Z.draft.json   # Canonical kdna.draft/1 snapshot per published release

Security & Continuity invariants:
- Original user files on disk are NEVER moved, modified, or deleted.
- All vault directories use ``0700`` permissions and files use ``0600`` atomic writes.
- Zero network calls or cloud uploads; audio and source snapshots remain strictly local.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .memory.privacy import is_privacy_namespace

ENV_WORKSPACES_DIR = "COWORKER_KDNA_WORKSPACES_DIR"
PROJECT_MANIFEST_NAME = "project.json"
RAW_CLAIMS_FILENAME = "raw_claims.jsonl"
VAULT_SCHEMA_VERSION = 1


class PrivateStagingBlockedError(RuntimeError):
    """Raised fail-closed when plaintext disk staging is forbidden or pre-exists under a private session."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "KDNA_PRIVATE_STAGING_BLOCKED",
        path: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.path = path


def material_is_private_or_locked(material: Any) -> bool:
    """Return True when a material record represents private, locked, or encrypted source content."""
    if not isinstance(material, dict):
        return False
    if (
        material.get("protected") is True
        or material.get("is_protected") is True
        or material.get("private") is True
        or material.get("private_forging") is True
        or material.get("privateForging") is True
        or material.get("private_input") is True
        or material.get("privateInput") is True
        or material.get("locked") is True
        or material.get("encrypted") is True
        or material.get("requires_passphrase") is True
        or material.get("passphrase_protected") is True
        or material.get("allow_disk_staging") is False
    ):
        return True
    if bool(material.get("encryption")) or _text(material.get("passphrase")) or _text(material.get("source_passphrase")):
        return True
    for key in ("asset_id", "source_asset_id", "namespace"):
        val = material.get(key)
        if isinstance(val, str) and is_privacy_namespace(val):
            return True
    return False


def session_disallows_disk_staging(
    session: Any = None,
    *,
    materials: Optional[list[dict[str, Any]]] = None,
    private_forging: bool = False,
    protect_password: Optional[str] = None,
    source_passphrase: Optional[str] = None,
) -> bool:
    """Return True whenever private forging or locked/encrypted material forbids plaintext disk staging.

    Enforces the zero-plaintext-staging privacy invariant (``allow_disk_staging = False``):
    any private session, encrypted/locked source, privacy namespace (``kdna:me:*``,
    ``kdna:memory-auto:*``), or password-protected flow keeps claims strictly in memory and
    never persists plaintext ``staging/raw_claims.jsonl`` or ``sources/*.txt`` on disk.
    """
    if bool(private_forging) or _text(protect_password) or _text(source_passphrase):
        return True
    if isinstance(session, dict):
        if (
            session.get("private_forging") is True
            or session.get("privateForging") is True
            or session.get("private_input") is True
            or session.get("privateInput") is True
            or session.get("protected") is True
            or session.get("is_protected") is True
            or session.get("locked") is True
            or session.get("encrypted") is True
            or session.get("allow_disk_staging") is False
        ):
            return True
        source_asset = session.get("source_asset")
        if isinstance(source_asset, dict):
            if (
                source_asset.get("protected") is True
                or source_asset.get("is_protected") is True
                or source_asset.get("private") is True
                or source_asset.get("locked") is True
                or source_asset.get("encrypted") is True
                or source_asset.get("requires_passphrase") is True
            ):
                return True
            for sa_key in ("asset_id", "source_asset_id", "namespace"):
                sa_val = source_asset.get(sa_key)
                if isinstance(sa_val, str) and is_privacy_namespace(sa_val):
                    return True
        published_asset = session.get("published_asset")
        if isinstance(published_asset, dict):
            if (
                published_asset.get("protected") is True
                or published_asset.get("is_protected") is True
                or published_asset.get("private") is True
                or published_asset.get("disk_staging_disabled") is True
            ):
                return True
            for pa_key in ("asset_id", "source_asset_id", "namespace"):
                pa_val = published_asset.get(pa_key)
                if isinstance(pa_val, str) and is_privacy_namespace(pa_val):
                    return True
        for key in ("asset_id", "source_asset_id", "namespace"):
            val = session.get(key)
            if isinstance(val, str) and is_privacy_namespace(val):
                return True
        for msg in session.get("messages") or []:
            if isinstance(msg, dict) and (
                msg.get("private") is True
                or msg.get("private_forging") is True
                or msg.get("privateForging") is True
            ):
                return True
        for mat in session.get("materials") or []:
            if material_is_private_or_locked(mat):
                return True
    for mat in materials or []:
        if material_is_private_or_locked(mat):
            return True
    return False


def should_allow_disk_staging(
    session: Any = None,
    *,
    materials: Optional[list[dict[str, Any]]] = None,
    private_forging: bool = False,
    protect_password: Optional[str] = None,
    source_passphrase: Optional[str] = None,
) -> bool:
    """Inverse of ``session_disallows_disk_staging`` for explicit ``allow_disk_staging`` wiring."""
    return not session_disallows_disk_staging(
        session,
        materials=materials,
        private_forging=private_forging,
        protect_password=protect_password,
        source_passphrase=source_passphrase,
    )

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_VERSION_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SLUG_STRIP_RE = re.compile(r"[^a-zA-Z0-9._-]+")
_VAULT_LOCK = threading.RLock()

_AUDIO_MIME_BY_EXT = {
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".webm": "audio/webm",
}


def _now_iso(override: Optional[str] = None) -> str:
    if isinstance(override, str) and override.strip():
        return override.strip()
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return _sha256_bytes(text.encode("utf-8"))


def default_workspaces_root() -> Path:
    override = os.environ.get(ENV_WORKSPACES_DIR, "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".coworker" / "kdna-workspaces"


def derive_asset_uid(asset_id: Optional[str] = None, draft_id: Optional[str] = None) -> str:
    """Derive a stable, filesystem-safe ``asset_uid`` for a Master Vault directory."""
    raw = _text(asset_id)
    if raw.startswith("asset:"):
        raw = raw[len("asset:") :]
    if raw:
        cleaned = _SLUG_STRIP_RE.sub("-", raw).strip(".-").lower()
        if cleaned and _SAFE_SEGMENT_RE.fullmatch(cleaned) and ".." not in cleaned:
            return cleaned[:96]
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        return f"asset-{digest}"
    fallback = _text(draft_id)
    if fallback:
        cleaned = _SLUG_STRIP_RE.sub("-", fallback).strip(".-").lower()
        if cleaned and _SAFE_SEGMENT_RE.fullmatch(cleaned) and ".." not in cleaned:
            return f"draft-{cleaned[:80]}"
    return f"vault-{uuid.uuid4().hex[:12]}"


def _validate_safe_segment(segment: str, label: str = "segment") -> str:
    cleaned = _text(segment)
    if not cleaned or ".." in cleaned or "/" in cleaned or "\\" in cleaned or not _SAFE_SEGMENT_RE.fullmatch(cleaned):
        raise ValueError(f"invalid {label}: {segment!r}")
    return cleaned


def _ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _atomic_write_text(path: Path, content: str) -> None:
    _ensure_private_dir(path.parent)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


class MasterVaultManager:
    """Manages durable per-asset local Master Vault workspaces.

    When ``allow_disk_staging=False`` (private forging or locked/encrypted material),
    claims stay strictly in-memory for the session, plaintext ``staging/raw_claims.jsonl``
    and ``sources/*.txt`` are never written to disk, and any pre-existing plaintext
    staging artifact causes a fail-closed ``PrivateStagingBlockedError``.
    """

    def __init__(self, root: Optional[str | Path] = None, *, allow_disk_staging: bool = True) -> None:
        self.root = Path(root).expanduser() if root is not None else default_workspaces_root()
        self.allow_disk_staging = bool(allow_disk_staging)
        self._ephemeral_claims: dict[str, list[dict[str, Any]]] = {}

    def _effective_allow_disk_staging(self, allow_disk_staging: Optional[bool] = None) -> bool:
        """Fail-closed combination: disabling at either manager or call level disables disk staging."""
        if not self.allow_disk_staging:
            return False
        return True if allow_disk_staging is None else bool(allow_disk_staging)

    def assert_no_plaintext_staging(self, asset_uid: str) -> None:
        """Fail closed if a plaintext staging or source text file already exists on disk."""
        vdir = self.vault_dir(asset_uid)
        staging_dir = vdir / "staging"
        staging_file = staging_dir / RAW_CLAIMS_FILENAME
        if staging_file.exists() or staging_file.is_symlink():
            raise PrivateStagingBlockedError(
                f"Plaintext staging file detected under private session: {staging_file.name}. "
                "Remove or purge plaintext staging before continuing private/locked forging.",
                code="KDNA_PRIVATE_STAGING_PLAINTEXT_EXISTS",
                path=str(staging_file),
            )
        if staging_dir.is_dir():
            for entry in sorted(staging_dir.iterdir()):
                if entry.name.endswith(".jsonl") or entry.name.startswith(f".{RAW_CLAIMS_FILENAME}.tmp."):
                    raise PrivateStagingBlockedError(
                        f"Plaintext staging artifact detected under private session: {entry.name}. "
                        "Remove or purge plaintext staging before continuing private/locked forging.",
                        code="KDNA_PRIVATE_STAGING_PLAINTEXT_EXISTS",
                        path=str(entry),
                    )
        sources_dir = vdir / "sources"
        if sources_dir.is_dir():
            for entry in sorted(sources_dir.iterdir()):
                if entry.name.endswith(".txt") or ".txt.tmp." in entry.name:
                    raise PrivateStagingBlockedError(
                        f"Plaintext source snapshot detected under private session: sources/{entry.name}. "
                        "Remove or purge plaintext staging before continuing private/locked forging.",
                        code="KDNA_PRIVATE_STAGING_PLAINTEXT_EXISTS",
                        path=str(entry),
                    )
        releases_dir = vdir / "releases"
        if releases_dir.is_dir():
            for entry in sorted(releases_dir.iterdir()):
                if entry.name.endswith(".draft.json") or ".draft.json.tmp." in entry.name:
                    raise PrivateStagingBlockedError(
                        f"Plaintext release draft detected under private session: releases/{entry.name}. "
                        "Remove or purge plaintext staging before continuing private/locked forging.",
                        code="KDNA_PRIVATE_STAGING_PLAINTEXT_EXISTS",
                        path=str(entry),
                    )
        audio_dir = vdir / "audio"
        if audio_dir.is_dir():
            for entry in sorted(audio_dir.iterdir()):
                if entry.suffix.lower() in _AUDIO_MIME_BY_EXT or ".tmp." in entry.name:
                    raise PrivateStagingBlockedError(
                        f"Plaintext archived audio detected under private session: audio/{entry.name}. "
                        "Remove or purge plaintext staging before continuing private/locked forging.",
                        code="KDNA_PRIVATE_STAGING_PLAINTEXT_EXISTS",
                        path=str(entry),
                    )

    def clear_ephemeral_claims(self, asset_uid: Optional[str] = None) -> None:
        """Clear in-memory ephemeral claims for one ``asset_uid`` or all private sessions."""
        with _VAULT_LOCK:
            if asset_uid is None:
                self._ephemeral_claims.clear()
                return
            safe_uid = _validate_safe_segment(asset_uid, "asset_uid")
            self._ephemeral_claims.pop(safe_uid, None)

    def vault_dir(self, asset_uid: str) -> Path:
        safe_uid = _validate_safe_segment(asset_uid, "asset_uid")
        resolved_root = self.root.resolve()
        candidate = (self.root / safe_uid).resolve()
        if resolved_root not in candidate.parents and candidate != resolved_root:
            raise ValueError("vault path escapes workspace root")
        return candidate

    def ensure_vault(
        self,
        asset_uid: str,
        *,
        asset_id: Optional[str] = None,
        title: Optional[str] = None,
        domain: Optional[str] = None,
        language: Optional[str] = None,
        tier: Optional[int] = None,
        draft_id: Optional[str] = None,
        now: Optional[str] = None,
        allow_disk_staging: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Create or update a Master Vault workspace without losing existing history."""
        with _VAULT_LOCK:
            vdir = self.vault_dir(asset_uid)
            if not self._effective_allow_disk_staging(allow_disk_staging):
                self.assert_no_plaintext_staging(asset_uid)
                return {
                    "schema_version": VAULT_SCHEMA_VERSION,
                    "asset_uid": vdir.name,
                    "asset_id": _text(asset_id) or None,
                    "title": _text(title) or "",
                    "domain": _text(domain) or "",
                    "language": _text(language) or "zh",
                    "tier": tier if tier in (1, 2, 3) else 1,
                    "current_version": None,
                    "latest_draft_id": _text(draft_id) or None,
                    "sources": [],
                    "audio_files": [],
                    "releases": [],
                    "structure": {},
                    "disk_staging_disabled": True,
                    "created_at": _now_iso(now),
                    "updated_at": _now_iso(now),
                }
            _ensure_private_dir(self.root)
            _ensure_private_dir(vdir)
            _ensure_private_dir(vdir / "audio")
            _ensure_private_dir(vdir / "sources")
            _ensure_private_dir(vdir / "staging")
            _ensure_private_dir(vdir / "releases")

            manifest = self.read_project(asset_uid) or {
                "schema_version": VAULT_SCHEMA_VERSION,
                "asset_uid": vdir.name,
                "asset_id": _text(asset_id) or None,
                "title": _text(title) or "",
                "domain": _text(domain) or "",
                "language": _text(language) or "zh",
                "tier": tier if tier in (1, 2, 3) else 1,
                "current_version": None,
                "latest_draft_id": _text(draft_id) or None,
                "sources": [],
                "audio_files": [],
                "releases": [],
                "structure": {},
                "created_at": _now_iso(now),
                "updated_at": _now_iso(now),
            }
            if _text(asset_id):
                manifest["asset_id"] = _text(asset_id)
            if _text(title):
                manifest["title"] = _text(title)
            if _text(domain):
                manifest["domain"] = _text(domain)
            if _text(language):
                manifest["language"] = _text(language)
            if tier in (1, 2, 3):
                manifest["tier"] = int(tier)
            if _text(draft_id):
                manifest["latest_draft_id"] = _text(draft_id)
            manifest["updated_at"] = _now_iso(now)
            _atomic_write_json(vdir / PROJECT_MANIFEST_NAME, manifest)
            return manifest

    def read_project(self, asset_uid: str) -> Optional[dict[str, Any]]:
        try:
            vdir = self.vault_dir(asset_uid)
        except ValueError:
            return None
        pfile = vdir / PROJECT_MANIFEST_NAME
        if not pfile.is_file():
            return None
        try:
            data = json.loads(pfile.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError, UnicodeDecodeError):
            return None
        return None

    def find_by_asset_id(self, asset_id: str) -> Optional[dict[str, Any]]:
        target = _text(asset_id)
        if not target:
            return None
        # Direct slug hit first
        direct_uid = derive_asset_uid(target)
        direct = self.read_project(direct_uid)
        if direct and (_text(direct.get("asset_id")) == target or direct.get("asset_uid") == direct_uid):
            return direct
        for item in self.list_vaults():
            if _text(item.get("asset_id")) == target:
                return item
        return None

    def list_vaults(self) -> list[dict[str, Any]]:
        if not self.root.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for entry in sorted(self.root.iterdir()):
            if not entry.is_dir():
                continue
            proj = self.read_project(entry.name)
            if not proj:
                continue
            claims_count = len(self.read_raw_claims(entry.name))
            out.append(
                {
                    **proj,
                    "vault_dir": str(entry),
                    "raw_claims_count": claims_count,
                    "audio_count": len(proj.get("audio_files") or []),
                    "source_count": len(proj.get("sources") or []),
                    "release_count": len(proj.get("releases") or []),
                }
            )
        out.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
        return out

    def archive_audio_from_dir(
        self,
        asset_uid: str,
        source_audio_dir: Path,
        *,
        now: Optional[str] = None,
        allow_disk_staging: Optional[bool] = None,
    ) -> list[dict[str, Any]]:
        """Copy all local audio clips from a draft directory into ``vault/audio/``."""
        with _VAULT_LOCK:
            if not self._effective_allow_disk_staging(allow_disk_staging):
                self.assert_no_plaintext_staging(asset_uid)
                return []
            manifest = self.ensure_vault(asset_uid, now=now)
            vdir = self.vault_dir(asset_uid)
            dest_dir = _ensure_private_dir(vdir / "audio")
            existing = {
                str(a.get("audio_id")): dict(a)
                for a in (manifest.get("audio_files") or [])
                if isinstance(a, dict) and _text(a.get("audio_id"))
            }
            if source_audio_dir.is_dir():
                for clip in sorted(source_audio_dir.iterdir()):
                    if not clip.is_file():
                        continue
                    ext = clip.suffix.lower()
                    if ext not in _AUDIO_MIME_BY_EXT:
                        continue
                    safe_name = clip.name
                    if ".." in safe_name or not _SAFE_SEGMENT_RE.fullmatch(safe_name):
                        continue
                    dest = dest_dir / safe_name
                    raw_bytes = clip.read_bytes()
                    digest = _sha256_bytes(raw_bytes)
                    if not dest.is_file() or _sha256_bytes(dest.read_bytes()) != digest:
                        tmp = dest.with_name(f".{dest.name}.tmp.{uuid.uuid4().hex[:8]}")
                        tmp.write_bytes(raw_bytes)
                        os.chmod(tmp, 0o600)
                        os.replace(tmp, dest)
                    existing[safe_name] = {
                        "audio_id": safe_name,
                        "ext": ext.lstrip("."),
                        "mime": _AUDIO_MIME_BY_EXT[ext],
                        "sha256": digest,
                        "byte_size": len(raw_bytes),
                        "archived_at": _now_iso(now),
                    }
            manifest["audio_files"] = sorted(existing.values(), key=lambda x: str(x.get("audio_id") or ""))
            manifest["updated_at"] = _now_iso(now)
            _atomic_write_json(vdir / PROJECT_MANIFEST_NAME, manifest)
            return manifest["audio_files"]

    def resolve_audio_path(self, asset_uid: str, audio_id: str) -> Optional[tuple[Path, str]]:
        """Safely resolve an archived audio clip inside ``vault/audio/``."""
        try:
            vdir = self.vault_dir(asset_uid)
            safe_aid = _validate_safe_segment(audio_id, "audio_id")
        except ValueError:
            return None
        audio_dir = (vdir / "audio").resolve()
        candidate = (audio_dir / safe_aid).resolve()
        if audio_dir not in candidate.parents or not candidate.is_file():
            return None
        mime = _AUDIO_MIME_BY_EXT.get(candidate.suffix.lower(), "application/octet-stream")
        return candidate, mime

    def restore_audio_to_dir(self, asset_uid: str, target_audio_dir: Path) -> list[str]:
        """Copy archived vault audio clips into a new iteration draft's audio dir."""
        vdir = self.vault_dir(asset_uid)
        src_dir = vdir / "audio"
        restored: list[str] = []
        if not src_dir.is_dir():
            return restored
        _ensure_private_dir(target_audio_dir)
        for clip in sorted(src_dir.iterdir()):
            if not clip.is_file() or clip.suffix.lower() not in _AUDIO_MIME_BY_EXT:
                continue
            dest = target_audio_dir / clip.name
            if not dest.is_file():
                shutil.copy2(clip, dest)
                try:
                    os.chmod(dest, 0o600)
                except OSError:
                    pass
            restored.append(clip.name)
        return restored

    def archive_sources(
        self,
        asset_uid: str,
        materials: list[dict[str, Any]],
        *,
        now: Optional[str] = None,
        allow_disk_staging: Optional[bool] = None,
    ) -> list[dict[str, Any]]:
        """Archive normalized material text + SHA-256 into ``vault/sources/`` without moving originals."""
        with _VAULT_LOCK:
            has_private_material = any(material_is_private_or_locked(m) for m in (materials or []))
            if not self._effective_allow_disk_staging(allow_disk_staging) or has_private_material:
                self.assert_no_plaintext_staging(asset_uid)
                return []
            manifest = self.ensure_vault(asset_uid, now=now)
            vdir = self.vault_dir(asset_uid)
            src_dir = _ensure_private_dir(vdir / "sources")
            by_unit: dict[str, dict[str, Any]] = {
                str(item.get("unit_id")): dict(item)
                for item in (manifest.get("sources") or [])
                if isinstance(item, dict) and _text(item.get("unit_id"))
            }
            for mat in materials or []:
                if not isinstance(mat, dict):
                    continue
                original_text = str(mat.get("original_text") or "")
                digest = _text(mat.get("sha256")) or (_sha256_text(original_text) if original_text else "")
                raw_uid = _text(mat.get("unit_id")) or _text(mat.get("material_id")) or f"unit-{digest[-12:]}"
                safe_uid = _SLUG_STRIP_RE.sub("-", raw_uid).strip(".-")[:96] or f"unit-{uuid.uuid4().hex[:8]}"
                text_file = src_dir / f"{safe_uid}.txt"
                meta_file = src_dir / f"{safe_uid}.meta.json"
                if original_text:
                    _atomic_write_text(text_file, original_text)
                meta = {
                    "unit_id": safe_uid,
                    "material_id": _text(mat.get("material_id")) or safe_uid,
                    "source_id": _text(mat.get("source_id")) or None,
                    "title": _text(mat.get("title")) or safe_uid,
                    "origin": _text(mat.get("origin")) or "paste",
                    "ownership": _text(mat.get("ownership")) or "works",
                    "authority_rank": int(mat.get("authority_rank") or 3),
                    "authority_label": _text(mat.get("authority_label")) or "",
                    "sha256": digest,
                    "char_count": int(mat.get("char_count") or len(original_text)),
                    "original_path": _text(mat.get("local_path") or mat.get("original_path")) or None,
                    "uri": _text(mat.get("uri")) or None,
                    "text_file": f"sources/{safe_uid}.txt" if original_text else None,
                    "archived_at": _now_iso(now),
                }
                _atomic_write_json(meta_file, meta)
                by_unit[safe_uid] = meta
            manifest["sources"] = sorted(
                by_unit.values(),
                key=lambda x: (int(x.get("authority_rank") or 3), str(x.get("unit_id") or "")),
            )
            manifest["updated_at"] = _now_iso(now)
            _atomic_write_json(vdir / PROJECT_MANIFEST_NAME, manifest)
            return manifest["sources"]

    def load_archived_materials(self, asset_uid: str) -> list[dict[str, Any]]:
        """Load archived source snapshots back into studio material records for iteration."""
        proj = self.read_project(asset_uid)
        if not proj:
            return []
        vdir = self.vault_dir(asset_uid)
        out: list[dict[str, Any]] = []
        for meta in proj.get("sources") or []:
            if not isinstance(meta, dict):
                continue
            text_rel = _text(meta.get("text_file"))
            text_body = ""
            if text_rel:
                tf = (vdir / text_rel).resolve()
                if vdir.resolve() in tf.parents and tf.is_file():
                    try:
                        text_body = tf.read_text(encoding="utf-8")
                    except OSError:
                        text_body = ""
            out.append(
                {
                    **meta,
                    "original_text": text_body,
                    "char_count": len(text_body) if text_body else int(meta.get("char_count") or 0),
                }
            )
        return out

    def append_raw_claims(
        self,
        asset_uid: str,
        claims: list[dict[str, Any]],
        *,
        replace: bool = False,
        allow_disk_staging: Optional[bool] = None,
    ) -> int:
        """Persist Map-Reduce claims into ``staging/raw_claims.jsonl`` or RAM-only when disk staging is disabled."""
        with _VAULT_LOCK:
            if not self._effective_allow_disk_staging(allow_disk_staging):
                self.assert_no_plaintext_staging(asset_uid)
                safe_uid = self.vault_dir(asset_uid).name
                existing = [] if replace else list(self._ephemeral_claims.get(safe_uid, []))
                seen_ids = {str(c.get("claim_id")) for c in existing if isinstance(c, dict) and c.get("claim_id")}
                merged = list(existing)
                for c in claims or []:
                    if not isinstance(c, dict):
                        continue
                    cid = _text(c.get("claim_id")) or f"claim-{uuid.uuid4().hex[:10]}"
                    if cid in seen_ids:
                        continue
                    seen_ids.add(cid)
                    merged.append({**c, "claim_id": cid})
                self._ephemeral_claims[safe_uid] = merged
                return len(merged)
            self.ensure_vault(asset_uid)
            vdir = self.vault_dir(asset_uid)
            staging_file = vdir / "staging" / RAW_CLAIMS_FILENAME
            existing = [] if replace else self.read_raw_claims(asset_uid)
            seen_ids = {str(c.get("claim_id")) for c in existing if isinstance(c, dict) and c.get("claim_id")}
            merged = list(existing)
            for c in claims or []:
                if not isinstance(c, dict):
                    continue
                cid = _text(c.get("claim_id")) or f"claim-{uuid.uuid4().hex[:10]}"
                if cid in seen_ids:
                    continue
                seen_ids.add(cid)
                merged.append({**c, "claim_id": cid})
            lines = "\n".join(json.dumps(item, ensure_ascii=False) for item in merged)
            _atomic_write_text(staging_file, (lines + "\n") if lines else "")
            return len(merged)

    def read_raw_claims(
        self,
        asset_uid: str,
        *,
        allow_disk_staging: Optional[bool] = None,
    ) -> list[dict[str, Any]]:
        if not self._effective_allow_disk_staging(allow_disk_staging):
            with _VAULT_LOCK:
                self.assert_no_plaintext_staging(asset_uid)
                safe_uid = self.vault_dir(asset_uid).name
                return [dict(c) for c in self._ephemeral_claims.get(safe_uid, [])]
        try:
            vdir = self.vault_dir(asset_uid)
        except ValueError:
            return []
        staging_file = vdir / "staging" / RAW_CLAIMS_FILENAME
        if not staging_file.is_file():
            return []
        out: list[dict[str, Any]] = []
        try:
            for line in staging_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                    if isinstance(parsed, dict):
                        out.append(parsed)
                except ValueError:
                    continue
        except OSError:
            return []
        return out

    def completed_material_digests(
        self,
        asset_uid: str,
        *,
        allow_disk_staging: Optional[bool] = None,
    ) -> set[str]:
        """Return SHA-256 digests of materials already mapped in staging (disk or in-memory)."""
        return {
            _text(c.get("material_sha256"))
            for c in self.read_raw_claims(asset_uid, allow_disk_staging=allow_disk_staging)
            if _text(c.get("material_sha256"))
        }

    def record_release(
        self,
        asset_uid: str,
        *,
        version: str,
        draft_doc: Optional[dict[str, Any]],
        asset_id: Optional[str] = None,
        sha256: Optional[str] = None,
        file_rel: Optional[str] = None,
        session: Optional[dict[str, Any]] = None,
        now: Optional[str] = None,
        allow_disk_staging: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Persist immutable ``releases/vX.Y.Z.draft.json`` and update ``project.json``."""
        with _VAULT_LOCK:
            ver_clean = _text(version).lstrip("vV") or "1.0.0"
            if not _SAFE_VERSION_RE.fullmatch(ver_clean) or ".." in ver_clean:
                raise ValueError(f"invalid release version: {version!r}")
            if not self._effective_allow_disk_staging(allow_disk_staging) or session_disallows_disk_staging(session):
                self.assert_no_plaintext_staging(asset_uid)
                safe_uid = self.vault_dir(asset_uid).name
                return {
                    "asset_uid": safe_uid,
                    "vault_dir": None,
                    "release_draft_file": None,
                    "version": ver_clean,
                    "disk_staging_disabled": True,
                    "manifest": None,
                }
            manifest = self.ensure_vault(
                asset_uid,
                asset_id=asset_id,
                title=_text(session.get("title")) if isinstance(session, dict) else None,
                domain=_text(session.get("domain")) if isinstance(session, dict) else None,
                language=_text(session.get("language")) if isinstance(session, dict) else None,
                tier=session.get("tier") if isinstance(session, dict) else None,
                draft_id=_text(session.get("draft_id")) if isinstance(session, dict) else None,
                now=now,
            )
            vdir = self.vault_dir(asset_uid)
            rel_path = vdir / "releases" / f"v{ver_clean}.draft.json"
            if isinstance(draft_doc, dict):
                _atomic_write_json(rel_path, draft_doc)

            if isinstance(session, dict):
                manifest["structure"] = {
                    "tier": int(session.get("tier") or 1),
                    "highest_question": _text(session.get("highest_question")),
                    "asset_boundaries": _text(session.get("asset_boundaries")),
                    "worldview": list(session.get("worldview") or []),
                    "value_order": list(session.get("value_order") or []),
                    "relationships": list(session.get("relationships") or []),
                    "reading_sections": list(session.get("reading_sections") or []),
                    "keywords": list(session.get("keywords") or []),
                    "summary": _text(session.get("summary")),
                }
                # Preserve voice message metadata snapshot so iteration retains playable audio context
                voice_history = [
                    {
                        "id": m.get("id"),
                        "text": m.get("text"),
                        "raw_text": m.get("raw_text"),
                        "audio_id": m.get("audio_id"),
                        "audio_duration_ms": m.get("audio_duration_ms"),
                        "created_at": m.get("created_at"),
                    }
                    for m in (session.get("messages") or [])
                    if isinstance(m, dict) and m.get("audio_id")
                ]
                if voice_history:
                    existing_vh = {
                        str(v.get("audio_id")): v
                        for v in (manifest.get("voice_history") or [])
                        if isinstance(v, dict) and v.get("audio_id")
                    }
                    for vh in voice_history:
                        existing_vh[str(vh["audio_id"])] = vh
                    manifest["voice_history"] = list(existing_vh.values())

            releases = [
                r for r in (manifest.get("releases") or [])
                if isinstance(r, dict) and _text(r.get("version")) != ver_clean
            ]
            releases.append(
                {
                    "version": ver_clean,
                    "draft_file": f"releases/v{ver_clean}.draft.json" if isinstance(draft_doc, dict) else None,
                    "asset_id": _text(asset_id) or manifest.get("asset_id"),
                    "sha256": _text(sha256) or None,
                    "library_file": _text(file_rel) or None,
                    "published_at": _now_iso(now),
                }
            )
            manifest["releases"] = releases
            manifest["current_version"] = ver_clean
            manifest["updated_at"] = _now_iso(now)
            _atomic_write_json(vdir / PROJECT_MANIFEST_NAME, manifest)
            return {
                "asset_uid": vdir.name,
                "vault_dir": str(vdir),
                "release_draft_file": str(rel_path) if rel_path.is_file() else None,
                "version": ver_clean,
                "manifest": manifest,
            }

    def read_release_draft(self, asset_uid: str, version: Optional[str] = None) -> Optional[dict[str, Any]]:
        proj = self.read_project(asset_uid)
        if not proj:
            return None
        ver = _text(version).lstrip("vV") or _text(proj.get("current_version"))
        if not ver:
            return None
        vdir = self.vault_dir(asset_uid)
        path = vdir / "releases" / f"v{ver}.draft.json"
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError, UnicodeDecodeError):
            return None


__all__ = [
    "ENV_WORKSPACES_DIR",
    "MasterVaultManager",
    "PROJECT_MANIFEST_NAME",
    "PrivateStagingBlockedError",
    "RAW_CLAIMS_FILENAME",
    "default_workspaces_root",
    "derive_asset_uid",
    "material_is_private_or_locked",
    "session_disallows_disk_staging",
    "should_allow_disk_staging",
]

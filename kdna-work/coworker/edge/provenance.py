"""Task judgment provenance and mid-task isolation for mobile companion interop.

Guarantees two invariants across mobile task dispatch, mid-task ``ask_user``
pauses, relay completion frames, and direct-body responses:

1. **Dispatch-time freeze (mid-task isolation)**:
   When a task is dispatched from a mobile companion, its effective judgment
   binding is frozen into an immutable :class:`FrozenTaskJudgmentSnapshot`
   before execution begins. Subsequent workspace switches or deactivations
   (including while the task is paused waiting on ``ask_user``) never mutate
   the running task's frozen provenance.
2. **Honest structured provenance (zero ``"legacy"`` mislabeling)**:
   Both relay completion frames (inside the sealed envelope) and direct-body
   responses emit the exact same structured ``judgment_provenance`` object::

       {
           "source_kind": "phone_selected" | "workspace_active" | "none",
           "asset_id": str | None,
           "version": str | None,
           "file_sha256": str | None,
           "judgment_ids": list[str],
       }

   Active or phone-selected tasks are never mislabeled as ``"legacy"``, and no
   judgment body text or local filesystem path leaves the desktop over the
   relay.
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ..secrets import write_private_text

SOURCE_KIND_PHONE_SELECTED = "phone_selected"
SOURCE_KIND_WORKSPACE_ACTIVE = "workspace_active"
SOURCE_KIND_NONE = "none"

VALID_SOURCE_KINDS = frozenset(
    {
        SOURCE_KIND_PHONE_SELECTED,
        SOURCE_KIND_WORKSPACE_ACTIVE,
        SOURCE_KIND_NONE,
    }
)

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_SHA256_PREFIXED_RE = re.compile(r"^sha256:[0-9a-fA-F]{64}$")
_SHA256_RAW_RE = re.compile(r"^[0-9a-fA-F]{64}$")

_MAX_ID_LEN = 256
_MAX_VERSION_LEN = 64
_MAX_JUDGMENT_IDS = 256
_ADOPTED_ALLOWED_KEYS = frozenset({"section", "index", "digest", "judgment_id"})


class JudgmentProvenanceError(ValueError):
    """Raised when a judgment provenance record violates the interop contract."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = str(code)
        self.reason = str(reason)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "error": self.reason}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean_str(value: Any, *, max_len: int) -> Optional[str]:
    if not isinstance(value, str):
        return None
    cleaned = _CONTROL_CHAR_RE.sub("", value).strip()
    if not cleaned:
        return None
    return cleaned[:max_len]


def _normalize_sha256(value: Any) -> Optional[str]:
    cleaned = _clean_str(value, max_len=80)
    if cleaned is None:
        return None
    if _SHA256_PREFIXED_RE.fullmatch(cleaned):
        return "sha256:" + cleaned.split(":", 1)[1].lower()
    if _SHA256_RAW_RE.fullmatch(cleaned):
        return "sha256:" + cleaned.lower()
    raise JudgmentProvenanceError(
        "invalid_file_sha256",
        "file_sha256 must be a valid 64-hex SHA-256 digest (optional sha256: prefix)",
    )


def _clean_judgment_ids(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise JudgmentProvenanceError(
            "invalid_judgment_ids",
            "judgment_ids must be a sequence of non-empty strings",
        )
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if len(out) >= _MAX_JUDGMENT_IDS:
            break
        jid = _clean_str(item, max_len=_MAX_ID_LEN)
        if jid and jid not in seen:
            seen.add(jid)
            out.append(jid)
    return tuple(out)


def _extract_judgment_ids_from_meta(meta: Mapping[str, Any]) -> tuple[str, ...]:
    ids: list[str] = []
    seen: set[str] = set()
    raw_ids = meta.get("judgment_ids")
    if isinstance(raw_ids, (list, tuple)):
        for item in raw_ids:
            jid = _clean_str(item, max_len=_MAX_ID_LEN)
            if jid and jid not in seen:
                seen.add(jid)
                ids.append(jid)
    raw_adopted = meta.get("adopted")
    if isinstance(raw_adopted, (list, tuple)):
        for row in raw_adopted:
            if not isinstance(row, Mapping):
                continue
            jid = _clean_str(row.get("judgment_id"), max_len=_MAX_ID_LEN)
            if jid and jid not in seen:
                seen.add(jid)
                ids.append(jid)
    return tuple(ids[:_MAX_JUDGMENT_IDS])


def _sanitize_adopted(raw: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    out: list[dict[str, Any]] = []
    for row in raw:
        if len(out) >= _MAX_JUDGMENT_IDS:
            break
        if not isinstance(row, Mapping):
            continue
        section = _clean_str(row.get("section"), max_len=64)
        index = row.get("index")
        digest = _clean_str(row.get("digest"), max_len=128)
        if not (section and type(index) is int and 1 <= index <= 10_000 and digest):
            continue
        item: dict[str, Any] = {"section": section, "index": index, "digest": digest}
        jid = _clean_str(row.get("judgment_id"), max_len=_MAX_ID_LEN)
        if jid:
            item["judgment_id"] = jid
        out.append(item)
    return tuple(out)


@dataclass(frozen=True)
class TaskJudgmentProvenance:
    """Structured provenance emitted in both relay completion frames and direct-body responses."""

    source_kind: str
    asset_id: Optional[str] = None
    version: Optional[str] = None
    file_sha256: Optional[str] = None
    judgment_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        kind = str(self.source_kind or "").strip()
        if kind == "legacy":
            raise JudgmentProvenanceError(
                "legacy_provenance_forbidden",
                "structured judgment provenance must never label tasks as 'legacy'",
            )
        if kind not in VALID_SOURCE_KINDS:
            raise JudgmentProvenanceError(
                "invalid_source_kind",
                f"source_kind must be one of {sorted(VALID_SOURCE_KINDS)} (got {kind!r})",
            )
        object.__setattr__(self, "source_kind", kind)

        if kind == SOURCE_KIND_NONE:
            object.__setattr__(self, "asset_id", None)
            object.__setattr__(self, "version", None)
            object.__setattr__(self, "file_sha256", None)
            object.__setattr__(self, "judgment_ids", ())
            return

        clean_asset_id = _clean_str(self.asset_id, max_len=_MAX_ID_LEN)
        if not clean_asset_id:
            raise JudgmentProvenanceError(
                "missing_asset_id",
                f"source_kind={kind!r} requires a non-empty asset_id",
            )
        clean_version = _clean_str(self.version, max_len=_MAX_VERSION_LEN)
        clean_sha = _normalize_sha256(self.file_sha256) if self.file_sha256 is not None else None
        clean_ids = _clean_judgment_ids(self.judgment_ids)

        object.__setattr__(self, "asset_id", clean_asset_id)
        object.__setattr__(self, "version", clean_version)
        object.__setattr__(self, "file_sha256", clean_sha)
        object.__setattr__(self, "judgment_ids", clean_ids)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_kind": self.source_kind,
            "asset_id": self.asset_id,
            "version": self.version,
            "file_sha256": self.file_sha256,
            "judgment_ids": list(self.judgment_ids),
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "TaskJudgmentProvenance":
        if not isinstance(raw, Mapping):
            raise JudgmentProvenanceError("invalid_provenance", "provenance must be a mapping")
        return cls(
            source_kind=str(raw.get("source_kind") or ""),
            asset_id=raw.get("asset_id"),
            version=raw.get("version"),
            file_sha256=raw.get("file_sha256"),
            judgment_ids=tuple(raw.get("judgment_ids") or ()),
        )


@dataclass(frozen=True)
class FrozenTaskJudgmentSnapshot:
    """Immutable dispatch-time snapshot preventing mid-task workspace drift."""

    task_id: str
    session_id: str
    frozen_at: str
    provenance: TaskJudgmentProvenance
    adopted: tuple[dict[str, Any], ...] = field(default=())

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "session_id": self.session_id,
            "frozen_at": self.frozen_at,
            "provenance": self.provenance.to_dict(),
            "adopted": [dict(row) for row in self.adopted],
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "FrozenTaskJudgmentSnapshot":
        if not isinstance(raw, Mapping):
            raise JudgmentProvenanceError("invalid_snapshot", "snapshot must be a mapping")
        task_id = _clean_str(raw.get("task_id"), max_len=128) or ""
        session_id = _clean_str(raw.get("session_id"), max_len=128) or ""
        frozen_at = _clean_str(raw.get("frozen_at"), max_len=64) or _now_iso()
        prov = TaskJudgmentProvenance.from_dict(raw.get("provenance") or {})
        adopted = _sanitize_adopted(raw.get("adopted"))
        return cls(
            task_id=task_id,
            session_id=session_id,
            frozen_at=frozen_at,
            provenance=prov,
            adopted=adopted,
        )


def _extract_sha_from_meta(meta: Mapping[str, Any]) -> Optional[str]:
    for key in ("file_sha256", "asset_sha256", "sha256", "digest"):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            return _normalize_sha256(val)
    return None


def build_judgment_provenance(
    *,
    phone_selection: Optional[Mapping[str, Any]] = None,
    workspace_active: Optional[Mapping[str, Any]] = None,
    frozen_snapshot: Optional[FrozenTaskJudgmentSnapshot] = None,
) -> TaskJudgmentProvenance:
    """Resolve authoritative task judgment provenance.

    Precedence:
    1. Already-frozen dispatch snapshot (immutable — prevents mid-task drift);
    2. Explicit mobile selection (``phone_selected`` or explicit ``none``);
    3. Workspace active judgment at dispatch (``workspace_active``);
    4. ``none``.

    Never returns ``"legacy"``.
    """
    if frozen_snapshot is not None:
        return frozen_snapshot.provenance

    if isinstance(phone_selection, Mapping) and phone_selection:
        mode = str(phone_selection.get("mode") or phone_selection.get("source_kind") or "").strip()
        if mode == SOURCE_KIND_NONE:
            return TaskJudgmentProvenance(source_kind=SOURCE_KIND_NONE)
        asset_id = _clean_str(phone_selection.get("asset_id"), max_len=_MAX_ID_LEN)
        if asset_id:
            return TaskJudgmentProvenance(
                source_kind=SOURCE_KIND_PHONE_SELECTED,
                asset_id=asset_id,
                version=_clean_str(
                    phone_selection.get("version") or phone_selection.get("asset_version"),
                    max_len=_MAX_VERSION_LEN,
                ),
                file_sha256=_extract_sha_from_meta(phone_selection),
                judgment_ids=_extract_judgment_ids_from_meta(phone_selection),
            )

    if isinstance(workspace_active, Mapping) and workspace_active:
        asset_id = _clean_str(workspace_active.get("asset_id"), max_len=_MAX_ID_LEN)
        if asset_id:
            return TaskJudgmentProvenance(
                source_kind=SOURCE_KIND_WORKSPACE_ACTIVE,
                asset_id=asset_id,
                version=_clean_str(
                    workspace_active.get("version") or workspace_active.get("asset_version"),
                    max_len=_MAX_VERSION_LEN,
                ),
                file_sha256=_extract_sha_from_meta(workspace_active),
                judgment_ids=_extract_judgment_ids_from_meta(workspace_active),
            )

    return TaskJudgmentProvenance(source_kind=SOURCE_KIND_NONE)


class TaskJudgmentIsolationRegistry:
    """Thread-safe registry freezing task-level judgment snapshots at mobile dispatch.

    Once a task's judgment snapshot is frozen at dispatch, mid-task workspace
    switches (for example while the task pauses on ``ask_user``) cannot mutate
    the running task's binding or its emitted completion provenance.
    """

    def __init__(self, path: Optional[str | Path] = None) -> None:
        self.path = Path(path).expanduser() if path else None
        self._lock = threading.RLock()
        self._snapshots: dict[str, FrozenTaskJudgmentSnapshot] = {}
        self._load()

    def _load(self) -> None:
        if not (self.path and self.path.is_file()):
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        raw_map = data.get("snapshots") if isinstance(data, dict) else None
        if not isinstance(raw_map, dict):
            return
        for task_id, entry in raw_map.items():
            try:
                snap = FrozenTaskJudgmentSnapshot.from_dict(entry)
            except JudgmentProvenanceError:
                continue
            self._snapshots[str(task_id)] = snap

    def _save(self) -> None:
        if not self.path:
            return
        payload = {
            "snapshots": {
                tid: snap.to_dict() for tid, snap in sorted(self._snapshots.items())
            }
        }
        write_private_text(
            self.path, json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False)
        )

    def freeze_at_dispatch(
        self,
        task_id: str,
        *,
        session_id: str,
        phone_selection: Optional[Mapping[str, Any]] = None,
        workspace_active: Optional[Mapping[str, Any]] = None,
        frozen_at: str = "",
    ) -> FrozenTaskJudgmentSnapshot:
        """Freeze and persist the task's dispatch-time judgment snapshot.

        Idempotent and immutable: if ``task_id`` is already frozen, returns the
        original dispatch-time snapshot unchanged so mid-task workspace switches
        can never overwrite it.
        """
        clean_tid = _clean_str(task_id, max_len=128)
        if not clean_tid:
            raise JudgmentProvenanceError("missing_task_id", "task_id is required")
        clean_sid = _clean_str(session_id, max_len=128) or ""
        with self._lock:
            existing = self._snapshots.get(clean_tid)
            if existing is not None:
                return existing
            provenance = build_judgment_provenance(
                phone_selection=phone_selection,
                workspace_active=workspace_active,
            )
            source_meta = (
                phone_selection
                if provenance.source_kind == SOURCE_KIND_PHONE_SELECTED
                else workspace_active
                if provenance.source_kind == SOURCE_KIND_WORKSPACE_ACTIVE
                else None
            )
            adopted = _sanitize_adopted((source_meta or {}).get("adopted"))
            snapshot = FrozenTaskJudgmentSnapshot(
                task_id=clean_tid,
                session_id=clean_sid,
                frozen_at=_clean_str(frozen_at, max_len=64) or _now_iso(),
                provenance=provenance,
                adopted=adopted,
            )
            self._snapshots[clean_tid] = snapshot
            self._save()
            return snapshot

    def get(self, task_id: str) -> Optional[FrozenTaskJudgmentSnapshot]:
        with self._lock:
            return self._snapshots.get(str(task_id or ""))

    def resolve_for_task(
        self,
        task_id: str,
        *,
        current_workspace_active: Optional[Mapping[str, Any]] = None,
    ) -> TaskJudgmentProvenance:
        """Return the frozen provenance if present, ignoring any mid-task workspace switch."""
        frozen = self.get(task_id)
        if frozen is not None:
            return frozen.provenance
        return build_judgment_provenance(workspace_active=current_workspace_active)

    def release(self, task_id: str) -> bool:
        with self._lock:
            removed = self._snapshots.pop(str(task_id or ""), None) is not None
            if removed:
                self._save()
            return removed


def _coerce_provenance(
    provenance: TaskJudgmentProvenance | FrozenTaskJudgmentSnapshot | Mapping[str, Any],
) -> TaskJudgmentProvenance:
    if isinstance(provenance, FrozenTaskJudgmentSnapshot):
        return provenance.provenance
    if isinstance(provenance, TaskJudgmentProvenance):
        return provenance
    if isinstance(provenance, Mapping):
        return TaskJudgmentProvenance.from_dict(provenance)
    raise JudgmentProvenanceError(
        "invalid_provenance", f"unsupported provenance type: {type(provenance).__name__}"
    )


def attach_provenance_to_relay_completion(
    frame: Mapping[str, Any],
    provenance: TaskJudgmentProvenance | FrozenTaskJudgmentSnapshot | Mapping[str, Any],
) -> dict[str, Any]:
    """Attach structured ``judgment_provenance`` to an inner relay completion frame.

    Intended to be sealed inside an HPKE ``sealed/1`` envelope so the relay
    never inspects payload fields while the mobile companion receives exact,
    non-legacy provenance immediately on task completion.
    """
    if not isinstance(frame, Mapping):
        raise JudgmentProvenanceError("invalid_frame", "completion frame must be a mapping")
    resolved = _coerce_provenance(provenance)
    out = copy.deepcopy(dict(frame))
    out["judgment_provenance"] = resolved.to_dict()
    return out


def attach_provenance_to_direct_body(
    response_payload: Mapping[str, Any],
    provenance: TaskJudgmentProvenance | FrozenTaskJudgmentSnapshot | Mapping[str, Any],
    *,
    adopted: Optional[Sequence[Mapping[str, Any]]] = None,
    include_judgment_compat: bool = False,
) -> dict[str, Any]:
    """Attach structured ``judgment_provenance`` to a direct-body response payload.

    Always emits ``judgment_provenance`` with exact schema
    ``{source_kind, asset_id, version, file_sha256, judgment_ids}``. When
    ``include_judgment_compat`` is requested and ``source_kind != "none"``,
    projects a ``judgment`` block whose ``mode`` is ``source_kind`` (never
    ``"legacy"``).
    """
    if not isinstance(response_payload, Mapping):
        raise JudgmentProvenanceError("invalid_payload", "direct body payload must be a mapping")
    resolved = _coerce_provenance(provenance)
    out = copy.deepcopy(dict(response_payload))
    out["judgment_provenance"] = resolved.to_dict()
    if include_judgment_compat and resolved.source_kind != SOURCE_KIND_NONE:
        clean_adopted = list(
            _sanitize_adopted(
                adopted
                if adopted is not None
                else provenance.adopted
                if isinstance(provenance, FrozenTaskJudgmentSnapshot)
                else ()
            )
        )
        out["judgment"] = {
            "mode": resolved.source_kind,
            "asset_id": resolved.asset_id,
            "asset_version": resolved.version,
            "file_sha256": resolved.file_sha256,
            "judgment_ids": list(resolved.judgment_ids),
            "items": clean_adopted,
        }
    return out


__all__ = [
    "FrozenTaskJudgmentSnapshot",
    "JudgmentProvenanceError",
    "SOURCE_KIND_NONE",
    "SOURCE_KIND_PHONE_SELECTED",
    "SOURCE_KIND_WORKSPACE_ACTIVE",
    "TaskJudgmentIsolationRegistry",
    "TaskJudgmentProvenance",
    "VALID_SOURCE_KINDS",
    "attach_provenance_to_direct_body",
    "attach_provenance_to_relay_completion",
    "build_judgment_provenance",
]

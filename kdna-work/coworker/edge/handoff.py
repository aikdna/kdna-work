"""Structured material-handoff envelope for mobile companion revisions.

Supports handoff of captured/revised notes and explicitly selected attachments
from a mobile companion to KDNA Work without ever silently retaining superseded
attachments in conversation history.

Envelope fields::

    {
        "schema": "kdna.material.handoff/1",
        "handoff_id": str,
        "original_text": str,
        "edited_text": str,
        "draft_text": str,
        "selected_sources": [{source_id, kind, label, sha256?, mime_type?}, ...],
        "confirmed_version": int (>= 1),
        "target_conversation_id": str | None,
        "new_conversation_only": bool,
    }

Safety invariants:

* ``new_conversation_only=True`` conflicts with a non-empty
  ``target_conversation_id`` and fails closed (``handoff_target_conflict``).
* Superseded or removed sources are rejected if smuggled into
  ``selected_sources`` and are strictly stripped during revision reconciliation.
* Stale revisions (``confirmed_version <= previous.confirmed_version``) are
  refused (``stale_handoff_version``).
* If a target conversation already holds attachments that are absent from the
  confirmed ``selected_sources``, reconciliation flags
  ``requires_new_conversation=True`` and ``history_purge_required=True`` so
  revised notes never silently keep superseded attachments in history.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Optional

MATERIAL_HANDOFF_SCHEMA = "kdna.material.handoff/1"
MAX_SELECTED_SOURCES = 64

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_SHA256_PREFIXED_RE = re.compile(r"^sha256:[0-9a-fA-F]{64}$")
_SHA256_RAW_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class MaterialHandoffError(ValueError):
    """A material handoff envelope violated schema, version, or target invariants."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = str(code)
        self.reason = str(reason)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "error": self.reason}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean_id(value: Any, *, field_name: str, max_len: int = 128) -> str:
    if not isinstance(value, str):
        raise MaterialHandoffError(f"invalid_{field_name}", f"{field_name} must be a string")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_len or _CONTROL_CHAR_RE.search(cleaned):
        raise MaterialHandoffError(
            f"invalid_{field_name}",
            f"{field_name} must be a clean non-empty string (<= {max_len} chars)",
        )
    return cleaned


def _normalize_optional_sha(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise MaterialHandoffError("invalid_source_sha256", "source sha256 must be a string")
    cleaned = value.strip()
    if _SHA256_PREFIXED_RE.fullmatch(cleaned):
        return "sha256:" + cleaned.split(":", 1)[1].lower()
    if _SHA256_RAW_RE.fullmatch(cleaned):
        return "sha256:" + cleaned.lower()
    raise MaterialHandoffError(
        "invalid_source_sha256", "source sha256 must be a 64-hex SHA-256 digest"
    )


@dataclass(frozen=True)
class HandoffSource:
    """One explicitly selected source/attachment in a confirmed material handoff."""

    source_id: str
    kind: str = "attachment"
    label: str = ""
    sha256: Optional[str] = None
    mime_type: Optional[str] = None

    def __post_init__(self) -> None:
        sid = _clean_id(self.source_id, field_name="source_id", max_len=256)
        kind = _clean_id(self.kind or "attachment", field_name="source_kind", max_len=64)
        label = _CONTROL_CHAR_RE.sub("", str(self.label or "")).strip()[:256]
        sha = _normalize_optional_sha(self.sha256)
        mime = (
            _CONTROL_CHAR_RE.sub("", str(self.mime_type)).strip()[:128]
            if isinstance(self.mime_type, str) and self.mime_type.strip()
            else None
        )
        object.__setattr__(self, "source_id", sid)
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "label", label)
        object.__setattr__(self, "sha256", sha)
        object.__setattr__(self, "mime_type", mime)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "source_id": self.source_id,
            "kind": self.kind,
            "label": self.label,
        }
        if self.sha256 is not None:
            out["sha256"] = self.sha256
        if self.mime_type is not None:
            out["mime_type"] = self.mime_type
        return out


@dataclass(frozen=True)
class MaterialHandoffEnvelope:
    """Confirmed structured material handoff envelope."""

    original_text: str
    edited_text: str
    draft_text: str
    selected_sources: tuple[HandoffSource, ...]
    confirmed_version: int
    target_conversation_id: Optional[str] = None
    new_conversation_only: bool = False
    handoff_id: str = ""
    confirmed_at: str = ""
    superseded_source_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("original_text", "edited_text", "draft_text"):
            val = getattr(self, name)
            if not isinstance(val, str):
                raise MaterialHandoffError(f"invalid_{name}", f"{name} must be a string")
        if not (self.original_text.strip() or self.edited_text.strip() or self.draft_text.strip()):
            raise MaterialHandoffError(
                "empty_handoff_text",
                "at least one of original_text, edited_text, or draft_text must be non-empty",
            )
        if isinstance(self.confirmed_version, bool) or not isinstance(self.confirmed_version, int) or self.confirmed_version < 1:
            raise MaterialHandoffError(
                "invalid_confirmed_version",
                "confirmed_version must be an integer >= 1",
            )
        if not isinstance(self.new_conversation_only, bool):
            raise MaterialHandoffError(
                "invalid_new_conversation_only",
                "new_conversation_only must be a boolean",
            )

        target_cid: Optional[str]
        if self.target_conversation_id is None or self.target_conversation_id == "":
            target_cid = None
        else:
            target_cid = _clean_id(
                self.target_conversation_id, field_name="target_conversation_id", max_len=128
            )

        if self.new_conversation_only and target_cid is not None:
            raise MaterialHandoffError(
                "handoff_target_conflict",
                "new_conversation_only=True forbids targeting an existing target_conversation_id",
            )

        hid = (
            _clean_id(self.handoff_id, field_name="handoff_id", max_len=128)
            if self.handoff_id
            else f"ho_{uuid.uuid4().hex[:16]}"
        )
        confirmed_at = (
            _clean_id(self.confirmed_at, field_name="confirmed_at", max_len=64)
            if self.confirmed_at
            else _now_iso()
        )

        # Deduplicate selected_sources preserving order.
        dedup_sources: list[HandoffSource] = []
        seen_ids: set[str] = set()
        for src in self.selected_sources:
            if not isinstance(src, HandoffSource):
                raise MaterialHandoffError("invalid_selected_sources", "selected_sources must contain HandoffSource items")
            if src.source_id not in seen_ids:
                seen_ids.add(src.source_id)
                dedup_sources.append(src)
        if len(dedup_sources) > MAX_SELECTED_SOURCES:
            raise MaterialHandoffError(
                "too_many_selected_sources",
                f"selected_sources exceeds limit of {MAX_SELECTED_SOURCES}",
            )

        superseded: list[str] = []
        sup_seen: set[str] = set()
        for sid in self.superseded_source_ids:
            clean_sid = _clean_id(sid, field_name="superseded_source_id", max_len=256)
            if clean_sid in seen_ids:
                raise MaterialHandoffError(
                    "handoff_superseded_source_rejected",
                    f"source {clean_sid!r} cannot be both selected and superseded",
                )
            if clean_sid not in sup_seen:
                sup_seen.add(clean_sid)
                superseded.append(clean_sid)

        object.__setattr__(self, "selected_sources", tuple(dedup_sources))
        object.__setattr__(self, "target_conversation_id", target_cid)
        object.__setattr__(self, "handoff_id", hid)
        object.__setattr__(self, "confirmed_at", confirmed_at)
        object.__setattr__(self, "superseded_source_ids", tuple(superseded))

    def effective_text(self) -> str:
        """Authoritative handoff text: draft_text -> edited_text -> original_text."""
        if self.draft_text.strip():
            return self.draft_text
        if self.edited_text.strip():
            return self.edited_text
        return self.original_text

    def is_revised(self) -> bool:
        return (
            self.confirmed_version > 1
            or (bool(self.edited_text.strip()) and self.edited_text != self.original_text)
            or (bool(self.draft_text.strip()) and self.draft_text != self.original_text)
        )

    def selected_source_ids(self) -> tuple[str, ...]:
        return tuple(src.source_id for src in self.selected_sources)

    def content_digest(self) -> str:
        """Canonical SHA-256 digest binding confirmed_version, effective text, and selected_sources."""
        canonical = json.dumps(
            {
                "confirmed_version": self.confirmed_version,
                "effective_text": self.effective_text(),
                "selected_sources": [s.to_dict() for s in self.selected_sources],
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        return "sha256:" + hashlib.sha256(canonical).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema": MATERIAL_HANDOFF_SCHEMA,
            "handoff_id": self.handoff_id,
            "original_text": self.original_text,
            "edited_text": self.edited_text,
            "draft_text": self.draft_text,
            "selected_sources": [s.to_dict() for s in self.selected_sources],
            "confirmed_version": self.confirmed_version,
            "target_conversation_id": self.target_conversation_id,
            "new_conversation_only": self.new_conversation_only,
            "confirmed_at": self.confirmed_at,
            "content_digest": self.content_digest(),
        }
        if self.superseded_source_ids:
            payload["superseded_source_ids"] = list(self.superseded_source_ids)
        return payload


def _parse_source(item: Any) -> HandoffSource:
    if isinstance(item, HandoffSource):
        return item
    if isinstance(item, str):
        return HandoffSource(source_id=item)
    if isinstance(item, Mapping):
        if item.get("superseded") is True or item.get("removed") is True:
            raise MaterialHandoffError(
                "handoff_superseded_source_rejected",
                f"superseded source {item.get('source_id')!r} must not appear in selected_sources",
            )
        return HandoffSource(
            source_id=item.get("source_id", ""),
            kind=str(item.get("kind") or "attachment"),
            label=str(item.get("label") or ""),
            sha256=item.get("sha256"),
            mime_type=item.get("mime_type"),
        )
    raise MaterialHandoffError(
        "invalid_selected_sources",
        f"unsupported selected_sources entry type: {type(item).__name__}",
    )


def parse_material_handoff(raw: Mapping[str, Any]) -> MaterialHandoffEnvelope:
    """Parse and strictly validate a structured material-handoff envelope."""
    if not isinstance(raw, Mapping):
        raise MaterialHandoffError("invalid_handoff", "material handoff envelope must be a mapping")
    schema = raw.get("schema")
    if schema is not None and schema != MATERIAL_HANDOFF_SCHEMA:
        raise MaterialHandoffError(
            "unsupported_handoff_schema",
            f"unsupported material handoff schema: {schema!r}",
        )
    raw_sources = raw.get("selected_sources")
    if raw_sources is None:
        raw_sources = []
    if not isinstance(raw_sources, (list, tuple)):
        raise MaterialHandoffError("invalid_selected_sources", "selected_sources must be a list")
    parsed_sources = tuple(_parse_source(item) for item in raw_sources)
    raw_superseded = raw.get("superseded_source_ids") or ()
    if not isinstance(raw_superseded, (list, tuple)):
        raise MaterialHandoffError("invalid_superseded_source_ids", "superseded_source_ids must be a list")

    return MaterialHandoffEnvelope(
        original_text=raw.get("original_text", ""),
        edited_text=raw.get("edited_text", ""),
        draft_text=raw.get("draft_text", ""),
        selected_sources=parsed_sources,
        confirmed_version=raw.get("confirmed_version"),
        target_conversation_id=raw.get("target_conversation_id"),
        new_conversation_only=raw.get("new_conversation_only", False),
        handoff_id=str(raw.get("handoff_id") or ""),
        confirmed_at=str(raw.get("confirmed_at") or ""),
        superseded_source_ids=tuple(raw_superseded),
    )


def reconcile_material_handoff(
    previous: Optional[MaterialHandoffEnvelope],
    incoming: MaterialHandoffEnvelope,
    *,
    conversation_attachments: Optional[Iterable[str]] = None,
) -> dict[str, Any]:
    """Reconcile an incoming confirmed material handoff without retaining superseded attachments.

    Guarantees:
    * Stale/replayed versions (``confirmed_version <= previous.confirmed_version``)
      are rejected by name (``stale_handoff_version``).
    * ``active_sources`` contains ONLY ``incoming.selected_sources`` — never
      merged with ``previous.selected_sources`` or ``conversation_attachments``.
    * When any previously attached source in ``previous`` or
      ``conversation_attachments`` is excluded from ``incoming.selected_sources``,
      it is recorded in ``dropped_source_ids`` and ``requires_new_conversation``
      is forced ``True`` whenever reusing ``target_conversation_id`` would
      otherwise retain superseded attachments in history.
    """
    if previous is not None and incoming.confirmed_version <= previous.confirmed_version:
        raise MaterialHandoffError(
            "stale_handoff_version",
            f"confirmed_version {incoming.confirmed_version} is not newer than "
            f"previous version {previous.confirmed_version}",
        )

    incoming_ids = list(incoming.selected_source_ids())
    incoming_set = set(incoming_ids)
    prev_ids = list(previous.selected_source_ids()) if previous is not None else []
    conv_ids = [
        str(sid).strip()
        for sid in (conversation_attachments or ())
        if isinstance(sid, str) and sid.strip()
    ]

    prior_union_ordered = list(dict.fromkeys([*prev_ids, *conv_ids, *incoming.superseded_source_ids]))
    dropped_source_ids = [sid for sid in prior_union_ordered if sid not in incoming_set]
    retained_source_ids = [sid for sid in incoming_ids if sid in set(prev_ids) | set(conv_ids)]
    added_source_ids = [sid for sid in incoming_ids if sid not in set(prev_ids) | set(conv_ids)]

    conversation_has_superseded = any(sid not in incoming_set for sid in conv_ids)
    prev_dropped = any(sid not in incoming_set for sid in prev_ids)
    history_purge_required = bool(dropped_source_ids)

    requires_new_conversation = bool(
        incoming.new_conversation_only
        or incoming.target_conversation_id is None
        or conversation_has_superseded
        or (prev_dropped and incoming.target_conversation_id is not None)
    )
    effective_target = None if requires_new_conversation else incoming.target_conversation_id

    return {
        "ok": True,
        "handoff_id": incoming.handoff_id,
        "confirmed_version": incoming.confirmed_version,
        "effective_text": incoming.effective_text(),
        "is_revised": incoming.is_revised(),
        "active_sources": [s.to_dict() for s in incoming.selected_sources],
        "active_source_ids": incoming_ids,
        "dropped_source_ids": dropped_source_ids,
        "retained_source_ids": retained_source_ids,
        "added_source_ids": added_source_ids,
        "target_conversation_id": effective_target,
        "requested_target_conversation_id": incoming.target_conversation_id,
        "new_conversation_only": incoming.new_conversation_only,
        "requires_new_conversation": requires_new_conversation,
        "history_purge_required": history_purge_required,
        "handoff": incoming.to_dict(),
    }


class MaterialHandoffTracker:
    """In-memory tracker enforcing monotonic ``confirmed_version`` and zero stale attachment retention."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._latest: dict[str, MaterialHandoffEnvelope] = {}

    def latest(self, handoff_id: str) -> Optional[MaterialHandoffEnvelope]:
        with self._lock:
            return self._latest.get(str(handoff_id or ""))

    def accept(
        self,
        raw: MaterialHandoffEnvelope | Mapping[str, Any],
        *,
        conversation_attachments: Optional[Iterable[str]] = None,
    ) -> dict[str, Any]:
        envelope = raw if isinstance(raw, MaterialHandoffEnvelope) else parse_material_handoff(raw)
        with self._lock:
            previous = self._latest.get(envelope.handoff_id)
            result = reconcile_material_handoff(
                previous,
                envelope,
                conversation_attachments=conversation_attachments,
            )
            self._latest[envelope.handoff_id] = envelope
            return result


__all__ = [
    "HandoffSource",
    "MATERIAL_HANDOFF_SCHEMA",
    "MAX_SELECTED_SOURCES",
    "MaterialHandoffEnvelope",
    "MaterialHandoffError",
    "MaterialHandoffTracker",
    "parse_material_handoff",
    "reconcile_material_handoff",
]

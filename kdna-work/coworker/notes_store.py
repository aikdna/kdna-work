"""Fragmented Notes Store — immutable ``original_text``, domains, and atomic undo.

Persists fragmented thoughts, quotes, and distilled conversation notes at
``<state_dir>/notes/index.json`` using atomic ``0o600`` writes.

Hard invariants:
* ``original_text`` is immutable once captured; editing a note updates ``text``
  ONLY and never alters ``original_text``.
* Privacy firewall excludes ``withdrawn_at`` or ``protected`` notes from
  automated AI organization and extraction.
* ``apply_organization_batch`` executes all new domain creations and note
  reassignments in a single atomic commit and returns a reversible
  ``NoteOrganizationUndoReceipt`` consumed by ``undo_organization``.
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Optional, Sequence

from .memory.bitemporal import check_asi06_safety, now_iso
from .secrets import state_dir as default_state_dir

NOTES_DIRNAME = "notes"
NOTES_FILENAME = "index.json"
SCHEMA_VERSION = 1

VALID_NOTE_KINDS = frozenset({"fragment", "distilled", "quote"})
VALID_NOTE_ORIGINS = frozenset({"quick_capture", "notes_view", "distill", "chat"})
MAX_NOTE_CHARS = 12_000
MAX_DOMAIN_NAME_CHARS = 48
MAX_UNDO_RECEIPTS = 30


def normalize_domain_name(name: str) -> str:
    if not isinstance(name, str):
        return ""
    collapsed = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", name.strip()))
    return collapsed.lower()


def _clean_multiline(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    if path.is_symlink():
        raise OSError(f"refusing to write through symlink: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink():
        raise OSError(f"refusing to write under symlink dir: {path.parent}")
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class NotesStore:
    """Thread-safe atomic store for Fragmented Notes, NoteDomains, and Undo receipts."""

    def __init__(self, state_dir: Optional[str | Path] = None) -> None:
        self.state_dir = (
            Path(state_dir).expanduser()
            if state_dir is not None
            else default_state_dir()
        )
        self.notes_dir = self.state_dir / NOTES_DIRNAME
        self.path = self.notes_dir / NOTES_FILENAME
        self._lock = threading.RLock()

    def _empty_state(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "updated_at": now_iso(),
            "domains": [],
            "notes": [],
            "undo_receipts": [],
        }

    def _read_locked(self) -> dict[str, Any]:
        if not self.path.is_file():
            return self._empty_state()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            return self._empty_state()
        if not isinstance(data, dict):
            return self._empty_state()
        return {
            "schema_version": SCHEMA_VERSION,
            "updated_at": str(data.get("updated_at") or now_iso()),
            "domains": [
                self._normalize_domain(d)
                for d in (data.get("domains") or [])
                if isinstance(d, dict) and d.get("id")
            ],
            "notes": [
                self._normalize_note(n)
                for n in (data.get("notes") or [])
                if isinstance(n, dict) and n.get("id")
            ],
            "undo_receipts": [
                dict(r)
                for r in (data.get("undo_receipts") or [])
                if isinstance(r, dict) and (r.get("receipt_id") or r.get("id"))
            ],
        }

    def _write_locked(self, state: dict[str, Any]) -> None:
        state["schema_version"] = SCHEMA_VERSION
        state["updated_at"] = now_iso()
        _atomic_write_json(self.path, state)

    @staticmethod
    def _normalize_domain(raw: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": str(raw.get("id") or f"ndom-{uuid.uuid4().hex[:10]}"),
            "name": str(raw.get("name") or "").strip(),
            "aligned_asset_id": str(raw["aligned_asset_id"]).strip()
            if raw.get("aligned_asset_id")
            else None,
            "created_at": str(raw.get("created_at") or now_iso()),
        }

    @staticmethod
    def _normalize_note(raw: dict[str, Any]) -> dict[str, Any]:
        text = str(raw.get("text") or "")
        orig = raw.get("original_text")
        if not isinstance(orig, str) or not orig:
            orig = text
        kind = str(raw.get("kind") or "fragment").strip().lower()
        if kind not in VALID_NOTE_KINDS:
            kind = "fragment"
        origin = str(raw.get("origin") or "notes_view").strip().lower()
        if origin not in VALID_NOTE_ORIGINS:
            origin = "notes_view"
        created = str(raw.get("created_at") or now_iso())
        out: dict[str, Any] = {
            "id": str(raw.get("id") or f"note-{uuid.uuid4().hex[:12]}"),
            "text": text,
            "original_text": orig,
            "domain_id": str(raw["domain_id"]).strip() if raw.get("domain_id") else None,
            "kind": kind,
            "origin": origin,
            "created_at": created,
            "updated_at": str(raw.get("updated_at") or created),
            "withdrawn_at": str(raw["withdrawn_at"]) if raw.get("withdrawn_at") else None,
        }
        if raw.get("source_conversation_id"):
            out["source_conversation_id"] = str(raw["source_conversation_id"]).strip()
        if raw.get("protected") is True:
            out["protected"] = True
        return out

    @staticmethod
    def _enrich_domains(
        domains: Sequence[dict[str, Any]], notes: Sequence[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        counts: dict[str, int] = {}
        for n in notes:
            if n.get("withdrawn_at"):
                continue
            did = n.get("domain_id")
            if did:
                counts[did] = counts.get(did, 0) + 1
        enriched: list[dict[str, Any]] = []
        for d in domains:
            item = copy.deepcopy(d)
            item["note_count"] = counts.get(item["id"], 0)
            enriched.append(item)
        return enriched

    # -- Notes CRUD ---------------------------------------------------------

    def list_notes(
        self,
        *,
        domain_id: Optional[str] = None,
        q: Optional[str] = None,
        unfiled_only: bool = False,
        include_withdrawn: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            state = self._read_locked()
            all_notes = state["notes"]
            domains = self._enrich_domains(state["domains"], all_notes)

            did_filter = str(domain_id).strip() if domain_id else None
            query = str(q or "").strip().lower()

            filtered: list[dict[str, Any]] = []
            for n in all_notes:
                if n.get("withdrawn_at") and not include_withdrawn:
                    continue
                if unfiled_only and n.get("domain_id") is not None:
                    continue
                if did_filter is not None and not unfiled_only and n.get("domain_id") != did_filter:
                    continue
                if query:
                    hay = f"{n.get('text', '')}\n{n.get('original_text', '')}".lower()
                    if query not in hay:
                        continue
                filtered.append(copy.deepcopy(n))

            filtered.sort(key=lambda x: x.get("created_at") or "", reverse=True)
            return {
                "ok": True,
                "notes": filtered,
                "domains": domains,
            }

    def get_note(self, note_id: str) -> Optional[dict[str, Any]]:
        nid = str(note_id or "").strip()
        if not nid:
            return None
        with self._lock:
            for n in self._read_locked()["notes"]:
                if n["id"] == nid:
                    return copy.deepcopy(n)
        return None

    def create_note(
        self,
        text: str,
        *,
        domain_id: Optional[str] = None,
        kind: str = "fragment",
        origin: str = "notes_view",
        source_conversation_id: Optional[str] = None,
        protected: bool = False,
    ) -> dict[str, Any]:
        cleaned = _clean_multiline(text)
        if not cleaned:
            return {"ok": False, "code": "NOTE_TEXT_REQUIRED", "error": "note text must be non-empty"}
        if len(cleaned) > MAX_NOTE_CHARS:
            return {
                "ok": False,
                "code": "NOTE_TEXT_TOO_LONG",
                "error": f"note text exceeds {MAX_NOTE_CHARS} characters",
            }
        norm_kind = str(kind or "fragment").strip().lower()
        if norm_kind not in VALID_NOTE_KINDS:
            norm_kind = "fragment"
        norm_origin = str(origin or "notes_view").strip().lower()
        if norm_origin not in VALID_NOTE_ORIGINS:
            norm_origin = "notes_view"

        with self._lock:
            state = self._read_locked()
            resolved_domain_id: Optional[str] = None
            if domain_id is not None and str(domain_id).strip():
                cand_did = str(domain_id).strip()
                if not any(d["id"] == cand_did for d in state["domains"]):
                    return {
                        "ok": False,
                        "code": "NOTE_DOMAIN_NOT_FOUND",
                        "error": f"domain {cand_did!r} not found",
                    }
                resolved_domain_id = cand_did

            now = now_iso()
            note: dict[str, Any] = {
                "id": f"note-{uuid.uuid4().hex[:12]}",
                "text": cleaned,
                "original_text": cleaned,  # IMMUTABLE original capture
                "domain_id": resolved_domain_id,
                "kind": norm_kind,
                "origin": norm_origin,
                "created_at": now,
                "updated_at": now,
                "withdrawn_at": None,
            }
            if source_conversation_id:
                note["source_conversation_id"] = str(source_conversation_id).strip()
            if protected:
                note["protected"] = True

            state["notes"].append(note)
            self._write_locked(state)
            return {"ok": True, "note": copy.deepcopy(note)}

    def update_note(
        self,
        note_id: str,
        *,
        text: Optional[str] = None,
        domain_id: Any = ...,
        kind: Optional[str] = None,
        withdraw: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Update mutable fields of a note; NEVER mutates ``original_text``."""
        nid = str(note_id or "").strip()
        with self._lock:
            state = self._read_locked()
            target = None
            for n in state["notes"]:
                if n["id"] == nid:
                    target = n
                    break
            if target is None:
                return {"ok": False, "code": "NOTE_NOT_FOUND", "error": f"note {nid!r} not found"}

            if text is not None:
                cleaned = _clean_multiline(text)
                if not cleaned:
                    return {
                        "ok": False,
                        "code": "NOTE_TEXT_REQUIRED",
                        "error": "note text must be non-empty",
                    }
                if len(cleaned) > MAX_NOTE_CHARS:
                    return {
                        "ok": False,
                        "code": "NOTE_TEXT_TOO_LONG",
                        "error": f"note text exceeds {MAX_NOTE_CHARS} characters",
                    }
                target["text"] = cleaned
                # INVARIANT: target["original_text"] is strictly immutable!

            if domain_id is not ...:
                if domain_id is None or str(domain_id).strip() == "":
                    target["domain_id"] = None
                else:
                    cand_did = str(domain_id).strip()
                    if not any(d["id"] == cand_did for d in state["domains"]):
                        return {
                            "ok": False,
                            "code": "NOTE_DOMAIN_NOT_FOUND",
                            "error": f"domain {cand_did!r} not found",
                        }
                    target["domain_id"] = cand_did

            if kind is not None:
                norm_kind = str(kind).strip().lower()
                if norm_kind not in VALID_NOTE_KINDS:
                    return {
                        "ok": False,
                        "code": "NOTE_KIND_INVALID",
                        "error": f"kind must be one of {sorted(VALID_NOTE_KINDS)}",
                    }
                target["kind"] = norm_kind

            if withdraw is True:
                target["withdrawn_at"] = now_iso()
            elif withdraw is False:
                target["withdrawn_at"] = None

            target["updated_at"] = now_iso()
            self._write_locked(state)
            return {"ok": True, "note": copy.deepcopy(target)}

    def delete_note(self, note_id: str) -> dict[str, Any]:
        nid = str(note_id or "").strip()
        with self._lock:
            state = self._read_locked()
            before = len(state["notes"])
            state["notes"] = [n for n in state["notes"] if n["id"] != nid]
            if len(state["notes"]) == before:
                return {"ok": False, "code": "NOTE_NOT_FOUND", "error": f"note {nid!r} not found"}
            self._write_locked(state)
            return {"ok": True, "deleted_id": nid}

    # -- Domains CRUD -------------------------------------------------------

    def list_domains(self) -> list[dict[str, Any]]:
        with self._lock:
            state = self._read_locked()
            return self._enrich_domains(state["domains"], state["notes"])

    def create_domain(
        self,
        name: str,
        *,
        aligned_asset_id: Optional[str] = None,
    ) -> dict[str, Any]:
        cleaned = str(name or "").strip()
        if not cleaned or len(cleaned) > MAX_DOMAIN_NAME_CHARS:
            return {
                "ok": False,
                "code": "NOTE_DOMAIN_NAME_INVALID",
                "error": f"domain name must be 1..{MAX_DOMAIN_NAME_CHARS} characters",
            }
        safe, reason = check_asi06_safety(cleaned)
        if not safe:
            return {
                "ok": False,
                "code": "NOTE_DOMAIN_FIREWALL_REJECTED",
                "error": f"domain name rejected by OWASP ASI06 firewall: {reason}",
            }
        norm = normalize_domain_name(cleaned)
        with self._lock:
            state = self._read_locked()
            for existing in state["domains"]:
                if normalize_domain_name(existing["name"]) == norm:
                    return {
                        "ok": False,
                        "code": "NOTE_DOMAIN_DUPLICATE",
                        "error": f"a domain named {cleaned!r} already exists",
                        "existing_id": existing["id"],
                    }
            domain = {
                "id": f"ndom-{uuid.uuid4().hex[:10]}",
                "name": cleaned,
                "aligned_asset_id": str(aligned_asset_id).strip()
                if aligned_asset_id
                else None,
                "created_at": now_iso(),
            }
            state["domains"].append(domain)
            self._write_locked(state)
            enriched = copy.deepcopy(domain)
            enriched["note_count"] = 0
            return {"ok": True, "domain": enriched}

    def update_domain(
        self,
        domain_id: str,
        *,
        name: Optional[str] = None,
        aligned_asset_id: Any = ...,
    ) -> dict[str, Any]:
        did = str(domain_id or "").strip()
        with self._lock:
            state = self._read_locked()
            target = None
            for d in state["domains"]:
                if d["id"] == did:
                    target = d
                    break
            if target is None:
                return {
                    "ok": False,
                    "code": "NOTE_DOMAIN_NOT_FOUND",
                    "error": f"domain {did!r} not found",
                }
            if name is not None:
                cleaned = str(name).strip()
                if not cleaned or len(cleaned) > MAX_DOMAIN_NAME_CHARS:
                    return {
                        "ok": False,
                        "code": "NOTE_DOMAIN_NAME_INVALID",
                        "error": f"domain name must be 1..{MAX_DOMAIN_NAME_CHARS} characters",
                    }
                safe, reason = check_asi06_safety(cleaned)
                if not safe:
                    return {
                        "ok": False,
                        "code": "NOTE_DOMAIN_FIREWALL_REJECTED",
                        "error": f"domain name rejected by OWASP ASI06 firewall: {reason}",
                    }
                norm = normalize_domain_name(cleaned)
                for other in state["domains"]:
                    if other["id"] != did and normalize_domain_name(other["name"]) == norm:
                        return {
                            "ok": False,
                            "code": "NOTE_DOMAIN_DUPLICATE",
                            "error": f"a domain named {cleaned!r} already exists",
                        }
                target["name"] = cleaned
            if aligned_asset_id is not ...:
                target["aligned_asset_id"] = (
                    str(aligned_asset_id).strip() if aligned_asset_id else None
                )
            self._write_locked(state)
            enriched = self._enrich_domains([target], state["notes"])[0]
            return {"ok": True, "domain": enriched}

    def delete_domain(self, domain_id: str) -> dict[str, Any]:
        """Delete domain and safely return its notes to unfiled (``domain_id = None``)."""
        did = str(domain_id or "").strip()
        with self._lock:
            state = self._read_locked()
            before = len(state["domains"])
            state["domains"] = [d for d in state["domains"] if d["id"] != did]
            if len(state["domains"]) == before:
                return {
                    "ok": False,
                    "code": "NOTE_DOMAIN_NOT_FOUND",
                    "error": f"domain {did!r} not found",
                }
            unfiled_ids: list[str] = []
            now = now_iso()
            for n in state["notes"]:
                if n.get("domain_id") == did:
                    n["domain_id"] = None
                    n["updated_at"] = now
                    unfiled_ids.append(n["id"])
            self._write_locked(state)
            return {
                "ok": True,
                "deleted_id": did,
                "unfiled_note_ids": unfiled_ids,
            }

    # -- Privacy-filtered eligibility ---------------------------------------

    def eligible_notes_for_organization(
        self,
        *,
        note_ids: Optional[Sequence[str]] = None,
        limit: int = 60,
    ) -> list[dict[str, Any]]:
        """Privacy firewall: strictly excludes withdrawn & protected notes."""
        with self._lock:
            state = self._read_locked()
            allowed_ids = {str(x).strip() for x in note_ids if str(x).strip()} if note_ids else None
            out: list[dict[str, Any]] = []
            for n in state["notes"]:
                if n.get("withdrawn_at"):
                    continue
                if n.get("protected") is True:
                    continue
                if allowed_ids is not None:
                    if n["id"] not in allowed_ids:
                        continue
                else:
                    if n.get("domain_id") is not None:
                        continue
                out.append(copy.deepcopy(n))
            out.sort(key=lambda x: x.get("created_at") or "", reverse=True)
            return out[: max(0, int(limit))]

    # -- Atomic Organization Batch & Reverse Undo ---------------------------

    def apply_organization_batch(
        self,
        *,
        existing_assignments: Optional[Sequence[dict[str, Any]]] = None,
        new_domains: Optional[Sequence[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Atomically create accepted domains and assign notes; returns Undo receipt."""
        with self._lock:
            state = self._read_locked()
            domains_by_id = {d["id"]: d for d in state["domains"]}
            domains_by_norm = {
                normalize_domain_name(d["name"]): d for d in state["domains"]
            }
            notes_by_id = {n["id"]: n for n in state["notes"]}

            now = now_iso()
            created_domain_ids: list[str] = []
            previous_assignments: dict[str, Optional[str]] = {}
            planned_moves: dict[str, str] = {}

            # 1. Resolve existing domain assignments
            for row in existing_assignments or []:
                if not isinstance(row, dict):
                    continue
                did = str(row.get("domain_id") or "").strip()
                if did not in domains_by_id:
                    continue
                for raw_nid in row.get("note_ids") or []:
                    nid = str(raw_nid or "").strip()
                    note = notes_by_id.get(nid)
                    if note is None or note.get("withdrawn_at") or note.get("protected"):
                        continue
                    planned_moves[nid] = did

            # 2. Resolve new domains (Existing-First collision merge enforced atomically!)
            for row in new_domains or []:
                if not isinstance(row, dict):
                    continue
                name = str(row.get("name") or "").strip()
                if not name or len(name) > MAX_DOMAIN_NAME_CHARS:
                    continue
                safe, _reason = check_asi06_safety(name)
                if not safe:
                    continue
                valid_nids = [
                    str(nid).strip()
                    for nid in (row.get("note_ids") or [])
                    if str(nid).strip() in notes_by_id
                    and not notes_by_id[str(nid).strip()].get("withdrawn_at")
                    and not notes_by_id[str(nid).strip()].get("protected")
                ]
                if not valid_nids:
                    continue
                norm = normalize_domain_name(name)
                if norm in domains_by_norm:
                    target_did = domains_by_norm[norm]["id"]
                else:
                    aligned = (
                        str(row["aligned_asset_id"]).strip()
                        if row.get("aligned_asset_id")
                        else None
                    )
                    new_dom = {
                        "id": f"ndom-{uuid.uuid4().hex[:10]}",
                        "name": name,
                        "aligned_asset_id": aligned,
                        "created_at": now,
                    }
                    state["domains"].append(new_dom)
                    domains_by_id[new_dom["id"]] = new_dom
                    domains_by_norm[norm] = new_dom
                    created_domain_ids.append(new_dom["id"])
                    target_did = new_dom["id"]
                for nid in valid_nids:
                    planned_moves[nid] = target_did

            # 3. Apply note reassignments atomically, recording exact previous_domain_id
            for nid, target_did in planned_moves.items():
                note = notes_by_id[nid]
                if note.get("domain_id") == target_did:
                    continue
                previous_assignments[nid] = note.get("domain_id")
                note["domain_id"] = target_did
                note["updated_at"] = now

            receipt_id = f"undo-{uuid.uuid4().hex[:12]}"
            receipt = {
                "receipt_id": receipt_id,
                "id": receipt_id,
                "applied_at": now,
                "created_domain_ids": created_domain_ids,
                "previous_assignments": [
                    {"note_id": nid, "previous_domain_id": prev}
                    for nid, prev in previous_assignments.items()
                ],
                "moved_note_count": len(previous_assignments),
                "created_domain_count": len(created_domain_ids),
                "undone": False,
            }
            receipts = state.setdefault("undo_receipts", [])
            receipts.insert(0, receipt)
            if len(receipts) > MAX_UNDO_RECEIPTS:
                del receipts[MAX_UNDO_RECEIPTS:]

            self._write_locked(state)
            enriched_domains = self._enrich_domains(state["domains"], state["notes"])
            active_notes = sorted(
                [copy.deepcopy(n) for n in state["notes"] if not n.get("withdrawn_at")],
                key=lambda x: x.get("created_at") or "",
                reverse=True,
            )
            return {
                "ok": True,
                "receipt": {
                    "receipt_id": receipt_id,
                    "id": receipt_id,
                    "applied_at": now,
                    "created_domain_ids": list(created_domain_ids),
                    "moved_note_count": len(previous_assignments),
                    "created_domain_count": len(created_domain_ids),
                },
                "notes": active_notes,
                "domains": enriched_domains,
            }

    def undo_organization(self, receipt_id: str) -> dict[str, Any]:
        """Atomically reverse one ``apply_organization_batch`` transaction."""
        rid = str(receipt_id or "").strip()
        with self._lock:
            state = self._read_locked()
            target = None
            for r in state.get("undo_receipts") or []:
                if r.get("receipt_id") == rid or r.get("id") == rid:
                    target = r
                    break
            if target is None:
                return {
                    "ok": False,
                    "code": "NOTES_UNDO_NOT_FOUND",
                    "error": f"undo receipt {rid!r} not found",
                }
            if target.get("undone") is True:
                return {
                    "ok": False,
                    "code": "NOTES_UNDO_ALREADY_APPLIED",
                    "error": f"undo receipt {rid!r} has already been undone",
                }

            now = now_iso()
            notes_by_id = {n["id"]: n for n in state["notes"]}
            created_set = set(target.get("created_domain_ids") or [])
            remaining_domain_ids = {
                d["id"] for d in state["domains"] if d["id"] not in created_set
            }

            restored_count = 0
            for entry in target.get("previous_assignments") or []:
                nid = entry.get("note_id")
                prev_did = entry.get("previous_domain_id")
                note = notes_by_id.get(nid)
                if note is None:
                    continue
                # Restore previous domain if it still exists, else unfiled
                note["domain_id"] = (
                    prev_did if (prev_did and prev_did in remaining_domain_ids) else None
                )
                note["updated_at"] = now
                restored_count += 1

            # Any note that was manually placed in a soon-to-be-removed domain becomes unfiled
            for note in state["notes"]:
                if note.get("domain_id") in created_set:
                    note["domain_id"] = None
                    note["updated_at"] = now

            removed_domain_ids = [
                d["id"] for d in state["domains"] if d["id"] in created_set
            ]
            state["domains"] = [
                d for d in state["domains"] if d["id"] not in created_set
            ]
            target["undone"] = True
            target["undone_at"] = now

            self._write_locked(state)
            enriched_domains = self._enrich_domains(state["domains"], state["notes"])
            active_notes = sorted(
                [copy.deepcopy(n) for n in state["notes"] if not n.get("withdrawn_at")],
                key=lambda x: x.get("created_at") or "",
                reverse=True,
            )
            return {
                "ok": True,
                "receipt_id": rid,
                "restored_note_count": restored_count,
                "removed_domain_ids": removed_domain_ids,
                "notes": active_notes,
                "domains": enriched_domains,
            }

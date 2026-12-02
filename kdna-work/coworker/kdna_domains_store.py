"""F5 — Persistent local store for KDNA Domains.

Stores user domain groupings in ``<state_dir>/kdna_domains.json`` using atomic
same-directory temp file + ``fsync`` + ``os.replace`` so domains, sources, and
bound document/asset IDs survive app reloads and cold restarts cleanly.
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .secrets import state_dir as default_state_dir

DOMAINS_FILENAME = "kdna_domains.json"
DOMAINS_SCHEMA_VERSION = 1
VALID_SOURCE_KINDS = frozenset({"folder", "file", "link"})
DOMAIN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _normalized_name(name: str) -> str:
    collapsed = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", name.strip()))
    return collapsed.lower()


def _dedupe_strings(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        text = _text(item)
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _validate_sources(raw_sources: Any) -> tuple[Optional[list[dict[str, str]]], Optional[dict[str, Any]]]:
    if raw_sources is None:
        return [], None
    if not isinstance(raw_sources, list):
        return None, {
            "ok": False,
            "code": "KDNA_DOMAIN_SOURCES_INVALID",
            "error": "sources must be a list",
        }
    cleaned: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw_sources):
        if not isinstance(item, dict):
            return None, {
                "ok": False,
                "code": "KDNA_DOMAIN_SOURCES_INVALID",
                "error": f"sources[{index}] must be an object",
            }
        name = _text(item.get("name"))
        location = _text(item.get("location"))
        kind = _text(item.get("kind")) or "folder"
        if not name or not location:
            return None, {
                "ok": False,
                "code": "KDNA_DOMAIN_SOURCE_INCOMPLETE",
                "error": f"sources[{index}] requires non-empty name and location",
            }
        if kind not in VALID_SOURCE_KINDS:
            return None, {
                "ok": False,
                "code": "KDNA_DOMAIN_SOURCE_KIND_INVALID",
                "error": f"sources[{index}].kind must be one of {sorted(VALID_SOURCE_KINDS)}",
            }
        source_id = _text(item.get("id")) or f"source-{uuid.uuid4().hex[:10]}"
        while source_id in seen_ids:
            source_id = f"source-{uuid.uuid4().hex[:10]}"
        seen_ids.add(source_id)
        cleaned.append({
            "id": source_id,
            "kind": kind,
            "name": name,
            "location": location,
        })
    return cleaned, None


class KdnaDomainsStore:
    """Thread-safe atomic JSON store for KDNA Domains under ``state_dir``."""

    def __init__(self, state_dir: Optional[str | Path] = None) -> None:
        self.state_dir = Path(state_dir).expanduser() if state_dir is not None else default_state_dir()
        self.path = self.state_dir / DOMAINS_FILENAME
        self._lock = threading.RLock()

    def _read_raw(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"schema_version": DOMAINS_SCHEMA_VERSION, "domains": []}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            raise ValueError(f"corrupt domains store: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("domains"), list):
            raise ValueError("corrupt domains store: missing domains list")
        return data

    def _write_atomic(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": DOMAINS_SCHEMA_VERSION,
            "updated_at": _now_iso(),
            "domains": data.get("domains", []),
        }
        tmp_path = self.path.with_name(f".{DOMAINS_FILENAME}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
        encoded = json.dumps(payload, ensure_ascii=False, indent=2)
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    @staticmethod
    def _normalize_record(raw: dict[str, Any]) -> dict[str, Any]:
        doc_ids = _dedupe_strings(raw.get("documentIds"))
        asset_ids = _dedupe_strings(raw.get("assetIds"))
        record: dict[str, Any] = {
            "id": _text(raw.get("id")),
            "name": _text(raw.get("name")),
            "focus": _text(raw.get("focus")),
            "sources": copy.deepcopy(raw.get("sources") if isinstance(raw.get("sources"), list) else []),
            "documentIds": doc_ids,
            "assetIds": asset_ids,
            "created_at": _text(raw.get("created_at")),
            "updated_at": _text(raw.get("updated_at")),
        }
        if raw.get("example") is True:
            record["example"] = True
        return record

    def list_domains(self) -> list[dict[str, Any]]:
        with self._lock:
            data = self._read_raw()
            return [
                self._normalize_record(item)
                for item in data.get("domains", [])
                if isinstance(item, dict) and _text(item.get("id"))
            ]

    def get_domain(self, domain_id: str) -> Optional[dict[str, Any]]:
        did = _text(domain_id)
        if not did:
            return None
        with self._lock:
            for item in self.list_domains():
                if item["id"] == did:
                    return item
        return None

    def create_domain(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return {"ok": False, "code": "KDNA_DOMAIN_INVALID", "error": "domain payload must be an object"}
        name = _text(payload.get("name"))
        if not name:
            return {"ok": False, "code": "KDNA_DOMAIN_NAME_REQUIRED", "error": "domain name is required"}
        sources, source_err = _validate_sources(payload.get("sources"))
        if source_err is not None:
            return source_err

        now = _now_iso()
        with self._lock:
            data = self._read_raw()
            domains = [self._normalize_record(item) for item in data.get("domains", []) if isinstance(item, dict)]
            norm = _normalized_name(name)
            if any(_normalized_name(d["name"]) == norm for d in domains):
                return {
                    "ok": False,
                    "code": "KDNA_DOMAIN_DUPLICATE",
                    "error": f"a domain named {name!r} already exists",
                }
            raw_id = payload.get("id")
            if raw_id is not None and (not isinstance(raw_id, str) or (raw_id.strip() and not DOMAIN_ID_RE.fullmatch(raw_id.strip()))):
                return {
                    "ok": False,
                    "code": "KDNA_DOMAIN_ID_INVALID",
                    "error": "domain id must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$",
                }
            requested_id = _text(raw_id)
            existing_ids = {d["id"] for d in domains}
            domain_id = requested_id if requested_id and requested_id not in existing_ids else f"domain-{uuid.uuid4().hex[:12]}"
            record: dict[str, Any] = {
                "id": domain_id,
                "name": name,
                "focus": _text(payload.get("focus")),
                "sources": sources or [],
                "documentIds": _dedupe_strings(payload.get("documentIds")),
                "assetIds": _dedupe_strings(payload.get("assetIds")),
                "created_at": now,
                "updated_at": now,
            }
            if payload.get("example") is True:
                record["example"] = True
            domains.append(record)
            self._write_atomic({"domains": domains})
            return {"ok": True, "domain": copy.deepcopy(record), "domains": copy.deepcopy(domains)}

    def update_domain(self, domain_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        did = _text(domain_id)
        if not did:
            return {"ok": False, "code": "KDNA_DOMAIN_NOT_FOUND", "error": "domain_id is required"}
        if not isinstance(payload, dict):
            return {"ok": False, "code": "KDNA_DOMAIN_INVALID", "error": "domain payload must be an object"}

        with self._lock:
            data = self._read_raw()
            domains = [self._normalize_record(item) for item in data.get("domains", []) if isinstance(item, dict)]
            index = next((idx for idx, item in enumerate(domains) if item["id"] == did), None)
            if index is None:
                return {"ok": False, "code": "KDNA_DOMAIN_NOT_FOUND", "error": f"domain {did} not found"}

            current = domains[index]
            name = _text(payload.get("name")) if "name" in payload else current["name"]
            if not name:
                return {"ok": False, "code": "KDNA_DOMAIN_NAME_REQUIRED", "error": "domain name is required"}
            norm = _normalized_name(name)
            if any(item["id"] != did and _normalized_name(item["name"]) == norm for item in domains):
                return {
                    "ok": False,
                    "code": "KDNA_DOMAIN_DUPLICATE",
                    "error": f"a domain named {name!r} already exists",
                }
            if "sources" in payload:
                sources, source_err = _validate_sources(payload.get("sources"))
                if source_err is not None:
                    return source_err
            else:
                sources = current["sources"]

            updated: dict[str, Any] = {
                "id": did,
                "name": name,
                "focus": _text(payload.get("focus")) if "focus" in payload else current["focus"],
                "sources": sources if sources is not None else [],
                "documentIds": (
                    _dedupe_strings(payload.get("documentIds"))
                    if "documentIds" in payload
                    else current["documentIds"]
                ),
                "assetIds": (
                    _dedupe_strings(payload.get("assetIds"))
                    if "assetIds" in payload
                    else current["assetIds"]
                ),
                "created_at": current["created_at"] or _now_iso(),
                "updated_at": _now_iso(),
            }
            if payload.get("example") is True or (current.get("example") is True and payload.get("example") is not False):
                updated["example"] = True

            domains[index] = updated
            self._write_atomic({"domains": domains})
            return {"ok": True, "domain": copy.deepcopy(updated), "domains": copy.deepcopy(domains)}

    def delete_domain(self, domain_id: str) -> dict[str, Any]:
        did = _text(domain_id)
        if not did:
            return {"ok": False, "code": "KDNA_DOMAIN_NOT_FOUND", "error": "domain_id is required"}
        with self._lock:
            data = self._read_raw()
            domains = [self._normalize_record(item) for item in data.get("domains", []) if isinstance(item, dict)]
            remaining = [item for item in domains if item["id"] != did]
            if len(remaining) == len(domains):
                return {"ok": False, "code": "KDNA_DOMAIN_NOT_FOUND", "error": f"domain {did} not found"}
            self._write_atomic({"domains": remaining})
            return {"ok": True, "deleted_id": did, "domains": copy.deepcopy(remaining)}

    def bind_assets(self, domain_id: str, asset_ids: list[str], *, replace: bool = False) -> dict[str, Any]:
        did = _text(domain_id)
        if not did:
            return {"ok": False, "code": "KDNA_DOMAIN_NOT_FOUND", "error": "domain_id is required"}
        if not isinstance(asset_ids, list):
            return {"ok": False, "code": "KDNA_DOMAIN_ASSETS_INVALID", "error": "asset_ids must be a list"}
        cleaned_ids = _dedupe_strings(asset_ids)

        with self._lock:
            data = self._read_raw()
            domains = [self._normalize_record(item) for item in data.get("domains", []) if isinstance(item, dict)]
            index = next((idx for idx, item in enumerate(domains) if item["id"] == did), None)
            if index is None:
                return {"ok": False, "code": "KDNA_DOMAIN_NOT_FOUND", "error": f"domain {did} not found"}
            current = domains[index]
            merged = cleaned_ids if replace else _dedupe_strings([*current["assetIds"], *cleaned_ids])
            current["assetIds"] = merged
            current["updated_at"] = _now_iso()
            domains[index] = current
            self._write_atomic({"domains": domains})
            return {"ok": True, "domain": copy.deepcopy(current), "domains": copy.deepcopy(domains)}

    def unbind_asset(self, domain_id: str, asset_id: str) -> dict[str, Any]:
        did = _text(domain_id)
        aid = _text(asset_id)
        if not did:
            return {"ok": False, "code": "KDNA_DOMAIN_NOT_FOUND", "error": "domain_id is required"}
        if not aid:
            return {"ok": False, "code": "KDNA_DOMAIN_ASSETS_INVALID", "error": "asset_id is required"}
        with self._lock:
            data = self._read_raw()
            domains = [self._normalize_record(item) for item in data.get("domains", []) if isinstance(item, dict)]
            index = next((idx for idx, item in enumerate(domains) if item["id"] == did), None)
            if index is None:
                return {"ok": False, "code": "KDNA_DOMAIN_NOT_FOUND", "error": f"domain {did} not found"}
            current = domains[index]
            current["assetIds"] = [item for item in current["assetIds"] if item != aid]
            current["updated_at"] = _now_iso()
            domains[index] = current
            self._write_atomic({"domains": domains})
            return {"ok": True, "domain": copy.deepcopy(current), "domains": copy.deepcopy(domains)}


__all__ = [
    "DOMAINS_FILENAME",
    "DOMAINS_SCHEMA_VERSION",
    "KdnaDomainsStore",
    "VALID_SOURCE_KINDS",
]

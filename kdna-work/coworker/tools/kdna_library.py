"""B2 — the judgment library: pure ``.kdna`` files + one JSON index.

Layout (the WHOLE library is exactly this — nothing else may appear, which is
what lets a Drive-class sync tool carry it as-is; verified by
``scripts/check_library_layout.py``)::

    <root>/
      library.json                 # the index — a rebuildable cache
      assets/<asset>@<version>.kdna

Design rules
------------
* **File-first** — every judgment is a plain ``.kdna`` file under ``assets/``;
  the index is only a cache over them. Deleting/corrupting ``library.json``
  loses nothing: ``reindex()`` rebuilds it from the files.
* **Atomic index writes** — same-directory temp file + ``os.replace``: a sync
  tool never observes a torn index (it may observe a stale one — that is what
  rebuild is for).
* **Install validates first** — an asset enters the library only through the
  five-gate ``kdna_core.validate``; a version collision (same asset_id@version,
  different bytes) is refused: judgment content never changes silently under a
  stable coordinate (Wave 10 §5.5 "更新永不静默").
* **Discovery without decryption** — index entries come from the manifest
  (the container's ``index`` profile is manifest metadata by design), so
  protected assets are still findable; their payload is never read here.

The ``recommend()`` surface is the Wave 10 contract 7th-element hook
(steering-judgment drafting recommends from the WHOLE library). It is
keyword-based today; local-embedding semantics are the documented optional
later step (Wave 10 §5.4), not a requirement of B2.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import select
import shutil
import sys
import threading
import time
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from . import kdna_core as _core
from . import kdna_native as _native

_ORIG_NATIVE_READ = _native.read
_ORIG_NATIVE_RUN = _native._run

INDEX_NAME = "library.json"
ASSETS_DIR = "assets"
TRASH_DIR = ".trash"
SCHEMA_VERSION = 2

#: Neutral plaintext metadata fixed by Work's protected create/rekey paths.
PROTECTED_NEUTRAL_TITLE = "Personal judgment"
PROTECTED_NEUTRAL_SUMMARY = "Private judgments stored by the author."
PROTECTED_IMPORT_NEUTRAL_TITLE = "Protected judgment (imported)"

#: Highest achieved read state. A catalog-only read must not downgrade `ready`.
_READ_STATUS_RANK = {"not_read": 0, "catalog_only": 1, "ready": 2}

# W11 lifecycle values (Owner-defined). `one-shot` / `soul` are EXPLICIT-DECLARATION
# ONLY — the machine never guesses them (判错类型的代价比不设类型大). `memory-auto`
# is provenance-determined. Everything else defaults to `user`.
# Legacy compatibility (0.3.1): `"soul"` is retained solely for reading/guarding
# pre-0.3.1 local library indexes; KDNA Work no longer runs Soul KDNA cultivation.
LIFECYCLE_VALUES = ("one-shot", "high-frequency", "soul", "memory-auto", "user")
LIFECYCLE_EXPLICIT_ONLY = ("one-shot", "soul")

# one-shot idle threshold — how long without use before an asset ages into the
# to-be-cleaned facet. Default 7 days; configurable via $COWORKER_LIBRARY_ONESHOT_IDLE_DAYS
# or POST /v1/library/settings.
DEFAULT_ONESHOT_IDLE_DAYS = 7
IDLE_DAYS_ENV = "COWORKER_LIBRARY_ONESHOT_IDLE_DAYS"

# usage-driven promotion: an official/user asset with use_count >= this becomes
# `high-frequency` (lifecycle upgrade only — source and content are untouched).
HIGH_FREQ_USE_THRESHOLD = 3

# Default library root. Deliberately OUTSIDE any single workspace: the library
# is the user's cross-project judgment collection, and pointing this directory
# at a Drive-synced folder is the supported sync story (BYO sync, Wave 10 §D2).
DEFAULT_LIBRARY_DIR = "~/kdna-library"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


#: ``kdna.json`` is a small discovery document. Refuse to inflate an unbounded
#: zip entry before JSON parsing (zip-bomb guard, mirrored in the inspect host).
MAX_MANIFEST_BYTES = 4 * 1024 * 1024

#: A version becomes part of a file name. Keep it to a conservative ASCII
#: coordinate so it can never introduce a path separator or control byte.
MAX_VERSION_CHARS = 64
_VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}")


def _sanitize_asset_id(asset_id: str) -> str:
    """Filesystem-safe asset id (colons are hostile to macOS/Windows)."""
    return re.sub(r"[^A-Za-z0-9._-]", ".", asset_id)


def _safe_version(value: Any) -> tuple[Optional[str], Optional[str]]:
    """Return ``(version, error_code)`` for a value used in an asset file name."""
    if value is None:
        return "0.0.0", None
    if not isinstance(value, str) or not value:
        return None, "KDNA_LIBRARY_VERSION_INVALID"
    if len(value) > MAX_VERSION_CHARS or not _VERSION_RE.fullmatch(value):
        return None, "KDNA_LIBRARY_VERSION_INVALID"
    if value in (".", "..") or "/" in value or "\\" in value:
        return None, "KDNA_LIBRARY_VERSION_INVALID"
    return value, None


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return f"sha256:{h.hexdigest()}"


def _native_manifest(path: Path) -> dict[str, Any]:
    """Read the public ``kdna.json`` from a native container for discovery metadata.

    This is the container's public discovery profile, not judgment content; the
    official read contract remains the only source for bodies. Containers
    without ``kdna.json`` (legacy layouts) return ``{}`` and keep the old path.
    An entry larger than :data:`MAX_MANIFEST_BYTES` is treated as unreadable;
    the size check uses both the declared size and the actual read so a lying
    zip header cannot force an unbounded inflation.
    """
    try:
        with zipfile.ZipFile(path) as container:
            info = container.getinfo("kdna.json")
            if info.file_size > MAX_MANIFEST_BYTES:
                return {}
            with container.open(info) as handle:
                raw = handle.read(MAX_MANIFEST_BYTES + 1)
            if len(raw) > MAX_MANIFEST_BYTES:
                return {}
            value = json.loads(raw)
    except (
        OSError, KeyError, ValueError, EOFError, RuntimeError,
        NotImplementedError, zipfile.BadZipFile, zlib.error,
    ):
        return {}
    return value if isinstance(value, dict) else {}


def _sanitize_protection_evidence(value: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Only slot descriptors and digests may enter the index; never passwords."""
    evidence = copy.deepcopy(value or {})
    inspect_evidence = evidence.get("inspect")
    if isinstance(inspect_evidence, dict) and isinstance(inspect_evidence.get("slots"), list):
        inspect_evidence["slots"] = [
            {
                "index": row.get("index", index),
                "slot": row.get("slot"),
                "kdf_profile": row.get("kdf_profile"),
            }
            for index, row in enumerate(inspect_evidence["slots"])
            if isinstance(row, dict)
        ]
    return evidence


def _observed_asset_sha(read_result: Optional[dict[str, Any]]) -> Optional[str]:
    """``digests.A.observed`` from a native read (already ``sha256:``-prefixed)."""
    digests = ((read_result or {}).get("envelope") or {}).get("digests") or {}
    observed = (digests.get("A") or {}).get("observed")
    return observed if isinstance(observed, str) and observed.startswith("sha256:") else None


def _observed_digest_c(
    manifest: dict[str, Any],
    native_read: Optional[dict[str, Any]] = None,
    native_inspect: Optional[dict[str, Any]] = None,
) -> Optional[str]:
    """Canonical content digest ``digests.C.observed`` when reported by inspect/read/manifest."""
    for source in (
        (native_inspect or {}).get("digests"),
        ((native_read or {}).get("envelope") or {}).get("digests"),
        (native_read or {}).get("digests"),
        manifest.get("digests"),
    ):
        if not isinstance(source, dict):
            continue
        c_entry = source.get("C")
        if isinstance(c_entry, dict):
            val = c_entry.get("observed") or c_entry.get("digest")
            if isinstance(val, str) and val.startswith("sha256:"):
                return val
        elif isinstance(c_entry, str) and c_entry.startswith("sha256:"):
            return c_entry
    raw_dc = manifest.get("digest_c")
    return raw_dc if isinstance(raw_dc, str) and raw_dc.startswith("sha256:") else None


_PROTOCOL_ASSET_TYPES = frozenset({"domain", "cluster", "tool", "sample", "fixture", "bundle"})
_GENERIC_DOMAIN_KEYWORDS = frozenset({
    "kdna判断资产", "判断系统", "判断资产", "公开示范判断系统", "cc-by-4.0", "apache-2.0",
    "judgment", "judgments", "judgment system", "asset", "domain",
})


def _extract_entry_keywords(
    manifest: dict[str, Any],
    native_read: Optional[dict[str, Any]] = None,
) -> list[str]:
    raw: list[str] = []
    for candidate in (
        manifest.get("keywords"),
        ((native_read or {}).get("asset") or {}).get("keywords"),
    ):
        if isinstance(candidate, list):
            for item in candidate:
                if isinstance(item, str) and item.strip():
                    raw.append(item.strip())
    return list(dict.fromkeys(raw))


def _extract_entry_summary(
    manifest: dict[str, Any],
    native_read: Optional[dict[str, Any]] = None,
) -> str:
    for val in (
        manifest.get("summary"),
        manifest.get("description"),
        ((native_read or {}).get("asset") or {}).get("summary"),
        ((native_read or {}).get("asset") or {}).get("highest_question"),
    ):
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_entry_domain(
    manifest: dict[str, Any],
    *,
    keywords: list[str],
    native_read: Optional[dict[str, Any]] = None,
) -> tuple[str, list[str]]:
    """Extract real semantic domain tags instead of the literal 0.6.0 protocol enum ``"domain"``."""
    domains: list[str] = []
    raw_domain = manifest.get("domain")
    if isinstance(raw_domain, str) and raw_domain.strip() and raw_domain.strip().lower() != "domain":
        domains.append(raw_domain.strip())
    raw_domains = manifest.get("domains")
    if isinstance(raw_domains, list):
        for item in raw_domains:
            if isinstance(item, str) and item.strip() and item.strip().lower() != "domain":
                domains.append(item.strip())
    asset_meta = (native_read or {}).get("asset") if isinstance(native_read, dict) else None
    if isinstance(asset_meta, dict):
        meta_dom = asset_meta.get("domain")
        if isinstance(meta_dom, str) and meta_dom.strip() and meta_dom.strip().lower() != "domain":
            domains.append(meta_dom.strip())
    domains = list(dict.fromkeys(domains))
    if domains:
        return domains[0], domains

    # Preserve non-protocol custom asset_type labels (e.g., "code-review", "weekly-report").
    asset_type = str(manifest.get("asset_type") or "").strip()
    if asset_type and asset_type.lower() not in _PROTOCOL_ASSET_TYPES:
        return asset_type, [asset_type]

    # Container 0.6.0 assets declare asset_type="domain" per protocol neutrality;
    # derive a meaningful semantic domain tag from real author keywords or asset slug.
    for kw in keywords:
        if kw.lower() not in _GENERIC_DOMAIN_KEYWORDS:
            return kw, [kw]
    aid = str(manifest.get("asset_id") or "").strip()
    slug = aid.split(":")[-1] if ":" in aid else aid
    slug = re.sub(r"-(?:system|judgment|asset)$", "", slug).strip("-_.")
    if slug and slug.lower() not in _PROTOCOL_ASSET_TYPES:
        return slug, [slug]
    return asset_type, ([asset_type] if asset_type else [])


def _extract_license(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        ident = value.get("identifier") or value.get("name") or value.get("spdx") or ""
        return str(ident).strip()
    return ""


def library_root(explicit: Optional[str] = None) -> Path:
    """The effective library root: explicit > $COWORKER_LIBRARY_DIR > default."""
    raw = explicit or os.environ.get("COWORKER_LIBRARY_DIR") or DEFAULT_LIBRARY_DIR
    return Path(raw).expanduser()


def idle_seconds_from_days(days: Optional[int]) -> float:
    """The idle threshold in seconds — env override (days) > explicit days > default."""
    if days is None:
        raw = os.environ.get(IDLE_DAYS_ENV)
        if raw:
            try:
                days = max(1, int(raw))
            except (TypeError, ValueError):
                days = None
    return float((days if days else DEFAULT_ONESHOT_IDLE_DAYS) * 86400)


_BUILTIN_CACHE_LOCK = threading.Lock()
_BUILTIN_CACHE: dict[str, Any] = {"key": None, "records": []}


def builtin_sample_search_dirs() -> list[Path]:
    """Candidate directories holding bundled read-only starter ``.kdna`` samples."""
    dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            dirs.append(Path(meipass) / "coworker" / "data" / "samples")
    coworker_dir = Path(__file__).resolve().parent.parent
    dirs.append(coworker_dir / "data" / "samples")
    dirs.append(coworker_dir.parent / "surfaces" / "gui" / "src-tauri" / "resources" / "samples")
    return dirs


def _safe_sample_filename(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    name = value.strip()
    if (
        not name
        or "\x00" in name
        or "/" in name
        or "\\" in name
        or name in (".", "..")
        or not name.endswith(".kdna")
    ):
        return None
    return name


def _resolve_sample_file(filename: str, dirs: list[Path]) -> Optional[Path]:
    for directory in dirs:
        try:
            if not directory.is_dir() or directory.is_symlink():
                continue
            candidate = directory / filename
            if candidate.is_symlink() or not candidate.is_file():
                continue
            resolved_dir = directory.resolve()
            resolved = candidate.resolve()
            resolved.relative_to(resolved_dir)
            return resolved
        except (OSError, ValueError):
            continue
    return None


def _discover_builtin_records() -> list[dict[str, Any]]:
    """Discover bundled starter ``.kdna`` assets from ``data/samples/index.json``.

    Grouped by ``(asset_id, version)`` so bilingual editions of the same asset
    coordinate surface as one clean selectable entry while retaining sibling
    edition metadata and verified SHA-256 paths. Cached by file mtimes.
    """
    dirs = builtin_sample_search_dirs()
    index_path: Optional[Path] = None
    for directory in dirs:
        cand = directory / "index.json"
        try:
            if not directory.is_symlink() and cand.is_file() and not cand.is_symlink():
                index_path = cand.resolve()
                break
        except OSError:
            continue
    if index_path is None:
        return []
    try:
        index_st = index_path.stat()
        raw_index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return []
    raw_samples = raw_index.get("samples") if isinstance(raw_index, dict) else None
    if not isinstance(raw_samples, list):
        return []

    resolved_items: list[tuple[dict[str, Any], Path, tuple[str, int, int]]] = []
    cache_key_parts: list[Any] = [str(index_path), index_st.st_mtime_ns, index_st.st_size]
    for item in raw_samples:
        if not isinstance(item, dict):
            continue
        fname = _safe_sample_filename(item.get("fileName") or item.get("filename"))
        if not fname:
            continue
        fpath = _resolve_sample_file(fname, dirs)
        if fpath is None:
            continue
        try:
            st = fpath.stat()
        except OSError:
            continue
        sig = (str(fpath), st.st_mtime_ns, st.st_size)
        resolved_items.append((item, fpath, sig))
        cache_key_parts.append(sig)

    cache_key = tuple(cache_key_parts)
    with _BUILTIN_CACHE_LOCK:
        if _BUILTIN_CACHE["key"] == cache_key:
            return list(_BUILTIN_CACHE["records"])

    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    order: list[tuple[str, str]] = []
    for item, fpath, (_pstr, _mtime, size_bytes) in resolved_items:
        manifest = _native_manifest(fpath)
        if not manifest:
            continue
        if (manifest.get("payload") or {}).get("encrypted"):
            continue
        asset_id = str(manifest.get("asset_id") or "").strip()
        if not asset_id:
            continue
        version, ver_err = _safe_version(manifest.get("version") or item.get("version"))
        if ver_err or not version:
            continue
        try:
            digest = _sha256(fpath)
        except OSError:
            continue

        manifest_langs = manifest.get("languages")
        lang_code = str(
            item.get("language")
            or manifest.get("language")
            or (manifest_langs[0] if isinstance(manifest_langs, list) and manifest_langs else "")
            or "zh-CN"
        ).strip()
        is_en = lang_code.lower().startswith("en")
        keywords = _extract_entry_keywords(manifest)
        summary = _extract_entry_summary(manifest)
        domain, domains = _extract_entry_domain(manifest, keywords=keywords)
        license_str = _extract_license(manifest.get("license")) or str(item.get("license") or "").strip()
        title_from_manifest = str(manifest.get("title") or "").strip()
        if is_en:
            ed_title = str(item.get("titleEn") or title_from_manifest or item.get("title") or asset_id).strip()
        else:
            ed_title = str(item.get("title") or title_from_manifest or asset_id).strip()
        slug = str(item.get("slug") or "").strip()
        edition_rec = {
            "language": lang_code,
            "slug": slug,
            "title": ed_title,
            "summary": summary,
            "keywords": keywords,
            "domain": domain,
            "domains": domains,
            "license": license_str,
            "asset_uid": manifest.get("asset_uid"),
            "digest_c": _observed_digest_c(manifest),
            "file": f"samples/{fpath.name}",
            "path": fpath,
            "size_bytes": size_bytes,
            "sha256": digest,
            "featured": bool(item.get("featured")),
        }

        coord = (asset_id, version)
        bucket = grouped.get(coord)
        if bucket is None:
            bucket = {
                "asset_id": asset_id,
                "version": version,
                "primary": edition_rec,
                "editions": [edition_rec],
                "title_zh": "",
                "title_en": "",
                "summary_zh": "",
                "summary_en": "",
                "keywords": list(keywords),
                "available_languages": [lang_code],
            }
            grouped[coord] = bucket
            order.append(coord)
        else:
            bucket["editions"].append(edition_rec)
            if lang_code not in bucket["available_languages"]:
                bucket["available_languages"].append(lang_code)
            for kw in keywords:
                if kw not in bucket["keywords"]:
                    bucket["keywords"].append(kw)
            # Prefer zh-CN as canonical primary edition when both exist so coordinate
            # resolution is deterministic across list, native_read, and TaskJudgment.
            primary_lang = str(bucket["primary"].get("language") or "").lower()
            if not primary_lang.startswith("zh") and lang_code.lower().startswith("zh"):
                bucket["primary"] = edition_rec

        if is_en:
            if not bucket["title_en"]:
                bucket["title_en"] = ed_title
            if not bucket["summary_en"] and summary:
                bucket["summary_en"] = summary
        else:
            if not bucket["title_zh"]:
                bucket["title_zh"] = ed_title
            if not bucket["summary_zh"] and summary:
                bucket["summary_zh"] = summary

    records: list[dict[str, Any]] = []
    for coord in order:
        bucket = grouped[coord]
        primary = bucket["primary"]
        title_zh = bucket["title_zh"] or primary["title"]
        title_en = bucket["title_en"] or primary["title"]
        summary_zh = bucket["summary_zh"] or primary["summary"]
        summary_en = bucket["summary_en"] or primary["summary"]
        entry: dict[str, Any] = {
            "asset_id": bucket["asset_id"],
            "asset_uid": primary.get("asset_uid"),
            "version": bucket["version"],
            "title": primary["title"],
            "title_zh": title_zh,
            "title_en": title_en,
            "summary": primary["summary"],
            "summary_zh": summary_zh,
            "summary_en": summary_en,
            "domain": primary["domain"],
            "domains": list(primary["domains"]),
            "language": primary["language"],
            "available_languages": list(bucket["available_languages"]),
            "license": primary["license"],
            "keywords": list(bucket["keywords"]),
            "file": primary["file"],
            "size_bytes": primary["size_bytes"],
            "sha256": primary["sha256"],
            "asset_sha256": primary["sha256"],
            "digest_c": primary.get("digest_c"),
            "tuple": None,
            "snapshot_id": None,
            "read_status": "not_read",
            "read_channel": None,
            "read_budget": None,
            "read_diagnostics": [],
            "source": "builtin",
            "builtin": True,
            "official": True,
            "slug": primary["slug"],
            "added_at": None,
            "state": "enabled",
            "priority": 1000,
            "quarantine": None,
            "lifecycle": "user",
            "provenance": {"kind": "builtin"},
            "usage": {"last_used": None, "use_count": 0},
            "soul": False,
            "protected": False,
            "requires_decryption": False,
            "visibility": "visible",
        }
        records.append({
            "entry": entry,
            "primary_path": primary["path"],
            "editions": bucket["editions"],
        })

    with _BUILTIN_CACHE_LOCK:
        _BUILTIN_CACHE["key"] = cache_key
        _BUILTIN_CACHE["records"] = list(records)
    return records


class KdnaLibrary:
    """One judgment library rooted at ``root`` (thread-safe index mutations)."""

    def __init__(self, root: Optional[str | Path] = None) -> None:
        self.root = Path(root).expanduser() if root else library_root()
        self._lock = threading.Lock()
        self._self_writes: dict[str, float] = {}

    def _mark_self_write(self, filename: str) -> None:
        now = time.monotonic()
        self._self_writes[filename] = now
        # Prune old entries beyond 10s so the map stays tiny.
        stale = [k for k, ts in self._self_writes.items() if now - ts > 10.0]
        for k in stale:
            self._self_writes.pop(k, None)

    def is_recent_self_write(self, filename: str, *, window_seconds: float = 2.5) -> bool:
        ts = self._self_writes.get(filename)
        return ts is not None and (time.monotonic() - ts) <= window_seconds

    # -- layout ---------------------------------------------------------------
    @property
    def assets_dir(self) -> Path:
        return self.root / ASSETS_DIR

    @property
    def index_path(self) -> Path:
        return self.root / INDEX_NAME

    def _ensure_layout(self) -> None:
        self.assets_dir.mkdir(parents=True, exist_ok=True)
        # NOTE: .trash is created LAZILY in clean() — the pure layout
        # (index + assets only) holds until a one-shot asset is actually cleaned,
        # so a fresh library stays Drive-carriable as-is.

    # -- index ----------------------------------------------------------------
    def _read_index(self) -> tuple[Optional[dict[str, Any]], str]:
        """``(data, health)`` where health ∈ ok | missing | corrupt. v1 indexes (pre-W11)
        stay readable — the W11 fields are additive-with-defaults and are normalized on
        read (``assets()``), so an existing library survives the schema bump."""
        if not self.index_path.is_file():
            return None, "missing"
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("assets"), list):
                return None, "corrupt"
            if data.get("schema_version") not in (1, SCHEMA_VERSION):
                return None, "corrupt"
            return data, "ok"
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            return None, "corrupt"

    def _write_index(self, data: dict[str, Any]) -> None:
        """Atomic write: same-directory temp + os.replace (no torn index for sync)."""
        self._ensure_layout()
        tmp = self.index_path.with_name(f".{INDEX_NAME}.tmp.{os.getpid()}")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.index_path)

    def _blank_index(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "updated_at": _now_iso(),
            "assets": [],
        }

    # -- status ---------------------------------------------------------------
    def status(self) -> dict[str, Any]:
        data, health = self._read_index()
        return {
            "ok": True,
            "root": str(self.root),
            "index_health": health,
            "schema_version": SCHEMA_VERSION,
            "asset_count": len(data["assets"]) if data else None,
            "assets_dir": str(self.assets_dir),
        }

    # -- built-in bundled starter assets (read-only) --------------------------
    def builtin_assets(self, *, lang: str = "") -> list[dict[str, Any]]:
        """Return read-only metadata entries for bundled starter ``.kdna`` assets."""
        want_en = str(lang or "").strip().lower().startswith("en")
        out: list[dict[str, Any]] = []
        for rec in _discover_builtin_records():
            entry = copy.deepcopy(rec["entry"])
            if want_en:
                entry["title"] = entry.get("title_en") or entry.get("title") or ""
                entry["summary"] = entry.get("summary_en") or entry.get("summary") or ""
            else:
                entry["title"] = entry.get("title_zh") or entry.get("title") or ""
                entry["summary"] = entry.get("summary_zh") or entry.get("summary") or ""
            out.append(entry)
        return out

    def resolve_builtin_path(
        self,
        asset_id: str,
        version: Optional[str] = None,
        *,
        expected_sha256: Optional[str] = None,
    ) -> tuple[Optional[dict[str, Any]], Optional[Path]]:
        """Resolve a bundled starter asset's entry and verified on-disk ``.kdna`` path."""
        aid = str(asset_id or "").strip()
        if not aid:
            return None, None
        matches = [
            rec for rec in _discover_builtin_records()
            if rec["entry"].get("asset_id") == aid
            and (version is None or rec["entry"].get("version") == version)
        ]
        if not matches:
            return None, None
        if version is None and len(matches) > 1:
            return None, None
        rec = matches[0]
        entry = copy.deepcopy(rec["entry"])
        path: Path = rec["primary_path"]
        if expected_sha256:
            norm = expected_sha256.strip().lower()
            for ed in rec["editions"]:
                if str(ed.get("sha256") or "").lower() == norm:
                    path = ed["path"]
                    entry["sha256"] = ed["sha256"]
                    entry["asset_sha256"] = ed["sha256"]
                    entry["file"] = ed["file"]
                    entry["size_bytes"] = ed["size_bytes"]
                    entry["language"] = ed["language"]
                    entry["title"] = ed["title"]
                    entry["summary"] = ed["summary"]
                    break
        if path.is_symlink() or not path.is_file():
            return None, None
        resolved = path.resolve()
        in_samples = False
        for directory in builtin_sample_search_dirs():
            try:
                if not directory.is_dir() or directory.is_symlink():
                    continue
                resolved.relative_to(directory.resolve())
                in_samples = True
                break
            except (OSError, ValueError):
                continue
        if not in_samples:
            return None, None
        return entry, resolved

    # -- install / remove -----------------------------------------------------
    def entry(
        self,
        asset_id: str,
        version: Optional[str] = None,
        *,
        include_hidden: bool = True,
        include_builtin: bool = True,
    ) -> dict[str, Any]:
        """Resolve one indexed entry by exact coordinate (never guesses a version).

        Falls back to read-only bundled starter assets when ``include_builtin``
        is enabled and the coordinate is not installed in ``library.json``.
        """
        with self._lock:
            data, health = self._read_index()
            if data is not None:
                entry, error = self._resolve_entry(data, asset_id, version, include_hidden=include_hidden)
                if error is None:
                    return {"ok": True, "entry": dict(entry)}
                if error.get("code") == "KDNA_LIBRARY_VERSION_REQUIRED":
                    return error
                if include_builtin:
                    b_entry, _ = self.resolve_builtin_path(asset_id, version)
                    if b_entry is not None:
                        return {"ok": True, "entry": b_entry}
                return error
            if include_builtin:
                b_entry, _ = self.resolve_builtin_path(asset_id, version)
                if b_entry is not None:
                    return {"ok": True, "entry": b_entry}
            return {
                "ok": False,
                "code": "KDNA_LIBRARY_NOT_FOUND",
                "error": "the library index is missing",
                "index_health": health,
            }

    def _probe_asset(self, src: Path, validator: str) -> dict[str, Any]:
        """Validate and read discovery metadata.

        ``auto`` (default) is native-first: the current 0.6 asset must not be
        blocked by the legacy Python Core. If the native CLI is unavailable or
        rejects the asset, the legacy five-gate path is still tried. ``native``
        and ``legacy`` force one path for tests/diagnostics; neither deletes the
        other.
        """
        if validator not in ("auto", "native", "legacy"):
            return {
                "ok": False,
                "error": f"validator must be auto|native|legacy (got {validator!r})",
            }

        native_error: Optional[dict[str, Any]] = None
        if validator in ("auto", "native"):
            inspection = _native.inspect(str(src))
            catalog: Optional[dict[str, Any]] = None
            if inspection.get("ok"):
                catalog = _native.read(str(src), "catalog", 1_000_000)
                if catalog.get("ok"):
                    manifest = _native_manifest(src)
                    if manifest.get("asset_id"):
                        return {
                            "ok": True,
                            "engine": "native",
                            "manifest": manifest,
                            "inspection": inspection,
                            "catalog": catalog,
                        }
                    native_error = {
                        "inspection": inspection,
                        "catalog": catalog,
                        "error": "native manifest has no asset_id",
                    }
                else:
                    native_error = {"inspection": inspection, "catalog": catalog}
            else:
                native_error = {"inspection": inspection}
            if validator == "native":
                return {
                    "ok": False,
                    "error": "native inspect/read rejected the asset",
                    "native": native_error,
                }

        legacy_error: Optional[dict[str, Any]] = None
        if validator in ("auto", "legacy"):
            validation = _core.validate(str(src))
            inspected = _core.inspect(str(src))
            manifest = (inspected.get("layout") or {}).get("manifest") or {}
            if validation.get("ok") and manifest.get("asset_id"):
                return {
                    "ok": True,
                    "engine": "legacy",
                    "manifest": manifest,
                    "validation": validation,
                    "inspection": inspected,
                }
            legacy_error = {"validation": validation, "inspection": inspected}
            if validator == "legacy":
                return {
                    "ok": False,
                    "error": "legacy validation rejected the asset",
                    "legacy": legacy_error,
                }

        return {
            "ok": False,
            "error": "asset failed validation",
            "native": native_error,
            "legacy": legacy_error,
        }

    def install(
        self,
        asset_path: str,
        source: str = "local",
        *,
        lifecycle: Optional[str] = None,
        provenance: Optional[dict[str, Any]] = None,
        priority: Optional[int] = None,
        validator: str = "auto",
    ) -> dict[str, Any]:
        """Validate → copy into ``assets/`` → index. Idempotent for identical bytes.

        ``priority`` (C3 §7 same-domain explicit priority): when None, the entry is
        assigned install order (显式记录); pass an int to declare 小者先 explicitly.

        W11 lifecycle assignment (approval decision §1.1):
        - lifecycle absent → ``user`` (regardless of source — official assets default user);
        - ``one-shot`` / ``soul`` only via explicit declaration (never machine-guessed);
        - ``memory-auto`` requires ``provenance.context_ref`` or the install is refused.
        """
        src = Path(asset_path).expanduser()
        if not src.is_file():
            return {"ok": False, "error": f"asset not found: {asset_path}"}

        # A protected container cannot go through the public CLI probe. It enters
        # the library only through ``install_protected`` after a password read.
        if (_native_manifest(src).get("payload") or {}).get("encrypted"):
            return {
                "ok": False,
                "code": "KDNA_PROTECTION_IMPORT_UNSUPPORTED",
                "error": "protected assets require the protected import path",
            }

        probe = self._probe_asset(src, validator)
        if not probe.get("ok"):
            return {
                "ok": False,
                "error": "asset failed validation — not installed",
                "probe": probe,
            }

        manifest = probe["manifest"]
        asset_id = manifest.get("asset_id")
        if not asset_id:
            return {"ok": False, "error": "asset has no asset_id in its manifest"}
        version, version_error = _safe_version(manifest.get("version"))
        if version_error:
            return {
                "ok": False,
                "code": version_error,
                "error": "asset version is not safe for a file name",
            }
        if manifest.get("version") != version:
            manifest = dict(manifest)
            manifest["version"] = version

        # ---- lifecycle assignment rules ----
        if lifecycle is not None and lifecycle not in LIFECYCLE_VALUES:
            return {"ok": False, "error": f"lifecycle must be one of {LIFECYCLE_VALUES}"}
        if lifecycle in LIFECYCLE_EXPLICIT_ONLY:
            # explicit is the ONLY path — nothing to check, it was declared.
            pass
        elif lifecycle == "memory-auto":
            if not (provenance or {}).get("context_ref"):
                return {
                    "ok": False,
                    "error": "memory-auto requires provenance.context_ref (W11 §1.1)",
                }
        else:
            lifecycle = "user"  # default, including official assets (§1.2)

        digest = _sha256(src)
        dest_name = f"{_sanitize_asset_id(asset_id)}@{version}.kdna"
        dest = self.assets_dir / dest_name

        with self._lock:
            self._ensure_layout()
            if dest.exists():
                if _sha256(dest) == digest:
                    entry = self._upsert_entry(
                        self._entry(
                            src, dest_name, manifest, digest, source,
                            lifecycle=lifecycle, provenance=provenance,
                            native_read=probe.get("catalog"),
                            native_inspect=probe.get("inspection"),
                        ),
                        keep_existing=True,
                    )
                    return {"ok": True, "already_present": True, "entry": entry}
                # Same coordinate, different bytes: judgment content never changes
                # silently under a stable version (Wave 10 §5.5).
                return {
                    "ok": False,
                    "error": (
                        f"version collision: {asset_id}@{version} already in the "
                        "library with different bytes — publish a new version"
                    ),
                }
            self._mark_self_write(dest_name)
            shutil.copy2(src, dest)
            entry = self._entry(
                src, dest_name, manifest, digest, source,
                lifecycle=lifecycle, provenance=provenance,
                native_read=probe.get("catalog"),
                native_inspect=probe.get("inspection"),
            )
            if priority is None:
                # C3 §7: unspecified priority = install order, explicitly recorded.
                data, _ = self._read_index()
                entry["priority"] = len(data["assets"]) if data else 0
            else:
                entry["priority"] = int(priority)
            entry = self._upsert_entry(entry)
        return {"ok": True, "already_present": False, "entry": entry}

    def install_protected(
        self,
        asset_path: str,
        *,
        manifest: dict[str, Any],
        read_result: Optional[dict[str, Any]],
        source: str = "work-protected",
        key_ref: Optional[dict[str, Any]] = None,
        slots: Optional[list[dict[str, Any]]] = None,
        visibility: str = "visible",
        lifecycle: Optional[str] = None,
        provenance: Optional[dict[str, Any]] = None,
        priority: Optional[int] = None,
        index_title: Optional[str] = None,
        index_summary: Optional[str] = None,
        index_keywords: Optional[list[str]] = None,
        index_domain: Optional[str] = None,
        label: Optional[str] = None,
        protection_evidence: Optional[dict[str, Any]] = None,
        recovery_slot_index: Optional[int] = None,
    ) -> dict[str, Any]:
        """Install an already-admitted protected container.

        The caller has completed the protected read; this method never invokes
        the public CLI probe and never receives plaintext. The index stores only
        neutral manifest metadata, slot descriptors and a Keychain reference.
        """
        if visibility not in ("visible", "hidden"):
            return {"ok": False, "error": "visibility must be visible|hidden"}
        src = Path(asset_path).expanduser()
        if not src.is_file():
            return {"ok": False, "error": f"asset not found: {asset_path}"}
        asset_id = manifest.get("asset_id")
        if not asset_id:
            return {"ok": False, "error": "asset has no asset_id in its manifest"}
        version, version_error = _safe_version(manifest.get("version"))
        if version_error:
            return {
                "ok": False,
                "code": version_error,
                "error": "asset version is not safe for a file name",
            }
        if manifest.get("version") != version:
            manifest = dict(manifest)
            manifest["version"] = version
        if not (manifest.get("payload") or {}).get("encrypted"):
            return {
                "ok": False,
                "code": "KDNA_PROTECTION_VERIFY_FAILED",
                "error": "install_protected requires an encrypted payload",
            }
        if lifecycle is not None and lifecycle not in LIFECYCLE_VALUES:
            return {"ok": False, "error": f"lifecycle must be one of {LIFECYCLE_VALUES}"}
        lc = lifecycle if lifecycle in LIFECYCLE_VALUES else "user"

        digest = _sha256(src)
        dest_name = f"{_sanitize_asset_id(asset_id)}@{version}.kdna"
        dest = self.assets_dir / dest_name
        with self._lock:
            self._ensure_layout()
            if dest.exists():
                if _sha256(dest) == digest:
                    entry = self._upsert_entry(
                        self._entry(
                            src, dest_name, manifest, digest, source,
                            lifecycle=lc, provenance=provenance,
                            native_read=read_result,
                        ),
                        keep_existing=True,
                    )
                    return {
                        "ok": True, "already_present": True,
                        "asset_id": asset_id, "version": version, "entry": entry,
                    }
                return {
                    "ok": False,
                    "error": (
                        f"version collision: {asset_id}@{version} already in the "
                        "library with different bytes — publish a new version"
                    ),
                }
            self._mark_self_write(dest_name)
            shutil.copy2(src, dest)
            os.chmod(dest, 0o600)
            entry = self._entry(
                src, dest_name, manifest, digest, source,
                lifecycle=lc, provenance=provenance,
                native_read=read_result,
            )
            entry["visibility"] = visibility
            entry["protected"] = True
            entry["requires_decryption"] = True
            entry["read_channel"] = "protected"
            if index_title is not None:
                entry["title"] = index_title
            if index_summary is not None:
                entry["summary"] = index_summary
            if index_keywords is not None:
                entry["keywords"] = list(index_keywords)
            if index_domain is not None:
                entry["domain"] = index_domain
            if source == "work-protected-import":
                # Never copy external descriptive metadata into the index. The
                # file itself may still carry it in plaintext; the UI warns.
                entry["keywords"] = []
                entry["domain"] = ""
                entry["title"] = index_title or PROTECTED_IMPORT_NEUTRAL_TITLE
                entry["summary"] = ""
            if label:
                entry["label"] = label
            entry["protection"] = {
                "kind": "password",
                "slots": [
                    {
                        "index": int(row.get("index", index)),
                        "slot": row.get("slot"),
                        "kdf_profile": row.get("kdf_profile"),
                    }
                    for index, row in enumerate(slots or [])
                ],
                "has_recovery": bool(
                    any(row.get("slot") == "recovery" for row in (slots or []))
                    or recovery_slot_index is not None
                ),
                "key_ref": dict(key_ref) if key_ref else None,
            }
            if recovery_slot_index is not None:
                entry["protection"]["recovery_slot_index"] = int(recovery_slot_index)
            if protection_evidence:
                entry["protection"].update(_sanitize_protection_evidence(protection_evidence))
                entry.pop("protection_recovery_required", None)
            if priority is None:
                data, _ = self._read_index()
                entry["priority"] = len(data["assets"]) if data else 0
            else:
                entry["priority"] = int(priority)
            entry = self._upsert_entry(entry)
        return {
            "ok": True, "already_present": False,
            "asset_id": asset_id, "version": version, "entry": entry,
        }

    def remove_installed(self, asset_id: str, version: Optional[str] = None) -> dict[str, Any]:
        """Internal rollback for a protected operation (not a user-facing delete).

        Refuses to remove a protected asset unless it is the exact newly-installed
        version being rolled back by the owner of the operation; the caller checks
        that contract. Normal user uninstall still goes through ``uninstall``.
        """
        with self._lock:
            data, health = self._read_index()
            if data is None:
                return {"ok": False, "error": "index missing or corrupt"}
            removed, error = self._resolve_entry(data, asset_id, version)
            if error:
                return error
            data["assets"] = [cur for cur in data["assets"] if cur is not removed]
            data["updated_at"] = _now_iso()
            self._write_index(data)
        for sub in (ASSETS_DIR, TRASH_DIR):
            f = self.root / sub / Path(removed["file"]).name
            if f.is_file():
                f.unlink()
        return {"ok": True, "removed": removed}

    def record_protected_read(
        self,
        asset_id: str,
        version: Optional[str],
        result: dict[str, Any],
        *,
        evidence: Optional[dict[str, Any]] = None,
    ) -> Optional[dict[str, Any]]:
        """Record a successful protected read and its compact evidence."""
        return self._record_read(
            asset_id, version, result, protected_evidence=evidence
        )

    def repair_protection(
        self,
        asset_id: str,
        version: Optional[str],
        *,
        slots: list[dict[str, Any]],
        has_recovery: bool,
        evidence: Optional[dict[str, Any]] = None,
        visibility: Optional[str] = None,
        label: Optional[str] = None,
        recovery_slot_index: Optional[int] = None,
    ) -> dict[str, Any]:
        """Repair protection metadata for an existing protected file (import/reindex)."""
        if visibility is not None and visibility not in ("visible", "hidden"):
            return {"ok": False, "error": "visibility must be visible|hidden"}
        with self._lock:
            data, _ = self._read_index()
            if data is None:
                return {"ok": False, "error": "index missing or corrupt — reindex first"}
            entry, error = self._resolve_entry(data, asset_id, version)
            if error:
                return error
            if not entry.get("protected"):
                return {
                    "ok": False,
                    "code": "KDNA_PROTECTION_NOT_PROTECTED",
                    "error": "this judgment is not a protected judgment",
                }
            protection = entry.get("protection")
            if not isinstance(protection, dict):
                protection = {}
            protection["kind"] = "password"
            protection["slots"] = [
                {
                    "index": int(row.get("index", index)),
                    "slot": row.get("slot"),
                    "kdf_profile": row.get("kdf_profile"),
                }
                for index, row in enumerate(slots)
            ]
            protection["has_recovery"] = bool(
                has_recovery or recovery_slot_index is not None
            )
            protection.setdefault("key_ref", None)
            if recovery_slot_index is not None:
                protection["recovery_slot_index"] = int(recovery_slot_index)
            if evidence:
                protection.update(_sanitize_protection_evidence(evidence))
            entry["protection"] = protection
            entry.pop("protection_recovery_required", None)
            if visibility is not None:
                entry["visibility"] = visibility
            if label:
                entry["label"] = label
            data["updated_at"] = _now_iso()
            self._write_index(data)
            return {"ok": True, "entry": entry}

    def set_visibility(
        self,
        asset_id: str,
        visibility: str,
        version: Optional[str] = None,
    ) -> dict[str, Any]:
        """Hide/restore an entry without moving or deleting its file."""
        if visibility not in ("visible", "hidden"):
            return {"ok": False, "error": "visibility must be visible|hidden"}
        with self._lock:
            data, health = self._read_index()
            if data is None:
                return {"ok": False, "error": "index missing or corrupt — reindex first"}
            entry, error = self._resolve_entry(data, asset_id, version)
            if error:
                return error
            entry["visibility"] = visibility
            data["updated_at"] = _now_iso()
            self._write_index(data)
            return {"ok": True, "entry": entry}

    def _entry(
        self,
        src: Path,
        dest_name: str,
        manifest: dict[str, Any],
        digest: str,
        source: str,
        *,
        lifecycle: Optional[str] = None,
        provenance: Optional[dict[str, Any]] = None,
        native_read: Optional[dict[str, Any]] = None,
        native_inspect: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """One index entry — manifest metadata only (the discovery profile).

        W11 lifecycle defaults (approval decision): lifecycle absent → ``user``;
        ``one-shot``/``soul`` only via explicit declaration; ``memory-auto`` requires
        ``provenance.context_ref`` (enforced in ``install``). ``soul`` boolean mirrors
        lifecycle == "soul" for the soul facet.
        """
        lc = lifecycle if lifecycle in LIFECYCLE_VALUES else "user"
        # **第 155 件 · 数据位 4**：把容器自己的保护状态**只读投影**进索引条目
        # （不新增状态：容器 manifest 里本来就有 `payload.encrypted` 与
        #  `load_contract.profiles.*.requires_decryption`）。
        payload = manifest.get("payload") or {}
        profiles = ((manifest.get("load_contract") or {}).get("profiles") or {})
        requires_decryption = any(
            bool(p.get("requires_decryption"))
            for p in profiles.values()
            if isinstance(p, dict)
        )
        languages = manifest.get("languages")
        language = manifest.get("language") or (
            languages[0] if isinstance(languages, list) and languages else ""
        )
        native_tuple = (native_read or {}).get("tuple") or (native_inspect or {}).get("tuple")
        observed_sha = _observed_asset_sha(native_read) or digest
        is_protected = bool(payload.get("encrypted"))
        keywords = [] if is_protected else _extract_entry_keywords(manifest, native_read)
        summary = (
            (manifest.get("summary") or "")
            if is_protected
            else _extract_entry_summary(manifest, native_read)
        )
        domain, domains = (
            ("", [])
            if is_protected
            else _extract_entry_domain(manifest, keywords=keywords, native_read=native_read)
        )
        asset_uid = (
            manifest.get("asset_uid")
            or ((native_inspect or {}).get("asset") or {}).get("asset_uid")
            or ((native_read or {}).get("asset") or {}).get("asset_uid")
            or None
        )
        digest_c = _observed_digest_c(manifest, native_read, native_inspect)
        entry_dict: dict[str, Any] = {
            "asset_id": manifest.get("asset_id"),
            "asset_uid": asset_uid,
            "version": manifest.get("version"),
            "title": manifest.get("title") or manifest.get("asset_id") or "",
            "summary": summary,
            "domain": domain,
            "domains": domains,
            "language": language,
            "license": _extract_license(manifest.get("license")),
            "keywords": keywords,
            "file": f"{ASSETS_DIR}/{dest_name}",
            "size_bytes": src.stat().st_size,
            "sha256": digest,
            "asset_sha256": observed_sha,
            "digest_c": digest_c,
            "tuple": native_tuple,
            "snapshot_id": (native_read or {}).get("snapshot_id"),
            "read_status": (native_read or {}).get("status") or "not_read",
            "read_channel": (native_read or {}).get("channel"),
            "read_budget": (native_read or {}).get("budget"),
            "read_diagnostics": (native_read or {}).get("diagnostics") or [],
            "source": source,
            "added_at": _now_iso(),
            "state": "enabled",
            # C3 §7 same-domain explicit priority: assigned by install() (install
            # order by default, or an explicit priority param); reindex preserves it.
            "priority": 0,
            # B7 — quarantine marker for unverified web-derived content (manifest passthrough).
            "quarantine": manifest.get("quarantine"),
            # ---- W11 lifecycle metadata ----
            "lifecycle": lc,
            "provenance": dict(provenance or {}),
            "usage": {"last_used": None, "use_count": 0},
            "soul": lc == "soul",
            # ---- 第 155 件：保护状态（只读投影；供"面板/产物/收件箱"显示来源与保护状态）----
            "protected": is_protected,
            "requires_decryption": bool(requires_decryption),
            # F4 — visibility is orthogonal to state/lifecycle: hiding removes
            # the entry from default lists without touching the file or key.
            "visibility": "visible",
        }
        return entry_dict

    def _upsert_entry(
        self, entry: dict[str, Any], keep_existing: bool = False
    ) -> dict[str, Any]:
        data, health = self._read_index()
        if data is None:
            data = self._blank_index()
        assets = data["assets"]
        for i, cur in enumerate(assets):
            # Coordinates are asset_id@version. Matching by asset_id alone used
            # to replace 1.0.0 with 1.1.0 on a normal install; reindex was the
            # only way both versions appeared. Lifecycle/state operations remain
            # asset-id-scoped until F2 (recorded as unfinished).
            if (
                cur.get("asset_id") == entry["asset_id"]
                and cur.get("version") == entry.get("version")
            ):
                if keep_existing:
                    return cur
                # carry over user-facing + lifecycle state across re-install
                entry["state"] = cur.get("state", "enabled")
                entry["added_at"] = cur.get("added_at", entry["added_at"])
                entry["lifecycle"] = cur.get("lifecycle", entry["lifecycle"])
                entry["soul"] = cur.get("soul", entry["soul"])
                entry["provenance"] = cur.get("provenance", entry["provenance"])
                entry["usage"] = cur.get("usage", entry["usage"])
                entry["cleaned_at"] = cur.get("cleaned_at")
                entry["visibility"] = cur.get("visibility", "visible")
                if "label" in cur:
                    entry["label"] = cur.get("label")
                if cur.get("protection_recovery_required"):
                    entry["protection_recovery_required"] = True
                assets[i] = entry
                break
        else:
            assets.append(entry)
        data["updated_at"] = _now_iso()
        self._write_index(data)
        return entry

    @staticmethod
    def _cleanup_protected_keychain(
        entry: dict[str, Any],
        key_cleaner: Optional[Callable[[dict[str, Any]], Any]] = None,
    ) -> dict[str, Any]:
        """Atomically delete associated Keychain entries for a protected asset being uninstalled."""
        if key_cleaner is not None:
            res = key_cleaner(entry)
            if isinstance(res, dict):
                return res
            return {"ok": True, "cleaned": True}

        protection = entry.get("protection") if isinstance(entry.get("protection"), dict) else {}
        key_ref = protection.get("key_ref") if isinstance(protection.get("key_ref"), dict) else None
        asset_id = str(entry.get("asset_id") or "")
        version = str(entry.get("version") or "")
        targets: list[tuple[str, str]] = []
        if key_ref and key_ref.get("service") and key_ref.get("account"):
            targets.append((str(key_ref["service"]), str(key_ref["account"])))
        slots = protection.get("slots") if isinstance(protection.get("slots"), list) else []
        service_name = str((key_ref or {}).get("service") or "kdna.work.protection")
        for idx, slot in enumerate(slots):
            slot_idx = int(slot.get("index", idx)) if isinstance(slot, dict) else idx
            if asset_id and version:
                targets.append((service_name, f"{asset_id}@{version}:slot{slot_idx}"))
        if not targets and asset_id and version:
            targets.append((service_name, f"{asset_id}@{version}:slot0"))
        unique_targets = list(dict.fromkeys(targets))
        if not unique_targets:
            return {"ok": True, "cleaned": True, "deleted_count": 0}
        try:
            from .kdna_protection import _default_key_store

            store = _default_key_store()
        except Exception:
            return {"ok": True, "cleaned": False, "deleted_count": 0}
        deleted = 0
        for svc, acct in unique_targets:
            try:
                store.delete(svc, acct)
                deleted += 1
            except Exception as exc:
                return {
                    "ok": False,
                    "code": "KDNA_PROTECTION_KEYCHAIN_CLEANUP_FAILED",
                    "error": f"failed to remove Keychain entry: {exc}",
                }
        return {"ok": True, "cleaned": True, "deleted_count": deleted}

    def uninstall(
        self,
        asset_id: str,
        version: Optional[str] = None,
        *,
        confirm_protected: bool = False,
        key_cleaner: Optional[Callable[[dict[str, Any]], Any]] = None,
    ) -> dict[str, Any]:
        with self._lock:
            data, health = self._read_index()
            if data is None:
                data = self._blank_index()
            removed, error = self._resolve_entry(data, asset_id, version)
            if error:
                return error
            is_protected = bool(removed.get("protected"))
            keychain_info: Optional[dict[str, Any]] = None
            if is_protected:
                if not confirm_protected:
                    return {
                        "ok": False,
                        "code": "KDNA_PROTECTION_UNINSTALL_REFUSED",
                        "error": "protected judgments require explicit confirmation (confirm_protected=true) to uninstall",
                        "asset_id": removed.get("asset_id"),
                        "version": removed.get("version"),
                    }
                keychain_info = self._cleanup_protected_keychain(removed, key_cleaner=key_cleaner)
                if not keychain_info.get("ok"):
                    return {
                        "ok": False,
                        "code": keychain_info.get("code") or "KDNA_PROTECTION_KEYCHAIN_CLEANUP_FAILED",
                        "error": keychain_info.get("error") or "failed to clean up protected Keychain entry",
                        "asset_id": removed.get("asset_id"),
                        "version": removed.get("version"),
                    }
            fname = Path(removed["file"]).name
            self._mark_self_write(fname)
            data["assets"] = [cur for cur in data["assets"] if cur is not removed]
            data["updated_at"] = _now_iso()
            self._write_index(data)
        for sub in (ASSETS_DIR, TRASH_DIR):
            f = self.root / sub / Path(removed["file"]).name
            if f.is_file():
                f.unlink()
        if is_protected:
            self._note_audit(
                str(removed.get("asset_id") or asset_id),
                "protected_uninstall",
                f"uninstalled protected version {removed.get('version')} (keychain_cleaned={bool((keychain_info or {}).get('cleaned'))})",
            )
            return {
                "ok": True,
                "removed": removed,
                "protected": True,
                "keychain_cleaned": bool((keychain_info or {}).get("cleaned")),
            }
        return {"ok": True, "removed": removed}

    def set_state(
        self, asset_id: str, state: str, version: Optional[str] = None
    ) -> dict[str, Any]:
        if state not in ("enabled", "disabled"):
            return {"ok": False, "error": "state must be enabled|disabled"}
        with self._lock:
            data, health = self._read_index()
            if data is None:
                return {"ok": False, "error": "index missing or corrupt — reindex first"}
            entry, error = self._resolve_entry(data, asset_id, version)
            if error:
                return error
            entry["state"] = state
            data["updated_at"] = _now_iso()
            self._write_index(data)
            return {"ok": True, "entry": entry}

    # -- W11 lifecycle & archiving --------------------------------------------

    def _find_entry(self, data: dict[str, Any], asset_id: str) -> Optional[dict[str, Any]]:
        for cur in data["assets"]:
            if cur.get("asset_id") == asset_id:
                return cur
        return None

    def _find_version(
        self,
        data: dict[str, Any],
        asset_id: str,
        version: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Find an entry by asset id and (when given) exact version."""
        for cur in data["assets"]:
            if cur.get("asset_id") != asset_id:
                continue
            if version is None or cur.get("version") == version:
                return cur
        return None

    def _resolve_entry(
        self,
        data: dict[str, Any],
        asset_id: str,
        version: Optional[str] = None,
        *,
        include_hidden: bool = True,
    ) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
        """Resolve one exact entry for version-aware operations.

        A single-version library keeps the old call shape (version omitted).
        Multiple versions require an explicit version: the library never guesses
        the first/latest and never applies a destructive action to all versions.
        """
        matches = [
            cur for cur in data["assets"]
            if cur.get("asset_id") == asset_id and (include_hidden or cur.get("visibility") != "hidden")
        ]
        if not matches:
            return None, {"ok": False, "error": f"not in library: {asset_id}"}
        if version is not None:
            for cur in matches:
                if cur.get("version") == version:
                    return cur, None
            return None, {
                "ok": False,
                "code": "KDNA_LIBRARY_VERSION_NOT_FOUND",
                "error": f"version not in library: {asset_id}@{version}",
                "asset_id": asset_id,
                "version": version,
            }
        if len(matches) > 1:
            return None, {
                "ok": False,
                "code": "KDNA_LIBRARY_VERSION_REQUIRED",
                "error": f"{asset_id} has multiple versions; specify version",
                "asset_id": asset_id,
                "versions": [cur.get("version") for cur in matches],
            }
        return matches[0], None

    def _soul_guard(self, entry: dict[str, Any], actor: str) -> Optional[str]:
        """W11 §3 soul protection: automation (non-user) must never modify a soul
        asset's lifecycle/usage/cleaned state. Returns an error string or None."""
        if entry.get("soul") and actor != "user":
            return (
                f"soul asset {entry.get('asset_id')} is protected from automatic "
                "modification — only explicit user action may change it"
            )
        return None

    def set_lifecycle(
        self,
        asset_id: str,
        lifecycle: str,
        *,
        actor: str = "user",
        confirm_soul: bool = False,
        version: Optional[str] = None,
    ) -> dict[str, Any]:
        """Explicit lifecycle change (W11 §1.1 — the machine never guesses types; this
        is user-or-declared). ``one-shot``/``soul`` only via explicit request; soul needs
        extra confirmation; automation (actor != "user") is refused for soul assets."""
        if lifecycle not in LIFECYCLE_VALUES:
            return {"ok": False, "error": f"lifecycle must be one of {LIFECYCLE_VALUES}"}
        with self._lock:
            data, health = self._read_index()
            if data is None:
                return {"ok": False, "error": "index missing or corrupt — reindex first"}
            entry, error = self._resolve_entry(data, asset_id, version)
            if error:
                return error
            if lifecycle == "soul" and not confirm_soul:
                return {
                    "ok": False,
                    "error": "soul requires explicit confirmation (confirm_soul=true)",
                }
            guard = self._soul_guard(entry, actor)
            if guard:
                self._note_audit(asset_id, "soul_guard_rejected", f"actor={actor}: {guard}")
                return {"ok": False, "error": guard}
            if entry.get("soul") and lifecycle != "soul" and not confirm_soul:
                # demoting a soul asset is itself a soul change — extra confirmation
                return {
                    "ok": False,
                    "error": "changing a soul asset's lifecycle requires confirmation (confirm_soul=true)",
                }
            entry["lifecycle"] = lifecycle
            entry["soul"] = lifecycle == "soul"
            data["updated_at"] = _now_iso()
            self._write_index(data)
            return {"ok": True, "entry": entry}

    def touch_usage(
        self, asset_id: str, version: Optional[str] = None
    ) -> dict[str, Any]:
        """Consumption signal (W11 §1.3): last_used + use_count++. Usage-driven promotion
        to ``high-frequency`` (lifecycle upgrade only — source/content untouched). This is
        a user-side consumption action; soul assets are usage-tracked but their lifecycle
        is never auto-changed beyond the explicit rules."""
        with self._lock:
            data, health = self._read_index()
            if data is None:
                b_entry, _ = self.resolve_builtin_path(asset_id, version)
                if b_entry is not None:
                    return {"ok": True, "builtin": True, "entry": b_entry}
                return {"ok": False, "error": "index missing or corrupt — reindex first"}
            entry, error = self._resolve_entry(data, asset_id, version)
            if error:
                if error.get("code") != "KDNA_LIBRARY_VERSION_REQUIRED":
                    b_entry, _ = self.resolve_builtin_path(asset_id, version)
                    if b_entry is not None:
                        return {"ok": True, "builtin": True, "entry": b_entry}
                return error
            usage = dict(entry.get("usage") or {})
            usage["last_used"] = _now_iso()
            usage["use_count"] = int(usage.get("use_count") or 0) + 1
            entry["usage"] = usage
            # usage-driven rise to high-frequency (official/user assets, §1.2). Never
            # auto-REGRESS; never touches soul/one-shot declared types.
            lc = entry.get("lifecycle") or "user"
            if (
                lc == "user"
                and usage["use_count"] >= HIGH_FREQ_USE_THRESHOLD
                and not entry.get("soul")
            ):
                entry["lifecycle"] = "high-frequency"
                self._note_audit(asset_id, "promote", f"user→high-frequency (use_count={usage['use_count']})")
            data["updated_at"] = _now_iso()
            self._write_index(data)
            return {"ok": True, "entry": entry}

    def _note_audit(self, asset_id: str, action: str, detail: str) -> None:
        """W11 §3.3 — every automation/lifecycle action writes an audit record. Best-effort
        append to ``.audit.log`` under the library root (visible, recoverable, never blocks)."""
        try:
            line = json.dumps({
                "ts": _now_iso(),
                "asset_id": asset_id,
                "action": action,
                "detail": detail,
            }, ensure_ascii=False, default=str)
            with (self.root / ".audit.log").open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass  # auditing must never break a library operation

    def facets(self, facet: Optional[str] = None) -> dict[str, Any]:
        """W11 §2 — iPhone-photos-style facet archive. Each facet is an in-memory filter +
        sort over the index (no file scan, no copy). Time buckets by added_at
        (today/this-week/this-month/older); frequency sorts by use_count; soul facet is
        read-only by construction (the rows carry soul=true)."""
        entries = self.assets(include_disabled=True)
        now = datetime.now(timezone.utc)

        def _bucket(added_at: Optional[str]) -> str:
            try:
                added = datetime.fromisoformat(added_at)
            except (TypeError, ValueError):
                return "older"
            age = now - added
            if age.days < 1:
                return "today"
            if age.days < 7:
                return "this-week"
            if age.days < 30:
                return "this-month"
            return "older"

        facets: dict[str, Any] = {
            "domain": {},
            "time": {},
            "frequency": {},
            "source": {},
            "soul": [],
        }
        for e in entries:
            facets["domain"].setdefault(e.get("domain") or "unknown", []).append(e)
            facets["time"].setdefault(_bucket(e.get("added_at")), []).append(e)
            facets["source"].setdefault(e.get("source") or "unknown", []).append(e)
            if e.get("soul"):
                facets["soul"].append(e)
        # frequency: ranked buckets by use_count (ties by last_used desc)
        facets["frequency"] = sorted(
            entries,
            key=lambda e: (
                -(int((e.get("usage") or {}).get("use_count") or 0)),
                (e.get("usage") or {}).get("last_used") or "",
            ),
        )
        if facet is not None:
            if facet not in facets:
                return {"ok": False, "error": f"unknown facet: {facet}"}
            return {"ok": True, "facet": facet, "facet_data": facets[facet]}
        return {"ok": True, "facets": facets}

    def idle_days(self) -> int:
        raw = os.environ.get(IDLE_DAYS_ENV)
        if raw:
            try:
                return max(1, int(raw))
            except (TypeError, ValueError):
                pass
        return DEFAULT_ONESHOT_IDLE_DAYS

    def to_clean(self) -> dict[str, Any]:
        """W11 §3.1 — one-shot assets idle past the threshold (default 7 days, configurable).
        Visible, recoverable, never silently deleted. idle = time since last_used (fallback
        added_at) exceeds the threshold."""
        days = self.idle_days()
        cutoff = datetime.now(timezone.utc).timestamp() - days * 86400

        def _last_active(e: dict[str, Any]) -> float:
            raw = (e.get("usage") or {}).get("last_used") or e.get("added_at")
            try:
                return datetime.fromisoformat(raw).timestamp()
            except (TypeError, ValueError):
                return 0.0

        aged = [
            e for e in self.assets(include_disabled=True)
            if e.get("lifecycle") == "one-shot" and _last_active(e) < cutoff
        ]
        return {"ok": True, "idle_days": days, "to_clean": aged}

    def clean(
        self, asset_id: str, *, actor: str = "user", version: Optional[str] = None
    ) -> dict[str, Any]:
        """W11 §3.1 — move a one-shot asset to the trash (recoverable, not a delete).
        The file moves to ``.trash/``; the entry is kept with state=cleaned so it stays
        visible and restorable. Non-one-shot assets are refused (type discipline)."""
        with self._lock:
            data, health = self._read_index()
            if data is None:
                return {"ok": False, "error": "index missing or corrupt — reindex first"}
            entry, error = self._resolve_entry(data, asset_id, version)
            if error:
                return error
            if entry.get("protected"):
                return {
                    "ok": False,
                    "code": "KDNA_PROTECTION_CLEAN_REFUSED",
                    "error": "protected judgments cannot be cleaned or trashed in F4-2",
                    "asset_id": entry.get("asset_id"),
                    "version": entry.get("version"),
                }
            if entry.get("lifecycle") != "one-shot":
                return {
                    "ok": False,
                    "error": f"only one-shot assets can be cleaned (got {entry.get('lifecycle')})",
                }
            guard = self._soul_guard(entry, actor)
            if guard:
                self._note_audit(asset_id, "soul_guard_rejected", f"actor={actor}: {guard}")
                return {"ok": False, "error": guard}
            self._ensure_layout()
            (self.root / TRASH_DIR).mkdir(parents=True, exist_ok=True)
            fname = Path(entry["file"]).name
            src = self.root / ASSETS_DIR / fname
            dst = self.root / TRASH_DIR / fname
            if src.is_file():
                shutil.move(str(src), str(dst))
            entry["state"] = "cleaned"
            entry["cleaned_at"] = _now_iso()
            entry["file"] = f"{TRASH_DIR}/{fname}"
            data["updated_at"] = _now_iso()
            self._write_index(data)
        self._note_audit(asset_id, "clean", f"one-shot cleaned → trash (actor={actor})")
        return {"ok": True, "entry": entry}

    def restore(
        self, asset_id: str, *, actor: str = "user", version: Optional[str] = None
    ) -> dict[str, Any]:
        """W11 §3.1 — bring a cleaned asset back from the trash to the main library.
        Recoverability is the point of the to-be-cleaned facet."""
        with self._lock:
            data, health = self._read_index()
            if data is None:
                return {"ok": False, "error": "index missing or corrupt — reindex first"}
            entry, error = self._resolve_entry(data, asset_id, version)
            if error:
                return error
            if entry.get("state") != "cleaned":
                return {
                    "ok": False,
                    "error": f"{asset_id}@{entry.get('version')} is not cleaned",
                }
            fname = Path(entry["file"]).name
            src = self.root / TRASH_DIR / fname
            dst = self.root / ASSETS_DIR / fname
            if src.is_file():
                shutil.move(str(src), str(dst))
            entry["state"] = "enabled"
            entry["cleaned_at"] = None
            entry["file"] = f"{ASSETS_DIR}/{fname}"
            data["updated_at"] = _now_iso()
            self._write_index(data)
        self._note_audit(asset_id, "restore", f"restored from trash (actor={actor})")
        return {"ok": True, "entry": entry}

    # -- query ----------------------------------------------------------------
    def assets(
        self,
        include_disabled: bool = True,
        include_hidden: bool = False,
        *,
        include_builtin: bool = False,
        lang: str = "",
    ) -> list[dict[str, Any]]:
        data, health = self._read_index()
        entries: list[dict[str, Any]] = []
        indexed_coords: set[tuple[str, str]] = set()
        if data is not None:
            for e in data["assets"]:
                # normalize v1 (pre-W11) entries on read — lifecycle defaults to "user"
                # (the approved default for existing user-installed assets).
                e = dict(e)
                e.setdefault("lifecycle", "user")
                e.setdefault("soul", False)
                e.setdefault("provenance", {})
                e.setdefault("usage", {"last_used": None, "use_count": 0})
                e.setdefault("visibility", "visible")
                aid = str(e.get("asset_id") or "")
                ver = str(e.get("version") or "")
                if aid and ver:
                    indexed_coords.add((aid, ver))
                if not include_hidden and e.get("visibility") == "hidden":
                    continue
                if include_disabled or e.get("state") != "disabled":
                    entries.append(e)
        if include_builtin and health != "corrupt":
            for b in self.builtin_assets(lang=lang):
                coord = (str(b.get("asset_id") or ""), str(b.get("version") or ""))
                if coord in indexed_coords:
                    continue
                entries.append(b)
        return entries

    def native_read(
        self,
        asset_id: str,
        version: Optional[str] = None,
        mode: str = "catalog",
        selection: Optional[dict[str, Any]] = None,
        budget: int = 1_000_000,
        *,
        catalog_asset_sha256: Optional[str] = None,
        view: str = "raw",
        compact: bool = False,
        budget_strategy: Optional[str] = None,
        use_session: bool = True,
    ) -> dict[str, Any]:
        """Read one installed (or bundled built-in) asset through the native contract (read-only).

        The library never fabricates a body: the result is the adapter's public
        channel projection plus the entry identity. Pass ``version`` when the
        library holds more than one version of the same asset. A task's pinned
        catalog lookup supplies its original SHA and leaves read history alone.
        When using the unpatched native adapter, reads reuse the warm persistent
        ``kdna read --session`` pool to avoid repeated Node.js cold starts.
        """
        if catalog_asset_sha256 is not None and (
            mode != "catalog" or not isinstance(version, str) or not version
            or not isinstance(catalog_asset_sha256, str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", catalog_asset_sha256)
        ):
            return {"ok": False, "error": "task catalog requires an exact version and asset SHA-256"}
        data, health = self._read_index()
        entry = self._find_version(data, asset_id, version) if data is not None else None
        is_builtin = False
        path: Optional[Path] = None
        if entry is None:
            b_entry, b_path = self.resolve_builtin_path(
                asset_id, version, expected_sha256=catalog_asset_sha256
            )
            if b_entry is not None and b_path is not None:
                entry = b_entry
                path = b_path
                is_builtin = True
            elif data is None:
                return {
                    "ok": False,
                    "error": "library index unavailable",
                    "index_health": health,
                }
            else:
                return {
                    "ok": False,
                    "error": "asset not found in library",
                    "asset_id": asset_id,
                    "version": version,
                }
        if entry.get("protected"):
            return {
                "ok": False,
                "code": "KDNA_PROTECTION_REQUIRES_KEY",
                "error": "this judgment is protected; use the protected read path",
                "asset_id": entry.get("asset_id"),
                "version": entry.get("version"),
            }
        if not is_builtin:
            path = (self.root / str(entry.get("file") or "")).resolve()
            try:
                path.relative_to(self.assets_dir.resolve())
            except ValueError:
                return {"ok": False, "error": "library entry escapes assets/"}
        assert path is not None
        # Same version, different bytes is a refusal, not a read: the entry's
        # recorded digest is what the identity means. Legacy entries without a
        # digest keep working, but never silently serve changed bytes for an
        # entry that has one. This runs before the CLI so a tampered file cannot
        # even reach the reader (or write a read receipt).
        expected = str(entry.get("sha256") or entry.get("asset_sha256") or "")
        observed_file_sha: Optional[str] = None
        if catalog_asset_sha256 is not None:
            if expected and expected != catalog_asset_sha256:
                return {"ok": False, "code": "KDNA_LIBRARY_FILE_CHANGED"}
            expected = catalog_asset_sha256
        if expected.startswith("sha256:") and len(expected) == 71:
            try:
                observed_file_sha = _sha256(path)
            except OSError:
                return {
                    "ok": False,
                    "code": "KDNA_LIBRARY_FILE_UNREADABLE",
                    "error": "the installed file cannot be read",
                    "asset_id": entry.get("asset_id"),
                    "version": entry.get("version"),
                }
            if observed_file_sha != expected:
                return {
                    "ok": False,
                    "code": "KDNA_LIBRARY_FILE_CHANGED",
                    "error": "the installed file no longer matches its recorded digest",
                    "asset_id": entry.get("asset_id"),
                    "version": entry.get("version"),
                    "expected_sha256": expected,
                    "observed_sha256": observed_file_sha,
                }
        use_pool = (
            use_session
            and _native.read is _ORIG_NATIVE_READ
            and _native._run is _ORIG_NATIVE_RUN
            and catalog_asset_sha256 is None
            and mode in ("overview", "catalog", "exact_selection")
            and os.environ.get("COWORKER_KDNA_DISABLE_SESSION_POOL") != "1"
        )
        result: Optional[dict[str, Any]] = None
        if use_pool:
            if mode == "overview":
                result = _native.session_read_overview(
                    str(path),
                    budget=budget,
                    budget_strategy=budget_strategy or "degrade",
                )
            elif mode == "catalog":
                result = _native.session_read_catalog(
                    str(path),
                    budget=budget,
                    view=view,
                )
            elif mode == "exact_selection" and isinstance(selection, dict):
                result = _native.session_read_exact(
                    str(path),
                    selection,
                    budget=budget,
                    view=view,
                    compact=compact,
                    budget_strategy=budget_strategy or ("degrade" if view == "body" else "strict"),
                )
            # Fall back transparently to one-shot read if the persistent session
            # is unavailable (e.g., an older explicit CLI binding in tests).
            if result is not None and result.get("error") in (
                "KDNA_SESSION_TUPLE_MISSING",
                "KDNA_CLI_SESSION_CLOSED",
                "KDNA_ARGUMENT_INVALID",
            ):
                result = None
        if result is None:
            result = _native.read(
                str(path),
                mode,
                budget,
                selection=selection,
                view=view,
                compact=compact,
                budget_strategy=budget_strategy,
            )
        if catalog_asset_sha256 is not None:
            if not result.get("ok"):
                return {"ok": False, "error": result.get("error")}
            if _observed_asset_sha(result) != expected:
                return {"ok": False, "code": "KDNA_LIBRARY_FILE_CHANGED"}
            return {"ok": True, "asset": result.get("asset"), "asset_sha256": expected, "catalog": result.get("catalog")}
        updated = (
            self._record_read(asset_id, version, result)
            if (result.get("ok") and not is_builtin)
            else None
        )
        result["read_recorded"] = updated is not None
        recorded = updated or entry
        result["entry"] = {
            "asset_id": recorded.get("asset_id"),
            "asset_uid": recorded.get("asset_uid"),
            "version": recorded.get("version"),
            "title": recorded.get("title"),
            "file": recorded.get("file"),
            "state": recorded.get("state"),
            "sha256": recorded.get("sha256"),
            "asset_sha256": recorded.get("asset_sha256"),
            "digest_c": recorded.get("digest_c"),
            "read_status": recorded.get("read_status"),
            "snapshot_id": recorded.get("snapshot_id"),
            **({"builtin": True, "source": "builtin"} if is_builtin else {}),
        }
        observed_artifact_digest = result.get("artifact_digest") or _observed_asset_sha(result)
        file_sha = observed_file_sha or recorded.get("asset_sha256") or recorded.get("sha256")
        result["file_sha256"] = file_sha
        if observed_artifact_digest:
            result["artifact_digest"] = observed_artifact_digest
        result["asset_sha256"] = (
            result.get("asset_sha256")
            or observed_artifact_digest
            or file_sha
        )
        return result

    def native_overview(
        self,
        asset_id: str,
        version: Optional[str] = None,
        *,
        budget: int = 32_000,
        budget_strategy: str = "degrade",
    ) -> dict[str, Any]:
        """Read a bounded ``kdna.read.overview/1.0.0`` summary via the pinned native CLI."""
        return self.native_read(
            asset_id,
            version,
            mode="overview",
            budget=budget,
            view="body",
            budget_strategy=budget_strategy,
        )

    def _record_read(
        self,
        asset_id: str,
        version: Optional[str],
        result: dict[str, Any],
        *,
        protected_evidence: Optional[dict[str, Any]] = None,
    ) -> Optional[dict[str, Any]]:
        """Write back the successful read coordinates to the exact version entry.

        Catalog and exact reads update the entry so a later list never shows
        ``not_read`` for an asset that was read. A failed read never updates it.
        """
        with self._lock:
            data, _ = self._read_index()
            if data is None:
                return None
            entry = self._find_version(data, asset_id, version)
            if entry is None:
                return None
            now = _now_iso()
            incoming = result.get("status")
            current = entry.get("read_status")
            if current not in _READ_STATUS_RANK:
                current = "not_read"
            current_rank = _READ_STATUS_RANK[current]
            incoming_rank = _READ_STATUS_RANK.get(incoming, -1)
            if incoming_rank > current_rank:
                # Highest achieved state owns read_status and its coordinates.
                entry["read_status"] = incoming
                entry["read_channel"] = result.get("channel")
                entry["snapshot_id"] = result.get("snapshot_id")
                entry["tuple"] = result.get("tuple")
                entry["read_budget"] = result.get("budget")
                entry["read_diagnostics"] = result.get("diagnostics") or []
                entry["read_at"] = now
            # The latest action is recorded separately; a catalog read never
            # downgrades an already-read (ready) entry.
            entry["last_read_status"] = incoming
            entry["last_read_at"] = now
            entry["last_snapshot_id"] = result.get("snapshot_id")
            observed = _observed_asset_sha(result)
            if observed:
                entry["asset_sha256"] = observed
            observed_dc = _observed_digest_c({}, native_read=result)
            if observed_dc:
                entry["digest_c"] = observed_dc
            read_uid = ((result.get("asset") or {}).get("asset_uid")
                        if isinstance(result.get("asset"), dict) else None)
            if isinstance(read_uid, str) and read_uid.strip():
                entry["asset_uid"] = read_uid.strip()
            if protected_evidence:
                protection = entry.get("protection")
                if not isinstance(protection, dict):
                    protection = {}
                protection["last_read"] = dict(protected_evidence)
                entry["protection"] = protection
                if protection.get("slots"):
                    entry.pop("protection_recovery_required", None)
            data["updated_at"] = now
            self._write_index(data)
            return entry

    _CJK_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")

    @classmethod
    def _tokenize(cls, q: str) -> list[str]:
        """Whitespace tokens plus CJK character-bigrams.

        Chinese queries carry no spaces, so whitespace splitting alone yields one
        giant token that never substring-matches. Bigrams over each CJK run are
        the standard dependency-free answer for a keyword surface (deterministic;
        semantic ranking is the documented later step, Wave 10 §5.4).
        """
        out: list[str] = []
        for tok in (q or "").lower().split():
            runs = cls._CJK_RUN.findall(tok)
            if not runs:
                out.append(tok)
                continue
            for residue in cls._CJK_RUN.sub(" ", tok).split():
                out.append(residue)
            for run in runs:
                if len(run) <= 2:
                    out.append(run)
                else:
                    out.extend(run[i : i + 2] for i in range(len(run) - 1))
        return list(dict.fromkeys(t for t in out if t))

    @staticmethod
    def _score(entry: dict[str, Any], tokens: list[str]) -> int:
        """Deterministic relevance: keyword hit 3, title 2, summary/domain/id 1
        (per token). Case-insensitive substring matching."""
        score = 0
        hay_kw = " ".join(entry.get("keywords") or []).lower()
        hay_title = (entry.get("title") or "").lower()
        hay_body = " ".join(
            [
                entry.get("summary") or "",
                entry.get("domain") or "",
                entry.get("asset_id") or "",
            ]
        ).lower()
        for tok in tokens:
            if tok in hay_kw:
                score += 3
            if tok in hay_title:
                score += 2
            if tok in hay_body:
                score += 1
        return score

    def search(
        self,
        q: str = "",
        domain: Optional[str] = None,
        limit: int = 20,
        include_disabled: bool = False,
        *,
        include_builtin: bool = False,
        lang: str = "",
    ) -> list[dict[str, Any]]:
        """Domain filter + keyword search over the in-memory index. Bounded by
        design: the index is small (B2 acceptance: 20 assets < 100 ms)."""
        tokens = self._tokenize(q)
        out: list[tuple[int, dict[str, Any]]] = []
        for entry in self.assets(
            include_disabled=include_disabled,
            include_builtin=include_builtin,
            lang=lang,
        ):
            if domain and entry.get("domain") != domain:
                continue
            if tokens:
                s = self._score(entry, tokens)
                if s == 0:
                    continue
            else:
                s = 0
            # W11 §3.2 high-frequency float-up: usage/lifecycle boosts the keyword score,
            # never overrides it (a non-matching asset is still excluded).
            s += self._usage_boost(entry)
            out.append((s, entry))
        # score desc, then same-domain priority (C3 §7, 小者先), then title for stability
        out.sort(key=lambda pair: (
            -pair[0],
            pair[1].get("priority") or 0,
            pair[1].get("title") or "",
        ))
        return [{**e, "score": s} for s, e in out[: max(1, int(limit))]]

    @staticmethod
    def _usage_boost(entry: dict[str, Any]) -> int:
        """Deterministic usage/lifecycle weight layered on the keyword score (W11 §3.2)."""
        lc = entry.get("lifecycle")
        boost = 0
        if lc == "high-frequency":
            boost += 2
        elif lc == "soul":
            boost += 1  # a bottom-line judgment is worth surfacing on a close call
        boost += min(int((entry.get("usage") or {}).get("use_count") or 0), 3)
        return boost

    def recommend(self, query: str, limit: int = 5) -> dict[str, Any]:
        """The contract-7th-element hook: recommend steering judgments from the
        WHOLE library for a goal/task description. Keyword-ranked today (the
        measured, dependency-free surface); embedding-based semantics are the
        documented optional later step (Wave 10 §5.4). W11 §3.2: the usage/lifecycle
        boost re-ranks matched results so high-frequency assets float up. C3 §7:
        same-domain hits carry an explicit same_domain_count so multi-asset domains
        surface their priority (小者先, never runtime-reconciled)."""
        all_entries = self.assets(include_disabled=False)
        domain_counts: dict[str, int] = {}
        for e in all_entries:
            d = e.get("domain") or "unknown"
            domain_counts[d] = domain_counts.get(d, 0) + 1
        results = self.search(q=query, limit=max(10, int(limit)))
        for r in results:
            r["same_domain_count"] = domain_counts.get(r.get("domain") or "unknown", 0)
        return {
            "ok": True,
            "query": query,
            "method": "keyword+usage",
            "recommendations": results[: int(limit)],
        }

    # -- rebuild ----------------------------------------------------------------
    def reindex(
        self,
        protection_inspector: Optional[Callable[[Path], dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Rebuild the index from the files under ``assets/`` AND ``.trash/`` — the
        recovery path for a corrupt or sync-conflicted index. Previous enabled/disabled
        state, source, lifecycle metadata and the cleaned flag survive when the old index
        is still readable. Trash files rebuild as ``state=cleaned`` so a W11 cleaned asset
        stays RECOVERABLE through a rebuild (one-shot clean-recoverable acceptance).

        ``protection_inspector`` is an optional passwordless inspect callback. When
        supplied it recovers protected slot metadata after index loss; without it
        the entry stays protected/hidden and is marked ``protection_recovery_required``.
        """
        prior_by_id: dict[str, dict[str, Any]] = {}
        prior_by_version: dict[tuple[str, str], dict[str, Any]] = {}
        data, health = self._read_index()
        if data is not None:
            for e in data["assets"]:
                asset_id = e.get("asset_id")
                if not asset_id:
                    continue
                prior_by_id.setdefault(asset_id, e)
                prior_by_version[(asset_id, e.get("version"))] = e

        rebuilt: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        protection_recovered = 0
        self._ensure_layout()

        def _from_file(f: Path, sub: str) -> None:
            if not f.is_file() or f.suffix != ".kdna":
                return
            inspected = _core.inspect(str(f))
            manifest = (inspected.get("layout") or {}).get("manifest") or {}
            if not manifest.get("asset_id"):
                # Native 0.6 containers are not readable by the legacy Core;
                # their public kdna.json is still the discovery profile.
                manifest = _native_manifest(f)
            if not manifest.get("asset_id"):
                errors.append({"file": f.name, "error": "unreadable manifest"})
                return
            old = prior_by_version.get(
                (manifest["asset_id"], manifest.get("version"))
            ) or prior_by_id.get(manifest["asset_id"])
            # Read coordinates are version-specific: never copy 1.1.0's
            # snapshot/tuple/read status onto a 1.0.0 file.
            same_version = (
                old
                if old is not None and old.get("version") == manifest.get("version")
                else None
            )
            entry = self._entry(
                f,
                f.name,
                manifest,
                _sha256(f),
                (old or {}).get("source", "unknown") if old else "unknown",
                lifecycle=(old or {}).get("lifecycle"),
                provenance=(old or {}).get("provenance"),
            )
            if old:
                entry["state"] = old.get("state", "enabled")
                entry["added_at"] = old.get("added_at", entry["added_at"])
                entry["usage"] = old.get("usage", entry["usage"])
                entry["lifecycle"] = old.get("lifecycle", entry["lifecycle"])
                entry["soul"] = old.get("soul", entry["soul"])
                entry["provenance"] = old.get("provenance", entry["provenance"])
                entry["priority"] = old.get("priority", entry["priority"])
                entry["cleaned_at"] = old.get("cleaned_at")
                entry["visibility"] = old.get("visibility", "visible")
                if same_version is not None:
                    for key in (
                        "asset_sha256",
                        "asset_uid",
                        "digest_c",
                        "tuple",
                        "snapshot_id",
                        "read_status",
                        "read_channel",
                        "read_budget",
                        "read_diagnostics",
                        "protection",
                    ):
                        if same_version.get(key) is not None:
                            entry[key] = same_version[key]
            if entry.get("protected"):
                nonlocal protection_recovered
                if old is None:
                    # A protected asset rebuilt from files alone has no visibility
                    # metadata. Keep personal protected entries out of default
                    # lists until the user explicitly restores them.
                    entry["visibility"] = "hidden"
                    # External files may carry descriptive metadata in plaintext;
                    # never copy it into a rebuilt index. Work-created files keep
                    # their two fixed neutral strings.
                    title = manifest.get("title") if isinstance(manifest.get("title"), str) else ""
                    summary = manifest.get("summary") if isinstance(manifest.get("summary"), str) else ""
                    keywords = manifest.get("keywords") if isinstance(manifest.get("keywords"), list) else []
                    if (
                        title != PROTECTED_NEUTRAL_TITLE
                        or summary != PROTECTED_NEUTRAL_SUMMARY
                        or keywords
                    ):
                        entry["title"] = PROTECTED_IMPORT_NEUTRAL_TITLE
                        entry["summary"] = ""
                        entry["keywords"] = []
                        entry["domain"] = ""
                protection = entry.get("protection")
                old_key_ref = (
                    protection.get("key_ref")
                    if isinstance(protection, dict) else None
                )
                if not isinstance(protection, dict) or not protection.get("slots"):
                    inspected = None
                    if protection_inspector is not None:
                        try:
                            inspected = protection_inspector(f)
                        except Exception:
                            inspected = {
                                "ok": False,
                                "code": "KDNA_PROTECTION_INSPECT_UNSUPPORTED",
                            }
                    if inspected and inspected.get("ok"):
                        digests = inspected.get("digests") or {}
                        slots = list(inspected.get("slots") or [])
                        entry["protection"] = {
                            "kind": "password",
                            "slots": slots,
                            "has_recovery": bool(inspected.get("has_recovery")),
                            "key_ref": old_key_ref,
                            "inspect": {
                                "A": digests.get("A"),
                                "C": digests.get("C"),
                                "E": digests.get("E"),
                                "slots": slots,
                                "at": _now_iso(),
                                "source": "reindex_inspect",
                            },
                        }
                        if not entry.get("digest_c"):
                            recovered_dc = _observed_digest_c({"digests": digests})
                            if recovered_dc:
                                entry["digest_c"] = recovered_dc
                        protection_recovered += 1
                        if old_key_ref:
                            entry.pop("protection_recovery_required", None)
                        else:
                            entry["protection_recovery_required"] = True
                    else:
                        # A protected container whose prior protection metadata is
                        # gone stays protected but carries no key reference; it
                        # cannot be silently downgraded to a public asset.
                        entry["protection"] = None
                        entry["protection_recovery_required"] = True
                        if inspected:
                            errors.append({
                                "file": f.name,
                                "code": inspected.get("code")
                                or "KDNA_PROTECTION_INSPECT_UNSUPPORTED",
                            })
                elif not old_key_ref:
                    entry["protection_recovery_required"] = True
            if sub == TRASH_DIR:
                entry["state"] = "cleaned"
                entry["file"] = f"{TRASH_DIR}/{f.name}"
                if "cleaned_at" not in entry or not entry["cleaned_at"]:
                    entry["cleaned_at"] = _now_iso()
            rebuilt.append(entry)

        for f in sorted(self.assets_dir.iterdir()):
            _from_file(f, ASSETS_DIR)
        trash = self.root / TRASH_DIR
        if trash.is_dir():
            for f in sorted(trash.iterdir()):
                _from_file(f, TRASH_DIR)

        new_data = self._blank_index()
        new_data["assets"] = rebuilt
        with self._lock:
            self._write_index(new_data)
        return {
            "ok": True,
            "previous_index_health": health,
            "rebuilt": len(rebuilt),
            "protection_recovered": protection_recovered,
            "errors": errors,
        }

    # -- Layer-1 cross-asset relation helpers (read-only over library.json) ----

    def resolve_by_coordinate(
        self,
        *,
        asset_id: str,
        asset_version: Optional[str] = None,
        asset_uid: Optional[str] = None,
        include_hidden: bool = True,
    ) -> list[dict[str, Any]]:
        """Look up indexed entries matching ``asset_id`` / ``asset_uid`` (and optional version)."""
        matches: list[dict[str, Any]] = []
        for entry in self.assets(include_disabled=True, include_hidden=include_hidden):
            id_match = bool(asset_id and entry.get("asset_id") == asset_id)
            uid_match = bool(asset_uid and entry.get("asset_uid") == asset_uid)
            if not (id_match or uid_match):
                continue
            if asset_version is not None and entry.get("version") != asset_version:
                continue
            matches.append(entry)
        return matches

    def canonical_digest_c(
        self, asset_id: str, version: Optional[str] = None
    ) -> Optional[str]:
        """Return the cached canonical content digest (``digest_c``) for a coordinate."""
        rows = self.resolve_by_coordinate(
            asset_id=asset_id, asset_version=version, include_hidden=True
        )
        if not rows:
            return None
        if version is None and len(rows) > 1:
            return None
        entry = rows[0]
        cached = entry.get("digest_c")
        if isinstance(cached, str) and cached.startswith("sha256:"):
            return cached
        file_rel = str(entry.get("file") or "")
        if file_rel:
            candidate = self.root / file_rel
            if candidate.is_file():
                return _observed_digest_c(_native_manifest(candidate))
        return None

    def asset_graph(self, state_dir: Optional[str | Path] = None) -> Any:
        """Open the Layer-1 ``InterAssetLinkGraph`` at ``<state_dir>/library/asset-graph.json``."""
        from .inter_asset_links import InterAssetLinkGraph

        return InterAssetLinkGraph(state_dir=state_dir)


def _is_watchable_kdna_file(path: Path) -> bool:
    name = path.name
    if not name or name.startswith(".") or name.endswith(".tmp") or ".tmp." in name:
        return False
    return path.suffix == ".kdna" and path.is_file()


class LibraryAssetsWatcher:
    """Debounced, non-polling filesystem watcher for ``~/kdna-library/assets/``.

    Uses ``watchdog`` when installed, otherwise uses OS kernel ``select.kqueue()``
    (``KQ_FILTER_VNODE``) on macOS/BSD so zero background polling timer runs.
    Ignores ``.tmp`` atomic files, dotfiles, and self-writes recorded by ``KdnaLibrary``.
    On external `.kdna` drops/removals/changes, reindexes the library and invokes ``on_change``.
    """

    def __init__(
        self,
        library: KdnaLibrary,
        *,
        on_change: Optional[Callable[[dict[str, Any]], None]] = None,
        protection_inspector: Optional[Callable[[Path], dict[str, Any]]] = None,
        debounce_seconds: float = 0.35,
    ) -> None:
        self.library = library
        self.on_change = on_change
        self.protection_inspector = protection_inspector
        self.debounce_seconds = max(0.05, float(debounce_seconds))
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._observer: Optional[Any] = None
        self._debounce_timer: Optional[threading.Timer] = None
        self._state_lock = threading.Lock()
        self._snapshot: dict[str, tuple[int, int]] = {}
        self.backend: str = "none"

    def _take_snapshot(self) -> dict[str, tuple[int, int]]:
        assets_dir = self.library.assets_dir
        if not assets_dir.is_dir():
            return {}
        snap: dict[str, tuple[int, int]] = {}
        try:
            for item in assets_dir.iterdir():
                if not _is_watchable_kdna_file(item):
                    continue
                try:
                    st = item.stat()
                    snap[item.name] = (st.st_size, st.st_mtime_ns)
                except OSError:
                    continue
        except OSError:
            pass
        return snap

    def process_once(self) -> Optional[dict[str, Any]]:
        """Diff current ``assets/`` against last snapshot; reindex & notify if external changes occurred."""
        with self._state_lock:
            current = self._take_snapshot()
            prev = self._snapshot
            added = sorted(k for k in current if k not in prev)
            removed = sorted(k for k in prev if k not in current)
            changed = sorted(k for k in current if k in prev and current[k] != prev[k])
            self._snapshot = current

        external_added = [f for f in added if not self.library.is_recent_self_write(f)]
        external_removed = [f for f in removed if not self.library.is_recent_self_write(f)]
        external_changed = [f for f in changed if not self.library.is_recent_self_write(f)]
        if not (external_added or external_removed or external_changed):
            return None

        rebuilt = self.library.reindex(protection_inspector=self.protection_inspector)
        event = {
            "reason": "filesystem_watch",
            "added": external_added,
            "removed": external_removed,
            "changed": external_changed,
            "rebuilt": rebuilt.get("rebuilt", 0),
        }
        if self.on_change is not None:
            try:
                self.on_change(event)
            except Exception:
                pass
        return event

    def _schedule_debounced(self) -> None:
        with self._state_lock:
            if self._stop_event.is_set():
                return
            if self._debounce_timer is not None:
                self._debounce_timer.cancel()
            timer = threading.Timer(self.debounce_seconds, self.process_once)
            timer.daemon = True
            self._debounce_timer = timer
            timer.start()

    def _start_watchdog(self) -> bool:
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except ImportError:
            return False

        watcher = self

        class _Handler(FileSystemEventHandler):
            def on_any_event(self, event: Any) -> None:
                src = Path(getattr(event, "src_path", "") or "")
                dst = Path(getattr(event, "dest_path", "") or "")
                candidates = [p for p in (src, dst) if p.name]
                if not any(
                    p.suffix == ".kdna" and not p.name.startswith(".") and ".tmp" not in p.name
                    for p in candidates
                ):
                    return
                watcher._schedule_debounced()

        observer = Observer()
        observer.daemon = True
        observer.schedule(_Handler(), str(self.library.assets_dir), recursive=False)
        observer.start()
        self._observer = observer
        self.backend = "watchdog"
        return True

    def _start_kqueue(self) -> bool:
        if not hasattr(select, "kqueue") or not hasattr(select, "KQ_FILTER_VNODE"):
            return False
        assets_dir = self.library.assets_dir
        assets_dir.mkdir(parents=True, exist_ok=True)
        flags = getattr(os, "O_EVTONLY", os.O_RDONLY)
        try:
            dir_fd = os.open(str(assets_dir), flags)
        except OSError:
            return False

        kq = select.kqueue()
        fflags = (
            getattr(select, "KQ_NOTE_WRITE", 0)
            | getattr(select, "KQ_NOTE_EXTEND", 0)
            | getattr(select, "KQ_NOTE_RENAME", 0)
            | getattr(select, "KQ_NOTE_DELETE", 0)
        )
        kev = select.kevent(
            dir_fd,
            filter=select.KQ_FILTER_VNODE,
            flags=select.KQ_ADD | select.KQ_CLEAR,
            fflags=fflags,
        )
        try:
            kq.control([kev], 0, 0)
        except OSError:
            kq.close()
            os.close(dir_fd)
            return False

        def _loop() -> None:
            try:
                while not self._stop_event.is_set():
                    try:
                        events = kq.control(None, 1, 0.5)
                    except OSError:
                        break
                    if events and not self._stop_event.is_set():
                        self._schedule_debounced()
            finally:
                try:
                    kq.close()
                except OSError:
                    pass
                try:
                    os.close(dir_fd)
                except OSError:
                    pass

        thread = threading.Thread(target=_loop, name="kdna-library-kqueue-watcher", daemon=True)
        thread.start()
        self._thread = thread
        self.backend = "kqueue"
        return True

    def start(self) -> bool:
        """Start watching ``library.assets_dir``. Returns True when an OS-event watcher is active."""
        self.library.assets_dir.mkdir(parents=True, exist_ok=True)
        self._stop_event.clear()
        with self._state_lock:
            self._snapshot = self._take_snapshot()
        if self._start_watchdog():
            return True
        if self._start_kqueue():
            return True
        self.backend = "none"
        return False

    def stop(self) -> None:
        self._stop_event.set()
        with self._state_lock:
            if self._debounce_timer is not None:
                self._debounce_timer.cancel()
                self._debounce_timer = None
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=2.0)
            except Exception:
                pass
            self._observer = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

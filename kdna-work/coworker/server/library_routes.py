"""B2 — judgment library REST surface.

Thin HTTP over ``coworker.tools.kdna_library.KdnaLibrary`` (see that module for
the layout rules): status / assets / install / uninstall / state / search /
recommend / reindex. Mounted via a single ``register_library_routes(app,
manager)`` call, same pattern as the KDNA and local-setup routes.

The library root defaults to ``~/kdna-library`` (override:
``$COWORKER_LIBRARY_DIR``) — deliberately user-level so it can live inside a
Drive-synced folder (the BYO sync story, Wave 10 §D2).
"""

from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import re
import stat
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi.responses import JSONResponse, Response

from ..secrets import state_dir
from ..tools import kdna_packs as _packs
from ..tools.kdna_authoring import create_from_draft
from ..tools.kdna_library import MAX_MANIFEST_BYTES, KdnaLibrary
from ..tools.kdna_protection import PROTECTED_REPRESENTATION, KdnaProtectionService
from ..tools.kdna_revision import revise_from_draft

#: Maximum raw .kdna container size served to the Browser Web Worker reader.
MAX_RAW_ASSET_BYTES = 25 * 1024 * 1024

#: Official Judgment Asset Library catalog schema and allowlisted public endpoints.
CATALOG_SCHEMA = "kdna.library.catalog/2.0.0"
CATALOG_CACHE_FILENAME = "catalog-cache.json"
OVERSEAS_CATALOG_URL = "https://aikdna.com/library/catalog-v1.json"
MAX_CATALOG_BYTES = 512 * 1024
CATALOG_FETCH_TIMEOUT_SECONDS = 15
EXEMPLAR_DOWNLOAD_TIMEOUT_SECONDS = 45

ALLOWED_EXEMPLAR_URL_PREFIXES = (
    "https://dl.aikdna.com/whitepaper/",
    "https://dl.aikdna.com/exemplars/",
    "https://dl.aikdna.com/library/",
    "https://aikdna.com/downloads/exemplars/v1/",
    "https://aikdna.com/downloads/library/v1/",
    "https://aikdna.com/downloads/whitepaper/",
    "https://github.com/aikdna/kdna-assets/releases/download/",
)

WHITEPAPER_ZH_FILENAME = "kdna-whitepaper-2.2.2.zh-CN.kdna"
WHITEPAPER_EN_FILENAME = "kdna-whitepaper-2.2.2.en.kdna"
WHITEPAPER_ZH_SHA256 = "983dc6dde119cd71c23f4155b574f2ae766147090c4c2729de58ecdb18ce12f4"
WHITEPAPER_EN_SHA256 = "1f9caa0702b67da0ba107886b41e8086cb26b95edfe443b003684e621d2f0dc4"
WHITEPAPER_ZH_BYTES = 5_385_169
WHITEPAPER_EN_BYTES = 5_600_956

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

ENCYCLOPEDIA_EDITIONS: dict[str, dict[str, Any]] = {
    "zh-CN": {
        "slug": "kdna-whitepaper",
        "workSlug": "kdna-whitepaper",
        "asset_id": "asset:kdna-whitepaper",
        "version": "2.2.2",
        "language": "zh-CN",
        "title": "KDNA 白皮书",
        "titleEn": "KDNA Whitepaper (Chinese)",
        "author": "张零",
        "license": "CC-BY-4.0",
        "judgmentCount": 44,
        "fileName": WHITEPAPER_ZH_FILENAME,
        "bytes": WHITEPAPER_ZH_BYTES,
        "sha256": WHITEPAPER_ZH_SHA256,
        "featured": True,
        "bundled": True,
    },
    "en": {
        "slug": "kdna-whitepaper-en",
        "workSlug": "kdna-whitepaper",
        "asset_id": "asset:kdna-whitepaper",
        "version": "2.2.2",
        "language": "en",
        "title": "KDNA Whitepaper",
        "titleEn": "KDNA Whitepaper (English)",
        "author": "Zhang Ling",
        "license": "CC-BY-4.0",
        "judgmentCount": 44,
        "fileName": WHITEPAPER_EN_FILENAME,
        "bytes": WHITEPAPER_EN_BYTES,
        "sha256": WHITEPAPER_EN_SHA256,
        "featured": True,
        "bundled": True,
    },
}


def _sample_search_dirs() -> list[Path]:
    dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            dirs.append(Path(meipass) / "coworker" / "data" / "samples")
    coworker_dir = Path(__file__).resolve().parent.parent
    dirs.append(coworker_dir / "data" / "samples")
    dirs.append(coworker_dir.parent / "surfaces" / "gui" / "src-tauri" / "resources" / "samples")
    return dirs


def find_bundled_encyclopedia_file(language_or_slug: str = "zh-CN") -> tuple[Optional[dict[str, Any]], Optional[Path]]:
    raw = (language_or_slug or "zh-CN").strip()
    if raw in ("en", "kdna-whitepaper-en"):
        meta = ENCYCLOPEDIA_EDITIONS["en"]
    elif raw in ("zh-CN", "zh", "kdna-whitepaper"):
        meta = ENCYCLOPEDIA_EDITIONS["zh-CN"]
    else:
        return None, None
    fname = meta["fileName"]
    for directory in _sample_search_dirs():
        candidate = directory / fname
        if candidate.is_file() and not candidate.is_symlink():
            return meta, candidate
    return meta, None


def _bundled_catalog_document() -> dict[str, Any]:
    """Bundled-first ``kdna.library.catalog/2.0.0`` document.

    Follows Built-in Starter Boundary: built-in starter is bilingual KDNA Whitepaper 2.2.2 with
    ``urls.domestic: null``; official exemplars and whitepaper editions
    download zero-login from Cloudflare R2 (``dl.aikdna.com``) or public
    GitHub Releases (never CN ECS).
    """
    return {
        "schema": CATALOG_SCHEMA,
        "updatedAt": "2026-12-24T00:00:00Z",
        "works": [
            {
                "workSlug": "kdna-whitepaper",
                "workId": "asset:kdna-whitepaper",
                "version": "2.2.2",
                "category": "official",
                "judgmentCount": 44,
                "license": "CC-BY-4.0",
                "bundled": True,
                "title": {"zh-CN": "KDNA 白皮书", "en": "KDNA Whitepaper"},
                "author": {"zh-CN": "张零", "en": "Zhang Ling"},
                "sourceNote": {
                    "zh-CN": "KDNA 官方首部内置双语判断资产（百科书）",
                    "en": "Official Built-in Bilingual Starter Judgment Asset",
                },
                "summary": {
                    "zh-CN": "从“你的思考、判断与品味本身就是‘作品’”出发，完整阐述判断系统的结构、人机共创、按需消费、本地保护与版本演进。",
                    "en": "Articulates how judgment systems are structured, co-created with AI, selectively consumed, locally protected, and revised over time.",
                },
                "editions": {
                    "zh-CN": {
                        "language": "zh-CN",
                        "bundledSampleSlug": "kdna-whitepaper",
                        "fileName": WHITEPAPER_ZH_FILENAME,
                        "bytes": WHITEPAPER_ZH_BYTES,
                        "sha256": WHITEPAPER_ZH_SHA256,
                        "urls": {
                            "domestic": None,
                            "overseas": f"https://dl.aikdna.com/whitepaper/2.2.2/{WHITEPAPER_ZH_FILENAME}",
                            "fallback": f"https://github.com/aikdna/kdna-assets/releases/download/kdna-whitepaper-2.2.2/{WHITEPAPER_ZH_FILENAME}",
                        },
                    },
                    "en": {
                        "language": "en",
                        "bundledSampleSlug": "kdna-whitepaper-en",
                        "fileName": WHITEPAPER_EN_FILENAME,
                        "bytes": WHITEPAPER_EN_BYTES,
                        "sha256": WHITEPAPER_EN_SHA256,
                        "urls": {
                            "domestic": None,
                            "overseas": f"https://dl.aikdna.com/whitepaper/2.2.2/{WHITEPAPER_EN_FILENAME}",
                            "fallback": f"https://github.com/aikdna/kdna-assets/releases/download/kdna-whitepaper-2.2.2/{WHITEPAPER_EN_FILENAME}",
                        },
                    },
                },
            },
            {
                "workSlug": "human-writing-system",
                "workId": "asset:human-writing-system",
                "version": "1.0.1",
                "category": "writing",
                "judgmentCount": 22,
                "license": "Apache-2.0",
                "bundled": False,
                "title": {"zh-CN": "「活人感写作」判断系统", "en": "Human Writing Judgment System"},
                "author": {"zh-CN": "AIKDNA 官方示范", "en": "AIKDNA Official Exemplar"},
                "sourceNote": {
                    "zh-CN": "官方开源示范判断资产 · Apache-2.0 · 免登录按需下载",
                    "en": "Official Open-Source Exemplar · Apache-2.0 · Zero-login download",
                },
                "summary": {
                    "zh-CN": "给文章去 AI 味的 KDNA 判断资产 · 5 章 22 个核心议题，含零误杀保护与语域门禁。",
                    "en": "22 connected editorial judgments across 5 chapters for natural, grounded nonfiction writing with zero false-positive rewriting.",
                },
                "editions": {
                    "zh-CN": {
                        "language": "zh-CN",
                        "fileName": "kdna-human-writing-system-1.0.1.zh-CN.kdna",
                        "bytes": 2_410_901,
                        "sha256": "6ef9948f399bfde2abafc52f2f18321ac6fe54fde0ee3286c70c32cd1e1724d7",
                        "urls": {
                            "domestic": None,
                            "overseas": "https://aikdna.com/downloads/exemplars/v1/kdna-human-writing-system-1.0.1.zh-CN.kdna",
                            "fallback": "https://github.com/aikdna/kdna-assets/releases/download/kdna-human-writing-system-1.0.1/kdna-human-writing-system-1.0.1.zh-CN.kdna",
                        },
                    },
                    "en": {
                        "language": "en",
                        "fileName": "kdna-human-writing-system-1.0.1.en.kdna",
                        "bytes": 2_396_578,
                        "sha256": "21d15c7fc7ab047609780c1e562597077f85c9afced7252b1973612887d0b72b",
                        "urls": {
                            "domestic": None,
                            "overseas": "https://aikdna.com/downloads/exemplars/v1/kdna-human-writing-system-1.0.1.en.kdna",
                            "fallback": "https://github.com/aikdna/kdna-assets/releases/download/kdna-human-writing-system-1.0.1/kdna-human-writing-system-1.0.1.en.kdna",
                        },
                    },
                },
            },
            {
                "workSlug": "code-review-system",
                "workId": "asset:code-review-system",
                "version": "1.0.2",
                "category": "engineering",
                "judgmentCount": 22,
                "license": "Apache-2.0",
                "bundled": False,
                "title": {"zh-CN": "「代码审查」判断系统", "en": "Code Review Judgment System"},
                "author": {"zh-CN": "AIKDNA 官方示范", "en": "AIKDNA Official Exemplar"},
                "sourceNote": {
                    "zh-CN": "官方开源示范判断资产 · Apache-2.0 · 免登录按需下载",
                    "en": "Official Open-Source Exemplar · Apache-2.0 · Zero-login download",
                },
                "summary": {
                    "zh-CN": "检查代码修好了没有的 KDNA 判断资产 · 5 章 22 个核心议题，覆盖阻塞/Nit 分级、双轴审查、安全红线与新鲜实证。",
                    "en": "22 connected code review judgments across 5 chapters covering blocking vs nit triage, architecture review, concurrency, security, and fresh verification.",
                },
                "editions": {
                    "zh-CN": {
                        "language": "zh-CN",
                        "fileName": "kdna-code-review-system-1.0.2.zh-CN.kdna",
                        "bytes": 2_517_607,
                        "sha256": "5e58f86d65b1878d7a8470588f9fab5d3e76422c37f4964a95e23e5d9ea7353c",
                        "urls": {
                            "domestic": None,
                            "overseas": "https://aikdna.com/downloads/exemplars/v1/kdna-code-review-system-1.0.2.zh-CN.kdna",
                            "fallback": "https://github.com/aikdna/kdna-assets/releases/download/kdna-code-review-system-1.0.2/kdna-code-review-system-1.0.2.zh-CN.kdna",
                        },
                    },
                    "en": {
                        "language": "en",
                        "fileName": "kdna-code-review-system-1.0.2.en.kdna",
                        "bytes": 2_496_726,
                        "sha256": "ff79176284dba1d3723ed6f366f648cfe22d9e0d40a5799b2860740334517316",
                        "urls": {
                            "domestic": None,
                            "overseas": "https://aikdna.com/downloads/exemplars/v1/kdna-code-review-system-1.0.2.en.kdna",
                            "fallback": "https://github.com/aikdna/kdna-assets/releases/download/kdna-code-review-system-1.0.2/kdna-code-review-system-1.0.2.en.kdna",
                        },
                    },
                },
            },
        ],
    }


def _is_allowed_catalog_asset_url(url: Any) -> bool:
    if not isinstance(url, str) or not url.startswith("https://"):
        return False
    if ".." in url or "\r" in url or "\n" in url:
        return False
    return any(url.startswith(prefix) for prefix in ALLOWED_EXEMPLAR_URL_PREFIXES)


def _validate_remote_catalog(raw_bytes: bytes) -> Optional[dict[str, Any]]:
    """Validate an externally fetched ``kdna.library.catalog/2.0.0`` payload fail-closed."""
    if not raw_bytes or len(raw_bytes) > MAX_CATALOG_BYTES:
        return None
    try:
        doc = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != CATALOG_SCHEMA:
        return None
    works = doc.get("works")
    if not isinstance(works, list) or len(works) > 64:
        return None
    sanitized_works: list[dict[str, Any]] = []
    for work in works:
        if not isinstance(work, dict):
            continue
        slug = str(work.get("workSlug") or "").strip()
        if not _SLUG_RE.fullmatch(slug):
            continue
        editions = work.get("editions")
        if not isinstance(editions, dict) or not editions:
            continue
        valid_editions: dict[str, dict[str, Any]] = {}
        for lang, ed in editions.items():
            if not isinstance(ed, dict):
                continue
            fname = str(ed.get("fileName") or "").strip()
            sha = str(ed.get("sha256") or "").strip().lower()
            if sha.startswith("sha256:"):
                sha = sha[len("sha256:"):]
            if not fname or "/" in fname or "\\" in fname or ".." in fname or not fname.endswith(".kdna"):
                continue
            if not _HEX64_RE.fullmatch(sha):
                continue
            urls = ed.get("urls") if isinstance(ed.get("urls"), dict) else {}
            overseas_url = urls.get("overseas")
            fallback_url = urls.get("fallback")
            if overseas_url is not None and not _is_allowed_catalog_asset_url(overseas_url):
                continue
            if fallback_url is not None and not _is_allowed_catalog_asset_url(fallback_url):
                fallback_url = None
            valid_editions[str(lang)] = {
                "language": str(ed.get("language") or lang),
                **({"bundledSampleSlug": ed["bundledSampleSlug"]} if isinstance(ed.get("bundledSampleSlug"), str) else {}),
                "fileName": fname,
                "bytes": int(ed.get("bytes") or 0),
                "sha256": sha,
                "urls": {
                    # Built-in Starter Boundary: never pull .kdna binaries from domestic CN ECS.
                    "domestic": None,
                    "overseas": overseas_url,
                    **({"fallback": fallback_url} if fallback_url else {}),
                },
            }
        if not valid_editions:
            continue
        sanitized_works.append({
            "workSlug": slug,
            "workId": str(work.get("workId") or f"asset:{slug}"),
            **({"version": str(work["version"])} if isinstance(work.get("version"), str) else {}),
            "category": str(work.get("category") or "official"),
            "judgmentCount": int(work.get("judgmentCount") or 0),
            "license": str(work.get("license") or ""),
            "bundled": bool(work.get("bundled", False)),
            "title": work.get("title") if isinstance(work.get("title"), dict) else {"zh-CN": slug, "en": slug},
            "author": work.get("author") if isinstance(work.get("author"), dict) else {"zh-CN": "", "en": ""},
            "sourceNote": work.get("sourceNote") if isinstance(work.get("sourceNote"), dict) else {"zh-CN": "", "en": ""},
            "summary": work.get("summary") if isinstance(work.get("summary"), dict) else {"zh-CN": "", "en": ""},
            "editions": valid_editions,
        })
    return {
        "schema": CATALOG_SCHEMA,
        "updatedAt": str(doc.get("updatedAt") or datetime.now(timezone.utc).isoformat()),
        "works": sanitized_works,
    }


def _catalog_cache_path() -> Path:
    return state_dir() / "library" / CATALOG_CACHE_FILENAME


def _read_catalog_cache() -> Optional[dict[str, Any]]:
    path = _catalog_cache_path()
    if not path.is_file():
        return None
    try:
        return _validate_remote_catalog(path.read_bytes())
    except OSError:
        return None


def _write_catalog_cache(doc: dict[str, Any]) -> None:
    path = _catalog_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{CATALOG_CACHE_FILENAME}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _fetch_remote_catalog_once(url: str = OVERSEAS_CATALOG_URL) -> Optional[dict[str, Any]]:
    """Explicit one-shot remote catalog fetch (Zero Cloud Heartbeat, no periodic polling)."""
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "KDNA-Work/1.0"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=CATALOG_FETCH_TIMEOUT_SECONDS) as resp:
        raw = resp.read(MAX_CATALOG_BYTES + 1)
    if len(raw) > MAX_CATALOG_BYTES:
        return None
    return _validate_remote_catalog(raw)


def _merge_catalog_documents(bundled: dict[str, Any], cached: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not cached:
        return bundled
    merged_works: list[dict[str, Any]] = []
    by_slug: dict[str, dict[str, Any]] = {}
    for w in bundled.get("works", []):
        copy_w = json.loads(json.dumps(w))
        by_slug[copy_w["workSlug"]] = copy_w
        merged_works.append(copy_w)
    for w in cached.get("works", []):
        slug = w.get("workSlug")
        if not slug:
            continue
        if slug in by_slug:
            # Keep bundled whitepaper metadata intact while allowing updated timestamps/notes.
            if not by_slug[slug].get("bundled"):
                by_slug[slug].update(w)
        else:
            copy_w = json.loads(json.dumps(w))
            by_slug[slug] = copy_w
            merged_works.append(copy_w)
    return {
        "schema": CATALOG_SCHEMA,
        "updatedAt": cached.get("updatedAt") or bundled.get("updatedAt"),
        "works": merged_works,
    }


def _download_verified_kdna_bytes(urls: list[str], expected_sha256: str) -> tuple[Optional[bytes], Optional[str]]:
    """Zero-login bounded download with strict HTTPS allowlist and SHA-256 verification."""
    last_error = "no allowlisted download URL available"
    expected_hex = expected_sha256.lower()
    if expected_hex.startswith("sha256:"):
        expected_hex = expected_hex[len("sha256:"):]
    for url in urls:
        if not _is_allowed_catalog_asset_url(url):
            continue
        try:
            req = urllib.request.Request(
                url,
                headers={"Accept": "application/octet-stream", "User-Agent": "KDNA-Work/1.0"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=EXEMPLAR_DOWNLOAD_TIMEOUT_SECONDS) as resp:
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_RAW_ASSET_BYTES:
                        return None, "KDNA_CATALOG_FILE_SIZE_LIMIT"
                    chunks.append(chunk)
                raw = b"".join(chunks)
            observed = hashlib.sha256(raw).hexdigest().lower()
            if observed != expected_hex:
                return None, "KDNA_CATALOG_DIGEST_MISMATCH"
            return raw, None
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            last_error = str(exc)
            continue
    return None, last_error


def _read_manifest_from_bytes(raw_bytes: bytes) -> dict[str, Any]:
    """Read `kdna.json` from already-loaded container bytes (bounded against zip bombs)."""
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as container:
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


def register_library_routes(app, manager) -> None:
    """Attach the judgment-library endpoints (called once from create_app)."""

    _lib: dict[str, KdnaLibrary] = {}
    _protection_lock = threading.Lock()

    def library() -> KdnaLibrary:
        # Lazily built + cached; share manager._kdna_library when injected.
        if manager is not None and getattr(manager, "_kdna_library", None) is not None:
            return manager._kdna_library
        lib = _lib.get("lib")
        if lib is None:
            lib = KdnaLibrary()
            _lib["lib"] = lib
        return lib

    def _notify_changed(reason: str, **detail: Any) -> None:
        if manager is not None and hasattr(manager, "notify_library_changed"):
            try:
                manager.notify_library_changed({"reason": reason, **detail})
            except Exception:
                pass

    def _key_cleaner(entry: dict[str, Any]) -> dict[str, Any]:
        """Atomically clean Keychain entries through the active protection service key store."""
        svc_obj = protection()
        store = getattr(svc_obj, "key_store", None)
        if store is None:
            return KdnaLibrary._cleanup_protected_keychain(entry)
        prot = entry.get("protection") if isinstance(entry.get("protection"), dict) else {}
        key_ref = prot.get("key_ref") if isinstance(prot.get("key_ref"), dict) else None
        asset_id = str(entry.get("asset_id") or "")
        version = str(entry.get("version") or "")
        service_name = str((key_ref or {}).get("service") or "kdna.work.protection")
        targets: list[tuple[str, str]] = []
        if key_ref and key_ref.get("service") and key_ref.get("account"):
            targets.append((str(key_ref["service"]), str(key_ref["account"])))
        slots = prot.get("slots") if isinstance(prot.get("slots"), list) else []
        for idx, slot in enumerate(slots):
            slot_idx = int(slot.get("index", idx)) if isinstance(slot, dict) else idx
            if asset_id and version:
                targets.append((service_name, f"{asset_id}@{version}:slot{slot_idx}"))
        if not targets and asset_id and version:
            targets.append((service_name, f"{asset_id}@{version}:slot0"))
        deleted = 0
        for svc, acct in dict.fromkeys(targets):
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

    def _serve_encyclopedia_raw_bytes(slug_or_lang: str) -> Response:
        meta, path = find_bundled_encyclopedia_file(slug_or_lang)
        if meta is None:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_ENCYCLOPEDIA_NOT_FOUND",
                    "error": f"unknown encyclopedia edition: {slug_or_lang}",
                },
                status_code=404,
            )
        if path is None or not path.is_file():
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_ENCYCLOPEDIA_NOT_BUNDLED",
                    "error": "bundled encyclopedia file is not present",
                },
                status_code=404,
            )
        try:
            raw_bytes = path.read_bytes()
        except OSError:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_ENCYCLOPEDIA_UNREADABLE",
                    "error": "failed to read bundled encyclopedia bytes",
                },
                status_code=404,
            )
        observed_hex = hashlib.sha256(raw_bytes).hexdigest().lower()
        if observed_hex != meta["sha256"].lower():
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_ENCYCLOPEDIA_DIGEST_MISMATCH",
                    "error": "bundled encyclopedia digest verification failed",
                },
                status_code=409,
            )
        safe_name = meta["fileName"].replace('"', "").replace("\r", "").replace("\n", "")
        return Response(
            content=raw_bytes,
            status_code=200,
            media_type="application/vnd.kdna.asset",
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "X-KDNA-SHA256": f"sha256:{observed_hex}",
                "X-Kdna-Asset-Sha256": f"sha256:{observed_hex}",
                "Content-Disposition": f'inline; filename="{safe_name}"',
            },
        )

    # ------------------------------------------------------------------ #
    # GET /v1/library/encyclopedia — built-in bilingual KDNA Whitepaper
    # 2.2.2 metadata (zero login, offline, SHA-256 verified)
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/encyclopedia")
    def library_encyclopedia(lang: str = "") -> dict[str, Any]:
        editions_out: dict[str, dict[str, Any]] = {}
        samples_list: list[dict[str, Any]] = []
        for lang_code, meta in ENCYCLOPEDIA_EDITIONS.items():
            _, fpath = find_bundled_encyclopedia_file(lang_code)
            available = False
            verified = False
            size_bytes = meta["bytes"]
            if fpath is not None and fpath.is_file():
                try:
                    raw = fpath.read_bytes()
                    size_bytes = len(raw)
                    available = True
                    verified = hashlib.sha256(raw).hexdigest().lower() == meta["sha256"].lower()
                except OSError:
                    available = False
            ed_payload = {
                **meta,
                "lang": meta["language"],
                "filename": meta["fileName"],
                "bytes": size_bytes,
                "size_bytes": size_bytes,
                "available": available,
                "verified": verified,
                "raw_bytes_url": f"/v1/library/encyclopedia/{meta['slug']}/raw-bytes",
                "rawBytesUrl": f"/v1/library/encyclopedia/{meta['slug']}/raw-bytes",
            }
            editions_out[lang_code] = ed_payload
            samples_list.append(ed_payload)
        selected_lang = "en" if lang.strip().lower() == "en" else "zh-CN"
        return {
            "ok": True,
            "workSlug": "kdna-whitepaper",
            "asset_id": "asset:kdna-whitepaper",
            "version": ENCYCLOPEDIA_EDITIONS[selected_lang]["version"],
            "license": "CC-BY-4.0",
            "judgmentCount": ENCYCLOPEDIA_EDITIONS[selected_lang]["judgmentCount"],
            "bundled": True,
            "title": {"zh-CN": "KDNA 白皮书", "en": "KDNA Whitepaper"},
            "author": {"zh-CN": "张零", "en": "Zhang Ling"},
            "selectedLanguage": selected_lang,
            "selected": editions_out[selected_lang],
            "editions": editions_out,
            "variants": samples_list,
            "samples": samples_list,
        }

    # ------------------------------------------------------------------ #
    # GET /v1/library/encyclopedia/raw-bytes & /{slug}/raw-bytes
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/encyclopedia/raw-bytes")
    def library_encyclopedia_raw_bytes(slug: str = "", lang: str = "zh-CN") -> Response:
        return _serve_encyclopedia_raw_bytes(slug.strip() or lang.strip() or "zh-CN")

    @app.get("/v1/library/encyclopedia/{slug}/raw-bytes")
    def library_encyclopedia_slug_raw_bytes(slug: str) -> Response:
        return _serve_encyclopedia_raw_bytes(slug)

    # ------------------------------------------------------------------ #
    # GET /v1/library/catalog — Judgment Asset Library catalog
    # (kdna.library.catalog/2.0.0, bundled-first, optional ?refresh=1
    # one-shot fetch cached to catalog-cache.json, ZERO background polling)
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/catalog")
    def library_catalog(refresh: bool = False) -> dict[str, Any]:
        bundled = _bundled_catalog_document()
        source = "bundled"
        refresh_error: Optional[str] = None
        cached: Optional[dict[str, Any]] = None
        if refresh:
            try:
                fetched = _fetch_remote_catalog_once()
                if fetched is not None:
                    _write_catalog_cache(fetched)
                    cached = fetched
                    source = "remote"
                else:
                    refresh_error = "remote catalog schema invalid"
                    cached = _read_catalog_cache()
                    source = "cache" if cached else "bundled"
            except Exception as exc:
                refresh_error = str(exc)
                cached = _read_catalog_cache()
                source = "cache" if cached else "bundled"
        else:
            cached = _read_catalog_cache()
            if cached:
                source = "cache"

        doc = _merge_catalog_documents(bundled, cached)
        installed_entries = library().assets(include_disabled=True, include_hidden=True)
        installed_shas = {
            str(e.get("sha256") or "").replace("sha256:", "").lower()
            for e in installed_entries
        }
        installed_coords = {
            (str(e.get("asset_id") or ""), str(e.get("version") or ""))
            for e in installed_entries
        }

        enriched_works: list[dict[str, Any]] = []
        flat_items: list[dict[str, Any]] = []
        for work in doc.get("works", []):
            work_copy = json.loads(json.dumps(work))
            work_id = str(work_copy.get("workId") or "")
            work_ver = str(work_copy.get("version") or "")
            editions_map = work_copy.get("editions") or {}
            any_built_in = False
            any_downloaded = False
            for lang_code, ed in editions_map.items():
                sha = str(ed.get("sha256") or "").replace("sha256:", "").lower()
                bundled_slug = ed.get("bundledSampleSlug")
                _, bundled_path = (
                    find_bundled_encyclopedia_file(bundled_slug)
                    if bundled_slug
                    else (None, None)
                )
                built_in = bool(bundled_path is not None and bundled_path.is_file())
                downloaded = bool(
                    (sha and sha in installed_shas)
                    or (work_id and work_ver and (work_id, work_ver) in installed_coords)
                )
                ed["builtIn"] = built_in
                ed["downloaded"] = downloaded
                ed["installed"] = downloaded
                any_built_in = any_built_in or built_in
                any_downloaded = any_downloaded or downloaded
                # Enforce Built-in Starter Boundary invariant on outgoing payload as well.
                urls = ed.get("urls") if isinstance(ed.get("urls"), dict) else {}
                urls["domestic"] = None
                ed["urls"] = urls
            enriched_works.append(work_copy)

            default_ed = (
                editions_map.get("zh-CN")
                or editions_map.get("en")
                or (next(iter(editions_map.values())) if editions_map else {})
            )
            title_map = work_copy.get("title") if isinstance(work_copy.get("title"), dict) else {}
            summary_map = work_copy.get("summary") if isinstance(work_copy.get("summary"), dict) else {}
            title_zh = str(title_map.get("zh-CN") or title_map.get("en") or work_copy.get("workSlug") or "")
            title_en = str(title_map.get("en") or title_map.get("zh-CN") or work_copy.get("workSlug") or "")
            summary_zh = str(summary_map.get("zh-CN") or summary_map.get("en") or "")
            summary_en = str(summary_map.get("en") or summary_map.get("zh-CN") or "")
            flat_items.append({
                "slug": str(work_copy.get("workSlug") or ""),
                "asset_id": work_id,
                "version": work_ver,
                "title": title_en or title_zh,
                "title_zh": title_zh,
                "title_en": title_en,
                "summary": summary_en or summary_zh,
                "summary_zh": summary_zh,
                "summary_en": summary_en,
                "domain": str(work_copy.get("category") or "official"),
                "language": str(default_ed.get("language") or "zh-CN"),
                "license": str(work_copy.get("license") or ""),
                "sha256": str(default_ed.get("sha256") or ""),
                "size_bytes": int(default_ed.get("bytes") or 0),
                "judgment_count": int(work_copy.get("judgmentCount") or 0),
                "builtin": any_built_in,
                "built_in": any_built_in,
                "builtIn": any_built_in,
                "installed": any_downloaded,
                "downloaded": any_downloaded,
                "official": True,
                "editions": editions_map,
            })

        out: dict[str, Any] = {
            "ok": True,
            "schema": CATALOG_SCHEMA,
            "source": source,
            "refreshed": bool(refresh and source == "remote"),
            "updatedAt": doc.get("updatedAt"),
            "updated_at": doc.get("updatedAt"),
            "works": enriched_works,
            "items": flat_items,
            "assets": flat_items,
        }
        if refresh_error:
            out["refresh_error"] = refresh_error
        return out

    # ------------------------------------------------------------------ #
    # POST /v1/library/catalog/download — zero-login SHA-256-verified
    # download & install of official catalog works / Apache-2.0 exemplars
    #   body: {workSlug (or slug / asset_id), language (or lang)?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/catalog/download")
    def library_catalog_download(body: dict[str, Any]) -> Any:
        body = body or {}
        raw_slug = str(body.get("workSlug") or body.get("work_slug") or body.get("slug") or "").strip()
        raw_asset_id = str(body.get("asset_id") or body.get("assetId") or "").strip()
        language = str(body.get("language") or body.get("lang") or "zh-CN").strip() or "zh-CN"

        doc = _merge_catalog_documents(_bundled_catalog_document(), _read_catalog_cache())
        work: Optional[dict[str, Any]] = None
        if raw_slug:
            if not _SLUG_RE.fullmatch(raw_slug):
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "KDNA_CATALOG_WORK_INVALID",
                        "error": "valid 'workSlug' is required",
                    },
                    status_code=400,
                )
            work = next((w for w in doc.get("works", []) if w.get("workSlug") == raw_slug), None)
        if work is None and raw_asset_id:
            tail = raw_asset_id.rsplit(":", 1)[-1].strip()
            work = next(
                (
                    w for w in doc.get("works", [])
                    if w.get("workId") == raw_asset_id
                    or (tail and w.get("workSlug") == tail)
                ),
                None,
            )
        if not raw_slug and not raw_asset_id:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_CATALOG_WORK_INVALID",
                    "error": "valid 'workSlug' or 'asset_id' is required",
                },
                status_code=400,
            )
        if work is None:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_CATALOG_WORK_NOT_FOUND",
                    "error": f"catalog work not found: {raw_slug or raw_asset_id}",
                },
                status_code=404,
            )
        work_slug = str(work.get("workSlug") or raw_slug)
        editions = work.get("editions") or {}
        edition = editions.get(language)
        if not isinstance(edition, dict):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_CATALOG_EDITION_NOT_FOUND",
                    "error": f"edition '{language}' not found for '{work_slug}'",
                },
                status_code=404,
            )
        expected_sha = str(edition.get("sha256") or "").strip().lower()
        if expected_sha.startswith("sha256:"):
            expected_sha = expected_sha[len("sha256:"):]
        if not _HEX64_RE.fullmatch(expected_sha):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_CATALOG_DIGEST_MISSING",
                    "error": "catalog edition lacks a verifiable SHA-256 digest",
                },
                status_code=422,
            )

        # If already installed with exact bytes, return idempotently without network access.
        existing = next(
            (
                e for e in library().assets(include_disabled=True, include_hidden=True)
                if str(e.get("sha256") or "").replace("sha256:", "").lower() == expected_sha
            ),
            None,
        )
        if existing is not None:
            return {
                "ok": True,
                "workSlug": work_slug,
                "language": language,
                "sha256": f"sha256:{expected_sha}",
                "already_present": True,
                "already_installed": True,
                "entry": existing,
            }

        # Bundled works install directly from local verified bytes (offline, zero login).
        bundled_slug = edition.get("bundledSampleSlug")
        if work.get("bundled") and isinstance(bundled_slug, str):
            _, bundled_path = find_bundled_encyclopedia_file(bundled_slug)
            if bundled_path is not None and bundled_path.is_file():
                observed = hashlib.sha256(bundled_path.read_bytes()).hexdigest().lower()
                if observed != expected_sha:
                    return JSONResponse(
                        {
                            "ok": False,
                            "code": "KDNA_CATALOG_DIGEST_MISMATCH",
                            "error": "bundled file digest mismatch",
                        },
                        status_code=409,
                    )
                installed = library().install(str(bundled_path), source="official-bundled")
                if not installed.get("ok"):
                    return JSONResponse(installed, status_code=422)
                _notify_changed("catalog_install", work_slug=work_slug, language=language)
                already = bool(installed.get("already_present"))
                return {
                    "ok": True,
                    "workSlug": work_slug,
                    "language": language,
                    "sha256": f"sha256:{expected_sha}",
                    "already_present": already,
                    "already_installed": already,
                    "entry": installed.get("entry"),
                }

        urls_map = edition.get("urls") if isinstance(edition.get("urls"), dict) else {}
        candidate_urls = [
            u for u in (urls_map.get("overseas"), urls_map.get("fallback"))
            if _is_allowed_catalog_asset_url(u)
        ]
        if not candidate_urls:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_CATALOG_URL_UNAVAILABLE",
                    "error": "no allowlisted download URL for this catalog edition",
                },
                status_code=400,
            )

        raw_bytes, dl_err = _download_verified_kdna_bytes(candidate_urls, expected_sha)
        if raw_bytes is None:
            status = 409 if dl_err == "KDNA_CATALOG_DIGEST_MISMATCH" else (413 if dl_err == "KDNA_CATALOG_FILE_SIZE_LIMIT" else 502)
            code = dl_err if dl_err in ("KDNA_CATALOG_DIGEST_MISMATCH", "KDNA_CATALOG_FILE_SIZE_LIMIT") else "KDNA_CATALOG_DOWNLOAD_FAILED"
            return JSONResponse(
                {
                    "ok": False,
                    "code": code,
                    "error": dl_err or "failed to download catalog asset",
                },
                status_code=status,
            )

        file_name = Path(str(edition.get("fileName") or f"{work_slug}.kdna")).name
        with tempfile.TemporaryDirectory(prefix="kdna-catalog-dl-") as td:
            tmp_file = Path(td) / file_name
            tmp_file.write_bytes(raw_bytes)
            installed = library().install(str(tmp_file), source="official-catalog")
        if not installed.get("ok"):
            return JSONResponse(installed, status_code=422)
        _notify_changed("catalog_download", work_slug=work_slug, language=language)
        already = bool(installed.get("already_present"))
        return {
            "ok": True,
            "workSlug": work_slug,
            "language": language,
            "sha256": f"sha256:{expected_sha}",
            "already_present": already,
            "already_installed": already,
            "entry": installed.get("entry"),
        }

    def protection() -> KdnaProtectionService:
        # The service constructor creates/cleans its private temp root; serialize
        # first construction so two concurrent first requests cannot race it.
        with _protection_lock:
            service = _lib.get("protection")
            if service is None:
                service = KdnaProtectionService(library())
                _lib["protection"] = service
            return service

    def protected_response(result: Any) -> Any:
        """Protected input errors are HTTP 400; domain results stay JSON 200."""
        if isinstance(result, dict) and result.get("input_error"):
            payload = {k: v for k, v in result.items() if k != "input_error"}
            return JSONResponse(payload, status_code=400)
        return result

    # ------------------------------------------------------------------ #
    # GET /v1/library/status — root, index health, counts
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/status")
    def library_status() -> dict[str, Any]:
        return library().status()

    # ------------------------------------------------------------------ #
    # GET /v1/library/assets — indexed entries (+ optional built-in starters)
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/assets")
    def library_assets(
        include_disabled: bool = True,
        include_hidden: bool = False,
        include_builtin: bool = False,
        lang: str = "",
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "assets": library().assets(
                include_disabled=include_disabled,
                include_hidden=include_hidden,
                include_builtin=include_builtin,
                lang=lang,
            ),
        }

    # ------------------------------------------------------------------ #
    # GET /v1/library/selectable — selectable judgment assets for Custom /
    # Task pickers (merges user library + bundled built-in starter assets,
    # deduplicated by asset_id@version).
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/selectable")
    def library_selectable_assets(
        include_disabled: bool = False,
        include_hidden: bool = False,
        include_builtin: bool = True,
        lang: str = "",
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "assets": library().assets(
                include_disabled=include_disabled,
                include_hidden=include_hidden,
                include_builtin=include_builtin,
                lang=lang,
            ),
        }

    # ------------------------------------------------------------------ #
    # GET /v1/library/assets/{asset_id}/{version}/raw-bytes — read-only
    # raw .kdna bytes for INSTALLED or BUILT-IN UNPROTECTED assets only (for
    # zero-subprocess Browser Web Worker reading). Protected/encrypted assets
    # ALWAYS fail closed with HTTP 403 protected_asset_raw_bytes_forbidden.
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/assets/{asset_id}/{version}/raw-bytes")
    def library_asset_raw_bytes(asset_id: str, version: str) -> Response:
        lib = library()
        found = lib.entry(asset_id, version, include_hidden=True)
        if not found.get("ok"):
            return JSONResponse(
                {
                    "ok": False,
                    "code": found.get("code") or "KDNA_LIBRARY_NOT_FOUND",
                    "error": found.get("error") or "asset not found in library",
                },
                status_code=404,
            )
        entry = found["entry"]
        if entry.get("protected") or entry.get("requires_decryption"):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "protected_asset_raw_bytes_forbidden",
                    "error": "raw bytes are forbidden for protected assets",
                },
                status_code=403,
            )
        rel_file = str(entry.get("file") or "")
        if entry.get("builtin") is True:
            _, builtin_path = lib.resolve_builtin_path(asset_id, version)
            if builtin_path is None or not builtin_path.is_file() or builtin_path.is_symlink():
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "KDNA_LIBRARY_FILE_UNREADABLE",
                        "error": "the built-in asset file cannot be read",
                    },
                    status_code=404,
                )
            resolved = builtin_path
        else:
            if not rel_file or "\x00" in rel_file or Path(rel_file).is_absolute():
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "KDNA_LIBRARY_PATH_UNSAFE",
                        "error": "unsafe library asset path",
                    },
                    status_code=403,
                )
            if lib.assets_dir.is_symlink():
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "KDNA_LIBRARY_SYMLINK_REFUSED",
                        "error": "symlink library directories are refused",
                    },
                    status_code=403,
                )
            cursor = lib.root
            for part in Path(rel_file).parts:
                if part in ("", ".", ".."):
                    return JSONResponse(
                        {
                            "ok": False,
                            "code": "KDNA_LIBRARY_PATH_UNSAFE",
                            "error": "unsafe library asset path",
                        },
                        status_code=403,
                    )
                cursor = cursor / part
                if cursor.is_symlink():
                    return JSONResponse(
                        {
                            "ok": False,
                            "code": "KDNA_LIBRARY_SYMLINK_REFUSED",
                            "error": "symlink asset paths are refused",
                        },
                        status_code=403,
                    )
            assets_dir_resolved = lib.assets_dir.resolve()
            resolved = cursor.resolve()
            try:
                resolved.relative_to(assets_dir_resolved)
            except ValueError:
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "KDNA_LIBRARY_PATH_UNSAFE",
                        "error": "library asset escapes assets/",
                    },
                    status_code=403,
                )
        open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(resolved, open_flags)
        except OSError as exc:
            if getattr(exc, "errno", None) == errno.ELOOP:
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "KDNA_LIBRARY_SYMLINK_REFUSED",
                        "error": "symlink asset paths are refused",
                    },
                    status_code=403,
                )
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_LIBRARY_FILE_UNREADABLE",
                    "error": "the installed asset file cannot be read",
                },
                status_code=404,
            )
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "KDNA_LIBRARY_PATH_UNSAFE",
                        "error": "installed asset is not a regular file",
                    },
                    status_code=403,
                )
            if st.st_size < 1 or st.st_size > MAX_RAW_ASSET_BYTES:
                return JSONResponse(
                    {
                        "ok": False,
                        "code": "KDNA_LIBRARY_FILE_SIZE_LIMIT",
                        "error": "installed asset exceeds raw read size limit",
                    },
                    status_code=413,
                )
            with os.fdopen(fd, "rb") as handle:
                fd = -1
                raw_bytes = handle.read(MAX_RAW_ASSET_BYTES + 1)
        except OSError:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_LIBRARY_FILE_UNREADABLE",
                    "error": "the installed asset file cannot be read",
                },
                status_code=404,
            )
        finally:
            if fd >= 0:
                os.close(fd)
        if not raw_bytes or len(raw_bytes) > MAX_RAW_ASSET_BYTES:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_LIBRARY_FILE_SIZE_LIMIT",
                    "error": "installed asset exceeds raw read size limit",
                },
                status_code=413,
            )

        # Defense-in-depth: also inspect the live container manifest so an
        # encrypted or malformed .kdna can NEVER leak raw bytes or 500.
        live_manifest = _read_manifest_from_bytes(raw_bytes)
        if not isinstance(live_manifest, dict) or not live_manifest:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_LIBRARY_MANIFEST_INVALID",
                    "error": "the installed asset container manifest is missing or unreadable",
                },
                status_code=422,
            )
        live_payload = live_manifest.get("payload")
        if live_payload is not None and not isinstance(live_payload, dict):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_LIBRARY_MANIFEST_INVALID",
                    "error": "the installed asset container payload metadata is invalid",
                },
                status_code=422,
            )
        if (
            (isinstance(live_payload, dict) and live_payload.get("encrypted") is True)
            or live_manifest.get("representation_profile") == PROTECTED_REPRESENTATION
            or "encryption" in live_manifest
        ):
            return JSONResponse(
                {
                    "ok": False,
                    "code": "protected_asset_raw_bytes_forbidden",
                    "error": "raw bytes are forbidden for protected assets",
                },
                status_code=403,
            )

        observed_sha = f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}"
        expected_sha = str(entry.get("sha256") or entry.get("asset_sha256") or "")
        if expected_sha.startswith("sha256:") and len(expected_sha) == 71 and observed_sha != expected_sha:
            return JSONResponse(
                {
                    "ok": False,
                    "code": "KDNA_LIBRARY_FILE_CHANGED",
                    "error": "the installed file no longer matches its recorded digest",
                },
                status_code=409,
            )

        safe_name = (
            Path(rel_file).name.replace('"', "").replace("\r", "").replace("\n", "")
            or "asset.kdna"
        )
        return Response(
            content=raw_bytes,
            status_code=200,
            media_type="application/vnd.kdna.asset",
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "X-KDNA-SHA256": observed_sha,
                "X-Kdna-Asset-Sha256": observed_sha,
                "Content-Disposition": f'inline; filename="{safe_name}"',
            },
        )

    # ------------------------------------------------------------------ #
    # POST /v1/library/install — validate → copy in → index
    #   body: {asset, source?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/install")
    def library_install(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        asset = body.get("asset", "")
        if not asset:
            return {"ok": False, "error": "missing 'asset' path"}
        result = library().install(
            asset,
            source=body.get("source", "local"),
            validator=body.get("validator", "auto"),
        )
        if result.get("ok"):
            entry = result.get("entry") or {}
            _notify_changed("install", asset_id=entry.get("asset_id"), version=entry.get("version"))
        return result

    # ------------------------------------------------------------------ #
    # POST /v1/library/author-create — map one Work Studio draft to the
    # native authoring contract, create a new .kdna through the fixed CLI,
    # then install that exact version. No UI call is wired in F2b-1.
    #   body: {draft, language, asset_id?, author_name?, members?, choice?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/author-create")
    def library_author_create(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        draft = body.get("draft")
        if not isinstance(draft, dict):
            return {
                "ok": False,
                "code": "KDNA_AUTHORING_DRAFT_INVALID",
                "error": "missing 'draft' object",
                "stage": "mapping",
                "field": "draft",
                "detail": {},
            }
        return create_from_draft(
            draft,
            language=body.get("language"),
            library=library(),
            asset_id=body.get("asset_id"),
            author_name=body.get("author_name"),
            members=body.get("members"),
            choice=body.get("choice"),
        )

    # ------------------------------------------------------------------ #
    # POST /v1/library/author-revise — revise one installed real asset via
    # source-open/source-pack into a new version. No UI call is wired yet.
    #   body: {draft, asset_id, base_version, language, choice?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/author-revise")
    def library_author_revise(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        draft = body.get("draft")
        if not isinstance(draft, dict):
            return {
                "ok": False,
                "code": "KDNA_REVISION_DRAFT_INVALID",
                "error": "missing 'draft' object",
                "stage": "revision",
                "field": "draft",
                "detail": {},
            }
        asset_id = body.get("asset_id", "")
        base_version = body.get("base_version", "")
        existing = (
            library().entry(asset_id, base_version)
            if asset_id and base_version else {"ok": False}
        )
        if existing.get("ok") and (existing.get("entry") or {}).get("protected"):
            return protection().revise_personal(
                draft,
                asset_id=asset_id,
                base_version=base_version,
                language=body.get("language"),
                choice=body.get("choice"),
                note=body.get("note"),
                password=body.get("password"),
                recovery_code=body.get("recovery_code"),
                slot_index=body.get("slot_index"),
                use_device_key=body.get("use_device_key"),
            )
        return revise_from_draft(
            draft,
            asset_id=asset_id,
            base_version=base_version,
            language=body.get("language"),
            library=library(),
            choice=body.get("choice"),
            note=body.get("note"),
        )

    # ------------------------------------------------------------------ #
    # POST /v1/library/protected-create — F4-2a backend lifecycle. Creates a
    # password-protected personal judgment (neutral plaintext metadata). No
    # personal-gift UI is wired; the recovery code is returned exactly once.
    #   body: {draft, language, asset_id?, choice?, recovery?, kdf_profile?,
    #          visibility?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/protected-create")
    def library_protected_create(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        draft = body.get("draft")
        if not isinstance(draft, dict):
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_DRAFT_INVALID",
                "error": "missing 'draft' object",
                "stage": "mapping",
                "field": "draft",
            }, status_code=400)
        if "recovery" in body and type(body.get("recovery")) is not bool:
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_BOOLEAN_INVALID",
                "error": "recovery must be a boolean",
                "field": "recovery",
            }, status_code=400)
        return protected_response(protection().create_personal(
            draft,
            language=body.get("language"),
            asset_id=body.get("asset_id"),
            choice=body.get("choice"),
            # F4-2b personal creation defaults to two slots; pass false only
            # for an explicit one-slot flow (add_recovery can add it later).
            recovery=body.get("recovery", True),
            kdf_profile=body.get("kdf_profile", "scrypt-sha256"),
            visibility=body.get("visibility", "hidden"),
            label=body.get("label"),
        ))

    # ------------------------------------------------------------------ #
    # POST /v1/library/protected-read — password read through the protected
    # contract. Without a password/code the device key is read from Keychain.
    #   body: {asset_id, version?, mode?, selection?, handle?, budget?,
    #          password?, recovery_code?, slot_index?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/protected-read")
    def library_protected_read(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        asset_id = body.get("asset_id", "")
        if not asset_id:
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_ASSET_ID_INVALID",
                "error": "missing 'asset_id'",
                "field": "asset_id",
            }, status_code=400)
        return protected_response(protection().read_protected(
            asset_id,
            version=body.get("version"),
            mode=body.get("mode", "catalog"),
            selection=body.get("selection"),
            handle=body.get("handle"),
            budget=body.get("budget", 1_000_000),
            password=body.get("password"),
            recovery_code=body.get("recovery_code"),
            slot_index=body.get("slot_index"),
        ))

    # ------------------------------------------------------------------ #
    # POST /v1/library/protected-revise — revise a protected asset into a new
    # protected version. Two-slot assets require the recovery code when opened
    # with the device key.
    #   body: {draft, asset_id, base_version, language, choice?, note?,
    #          password?, recovery_code?, slot_index?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/protected-revise")
    def library_protected_revise(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        draft = body.get("draft")
        if not isinstance(draft, dict):
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_DRAFT_INVALID",
                "error": "missing 'draft' object",
                "stage": "mapping",
                "field": "draft",
            }, status_code=400)
        return protected_response(protection().revise_personal(
            draft,
            asset_id=body.get("asset_id", ""),
            base_version=body.get("base_version", ""),
            language=body.get("language"),
            choice=body.get("choice"),
            note=body.get("note"),
            password=body.get("password"),
            recovery_code=body.get("recovery_code"),
            slot_index=body.get("slot_index"),
            use_device_key=body.get("use_device_key"),
        ))

    # ------------------------------------------------------------------ #
    # POST /v1/library/protected-inspect — passwordless inspect of a local
    # protected .kdna (identity, A/C/E, slots; no title/summary).
    #   body: {path}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/protected-inspect")
    def library_protected_inspect(body: dict[str, Any]) -> Any:
        body = body or {}
        if not body.get("path"):
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_PATH_INVALID",
                "error": "missing 'path'",
                "field": "path",
            }, status_code=400)
        return protected_response(protection().inspect_protected(body.get("path")))

    # ------------------------------------------------------------------ #
    # POST /v1/library/pick-file — OS file picker opened by the local sidecar
    # (a browser GUI cannot obtain absolute paths from a web file dialog).
    #   returns {ok, path} or {ok:false, canceled:true}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/pick-file")
    async def library_pick_file() -> dict[str, Any]:
        import asyncio

        if manager is None:
            return {"ok": False, "error": "no local picker available"}
        return await asyncio.to_thread(manager.pick_native_file, "kdna")

    # ------------------------------------------------------------------ #
    # POST /v1/library/protected-import — inspect, verify credential before
    # installing. Keep the encrypted original on request, or re-wrap a password
    # file into Work's two-slot vault (device + recovery) without writing plaintext.
    #   body: {path, recovery_code?, password?, slot_index?, visibility?,
    #          label?, kdf_profile?, rewrap_to_vault?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/protected-import")
    def library_protected_import(body: dict[str, Any]) -> Any:
        body = body or {}
        if not body.get("path"):
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_PATH_INVALID",
                "error": "missing 'path'",
                "field": "path",
            }, status_code=400)
        result = protection().import_protected(
            body.get("path"),
            recovery_code=body.get("recovery_code"),
            password=body.get("password"),
            slot_index=body.get("slot_index"),
            visibility=body.get("visibility", "hidden"),
            label=body.get("label"),
            kdf_profile=body.get("kdf_profile"),
            rewrap_to_vault=body.get("rewrap_to_vault"),
        )
        if isinstance(result, dict) and result.get("input_error"):
            payload = {k: v for k, v in result.items() if k != "input_error"}
            return JSONResponse(payload, status_code=400)
        if isinstance(result, dict) and result.get("code") == "KDNA_PROTECTION_AUTHENTICATION_FAILED":
            return JSONResponse(result, status_code=403)
        return result

    # ------------------------------------------------------------------ #
    # POST /v1/library/protected-replace-recovery — device-key authorized
    # new version [device, new recovery]; old code fails on the new version.
    #   body: {asset_id, base_version}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/protected-replace-recovery")
    def library_protected_replace_recovery(body: dict[str, Any]) -> Any:
        body = body or {}
        if not body.get("asset_id") or not body.get("base_version"):
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_INPUT_INVALID",
                "error": "asset_id and base_version are required",
                "field": "asset_id/base_version",
            }, status_code=400)
        return protected_response(protection().replace_recovery(
            body.get("asset_id"), body.get("base_version")
        ))

    # ------------------------------------------------------------------ #
    # POST /v1/library/protected-add-recovery — one-slot → new version
    # [device, new recovery], device-key authorized.
    #   body: {asset_id, base_version}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/protected-add-recovery")
    def library_protected_add_recovery(body: dict[str, Any]) -> Any:
        body = body or {}
        if not body.get("asset_id") or not body.get("base_version"):
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_INPUT_INVALID",
                "error": "asset_id and base_version are required",
                "field": "asset_id/base_version",
            }, status_code=400)
        return protected_response(protection().add_recovery(
            body.get("asset_id"), body.get("base_version")
        ))

    # ------------------------------------------------------------------ #
    # POST /v1/library/protected-bind-device — recovery-code authorized
    # new version [new device, same recovery]; no old device key needed.
    #   body: {asset_id, base_version, recovery_code, slot_index?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/protected-bind-device")
    def library_protected_bind_device(body: dict[str, Any]) -> Any:
        body = body or {}
        if not body.get("asset_id") or not body.get("base_version") or not body.get("recovery_code"):
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_INPUT_INVALID",
                "error": "asset_id, base_version and recovery_code are required",
                "field": "asset_id/base_version/recovery_code",
            }, status_code=400)
        return protected_response(protection().bind_device(
            body.get("asset_id"),
            body.get("base_version"),
            recovery_code=body.get("recovery_code"),
            slot_index=body.get("slot_index"),
        ))

    # ------------------------------------------------------------------ #
    # POST /v1/library/visibility — hide/restore an entry (file stays put)
    #   body: {asset_id, visibility: "visible"|"hidden", version?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/visibility")
    def library_visibility(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        asset_id = body.get("asset_id", "")
        if not asset_id:
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_ASSET_ID_INVALID",
                "error": "missing 'asset_id'",
                "field": "asset_id",
            }, status_code=400)
        visibility = body.get("visibility", "")
        if visibility not in ("visible", "hidden"):
            return JSONResponse({
                "ok": False,
                "code": "KDNA_PROTECTION_VISIBILITY_INVALID",
                "error": "visibility must be visible or hidden",
                "field": "visibility",
            }, status_code=400)
        return library().set_visibility(asset_id, visibility, body.get("version"))

    # ------------------------------------------------------------------ #
    # POST /v1/library/native-read — read an installed asset through the
    # exact native CLI contract (catalog / exact_selection). Read-only.
    #   body: {asset_id, version?, mode?, selection?, budget?, catalog_asset_sha256?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/native-read")
    def library_native_read(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        asset_id = body.get("asset_id", "")
        if not asset_id:
            return {"ok": False, "error": "missing 'asset_id'"}
        budget = body.get("budget", 1_000_000)
        if isinstance(budget, str) and budget.isdigit():
            budget = int(budget)
        if "catalog_asset_sha256" in body:
            # Passive task titles do not unlock a replacement protected file or
            # record a new library read. The plain catalog still verifies the source.
            return library().native_read(
                asset_id, version=body.get("version"), mode=body.get("mode") or "catalog", budget=budget,
                catalog_asset_sha256=body["catalog_asset_sha256"] or "",
            )
        existing = library().entry(asset_id, body.get("version"))
        if existing.get("ok") and (existing.get("entry") or {}).get("protected"):
            return protected_response(protection().read_protected(
                asset_id,
                version=body.get("version"),
                mode=body.get("mode", "catalog"),
                selection=body.get("selection"),
                handle=body.get("handle"),
                budget=body.get("budget", 1_000_000),
                password=body.get("password"),
                recovery_code=body.get("recovery_code"),
                slot_index=body.get("slot_index"),
            ))
        return library().native_read(
            asset_id,
            version=body.get("version"),
            mode=body.get("mode") or "catalog",
            selection=body.get("selection"),
            budget=budget,
        )

    # ------------------------------------------------------------------ #
    # DELETE /v1/library/assets/{asset_id}/{version}?confirm_protected=true
    # ------------------------------------------------------------------ #
    @app.delete("/v1/library/assets/{asset_id}/{version}")
    def library_delete_asset(
        asset_id: str,
        version: str,
        confirm_protected: bool = False,
    ) -> Any:
        result = library().uninstall(
            asset_id,
            version,
            confirm_protected=bool(confirm_protected),
            key_cleaner=_key_cleaner,
        )
        if result.get("ok"):
            _notify_changed("uninstall", asset_id=asset_id, version=version)
            return result
        code = str(result.get("code") or "")
        if code == "KDNA_PROTECTION_UNINSTALL_REFUSED":
            return JSONResponse(result, status_code=403)
        if code in ("KDNA_LIBRARY_VERSION_NOT_FOUND", "KDNA_LIBRARY_NOT_FOUND") or "not in library" in str(result.get("error") or ""):
            return JSONResponse(result, status_code=404)
        return JSONResponse(result, status_code=400)

    # ------------------------------------------------------------------ #
    # POST /v1/library/uninstall — remove file + index entry
    #   body: {asset_id, version?, confirm_protected?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/uninstall")
    def library_uninstall(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        asset_id = body.get("asset_id", "")
        if not asset_id:
            return {"ok": False, "error": "missing 'asset_id'"}
        result = library().uninstall(
            asset_id,
            body.get("version"),
            confirm_protected=bool(body.get("confirm_protected", False)),
            key_cleaner=_key_cleaner,
        )
        if result.get("ok"):
            _notify_changed("uninstall", asset_id=asset_id, version=body.get("version"))
        return result

    # ------------------------------------------------------------------ #
    # POST /v1/library/state — enable/disable an installed asset
    #   body: {asset_id, state: "enabled"|"disabled"}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/state")
    def library_state(body: dict[str, Any]) -> dict[str, Any]:
        body = body or {}
        asset_id = body.get("asset_id", "")
        if not asset_id:
            return {"ok": False, "error": "missing 'asset_id'"}
        return library().set_state(
            asset_id, body.get("state", ""), body.get("version")
        )

    # ------------------------------------------------------------------ #
    # GET /v1/library/search?q=&domain=&limit= — domain/keyword retrieval
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/search")
    def library_search(q: str = "", domain: str = "", limit: int = 20) -> dict[str, Any]:
        results = library().search(q=q, domain=domain or None, limit=limit)
        return {"ok": True, "q": q, "domain": domain or None, "results": results}

    # ------------------------------------------------------------------ #
    # GET /v1/library/recommend?q= — the contract-7th-element hook
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/recommend")
    def library_recommend(q: str = "", limit: int = 5) -> dict[str, Any]:
        return library().recommend(q, limit=limit)

    # ------------------------------------------------------------------ #
    # POST /v1/library/reindex — rebuild the index from the files
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/reindex")
    def library_reindex() -> dict[str, Any]:
        result = library().reindex(
            protection_inspector=protection().inspect_path
        )
        if result.get("ok"):
            _notify_changed("reindex", rebuilt=result.get("rebuilt", 0))
        return result

    # ================================================================== #
    # W11 — judgment asset lifecycle + facet archiving (read-only browse,
    # explicit writes; automation actions carry an actor for the soul guard)
    # ================================================================== #

    # ------------------------------------------------------------------ #
    # GET /v1/library/facets?facet=domain|time|frequency|source|soul
    # (Legacy compat: `soul` facet kept read-only for pre-0.3.1 library indexes.)
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/facets")
    def library_facets(facet: str = "") -> dict[str, Any]:
        return library().facets(facet or None)

    # ------------------------------------------------------------------ #
    # GET /v1/library/to-clean — one-shot assets idle past the threshold
    # ------------------------------------------------------------------ #
    @app.get("/v1/library/to-clean")
    def library_to_clean() -> dict[str, Any]:
        return library().to_clean()

    # ------------------------------------------------------------------ #
    # POST /v1/library/lifecycle {asset_id, lifecycle, confirm_soul?}
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/lifecycle")
    def library_set_lifecycle(body: dict[str, Any]) -> dict[str, Any]:
        b = body or {}
        return library().set_lifecycle(
            b.get("asset_id", ""),
            b.get("lifecycle", ""),
            confirm_soul=bool(b.get("confirm_soul", False)),
            version=b.get("version"),
        )

    # ------------------------------------------------------------------ #
    # POST /v1/library/clean {asset_id} — recoverable trash (one-shot only)
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/clean")
    def library_clean(body: dict[str, Any]) -> dict[str, Any]:
        return library().clean(
            (body or {}).get("asset_id", ""), version=(body or {}).get("version")
        )

    # ------------------------------------------------------------------ #
    # POST /v1/library/restore {asset_id} — bring a cleaned asset back
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/restore")
    def library_restore(body: dict[str, Any]) -> dict[str, Any]:
        return library().restore(
            (body or {}).get("asset_id", ""), version=(body or {}).get("version")
        )

    # ------------------------------------------------------------------ #
    # POST /v1/library/usage {asset_id} — consumption touch (last_used++)
    # ------------------------------------------------------------------ #
    @app.post("/v1/library/usage")
    def library_touch_usage(body: dict[str, Any]) -> dict[str, Any]:
        return library().touch_usage(
            (body or {}).get("asset_id", ""), (body or {}).get("version")
        )

    # ================================================================== #
    # B3 — official vertical judgment packs (build into the library)
    # ================================================================== #

    # ------------------------------------------------------------------ #
    # GET /v1/packs — the bundled official packs (identity only)
    # ------------------------------------------------------------------ #
    @app.get("/v1/packs")
    def packs_list() -> dict[str, Any]:
        return {"ok": True, "packs": _packs.list_packs()}

    # ------------------------------------------------------------------ #
    # GET /v1/packs/{name} — one pack's full read-only detail (私规点 +
    #   measurement baseline). No writes here: install/activate live in the
    #   KDNA panel, not the browser.
    # ------------------------------------------------------------------ #
    @app.get("/v1/packs/{name}")
    def packs_get(name: str) -> dict[str, Any]:
        pack = _packs.load_pack(name)
        if pack is None:
            return {"ok": False, "error": f"unknown official pack: {name}"}
        meta = pack.get("pack") or {}
        asset = pack.get("asset") or {}
        return {
            "ok": True,
            "name": meta.get("name"),
            "vertical": meta.get("vertical"),
            "version": meta.get("version"),
            "asset_id": meta.get("asset_id"),
            "description": meta.get("description"),
            "asset": {
                k: asset.get(k)
                for k in ("title", "highest_question", "axioms", "boundaries",
                          "value_order", "patterns", "summary", "language", "keywords")
            },
            "measurement": pack.get("measurement"),
            "scenario_sha256": _packs.scenario_sha256(pack),
        }

    # ------------------------------------------------------------------ #
    # POST /v1/packs/install — build a pack's .kdna through the real five-gate
    #   pipeline, then install it into the judgment library.
    #   body: {name}  (pack name or asset_id)
    # ------------------------------------------------------------------ #
    @app.post("/v1/packs/install")
    def packs_install(body: dict[str, Any]) -> dict[str, Any]:
        name = (body or {}).get("name", "")
        if not name:
            return {"ok": False, "error": "missing 'name'"}
        pack = _packs.load_pack(name)
        if pack is None:
            return {"ok": False, "error": f"unknown official pack: {name}"}
        meta = pack.get("pack") or {}
        asset_id = meta.get("asset_id")
        # Idempotent reinstall: kdna_core.create is NOT byte-deterministic
        # (timestamps move), so rebuilding an already-installed pack would trip
        # the library's version-collision guard even though the judgment content
        # is unchanged. Official packs are fixed content — if the asset is already
        # in the library, report it present instead of rebuilding into a collision.
        existing = next(
            (e for e in library().assets() if e.get("asset_id") == asset_id), None
        )
        if existing is not None:
            return {
                "ok": True,
                "already_present": True,
                "pack": meta.get("name"),
                "vertical": meta.get("vertical"),
                "asset_id": asset_id,
                "entry": existing,
            }
        with tempfile.TemporaryDirectory(prefix="pack-build-") as td:
            out = str(Path(td) / f"{meta.get('name', 'pack')}.kdna")
            built = _packs.build_pack_asset(pack, out)
            if not built.get("ok"):
                return {"ok": False, "error": "pack build failed", "detail": built}
            installed = library().install(out, source="official-pack")
        if not installed.get("ok"):
            return installed
        return {
            "ok": True,
            "pack": meta.get("name"),
            "vertical": meta.get("vertical"),
            "asset_id": asset_id,
            "entry": installed.get("entry"),
        }

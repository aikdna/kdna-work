"""B1c — local-run setup core: Ollama detection, recommended judgment models,
digest-pinned pulls and the measured parameter profile.

The recommended model list and the parameter profile are NOT guesses — they are
the B1 J-Bench discriminative-suite measurement outcome (TASK-QUEUE B1,
2026-08-04): on the private-judgment suite (without-kdna baseline must fail,
with-kdna must win) the two models below are the RECOMMEND verdicts, and every
measurement ran with ``think:false / temperature 0.2 / num_predict>=300`` over
Ollama's NATIVE ``/api/chat`` (the OpenAI-compat ``/v1`` surface could not
disable Qwen-family thinking — the exact failure that polluted the first sweep).

Evidence coordinates (kept in-repo, reproducible):

* ``bench/results/sweep-1785846162.json`` — qwen3.5:4b, compact injection
* ``bench/results/sweep-1785846684.json`` — qwen3.5:4b, full injection
* ``bench/results/sweep-1785847396.json`` — llama3.2:3b, compact injection
* ``bench/results/sweep-1785847651.json`` — llama3.2:3b, full injection

Digest pinning: each recommendation records the model-layer manifest digest of
the exact bytes that were measured. After a pull we re-read the installed
manifest and report match/mismatch — a mismatch does not block (upstream may
re-tag) but the UI must surface it, because the recommendation evidence only
covers the measured digest.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Optional

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"

# B1 measured parameter profile (TASK-QUEUE B1 实测进展, 2026-08-04). The
# native /api/chat call must disable thinking (Qwen-family reasoning models
# otherwise burn the whole num_predict budget on <think> tokens and return an
# empty content — the vacuum-output incident that voided the first sweep).
PARAM_PROFILE: dict[str, Any] = {
    "think": False,
    "temperature": 0.2,
    "num_predict": 300,  # floor: >=300 per the B1 profile
}
PARAM_PROFILE_SOURCE = (
    "B1 J-Bench discriminative suite (2026-08-04): think:false / "
    "temperature 0.2 / num_predict>=300, Ollama native /api/chat"
)

# The recommended judgment models, in presentation order (default first).
# `manifest_digest` is the model-layer blob digest recorded by the B1 sweep at
# measurement time — the pinned evidence coordinate.
#
# 17q additions (Owner R14) — the fields a *downloader* owes a user before it fills their
# disk: `quant`, `source_url` and a license label. The label below is the fallback; the
# live truth is read from the registry by `license_summary()` (the manifest carries one or
# more `application/vnd.ollama.image.license` layers whose bytes start with the license
# name), so what the GUI shows can be checked against the source at any time.
RECOMMENDED_MODELS: list[dict[str, Any]] = [
    {
        "name": "qwen3.5:4b",
        "role": "default",
        "label_zh": "首选 · 中文判断优",
        "label_en": "Primary · strong Chinese judgment",
        "size_gb": 3.4,
        "quant": "Q4_K_M",
        "source_url": "https://ollama.com/library/qwen3.5:4b",
        "license": "Apache-2.0",
        "manifest_digest": (
            "sha256:81fb60c7daa80fc1123380b98970b320ae233409f0f71a72ed7b9b0d62f40490"
        ),
        "evidence": [
            "bench/results/sweep-1785846162.json",
            "bench/results/sweep-1785846684.json",
        ],
        "verdict": "with_kdna 12/12 (full) · 11/12 (compact) · gain +5/+4 vs baseline 7/12",
    },
    {
        "name": "llama3.2:3b",
        "role": "low-bandwidth",
        "label_zh": "低带宽 · 下载最小",
        "label_en": "Low bandwidth · smallest download",
        "size_gb": 2.0,
        "quant": "Q4_K_M",
        "source_url": "https://ollama.com/library/llama3.2:3b",
        "license": "Llama 3.2 Community License Agreement",
        "manifest_digest": (
            "sha256:dde5aa3fc5ffc17176b5e8bdc82f587b24b2678c6c66101bf7da77af9f7ccdff"
        ),
        "evidence": [
            "bench/results/sweep-1785847396.json",
            "bench/results/sweep-1785847651.json",
        ],
        "verdict": "with_kdna 11/12 (both arms) · gain +7 vs baseline 4/12",
    },
]

FORGE_MODELS: list[dict[str, Any]] = [
    {
        "name": "aikdna-forge:9b",
        "role": "forge",
        "label_zh": "私密本机铸造 · AIKDNA-Forge-9B（待 GGUF 验收锁定）",
        "label_en": "Local private forging · AIKDNA-Forge-9B (pending GGUF verification)",
        "size_gb": 6.5,
        "quant": "Q5_K_M",
        "install_mode": "verified_gguf_modelfile",
        "source_url": "https://github.com/aikdna/kdna-work",
        "license": "Apache-2.0",
        "manifest_digest": None,
        "measured": False,
        "recommendable": False,
        "evidence": [
            "AIKDNA-Forge-9B Apache-2.0 verified_gguf_modelfile contract (pending GGUF verification)",
        ],
        "verdict": "pending_gguf_verification",
    },
]

_RECOMMENDED_NAMES = {m["name"] for m in RECOMMENDED_MODELS}
_FORGE_MODEL_NAMES = {
    "aikdna-forge:9b",
    "aikdna/aikdna-forge:9b",
}


def model_param_profile(model: str) -> Optional[dict[str, Any]]:
    """Per-model native Ollama parameter & KDNA rendering profile.

    Keeps <= 4B models on compact 1,500-char KDNA capsules (`num_predict >= 300`) while
    routing AIKDNA-Forge-9B to full two-step KDNA reading (`num_predict >= 2048`) with
    `think: false` and `temperature: 0.2`. Never overrides Modelfile anti-loop params
    (`repeat_last_n`, `repeat_penalty`, `top_p`, `stop`).
    """
    bare = model.split(":", 1)[1] if model.startswith("ollama:") else model
    if bare in _RECOMMENDED_NAMES:
        return {
            "tier": "small",
            "think": PARAM_PROFILE["think"],
            "temperature": PARAM_PROFILE["temperature"],
            "num_predict": PARAM_PROFILE["num_predict"],
            "kdna_rendering": "compact",
        }
    if bare in _FORGE_MODEL_NAMES:
        return {
            "tier": "forge",
            "think": False,
            "temperature": 0.2,
            "num_predict": 2_048,
            "kdna_rendering": "full",
        }
    return None


def recommended_model(name: str) -> Optional[dict[str, Any]]:
    """The catalogue record for ``name`` (general recommended models + forge placeholders)."""
    bare = name.split(":", 1)[1] if name.startswith("ollama:") else name
    for m in RECOMMENDED_MODELS:
        if m["name"] == bare:
            return m
    for m in FORGE_MODELS:
        if m["name"] == bare:
            return m
    return None


# --------------------------------------------------------------------------- #
# 17q — provenance: license, quantization and the live digest, read from the registry
#
# Owner R14 asks the downloader to *show* the license and the source. Showing a label we
# typed is worth nothing; the manifest the user is about to install from carries
# `application/vnd.ollama.image.license` layers whose bytes literally begin with the
# license name, and a config blob that names the quantization. So we read those, cache
# them for the process, and hand the GUI something a reviewer can re-fetch with one curl.
# --------------------------------------------------------------------------- #

REGISTRY_ORIGIN = "https://registry.ollama.ai/v2"
REGISTRY_BASE = f"{REGISTRY_ORIGIN}/library"
LICENSE_MEDIA_TYPE = "application/vnd.ollama.image.license"
MODEL_MEDIA_TYPE = "application/vnd.ollama.image.model"
_MANIFEST_ACCEPT = (
    "application/vnd.docker.distribution.manifest.v2+json,"
    "application/vnd.oci.image.manifest.v1+json"
)
_PROVENANCE_CACHE: dict[str, dict[str, Any]] = {}
_PROVENANCE_LOCK = threading.Lock()


def registry_repo_and_tag(model: str) -> tuple[str, str, str]:
    """Resolve ``(host, repo, tag)`` supporting library, namespaced, and external-host refs.

    Examples:
    - ``qwen3.5:4b`` -> ``("registry.ollama.ai", "library/qwen3.5", "4b")``
    - ``aikdna/aikdna-forge:9b`` -> ``("registry.ollama.ai", "aikdna/aikdna-forge", "9b")``
    - ``hf.co/aikdna/AIKDNA-Forge-9B-GGUF:Q5_K_M`` -> ``("hf.co", "aikdna/AIKDNA-Forge-9B-GGUF", "Q5_K_M")``
    """
    bare = model.split(":", 1)[1] if model.startswith("ollama:") else model
    bare = bare.strip()
    slash_idx = bare.rfind("/")
    colon_idx = bare.rfind(":")
    if colon_idx > slash_idx:
        path_part, tag = bare[:colon_idx], bare[colon_idx + 1 :] or "latest"
    else:
        path_part, tag = bare, "latest"
    if "/" not in path_part:
        return "registry.ollama.ai", f"library/{path_part}", tag
    first, rest = path_part.split("/", 1)
    if "." in first or ":" in first:
        return first, rest, tag
    return "registry.ollama.ai", path_part, tag


def registry_parts(model: str) -> tuple[str, str]:
    """(name, tag) for a model reference such as ``llama3.2:3b`` or ``ns/model:tag``."""
    _host, repo, tag = registry_repo_and_tag(model)
    name = repo[len("library/") :] if repo.startswith("library/") else repo
    return name, tag


def _registry_manifest_url(model: str) -> str:
    host, repo, tag = registry_repo_and_tag(model)
    return f"https://{host}/v2/{repo}/manifests/{tag}"


def _registry_blob_url(model: str, digest: str) -> str:
    host, repo, _tag = registry_repo_and_tag(model)
    return f"https://{host}/v2/{repo}/blobs/{digest}"


def registry_manifest(model: str, timeout: float = 8.0) -> Optional[dict[str, Any]]:
    """The published manifest for ``model`` (None when it cannot be read)."""
    import httpx

    try:
        r = httpx.get(
            _registry_manifest_url(model),
            headers={"Accept": _MANIFEST_ACCEPT},
            timeout=timeout,
        )
        if r.status_code != 200:
            return None
        return r.json()
    except Exception:
        return None


def _blob_text(model_or_name: str, digest: str, timeout: float = 8.0) -> Optional[str]:
    import httpx

    try:
        r = httpx.get(_registry_blob_url(model_or_name, digest), timeout=timeout)
        if r.status_code != 200:
            return None
        return r.content.decode("utf-8", "replace")
    except Exception:
        return None


def _first_meaningful_line(text: str) -> Optional[str]:
    """The license *name* — first non-empty, non-URL line of the license blob."""
    for line in text.splitlines():
        stripped = line.strip().strip("#* ").strip()
        if not stripped or stripped.lower().startswith(("http://", "https://")):
            continue
        return stripped[:160]
    return None


def provenance(model: str, *, fetch: bool = True, timeout: float = 8.0) -> dict[str, Any]:
    """What a user is about to install: license text + quantization + live digest check.

    ``verified`` is the honest headline. When the registry cannot be reached we still
    return the catalogue's label, with ``verified=False`` and the reason — never a
    silently promoted guess.
    """
    rec = recommended_model(model) or {}
    host, repo, tag = registry_repo_and_tag(model)
    name = repo[len("library/") :] if repo.startswith("library/") else repo
    key = f"{name}:{tag}" if host == "registry.ollama.ai" else f"{host}/{repo}:{tag}"
    with _PROVENANCE_LOCK:
        cached = _PROVENANCE_CACHE.get(key)
    if cached is not None and fetch:
        return cached

    default_source = (
        f"https://ollama.com/{repo}:{tag}"
        if host == "registry.ollama.ai"
        else f"https://{host}/{repo}"
    )
    out: dict[str, Any] = {
        "model": key,
        "source_url": rec.get("source_url") or default_source,
        "registry_url": _registry_manifest_url(model),
        "quant": rec.get("quant"),
        "license": rec.get("license"),
        "license_layers": [],
        "verified": False,
        "digest_match": None,
        "note": None,
    }
    if not fetch:
        out["note"] = "registry not consulted (offline catalogue label only)"
        return out

    manifest = registry_manifest(model, timeout=timeout)
    if manifest is None:
        out["note"] = "registry unreachable — showing the catalogue label only"
        return out

    layers = manifest.get("layers") or []
    for layer in layers:
        if layer.get("mediaType") != LICENSE_MEDIA_TYPE:
            continue
        digest = layer.get("digest") or ""
        text = _blob_text(model, digest, timeout=timeout)
        entry = {
            "digest": digest,
            "size": layer.get("size"),
            "url": _registry_blob_url(model, digest),
            "name": _first_meaningful_line(text) if text else None,
        }
        out["license_layers"].append(entry)
    if out["license_layers"]:
        out["license"] = out["license_layers"][0]["name"] or out["license"]

    live_model_digest = next(
        (l.get("digest") for l in layers if l.get("mediaType") == MODEL_MEDIA_TYPE), None
    )
    pinned = rec.get("manifest_digest")
    if live_model_digest and pinned:
        out["digest_match"] = live_model_digest == pinned
        out["live_model_digest"] = live_model_digest
        out["pinned_model_digest"] = pinned

    config = manifest.get("config") or {}
    cfg_digest = config.get("digest")
    if cfg_digest:
        import json as _json

        cfg_text = _blob_text(model, cfg_digest, timeout=timeout)
        if cfg_text:
            try:
                out["quant"] = _json.loads(cfg_text).get("file_type") or out["quant"]
            except (ValueError, TypeError):
                pass

    out["total_download_bytes"] = sum(
        int(l.get("size") or 0) for l in layers
    ) + int(config.get("size") or 0)
    out["verified"] = bool(out["license_layers"]) and out["digest_match"] is not False
    if not out["verified"]:
        out["note"] = "license layers or pinned digest did not line up with the registry"
    with _PROVENANCE_LOCK:
        _PROVENANCE_CACHE[key] = out
    return out


# --------------------------------------------------------------------------- #
# 17q — the download gate and one-click delete
# --------------------------------------------------------------------------- #

def pull_preflight(
    model: str,
    *,
    hardware: Optional[dict[str, Any]] = None,
    installed: bool = False,
) -> dict[str, Any]:
    """The gate ``POST /v1/local-setup/pull`` runs before a single byte is fetched.

    Delegates the judgment to :mod:`coworker.tools.local_tier` (one place), and passes the
    verdict through untouched so the caller reports the named reason and the next step.
    """
    from . import local_tier

    verdict = local_tier.check_install(model, hardware, installed=installed)
    return {
        "ok": bool(verdict["ok"]),
        "code": verdict["code"],
        "model": verdict.get("model", model),
        "expected_gb": verdict.get("expected_gb"),
        "free_gb": verdict.get("free_gb"),
        "ram_gb": verdict.get("ram_gb"),
        "download_bytes": verdict.get("download_bytes"),
        "detail": verdict.get("detail"),
        "next_step": verdict.get("next_step"),
        "verdict": verdict,
    }


def delete_model(
    model: str,
    *,
    base_url: str = DEFAULT_OLLAMA_URL,
    disk_path: Optional[Path] = None,
    home: Optional[Path] = None,
    timeout: float = 180.0,
) -> dict[str, Any]:
    """Remove a pulled model and report whether the disk actually came back.

    "One click delete and the disk is returned" is only true if something measures it, so
    this measures **two** things before and after: the model store's own byte count, and the
    volume's free space. Measured on this machine (2026-09-21): a 2.0 GB delete takes the
    store from 2.0 GB to 0 while `df` free space moves by only a few KB — APFS accounting
    (and anything else writing to the volume, e.g. a CI job) makes the free-space delta
    noisy, so the store measurement is the one that can be trusted and the free-space delta
    is reported beside it rather than presented as the truth. A model the server does not
    have is not an error (``already_absent``).
    """
    from . import local_tier

    bare = model.split(":", 1)[1] if model.startswith("ollama:") else model
    base = resolve_base(base_url)
    free_before = local_tier.free_disk_bytes(disk_path)
    store_before = model_store_bytes(home)
    if not server_alive(base):
        return {
            "ok": False,
            "code": "server_unreachable",
            "detail": "Ollama server not reachable",
            "free_disk_before_bytes": free_before,
            "store_bytes_before": store_before,
        }
    installed_before = {
        m["name"] for m in list_installed(base)
    }
    if bare not in installed_before:
        return {
            "ok": True,
            "code": "already_absent",
            "model": bare,
            "free_disk_before_bytes": free_before,
            "free_disk_after_bytes": free_before,
            "store_bytes_before": store_before,
            "store_bytes_after": store_before,
            "reclaimed_bytes": 0,
            "reclaimed": True,
        }
    import httpx

    try:
        # `httpx.delete()` takes no request body (measured: httpx 0.28.1 raises
        # `TypeError: delete() got an unexpected keyword argument 'json'`), so the DELETE
        # with a JSON body goes through `request` — Ollama's /api/delete expects one.
        r = httpx.request(
            "DELETE", f"{base}/api/delete", json={"model": bare}, timeout=timeout
        )
        r.raise_for_status()
    except Exception as exc:
        return {
            "ok": False,
            "code": "delete_failed",
            "model": bare,
            "detail": f"{type(exc).__name__}: {exc}",
            "free_disk_before_bytes": free_before,
            "store_bytes_before": store_before,
        }
    free_after = local_tier.free_disk_bytes(disk_path)
    store_after = model_store_bytes(home)
    still = bare in {m["name"] for m in list_installed(base)}
    reclaimed_bytes = max(0, (store_before or 0) - (store_after or 0))
    return {
        "ok": not still,
        "code": "deleted" if not still else "still_installed",
        "model": bare,
        "free_disk_before_bytes": free_before,
        "free_disk_after_bytes": free_after,
        "free_disk_delta_bytes": free_after - free_before,
        "store_bytes_before": store_before,
        "store_bytes_after": store_after,
        "reclaimed_bytes": reclaimed_bytes,
        "reclaimed": reclaimed_bytes > 0 or not still,
        "note": (
            "store measurement is authoritative; the free-space delta is noisy under APFS "
            "and any concurrent writer"
        ),
    }


def is_small_tier(model: str) -> bool:
    """Whether ``model`` belongs to the measured small/local judgment tier.

    The tier drives both the B1c parameter profile and (later) the compact
    injection choice — cloud models are never in this tier.
    """
    bare = model.split(":", 1)[1] if model.startswith("ollama:") else model
    return bare in _RECOMMENDED_NAMES


def normalize_base_url(url: Optional[str]) -> str:
    """The NATIVE Ollama root URL (no ``/v1`` suffix) from a stored/entered URL."""
    base = (url or DEFAULT_OLLAMA_URL).strip().rstrip("/")
    if not base:
        base = DEFAULT_OLLAMA_URL
    if base.endswith("/v1"):
        base = base[: -len("/v1")]
    return base


def _candidate_urls(base: str) -> list[str]:
    """Probe candidates for a base URL. ``localhost`` may resolve to ::1 first while
    Ollama listens on 127.0.0.1 only (measured on this very machine: httpx timed out
    on localhost, 200 on 127.0.0.1) — so the IPv4 literal is always a fallback."""
    out = [base]
    if "://localhost" in base:
        out.append(base.replace("://localhost", "://127.0.0.1", 1))
    return out


def resolve_base(base_url: str, timeout: float = 1.0) -> str:
    """The first candidate URL that actually answers ``/api/version`` (or the
    original base when nothing answers — callers then fail with their own error)."""
    import httpx

    base = normalize_base_url(base_url)
    for cand in _candidate_urls(base):
        try:
            if httpx.get(cand + "/api/version", timeout=timeout).status_code == 200:
                return cand
        except Exception:
            continue
    return base


def install_guidance() -> dict[str, Any]:
    """Platform-specific install hint for a machine without Ollama."""
    if sys.platform == "darwin":
        url, note = "https://ollama.com/download/mac", "Download Ollama for macOS, install, and it runs in the menu bar."
    elif sys.platform.startswith("win"):
        url, note = "https://ollama.com/download/windows", "Download Ollama for Windows and run the installer."
    else:
        url, note = "https://ollama.com/download/linux", "Install with: curl -fsSL https://ollama.com/install.sh | sh"
    return {"url": url, "note": note, "check_cmd": "ollama --version"}


# --------------------------------------------------------------------------- #
# detection
# --------------------------------------------------------------------------- #

def binary_present() -> bool:
    """Whether the ``ollama`` CLI is on PATH."""
    return shutil.which("ollama") is not None


def binary_version() -> Optional[str]:
    """Best-effort `ollama --version` (None when absent or unreadable)."""
    if not binary_present():
        return None
    try:
        out = subprocess.run(
            ["ollama", "--version"], capture_output=True, text=True, timeout=5
        )
        text = (out.stdout or out.stderr or "").strip()
        return text or None
    except Exception:
        return None


def server_alive(base_url: str = DEFAULT_OLLAMA_URL, timeout: float = 1.5) -> bool:
    """Liveness probe against the NATIVE API (``/api/version``), with the
    localhost→127.0.0.1 fallback (see ``_candidate_urls``)."""
    import httpx

    base = normalize_base_url(base_url)
    for cand in _candidate_urls(base):
        try:
            if httpx.get(cand + "/api/version", timeout=timeout).status_code == 200:
                return True
        except Exception:
            continue
    return False


def server_version(base_url: str = DEFAULT_OLLAMA_URL) -> Optional[str]:
    import httpx

    base = resolve_base(base_url)
    try:
        data = httpx.get(base + "/api/version", timeout=1.5).json()
        return data.get("version")
    except Exception:
        return None


def model_store_bytes(home: Optional[Path] = None) -> Optional[int]:
    """Total bytes under the Ollama model store (``~/.ollama/models``).

    This — not the volume's free-space delta — is the honest measure of what a model costs
    and what a delete gives back; see :func:`delete_model` for the measurement that showed
    why. ``None`` when the store does not exist yet.
    """
    root = (Path(home) if home else Path(os.environ.get("HOME", "~")).expanduser()) / ".ollama" / "models"
    if not root.exists():
        return None
    total = 0
    for path in root.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            continue
    return total


def installed_model_digest(model: str, home: Optional[Path] = None) -> Optional[str]:
    """The installed model-layer manifest digest for ``model`` (or None).

    Same manifest-store read the B1 sweep used (``bench/sweep_local_models.py``),
    so the pinned digest and the post-install verification compare identical
    coordinates. Manifests live under
    ``~/.ollama/models/manifests/registry.ollama.ai/library/<name>/<tag>``.
    """
    root = Path(home) if home else Path(os.environ.get("HOME", "~")).expanduser()
    host, repo, tag = registry_repo_and_tag(model)
    manifest_path = root / ".ollama" / "models" / "manifests" / host / repo / tag
    if not manifest_path.is_file() and host == "registry.ollama.ai" and not repo.startswith("library/"):
        manifest_path = root / ".ollama" / "models" / "manifests" / host / "library" / repo / tag
    if not manifest_path.is_file():
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        for layer in data.get("layers", []):
            if layer.get("mediaType") == "application/vnd.ollama.image.model":
                return layer.get("digest")
    except (json.JSONDecodeError, OSError):
        return None
    return None


def list_installed(base_url: str = DEFAULT_OLLAMA_URL) -> list[dict[str, Any]]:
    """Models currently pulled into the server, annotated with recommendation state."""
    import httpx

    base = resolve_base(base_url)
    try:
        data = httpx.get(base + "/api/tags", timeout=2.0).json()
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for m in data.get("models", []):
        name = m.get("name")
        if not name:
            continue
        rec = recommended_model(name)
        entry: dict[str, Any] = {
            "name": name,
            "size_bytes": m.get("size"),
            "recommended": rec is not None,
        }
        if rec is not None:
            digest = installed_model_digest(name)
            entry["digest"] = digest
            entry["digest_match"] = digest == rec["manifest_digest"]
        out.append(entry)
    return out


def detect(base_url: str = DEFAULT_OLLAMA_URL) -> dict[str, Any]:
    """Full local-run detection snapshot for the setup UI. ``base_url`` reports the
    EFFECTIVE URL (localhost may be swapped for 127.0.0.1 when ::1 shadows it)."""
    base = resolve_base(base_url)
    alive = server_alive(base)
    return {
        "binary": binary_present(),
        "binary_version": binary_version(),
        "server_alive": alive,
        "server_version": server_version(base) if alive else None,
        "base_url": base,
        "models": list_installed(base) if alive else [],
        "install": install_guidance(),
    }


# --------------------------------------------------------------------------- #
# pull manager (background thread + pollable progress)
# --------------------------------------------------------------------------- #

class PullManager:
    """One pull at a time per model, progress pollable over REST.

    Pulls talk to Ollama's native ``POST /api/pull`` with ``stream:true`` and
    follow the NDJSON progress events. State machine per model:
    ``idle -> pulling -> verifying -> done | error``.
    """

    def __init__(self, base_url: str = DEFAULT_OLLAMA_URL) -> None:
        self._base = normalize_base_url(base_url)
        self._lock = threading.Lock()
        self._state: dict[str, dict[str, Any]] = {}

    def set_base_url(self, base_url: str) -> None:
        self._base = normalize_base_url(base_url)

    def status(self, model: str) -> dict[str, Any]:
        with self._lock:
            st = self._state.get(model)
            return dict(st) if st else {"state": "idle", "model": model}

    def start(self, model: str) -> dict[str, Any]:
        """Begin pulling ``model`` (must be on the verified pull-recommended list)."""
        rec = next((m for m in RECOMMENDED_MODELS if m["name"] == model), None)
        if rec is None:
            return {"ok": False, "error": f"model not on the recommended list: {model}"}
        self._base = resolve_base(self._base)  # localhost→127.0.0.1 when ::1 shadows
        with self._lock:
            st = self._state.get(model)
            if st and st.get("state") in ("pulling", "verifying"):
                return {"ok": True, "started": False, "status": dict(st)}
            self._state[model] = {
                "state": "pulling",
                "model": model,
                "status": "starting…",
                "completed": 0,
                "total": 0,
            }
        t = threading.Thread(target=self._run, args=(model, rec), daemon=True)
        t.start()
        return {"ok": True, "started": True, "status": self.status(model)}

    def _update(self, model: str, **fields: Any) -> None:
        with self._lock:
            st = self._state.setdefault(model, {"state": "pulling", "model": model})
            st.update(fields)

    def _run(self, model: str, rec: dict[str, Any]) -> None:
        import httpx

        try:
            with httpx.Client(base_url=self._base, timeout=httpx.Timeout(600.0)) as client:
                with client.stream(
                    "POST", "/api/pull", json={"model": model, "stream": True}
                ) as resp:
                    resp.raise_for_status()
                    for line in resp.iter_lines():
                        if not line:
                            continue
                        try:
                            ev = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if ev.get("error"):
                            raise RuntimeError(ev["error"])
                        self._update(
                            model,
                            status=ev.get("status") or "",
                            completed=ev.get("completed") or 0,
                            total=ev.get("total") or 0,
                        )
        except Exception as exc:
            self._update(model, state="error", error=str(exc))
            return
        # verify the installed bytes against the pinned measurement digest
        self._update(model, state="verifying", status="verifying digest")
        digest = installed_model_digest(model)
        self._update(
            model,
            state="done",
            status="done",
            digest=digest,
            digest_match=digest == rec["manifest_digest"] if digest else False,
        )


# --------------------------------------------------------------------------- #
# Phase 1A — verified local GGUF + Modelfile installation & 2-turn smoke gate
# --------------------------------------------------------------------------- #

_TRIPLE_QUOTE_BLOCK_RE = re.compile(
    r'^\s*(LICENSE|TEMPLATE|SYSTEM)\s+"""([\s\S]*?)"""',
    re.MULTILINE,
)
_SINGLE_LINE_DIRECTIVE_RE = re.compile(
    r'^\s*(LICENSE|TEMPLATE|SYSTEM)\s+"([^"\n]*)"',
    re.MULTILINE,
)
_PARAMETER_RE = re.compile(r"^\s*PARAMETER\s+(\S+)\s+(.+?)\s*$", re.MULTILINE)


def _sha256_file_stream(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return f"sha256:{h.hexdigest()}"


def _parse_modelfile_directives(text: str) -> dict[str, Any]:
    blocks: dict[str, str] = {}
    for m in _TRIPLE_QUOTE_BLOCK_RE.finditer(text):
        blocks[m.group(1)] = m.group(2)
    for m in _SINGLE_LINE_DIRECTIVE_RE.finditer(text):
        blocks.setdefault(m.group(1), m.group(2))
    params: dict[str, Any] = {}
    stops: list[str] = []
    for m in _PARAMETER_RE.finditer(text):
        key = m.group(1).strip()
        raw_val = m.group(2).strip()
        if raw_val.startswith('"') and raw_val.endswith('"') and len(raw_val) >= 2:
            val: Any = raw_val[1:-1]
        else:
            try:
                val = int(raw_val)
            except ValueError:
                try:
                    val = float(raw_val)
                except ValueError:
                    val = raw_val
        if key == "stop":
            stops.append(str(val))
        else:
            params[key] = val
    if stops:
        params["stop"] = stops
    return {
        "license": blocks.get("LICENSE"),
        "template": blocks.get("TEMPLATE"),
        "system": blocks.get("SYSTEM"),
        "parameters": params,
    }


def verify_ollama_model_contract(
    model: str,
    *,
    base_url: str = DEFAULT_OLLAMA_URL,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Post-install 2-turn native /api/chat contract smoke gate (KDNA_WORK_OLLAMA_CONTRACT).

    Verifies BOTH `stream=False` and `stream=True` with `truncate=False, shift=False`
    and a minimal tool schema, failing closed (`KDNA_OLLAMA_SMOKE_FAILED`) on HTTP error,
    empty turn, or raw `<think>` leakage in visible content.
    """
    import httpx

    base = resolve_base(base_url)
    bare = model.split(":", 1)[1] if model.startswith("ollama:") else model
    probe_tools = [
        {
            "type": "function",
            "function": {
                "name": "kdna_ping",
                "description": "Minimal contract probe tool.",
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        }
    ]
    probe_messages = [{"role": "user", "content": "Reply with OK."}]
    base_req = {
        "model": bare,
        "messages": probe_messages,
        "tools": probe_tools,
        "truncate": False,
        "shift": False,
        "think": False,
    }
    turns: list[dict[str, Any]] = []
    try:
        with httpx.Client(base_url=base, timeout=httpx.Timeout(timeout)) as client:
            # Turn 1: non-streaming
            r1 = client.post("/api/chat", json={**base_req, "stream": False})
            r1.raise_for_status()
            d1 = r1.json()
            if d1.get("error"):
                return {
                    "ok": False,
                    "code": "KDNA_OLLAMA_SMOKE_FAILED",
                    "detail": f"non-streaming error: {d1['error']}",
                }
            c1 = str((d1.get("message") or {}).get("content") or "")
            if "<think>" in c1 or "</think>" in c1:
                return {
                    "ok": False,
                    "code": "KDNA_OLLAMA_SMOKE_FAILED",
                    "detail": "raw <think> tag leaked in non-streaming content",
                }
            if not c1.strip() and not (d1.get("message") or {}).get("tool_calls"):
                return {
                    "ok": False,
                    "code": "KDNA_OLLAMA_SMOKE_FAILED",
                    "detail": "empty non-streaming turn",
                }
            turns.append({"stream": False, "chars": len(c1)})

            # Turn 2: streaming NDJSON
            stream_chunks: list[str] = []
            saw_tool_call = False
            with client.stream("POST", "/api/chat", json={**base_req, "stream": True}) as r2:
                r2.raise_for_status()
                for line in r2.iter_lines():
                    if not line:
                        continue
                    ev = json.loads(line)
                    if ev.get("error"):
                        return {
                            "ok": False,
                            "code": "KDNA_OLLAMA_SMOKE_FAILED",
                            "detail": f"streaming error: {ev['error']}",
                        }
                    msg = ev.get("message") or {}
                    delta = str(msg.get("content") or "")
                    if delta:
                        stream_chunks.append(delta)
                    if msg.get("tool_calls"):
                        saw_tool_call = True
            c2 = "".join(stream_chunks)
            if "<think>" in c2 or "</think>" in c2:
                return {
                    "ok": False,
                    "code": "KDNA_OLLAMA_SMOKE_FAILED",
                    "detail": "raw <think> tag leaked in streaming content",
                }
            if not c2.strip() and not saw_tool_call:
                return {
                    "ok": False,
                    "code": "KDNA_OLLAMA_SMOKE_FAILED",
                    "detail": "empty streaming turn",
                }
            turns.append({"stream": True, "chars": len(c2)})
    except Exception as exc:
        return {
            "ok": False,
            "code": "KDNA_OLLAMA_SMOKE_FAILED",
            "detail": str(exc),
        }
    return {"ok": True, "code": "verified", "model": bare, "turns": turns}


def create_verified_local_model(
    *,
    name: str,
    gguf_path: Path,
    expected_gguf_sha256: str,
    modelfile_template: Path,
    base_url: str = DEFAULT_OLLAMA_URL,
    timeout: float = 600.0,
) -> dict[str, Any]:
    """Install a locally verified GGUF model via Ollama native ``POST /api/create``.

    Fail-closed gates before and after creation:
    1. Streaming SHA-256 of ``gguf_path`` must match ``expected_gguf_sha256``
       (``KDNA_OLLAMA_GGUF_DIGEST_MISMATCH``).
    2. ``modelfile_template`` LICENSE block first meaningful line must equal
       ``Apache-2.0`` (``KDNA_OLLAMA_LICENSE_UNVERIFIED``).
    3. ``modelfile_template`` must include an explicit ``TEMPLATE`` directive
       (``KDNA_OLLAMA_TEMPLATE_MISSING``).
    4. Runs post-install 2-turn ``verify_ollama_model_contract`` smoke check
       (``KDNA_OLLAMA_SMOKE_FAILED``).
    """
    import httpx

    gguf = Path(gguf_path)
    mf_path = Path(modelfile_template)
    if not gguf.is_file():
        return {
            "ok": False,
            "code": "KDNA_OLLAMA_GGUF_DIGEST_MISMATCH",
            "detail": f"GGUF file not found: {gguf.name}",
        }
    expected_norm = (
        expected_gguf_sha256
        if expected_gguf_sha256.startswith("sha256:")
        else f"sha256:{expected_gguf_sha256}"
    ).lower()
    actual_sha = _sha256_file_stream(gguf).lower()
    if actual_sha != expected_norm:
        return {
            "ok": False,
            "code": "KDNA_OLLAMA_GGUF_DIGEST_MISMATCH",
            "expected": expected_norm,
            "actual": actual_sha,
            "detail": "GGUF SHA-256 mismatch",
        }

    if not mf_path.is_file():
        return {
            "ok": False,
            "code": "KDNA_OLLAMA_MODELFILE_NOT_FOUND",
            "detail": f"Modelfile template not found: {mf_path.name}",
        }
    mf_text = mf_path.read_text(encoding="utf-8")
    parsed = _parse_modelfile_directives(mf_text)
    license_text = parsed.get("license") or ""
    first_license = _first_meaningful_line(license_text)
    if first_license != "Apache-2.0":
        return {
            "ok": False,
            "code": "KDNA_OLLAMA_LICENSE_UNVERIFIED",
            "found": first_license,
            "detail": "Modelfile LICENSE first meaningful line must be Apache-2.0",
        }

    template_text = parsed.get("template")
    if not template_text or not template_text.strip():
        return {
            "ok": False,
            "code": "KDNA_OLLAMA_TEMPLATE_MISSING",
            "detail": "Modelfile must include an explicit native tool-calling TEMPLATE block",
        }

    base = resolve_base(base_url)
    bare = name.split(":", 1)[1] if name.startswith("ollama:") else name
    create_payload: dict[str, Any] = {
        "model": bare,
        "files": {gguf.name: actual_sha},
        "template": template_text,
        "license": license_text,
        "parameters": parsed.get("parameters") or {},
        "stream": True,
    }
    if parsed.get("system"):
        create_payload["system"] = parsed["system"]

    def _stream_gguf_chunks(path: Path) -> Any:
        with path.open("rb") as fh:
            while True:
                block = fh.read(1024 * 1024)
                if not block:
                    break
                yield block

    statuses: list[str] = []
    blob_uploaded = False
    try:
        with httpx.Client(base_url=base, timeout=httpx.Timeout(timeout)) as client:
            # Ollama >= 0.5.5 requires referenced GGUF digests to exist in /api/blobs first.
            head_resp = client.head(f"/api/blobs/{actual_sha}")
            if head_resp.status_code == 404:
                upload_resp = client.post(
                    f"/api/blobs/{actual_sha}",
                    content=_stream_gguf_chunks(gguf),
                    headers={
                        "Content-Type": "application/octet-stream",
                        "Content-Length": str(gguf.stat().st_size),
                    },
                )
                if upload_resp.status_code not in (200, 201):
                    upload_resp.raise_for_status()
                blob_uploaded = True
            elif head_resp.status_code != 200:
                head_resp.raise_for_status()

            with client.stream("POST", "/api/create", json=create_payload) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line:
                        continue
                    ev = json.loads(line)
                    if ev.get("error"):
                        return {
                            "ok": False,
                            "code": "KDNA_OLLAMA_CREATE_FAILED",
                            "detail": str(ev["error"]),
                        }
                    if ev.get("status"):
                        statuses.append(str(ev["status"]))
    except Exception as exc:
        return {
            "ok": False,
            "code": "KDNA_OLLAMA_CREATE_FAILED",
            "detail": str(exc),
        }

    smoke = verify_ollama_model_contract(bare, base_url=base, timeout=min(timeout, 60.0))
    if not smoke.get("ok"):
        return {
            "ok": False,
            "code": smoke.get("code", "KDNA_OLLAMA_SMOKE_FAILED"),
            "detail": smoke.get("detail"),
            "model": bare,
            "gguf_sha256": actual_sha,
        }
    return {
        "ok": True,
        "code": "created",
        "model": bare,
        "gguf_sha256": actual_sha,
        "blob_uploaded": blob_uploaded,
        "license": first_license,
        "statuses": statuses,
        "smoke": smoke,
    }

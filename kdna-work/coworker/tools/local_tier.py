"""17q — the *local tier*: one place that answers "can this machine run a local model,
and which one?".

Owner decision R14 (2026-09-21): a user may configure **no key at all** — if this
machine's memory and free disk allow it, kdnawork installs a matching small model and
it just works. The local tier is the "works the moment you install it / nothing leaves
the machine / works offline" path; it is **not** a replacement for the main model
(connecting a user-configured model provider per R13 stays the primary route).

This module owns three things and nothing else:

1. :func:`probe_hardware` — the readings (memory, GPU, free disk), each carrying the
   command it came from, so a reviewer can re-run the same command and compare.
2. :data:`TIERS` — the capability→model table as source constants (budget-style: a
   number in the code, not a sentence in a document). **Only measured models are
   recommended**; bigger tiers exist in the table as ``measured=False`` so the gap is
   visible, and :func:`recommend` can never return one (see the negative-control test).
3. :func:`recommend` / :func:`check_install` — the honest verdict, including the path
   where the answer is "this machine should connect a model provider instead".

Discipline borrowed from the runtime-budget suite (17a):

* **No environment variable may change a verdict.** Every decision reads the probe dict
  passed in; the routes never accept an override. ``overrides`` exists for tests only.
* Counting/size judgments beat wall-clock ones. The one threshold that *is* a size
  (free disk) carries an explicit headroom so the machine is never left full.
* Every refusal has a **named reason code** plus a readable next step.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

GIB = 1024**3

#: Below this much RAM we do not offer a local tier at all — the honest answer is
#: "connect a model provider". 8 GiB is the floor where a 3B q4 model plus the OS, the app and
#: a working context still fit.
MIN_LOCAL_MEMORY_BYTES = 8 * GIB

#: At or above this much RAM the larger *measured* model is the default; below it the
#: small tier is, because on an 8–15 GiB machine the headroom is what keeps the app
#: responsive while a model is loaded.
COMFORT_MEMORY_BYTES = 16 * GIB

#: Free disk that must remain after a model is installed. A model download that fills the
#: machine is a worse outcome than not offering the download (we measured the cost of a
#: full disk on 2026-09-21: it turns CI and every local gate red at once).
DISK_HEADROOM_BYTES = 4 * GIB


@dataclass(frozen=True)
class ModelTier:
    """One row of the local-tier table: what we would install, and what it needs."""

    model: str
    quant: str
    size_bytes: int
    min_memory_bytes: int
    role: str  # "default" | "low-bandwidth" | "forge"
    #: ``True`` only for a model we have actually measured (B1 J-Bench sweep). A row with
    #: ``measured=False`` is a visible placeholder for a tier we have *not* measured yet.
    measured: bool
    #: Whether :func:`recommend` may ever return this row. Equals ``measured`` today; kept
    #: separate so an unmeasured row can be listed without becoming installable.
    recommendable: bool
    evidence: tuple[str, ...] = field(default=())


#: The local-tier table. Sizes are the **measured** install total (every layer of the
#: published manifest plus its config), read from the Ollama registry on 2026-09-21 — not
#: copied from a product page; ``e2e-workspace/verify_local_tier.py`` re-reads the registry
#: and fails when a number here drifts.
#:
#: The two measured rows are the B1 J-Bench verdicts (see ``tools/ollama_setup.py``); the
#: unmeasured rows are listed so the *gap* is honest, never to be installed on a guess.
TIERS: tuple[ModelTier, ...] = (
    ModelTier(
        model="qwen3.5:4b",
        quant="Q4_K_M",
        size_bytes=3_389_983_735,
        min_memory_bytes=COMFORT_MEMORY_BYTES,
        role="default",
        measured=True,
        recommendable=True,
        evidence=(
            "bench/results/sweep-1785846162.json",
            "bench/results/sweep-1785846684.json",
            "registry manifest 2026-09-21: 3.16 GiB total, file_type Q4_K_M, Apache-2.0 license layer",
        ),
    ),
    ModelTier(
        model="llama3.2:3b",
        quant="Q4_K_M",
        size_bytes=2_019_393_189,
        min_memory_bytes=MIN_LOCAL_MEMORY_BYTES,
        role="low-bandwidth",
        measured=True,
        recommendable=True,
        evidence=(
            "bench/results/sweep-1785847396.json",
            "bench/results/sweep-1785847651.json",
            "registry manifest 2026-09-21: 1.88 GiB total, file_type Q4_K_M, Llama 3.2 Community License + AUP layers",
        ),
    ),
    ModelTier(
        model="aikdna-forge:9b",
        quant="Q5_K_M",
        size_bytes=6_979_321_856,
        min_memory_bytes=COMFORT_MEMORY_BYTES,
        role="forge",
        measured=False,
        recommendable=False,
        evidence=(
            "AIKDNA-Forge-9B Apache-2.0 verified_gguf_modelfile contract (pending GGUF verification)",
        ),
    ),
)

_TIER_BY_MODEL = {row.model: row for row in TIERS}


def tier(model: str) -> Optional[ModelTier]:
    """The table row for ``model`` (None when it is not a local-tier model)."""
    bare = model.split(":", 1)[1] if model.startswith("ollama:") else model
    return _TIER_BY_MODEL.get(bare) or _TIER_BY_MODEL.get(model)

#: Where the free-space reading is taken. The model store lives on the same volume as the
#: state directory in every shape we ship; ``$COWORKER_STATE_DIR`` follows an isolated
#: instance, so an explicit state dir answers for its own volume.
def _state_root() -> Path:
    raw = os.environ.get("COWORKER_STATE_DIR")
    if raw:
        return Path(raw).expanduser()
    return Path.home()


def free_disk_bytes(path: Optional[Path] = None) -> int:
    """Free bytes on the volume that holds the model store."""
    target = Path(path) if path is not None else _state_root()
    try:
        return int(shutil.disk_usage(str(target)).free)
    except OSError:
        return int(shutil.disk_usage(str(target.parent if target.parent != target else target)).free)


# --------------------------------------------------------------------------- #
# hardware probe
# --------------------------------------------------------------------------- #

def _run(cmd: list[str], timeout: float = 10.0) -> tuple[int, str]:
    """Run a probe command; never raise. Returns (returncode, stdout+stderr)."""
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return out.returncode, (out.stdout or "") + (out.stderr or "")
    except Exception as exc:  # missing binary, timeout, permissions …
        return 127, f"{type(exc).__name__}: {exc}"


def _reading(value: Any, command: str, note: str = "") -> dict[str, Any]:
    """One raw reading plus the command a reviewer re-runs to get the same number."""
    return {"value": value, "command": command, "note": note}


def _parse_size(text: str) -> Optional[int]:
    """Parse an `nvidia-smi`-style size (``"8192 MiB"`` / ``"8 GiB"``) into bytes."""
    m = re.search(r"(\d+(?:\.\d+)?)\s*(MiB|GiB|MB|GB|bytes)", text, re.I)
    if not m:
        return None
    n = float(m.group(1))
    unit = m.group(2).lower()
    factor = {"mib": 1024**2, "gib": 1024**3, "mb": 10**6, "gb": 10**9, "bytes": 1}[unit]
    return int(n * factor)


def _probe_memory(readings: dict[str, dict[str, Any]]) -> tuple[Optional[int], Optional[int]]:
    """(total_bytes, available_bytes) — best effort, None when nothing answers."""
    total = available = None

    if sys.platform == "darwin":
        rc, out = _run(["sysctl", "-n", "hw.memsize"])
        if rc == 0 and out.strip().isdigit():
            total = int(out.strip())
        readings["mem_total"] = _reading(total, "sysctl -n hw.memsize")

        rc, out = _run(["vm_stat"])
        if rc == 0 and "page size of" in out:
            m = re.search(r"page size of (\d+) bytes", out)
            page = int(m.group(1)) if m else 4096
            counts = {}
            for line in out.splitlines():
                mm = re.match(r"\s*([A-Za-z ]+):\s+(\d+)\.", line)
                if mm:
                    counts[mm.group(1).strip().lower()] = int(mm.group(2))
            usable = sum(counts.get(k, 0) for k in ("pages free", "pages inactive", "pages speculative"))
            if usable:
                available = usable * page
        readings["mem_available"] = _reading(
            available,
            "vm_stat",
            "free + inactive + speculative pages × page size — the OS's own notion of room "
            "the app can still take",
        )
        return total, available

    # Linux: /proc/meminfo is the authority both for total and (MemAvailable) for room.
    try:
        text = Path("/proc/meminfo").read_text(encoding="utf-8")
        m = re.search(r"^MemTotal:\s+(\d+) kB", text, re.M)
        if m:
            total = int(m.group(1)) * 1024
        m = re.search(r"^MemAvailable:\s+(\d+) kB", text, re.M)
        if m:
            available = int(m.group(1)) * 1024
        readings["mem_total"] = _reading(total, "grep MemTotal /proc/meminfo")
        readings["mem_available"] = _reading(available, "grep MemAvailable /proc/meminfo")
    except OSError:
        readings["mem_total"] = _reading(None, "grep MemTotal /proc/meminfo", "unreadable")

    if total is None:
        try:
            total = int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
            readings["mem_total"] = _reading(total, "os.sysconf('SC_PHYS_PAGES')×SC_PAGE_SIZE")
        except (ValueError, OSError, AttributeError):
            pass
    return total, available


def _probe_gpu(readings: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """GPU shape: Apple unified memory, a discrete card's VRAM, or none (CPU only)."""
    if sys.platform == "darwin":
        rc, out = _run(["system_profiler", "SPDisplaysDataType"], timeout=25.0)
        if rc == 0 and out.strip():
            chip = re.search(r"Chipset Model:\s*(.+)", out)
            name = chip.group(1).strip() if chip else ""
            readings["gpu"] = _reading(
                name or None,
                "system_profiler SPDisplaysDataType",
                "Apple GPUs share the system memory, so there is no separate VRAM number",
            )
            if name:
                unified = bool(re.search(r"\bApple\b", name)) or platform.machine() == "arm64"
                return {
                    "kind": "apple_unified" if unified else "discrete",
                    "name": name,
                    "vram_total_bytes": None,  # unified: the RAM reading already covers it
                    "source": "system_profiler SPDisplaysDataType",
                }
        else:
            readings["gpu"] = _reading(None, "system_profiler SPDisplaysDataType", "no output")
        return {"kind": "none", "name": None, "vram_total_bytes": None, "source": "system_profiler"}

    rc, out = _run(
        ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"]
    )
    if rc == 0 and out.strip():
        first = out.strip().splitlines()[0]
        name, _, size_text = first.partition(",")
        readings["gpu"] = _reading(first.strip(), "nvidia-smi --query-gpu=name,memory.total")
        return {
            "kind": "discrete",
            "name": name.strip() or None,
            "vram_total_bytes": _parse_size(size_text),
            "source": "nvidia-smi",
        }
    readings["gpu"] = _reading(None, "nvidia-smi --query-gpu=name,memory.total", "not present")
    return {"kind": "none", "name": None, "vram_total_bytes": None, "source": "nvidia-smi"}


def probe_hardware(
    overrides: Optional[dict[str, Any]] = None,
    *,
    disk_path: Optional[Path] = None,
    runner: Optional[Callable[[list[str]], tuple[int, str]]] = None,
) -> dict[str, Any]:
    """This machine's readings, each with the command it came from.

    ``overrides`` is a **test-only** door: it replaces individual readings so a test can
    assert the verdicts at a boundary (16 GiB vs 8 GiB, 1 GB free vs 42 GiB free) without
    needing three physical machines. Production callers pass nothing — no environment
    variable, header or query parameter reaches this function, so a verdict cannot be
    nudged from outside the process.
    """
    readings: dict[str, dict[str, Any]] = {}

    mem_total, mem_available = _probe_memory(readings)
    gpu = _probe_gpu(readings)
    disk_free = free_disk_bytes(disk_path)
    readings["disk_free"] = _reading(
        disk_free,
        "df -k <volume>" if sys.platform != "win32" else "shutil.disk_usage(<volume>)",
        f"volume holding {disk_path if disk_path is not None else _state_root()}",
    )

    hw: dict[str, Any] = {
        "os": sys.platform,
        "arch": platform.machine(),
        "cpu": platform.processor() or None,
        "mem_total_bytes": mem_total,
        "mem_available_bytes": mem_available,
        "gpu": gpu,
        "disk_free_bytes": disk_free,
        "disk_path": str(disk_path if disk_path is not None else _state_root()),
        "readings": readings,
    }
    if overrides:
        for key, value in overrides.items():
            if key == "readings":
                continue
            hw[key] = value
        hw["overridden"] = sorted(overrides.keys())
    return hw


# --------------------------------------------------------------------------- #
# the judgment
# --------------------------------------------------------------------------- #

def _fmt_gb(value: Optional[int]) -> Optional[float]:
    return round(value / GIB, 1) if isinstance(value, int) else None


def disk_verdict(free_bytes: Optional[int], size_bytes: int) -> dict[str, Any]:
    """Can the model be installed **and** the machine left with room to work?

    One comparison, one name: free space must cover the model plus
    :data:`DISK_HEADROOM_BYTES`. This is deliberately not configurable at runtime.
    """
    need = int(size_bytes) + DISK_HEADROOM_BYTES
    if free_bytes is None:
        return {
            "ok": False,
            "code": "disk_unreadable",
            "need_bytes": need,
            "free_bytes": None,
            "detail": "could not read free disk space",
        }
    ok = free_bytes >= need
    return {
        "ok": ok,
        "code": "disk_ok" if ok else "disk_below_headroom",
        "need_bytes": need,
        "free_bytes": int(free_bytes),
        "detail": (
            f"needs {_fmt_gb(need)} GB (model {_fmt_gb(int(size_bytes))} GB + "
            f"{_fmt_gb(DISK_HEADROOM_BYTES)} GB headroom), found {_fmt_gb(int(free_bytes))} GB free"
        ),
    }


def effective_memory_bytes(hardware: dict[str, Any]) -> Optional[int]:
    """Effective memory budget available for local Ollama model weights + KV cache.

    Pure hardware arithmetic (no provider/permission imports):
    - Discrete GPU with readable VRAM: VRAM total bytes.
    - Apple unified memory: 70% of total unified RAM.
    - CPU-only / other: 55% of total system RAM.
    """
    gpu = hardware.get("gpu") if isinstance(hardware, dict) else None
    if isinstance(gpu, dict):
        kind = str(gpu.get("kind") or "")
        vram = gpu.get("vram_total_bytes")
        if kind == "discrete" and isinstance(vram, int) and vram > 0:
            return int(vram)
        mem = hardware.get("mem_total_bytes")
        if isinstance(mem, int) and mem > 0:
            if kind == "apple_unified":
                return int(mem * 0.70)
            return int(mem * 0.55)
        return None
    mem = hardware.get("mem_total_bytes") if isinstance(hardware, dict) else None
    if isinstance(mem, int) and mem > 0:
        return int(mem * 0.55)
    return None


def ollama_context_ceiling(
    hardware: Optional[dict[str, Any]] = None,
    *,
    model_size_bytes: int = 0,
) -> dict[str, Any]:
    """Hardware-tiered native Ollama context ceiling and output reserve.

    Unblocks 16K–32K context windows (including AIKDNA-Forge-9B's 16,384 num_ctx) on
    machines with sufficient memory while staying conservatively bounded on smaller hosts
    or when memory cannot be probed.
    """
    hw = hardware if hardware is not None else probe_hardware()
    gpu = hw.get("gpu") if isinstance(hw.get("gpu"), dict) else {}
    gpu_kind = str(gpu.get("kind") or "none")
    vram = gpu.get("vram_total_bytes") if isinstance(gpu.get("vram_total_bytes"), int) else None
    mem_total = hw.get("mem_total_bytes") if isinstance(hw.get("mem_total_bytes"), int) else None
    eff_mem = effective_memory_bytes(hw)

    if gpu_kind == "discrete" and vram is not None and vram > 0:
        if vram >= 24 * GIB:
            tier_name, max_ctx, out_res = "tier_32k", 32_768, 4_096
        elif vram >= 18 * GIB:
            tier_name, max_ctx, out_res = "tier_24k", 24_576, 3_072
        elif vram >= 12 * GIB:
            tier_name, max_ctx, out_res = "tier_16k", 16_384, 2_048
        elif vram >= 8 * GIB:
            tier_name, max_ctx, out_res = "tier_12k", 12_288, 1_024
        else:
            tier_name, max_ctx, out_res = "tier_8k", 8_192, 1_024
    elif mem_total is not None and mem_total > 0:
        if mem_total >= 32 * GIB:
            tier_name, max_ctx, out_res = "tier_32k", 32_768, 4_096
        elif mem_total >= 24 * GIB:
            tier_name, max_ctx, out_res = "tier_24k", 24_576, 3_072
        elif mem_total >= 16 * GIB:
            tier_name, max_ctx, out_res = "tier_16k", 16_384, 2_048
        elif mem_total >= 8 * GIB:
            tier_name, max_ctx, out_res = "tier_12k", 12_288, 1_024
        else:
            tier_name, max_ctx, out_res = "tier_8k", 8_192, 1_024
    else:
        tier_name, max_ctx, out_res = "tier_conservative", 12_288, 1_024

    if model_size_bytes > 0 and eff_mem is not None and eff_mem < int(model_size_bytes * 1.15):
        if max_ctx > 12_288:
            tier_name, max_ctx, out_res = "tier_12k_weight_capped", 12_288, 1_024

    return {
        "tier": tier_name,
        "max_num_ctx": max_ctx,
        "default_output_reserve": out_res,
        "effective_memory_bytes": eff_mem,
        "mem_total_bytes": mem_total,
    }


def memory_verdict(mem_total: Optional[int], tier_row: ModelTier) -> dict[str, Any]:
    """Does this machine's RAM cover the tier's floor?"""
    if mem_total is None:
        return {
            "ok": False,
            "code": "memory_unreadable",
            "need_bytes": MIN_LOCAL_MEMORY_BYTES,
            "total_bytes": None,
            "detail": "could not read installed memory",
        }
    ok = int(mem_total) >= max(MIN_LOCAL_MEMORY_BYTES, tier_row.min_memory_bytes)
    return {
        "ok": ok,
        "code": "memory_ok" if ok else "memory_below_floor",
        "need_bytes": int(tier_row.min_memory_bytes),
        "total_bytes": int(mem_total),
        "detail": (
            f"{tier_row.model} wants {_fmt_gb(tier_row.min_memory_bytes)} GB RAM, "
            f"this machine has {_fmt_gb(int(mem_total))} GB"
        ),
    }


#: The sentence the honest path always ends with. Kept here (not in the GUI) so the API
#: and the UI cannot drift into two different promises.
HONEST_NEXT_STEP = (
    "这台机器建议直接连接你选择的模型服务商：本地档跑不动就不装，"
    "不会硬塞一个跑不起来或把磁盘塞满的模型。"
)


def check_install(
    model: str,
    hardware: Optional[dict[str, Any]] = None,
    *,
    installed: bool = False,
) -> dict[str, Any]:
    """Full verdict for one model on one machine: fits / does not fit, with reasons."""
    hw = hardware if hardware is not None else probe_hardware()
    row = tier(model)
    if row is None:
        return {
            "ok": False,
            "code": "model_not_in_tiers",
            "model": model,
            "detail": f"{model} is not on the local-tier table",
            "next_step": HONEST_NEXT_STEP,
        }
    mem = memory_verdict(hw.get("mem_total_bytes"), row)
    disk = disk_verdict(hw.get("disk_free_bytes"), row.size_bytes)
    ok = bool(mem["ok"] and disk["ok"]) or installed
    return {
        "ok": ok,
        "code": "fits" if ok else ("memory_below_floor" if not mem["ok"] else "disk_below_headroom"),
        "model": row.model,
        "quant": row.quant,
        "measured": row.measured,
        "download_bytes": row.size_bytes,
        "expected_gb": _fmt_gb(row.size_bytes),
        "need_ram_gb": _fmt_gb(mem["need_bytes"]),
        "ram_gb": _fmt_gb(hw.get("mem_total_bytes")),
        "free_gb": _fmt_gb(hw.get("disk_free_bytes")),
        "ram_ok": mem["ok"],
        "disk_ok": disk["ok"],
        "detail": disk["detail"] if mem["ok"] else mem["detail"],
        "checks": {"memory": mem, "disk": disk},
        "next_step": None if ok else HONEST_NEXT_STEP,
        "already_installed": bool(installed),
    }


def recommend(hardware: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """The machine → tier recommendation, with the honest path when nothing fits.

    Order (measured models only): the larger measured model when RAM allows and the disk
    can take it, otherwise the smaller one, otherwise no local tier at all. Bigger rows in
    :data:`TIERS` carry ``measured=False`` and are **never** returned here — a model we
    have not measured is not something we will install on a user's machine on the strength
    of a guess (the negative-control probe asserts exactly that).
    """
    hw = hardware if hardware is not None else probe_hardware()
    # `measured` and `recommendable` are two different claims: a row we have measured can
    # still be held back from the offer, and a row we have *not* measured is never offered
    # (test_local_tier asserts both). Only the intersection may be installed on a guess-free
    # path, and the honest path below covers the machine that has nothing left.
    measured = [
        row
        for row in TIERS
        if row.measured and row.recommendable and row.role in ("default", "low-bandwidth")
    ]
    ordered = sorted(measured, key=lambda r: r.role != "default")

    considered: list[dict[str, Any]] = []
    for row in ordered:
        verdict = check_install(row.model, hw)
        considered.append(
            {
                "model": row.model,
                "quant": row.quant,
                "size_gb": _fmt_gb(row.size_bytes),
                "fits": verdict["ok"],
                "code": verdict["code"],
                "detail": verdict["detail"],
            }
        )
        if verdict["ok"]:
            return {
                "fits": True,
                "code": "fits",
                "model": row.model,
                "quant": row.quant,
                "role": row.role,
                "download_bytes": row.size_bytes,
                "expected_gb": _fmt_gb(row.size_bytes),
                "disk_needed_gb": _fmt_gb(row.size_bytes + DISK_HEADROOM_BYTES),
                "ram_gb": _fmt_gb(hw.get("mem_total_bytes")),
                "free_gb": _fmt_gb(hw.get("disk_free_bytes")),
                "gpu": hw.get("gpu", {}),
                "measured": True,
                "reason": (
                    f"{hw.get('mem_total_bytes', 0) // GIB} GB RAM and "
                    f"{_fmt_gb(hw.get('disk_free_bytes'))} GB free disk take "
                    f"{row.model} ({row.quant}, {_fmt_gb(row.size_bytes)} GB)"
                ),
                "considered": considered,
                "next_step": None,
                "honest_path": None,
            }

    # Nothing fits — say so, name why, and point at the route that does work.
    mem = hw.get("mem_total_bytes")
    too_little_ram = isinstance(mem, int) and mem < MIN_LOCAL_MEMORY_BYTES
    smallest = min(measured, key=lambda r: r.size_bytes) if measured else None
    # The numbers a localized sentence needs, so the GUI does not have to parse English prose
    # to say "needs 5.9 GB, has 0.9 GB" in the user's language (the `detail` below stays as
    # the technical line a reviewer reads).
    need_bytes = (smallest.size_bytes if smallest else 0) + DISK_HEADROOM_BYTES
    return {
        "fits": False,
        "model": None,
        "quant": None,
        "expected_gb": None,
        "ram_gb": _fmt_gb(mem),
        "free_gb": _fmt_gb(hw.get("disk_free_bytes")),
        "gpu": hw.get("gpu", {}),
        "code": "ram_below_local_floor" if too_little_ram else "disk_below_headroom",
        "need_gb": _fmt_gb(need_bytes),
        "need_ram_gb": _fmt_gb(MIN_LOCAL_MEMORY_BYTES),
        "detail": (
            f"local tier needs at least {_fmt_gb(MIN_LOCAL_MEMORY_BYTES)} GB RAM"
            f" (this machine: {_fmt_gb(mem) if mem else 'unknown'} GB)"
            if too_little_ram
            else (
                f"installing {smallest.model if smallest else 'a local model'} needs "
                f"{_fmt_gb((smallest.size_bytes if smallest else 0))} GB + "
                f"{_fmt_gb(DISK_HEADROOM_BYTES)} GB headroom; "
                f"only {_fmt_gb(hw.get('disk_free_bytes'))} GB is free"
            )
        ),
        "considered": considered,
        "next_step": HONEST_NEXT_STEP,
        "honest_path": "cloud_provider",
    }


def summary_for_ui(hardware: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """One payload for the setup screen: readings a human can check + the verdict."""
    hw = hardware if hardware is not None else probe_hardware()
    rows = [
        {
            "model": row.model,
            "quant": row.quant,
            "size_gb": _fmt_gb(row.size_bytes),
            "min_memory_gb": _fmt_gb(row.min_memory_bytes),
            "measured": row.measured,
            "recommendable": row.recommendable,
            "role": row.role,
            "evidence": list(row.evidence),
        }
        for row in TIERS
        if row.role in ("default", "low-bandwidth")
    ]
    forge_rows = [
        {
            "model": row.model,
            "quant": row.quant,
            "size_gb": _fmt_gb(row.size_bytes),
            "min_memory_gb": _fmt_gb(row.min_memory_bytes),
            "measured": row.measured,
            "recommendable": row.recommendable,
            "role": row.role,
            "evidence": list(row.evidence),
            "fit": check_install(row.model, hw),
            "context_ceiling": ollama_context_ceiling(hw, model_size_bytes=row.size_bytes),
        }
        for row in TIERS
        if row.role == "forge"
    ]
    return {
        "hardware": {
            "os": hw.get("os"),
            "arch": hw.get("arch"),
            "mem_total_gb": _fmt_gb(hw.get("mem_total_bytes")),
            "mem_available_gb": _fmt_gb(hw.get("mem_available_bytes")),
            "gpu": hw.get("gpu"),
            "disk_free_gb": _fmt_gb(hw.get("disk_free_bytes")),
            "disk_path": hw.get("disk_path"),
            "readings": hw.get("readings", {}),
        },
        "tiers": rows,
        "forge_tier": forge_rows,
        "context_ceiling": ollama_context_ceiling(hw),
        "recommendation": recommend(hw),
        "floors": {
            "min_memory_gb": _fmt_gb(MIN_LOCAL_MEMORY_BYTES),
            "comfort_memory_gb": _fmt_gb(COMFORT_MEMORY_BYTES),
            "disk_headroom_gb": _fmt_gb(DISK_HEADROOM_BYTES),
        },
    }

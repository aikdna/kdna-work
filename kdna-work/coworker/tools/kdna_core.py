"""KDNA integration backend — Python Core first, CLI fallback.

Strategy (2026-08):
  The official KDNA Python Core (``kdna.core``, v0.6.0) provides in-process
  container parsing, validation, LoadPlan, Runtime Capsule projection, and
  deterministic pack — with zero Node/JS dependency.

  This module exposes a unified interface used by both the agent tools and the
  REST endpoints:

    * ``core_available()``       — whether kdna.core is importable
    * ``inspect(path)``          — container layout / manifest summary
    * ``validate(path, runtime)``— five-gate validation
    * ``plan_load(path)``        — LoadPlan decision tree
    * ``load(path, profile)``    — Runtime Capsule projection
    * ``pack(source, out)``      — deterministic container pack

  For operations the Python Core does not cover (unpack, studio create/export),
  callers still use the CLI subprocess path in ``kdna.py``.

  Every function returns a normalised dict::

      {"ok": bool, "engine": "python-core" | "cli", ...payload}

  On Python Core failure (import error, unsupported feature, unexpected schema)
  the function transparently falls back to the CLI subprocess so the agent and
  GUI never see a hard failure from a single backend.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import shutil
import subprocess
import traceback
import zipfile
import zlib
from pathlib import Path
from typing import Any, Optional

from . import kdna_legacy_container as _legacy
from . import kdna_native as _native

# --------------------------------------------------------------------------- #
# Container backend availability
# --------------------------------------------------------------------------- #

_CORE_AVAILABLE: bool = True
_CORE_IMPORT_ERROR: str = ""

read_layout_file = _legacy.read_layout_file
validate_file = _legacy.validate_file
plan_load_file = _legacy.plan_load_file
load_file = _legacy.load_file
core_pack = _legacy.pack


def core_available() -> bool:
    """Whether legacy 0.1.0 container helpers are available alongside native CLI."""
    return _CORE_AVAILABLE


def _core_version() -> Optional[str]:
    """Pinned KDNA Core version served by the native runtime."""
    return _native.CORE_VERSION


def core_status() -> dict[str, Any]:
    """Diagnostic info about the Python Core and pinned native CLI backends.

    Includes the detected package version plus the minimum this integration
    was verified against (see e2e-workspace/verify_toolchain.py), so callers
    can surface drift instead of discovering it as a decode failure.
    """
    return {
        "available": _CORE_AVAILABLE,
        "import_error": _CORE_IMPORT_ERROR or None,
        "version": _core_version() if _CORE_AVAILABLE else None,
        "min_supported_version": "0.6.0",
        "native": _native.status(),
    }


# --------------------------------------------------------------------------- #
# Pinned native CLI routing & legacy helper compatibility
# --------------------------------------------------------------------------- #

_KDNA_CLI_PKG = "@aikdna/kdna-cli"
_MAX_OUTPUT = 12_000
_DEFAULT_TIMEOUT = 60
_MAX_MANIFEST_BYTES = 4 * 1024 * 1024
_WHOLE_ASSET_DEFAULT_BUDGET = 4_000_000


def _resolve_native_cli() -> dict[str, Any]:
    """Resolve the pinned native KDNA CLI binding (never PATH ``kdna`` or ``npx``)."""
    return _native.resolve_cli()


def _resolve_cmd(binary: str, npx_pkg: str) -> list[str]:
    """Legacy helper retained for unit-test compatibility (``tests/test_kdna_tools.py``).

    For ``kdna``, resolves exclusively through the pinned ``kdna_native.resolve_cli()``
    adapter (raises ``KdnaNativeError`` when unavailable) — NEVER returns a global
    PATH ``kdna`` binary or ``npx --yes @aikdna/kdna-cli``.
    """
    if isinstance(binary, str) and Path(binary).name.lower() in ("kdna", "kdna.exe"):
        binding = _native.resolve_cli()
        return [binding["node"], binding["js"]]
    if shutil.which(binary):
        return [binary]
    for candidate in (
        Path("/opt/homebrew/bin") / binary,
        Path("/usr/local/bin") / binary,
        Path.home() / ".local" / "bin" / binary,
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return [str(candidate)]
    return ["npx", "--yes", npx_pkg]


def _run_cli(argv: list[str], cwd: Optional[str] = None, timeout: int = _DEFAULT_TIMEOUT) -> dict[str, Any]:
    """Run a CLI command, returning a structured result dict. Never raises."""
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, cwd=cwd, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "engine": "cli", "error": f"command timed out after {timeout}s"}
    except FileNotFoundError as exc:
        return {
            "ok": False,
            "engine": "cli",
            "error": f"KDNA CLI not found ({exc}). Install: npm install -g {_KDNA_CLI_PKG}",
        }

    stdout = (proc.stdout or "")[:_MAX_OUTPUT]
    stderr = (proc.stderr or "")[:_MAX_OUTPUT]
    result: dict[str, Any] = {
        "ok": proc.returncode == 0,
        "engine": "cli",
        "exit_code": proc.returncode,
        "stdout": stdout,
        "stderr": stderr.strip(),
    }
    stripped = stdout.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            result["json"] = json.loads(stripped)
        except json.JSONDecodeError:
            pass
    return result


# --------------------------------------------------------------------------- #
# Unified operations
# --------------------------------------------------------------------------- #

def _to_json_safe(obj: Any) -> Any:
    """Recursively convert Python-Core dataclasses / bytes into JSON-safe values.

    The KDNA Python Core returns rich dataclasses (e.g. ``Layout`` holding
    ``ZipEntry(name, method, data=bytes)``). FastAPI cannot serialize those,
    so before returning to the GUI we flatten dataclasses to dicts and replace
    raw ``bytes`` with their length (the payload bytes are never needed by the
    UI — only sizes/metadata are).
    """
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: _to_json_safe(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, bytes):
        return {"__bytes__": True, "size": len(obj)}
    if isinstance(obj, dict):
        return {k: _to_json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_json_safe(v) for v in obj]
    return obj


def _version_tuple(text: Any) -> Optional[tuple[int, int]]:
    if not isinstance(text, str):
        return None
    parts = text.strip().split(".")
    if len(parts) < 2:
        return None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


def _read_outer_manifest(abs_path: str) -> tuple[dict[str, Any], bool]:
    """Read public ``kdna.json`` and report whether this container is native 0.6+.

    Never reads payload bodies and never raises on missing/malformed files.
    """
    try:
        with zipfile.ZipFile(abs_path) as container:
            names = container.namelist()
            has_payload = "payload.kdnab" in names
            has_sections = any(name.startswith("sections/") for name in names)
            manifest: dict[str, Any] = {}
            if "kdna.json" in names:
                info = container.getinfo("kdna.json")
                if info.file_size <= _MAX_MANIFEST_BYTES:
                    with container.open(info) as handle:
                        raw = handle.read(_MAX_MANIFEST_BYTES + 1)
                    if len(raw) <= _MAX_MANIFEST_BYTES:
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict):
                            manifest = parsed
            ver = _version_tuple(manifest.get("format_version"))
            is_native = bool((ver is not None and ver >= (0, 6)) or (has_sections and not has_payload))
            return manifest, is_native
    except (
        OSError, KeyError, ValueError, EOFError, RuntimeError,
        NotImplementedError, zipfile.BadZipFile, zlib.error,
    ):
        return {}, False


def _versions_label(versions: Any) -> str:
    if not isinstance(versions, dict):
        return f"pinned CLI {_native.CLI_VERSION}"
    cli_v = versions.get("cli_version") or "?"
    core_v = versions.get("core_version") or "?"
    read_v = versions.get("read_version") or "?"
    return f"CLI {cli_v} / Core {core_v} / Read {read_v}"


def _extract_native_digest(digests_or_attested: Any) -> Optional[str]:
    if not isinstance(digests_or_attested, dict):
        return None
    entry_a = digests_or_attested.get("A")
    if isinstance(entry_a, str) and entry_a:
        return entry_a
    if isinstance(entry_a, dict):
        observed = entry_a.get("observed")
        if isinstance(observed, str) and observed:
            return observed
    return None


def _attested_container_sha256(read: dict[str, Any]) -> Optional[str]:
    digests = read.get("attested") or (read.get("envelope") or {}).get("digests")
    digest = _extract_native_digest(digests)
    if digest and re.fullmatch(r"sha256:[0-9a-f]{64}", digest.lower()):
        return digest[7:].lower()
    return None


def _human_native_error(operation: str, native_res: dict[str, Any]) -> str:
    code = str(
        native_res.get("error")
        or native_res.get("code")
        or (native_res.get("raw") or {}).get("code")
        or (native_res.get("payload") or {}).get("code")
        or "KDNA_NATIVE_FAILED"
    )
    versions = native_res.get("versions")
    ver_note = _versions_label(versions)
    if code == "KDNA_CLI_UNAVAILABLE":
        return (
            f"未找到受控的原生 KDNA 读取组件（要求 {_native.CLI_PACKAGE}@{_native.CLI_VERSION}，"
            f"请配置 {_native.ENV_CLI_JS} 或安装应用内置 kdna-native；已禁止回落全局旧版 PATH kdna）"
        )
    if code == "KDNA_CLI_VERSION_MISMATCH":
        detail = native_res.get("detail") or {}
        found = detail.get("found")
        expected = detail.get("expected") or _native.CLI_VERSION
        pkg = detail.get("package") or _native.CLI_PACKAGE
        return (
            f"原生 KDNA 读取组件版本不匹配（{pkg} 检测到 {found!r}，要求 {expected}；"
            "已拒绝执行且不会静默回落全局 PATH kdna）"
        )
    if code == "KDNA_NODE_UNAVAILABLE":
        return f"未找到可用的 Node.js 运行时（{_native.ENV_NODE} 或内置 Node >=22），无法运行原生 KDNA 读取组件"
    if code == "KDNA_PASSWORD_REQUIRED":
        return f"该资产已启用密码保护（{ver_note}），需要通过单次任务解锁授权后才能读取正文"
    if code == "KDNA_ASSET_INPUT_INVALID":
        return f"资产文件不存在或无法按 KDNA 容器读取（{operation}，{ver_note}）"
    raw_msg = (
        native_res.get("message")
        or native_res.get("reason")
        or (native_res.get("raw") or {}).get("reason")
        or (native_res.get("stderr") or "").strip()
    )
    if raw_msg:
        return f"原生 KDNA {operation} 失败（{code}，{ver_note}）：{raw_msg}"
    return f"原生 KDNA {operation} 失败（{code}，{ver_note}）"


def _native_failure(
    operation: str,
    native_res: dict[str, Any],
    *,
    core_error: Optional[str] = None,
    extra: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    code = str(
        native_res.get("error")
        or native_res.get("code")
        or (native_res.get("raw") or {}).get("code")
        or (native_res.get("payload") or {}).get("code")
        or f"KDNA_NATIVE_{operation.upper()}_FAILED"
    )
    out: dict[str, Any] = {
        "ok": False,
        "engine": "kdna-native",
        "error": code,
        "message": _human_native_error(operation, native_res),
        "versions": native_res.get("versions"),
        "detail": native_res,
    }
    if core_error:
        out["core_fallback_reason"] = core_error
    if extra:
        out.update(extra)
    return out


def _inspect_native(
    abs_path: str,
    *,
    workspace: Optional[str] = None,
    manifest: Optional[dict[str, Any]] = None,
    core_error: Optional[str] = None,
) -> dict[str, Any]:
    native = _native.inspect(abs_path, workspace=workspace)
    if native.get("ok") is not True:
        return _native_failure("inspect", native, core_error=core_error)

    outer = dict(manifest or {})
    if not outer:
        outer, _ = _read_outer_manifest(abs_path)
    asset = native.get("asset") if isinstance(native.get("asset"), dict) else {}
    if asset.get("asset_id") and not outer.get("asset_id"):
        outer["asset_id"] = asset["asset_id"]
    if asset.get("asset_version") and not outer.get("version"):
        outer["version"] = asset["asset_version"]
    if asset.get("judgment_version") and not outer.get("judgment_version"):
        outer["judgment_version"] = asset["judgment_version"]
    digests = native.get("digests") if isinstance(native.get("digests"), dict) else {}
    digest_a = _extract_native_digest(digests)
    raw = native.get("raw") if isinstance(native.get("raw"), dict) else {}
    out: dict[str, Any] = {
        "ok": True,
        "engine": "kdna-native",
        "versions": native.get("versions"),
        "layout": {
            "manifest": outer,
            "asset": asset,
            "tuple": native.get("tuple"),
            "digests": digests,
            "digest": digest_a,
            "judgment_count": native.get("judgment_count"),
            "runtime_entry_names": raw.get("runtime_entry_names"),
        },
        "inspect": native,
        "json": raw,
    }
    if core_error:
        out["core_fallback_reason"] = core_error
    return out


def _validate_native(
    abs_path: str,
    *,
    runtime: bool = False,
    workspace: Optional[str] = None,
    core_error: Optional[str] = None,
) -> dict[str, Any]:
    native = _native.validate(abs_path, system=runtime, workspace=workspace)
    if native.get("ok") is not True:
        validation_summary: Optional[dict[str, Any]] = None
        if native.get("kind") == "validate":
            validation_summary = {
                "overall_valid": False,
                "format_valid": bool(native.get("format_valid", False)),
                "status": native.get("status"),
                "code": native.get("code"),
                "diagnostics": native.get("diagnostics") or [],
                "problems": native.get("diagnostics") or [],
            }
        return _native_failure(
            "validate",
            native,
            core_error=core_error,
            extra={"validation": validation_summary} if validation_summary is not None else None,
        )

    validation: dict[str, Any] = {
        "overall_valid": True,
        "format_valid": bool(native.get("format_valid", True)),
        "status": native.get("status"),
        "states": native.get("states"),
        "diagnostics": native.get("diagnostics") or [],
        "problems": [],
    }
    if native.get("system") is not None:
        validation["system"] = native["system"]
    out: dict[str, Any] = {
        "ok": True,
        "engine": "kdna-native",
        "versions": native.get("versions"),
        "validation": validation,
        "json": native.get("raw"),
    }
    if core_error:
        out["core_fallback_reason"] = core_error
    return out


def _plan_load_native(
    abs_path: str,
    *,
    workspace: Optional[str] = None,
    password: Optional[str] = None,
    manifest: Optional[dict[str, Any]] = None,
    core_error: Optional[str] = None,
) -> dict[str, Any]:
    """Synthesize a LoadPlan via pinned ``kdna_native.inspect`` + non-disclosing catalog probe."""
    inspected = _native.inspect(abs_path, workspace=workspace)
    inspect_code = str(
        inspected.get("error")
        or inspected.get("code")
        or (inspected.get("raw") or {}).get("code")
        or ""
    )
    outer = dict(manifest or {})
    if not outer:
        outer, _ = _read_outer_manifest(abs_path)

    if inspected.get("ok") is not True:
        if inspect_code == "KDNA_PASSWORD_REQUIRED":
            unenc = inspected.get("unencrypted_manifest") or {}
            asset_info = {
                "asset_id": unenc.get("asset_id") or outer.get("asset_id"),
                "version": unenc.get("version") or outer.get("version"),
                "title": unenc.get("title") or outer.get("title"),
            }
            plan = {
                "format_version": outer.get("format_version") or "0.6.0",
                "asset": asset_info,
                "access": "protected",
                "state": "needs_password",
                "can_load_now": False,
                "required_action": "unlock_per_task",
                "issues": [
                    {
                        "code": "KDNA_PASSWORD_REQUIRED",
                        "message": _human_native_error("plan_load", inspected),
                    }
                ],
                "versions": inspected.get("versions"),
            }
            out: dict[str, Any] = {
                "ok": True,
                "engine": "kdna-native",
                "versions": inspected.get("versions"),
                "plan": plan,
            }
            if core_error:
                out["core_fallback_reason"] = core_error
            return out
        return _native_failure("plan_load", inspected, core_error=core_error)

    # Probe read admission without ``--allow-read`` so planning never discloses bodies.
    catalog_probe = _native.read(
        abs_path,
        mode="catalog",
        budget=1_000_000,
        view="raw",
        allow_read=False,
        workspace=workspace,
    )
    probe_code = str(
        catalog_probe.get("error")
        or (catalog_probe.get("payload") or {}).get("code")
        or ""
    )
    probe_ok_for_plan = (
        catalog_probe.get("ok") is True
        or probe_code == "KDNA_READ_PERMISSION_REQUIRED"
    )
    if not probe_ok_for_plan:
        if probe_code == "KDNA_PASSWORD_REQUIRED":
            plan = {
                "format_version": outer.get("format_version") or "0.6.0",
                "asset": inspected.get("asset") or {},
                "access": "protected",
                "state": "needs_password",
                "can_load_now": False,
                "required_action": "unlock_per_task",
                "issues": [
                    {
                        "code": "KDNA_PASSWORD_REQUIRED",
                        "message": _human_native_error("plan_load", catalog_probe),
                    }
                ],
                "versions": catalog_probe.get("versions") or inspected.get("versions"),
            }
            return {
                "ok": True,
                "engine": "kdna-native",
                "versions": catalog_probe.get("versions") or inspected.get("versions"),
                "plan": plan,
            }
        return _native_failure("plan_load", catalog_probe, core_error=core_error)

    asset = dict(inspected.get("asset") or {})
    if outer.get("title") and not asset.get("title"):
        asset["title"] = outer["title"]
    if outer.get("summary") and not asset.get("summary"):
        asset["summary"] = outer["summary"]
    if asset.get("asset_version") and not asset.get("version"):
        asset["version"] = asset["asset_version"]
    digests = inspected.get("digests") if isinstance(inspected.get("digests"), dict) else {}
    digest_a = _extract_native_digest(digests)

    plan = {
        "format_version": (inspected.get("tuple") or {}).get("container")
        or outer.get("format_version")
        or "0.6.0",
        "asset": asset,
        "access": outer.get("access") or "public",
        "state": "ready",
        "can_load_now": True,
        "required_action": "load",
        "requires_read_consent": probe_code == "KDNA_READ_PERMISSION_REQUIRED",
        "judgment_count": inspected.get("judgment_count"),
        "digest": digest_a,
        "digests": digests,
        "tuple": inspected.get("tuple"),
        "read_gate": {
            "status": catalog_probe.get("status"),
            "code": probe_code or None,
            "action_authorized": bool(catalog_probe.get("ok")),
        },
        "versions": inspected.get("versions"),
        "issues": [],
    }
    if isinstance(catalog_probe.get("catalog"), list):
        plan["catalog"] = catalog_probe["catalog"]
    out = {
        "ok": True,
        "engine": "kdna-native",
        "versions": inspected.get("versions"),
        "plan": plan,
    }
    if core_error:
        out["core_fallback_reason"] = core_error
    return out


def _read_required_budget(read_result: dict[str, Any]) -> Optional[int]:
    """Parse ``budget.required_bytes`` when native read reports ``READ_BUDGET_INSUFFICIENT``."""
    codes = read_result.get("diagnostic_codes") or []
    if "READ_BUDGET_INSUFFICIENT" not in codes:
        return None
    budget = read_result.get("budget")
    if not isinstance(budget, dict):
        return None
    raw = budget.get("required_bytes")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        value = int(raw.strip())
        return value if value > 0 else None
    return None


def _project_native_capsule(
    profile: str,
    whole_read: dict[str, Any],
    detail_read: Optional[dict[str, Any]],
    manifest: dict[str, Any],
) -> dict[str, Any]:
    """Project a pinned native CLI read into the Runtime Capsule shape consumed by activation/injection."""
    whole_content = (
        whole_read.get("content")
        if isinstance(whole_read.get("content"), dict)
        else (whole_read.get("envelope") or {}).get("content") or {}
    )
    detail_content = (
        detail_read.get("content")
        if isinstance(detail_read, dict) and isinstance(detail_read.get("content"), dict)
        else (
            ((detail_read or {}).get("envelope") or {}).get("content")
            if isinstance(detail_read, dict)
            else None
        )
        or {}
    )

    decl_val: dict[str, Any] = {}
    declarations = whole_content.get("declarations") or detail_content.get("declarations") or []
    if isinstance(declarations, list):
        for decl in declarations:
            if isinstance(decl, dict) and isinstance(decl.get("value"), dict):
                decl_val = decl["value"]
                break

    fp_asset = whole_read.get("asset") if isinstance(whole_read.get("asset"), dict) else {}
    asset_id = (
        fp_asset.get("asset_id")
        or decl_val.get("asset_id")
        or manifest.get("asset_id")
    )
    asset_version = (
        fp_asset.get("asset_version")
        or decl_val.get("version")
        or manifest.get("version")
    )
    judgment_version = (
        fp_asset.get("judgment_version")
        or decl_val.get("judgment_version")
        or manifest.get("judgment_version")
        or asset_version
    )
    title = decl_val.get("title") or manifest.get("title")
    summary = decl_val.get("summary") or manifest.get("summary")

    digests = (
        whole_read.get("attested")
        or ((whole_read.get("envelope") or {}).get("digests") if isinstance(whole_read.get("envelope"), dict) else None)
        or ((detail_read or {}).get("attested") if isinstance(detail_read, dict) else None)
        or {}
    )
    digest_a = _extract_native_digest(digests)

    raw_catalog = whole_content.get("catalog") or detail_content.get("catalog") or []
    catalog: list[dict[str, Any]] = []
    if isinstance(raw_catalog, list):
        for row in raw_catalog:
            if isinstance(row, dict) and row.get("judgment_id"):
                catalog.append(
                    {
                        "judgment_id": str(row["judgment_id"]),
                        "focus": str(row.get("focus") or ""),
                    }
                )

    whole_closure = whole_content.get("closure") if isinstance(whole_content.get("closure"), list) else []
    detail_closure = detail_content.get("closure") if isinstance(detail_content.get("closure"), list) else []

    # Collect asset-level boundaries and misuse warnings from the whole_asset closure.
    boundaries: list[str] = []
    seen_boundaries: set[str] = set()
    misuse: list[str] = []
    seen_misuse: set[str] = set()
    for node in whole_closure:
        if not isinstance(node, dict):
            continue
        role = node.get("role")
        val = node.get("value") if isinstance(node.get("value"), dict) else {}
        stmt = val.get("statement")
        if not isinstance(stmt, str) or not stmt.strip():
            continue
        text = stmt.strip()
        if role == "boundary" and text not in seen_boundaries:
            seen_boundaries.add(text)
            boundaries.append(text)
        elif role == "misuse" and text not in seen_misuse:
            seen_misuse.add(text)
            misuse.append(text)

    # Collect judgment nodes from detail_read (or whole_read if inline).
    source_nodes = detail_closure if detail_closure else whole_closure
    judgments_by_id: dict[str, dict[str, Any]] = {}
    judgment_order: list[str] = []
    for node in source_nodes:
        if not isinstance(node, dict) or node.get("role") != "judgment":
            continue
        val = node.get("value") if isinstance(node.get("value"), dict) else {}
        jid = (
            val.get("id")
            or (node.get("target") or {}).get("id")
            or node.get("owner_judgment_id")
            or node.get("id")
        )
        if not isinstance(jid, str) or not jid:
            continue
        core_expr = val.get("core_expression") if isinstance(val.get("core_expression"), dict) else {}
        stmt = core_expr.get("statement") or val.get("statement") or ""
        scope_raw = val.get("scope")
        scope_text = (
            scope_raw.get("statement")
            if isinstance(scope_raw, dict)
            else (scope_raw if isinstance(scope_raw, str) else "")
        )
        entry: dict[str, Any] = {
            "id": jid,
            "focus": str(val.get("focus") or ""),
            "statement": str(stmt or ""),
        }
        if scope_text:
            entry["scope"] = str(scope_text)
        # Preserve per-judgment boundaries, conditional exceptions, and misuse warnings.
        j_bounds_raw = val.get("boundaries")
        if isinstance(j_bounds_raw, dict) and isinstance(j_bounds_raw.get("value"), list):
            j_bounds = [
                str(b.get("statement") or b.get("text") or "").strip()
                if isinstance(b, dict)
                else str(b).strip()
                for b in j_bounds_raw["value"]
            ]
            j_bounds = [b for b in j_bounds if b]
            if j_bounds:
                entry["boundaries"] = j_bounds
        j_exc_raw = val.get("exceptions")
        if isinstance(j_exc_raw, dict) and isinstance(j_exc_raw.get("value"), list) and j_exc_raw["value"]:
            entry["exceptions"] = j_exc_raw["value"]
        j_mis_raw = val.get("misuse")
        if isinstance(j_mis_raw, dict) and isinstance(j_mis_raw.get("value"), list):
            j_mis = [
                str(m.get("statement") or m.get("text") or "").strip()
                if isinstance(m, dict)
                else str(m).strip()
                for m in j_mis_raw["value"]
            ]
            j_mis = [m for m in j_mis if m]
            if j_mis:
                entry["misuse"] = j_mis
        if val.get("form"):
            entry["form"] = str(val["form"])
        if val.get("answer_kind"):
            entry["answer_kind"] = str(val["answer_kind"])
        judgments_by_id[jid] = entry
        judgment_order.append(jid)

    bodies_loaded = bool(judgments_by_id)
    judgments: list[dict[str, Any]] = []
    if judgments_by_id:
        seen_ids: set[str] = set()
        for row in catalog:
            jid = row["judgment_id"]
            if jid in judgments_by_id and jid not in seen_ids:
                judgments.append(judgments_by_id[jid])
                seen_ids.add(jid)
        for jid in judgment_order:
            if jid not in seen_ids:
                judgments.append(judgments_by_id[jid])
                seen_ids.add(jid)
    elif catalog:
        # Fallback when running against a CLI that only allows whole_asset without multi-selection
        # (e.g. 0.43.2): keep catalog coordinates/focus so injection still knows the asset's topics.
        judgments = [
            {"id": row["judgment_id"], "focus": row["focus"], "statement": ""}
            for row in catalog
        ]

    context: dict[str, Any] = {
        "judgments": judgments,
        "boundaries": boundaries,
    }
    if title:
        context["title"] = str(title)
    if summary:
        context["summary"] = str(summary)
    if misuse:
        context["misuse"] = misuse
    if catalog:
        context["catalog"] = catalog

    file_sha256 = _attested_container_sha256(whole_read)
    if detail_read is not None and _attested_container_sha256(detail_read) != file_sha256:
        file_sha256 = None
    return {
        "type": "kdna.runtime-capsule",
        "format_version": manifest.get("format_version") or "0.6.0",
        "profile": profile,
        "asset": {
            "asset_id": asset_id,
            "asset_version": asset_version,
            "version": asset_version,
            "judgment_version": judgment_version,
            "title": title,
            "summary": summary,
        },
        "digest": digest_a,
        **({"file_sha256": file_sha256} if file_sha256 else {}),
        "digests": digests,
        "context": context,
        "native_read": {
            "view_contract": whole_read.get("view_contract"),
            "view": whole_read.get("view"),
            "status": whole_read.get("status"),
            "snapshot_id": whole_read.get("snapshot_id"),
            "judgment_count": len(judgments) or len(catalog),
            "bodies_loaded": bodies_loaded,
            "versions": whole_read.get("versions"),
        },
    }


def _load_native(
    abs_path: str,
    *,
    profile: str = "compact",
    workspace: Optional[str] = None,
    password: Optional[str] = None,
    manifest: Optional[dict[str, Any]] = None,
    core_error: Optional[str] = None,
) -> dict[str, Any]:
    """Load/project a 0.6+ container via pinned ``kdna_native.read(mode="whole_asset", view="body")``."""
    outer = dict(manifest or {})
    if not outer:
        outer, _ = _read_outer_manifest(abs_path)

    whole = _native.read(
        abs_path,
        mode="whole_asset",
        budget=_WHOLE_ASSET_DEFAULT_BUDGET,
        view="body",
        allow_read=True,
        passphrase=password,
        workspace=workspace,
    )
    if whole.get("ok") is not True:
        needed = _read_required_budget(whole)
        if needed is not None and needed < _native.MAX_JSON_BYTES:
            retry_budget = min(_native.MAX_JSON_BYTES, needed + 65_536)
            whole = _native.read(
                abs_path,
                mode="whole_asset",
                budget=retry_budget,
                view="body",
                allow_read=True,
                passphrase=password,
                workspace=workspace,
            )
    if whole.get("ok") is not True:
        return _native_failure("load", whole, core_error=core_error)

    # In 0.46.0, whole_asset returns asset closure + full catalog while deferring per-judgment
    # bodies behind handles. When multi-selection exact_selection is supported, hydrate the
    # catalog judgments so workspace activation carries real judgment statements as well.
    detail: Optional[dict[str, Any]] = None
    whole_content = (
        whole.get("content")
        if isinstance(whole.get("content"), dict)
        else (whole.get("envelope") or {}).get("content") or {}
    )
    whole_closure = whole_content.get("closure") if isinstance(whole_content.get("closure"), list) else []
    has_inline_judgments = any(
        isinstance(node, dict) and node.get("role") == "judgment" for node in whole_closure
    )
    catalog_rows = whole_content.get("catalog") if isinstance(whole_content.get("catalog"), list) else []
    catalog_ids = [
        str(row["judgment_id"])
        for row in catalog_rows
        if isinstance(row, dict) and isinstance(row.get("judgment_id"), str) and row["judgment_id"]
    ]
    if not has_inline_judgments and catalog_ids:
        try:
            binding = _resolve_native_cli()
        except _native.KdnaNativeError:
            binding = None
        fp_asset = whole.get("asset") if isinstance(whole.get("asset"), dict) else {}
        asset_id = fp_asset.get("asset_id") or outer.get("asset_id")
        asset_version = fp_asset.get("asset_version") or outer.get("version")
        if (
            binding is not None
            and binding.get("max_judgment_ids") is None
            and isinstance(asset_id, str)
            and asset_id
            and isinstance(asset_version, str)
            and asset_version
        ):
            selection = {
                "asset_id": asset_id,
                "asset_version": asset_version,
                "judgment_ids": catalog_ids,
            }
            candidate = _native.read(
                abs_path,
                mode="exact_selection",
                budget=_native.MAX_JSON_BYTES,
                selection=selection,
                view="body",
                allow_read=True,
                passphrase=password,
                workspace=workspace,
            )
            if candidate.get("ok") is True:
                detail = candidate

    capsule = _project_native_capsule(profile, whole, detail, outer)
    out: dict[str, Any] = {
        "ok": True,
        "engine": "kdna-native",
        "versions": whole.get("versions"),
        "capsule": capsule,
    }
    if core_error:
        out["core_fallback_reason"] = core_error
    return out


def inspect(path: str, workspace: Optional[str] = None) -> dict[str, Any]:
    """Inspect a .kdna container: layout, manifest identity, entry inventory.

    Legacy 0.1/0.5 containers use in-process Python Core; 0.6+ containers and
    fallbacks route exclusively through the pinned ``kdna_native`` CLI (never
    global PATH ``kdna`` or ``npx --yes``).
    """
    abs_path, path_err = _try_abs(workspace, path)
    if path_err is not None or abs_path is None:
        return path_err or {"ok": False, "engine": "python-core", "error": "KDNA_PATH_INVALID"}
    manifest, is_native = _read_outer_manifest(abs_path)

    if _CORE_AVAILABLE and not is_native:
        try:
            layout = read_layout_file(abs_path)
            # Normalise to a consistent, JSON-safe shape
            return {
                "ok": True,
                "engine": "python-core",
                "layout": _to_json_safe(layout),
            }
        except Exception as exc:
            core_error = f"Python Core inspect failed: {exc}"
    else:
        core_error = None

    return _inspect_native(
        abs_path, workspace=workspace, manifest=manifest, core_error=core_error
    )


def validate(path: str, runtime: bool = False, workspace: Optional[str] = None) -> dict[str, Any]:
    """Five-gate / native validation of a .kdna asset.

    Legacy 0.1/0.5 containers use in-process Python Core (with A2 migration
    guidance); 0.6+ containers and fallbacks route exclusively through the
    pinned ``kdna_native`` CLI (never global PATH ``kdna`` or ``npx --yes``).
    """
    abs_path, path_err = _try_abs(workspace, path)
    if path_err is not None or abs_path is None:
        return path_err or {"ok": False, "engine": "python-core", "error": "KDNA_PATH_INVALID"}
    _manifest, is_native = _read_outer_manifest(abs_path)

    if _CORE_AVAILABLE and not is_native:
        try:
            result = validate_file(abs_path)
            # Migration guidance for old-toolchain assets (A2).
            if not result.get("overall_valid"):
                try:
                    from .kdna_migrate import detect as _migrate_detect

                    report = _migrate_detect(Path(abs_path).read_bytes())
                    if report.migratable:
                        result["migratable"] = True
                        result["migration_issues"] = report.issues
                        result["migration_hint"] = (
                            "asset uses old-toolchain coordinates — migrate with "
                            "`python3 -m coworker.tools.kdna_migrate <path>` "
                            f"({len(report.issues)} issue(s))"
                        )
                except Exception:  # advisory; never break validate
                    pass
            return {
                "ok": True,
                "engine": "python-core",
                "validation": result,
            }
        except Exception as exc:
            core_error = f"Python Core validate failed: {exc}"
    else:
        core_error = None

    return _validate_native(
        abs_path, runtime=runtime, workspace=workspace, core_error=core_error
    )


def plan_load(
    path: str, workspace: Optional[str] = None, *, password: Optional[str] = None
) -> dict[str, Any]:
    """Compute the LoadPlan decision tree for a .kdna asset.

    Legacy 0.1/0.5 containers use in-process Python Core; 0.6+ containers and
    fallbacks synthesize the plan via pinned ``kdna_native.inspect`` +
    ``kdna_native.read(mode="catalog", allow_read=False)`` (never global PATH
    ``kdna`` or ``npx --yes``).
    """
    abs_path, path_err = _try_abs(workspace, path)
    if path_err is not None or abs_path is None:
        return path_err or {"ok": False, "engine": "python-core", "error": "KDNA_PATH_INVALID"}
    manifest, is_native = _read_outer_manifest(abs_path)

    if _CORE_AVAILABLE and not is_native:
        try:
            plan = plan_load_file(
                abs_path,
                has_password=bool(password),
                password=password,
            )
            return {
                "ok": True,
                "engine": "python-core",
                "plan": plan,
            }
        except Exception as exc:
            core_error = f"Python Core plan_load failed: {exc}"
    else:
        core_error = None

    return _plan_load_native(
        abs_path,
        workspace=workspace,
        password=password,
        manifest=manifest,
        core_error=core_error,
    )


# --------------------------------------------------------------------------- #
# consumption-profile switch (联动待命, TASK-QUEUE)
# --------------------------------------------------------------------------- #
# RESERVED SWITCH: when the protocol repo merges RFC-0020's minimal profile,
# flip this to "minimal". select_profile() already carries the old-asset
# fallback (assets whose load_contract doesn't declare the preferred profile
# degrade to their default/compact profile instead of failing), so the flip is
# one line + a verify_authorized_load rerun. Until then the value stays
# "compact" — behavior identical to the pre-switch app.
PREFERRED_CONSUMPTION_PROFILE = "compact"


def select_profile(
    path: str,
    preferred: Optional[str] = None,
    workspace: Optional[str] = None,
) -> dict[str, Any]:
    """Resolve the consumption profile for one asset, with the old-asset fallback.

    Returns ``{"ok", "profile", "preferred", "fell_back", "available"}``:
    ``profile`` is what load/activate should use; ``fell_back`` is True when the
    asset's load_contract does not declare the preferred profile (e.g. pre-RFC
    assets asked for ``minimal``) and a fallback was chosen instead. Discovery
    reads the manifest only — never the payload.
    """
    want = preferred or PREFERRED_CONSUMPTION_PROFILE
    inspected = inspect(path, workspace=workspace)
    manifest = (inspected.get("layout") or {}).get("manifest") or {}
    contract = manifest.get("load_contract") or {}
    profiles = contract.get("profiles") or {}
    available = list(profiles.keys())
    if want in profiles:
        return {
            "ok": True,
            "profile": want,
            "preferred": want,
            "fell_back": False,
            "available": available,
        }
    # Fallback chain: the contract's default profile, then compact, then whatever
    # the asset declares. An asset with no load_contract at all gets compact (the
    # historical default).
    fallback = contract.get("default_profile") or "compact"
    if fallback not in profiles and available:
        fallback = available[0]
    return {
        "ok": True,
        "profile": fallback,
        "preferred": want,
        "fell_back": fallback != want,
        "available": available,
    }


def load(
    path: str,
    profile: str = "compact",
    workspace: Optional[str] = None,
    *,
    password: Optional[str] = None,
) -> dict[str, Any]:
    """Load/project a .kdna asset → Runtime Capsule.

    Legacy 0.1/0.5 containers use in-process Python Core (``load_file``);
    0.6+ containers and fallbacks route exclusively through pinned
    ``kdna_native.read(mode="whole_asset", allow_read=True, view="body")``
    projected into a Runtime Capsule (never global PATH ``kdna`` or ``npx --yes``).
    """
    abs_path, path_err = _try_abs(workspace, path)
    if path_err is not None or abs_path is None:
        return path_err or {"ok": False, "engine": "python-core", "error": "KDNA_PATH_INVALID"}
    manifest, is_native = _read_outer_manifest(abs_path)

    if _CORE_AVAILABLE and not is_native:
        try:
            capsule = load_file(abs_path, profile, password=password)
            return {
                "ok": True,
                "engine": "python-core",
                "capsule": capsule,
            }
        except Exception as exc:
            core_error = f"Python Core load failed: {exc}"
    else:
        core_error = None

    return _load_native(
        abs_path,
        profile=profile,
        workspace=workspace,
        password=password,
        manifest=manifest,
        core_error=core_error,
    )


def pack(source_dir: str, out: str, workspace: Optional[str] = None) -> dict[str, Any]:
    """Pack an authoring source directory into a .kdna container (deterministic).

    Uses in-process Python Core (0.1/0.5 authoring layout). Never silently falls
    back to global PATH ``kdna`` or ``npx --yes``; 0.6 native containers are
    created through ``kdna_native.create``.
    """
    abs_source, src_err = _try_abs(workspace, source_dir)
    if src_err is not None or abs_source is None:
        return src_err or {"ok": False, "engine": "python-core", "error": "KDNA_PATH_INVALID"}
    abs_out, out_err = _try_abs(workspace, out)
    if out_err is not None or abs_out is None:
        return out_err or {"ok": False, "engine": "python-core", "error": "KDNA_PATH_INVALID"}

    if _CORE_AVAILABLE:
        try:
            core_pack(abs_source, abs_out)
            return {
                "ok": True,
                "engine": "python-core",
                "output": abs_out,
                "message": f"Packed {abs_source} → {abs_out} (deterministic, byte-identical to JS Core)",
            }
        except Exception as exc:
            return {
                "ok": False,
                "engine": "python-core",
                "error": "KDNA_PACK_FAILED",
                "message": f"Python Core 打包失败：{exc}（已禁止静默回落全局 PATH kdna）",
            }

    return {
        "ok": False,
        "engine": "python-core",
        "error": "KDNA_CORE_UNAVAILABLE",
        "message": "KDNA Python Core 不可用，无法执行旧版 pack（0.6 资产请使用受控原生 CLI create）",
    }


# --------------------------------------------------------------------------- #
# Asset creation (Phase 6+ — full authoring capability)
# --------------------------------------------------------------------------- #

_MIMETYPE = "application/vnd.kdna.asset"
_FORMAT_VERSION = "0.1.0"
_PAYLOAD_PROFILE = "kdna.payload.judgment"
_PAYLOAD_PROFILE_VERSION = "0.1.0"
_MIN_LOADER_VERSION = "0.19.0"


def bump_version(current: str, kind: str) -> str:
    """Bump a semver ``x.y.z`` string for the version-chain evolution in T3.

    ``kind`` ∈ {"minor", "patch"}:
      * ``minor``: 0.1.0 → 0.2.0 (minor +1, patch reset to 0)
      * ``patch``: 0.1.0 → 0.1.1 (patch +1)

    Raises ``ValueError`` on an unknown ``kind`` or an unparseable version
    string — never silently coerces, so a bad feedback-driven bump surfaces
    loudly instead of stamping a nonsense version onto an asset.
    """
    if kind not in ("minor", "patch"):
        raise ValueError(
            f"bump_version: unknown kind {kind!r} (expected 'minor' or 'patch')"
        )
    parts = current.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValueError(
            f"bump_version: invalid version string {current!r} (expected x.y.z)"
        )
    major, minor, patch = (int(part) for part in parts)
    if kind == "minor":
        minor += 1
        patch = 0
    else:
        patch += 1
    return f"{major}.{minor}.{patch}"


def create(
    asset_id: str,
    title: str,
    version: str = "0.1.0",
    *,
    derived_from: Optional[str] = None,
    asset_type: str = "domain",
    axioms: Optional[list] = None,
    highest_question: Optional[str] = None,
    boundaries: Optional[list] = None,
    worldview: Optional[list] = None,
    value_order: Optional[list] = None,
    judgment_role: Optional[dict] = None,
    core_structure: Optional[list] = None,
    patterns: Optional[list] = None,
    scenarios: Optional[list] = None,
    cases: Optional[list] = None,
    reasoning: Optional[dict] = None,
    summary: Optional[str] = None,
    description: Optional[str] = None,
    language: str = "en",
    license_id: str = "Apache-2.0",
    keywords: Optional[list] = None,
    creator_name: Optional[str] = None,
    out: str | os.PathLike[str] | None = None,
    workspace: Optional[str] = None,
    # B7 — quarantine marker for unverified web-derived content: writing a non-empty
    # dict stamps the manifest `quarantine` metadata ("unverified web content", source
    # url, fetched_at) so a research capture is never mistaken for a reviewed judgment.
    quarantine: Optional[dict] = None,
) -> dict[str, Any]:
    """Create a .kdna judgment asset from structured inputs.

    This is the unified authoring entry point: it builds a schema-compliant
    manifest + CBOR payload, packs them into a deterministic container, then
    validates the result through the five-gate pipeline. The caller (agent or
    GUI) only provides semantic content — all container mechanics are internal.

    Returns::

        {"ok": True, "path": "...", "validation": {...}, "digest": "sha256:..."}

    On schema/validation failure, returns the specific gate that failed so the
    agent can diagnose and retry.

    ``derived_from`` stamps the parent version pointer (``"{asset_id}@{version}"``)
    onto ``manifest.lineage.derived_from`` when creating a new version of an
    existing asset (T3 feedback loop). ``lineage.type`` stays ``"original"`` —
    version-chain evolution is not a lineage-type event.
    """
    import tempfile
    import uuid
    from datetime import datetime, timezone

    try:
        import cbor2
    except ImportError:
        return {"ok": False, "error": "cbor2 not installed — pip install cbor2"}

    if not _CORE_AVAILABLE:
        return {"ok": False, "error": "KDNA Python Core not available"}

    # --- Validate minimal inputs ---
    if not asset_id or not title:
        return {"ok": False, "error": "asset_id and title are required"}
    if not axioms or len(axioms) == 0:
        return {
            "ok": False,
            "error": "at least one axiom is required (the core judgment statement)",
        }

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    asset_uid = f"urn:uuid:{uuid.uuid4()}"

    # --- Build manifest (kdna.json) ---
    manifest: dict[str, Any] = {
        "format_version": _FORMAT_VERSION,
        "asset_id": asset_id,
        "asset_uid": asset_uid,
        "asset_type": asset_type,
        "title": title,
        "version": version,
        "judgment_version": version,
        "created_at": now_iso,
        "updated_at": now_iso,
        "compatibility": {
            "min_loader_version": _MIN_LOADER_VERSION,
            "profile": _PAYLOAD_PROFILE,
            "profile_version": _PAYLOAD_PROFILE_VERSION,
        },
        "payload": {
            "path": "payload.kdnab",
            "encoding": "cbor",
            "encrypted": False,
        },
        "load_contract": {
            "default_profile": "compact",
            "profiles": {
                "index": {
                    "requires_decryption": False,
                    "max_tokens_hint": 500,
                    "selection": "manifest metadata",
                    "intended_for": ["discovery"],
                },
                "compact": {
                    "requires_decryption": False,
                    "max_tokens_hint": 3000,
                    "selection": "core judgment summary",
                    "intended_for": ["agent prompt"],
                },
                "scenario": {
                    "requires_decryption": False,
                    "max_tokens_hint": 4000,
                    "selection": "scenario cards",
                    "intended_for": ["situational loading"],
                },
                "full": {
                    "requires_decryption": False,
                    "max_tokens_hint": 12000,
                    "selection": "full manifest and payload",
                    "intended_for": ["audit", "reference"],
                },
            },
        },
    }
    if summary:
        manifest["summary"] = summary
    if description:
        manifest["description"] = description
    if language:
        manifest["language"] = language
    if license_id:
        manifest["license"] = license_id
    if keywords:
        manifest["keywords"] = keywords
    if creator_name:
        manifest["creator"] = {"name": creator_name, "id": "kdna-work"}
    if quarantine:
        manifest["quarantine"] = dict(quarantine)
    # lineage semantics (W-7 T3-pre — feedback-driven new versions):
    #   * derived_from = parent version pointer on the SAME asset_id's version
    #     chain (v0.1.0 → v0.2.0 is version evolution, NOT a lineage-type event).
    #     Pointer format: "{asset_id}@{version}", e.g. "mp4:visual_judgment@0.1.0".
    #   * type stays "original" — fork/adaptation (remixing someone else's asset
    #     via fork_of.asset_uid) is out of scope here and is never set by this
    #     package.
    #   * "this version came from user feedback" lives in provenance.context_ref
    #     (B2, library side) — NOT carried by this package.
    manifest["lineage"] = {
        "type": "original",
        "fork_of": None,
        "derived_from": derived_from,
    }

    # --- Build payload (CBOR) ---
    core: dict[str, Any] = {"axioms": axioms}
    if highest_question:
        core["highest_question"] = highest_question
    if boundaries:
        core["boundaries"] = boundaries
    if worldview:
        core["worldview"] = worldview
    if value_order:
        core["value_order"] = value_order
    if judgment_role:
        core["judgment_role"] = judgment_role
    if core_structure:
        core["core_structure"] = core_structure

    payload: dict[str, Any] = {
        "profile": _PAYLOAD_PROFILE,
        "profile_version": _PAYLOAD_PROFILE_VERSION,
        "core": core,
    }
    if patterns:
        payload["patterns"] = patterns
    if scenarios:
        payload["scenarios"] = scenarios
    if cases:
        payload["cases"] = cases
    if reasoning:
        payload["reasoning"] = reasoning

    # --- Write source directory and pack ---
    build_checksums = _legacy.build_checksums
    _pack_impl = _legacy.pack

    with tempfile.TemporaryDirectory(prefix="kdna-create-") as tmp:
        src = Path(tmp)
        (src / "mimetype").write_text(_MIMETYPE, encoding="utf-8")
        (src / "kdna.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        (src / "payload.kdnab").write_bytes(cbor2.dumps(payload))

        # Generate checksums
        checksums = build_checksums(src)
        (src / "checksums.json").write_text(
            json.dumps(checksums, indent=2), encoding="utf-8"
        )

        # Determine output path
        if out:
            out_path, out_err = _try_abs(workspace, out)
            if out_err is not None or out_path is None:
                return out_err or {"ok": False, "error": "KDNA_PATH_INVALID"}
        else:
            safe_name = _safe_asset_filename(asset_id)
            out_path, out_err = _try_abs(workspace, f"{safe_name}.kdna")
            if out_err is not None or out_path is None:
                return out_err or {"ok": False, "error": "KDNA_PATH_INVALID"}

        # Refuse overwriting a symlink target
        if Path(out_path).is_symlink():
            return {"ok": False, "error": "KDNA_PATH_INVALID", "message": "output path cannot be a symlink"}

        # Pack
        try:
            _pack_impl(str(src), out_path)
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": f"pack failed: {exc}"}

    # --- Validate the produced container ---
    validation = validate(out_path, workspace=workspace)

    # Extract digest from checksums for the response
    digest = None
    if isinstance(checksums, dict):
        digest = checksums.get("entry_set_digest")

    return {
        "ok": validation.get("ok", False),
        "path": out_path,
        "asset_id": asset_id,
        "version": version,
        "digest": digest,
        "validation": validation,
        "engine": "python-core",
        "message": (
            f"Created {asset_id} v{version} → {out_path}"
            if validation.get("ok")
            else f"Created {out_path} but validation failed — see 'validation' for details"
        ),
    }


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def lineage(path: str, workspace: Optional[str] = None) -> dict[str, Any]:
    """Extract the provenance / lineage view of a .kdna asset for visualization.

    Aggregates the real fields a container actually carries:
      * ``manifest.lineage``  — {type, fork_of, derived_from}
      * ``manifest.creator``  — {name, id}
      * ``manifest`` identity — asset_id, asset_uid, version, license, timestamps
      * ``payload.evolution`` — changelog[] (version history) + stages[] (dev stages)

    Python Core is the primary engine (gives structured ``Layout``); CLI fallback
    returns raw inspect output with ``lineage=None`` so the GUI can degrade
    gracefully rather than fabricate a graph.
    """
    abs_path, path_err = _try_abs(workspace, path)
    if path_err is not None or abs_path is None:
        return path_err or {"ok": False, "engine": "python-core", "error": "KDNA_PATH_INVALID"}
    outer_manifest, is_native = _read_outer_manifest(abs_path)

    if _CORE_AVAILABLE and not is_native:
        try:
            layout = read_layout_file(abs_path)
            manifest = getattr(layout, "manifest", {}) or {}
            payload = getattr(layout, "payload", {}) or {}
            lin = manifest.get("lineage") or {}
            evolution = payload.get("evolution") or {}
            creator = manifest.get("creator") or {}
            return {
                "ok": True,
                "engine": "python-core",
                "asset_id": manifest.get("asset_id"),
                "asset_uid": manifest.get("asset_uid"),
                "title": manifest.get("title"),
                "summary": manifest.get("summary"),
                "version": manifest.get("version"),
                "asset_type": manifest.get("asset_type"),
                "license": manifest.get("license"),
                "language": manifest.get("language"),
                "created_at": manifest.get("created_at"),
                "updated_at": manifest.get("updated_at"),
                "creator": {
                    "name": creator.get("name"),
                    "id": creator.get("id"),
                },
                "lineage": {
                    "type": lin.get("type"),
                    "fork_of": lin.get("fork_of"),
                    "derived_from": lin.get("derived_from"),
                },
                "changelog": evolution.get("changelog") or [],
                "stages": evolution.get("stages") or [],
                "version_notes": evolution.get("version_notes") or [],
            }
        except Exception as exc:
            core_error = f"Python Core lineage failed: {exc}"
    else:
        core_error = None if is_native else "Python Core unavailable"

    # Pinned native CLI inspect fallback — extract public manifest metadata cleanly.
    result = inspect(path, workspace=workspace)
    if result.get("ok"):
        manifest = ((result.get("layout") or {}).get("manifest")) or outer_manifest or {}
        asset = (result.get("layout") or {}).get("asset") or {}
        creator = manifest.get("creator") if isinstance(manifest.get("creator"), dict) else {}
        license_raw = manifest.get("license")
        license_id = (
            license_raw.get("identifier")
            if isinstance(license_raw, dict)
            else license_raw
        )
        langs = manifest.get("languages")
        language = manifest.get("language") or (
            langs[0] if isinstance(langs, list) and langs else None
        )
        result.update(
            {
                "asset_id": asset.get("asset_id") or manifest.get("asset_id"),
                "asset_uid": manifest.get("asset_uid"),
                "title": manifest.get("title"),
                "summary": manifest.get("summary"),
                "version": asset.get("asset_version") or manifest.get("version"),
                "asset_type": manifest.get("asset_type"),
                "license": license_id,
                "language": language,
                "created_at": manifest.get("created_at"),
                "updated_at": manifest.get("updated_at"),
                "creator": {"name": creator.get("name"), "id": creator.get("id")},
                "lineage": None,
                "changelog": [],
                "stages": [],
                "version_notes": [],
            }
        )
    else:
        result["lineage"] = None
    if core_error:
        result["core_fallback_reason"] = core_error
    return result


def _safe_asset_filename(asset_id: str) -> str:
    """Turn an ``asset_id`` into a single safe filename stem with no separators or ``..``."""
    raw = str(asset_id or "")
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", raw)
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "-")
    cleaned = cleaned.strip(".-")
    return cleaned or "kdna-asset"


def _abs(workspace: str | os.PathLike[str] | None, path: str | os.PathLike[str]) -> str:
    """Resolve a (possibly relative) path against the workspace root.

    Accepts text paths and path-like objects that produce text paths.
    """
    path = os.fspath(path)
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise ValueError("path must be a non-empty string without NUL bytes")
    if workspace is not None:
        workspace = os.fspath(workspace)
        if not isinstance(workspace, str) or "\x00" in workspace:
            raise ValueError("workspace must be a valid string without NUL bytes")
    p = Path(path).expanduser()
    if not p.is_absolute() and workspace:
        p = Path(workspace) / p
    return str(p.resolve())


def _try_abs(
    workspace: str | os.PathLike[str] | None, path: str | os.PathLike[str]
) -> tuple[Optional[str], Optional[dict[str, Any]]]:
    """Safe wrapper around :func:`_abs` returning ``(abs_path, error_dict)``."""
    try:
        return _abs(workspace, path), None
    except (TypeError, ValueError, OSError) as exc:
        return None, {
            "ok": False,
            "engine": "python-core",
            "error": "KDNA_PATH_INVALID",
            "message": f"无效路径：{exc}",
        }

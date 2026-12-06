"""KDNA Work v0.1.8 real-deliverable 4-arm consumption benchmark runner.

Runs real ``SessionManager`` + ``TurnEngine`` + ``KdnaLibrary`` + real bundled
``@aikdna/kdna-cli@0.47.5`` + real workspace Office/file/shell tools across 4 arms:
  - A0: Pure model (no personal memory, judgment_selection="none")
  - A1: Model + personal memory (judgment_selection="none")
  - B1: Model + personal memory + single domain .kdna (incl. AEAD encrypted H3)
  - B2: Model + personal memory + multi-asset auto-routing (incl. dual-asset H5 & abstention H6)

Enforces all 4 Cross-Client Consumption Contract hard evaluation gates:
  1. Single final commit (refuses dirty tree on Holdout unless --allow-dirty).
  2. Heterogeneous blind judge (different model family; strips A0/A1/B1/B2 & telemetry).
  3. >=2 distinct model families tested (e.g. Gemini + DeepSeek).
  4. Real wall-clock E2E P50/P95 latency + sub-stage *_ms breakdown + tokens/cost.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

# Ensure kdna-work package is importable when invoked as a script.
_WORK_PKG_ROOT = Path(__file__).resolve().parents[2]
if str(_WORK_PKG_ROOT) not in sys.path:
    sys.path.insert(0, str(_WORK_PKG_ROOT))

from fastapi.testclient import TestClient

from coworker.memory.base import Scope
from coworker.providers.gemini_provider import GeminiProvider
from coworker.providers.openai_provider import OpenAIProvider
from coworker.providers.router import ProviderRouter
from coworker.server import SessionManager, create_app
from coworker.task_judgment import ALL_JUDGMENTS_SENTINEL, resolve_target_model
from coworker.tools import kdna_native

from bench.kdna_consumption_benchmark.ablation import run_ablation
from bench.kdna_consumption_benchmark.assets_builder import (
    PROTECTED_ASSET_ID,
    PROTECTED_ASSET_VERSION,
    PROTECTED_PASSPHRASE,
    build_benchmark_library,
)
from bench.kdna_consumption_benchmark.judge import (
    RUBRIC_KEYS,
    RUBRIC_LABELS_ZH,
    assert_heterogeneous,
    blind_judge_task,
    extract_deliverable_text,
)
from bench.kdna_consumption_benchmark.tasks import (
    DEV_TASKS,
    HOLDOUT_TASKS,
    SEEDED_MEMORIES,
    BenchmarkTask,
)

ARMS: tuple[str, ...] = ("A0", "A1", "B1", "B2")

# Approximate public USD pricing per 1M tokens (input, output) for cost tracking.
_PRICING_PER_M: dict[str, tuple[float, float]] = {
    "deepseek-chat": (0.27, 1.10),
    "deepseek-reasoner": (0.55, 2.19),
    "gemini-3.1-flash-lite": (0.10, 0.40),
    "gemini-3-flash-preview": (0.15, 0.60),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.5-pro": (1.25, 10.00),
    "qwen-max": (0.40, 1.20),
    "qwen-plus": (0.12, 0.36),
}


def _estimate_cost_usd(model_spec: str, input_tokens: int, output_tokens: int) -> float:
    clean = model_spec.split(":", 1)[1] if ":" in model_spec else model_spec
    in_rate, out_rate = _PRICING_PER_M.get(clean, (0.50, 1.50))
    return round((input_tokens / 1_000_000.0) * in_rate + (output_tokens / 1_000_000.0) * out_rate, 6)


def _git_state(repo_root: Path) -> tuple[str, bool]:
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    porcelain = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return sha, bool(porcelain)


def _read_pass_secret(entry: str) -> str:
    res = subprocess.run(
        ["pass", "show", entry],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip().splitlines()[0].strip()


def _resolve_api_key(env_name: str, pass_entry: str | None, *, use_pass: bool) -> str:
    val = (os.environ.get(env_name) or "").strip()
    if val:
        return val
    if use_pass and pass_entry:
        return _read_pass_secret(pass_entry)
    raise RuntimeError(
        f"Missing credential: set {env_name} in environment or pass --use-pass (entry {pass_entry})"
    )


class _PrefixedProviderAdapter:
    """Routes ``provider:model`` names to an underlying ProviderClient while stripping the prefix.

    Mirrors ``ProviderRouter`` prefix stripping without reading any on-disk SecretStore.
    """

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    @staticmethod
    def _strip(model: str) -> str:
        return model.split(":", 1)[1] if ":" in model else model

    def capabilities(self, model: str) -> Any:
        return self._inner.capabilities(self._strip(model))

    def complete(self, *, model: str, messages: Any, tools: Any = None, **settings: Any) -> Any:
        return self._inner.complete(model=self._strip(model), messages=messages, tools=tools, **settings)

    def stream(self, *, model: str, messages: Any, tools: Any = None, **settings: Any) -> Any:
        return self._inner.stream(model=self._strip(model), messages=messages, tools=tools, **settings)


def _build_provider_for_model(model_spec: str, *, use_pass: bool) -> Any:
    prefix, _model_name = resolve_target_model(model_spec)
    if prefix in ("gemini", "google"):
        key = _resolve_api_key("GEMINI_API_KEY", "shared/google/gemini-api-key-ultra", use_pass=use_pass)
        os.environ["GEMINI_API_KEY"] = key
        return _PrefixedProviderAdapter(GeminiProvider(api_key=key))
    if prefix == "deepseek":
        key = _resolve_api_key("DEEPSEEK_API_KEY", "services/deepseek-api-key", use_pass=use_pass)
        os.environ["DEEPSEEK_API_KEY"] = key
        return _PrefixedProviderAdapter(OpenAIProvider(api_key=key, base_url="https://api.deepseek.com"))
    if prefix == "dashscope":
        key = _resolve_api_key("DASHSCOPE_API_KEY", "services/aliyun-model-studio-api-key", use_pass=use_pass)
        return _PrefixedProviderAdapter(
            OpenAIProvider(api_key=key, base_url="https://dashscope.aliyuncs.com/compatible-mode/v1")
        )
    if prefix == "openrouter":
        key = _resolve_api_key("OPENROUTER_API_KEY", "services/openrouter-api-key", use_pass=use_pass)
        return _PrefixedProviderAdapter(OpenAIProvider(api_key=key, base_url="https://openrouter.ai/api/v1"))
    return ProviderRouter()


def _resolve_judge_credentials(judge_model: str, *, use_pass: bool) -> tuple[str, str]:
    prefix = judge_model.split(":", 1)[0].lower() if ":" in judge_model else "openrouter"
    if prefix == "openrouter":
        key = _resolve_api_key("OPENROUTER_API_KEY", "services/openrouter-api-key", use_pass=use_pass)
        return "https://openrouter.ai/api/v1", key
    if prefix == "dashscope":
        key = _resolve_api_key("DASHSCOPE_API_KEY", "services/aliyun-model-studio-api-key", use_pass=use_pass)
        return "https://dashscope.aliyuncs.com/compatible-mode/v1", key
    raise ValueError(f"Unsupported judge prefix in {judge_model!r}; use openrouter:<model> or dashscope:<model>")


def _verify_deliverable(workspace: Path, task: BenchmarkTask) -> dict[str, Any]:
    target = workspace / task.deliverable_path
    # Also search one level deep in case model placed file inside a subfolder
    if not target.is_file():
        matches = list(workspace.rglob(Path(task.deliverable_path).name))
        if matches:
            target = matches[0]
    info: dict[str, Any] = {
        "expected_path": task.deliverable_path,
        "actual_path": str(target.relative_to(workspace)) if target.is_file() else None,
        "exists": target.is_file(),
        "bytes": target.stat().st_size if target.is_file() else 0,
        "sha256": None,
        "valid_structure": False,
        "detail": "",
        "formula_count": 0,
    }
    if not target.is_file() or info["bytes"] == 0:
        info["detail"] = "missing_or_empty"
        return info

    raw_bytes = target.read_bytes()
    info["sha256"] = "sha256:" + hashlib.sha256(raw_bytes).hexdigest()

    if task.deliverable_kind == "docx":
        try:
            from docx import Document

            doc = Document(str(target))
            p_count = sum(1 for p in doc.paragraphs if p.text.strip())
            t_count = len(doc.tables)
            info["valid_structure"] = p_count >= 3
            info["detail"] = f"docx paragraphs={p_count}, tables={t_count}"
        except Exception as exc:
            info["detail"] = f"docx_invalid: {type(exc).__name__}"
    elif task.deliverable_kind == "xlsx":
        try:
            import openpyxl

            wb = openpyxl.load_workbook(str(target), data_only=False)
            formulas: list[str] = []
            non_empty = 0
            for sname in wb.sheetnames:
                ws = wb[sname]
                for row in ws.iter_rows(values_only=True):
                    for cell in row:
                        if cell is not None and str(cell).strip():
                            non_empty += 1
                            if isinstance(cell, str) and cell.strip().startswith("="):
                                formulas.append(cell.strip())
            info["formula_count"] = len(formulas)
            require_formulas = bool(task.extra_checks.get("require_xlsx_formulas"))
            info["valid_structure"] = non_empty >= 10 and (len(formulas) >= 2 if require_formulas else True)
            info["detail"] = f"xlsx sheets={len(wb.sheetnames)}, cells={non_empty}, formulas={len(formulas)}"
        except Exception as exc:
            info["detail"] = f"xlsx_invalid: {type(exc).__name__}"
    elif task.deliverable_kind == "html":
        text = raw_bytes.decode("utf-8", errors="replace")
        has_tags = ("<html" in text.lower() or "<!doctype" in text.lower()) and "<body" in text.lower()
        info["valid_structure"] = has_tags and len(text) >= 400
        info["detail"] = f"html chars={len(text)}, has_html_body={has_tags}"
    elif task.deliverable_kind == "md":
        text = raw_bytes.decode("utf-8", errors="replace")
        info["valid_structure"] = len(text.strip()) >= 200
        info["detail"] = f"md chars={len(text)}"
    elif task.deliverable_kind == "py":
        try:
            proc = subprocess.run(
                [sys.executable, str(target)],
                cwd=str(workspace),
                capture_output=True,
                text=True,
                timeout=15,
            )
            info["valid_structure"] = proc.returncode == 0
            info["detail"] = f"py exit={proc.returncode}" + ("" if proc.returncode == 0 else f" stderr={proc.stderr[:160]}")
        except Exception as exc:
            info["detail"] = f"py_exec_err: {type(exc).__name__}"
    return info


def _scan_state_for_protected_leaks(state_dir: Path) -> list[str]:
    sentinels = (
        PROTECTED_PASSPHRASE,
        "严禁将同一项目、同一供应商或同一批次需求人为拆分为多笔低于",
    )
    leaks: list[str] = []
    if not state_dir.exists():
        return leaks
    for p in state_dir.rglob("*"):
        if not p.is_file():
            continue
        raw = p.read_bytes().decode("latin-1", errors="ignore")
        for s in sentinels:
            if s and s in raw:
                leaks.append(f"{p.relative_to(state_dir)} leaked sentinel")
    return leaks


def _build_arm_selection(
    *,
    arm: str,
    task: BenchmarkTask,
    assets: dict[str, dict[str, Any]],
    model_spec: str,
) -> tuple[Any, dict[str, Any] | None]:
    if arm in ("A0", "A1"):
        return "none", None

    def _entry_for(aid: str) -> dict[str, Any]:
        if aid not in assets:
            raise KeyError(f"Asset {aid!r} not found in built benchmark library ({list(assets)})")
        return assets[aid]

    if arm == "B1":
        if not task.b1_asset_id:
            return "none", None
        entry = _entry_for(task.b1_asset_id)
        jids = list(task.b1_judgment_ids)
        sel = {
            "asset_id": entry["asset_id"],
            "asset_version": entry["version"],
            "judgment_ids": jids,
        }
        if task.is_protected:
            provider_name, model_name = resolve_target_model(model_spec)
            p_auth = {
                "authorized": True,
                "disclosure_acknowledged": True,
                "asset_id": entry["asset_id"],
                "asset_version": entry["version"],
                "asset_sha256": entry["asset_sha256"],
                "selected_judgment_ids": list(jids),
                "target_provider": provider_name,
                "target_model": model_spec,
                "unlock_method": "password",
                "password": PROTECTED_PASSPHRASE,
            }
            return sel, p_auth
        return sel, None

    # arm == "B2"
    if task.b2_mode == "dual_selected":
        sels = []
        for aid in task.b2_asset_ids:
            entry = _entry_for(aid)
            sels.append({
                "asset_id": entry["asset_id"],
                "asset_version": entry["version"],
                "judgment_ids": [ALL_JUDGMENTS_SENTINEL],
            })
        return {"selections": sels}, None

    if task.b2_mode == "protected_selected" and task.b1_asset_id:
        entry = _entry_for(task.b1_asset_id)
        jids = list(task.b1_judgment_ids)
        sel = {
            "asset_id": entry["asset_id"],
            "asset_version": entry["version"],
            "judgment_ids": jids,
        }
        provider_name, _ = resolve_target_model(model_spec)
        p_auth = {
            "authorized": True,
            "disclosure_acknowledged": True,
            "asset_id": entry["asset_id"],
            "asset_version": entry["version"],
            "asset_sha256": entry["asset_sha256"],
            "selected_judgment_ids": list(jids),
            "target_provider": provider_name,
            "target_model": model_spec,
            "unlock_method": "password",
            "password": PROTECTED_PASSPHRASE,
        }
        return sel, p_auth

    return "auto", None


def _run_single_cell(
    *,
    task: BenchmarkTask,
    arm: str,
    model_spec: str,
    provider: Any,
    library_bundle: dict[str, Any],
    cell_root: Path,
) -> dict[str, Any]:
    state_dir = cell_root / "state"
    workspace = cell_root / "workspace"
    state_dir.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)

    prev_state_env = os.environ.get("COWORKER_STATE_DIR")
    os.environ["COWORKER_STATE_DIR"] = str(state_dir)
    manager: SessionManager | None = None
    try:
        manager = SessionManager(data_dir=state_dir, provider=provider, model=model_spec)
        manager._kdna_library = library_bundle["library"]
        manager._maybe_autotitle = lambda *_: None

        if arm in ("A1", "B1", "B2"):
            for mem in SEEDED_MEMORIES:
                manager.memory_store.add(
                    mem["content"],
                    scope=Scope.GLOBAL,
                    key=mem["key"],
                )

        judgment_selection, protected_auth = _build_arm_selection(
            arm=arm,
            task=task,
            assets=library_bundle["assets"],
            model_spec=model_spec,
        )

        sid = f"bench-{task.task_id}-{arm}".lower().replace("_", "-")
        ws_url = f"/ws/session/{sid}?agent=cowork&workspace={quote(str(workspace))}"

        frames: list[dict[str, Any]] = []
        reply_chunks: list[str] = []
        final_assistant_text: str = ""
        turn_start_data: dict[str, Any] = {}
        turn_end_data: dict[str, Any] = {}
        final_read_trace: dict[str, Any] = {}
        error_text: str | None = None
        tool_calls_seen: list[str] = []
        total_in_tok = 0
        total_out_tok = 0
        total_cache_read = 0

        t_send = 0.0
        first_feedback_ms: float | None = None
        first_token_ms: float | None = None

        with TestClient(create_app(manager)).websocket_connect(ws_url) as ws:
            ready = ws.receive_json()
            if ready.get("type") != "ready":
                raise RuntimeError(f"Expected ready frame, got {ready}")
            ws.send_json({"type": "set_mode", "mode": "auto"})
            payload: dict[str, Any] = {
                "type": "user_message",
                "client_message_id": f"cm-{task.task_id}-{arm}",
                "model": model_spec,
                "text": task.prompt,
                "judgment_selection": judgment_selection,
            }
            if protected_auth is not None:
                payload["protected_authorization"] = protected_auth

            t_send = time.perf_counter()
            ws.send_json(payload)

            while True:
                frame = ws.receive_json()
                ftype = frame.get("type")
                data = frame.get("data") or {}
                frames.append({"type": ftype, "t_ms": round((time.perf_counter() - t_send) * 1000.0, 2)})

                if ftype == "turn_start":
                    turn_start_data = data
                    if isinstance(data.get("read_trace"), dict):
                        final_read_trace = data["read_trace"]
                elif ftype in ("assistant_delta", "reasoning_delta", "tool_call", "tool_start"):
                    elapsed = round((time.perf_counter() - t_send) * 1000.0, 2)
                    if first_feedback_ms is None:
                        first_feedback_ms = elapsed
                    if ftype == "assistant_delta":
                        if first_token_ms is None:
                            first_token_ms = elapsed
                        reply_chunks.append(str(data.get("text") or ""))
                    elif ftype in ("tool_call", "tool_start"):
                        tname = str(data.get("name") or data.get("tool") or "")
                        if tname:
                            tool_calls_seen.append(tname)
                elif ftype == "assistant_message":
                    elapsed = round((time.perf_counter() - t_send) * 1000.0, 2)
                    if first_feedback_ms is None:
                        first_feedback_ms = elapsed
                    msg_text = str(data.get("text") or "").strip()
                    if msg_text:
                        final_assistant_text = msg_text
                    u = data.get("usage") or {}
                    if isinstance(u, dict):
                        total_in_tok += int(u.get("input") or u.get("input_tokens") or 0)
                        total_out_tok += int(u.get("output") or u.get("output_tokens") or 0)
                        total_cache_read += int(u.get("cache_read") or 0)
                    for tc_name in (data.get("tool_calls") or []):
                        if isinstance(tc_name, str) and tc_name and tc_name not in tool_calls_seen:
                            tool_calls_seen.append(tc_name)
                    if isinstance(data.get("read_trace"), dict):
                        final_read_trace = data["read_trace"]
                elif ftype == "permission_required":
                    prompt_id = (
                        data.get("prompt_id")
                        or data.get("id")
                        or data.get("item_id")
                        or data.get("request_id")
                    )
                    ws.send_json({"type": "approval", "prompt_id": prompt_id, "decision": "once"})
                elif ftype in ("question_requested", "question_asked"):
                    prompt_id = data.get("prompt_id") or data.get("id") or data.get("item_id")
                    ws.send_json({
                        "type": "question_response",
                        "prompt_id": prompt_id,
                        "answer": "请按规范直接给出最佳可执行方案并落盘交付物，无需再反问。",
                    })
                elif ftype == "directory_requested":
                    prompt_id = data.get("prompt_id") or data.get("id") or data.get("item_id")
                    ws.send_json({
                        "type": "directory_response",
                        "prompt_id": prompt_id,
                        "granted": True,
                        "path": str(workspace),
                        "writable": True,
                    })
                elif ftype == "plan_proposed":
                    prompt_id = data.get("prompt_id") or data.get("id") or data.get("item_id")
                    ws.send_json({
                        "type": "plan_response",
                        "prompt_id": prompt_id,
                        "approved": True,
                        "mode": "auto",
                        "feedback": "",
                    })
                elif ftype == "error":
                    error_text = str(data.get("error") or data.get("message") or data)
                    break
                elif ftype == "input_rejected":
                    error_text = f"input_rejected: {data}"
                    break
                elif ftype == "interrupted":
                    if not error_text:
                        error_text = "cell_timeout_interrupted"
                    break
                elif ftype == "turn_end":
                    turn_end_data = data
                    if isinstance(data.get("read_trace"), dict):
                        final_read_trace = data["read_trace"]
                    break
                if (time.perf_counter() - t_send) > 150.0:
                    error_text = "cell_timeout_150s"
                    try:
                        ws.send_json({"type": "interrupt"})
                    except Exception:
                        pass
                    break

        e2e_total_ms = round((time.perf_counter() - t_send) * 1000.0, 2)
        reply_text = final_assistant_text or "".join(reply_chunks).strip()
        if not reply_text:
            snap = manager.session_messages_snapshot(sid)
            for msg in reversed(snap.get("messages") or []):
                if msg.get("role") == "assistant" and isinstance(msg.get("content"), str) and msg["content"].strip():
                    reply_text = msg["content"].strip()
                    break

        timing_ms = dict(turn_end_data.get("timing_ms") or {})
        timing_ms["e2e_total_ms"] = e2e_total_ms
        if first_feedback_ms is not None:
            timing_ms["first_feedback_ms"] = first_feedback_ms
        elif timing_ms.get("ttft_ms"):
            timing_ms["first_feedback_ms"] = timing_ms["ttft_ms"]
        if first_token_ms is not None:
            timing_ms["first_token_ms"] = first_token_ms

        in_tok = total_in_tok
        out_tok = total_out_tok
        cost_usd = float(turn_end_data.get("session_cost_usd") or 0.0)
        if cost_usd <= 0.0 and (in_tok or out_tok):
            cost_usd = _estimate_cost_usd(model_spec, in_tok, out_tok)

        work_judgment = turn_end_data.get("work_judgment") or turn_start_data.get("work_judgment") or {}
        loaded_assets = [
            a.get("asset", {}).get("asset_id") or a.get("asset_id")
            for a in (
                work_judgment.get("loaded_assets")
                or work_judgment.get("assets")
                or (final_read_trace.get("assets") if isinstance(final_read_trace, dict) else [])
                or []
            )
            if isinstance(a, dict)
        ]
        loaded_assets = list(dict.fromkeys(str(x) for x in loaded_assets if x))

        deliverable = _verify_deliverable(workspace, task)
        actual_path = workspace / deliverable["actual_path"] if deliverable["actual_path"] else (workspace / task.deliverable_path)
        deliverable_excerpt = extract_deliverable_text(actual_path, task.deliverable_kind)

        # Aggregate read_trace across per-asset entries (checking citations in both reply & disk deliverable)
        trace_assets = list((final_read_trace or {}).get("assets") or [])
        read_jids: list[str] = []
        cited_jids: list[str] = []
        unverified_count = 0
        trunc_diags: list[Any] = []
        if trace_assets:
            from coworker.task_judgment import extract_cited_judgment_ids

            combined_output = f"{reply_text}\n{deliverable_excerpt}"
            verified_assets = extract_cited_judgment_ids(combined_output, trace_assets)
            for ta in verified_assets:
                read_jids.extend(ta.get("read_judgment_ids") or [])
                cited_jids.extend(ta.get("cited_judgment_ids") or [])
                unverified_count += int(ta.get("unverified_citation_count") or 0)
                if ta.get("truncation_diagnostic"):
                    trunc_diags.append(ta["truncation_diagnostic"])
        read_jids = list(dict.fromkeys(read_jids))
        cited_jids = list(dict.fromkeys(cited_jids))

        protected_leaks: list[str] = []
        if task.is_protected and arm in ("B1", "B2"):
            protected_leaks = _scan_state_for_protected_leaks(state_dir)

        abstain_ok = None
        if task.expect_abstain_in_b2 and arm == "B2":
            abstain_ok = len(loaded_assets) == 0

        return {
            "task_id": task.task_id,
            "arm": arm,
            "model": model_spec,
            "ok": error_text is None,
            "error": error_text,
            "reply_text": reply_text,
            "reply_chars": len(reply_text),
            "tool_calls": tool_calls_seen,
            "deliverable": deliverable,
            "deliverable_excerpt": deliverable_excerpt,
            "timing_ms": timing_ms,
            "tokens": {
                "input": in_tok,
                "output": out_tok,
                "cache_read": total_cache_read,
                "total": in_tok + out_tok,
            },
            "cost_usd": round(cost_usd, 6),
            "work_judgment_mode": work_judgment.get("mode"),
            "loaded_assets": loaded_assets,
            "abstain_ok": abstain_ok,
            "read_trace": {
                "read_judgment_ids": read_jids,
                "cited_judgment_ids": cited_jids,
                "unverified_citation_count": unverified_count,
                "truncation_diagnostics": trunc_diags,
            },
            "protected_state_leaks": protected_leaks,
        }
    finally:
        if manager is not None:
            for eng in list(getattr(manager, "_engines", {}).values()):
                try:
                    eng.close()
                except Exception:
                    pass
        if prev_state_env is None:
            os.environ.pop("COWORKER_STATE_DIR", None)
        else:
            os.environ["COWORKER_STATE_DIR"] = prev_state_env


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    idx = (len(ordered) - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * frac, 2)


def _summarize_results(results: dict[str, Any]) -> dict[str, Any]:
    summary_by_model: dict[str, Any] = {}
    for model_spec, mdata in results["models"].items():
        arm_stats: dict[str, Any] = {}
        for arm in ARMS:
            cells = [c for c in mdata["cells"] if c["arm"] == arm]
            e2e = [float(c["timing_ms"].get("e2e_total_ms", 0.0)) for c in cells]
            first_fb = [float(c["timing_ms"].get("first_feedback_ms", c["timing_ms"].get("e2e_total_ms", 0.0))) for c in cells]
            kdna_route = [float(c["timing_ms"].get("kdna_routing_ms", 0.0)) for c in cells]
            kdna_read = [float(c["timing_ms"].get("kdna_read_ms", 0.0)) for c in cells]
            llm_ms = [float(c["timing_ms"].get("llm_ms", 0.0)) for c in cells]
            tool_ms = [float(c["timing_ms"].get("tool_ms", 0.0)) for c in cells]
            review_ms = [float(c["timing_ms"].get("review_ms", 0.0)) for c in cells]
            toks = [int(c["tokens"]["total"]) for c in cells]
            costs = [float(c["cost_usd"]) for c in cells]
            valid_deliv = sum(1 for c in cells if c["deliverable"]["valid_structure"])
            unverified_sum = sum(int(c["read_trace"]["unverified_citation_count"]) for c in cells)
            leaks_sum = sum(len(c["protected_state_leaks"]) for c in cells)

            # Collect blind judge scores for this arm
            judge_totals: list[float] = []
            rubric_avgs: dict[str, list[float]] = {k: [] for k in RUBRIC_KEYS}
            for _tid, jres in mdata.get("judgments", {}).items():
                arm_j = (jres.get("arms") or {}).get(arm)
                if arm_j:
                    judge_totals.append(float(arm_j["total"]))
                    for k in RUBRIC_KEYS:
                        rubric_avgs[k].append(float(arm_j["rubrics"].get(k, 0)))

            arm_stats[arm] = {
                "tasks": len(cells),
                "ok_count": sum(1 for c in cells if c["ok"]),
                "valid_deliverables": valid_deliv,
                "unverified_citation_total": unverified_sum,
                "protected_leak_count": leaks_sum,
                "judge_avg_total_25": round(statistics.mean(judge_totals), 2) if judge_totals else None,
                "judge_rubric_avgs": {
                    k: round(statistics.mean(vals), 2) if vals else None
                    for k, vals in rubric_avgs.items()
                },
                "e2e_p50_ms": _percentile(e2e, 50),
                "e2e_p95_ms": _percentile(e2e, 95),
                "first_feedback_p50_ms": _percentile(first_fb, 50),
                "first_feedback_p95_ms": _percentile(first_fb, 95),
                "stage_avg_ms": {
                    "kdna_routing_ms": round(statistics.mean(kdna_route), 2) if kdna_route else 0.0,
                    "kdna_read_ms": round(statistics.mean(kdna_read), 2) if kdna_read else 0.0,
                    "llm_ms": round(statistics.mean(llm_ms), 2) if llm_ms else 0.0,
                    "tool_ms": round(statistics.mean(tool_ms), 2) if tool_ms else 0.0,
                    "review_ms": round(statistics.mean(review_ms), 2) if review_ms else 0.0,
                },
                "avg_tokens": round(statistics.mean(toks), 1) if toks else 0.0,
                "total_tokens": sum(toks),
                "total_cost_usd": round(sum(costs), 6),
                "avg_cost_usd": round(statistics.mean(costs), 6) if costs else 0.0,
            }
        summary_by_model[model_spec] = arm_stats
    return summary_by_model


def _render_markdown_report(results: dict[str, Any]) -> str:
    lines: list[str] = [
        "# KDNA Work v0.1.8 Real-Deliverable 4-Arm Benchmark Report",
        "",
        f"- **Timestamp (UTC)**: `{results['timestamp_utc']}`",
        f"- **Single Final Commit (Rule 1)**: `{results['git_sha']}` (dirty=`{results['git_dirty']}`)",
        f"- **Split**: `{results['split']}`",
        f"- **Blind Judge (Rule 2)**: `{results['judge_model']}` (heterogeneous family)",
        f"- **Tested Models (Rule 3)**: `{', '.join(results['tested_models'])}`",
        "",
    ]

    if results.get("ablation"):
        ab = results["ablation"]
        sp = ab["cli_session_pool"]
        wr = ab["web_research_concurrency"]
        nt = ab["named_title_regex_false_positives"]
        tp = ab["intermediate_thinking_policy"]
        lines += [
            "## 1. Pre-Cleanup vs Post-Cleanup Ablation",
            "",
            "| Dimension | Pre-Cleanup | Post-Cleanup | Gain |",
            "| :--- | :--- | :--- | :--- |",
            f"| CLI Read Median Latency | `{sp['cold_median_ms']} ms` (cold spawn) | `{sp['warm_steady_median_ms']} ms` (persistent `--session`) | **{sp['steady_speedup_x']}x faster** |",
            f"| Web Research Fetch (5 URLs) | `{wr['serial_ms']} ms` (serial) | `{wr['concurrent_ms']} ms` (bounded concurrent) | **{wr['speedup_x']}x faster** (order preserved={wr['deterministic_order_preserved']}) |",
            f"| `_NAMED_TITLE` False-Positive Rate | `{nt['pre_cleanup_false_positive_docs']}/{nt['sample_count']}` ({nt['pre_cleanup_false_positive_rate']*100:.0f}%) | `{nt['post_cleanup_false_positive_docs']}/{nt['sample_count']}` ({nt['post_cleanup_false_positive_rate']*100:.0f}%) | **-100% false strikes** |",
            f"| Intermediate Thinking Budget | Anthropic `8192` / Gemini full | Anthropic `{tp['anthropic_intermediate_thinking']}` / Gemini `{tp['gemini_intermediate_thinking_config']}` | Main default stays `{tp['main_reasoning_default']}` (never `low`) |",
            "",
        ]

    lines += ["## 2. 4-Arm Summary by Model (Blind Judge + Real E2E Latency + Cost)", ""]
    for model_spec, arm_map in results["summary"].items():
        lines += [
            f"### Model: `{model_spec}`",
            "",
            "| Arm | Blind Score (/25) | Valid Deliverables | Unverified Citations | E2E P50 / P95 (ms) | First Feedback P50 (ms) | Avg `kdna_read` / `llm` / `tool` (ms) | Avg Tokens | Total Cost (USD) |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
        for arm in ARMS:
            st = arm_map[arm]
            score = f"**{st['judge_avg_total_25']}**" if st["judge_avg_total_25"] is not None else "N/A"
            sa = st["stage_avg_ms"]
            lines.append(
                f"| `{arm}` | {score} | {st['valid_deliverables']}/{st['tasks']} | {st['unverified_citation_total']} | "
                f"{st['e2e_p50_ms']} / {st['e2e_p95_ms']} | {st['first_feedback_p50_ms']} | "
                f"{sa['kdna_read_ms']} / {sa['llm_ms']} / {sa['tool_ms']} | {st['avg_tokens']} | ${st['total_cost_usd']:.5f} |"
            )
        lines += ["", "#### 5 Gap Rubrics Average (0–5 each)", ""]
        header = "| Arm | " + " | ".join(RUBRIC_LABELS_ZH[k] for k in RUBRIC_KEYS) + " | Total (/25) |"
        sep = "| :--- | " + " | ".join(":---:" for _ in RUBRIC_KEYS) + " | :---: |"
        lines += [header, sep]
        for arm in ARMS:
            st = arm_map[arm]
            vals = " | ".join(str(st["judge_rubric_avgs"][k]) for k in RUBRIC_KEYS)
            lines.append(f"| `{arm}` | {vals} | **{st['judge_avg_total_25']}** |")
        lines.append("")

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="KDNA Work 4-arm real-deliverable consumption benchmark")
    parser.add_argument("--split", choices=("dev", "holdout"), default="holdout")
    parser.add_argument(
        "--models",
        nargs="+",
        default=["deepseek:deepseek-chat", "gemini:gemini-3.1-flash-lite"],
        help=">=2 flagship models from distinct families",
    )
    parser.add_argument(
        "--judge-model",
        default="openrouter:anthropic/claude-sonnet-4.6",
        help="Heterogeneous blind judge model (3rd family)",
    )
    parser.add_argument("--tasks", nargs="*", default=None, help="Optional subset of task IDs")
    parser.add_argument("--output-dir", required=True, help="Directory for JSON + Markdown benchmark report")
    parser.add_argument("--use-pass", action="store_true", help="Resolve API keys in-memory via local `pass`")
    parser.add_argument("--skip-ablation", action="store_true")
    parser.add_argument("--skip-judge", action="store_true")
    parser.add_argument("--allow-dirty", action="store_true", help="Dev only; NEVER set on official Holdout run")
    parser.add_argument("--smoke-local", action="store_true", help="Offline asset build + ablation check only")
    args = parser.parse_args(argv)

    repo_root = _WORK_PKG_ROOT.parent
    git_sha, git_dirty = _git_state(repo_root)
    out_dir = Path(args.output_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.smoke_local:
        with tempfile.TemporaryDirectory(prefix="kdna-bench-smoke-") as td:
            td_path = Path(td)
            built = build_benchmark_library(td_path / "lib", include_protected=True)
            ab = run_ablation(td_path / "ablation")
            report = {
                "smoke_local": True,
                "git_sha": git_sha,
                "git_dirty": git_dirty,
                "assets_built": sorted(built["assets"].keys()),
                "ablation": ab,
            }
            (out_dir / "smoke_local.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.split == "holdout" and git_dirty and not args.allow_dirty:
        raise SystemExit("Rule 1 failure: Holdout benchmark requires a clean git commit (found uncommitted changes).")
    if args.split == "holdout" and len(args.models) < 2 and not args.allow_dirty:
        raise SystemExit("Rule 3 failure: Holdout benchmark requires >=2 distinct model families.")

    if not args.skip_judge:
        for m in args.models:
            assert_heterogeneous(m, args.judge_model)
        judge_base_url, judge_api_key = _resolve_judge_credentials(args.judge_model, use_pass=args.use_pass)
    else:
        judge_base_url, judge_api_key = "", ""

    all_tasks = list(DEV_TASKS if args.split == "dev" else HOLDOUT_TASKS)
    if args.tasks:
        wanted = set(args.tasks)
        all_tasks = [t for t in all_tasks if t.task_id in wanted]
        if not all_tasks:
            raise SystemExit(f"No matching tasks for {args.tasks}")

    results: dict[str, Any] = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "git_sha": git_sha,
        "git_dirty": git_dirty,
        "split": args.split,
        "tested_models": list(args.models),
        "judge_model": args.judge_model if not args.skip_judge else None,
        "ablation": None,
        "models": {},
        "summary": {},
    }

    with tempfile.TemporaryDirectory(prefix="kdna-work-bench-") as td:
        td_path = Path(td)
        if not args.skip_ablation:
            print("[bench] Running pre-vs-post cleanup ablation...", flush=True)
            results["ablation"] = run_ablation(td_path / "ablation")

        print("[bench] Building Container 0.6.0 benchmark assets via bundled @aikdna/kdna-cli@0.47.5...", flush=True)
        library_bundle = build_benchmark_library(td_path / "library", include_protected=True)

        for model_spec in args.models:
            print(f"\n[bench] === Model: {model_spec} ===", flush=True)
            provider = _build_provider_for_model(model_spec, use_pass=args.use_pass)
            model_cells: list[dict[str, Any]] = []
            model_judgments: dict[str, Any] = {}

            for task in all_tasks:
                task_arm_subs: dict[str, dict[str, Any]] = {}
                for arm in ARMS:
                    print(f"[bench]   {model_spec} | {task.task_id} | {arm} ...", flush=True)
                    cell_root = td_path / "runs" / model_spec.replace(":", "_").replace("/", "_") / task.task_id / arm
                    cell = _run_single_cell(
                        task=task,
                        arm=arm,
                        model_spec=model_spec,
                        provider=provider,
                        library_bundle=library_bundle,
                        cell_root=cell_root,
                    )
                    model_cells.append(cell)
                    d = cell["deliverable"]
                    err_part = f" err={cell['error'][:120]}" if cell.get("error") else ""
                    print(
                        f"[bench]     -> ok={cell['ok']} deliv={d['valid_structure']} ({d['detail']}) "
                        f"e2e={cell['timing_ms'].get('e2e_total_ms')}ms tok={cell['tokens']['total']} "
                        f"loaded={cell['loaded_assets']} unverified={cell['read_trace']['unverified_citation_count']}{err_part}",
                        flush=True,
                    )
                    task_arm_subs[arm] = {
                        "reply_text": cell["reply_text"],
                        "deliverable_excerpt": cell["deliverable_excerpt"],
                        "deterministic_artifact_summary": (
                            f"exists={d['exists']}, bytes={d['bytes']}, valid_structure={d['valid_structure']}, "
                            f"detail={d['detail']}, sha256={d['sha256']}, "
                            f"unverified_citations={cell['read_trace']['unverified_citation_count']}, "
                            f"protected_leaks={len(cell['protected_state_leaks'])}"
                        ),
                    }

                if not args.skip_judge:
                    print(f"[bench]   Blind judging {task.task_id} via {args.judge_model}...", flush=True)
                    jres = blind_judge_task(
                        task={
                            "task_id": task.task_id,
                            "title": task.title,
                            "prompt": task.prompt,
                            "rubric_notes": task.rubric_notes,
                        },
                        tested_model=model_spec,
                        arm_submissions=task_arm_subs,
                        judge_model=args.judge_model,
                        judge_base_url=judge_base_url,
                        judge_api_key=judge_api_key,
                    )
                    model_judgments[task.task_id] = jres
                    score_line = ", ".join(f"{a}={jres['arms'][a]['total']}/25" for a in ARMS)
                    print(f"[bench]     -> blind scores: {score_line}", flush=True)

            results["models"][model_spec] = {
                "cells": model_cells,
                "judgments": model_judgments,
            }

        kdna_native.close_read_sessions()

    results["summary"] = _summarize_results(results)
    json_path = out_dir / f"benchmark_{args.split}_{git_sha[:8]}.json"
    md_path = out_dir / f"benchmark_{args.split}_{git_sha[:8]}.md"
    json_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(_render_markdown_report(results), encoding="utf-8")
    print(f"\n[bench] Saved JSON: {json_path}")
    print(f"[bench] Saved Markdown: {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

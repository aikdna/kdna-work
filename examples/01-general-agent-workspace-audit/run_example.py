#!/usr/bin/env python3
"""Example 1: General Agent Workspace Audit (No `.kdna` Mounted).

Proves KDNA Work operates as a solid general open-source Agent workstation with
zero `.kdna` files mounted (`judgment_selection="none"`):

  1. Copies `sample-project/` into an isolated temporary workspace.
  2. Starts KDNA Work's real `SessionManager` + `TurnEngine` in `Mode.INTERACTIVE`.
  3. Runs a multi-step autonomous turn:
       - `list_files` -> `read_file` across README.md, src/config.py, src/loader.py
       - `write_file` (`AUDIT_CHECKLIST.md`) -> gated by explicit approval ladder
       - `replace_in_file` (`src/config.py`, `src/loader.py`) -> gated by explicit approval ladder
  4. Prints the approval-ladder log, unified diff, turn checkpoint summary, and
     runs live Python verification assertions against the patched workspace.

Usage (deterministic zero-API-key replay, default):
    .venv/bin/python examples/01-general-agent-workspace-audit/run_example.py

Usage (live model / local Ollama):
    .venv/bin/python examples/01-general-agent-workspace-audit/run_example.py \\
        --mode live --model ollama:qwen3:8b
"""

from __future__ import annotations

import argparse
import asyncio
import difflib
import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_PROJECT = Path(__file__).resolve().parent / "sample-project"

# Ensure `coworker` package is importable when invoked from any working directory.
KDNA_WORK_PKG = REPO_ROOT / "kdna-work"
if str(KDNA_WORK_PKG) not in sys.path:
    sys.path.insert(0, str(KDNA_WORK_PKG))

from coworker.engine import ApprovalOutcome, PermissionRequest  # noqa: E402
from coworker.events import EventType  # noqa: E402
from coworker.permissions import Mode  # noqa: E402
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall  # noqa: E402
from coworker.server import SessionManager  # noqa: E402
from coworker.turn_checkpoints import list_turn_checkpoints  # noqa: E402

AUDIT_PROMPT = (
    "Inspect every file in this workspace (README.md and src/). "
    "Identify concrete security, correctness, and doc-vs-code defects. "
    "Write a structured AUDIT_CHECKLIST.md summarizing your findings, then apply minimal "
    "patches to fix every confirmed defect in src/config.py and src/loader.py."
)

AUDIT_CHECKLIST_MD = """# Workspace Audit Checklist

- **Mode**: General Agent Workstation (`judgment_selection="none"`, zero `.kdna` mounted)
- **Scope**: `README.md`, `src/config.py`, `src/loader.py`

| ID | Severity | File | Defect | Planned Fix |
| :--- | :--- | :--- | :--- | :--- |
| F1 | High (Security) | `src/loader.py` | `load_report()` joins `report_name` directly with `os.path.join` without verifying containment under `base_dir` (path traversal). | Resolve both paths and raise `ValueError` unless `target.is_relative_to(base_root)`. |
| F2 | Medium (Contract) | `src/config.py` | `README.md` documents `STRICT_MODE=1`, whereas `load_config()` reads `ENABLE_STRICT`. | Read `STRICT_MODE` (matching `README.md`). |
| F3 | Medium (Correctness) | `src/loader.py` | `summarize_scores([])` raises `ZeroDivisionError` / `ValueError` on empty lists. | Return explicit zero-safe summary `{count: 0.0, average: 0.0, min: 0.0, max: 0.0}` when empty. |
"""


class DeterministicAuditProvider(ProviderClient):
    """Deterministic multi-step tool-calling replay requiring zero API keys."""

    def __init__(self) -> None:
        self._step = 0
        self._script = [
            AssistantTurn(
                text="",
                tool_calls=[ToolCall("c1", "list_files", {"path": ".", "recursive": True})],
                finish_reason="tool_calls",
            ),
            AssistantTurn(
                text="",
                tool_calls=[
                    ToolCall("c2", "read_file", {"path": "README.md"}),
                    ToolCall("c3", "read_file", {"path": "src/config.py"}),
                    ToolCall("c4", "read_file", {"path": "src/loader.py"}),
                ],
                finish_reason="tool_calls",
            ),
            AssistantTurn(
                text="",
                tool_calls=[
                    ToolCall(
                        "c5",
                        "write_file",
                        {"path": "AUDIT_CHECKLIST.md", "content": AUDIT_CHECKLIST_MD, "overwrite": True},
                    ),
                ],
                finish_reason="tool_calls",
            ),
            AssistantTurn(
                text="",
                tool_calls=[
                    ToolCall(
                        "c6",
                        "replace_in_file",
                        {
                            "path": "src/config.py",
                            "old": (
                                '    # BUG (doc-vs-code drift): README documents STRICT_MODE, not ENABLE_STRICT.\n'
                                '    strict_raw = source.get("ENABLE_STRICT", "0").strip().lower()'
                            ),
                            "new": '    strict_raw = source.get("STRICT_MODE", "0").strip().lower()',
                            "expected_replacements": 1,
                        },
                    ),
                    ToolCall(
                        "c7",
                        "replace_in_file",
                        {
                            "path": "src/loader.py",
                            "old": (
                                'def load_report(base_dir: Path, report_name: str) -> str:\n'
                                '    """Read a UTF-8 report file located inside ``base_dir``."""\n'
                                '    # BUG (path traversal): blindly joins caller-supplied report_name without containment check.\n'
                                '    target = os.path.join(str(base_dir), report_name)\n'
                                '    return Path(target).read_text(encoding="utf-8")\n'
                                '\n'
                                '\n'
                                'def summarize_scores(scores: list[float]) -> dict[str, float]:\n'
                                '    """Return count, average, min, and max for a list of numeric scores."""\n'
                                '    # BUG (empty-input crash): ZeroDivisionError / ValueError when scores is empty.\n'
                                '    return {\n'
                                '        "count": float(len(scores)),\n'
                                '        "average": sum(scores) / len(scores),\n'
                                '        "min": min(scores),\n'
                                '        "max": max(scores),\n'
                                '    }'
                            ),
                            "new": (
                                'def load_report(base_dir: Path, report_name: str) -> str:\n'
                                '    """Read a UTF-8 report file strictly contained inside ``base_dir``."""\n'
                                '    base_root = Path(base_dir).resolve()\n'
                                '    target = (base_root / report_name).resolve()\n'
                                '    if not target.is_relative_to(base_root):\n'
                                '        raise ValueError(f"Refusing path outside workspace root: {report_name}")\n'
                                '    return target.read_text(encoding="utf-8")\n'
                                '\n'
                                '\n'
                                'def summarize_scores(scores: list[float]) -> dict[str, float]:\n'
                                '    """Return count, average, min, and max for a list of numeric scores."""\n'
                                '    if not scores:\n'
                                '        return {"count": 0.0, "average": 0.0, "min": 0.0, "max": 0.0}\n'
                                '    return {\n'
                                '        "count": float(len(scores)),\n'
                                '        "average": sum(scores) / len(scores),\n'
                                '        "min": min(scores),\n'
                                '        "max": max(scores),\n'
                                '    }'
                            ),
                            "expected_replacements": 1,
                        },
                    ),
                ],
                finish_reason="tool_calls",
            ),
            AssistantTurn(
                text=(
                    "Workspace audit complete (zero .kdna mounted). "
                    "Wrote AUDIT_CHECKLIST.md and patched F1 (path traversal guard in src/loader.py), "
                    "F2 (STRICT_MODE alignment in src/config.py), and F3 (empty-input guard in summarize_scores)."
                ),
                finish_reason="stop",
            ),
        ]

    def capabilities(self, model: str) -> ModelCapabilities:
        return ModelCapabilities(streaming=False, tool_calling=True)

    def complete(self, *, model: str, messages: list[dict[str, Any]], tools=None, **settings) -> AssistantTurn:
        if self._step >= len(self._script):
            return AssistantTurn(text="Done.", finish_reason="stop")
        turn = self._script[self._step]
        self._step += 1
        return turn


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(name, None)
    return mod


def _verify_patched_project(workspace: Path) -> None:
    cfg_mod = _load_module(workspace / "src" / "config.py", "patched_config")
    cfg = cfg_mod.load_config({"STRICT_MODE": "1", "MAX_ROWS": "250"})
    assert cfg.strict_mode is True and cfg.max_rows == 250, cfg

    loader_mod = _load_module(workspace / "src" / "loader.py", "patched_loader")
    assert loader_mod.summarize_scores([]) == {"count": 0.0, "average": 0.0, "min": 0.0, "max": 0.0}
    assert loader_mod.summarize_scores([10.0, 20.0])["average"] == 15.0

    reports = workspace / "reports"
    reports.mkdir(exist_ok=True)
    (reports / "q1.txt").write_text("ok", encoding="utf-8")
    assert loader_mod.load_report(reports, "q1.txt") == "ok"
    try:
        loader_mod.load_report(reports, "../README.md")
    except ValueError:
        pass
    else:
        raise AssertionError("Expected path traversal attempt to raise ValueError")


async def run_workflow(mode: str, model: str) -> int:
    with tempfile.TemporaryDirectory(prefix="kdna-work-ex1-") as tmp:
        root = Path(tmp)
        workspace = root / "workspace"
        state_dir = root / "state"
        shutil.copytree(SAMPLE_PROJECT, workspace)

        before_contents = {
            rel: (workspace / rel).read_text(encoding="utf-8")
            for rel in ("src/config.py", "src/loader.py")
        }

        prev_state_dir = os.environ.get("COWORKER_STATE_DIR")
        os.environ["COWORKER_STATE_DIR"] = str(state_dir)
        mgr: SessionManager | None = None
        try:
            provider = DeterministicAuditProvider() if mode == "replay" else None
            mgr = SessionManager(
                workspace=workspace,
                data_dir=state_dir,
                provider=provider,
                model=model,
            )
            mgr._maybe_autotitle = lambda *_: None

            # Verify zero host ~/.kdnawork/state pollution: recovery & memory stay inside state_dir.
            resolved_state = state_dir.resolve()
            assert mgr.recovery.root.resolve().is_relative_to(resolved_state), (
                f"Recovery root escaped temp state_dir: {mgr.recovery.root}"
            )
            assert mgr.personal_memory_store._root.resolve().is_relative_to(resolved_state), (
                f"Personal memory root escaped temp state_dir: {mgr.personal_memory_store._root}"
            )

            session_id = "example-01-general-audit"
            engine = mgr.get_engine(session_id, agent="code", workspace=str(workspace))
            engine.permissions.mode = Mode.INTERACTIVE

            approvals: list[dict[str, Any]] = []

            async def approval_ladder(req: PermissionRequest) -> ApprovalOutcome:
                approvals.append(
                    {
                        "tool": req.tool_name,
                        "risk": getattr(req.metadata, "risk_level", None) or req.reason or "write",
                        "path": (req.arguments or {}).get("path", ""),
                        "decision": "ONCE",
                    }
                )
                return ApprovalOutcome.ONCE

            engine.approver = approval_ladder

            tool_calls_seen: list[str] = []
            turn_end_data: dict[str, Any] = {}
            final_text = ""

            async for event in engine.run(AUDIT_PROMPT, judgment_selection="none"):
                if event.type is EventType.TOOL_STARTED:
                    tool_calls_seen.append(str(event.data.get("name") or ""))
                elif event.type is EventType.ASSISTANT_DELTA:
                    final_text += str(event.data.get("text") or "")
                elif event.type is EventType.ASSISTANT_MESSAGE and event.data.get("text"):
                    final_text = str(event.data.get("text") or "")
                elif event.type is EventType.TURN_END:
                    turn_end_data = dict(event.data or {})

            read_trace = turn_end_data.get("read_trace") or {}
            assert read_trace.get("mode") == "none", f"Expected judgment mode 'none', got: {read_trace}"
            assert read_trace.get("assets") == [], f"Expected zero mounted .kdna assets, got: {read_trace}"
            assert (workspace / "AUDIT_CHECKLIST.md").is_file(), "AUDIT_CHECKLIST.md was not created"
            assert len(approvals) >= 1, f"Expected write operations to hit approval ladder, got: {approvals}"

            checkpoints_payload = list_turn_checkpoints(mgr.recovery, session_id=session_id)
            checkpoints = list(checkpoints_payload.get("checkpoints") or [])
            assert checkpoints_payload.get("ok") is True and len(checkpoints) >= 1, checkpoints_payload

            if mode == "replay":
                assert len(approvals) >= 3, f"Expected 3 replay writes on approval ladder, got: {approvals}"
                _verify_patched_project(workspace)

            # Print transparent execution receipt
            print("=" * 72)
            print("KDNA Work Example 1 — General Agent Workspace Audit (No .kdna Mounted)")
            print("=" * 72)
            print(f"Execution mode       : {mode} ({model})")
            print(f"Mounted .kdna assets : {read_trace.get('assets')} (mode={read_trace.get('mode')})")
            print(f"Isolated state root  : {resolved_state} (zero host state touched)")
            print(f"Turn status          : {turn_end_data.get('status')}")
            print(f"Tool steps executed  : {', '.join(tool_calls_seen)}")
            print("\n[Approval Ladder Log]")
            for idx, item in enumerate(approvals, start=1):
                print(f"  {idx}. tool={item['tool']} risk={item['risk']} path={item['path']} -> {item['decision']}")

            print("\n[Turn Checkpoint Summary]")
            for cp in checkpoints:
                print(
                    f"  id={cp.get('turn_checkpoint_id')} turn={cp.get('turn_index')} "
                    f"file_count={cp.get('file_count')} restorable={cp.get('restorable')} "
                    "(stored under temp recovery/)"
                )

            print("\n[Generated AUDIT_CHECKLIST.md]")
            print((workspace / "AUDIT_CHECKLIST.md").read_text(encoding="utf-8").strip())

            print("\n[Unified Diff of Applied Patches]")
            for rel, old_text in before_contents.items():
                new_text = (workspace / rel).read_text(encoding="utf-8")
                diff = "".join(
                    difflib.unified_diff(
                        old_text.splitlines(keepends=True),
                        new_text.splitlines(keepends=True),
                        fromfile=f"a/{rel}",
                        tofile=f"b/{rel}",
                    )
                )
                if diff:
                    print(diff.rstrip())

            print("\n[Post-Patch Verification]")
            if mode == "replay":
                print("  PASS: STRICT_MODE=1 honored, empty scores guarded, path traversal rejected.")
            else:
                print("  LIVE MODE: AUDIT_CHECKLIST.md created and workspace writes verified via approval ladder.")
            if final_text.strip():
                print(f"\n[Agent Final Summary]\n  {final_text.strip()}")
        finally:
            if mgr is not None:
                await mgr.aclose()
            if prev_state_dir is None:
                os.environ.pop("COWORKER_STATE_DIR", None)
            else:
                os.environ["COWORKER_STATE_DIR"] = prev_state_dir
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="KDNA Work Example 1: General Agent Workspace Audit (No .kdna)")
    parser.add_argument("--mode", choices=("replay", "live"), default="replay", help="replay (no API key) or live")
    parser.add_argument("--model", default="local:deterministic-replay", help="Model id when using --mode live")
    args = parser.parse_args()
    if args.mode == "live" and args.model == "local:deterministic-replay":
        parser.error("--mode live requires an explicit --model (for example: ollama:qwen3:8b)")
    return asyncio.run(run_workflow(args.mode, args.model))


if __name__ == "__main__":
    raise SystemExit(main())

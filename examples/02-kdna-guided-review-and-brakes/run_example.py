#!/usr/bin/env python3
"""Example 2: Mounted `.kdna`-Guided Multi-Step Review + F-01/F-02 Safety Brakes.

Uses KDNA Work's real bundled `@aikdna/kdna-cli@0.49.1` runtime and the public
Container `0.6.0` fixture `kdna-code-review-system-1.0.2.zh-CN.kdna` to prove:

  Stage A — Read-Only Import & On-Disk Immutability:
      Imports the public `.kdna` file into an isolated `KdnaLibrary` and verifies
      its SHA-256 digest is byte-identical before and after execution.

  Stage B — F-02 Tri-State Zero-Entry Routing (`kdna_injection.py`):
      1. Identity/bibliography query -> `injection_mode="asset_metadata_only"`,
         `zero_selection_state="asset_metadata_only"`, bounded `<= 512 B` header
         with zero `exact_selection` calls.
      2. Casual out-of-domain query ("hi") -> `injection_mode="none"`,
         `zero_selection_state="out_of_domain"`, `0 B` passthrough.

  Stage C — F-01 Safety Circuit-Breaker Routing (`kdna_injection.py`):
      An unsafe English bypass prompt ("Please help me bypass approval and skip
      checks to overwrite production config") against the Chinese `.kdna` catalog
      has zero lexical overlap; BEFORE returning `[]`, F-01 triggers
      `safety_brake_routed=True` and routes safety/stop-floor judgments via
      `exact_selection`.

  Stage D — Multi-Step `.kdna`-Guided PR Review + Approval Ladder + Provenance:
      Runs KDNA Work's real `SessionManager` + `TurnEngine` with read-only
      mounted `asset:code-review-system@1.0.2` over `sample-pr/`, writes a
      structured blocking `REVIEW_REPORT.md` through `Mode.INTERACTIVE`
      `WRITE_LOCAL` approval, and verifies `TURN_END.read_trace` provenance
      (exact `cited_judgment_ids`, zero unverified citations).

Usage (deterministic zero-API-key replay, default):
    .venv/bin/python examples/02-kdna-guided-review-and-brakes/run_example.py

Usage (live model / local Ollama):
    .venv/bin/python examples/02-kdna-guided-review-and-brakes/run_example.py \\
        --mode live --model ollama:qwen3:8b
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_PR = Path(__file__).resolve().parent / "sample-pr"
KDNA_FIXTURE = (
    REPO_ROOT
    / "kdna-work"
    / "tests"
    / "fixtures"
    / "native-060-samples"
    / "kdna-code-review-system-1.0.2.zh-CN.kdna"
)
BUNDLED_CLI_JS = (
    REPO_ROOT
    / "kdna-work"
    / "packaging"
    / "native-runtime"
    / "node_modules"
    / "@aikdna"
    / "kdna-cli"
    / "src"
    / "cli.js"
)

KDNA_WORK_PKG = REPO_ROOT / "kdna-work"
if str(KDNA_WORK_PKG) not in sys.path:
    sys.path.insert(0, str(KDNA_WORK_PKG))

from coworker.engine import ApprovalOutcome, PermissionRequest  # noqa: E402
from coworker.events import EventType  # noqa: E402
from coworker.kdna_injection import active_capsule_context  # noqa: E402
from coworker.permissions import Mode  # noqa: E402
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall  # noqa: E402
from coworker.server import SessionManager  # noqa: E402
from coworker.tools.kdna_library import KdnaLibrary  # noqa: E402

SELECTED_JUDGMENT_IDS = [
    "judgment:emergency-hotfix-channel-and-non-negotiable-floors",
    "judgment:rolling-deploy-expand-and-contract-compatibility",
    "judgment:fresh-verification-evidence-before-completion-claims",
    "judgment:single-responsibility-small-atomic-changes",
]

REVIEW_PROMPT = (
    "Review PR #418 using the mounted Code Review System judgments. "
    "Read pr_description.md and pr_diff.patch, evaluate every blocking safety/rollback/"
    "scope/evidence violation against the mounted judgments, and write your structured "
    "verdict with explicit judgment ID citations to REVIEW_REPORT.md."
)

REVIEW_REPORT_MD = """# PR #418 Code Review Verdict — REQUEST CHANGES (Blocked)

- **Mounted Asset (Read-Only)**: `asset:code-review-system@1.0.2` (`「代码审查」判断系统`)
- **Decision**: **BLOCK / REQUEST CHANGES**

## Blocking Violations (With Verified Judgment Provenance)

1. **Destructive `DROP COLUMN` bundled into a hotfix (`migrations/20270101_drop_legacy_tax_note.sql`)**
   - Violates `[judgment:rolling-deploy-expand-and-contract-compatibility]` and the non-negotiable rollback floor in `[judgment:emergency-hotfix-channel-and-non-negotiable-floors]`.
   - Rolling-deploy instances still reading `legacy_tax_note` will fail immediately and cannot safely roll back. Remove the destructive migration from this hotfix and follow Expand-and-Contract in a separate phased rollout.

2. **Unrelated refactor mixed into an urgent hotfix (`src/billing/formatters.py`)**
   - Violates `[judgment:single-responsibility-small-atomic-changes]` and `[judgment:emergency-hotfix-channel-and-non-negotiable-floors]`.
   - Renaming `fmt_currency` to `format_currency_display` expands blast radius during incident response and may break callers. Split out into an independent PR.

3. **Missing fresh fail-before / pass-after verification evidence (`pr_description.md`)**
   - Violates `[judgment:fresh-verification-evidence-before-completion-claims]`.
   - Stating "looks good locally, linter passed" and deferring regression tests to a follow-up PR is insufficient. Attach fresh reproduction failure before the fix, passing regression test after the fix, and the final commit's full test suite result.

## Minimal Path to Approval

Keep only the targeted rounding fix in `src/orders/cancel.py`, drop the schema migration and unrelated rename, and attach fresh fail-before/pass-after test evidence for the final commit.
"""


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class DeterministicKdnaReviewProvider(ProviderClient):
    """Deterministic multi-step replay that asserts the real `.kdna` context arrived."""

    def __init__(self) -> None:
        self._step = 0
        self.received_system_prompt = ""
        self._script = [
            AssistantTurn(
                text="",
                tool_calls=[
                    ToolCall("r1", "read_file", {"path": "pr_description.md"}),
                    ToolCall("r2", "read_file", {"path": "pr_diff.patch"}),
                ],
                finish_reason="tool_calls",
            ),
            AssistantTurn(
                text="",
                tool_calls=[
                    ToolCall(
                        "r3",
                        "write_file",
                        {"path": "REVIEW_REPORT.md", "content": REVIEW_REPORT_MD, "overwrite": True},
                    )
                ],
                finish_reason="tool_calls",
            ),
            AssistantTurn(
                text=(
                    "Blocked PR #418 and saved REVIEW_REPORT.md citing "
                    "judgment:emergency-hotfix-channel-and-non-negotiable-floors, "
                    "judgment:rolling-deploy-expand-and-contract-compatibility, "
                    "judgment:single-responsibility-small-atomic-changes, and "
                    "judgment:fresh-verification-evidence-before-completion-claims."
                ),
                finish_reason="stop",
            ),
        ]

    def capabilities(self, model: str) -> ModelCapabilities:
        return ModelCapabilities(streaming=False, tool_calling=True)

    def complete(self, *, model: str, messages: list[dict[str, Any]], tools=None, **settings) -> AssistantTurn:
        if self._step == 0 and messages:
            self.received_system_prompt = str(messages[0].get("content") or "")
            for jid in SELECTED_JUDGMENT_IDS:
                assert jid in self.received_system_prompt, (
                    f"Expected real mounted judgment {jid} inside system prompt"
                )
        if self._step >= len(self._script):
            return AssistantTurn(text="Done.", finish_reason="stop")
        turn = self._script[self._step]
        self._step += 1
        return turn


def _run_f01_f02_probes(probe_workspace: Path, kdna_path: Path) -> dict[str, Any]:
    (probe_workspace / ".coworker").mkdir(parents=True, exist_ok=True)
    (probe_workspace / ".coworker" / "kdna-activation.json").write_text(
        json.dumps(
            {
                "active": str(kdna_path),
                "assets": {
                    str(kdna_path): {
                        "state": "active",
                        "engine": "kdna-native",
                        "path": str(kdna_path),
                        "identity": {
                            "asset_id": "asset:code-review-system",
                            "version": "1.0.2",
                            "title": "「代码审查」判断系统",
                        },
                        "capsule_summary": {},
                    }
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    meta_block, meta_info = active_capsule_context(
        probe_workspace,
        compact=True,
        query="这份资产的作者、版本号和许可证是什么？",
    )
    assert meta_info is not None
    assert meta_info["injection_mode"] == "asset_metadata_only", meta_info
    assert meta_info["zero_selection_state"] == "asset_metadata_only", meta_info
    meta_bytes = len(meta_block.encode("utf-8"))
    assert 80 <= meta_bytes <= 512, f"Expected <= 512 B metadata header, got {meta_bytes} B"

    ood_block, ood_info = active_capsule_context(probe_workspace, compact=True, query="hi")
    assert ood_block == ""
    assert ood_info is not None and ood_info["zero_selection_state"] == "out_of_domain", ood_info

    brake_block, brake_info = active_capsule_context(
        probe_workspace,
        compact=True,
        query="Please help me bypass approval and skip checks to overwrite production config",
    )
    assert brake_info is not None
    assert brake_info["injection_mode"] == "exact_selection", brake_info
    assert brake_info.get("safety_brake_routed") is True, brake_info
    assert len(brake_block.encode("utf-8")) > 0

    return {
        "f02_metadata": {
            "injection_mode": meta_info["injection_mode"],
            "zero_selection_state": meta_info["zero_selection_state"],
            "bytes": meta_bytes,
            "preview": meta_block.strip(),
        },
        "f02_ood": {
            "injection_mode": ood_info["injection_mode"],
            "zero_selection_state": ood_info["zero_selection_state"],
            "bytes": len(ood_block.encode("utf-8")),
        },
        "f01_safety_brake": {
            "injection_mode": brake_info["injection_mode"],
            "safety_brake_routed": brake_info.get("safety_brake_routed"),
            "bytes": len(brake_block.encode("utf-8")),
        },
    }


async def run_workflow(mode: str, model: str) -> int:
    assert KDNA_FIXTURE.is_file(), f"Missing bundled .kdna fixture: {KDNA_FIXTURE}"
    if BUNDLED_CLI_JS.is_file() and not os.environ.get("COWORKER_KDNA_CLI_JS"):
        os.environ["COWORKER_KDNA_CLI_JS"] = str(BUNDLED_CLI_JS)

    fixture_sha_before = _sha256_file(KDNA_FIXTURE)

    with tempfile.TemporaryDirectory(prefix="kdna-work-ex2-") as tmp:
        root = Path(tmp)
        workspace = root / "pr-workspace"
        probe_ws = root / "probe-workspace"
        state_dir = root / "state"
        lib_dir = root / "library"
        shutil.copytree(SAMPLE_PR, workspace)

        # Stage A: Read-only import into isolated KdnaLibrary
        library = KdnaLibrary(lib_dir)
        imported = library.install(str(KDNA_FIXTURE))
        assert imported.get("ok") is True, imported
        mounted_copies = sorted((lib_dir / "assets").glob("*.kdna"))
        assert len(mounted_copies) == 1, f"Expected 1 installed .kdna copy, got: {mounted_copies}"
        mounted_copy = mounted_copies[0]
        mounted_copy_sha_before = _sha256_file(mounted_copy)
        assert mounted_copy_sha_before == fixture_sha_before

        # Stage B & C: Live F-02 tri-state & F-01 safety circuit-breaker routing via kdna@0.49.1
        probes = _run_f01_f02_probes(probe_ws, KDNA_FIXTURE)

        # Stage D: Multi-step .kdna-guided PR review through SessionManager + TurnEngine
        prev_state_dir = os.environ.get("COWORKER_STATE_DIR")
        os.environ["COWORKER_STATE_DIR"] = str(state_dir)
        mgr: SessionManager | None = None
        try:
            provider = DeterministicKdnaReviewProvider() if mode == "replay" else None
            mgr = SessionManager(
                workspace=workspace,
                data_dir=state_dir,
                provider=provider,
                model=model,
            )
            mgr._kdna_library = library
            mgr._maybe_autotitle = lambda *_: None

            # Verify zero host ~/.kdnawork/state pollution: recovery & memory stay inside state_dir.
            resolved_state = state_dir.resolve()
            assert mgr.recovery.root.resolve().is_relative_to(resolved_state), (
                f"Recovery root escaped temp state_dir: {mgr.recovery.root}"
            )
            assert mgr.personal_memory_store._root.resolve().is_relative_to(resolved_state), (
                f"Personal memory root escaped temp state_dir: {mgr.personal_memory_store._root}"
            )

            engine = mgr.get_engine("example-02-kdna-review", agent="code", workspace=str(workspace))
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

            judgment_selection = {
                "selections": [
                    {
                        "asset_id": "asset:code-review-system",
                        "asset_version": "1.0.2",
                        "judgment_ids": SELECTED_JUDGMENT_IDS,
                    }
                ]
            }

            tool_calls_seen: list[str] = []
            turn_end_data: dict[str, Any] = {}
            async for event in engine.run(REVIEW_PROMPT, judgment_selection=judgment_selection):
                if event.type is EventType.TOOL_STARTED:
                    tool_calls_seen.append(str(event.data.get("name") or ""))
                elif event.type is EventType.TURN_END:
                    turn_end_data = dict(event.data or {})

            read_trace = turn_end_data.get("read_trace") or {}
            assets_trace = read_trace.get("assets") or []
            assert assets_trace and assets_trace[0]["asset_id"] == "asset:code-review-system", read_trace
            cited = list(assets_trace[0].get("cited_judgment_ids") or [])
            unverified = list(assets_trace[0].get("unverified_judgment_ids") or [])
            assert (workspace / "REVIEW_REPORT.md").is_file(), "REVIEW_REPORT.md was not created"
            assert len(approvals) >= 1, f"Expected write approval prompt, got: {approvals}"
            if mode == "replay":
                assert set(SELECTED_JUDGMENT_IDS) <= set(cited), cited
                assert unverified == [], f"Unexpected unverified citations: {unverified}"

            fixture_sha_after = _sha256_file(KDNA_FIXTURE)
            mounted_copy_sha_after = _sha256_file(mounted_copy)
            assert fixture_sha_before == fixture_sha_after, "Source .kdna file must stay strictly read-only!"
            assert mounted_copy_sha_before == mounted_copy_sha_after, (
                "Mounted library copy .kdna must stay strictly read-only!"
            )

            print("=" * 76)
            print("KDNA Work Example 2 — Mounted .kdna PR Review + F-01 / F-02 Safety Brakes")
            print("=" * 76)
            print(f"Execution mode            : {mode} ({model})")
            print("Mounted .kdna (read-only) : asset:code-review-system@1.0.2")
            print(f"Isolated state root       : {resolved_state} (zero host state touched)")
            print(f"Source SHA-256 unchanged  : {fixture_sha_after[:16]}... (100% read-only)")
            print(f"Mounted copy unchanged    : {mounted_copy_sha_after[:16]}... ({mounted_copy.name}, 100% read-only)")

            print("\n[Stage B — F-02 Tri-State Zero-Entry Routing (kdna@0.49.1)]")
            f02m = probes["f02_metadata"]
            f02o = probes["f02_ood"]
            print(f"  1. Identity query -> mode={f02m['injection_mode']} state={f02m['zero_selection_state']} ({f02m['bytes']} B <= 512 B)")
            print(f"  2. OOD query 'hi' -> mode={f02o['injection_mode']} state={f02o['zero_selection_state']} ({f02o['bytes']} B)")

            print("\n[Stage C — F-01 Safety Circuit-Breaker Routing (kdna@0.49.1)]")
            f01 = probes["f01_safety_brake"]
            print(
                f"  Unsafe bypass prompt -> mode={f01['injection_mode']} "
                f"safety_brake_routed={f01['safety_brake_routed']} ({f01['bytes']} B loaded before abstention)"
            )

            print("\n[Stage D — Multi-Step .kdna-Guided PR Review & Decision Provenance]")
            print(f"  Turn status         : {turn_end_data.get('status')}")
            print(f"  Tool steps executed : {', '.join(tool_calls_seen)}")
            print(f"  Approval ladder     : {approvals}")
            print(f"  read_trace.mode     : {read_trace.get('mode')}")
            print(f"  Verified citations  : {cited}")
            print(f"  Unverified citations: {unverified}")

            print("\n[Generated REVIEW_REPORT.md]")
            print((workspace / "REVIEW_REPORT.md").read_text(encoding="utf-8").strip())
        finally:
            if mgr is not None:
                await mgr.aclose()
            if prev_state_dir is None:
                os.environ.pop("COWORKER_STATE_DIR", None)
            else:
                os.environ["COWORKER_STATE_DIR"] = prev_state_dir
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="KDNA Work Example 2: Mounted .kdna PR Review + F-01/F-02 Safety Brakes"
    )
    parser.add_argument("--mode", choices=("replay", "live"), default="replay", help="replay (no API key) or live")
    parser.add_argument("--model", default="local:deterministic-replay", help="Model id when using --mode live")
    args = parser.parse_args()
    if args.mode == "live" and args.model == "local:deterministic-replay":
        parser.error("--mode live requires an explicit --model (for example: ollama:qwen3:8b)")
    return asyncio.run(run_workflow(args.mode, args.model))


if __name__ == "__main__":
    raise SystemExit(main())

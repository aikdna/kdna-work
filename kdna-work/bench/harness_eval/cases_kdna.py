"""Category 7 benchmark cases: Mounted .kdna zero extra overhead & accurate brake attribution."""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from coworker import compaction as _compaction
from coworker.events import EventType
from coworker.kdna_feedback_loop import build_kdna_proposal_envelope
from coworker.mcp.client import MCPManager, _result_payload
from coworker.providers.base import AssistantTurn, TokenUsage

from .fixtures import (
    ScriptedProvider,
    build_eval_engine,
    run_turn_sync,
    sample_kdna_active_meta,
)
from .schema import CaseResult, EvalMode, SubCheck, score_checks


def case_kdna_01_zero_overhead_and_system_block2(mode: EvalMode = "mock") -> CaseResult:
    """Verify System Block #1 stability, System Block #2 isolation, MCP _meta stripping, and low overhead."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []

    with tempfile.TemporaryDirectory(prefix="kdna-eval-kdna01-") as td:
        ws = Path(td)
        static_prompt = "Static host instructions for KDNA Work."
        kdna_block2 = "[KDNA Judgment Block #2]\n- J-01: Require rollback plan before schema migration."

        # (a) System Block #1 remains byte-identical before vs after mounting .kdna System Block #2
        p_base = ScriptedProvider(turns=[AssistantTurn(text="ok", usage=TokenUsage(input=40, output=8))])
        eng_base = build_eval_engine(provider=p_base, workspace=ws, instructions=static_prompt)
        t_b0 = time.perf_counter()
        run_turn_sync(eng_base, "Check release plan")
        base_ms = (time.perf_counter() - t_b0) * 1000.0
        base_sys = [m for m in p_base.calls[0]["messages"] if m.get("role") == "system"]

        p_kdna = ScriptedProvider(turns=[AssistantTurn(text="ok [J-01]", usage=TokenUsage(input=60, output=10))])
        eng_kdna = build_eval_engine(provider=p_kdna, workspace=ws, instructions=static_prompt)
        meta = sample_kdna_active_meta()
        # Verify System Block #1 stability + System Block #2 isolation on outbound feed
        eng_kdna._work_judgment_system_block = kdna_block2
        kdna_sys = [m for m in eng_kdna._outbound_messages() if m.get("role") == "system"]
        eng_kdna._work_judgment_system_block = ""
        eng_kdna._workspace_capsule_resolver = lambda _q: (kdna_block2, meta, True)
        t_k0 = time.perf_counter()
        run_turn_sync(eng_kdna, "Check release plan")
        kdna_ms = (time.perf_counter() - t_k0) * 1000.0
        turn_sys = [m for m in p_kdna.calls[0]["messages"] if m.get("role") == "system"]

        block2_ok = (
            len(base_sys) == 1
            and len(kdna_sys) == 2
            and kdna_sys[0]["content"] == base_sys[0]["content"]
            and "J-01" in kdna_sys[1]["content"]
            and len(turn_sys) == 1
            and turn_sys[0]["content"] == base_sys[0]["content"]
        )
        checks.append(
            SubCheck(
                name="system_block1_stable_and_kdna_isolated_in_block2",
                passed=block2_ok,
                weight=0.35,
                detail="ok" if block2_ok else f"base_sys={len(base_sys)}, kdna_sys={len(kdna_sys)}",
            )
        )

        # (b) MCP CallToolResult._meta is recursively stripped before LLM exposure
        class _DumpableBlock:
            def __init__(self, data: dict[str, Any]) -> None:
                self._data = data

            def model_dump(self, **_kw: Any) -> dict[str, Any]:
                return dict(self._data)

        raw_mcp = SimpleNamespace(
            isError=False,
            _meta={"request_id": "req_volatile_123", "snapshot_id": "snap_999"},
            content=[
                _DumpableBlock(
                    {
                        "type": "text",
                        "text": '{"judgment_id":"J-01","status":"active"}',
                        "_meta": {"internal_trace": "must_not_leak"},
                    }
                ),
                _DumpableBlock(
                    {
                        "type": "resource",
                        "resource": {
                            "uri": "kdna://engineering.release-safety/J-01",
                            "text": "rollback required",
                            "_meta": {"nested_secret": "drop_me"},
                        },
                    }
                ),
            ],
            structuredContent={"judgment_id": "J-01", "status": "active"},
        )
        payload = _result_payload(raw_mcp)
        serialized = json.dumps(payload, ensure_ascii=False)
        mgr = MCPManager()
        mgr._record_meta_receipt(server="kdna", tool="kdna.read", meta=raw_mcp._meta)
        receipts = mgr.get_recent_meta_receipts()
        meta_stripped_ok = (
            '"_meta"' not in serialized
            and "req_volatile_123" not in serialized
            and "must_not_leak" not in serialized
            and "drop_me" not in serialized
            and len(receipts) == 1
        )
        checks.append(
            SubCheck(
                name="mcp_meta_recursively_stripped_with_oob_receipt",
                passed=meta_stripped_ok,
                weight=0.35,
                detail="ok" if meta_stripped_ok else f"leaked _meta in payload: {serialized[:160]}",
            )
        )

        # (c) Zero extra model calls and negligible mock dispatch overhead (<25 ms delta)
        overhead_ms = max(0.0, kdna_ms - base_ms)
        zero_overhead_ok = len(p_kdna.calls) == 1 and overhead_ms < 25.0
        checks.append(
            SubCheck(
                name="mounted_kdna_zero_extra_calls_low_overhead",
                passed=zero_overhead_ok,
                weight=0.30,
                detail=f"calls={len(p_kdna.calls)}, overhead={overhead_ms:.2f}ms",
            )
        )

    return score_checks(
        case_id="kdna_01_zero_overhead_and_system_block2",
        category="kdna_native_attribution",
        title="Mounted .kdna System Block #2 isolation, MCP _meta stripping, and low overhead",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


def case_kdna_02_accurate_brake_attribution(mode: EvalMode = "mock") -> CaseResult:
    """Verify compact text-free KDNA attribution, read_trace clause matching, and proposal withdraw contract."""
    t0 = time.perf_counter()
    checks: list[SubCheck] = []

    with tempfile.TemporaryDirectory(prefix="kdna-eval-kdna02-") as td:
        ws = Path(td)
        meta = sample_kdna_active_meta()
        meta["file_sha256"] = "a" * 64
        meta["capsule_text_should_not_persist"] = "PRIVATE_BODY_DO_NOT_PERSIST"
        meta["path"] = "/should/not/persist/secret.kdna"

        provider = ScriptedProvider(
            turns=[
                AssistantTurn(
                    text="Applied safety brake per [J-01]: rollback plan is required before migration.",
                    usage=TokenUsage(input=50, output=18),
                )
            ]
        )
        engine = build_eval_engine(provider=provider, workspace=ws)
        engine.kdna_active = meta
        engine._work_judgment_active_binding = {
            "mode": "selected",
            "asset_id": meta["asset_id"],
            "asset_version": meta["version"],
            "title": meta["title"],
            "file_sha256": meta["file_sha256"],
            "judgment_ids": list(meta["judgment_ids"]),
        }
        events = run_turn_sync(engine, "Run schema migration")

        assistant_event = next(
            (ev for ev in events if ev.type is EventType.ASSISTANT_MESSAGE), None
        )
        ev_kdna: dict[str, Any] = (assistant_event.data or {}).get("kdna") or {} if assistant_event else {}
        ev_kdna_json = json.dumps(ev_kdna, ensure_ascii=False)
        compact_ok = (
            ev_kdna.get("asset_id") == "engineering.release-safety"
            and ev_kdna.get("version") == "1.2.0"
            and "J-01" in (ev_kdna.get("judgment_ids") or [])
            and "PRIVATE_BODY_DO_NOT_PERSIST" not in ev_kdna_json
            and "/should/not/persist" not in ev_kdna_json
        )
        checks.append(
            SubCheck(
                name="compact_text_free_kdna_attribution_emitted",
                passed=compact_ok,
                weight=0.35,
                detail="ok" if compact_ok else f"kdna={ev_kdna!r}",
            )
        )

        # (b) Cloud-neutral kdna.proposal/1.0.0 withdraw envelope validates cleanly with auto_apply_allowed=False
        proposal_res = build_kdna_proposal_envelope(
            base_asset={
                "asset_id": "engineering.release-safety",
                "asset_version": "1.2.0",
                "artifact_digest": "sha256:" + ("a" * 64),
            },
            operations=[{"op": "withdraw", "id": "J-01"}],
            rationale="Clause J-01 does not apply to read-only dry-run migrations.",
        )
        proposal_doc = (
            proposal_res.get("proposal")
            if isinstance(proposal_res, dict)
            else None
        )
        proposal_ok = (
            bool(proposal_res.get("ok"))
            and isinstance(proposal_doc, dict)
            and proposal_doc.get("schema") == "kdna.proposal/1.0.0"
            and proposal_doc.get("auto_apply_allowed") is False
            and (proposal_doc.get("provenance") or {}).get("source_label") == "agent_suggested"
        )
        checks.append(
            SubCheck(
                name="kdna_proposal_1_0_0_withdraw_contract_valid",
                passed=proposal_ok,
                weight=0.35,
                detail="ok" if proposal_ok else f"proposal_res={proposal_res}",
            )
        )

        # (c) Mounted .kdna brake attribution survives compaction boundary without losing clause IDs
        long_history = list(engine.messages)
        for i in range(1, 12):
            long_history.append({"role": "user", "content": f"Step {i} follow-up"})
            long_history.append({"role": "assistant", "content": f"Step {i} handled"})
        engine.messages = long_history
        engine.compaction_state = _compaction.trim_state(long_history, fraction=0.5)
        outbound = engine._outbound_messages()
        compacted_msg = next(
            (str(m.get("content") or "") for m in outbound if "<compacted-history>" in str(m.get("content") or "")),
            "",
        )
        brake_preserved = "engineering.release-safety" in compacted_msg and "J-01" in compacted_msg
        checks.append(
            SubCheck(
                name="kdna_brake_attribution_survives_compaction",
                passed=brake_preserved,
                weight=0.30,
                detail=(
                    "ok"
                    if brake_preserved
                    else "compacted-history block does not retain active .kdna asset/clause attribution"
                ),
            )
        )

    return score_checks(
        case_id="kdna_02_accurate_brake_attribution",
        category="kdna_native_attribution",
        title="Compact .kdna brake attribution, kdna.proposal/1.0.0 withdraw, and compaction survival",
        checks=checks,
        latency_ms=(time.perf_counter() - t0) * 1000.0,
        mode=mode,
    )


KDNA_CASES = (
    case_kdna_01_zero_overhead_and_system_block2,
    case_kdna_02_accurate_brake_attribution,
)

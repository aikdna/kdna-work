"""W-7 T2 — delivery result card (emit_result_card + defensive parse + nudge)."""

from __future__ import annotations

import importlib
import json

import pytest

from coworker.goals.core import GoalStore
from coworker.goals.result_card import (
    build_result_card,
    parse_receipt,
    should_nudge_result_card,
)
from coworker.goals.tools import goal_tools


# -- defensive receipt parse --------------------------------------------------


def test_parse_receipt_extracts_perception_envelope_subject():
    raw = {
        "schemaVersion": "0.1.0",
        "producer": "video-gate",
        "status": "failed",
        "subject": {"kind": "video", "ref": "renders/output.mp4"},
    }
    parsed = parse_receipt({"kind": "satellite-receipt", "path": "/r.json",
                            "exists": True, "receipt": raw, "at": "now"})
    assert parsed["receipt_path"] == "/r.json"
    assert parsed["subject_kind"] == "video"
    assert parsed["artifact_path"] == "renders/output.mp4"
    assert parsed["gate_result"] == "failed"


def test_parse_receipt_render_manifest_shape_folds_passed_bool():
    raw = {"format": "slide-engine.render-manifest", "passed": True}
    parsed = parse_receipt({"path": "/deck.manifest.json", "receipt": raw})
    assert parsed["gate_result"] == "passed"
    assert parsed.get("artifact_path") is None  # soft contract: no artifact path


def test_parse_receipt_non_dict_is_empty():
    assert parse_receipt(None) == {}
    assert parse_receipt("not-a-dict") == {}


# -- build_result_card (minimum field set + degradation) ----------------------


def test_build_result_card_full_from_explicit_args():
    card = build_result_card(
        None, "gate passed; transitions are clean",
        explicit={"artifact_path": "renders/output.mp4", "subject_kind": "video",
                  "receipt_path": "receipt.json", "report_path": "report.json",
                  "gate_result": "passed"},
    )
    assert card["degraded"] is False
    for f in ("artifact_path", "receipt_path", "gate_result", "summary"):
        assert card[f]


def test_build_result_card_degrades_when_minimum_field_set_unmet():
    card = build_result_card(None, "some summary")
    assert card["degraded"] is True
    # The degraded card still carries the summary + whatever it could find.
    assert card["summary"] == "some summary"


def test_build_result_card_merges_receipts_defensively():
    goal = {
        "decision_audit": {
            "receipts": [
                {"satellite": "slide-engine",
                 "receipt": {"kind": "satellite-receipt", "path": "/r.json",
                             "exists": True,
                             "receipt": {"status": "passed",
                                         "subject": {"kind": "slide",
                                                     "ref": "deck.pptx"}}}},
            ]
        }
    }
    card = build_result_card(goal, "deck rendered")
    assert card["artifact_path"] == "deck.pptx"
    assert card["subject_kind"] == "slide"
    assert card["gate_result"] == "passed"
    assert card["receipt_path"] == "/r.json"
    assert card["degraded"] is False


def test_subject_kind_inferred_from_artifact_suffix():
    card = build_result_card(
        None, "done",
        explicit={"artifact_path": "renders/output.mp4", "receipt_path": "r.json",
                  "gate_result": "passed"},
    )
    assert card["subject_kind"] == "video"


# -- failure-mode nudge (Owner #6-1) ------------------------------------------


def test_should_nudge_only_for_done_without_emit_or_nudge():
    assert should_nudge_result_card({"state": "DONE"}) is True
    assert should_nudge_result_card({"state": "DONE",
                                     "result_card_emitted_at": "t"}) is False
    assert should_nudge_result_card({"state": "DONE",
                                     "result_card_nudged_at": "t"}) is False
    assert should_nudge_result_card({"state": "REVIEW"}) is False
    assert should_nudge_result_card(None) is False


def _drive_to_review(store: GoalStore) -> str:
    created = store.create("PPT 生产", {
        "desired_end_state": "deck.pptx",
        "verification_evidence": "verify-render passed",
    })
    goal_id = created["goal"]["goal_id"]
    store.activate(goal_id)
    store.advance(goal_id, "EXECUTE")
    store.advance(goal_id, "VERIFY", evidence={"kind": "command", "exit_code": 0})
    store.advance(goal_id, "REVIEW")
    return goal_id


def _find(tools, name):
    return next(t for t in tools if getattr(t, "__name__", "") == name)


def test_advance_to_done_without_emit_nudges_once(tmp_path):
    store = GoalStore(tmp_path)
    goal_id = _drive_to_review(store)

    sink: list[dict] = []
    tools = goal_tools(store, message_sink=lambda m: sink.append(m))
    advance = _find(tools, "advance_goal")
    emit = _find(tools, "emit_result_card")

    done = advance(goal_id, "DONE", evidence="command exit 0")
    assert done["ok"], done.get("error")

    # First DONE without a card → one notice.
    notices = [m for m in sink if m.get("kind") == "result_card_missing"]
    assert len(notices) == 1
    assert notices[0]["goal_id"] == goal_id

    # emit → a role:"result" message lands in the sink.
    emit(goal_id, "deck rendered, gate passed",
         artifact_path="deck.pptx", subject_kind="slide",
         receipt_path="receipt.json", gate_result="passed")
    results = [m for m in sink if m.get("role") == "result"]
    assert len(results) == 1
    assert results[0]["subject_kind"] == "slide"

    # The nudge was once: a second DONE path is impossible (terminal), and the
    # emitted marker clears should_nudge.
    assert should_nudge_result_card(store.get(goal_id)) is False


def test_emit_result_card_marks_goal_and_returns_card(tmp_path):
    store = GoalStore(tmp_path)
    goal_id = _drive_to_review(store)
    store.advance(goal_id, "DONE", evidence={"kind": "command", "exit_code": 0})

    sink: list[dict] = []
    tools = goal_tools(store, message_sink=lambda m: sink.append(m))
    emit = _find(tools, "emit_result_card")

    out = emit(goal_id, "video rendered clean",
               artifact_path="renders/output.mp4", subject_kind="video",
               receipt_path="receipt.json", gate_result="passed")
    assert out["ok"] is True
    assert out["card"]["degraded"] is False
    assert store.get(goal_id)["result_card_emitted_at"]


def test_emit_result_card_degrades_without_explicit_and_bare_receipt(tmp_path):
    store = GoalStore(tmp_path)
    goal_id = _drive_to_review(store)
    # A minimal receipt (soft contract) carries no artifact/gate path.
    receipt_payload = {"format": "slide-engine.render-manifest", "passed": True}
    receipt = tmp_path / "deck.manifest.json"
    receipt.write_text(json.dumps(receipt_payload))
    # Retired satellite production receipt writer is physically removed.
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("coworker.satellites.production")
    store.advance(goal_id, "DONE", evidence={"kind": "command", "exit_code": 0})

    sink: list[dict] = []
    tools = goal_tools(store, message_sink=lambda m: sink.append(m))
    emit = _find(tools, "emit_result_card")

    out = emit(goal_id, "rendered")
    # New calls cannot populate the retired receipt path.
    assert out["card"]["degraded"] is True
    assert out["card"]["gate_result"] is None

    # Already recorded history remains readable without resuming production.
    historical_receipt = {
        "kind": "satellite-receipt",
        "path": str(receipt),
        "exists": True,
        "receipt": json.loads(receipt.read_text(encoding="utf-8")),
        "at": "2026-09-10T00:00:00+00:00",
    }
    historical = {"decision_audit": {"receipts": [{
        "satellite": "slide-engine", "receipt": historical_receipt,
    }]}}
    card = build_result_card(historical, "historical render")
    assert card["degraded"] is True
    assert card["gate_result"] == "passed"
    assert card["receipt_path"] == str(receipt)

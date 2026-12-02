"""Final-answer artifact-claim check (盘上事实核对).

Red->green for the trust defect recorded in
docs/checkpoints/general-agent-closure/evidence/WORK_SATELLITE_INTEGRATION_20260916.md
§4.5: the agent's *final answer* listed files and sha256 values that were never on
disk, and only an executor re-hashing the disk caught it.

The negative control (`test_engine_without_auditor_passes_text_through_unchanged`)
is the "before" behavior: the engine without an auditor ships the fabricated list
to the user verbatim.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

from coworker.answer_claims import (
    annotate_answer,
    check_answer,
    find_claims,
    make_answer_auditor,
)
from coworker.engine import TurnEngine
from coworker.events import EventType
from coworker.permissions import PermissionEngine
from coworker.providers import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)
from coworker.tools import ToolRegistry


# The sentence the recorded JPG run actually produced (evidence §4.5). Every digest
# in it is invented; `composition.json` / `source-lineage/` never existed.
RECORDED_FABRICATED_LINE = (
    "**旧版哈希是否一致**：一致。`find out/jpg-r0 -type f | sort | xargs shasum -a 256` 的 5 个文件"
    "哈希与 receipt 记录逐项相同（`image.png` = c65095e3…、`image.jpg` = 09b30e83…、"
    "`composition.json` = 4c7d18b0…、`source-lineage/receipt-source.json` = c473e29c…、"
    "`receipt.json` = 0daf13e5…）。"
)


def _write(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


# -- extraction ------------------------------------------------------------------


def test_find_claims_binds_digest_to_the_path_before_it():
    claims = find_claims("产物：`out/deck.pptx` sha256 `" + "a" * 64 + "`")
    assert claims
    assert claims[0]["path"] == "out/deck.pptx"
    assert claims[0]["digest"] == "a" * 64


def test_bare_filename_without_digest_is_not_a_delivery_claim():
    # Ordinary prose ("a file called notes.json") must not generate a block.
    assert find_claims("I put the notes in a file called notes.json for you.") == []


def test_short_hex_without_context_is_not_a_digest():
    assert find_claims("完成于 20260916，编号 12345678。") == []


# -- verification ----------------------------------------------------------------


def test_verified_digest_is_confirmed_from_disk(tmp_path):
    payload = b"real deck bytes"
    _write(tmp_path / "out" / "deck.pptx", payload)
    digest = hashlib.sha256(payload).hexdigest()
    text, check = annotate_answer(f"交付：`out/deck.pptx` = {digest}", [tmp_path])
    assert check is not None
    assert check["counts"] == {"claims": 1, "ok": 1, "mismatch": 0, "unchecked": 0}
    assert "✓ 存在且 sha256 相符：out/deck.pptx" in text
    assert digest[:8] in text


def test_prefix_digest_matches_full_hash(tmp_path):
    payload = b"jpg bytes"
    _write(tmp_path / "out" / "image.png", payload)
    digest = hashlib.sha256(payload).hexdigest()
    result = check_answer(f"`out/image.png` = {digest[:8]}…", [tmp_path])
    assert result["verdicts"][0]["status"] == "ok"


def test_missing_file_is_flagged(tmp_path):
    result = check_answer("交付：`out/design.png`、`out/never/existed.pdf`", [tmp_path])
    assert result["counts"]["mismatch"] == 2
    assert "✗ 会话目录里没有这个文件：out/design.png" in result["block"]
    assert "✗ 会话目录里没有这个文件：out/never/existed.pdf" in result["block"]


def test_wrong_digest_is_flagged_with_both_values(tmp_path):
    payload = b"actual bytes"
    _write(tmp_path / "out" / "image.png", payload)
    result = check_answer("`out/image.png` = c65095e3…", [tmp_path])
    verdict = result["verdicts"][0]
    assert verdict["status"] == "digest_mismatch"
    assert verdict["digest_actual"] == hashlib.sha256(payload).hexdigest()
    assert "✗ 哈希不符：out/image.png" in result["block"]
    assert "答复 c65095e3" in result["block"]


def test_same_name_file_elsewhere_is_not_reported_as_missing(tmp_path):
    payload = b"nested bytes"
    _write(tmp_path / "out" / "jpg-r0" / "output" / "image.png", payload)
    digest = hashlib.sha256(payload).hexdigest()
    result = check_answer(f"`image.png` = {digest[:8]}…", [tmp_path])
    verdict = result["verdicts"][0]
    assert verdict["status"] == "ok"
    assert verdict["resolved_as"] == "same-name"
    assert "out/jpg-r0/output/image.png" in result["block"]


def test_ambiguous_same_name_claim_is_unchecked_not_wrong(tmp_path):
    _write(tmp_path / "out" / "r0" / "output" / "receipt.json")
    _write(tmp_path / "out" / "r1" / "output" / "receipt.json")
    result = check_answer("`output/receipt.json` fresh-verify 通过", [tmp_path])
    assert result["verdicts"][0]["status"] == "unchecked"
    assert "无法确定指哪一个" in result["block"]


def test_path_outside_session_roots_is_unchecked_not_missing(tmp_path):
    result = check_answer("模板在 `/etc/does-not-exist/template.html`", [tmp_path])
    assert result["verdicts"][0]["status"] == "unchecked"
    assert "不在本次会话的目录范围内" in result["block"]


def test_existing_path_list_without_digests_stays_silent(tmp_path):
    _write(tmp_path / "out" / "deck.pptx")
    _write(tmp_path / "out" / "notes.md")
    text = "产物：`out/deck.pptx`、`out/notes.md`"
    annotated, check = annotate_answer(text, [tmp_path])
    assert check is None
    assert annotated == text


# -- the recorded fabrication (red->green on real evidence) ----------------------


def test_recorded_fabricated_list_is_flagged(tmp_path):
    payload = b"r0 png bytes"
    _write(tmp_path / "out" / "jpg-r0" / "output" / "image.png", payload)
    result = check_answer(RECORDED_FABRICATED_LINE, [tmp_path])
    assert result["counts"]["mismatch"] == 5
    assert result["counts"]["ok"] == 0
    block = result["block"]
    assert "✗ 会话目录里没有这个文件：composition.json" in block
    assert "✗ 会话目录里没有这个文件：source-lineage/receipt-source.json" in block
    assert "✗ 哈希不符：image.png（答复 c65095e3" in block
    assert hashlib.sha256(payload).hexdigest()[:8] in block


# -- wiring: the engine + the provider feed --------------------------------------


class _ScriptedProvider(ProviderClient):
    def __init__(self, turns):
        self._turns = list(turns)

    def complete(self, *, model, messages, tools=None, **settings):
        return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


def _engine(tmp_path, text, *, with_auditor=True):
    engine = TurnEngine(
        provider=_ScriptedProvider([AssistantTurn(text=text, finish_reason="stop")]),
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model="gpt-5.5",
    )
    if with_auditor:
        engine.answer_auditor = make_answer_auditor([tmp_path])  # type: ignore[attr-defined]
    return engine


def _collect(engine, user_input="deliver it"):
    async def _run():
        return [ev async for ev in engine.run(user_input)]

    return asyncio.run(_run())


def test_engine_without_auditor_passes_text_through_unchanged(tmp_path):
    """Negative control = the pre-fix behavior: the fabricated list reaches the user."""
    engine = _engine(tmp_path, RECORDED_FABRICATED_LINE, with_auditor=False)
    events = _collect(engine)
    message = next(ev for ev in events if ev.type is EventType.ASSISTANT_MESSAGE)
    assert message.data["text"] == RECORDED_FABRICATED_LINE
    assert "artifact_claim_check" not in message.data
    assert engine.messages[-1]["content"] == RECORDED_FABRICATED_LINE


def test_engine_appends_disk_check_to_the_visible_answer(tmp_path):
    engine = _engine(tmp_path, RECORDED_FABRICATED_LINE)
    events = _collect(engine)
    message = next(ev for ev in events if ev.type is EventType.ASSISTANT_MESSAGE)
    text = message.data["text"]
    assert text.startswith(RECORDED_FABRICATED_LINE)
    assert "[Work 产物核对 · 盘上事实]" in text
    assert "✗ 会话目录里没有这个文件：composition.json" in text
    check = message.data["artifact_claim_check"]
    assert check["counts"]["mismatch"] == 5
    assert engine.messages[-1]["artifact_claim_check"] == check
    assert "[Work 产物核对 · 盘上事实]" in engine.messages[-1]["content"]


def test_claim_check_sidecar_is_stripped_from_the_provider_feed(tmp_path):
    engine = _engine(tmp_path, RECORDED_FABRICATED_LINE)
    _collect(engine)
    assistant = [m for m in engine._outbound_messages() if m.get("role") == "assistant"][-1]
    assert "artifact_claim_check" not in assistant
    assert "[Work 产物核对 · 盘上事实]" in assistant["content"]


def test_selected_source_fingerprint_is_distinct_from_delivery_claims(tmp_path):
    content = b"A source cited by the answer"
    digest = hashlib.sha256(content).hexdigest()
    reference = f"判断系统为「活人感写作」判断系统 1.0.1，原件 SHA-256 {digest}。"
    source = {"selection_mode": "selected", "asset_sha256": f"sha256:{digest}"}
    audit = make_answer_auditor([tmp_path], selected_judgment=lambda: source)
    assert audit(reference) == (reference, None)

    _write(tmp_path / "out" / "copy.md", content)
    other_digest = hashlib.sha256(b"independent unbound claim").hexdigest()
    answer = f"{reference}\n交付：\u0060out/copy.md\u0060 = {digest}\n未给文件的交付哈希：{other_digest}"
    visible, check = audit(answer)
    assert visible.startswith(answer)
    assert check["counts"] == {"claims": 2, "ok": 1, "mismatch": 0, "unchecked": 1}
    assert {row["digest_claimed"] for row in check["verdicts"]} == {digest, other_digest}


def test_repeated_source_digest_still_checks_unlocated_delivery(tmp_path):
    digest = hashlib.sha256(b"KDNA reference").hexdigest()
    citation = f"判断依据为《活人感写作》1.0.1（asset:human-writing-system，sha256:{digest}）。"
    attribution = {"selection_mode": "selected", "asset_id": "asset:human-writing-system", "asset_sha256": digest}
    audit = make_answer_auditor([tmp_path], selected_judgment=lambda: attribution)
    assert audit(citation) == (citation, None)
    delivery = f"已另存新的交付文件，其 SHA-256 为 {digest}。"
    alternate_delivery = f"Delivery file SHA-256: {digest}."
    for answer in (delivery, f"{citation}\n{delivery}", f"{citation}{delivery}", f"{alternate_delivery}\n{citation}"):
        _, check = audit(answer)
        assert check is not None
        assert check["counts"] == {"claims": 1, "ok": 0, "mismatch": 0, "unchecked": 1}
        assert check["verdicts"][0]["digest_claimed"] == digest


def test_tool_call_turns_are_not_scanned(tmp_path):
    """Intermediate narration between tool calls is not a delivery list."""
    turn = AssistantTurn(
        text="checking `out/design.png` = c65095e3…",
        tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "x"})],
        finish_reason="tool_calls",
    )
    engine = _engine(tmp_path, "unused")
    assert engine._final_answer_claim_check(turn) is None
    assert turn.text == "checking `out/design.png` = c65095e3…"


def test_truncated_answer_is_not_scanned(tmp_path):
    turn = AssistantTurn(text="`out/design.png` = c65095e3", finish_reason="length")
    engine = _engine(tmp_path, "unused")
    assert engine._final_answer_claim_check(turn) is None


def test_auditor_degrades_instead_of_raising(tmp_path):
    class Broken:
        def __iter__(self):
            raise RuntimeError("boom")

    assert make_answer_auditor(Broken())("`out/x.png` = c65095e3…") is None
    engine = _engine(tmp_path, "`out/x.png` = c65095e3…")
    engine.answer_auditor = lambda text: (_ for _ in ()).throw(RuntimeError("boom"))  # type: ignore[attr-defined]
    events = _collect(engine)
    message = next(ev for ev in events if ev.type is EventType.ASSISTANT_MESSAGE)
    assert message.data["text"] == "`out/x.png` = c65095e3…"
    assert events[-1].type is EventType.TURN_END


def test_annotate_answer_reports_untestable_claim_without_roots():
    annotated, check = annotate_answer("`out/design.png` = c65095e3…", [])
    assert check is not None
    assert "？ 未核对" in annotated

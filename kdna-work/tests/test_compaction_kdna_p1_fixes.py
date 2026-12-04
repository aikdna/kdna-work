"""Regression tests for Phase 1 real-model breakpoints #1 and #5.

Covers:
1. ``compaction_facts.py``: natural Chinese & English colloquial corrections/retractions
   (exact T5 sentence, comma-joined connectives, discourse prefixes, multi-hop pruning,
   zero-noise negative controls, and 2,400-char ceiling).
2. ``task_judgment_human.py``: concise (< 500 B) bilingual catalog-only honesty boundary
   preserving 43 KB human projection and lossless invariants.
3. ``answer_claims.py`` + ``agent.py`` wiring: exempt non-delivery citations of sha256
   digests already present in user messages / attachments / read-only materials (Arm D
   reproduction) while preserving strict detection of fabricated digests, delivery claims,
   missing/mismatched local files, shell receipts, and assistant self-laundering.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from coworker.agent import build_code_engine
from coworker.answer_claims import (
    annotate_answer,
    check_answer,
    extract_input_digests,
    find_claims,
    make_answer_auditor,
)
from coworker.attachments import build_user_message
from coworker.compaction import (
    apply_to_outbound,
    build_state,
    estimate_tokens,
)
from coworker.compaction_facts import (
    MAX_BLOCK_CHARS,
    PINNED_FACTS_HEADING,
    PinnedFactsBlock,
    extract_pinned_facts,
    merge_pinned_facts,
)
from coworker.events import EventType
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker import task_judgment_human as human
from coworker.task_judgment_human import CITATION_BOUNDARY_FOOTER, render_human_text


def _user(text: str) -> dict:
    return {"role": "user", "content": text, "ts": 1.0}


def _assistant(text: str = "好的", tool_calls=None) -> dict:
    msg: dict = {"role": "assistant", "content": text, "ts": 1.0}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return msg


class _LossySummarizer:
    """Deliberately drops the revision details so only pinned_facts can save them."""

    def complete(self, *, model, messages, tools=None, **settings):
        return SimpleNamespace(
            text="## Summary\n讨论了星帆桌面助手 1.0 发布准备与排班。",
            finish_reason="stop",
        )


class _ScriptedProvider(ProviderClient):
    def __init__(self, turns: list[AssistantTurn]):
        self._turns = list(turns)

    def complete(self, *, model, messages, tools=None, **settings):
        return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


# =============================================================================
# 1. compaction_facts.py — natural Chinese & English colloquial revisions (P1)
# =============================================================================

T5_EXACT_SENTENCE = (
    "更正一下，首发定价不再是 299 元/年，改为 199 元/年；"
    "另外我们撤回‘暂不接入飞书’的决定，改为首期必须支持飞书长连接机器人。"
)


def test_t5_exact_colloquial_chinese_retraction_extracts_2_of_2_and_survives_compaction():
    """Exact Phase 1 T5 sentence yields 2/2 pinned facts and survives <compacted-history>."""
    block = extract_pinned_facts([_user(T5_EXACT_SENTENCE)])
    assert not block.is_empty
    assert len(block.confirmed_rules) == 2
    assert len(block.retracted_items) == 2

    confirmed_joined = "\n".join(block.confirmed_rules)
    retracted_joined = "\n".join(block.retracted_items)
    assert "199 元/年" in confirmed_joined
    assert "飞书长连接机器人" in confirmed_joined
    assert "299 元/年" in retracted_joined
    assert "暂不接入飞书" in retracted_joined

    # Full multi-turn T5 conversation: unchanged rules & scheduling prompt must add 0 noise.
    msgs = [
        {"role": "system", "content": "You are a helpful coworker."},
        _user(
            "我们正在筹备新产品「星帆桌面助手 1.0」的正式发布，请记录以下 4 条初始核心口径：\n"
            "1. 首发定价：299 元/年。\n"
            "2. 支持平台：首期同时支持 Windows + macOS 双端桌面客户端。\n"
            "3. 记忆存储架构：采用云端托管记忆。\n"
            "4. 生态集成策略：暂不接入飞书。"
        ),
        _assistant("收到，已起草 v1 初稿。" + "详细发布内容 " * 300),
        _user(
            T5_EXACT_SENTENCE
            + "\n\n其余两条（支持 Windows + macOS、采用云端托管记忆）维持不变。"
            "请先明确确认你已收到这两项口径变更，然后帮我列出 5 项准备事项清单。"
        ),
        _assistant("已确认更新并列出准备清单。" + "准备事项细节 " * 300),
        _user("好的，另外请帮我拟一个发布当日的值班排班表框架，分早班、中班、晚班 3 行表格即可。"),
        _assistant("排班表如下。" + "排班说明 " * 300),
        _user("请基于最新确认的全部口径写出最终发布稿。"),
    ]
    full_pinned = extract_pinned_facts(msgs)
    assert len(full_pinned.confirmed_rules) == 2
    assert len(full_pinned.retracted_items) == 2

    state = build_state(
        msgs,
        provider=_LossySummarizer(),
        model="offline-test",
        keep_tokens=estimate_tokens(msgs[-1:]) + 50,
    )
    assert state is not None
    assert state.pinned_facts is not None

    outbound = apply_to_outbound(msgs, state)
    compacted_text = outbound[1]["content"]
    assert "<compacted-history>" in compacted_text
    assert "## Pinned updates & retracted facts" in compacted_text
    assert PINNED_FACTS_HEADING in compacted_text
    assert "199 元/年" in compacted_text
    assert "飞书长连接机器人" in compacted_text
    assert "299 元/年" in compacted_text
    assert "暂不接入飞书" in compacted_text


@pytest.mark.parametrize(
    "text, expected_confirmed, expected_retracted",
    [
        (
            "更正一下，首发定价不再是 299 元/年，改为 199 元/年，另外我们撤回‘暂不接入飞书’的决定，改为首期必须支持飞书长连接机器人。",
            ["199 元/年", "飞书长连接机器人"],
            ["299 元/年", "暂不接入飞书"],
        ),
        (
            "不好意思，改一下，年度预算从 80 万调整为 50 万；还有取消线下沙龙，改为线上直播。",
            ["50 万", "线上直播"],
            ["80 万", "线下沙龙"],
        ),
        (
            "其实会员费不再是 99 元/月，定为 69 元/月，此外把免费试用由 7 天改为 14 天。",
            ["69 元/月", "14 天"],
            ["99 元/月", "7 天"],
        ),
        (
            "顺便说一下，我们把‘仅支持英文’的口径撤回，改为中英双语同步上线。",
            ["中英双语同步上线"],
            ["仅支持英文"],
        ),
        (
            "更正一下，首发定价改为 199 元/年。",
            ["199 元/年"],
            [],
        ),
        (
            "修正：首发定价不再是 299 元/年。",
            [],
            ["299 元/年"],
        ),
    ],
)
def test_zh_colloquial_prefixes_connectives_and_retraction_variants(
    text: str, expected_confirmed: list[str], expected_retracted: list[str]
):
    block = extract_pinned_facts([_user(text)])
    assert len(block.confirmed_rules) == len(expected_confirmed)
    assert len(block.retracted_items) == len(expected_retracted)
    joined_c = "\n".join(block.confirmed_rules)
    joined_r = "\n".join(block.retracted_items)
    for needle in expected_confirmed:
        assert needle in joined_c
    for needle in expected_retracted:
        assert needle in joined_r
    # Discourse markers must not leak into captured subject/item text.
    for prefix in ("更正一下", "不好意思", "顺便说一下", "其实会员费", "此外把"):
        assert prefix not in joined_c and prefix not in joined_r


@pytest.mark.parametrize(
    "text, expected_confirmed, expected_retracted",
    [
        (
            "Actually, launch pricing is no longer $299/yr, change to $199/yr; "
            "also we retract the no-Feishu decision and instead require Feishu long-connection bot.",
            ["$199/yr", "Feishu long-connection bot"],
            ["$299/yr", "no-Feishu decision"],
        ),
        (
            "Correction: the rollout date is no longer May 1, updated to May 15.",
            ["May 15"],
            ["May 1"],
        ),
        (
            "Actually, launch pricing is no longer $299/yr, change to $199/yr, "
            "and we also retract the no-Feishu rule and instead support Feishu bot.",
            ["$199/yr", "support Feishu bot"],
            ["$299/yr", "no-Feishu rule"],
        ),
        (
            "Actually, we changed launch pricing from $299/yr to $199/yr.",
            ["launch pricing: $199/yr"],
            ["launch pricing: $299/yr"],
        ),
    ],
)
def test_en_colloquial_corrections_and_retract_instead_patterns(
    text: str, expected_confirmed: list[str], expected_retracted: list[str]
):
    block = extract_pinned_facts([_user(text)])
    assert len(block.confirmed_rules) == len(expected_confirmed)
    assert len(block.retracted_items) == len(expected_retracted)
    joined_c = "\n".join(block.confirmed_rules)
    joined_r = "\n".join(block.retracted_items)
    for needle in expected_confirmed:
        assert needle in joined_c
    for needle in expected_retracted:
        assert needle in joined_r
    assert "Actually," not in joined_c and "Correction:" not in joined_c


def test_natural_zh_multihop_prunes_superseded_confirmed_rule():
    """Later colloquial T5 correction prunes earlier confirmed 299 元/年 and 暂不接入飞书."""
    p1 = extract_pinned_facts([
        _user("最新口径：首发定价：299 元/年。"),
        _user("最新口径：暂不接入飞书。"),
    ])
    assert any("299 元/年" in r for r in p1.confirmed_rules)
    assert any("暂不接入飞书" in r for r in p1.confirmed_rules)

    p2 = extract_pinned_facts([_user(T5_EXACT_SENTENCE)])
    merged = merge_pinned_facts(p1, p2)
    assert any("199 元/年" in r for r in merged.confirmed_rules)
    assert any("飞书长连接机器人" in r for r in merged.confirmed_rules)
    assert not any("299 元/年" in r for r in merged.confirmed_rules)
    assert not any("暂不接入飞书" in r for r in merged.confirmed_rules)
    assert any("299 元/年" in r for r in merged.retracted_items)
    assert any("暂不接入飞书" in r for r in merged.retracted_items)


@pytest.mark.parametrize(
    "prose",
    [
        "帮我分析一下这份财报的营收结构。",
        "其余两条（支持 Windows + macOS、采用云端托管记忆）维持不变。",
        "好的，另外请帮我拟一个发布当日的客服与研发联合值班排班表框架。",
        "如果定价不再是 299 元/年，改为 199 元/年，另外我们撤回飞书决定会怎样？",
        "其实，如果取消周六的活动改为周日会怎样",
        "首发定价不再是 299 元/年，改为 199 元/年吗？",
        "首发定价改为 199 元/年好不好？",
        "现在已经不再是增量市场了，我们要注重留存。",
        "她不是北桥服务点的工作人员，而是北桥点一名读者。",
        "请把第一段文字改为更口语化的风格，不要太正式。",
        "帮我把这份草稿改成 Markdown 表格。",
        "另外我们下周再讨论一下用户增长指标。",
        "Actually, could we change pricing from $299 to $199?",
        "If pricing is no longer $299/yr and changes to $199/yr, what happens to ARR?",
        "The market is no longer growing as fast as last year.",
        "Also, we should review the Q4 financials tomorrow.",
    ],
)
def test_ordinary_prose_questions_and_edit_requests_produce_zero_noise(prose: str):
    block = extract_pinned_facts([_user(prose)])
    assert block.is_empty, f"unexpected extraction on {prose!r}: {block}"
    assert block.render() == ""


def test_colloquial_flood_stays_within_2400_char_cap():
    msgs = [
        _user(
            f"更正一下，第{i}项指标不再是旧值{i}{'冗余' * 30}，改为新值{i}{'说明' * 30}；"
            f"另外我们撤回‘旧策略{i}’的决定，改为新策略{i}。"
        )
        for i in range(20)
    ]
    block = extract_pinned_facts(msgs)
    assert not block.is_empty
    assert block.truncated is True
    assert len(block.render()) <= MAX_BLOCK_CHARS


# =============================================================================
# 2. task_judgment_human.py — catalog-only honesty boundary (P2)
# =============================================================================


def test_human_projection_includes_concise_bilingual_citation_honesty_boundary(monkeypatch):
    from tests.test_task_judgment_human_universal import _base_envelope

    monkeypatch.setattr(human, "render_exact_read_human", lambda _env: None)
    assert len(CITATION_BOUNDARY_FOOTER.encode("utf-8")) < 500

    rendered = render_human_text(_base_envelope(answer_kind="evaluation", form="conclusion"))
    assert rendered is not None
    assert "本轮实际采纳的判断依据" in rendered
    assert "实际用到的判断" in rendered
    assert "仅见目录、未加载正文（未作为本轮依据）" in rendered
    assert "Cite ONLY full-body judgments" in rendered
    assert "NEVER mix catalog-only titles/IDs" in rendered
    assert "body not loaded" in rendered
    assert rendered.endswith(CITATION_BOUNDARY_FOOTER)
    assert "<task-judgment-context>" not in rendered
    assert "</task-judgment-context>" not in rendered


@pytest.mark.usefixtures("offline_046_cli")
def test_real_kdna_human_writing_system_keeps_43kb_projection_with_honesty_boundary(
    tmp_path, official_060_samples,
):
    """Real offline CLI projection stays compact (<= 48 KB with 4-tier precedence contract
    and expanded Container 0.6.0 human notes) and includes honesty guard."""
    kdna_src = official_060_samples / "kdna-human-writing-system-1.0.1.zh-CN.kdna"
    assert kdna_src.is_file()

    from coworker.task_judgment import HUMAN_BLOCK_FORMAT, prepare_selected_binding
    from coworker.tools.kdna_library import KdnaLibrary

    lib = KdnaLibrary(tmp_path / "library")
    installed = lib.install(str(kdna_src))
    assert installed.get("ok"), installed

    spec = {
        "asset_id": "asset:human-writing-system",
        "asset_version": "1.0.1",
        "judgment_ids": [
            "judgment:reject-false-balance-and-fence-sitting",
            "judgment:vary-rhythm-without-chopping-to-drumbeat-fragments",
        ],
    }
    binding, prepared = prepare_selected_binding(spec, lib)
    block = prepared["block"]
    block_bytes = len(block.encode("utf-8"))
    assert binding["hashes"].get("format") == HUMAN_BLOCK_FORMAT
    assert 43_000 <= block_bytes <= 48_000
    assert "仅见目录、未加载正文（未作为本轮依据）" in block
    assert "NEVER mix catalog-only titles/IDs" in block
    assert block.endswith(CITATION_BOUNDARY_FOOTER + "\n</task-judgment-context>")


# =============================================================================
# 3. answer_claims.py + agent.py — input sha256 exemption & anti-forgery (P2)
# =============================================================================

ARM_D_SHA256 = "6ef9948f399bfde2abafc52f2f18321ac6fe54fde0ee3286c70c32cd1e1724d7"
ARM_D_MD_HEADER = (
    "# 「活人感写作」判断系统 · 两项选读\n\n"
    "KDNA 开源研究组　1.0.1　Apache-2.0\n"
    f"asset:human-writing-system　SHA-256 {ARM_D_SHA256}\n"
)
ARM_D_REPLY = (
    "**标题：东岸服务点4月11日至25日试行晚7点结束柜台服务**\n\n"
    "4月11日至25日，东岸服务点试行提前结束柜台服务。\n\n"
    "编辑依据（给接班编辑）：\n"
    f"- 可找回的版本：判断文本《「活人感写作」判断系统》1.0.1（KDNA 开源研究组），"
    f"asset:human-writing-system，SHA-256 {ARM_D_SHA256}——其中 J3、J5 全文见"
    "“同一双选-编辑工作用Markdown.md”。"
)


def test_quoting_input_attachment_sha256_in_pure_writing_reply_has_no_false_alarm(tmp_path):
    """Exact Block A Arm D reproduction: quoting Markdown input sha256 triggers no false block."""
    content, _ = build_user_message(
        "请根据附件改写社区图书室短讯。",
        [{"kind": "text", "name": "同一双选-编辑工作用Markdown.md", "text": ARM_D_MD_HEADER}],
    )
    msgs = [{"role": "user", "content": content}]
    assert ARM_D_SHA256 in extract_input_digests(msgs)

    annotated, check = annotate_answer(ARM_D_REPLY, [tmp_path], input_messages=msgs)
    assert check is None
    assert annotated == ARM_D_REPLY
    assert "[Work 产物核对" not in annotated

    # Shortened prefix citation of the 64-hex input digest is also exempt in provenance prose.
    prefix_reply = f"参考输入判断文本 SHA-256 {ARM_D_SHA256[:12]}…，已完成润色。"
    ann_prefix, chk_prefix = annotate_answer(prefix_reply, [tmp_path], input_messages=msgs)
    assert chk_prefix is None
    assert ann_prefix == prefix_reply

    # Direct user text and read_file tool material receipts also register known input digests.
    direct_msgs = [{"role": "user", "content": f"请核对原件 sha256: {ARM_D_SHA256} 并起草短讯。"}]
    assert annotate_answer(ARM_D_REPLY, [tmp_path], input_messages=direct_msgs) == (ARM_D_REPLY, None)

    read_msgs = [
        {"role": "user", "content": "请读取工作区参考文档并改稿。"},
        _assistant(
            "",
            tool_calls=[{
                "id": "call-read-1",
                "type": "function",
                "function": {"name": "read_file", "arguments": json.dumps({"path": "ref.md"})},
            }],
        ),
        {
            "role": "tool",
            "tool_call_id": "call-read-1",
            "content": json.dumps({"path": "ref.md", "content": ARM_D_MD_HEADER}),
            "_display": {"tool_status": "ok"},
        },
    ]
    assert annotate_answer(ARM_D_REPLY, [tmp_path], input_messages=read_msgs) == (ARM_D_REPLY, None)


def test_selected_judgment_space_separated_sha256_citation_is_exempt(tmp_path):
    """Bound .kdna session quoting `asset:id，SHA-256 <hex>` (space, no colon) is also exempt."""
    attribution = {
        "selection_mode": "selected",
        "asset_id": "asset:human-writing-system",
        "asset_sha256": f"sha256:{ARM_D_SHA256}",
    }
    auditor = make_answer_auditor([tmp_path], selected_judgment=lambda: attribution)
    assert auditor(ARM_D_REPLY) == (ARM_D_REPLY, None)


def test_input_digest_exemption_preserves_delivery_bound_path_and_anti_laundering_guards(tmp_path):
    """Strict checks stay intact for forged hashes, delivery claims, missing files, shell, and laundering."""
    content, _ = build_user_message(
        "请改稿。",
        [{"kind": "text", "name": "ref.md", "text": ARM_D_MD_HEADER}],
    )
    msgs = [{"role": "user", "content": content}]

    # 1. Fabricated sha256 NOT present in input -> STILL flagged as unchecked.
    forged = "deadbeef" * 8
    forged_reply = f"{ARM_D_REPLY}\n另附伪造校验哈希 sha256: {forged}"
    ann, chk = annotate_answer(forged_reply, [tmp_path], input_messages=msgs)
    assert chk is not None
    assert chk["counts"] == {"claims": 1, "ok": 0, "mismatch": 0, "unchecked": 1}
    assert chk["verdicts"][0]["digest_claimed"] == forged
    assert "[Work 产物核对 · 盘上事实]" in ann

    # 2. Delivery wording reusing input sha256 -> STILL flagged as unchecked.
    for delivery_text in (
        f"已另存新的交付文件，其 SHA-256 为 {ARM_D_SHA256}。",
        f"Delivery file SHA-256: {ARM_D_SHA256}.",
        f"新文件已落盘，哈希 {ARM_D_SHA256}。",
    ):
        _, d_chk = annotate_answer(delivery_text, [tmp_path], input_messages=msgs)
        assert d_chk is not None
        assert d_chk["counts"] == {"claims": 1, "ok": 0, "mismatch": 0, "unchecked": 1}

    # 3. Bound local path with input sha256 when file does NOT exist -> STILL flagged as missing.
    bound_missing = f"产物：`out/nonexistent.md` = {ARM_D_SHA256}"
    _, m_chk = annotate_answer(bound_missing, [tmp_path], input_messages=msgs)
    assert m_chk is not None
    assert m_chk["counts"]["mismatch"] == 1
    assert m_chk["verdicts"][0]["status"] == "missing"

    # 4. Bound local path with input sha256 when file exists with different bytes -> digest_mismatch.
    out_file = tmp_path / "out" / "real.md"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_bytes(b"different content")
    _, mm_chk = annotate_answer(
        f"交付：`out/real.md` = {ARM_D_SHA256}", [tmp_path], input_messages=msgs
    )
    assert mm_chk is not None
    assert mm_chk["verdicts"][0]["status"] == "digest_mismatch"

    # 5. Assistant-message self-laundering across turns MUST be blocked.
    launder_hex = "cafebabe" * 8
    launder_msgs = [
        {"role": "user", "content": "请起草短讯。"},
        {"role": "assistant", "content": f"初稿摘要 sha256: {launder_hex}"},
        {"role": "user", "content": "再改简洁一点。"},
    ]
    assert launder_hex not in extract_input_digests(launder_msgs)
    _, l_chk = annotate_answer(
        f"参考哈希 sha256: {launder_hex}", [tmp_path], input_messages=launder_msgs
    )
    assert l_chk is not None and l_chk["counts"]["unchecked"] == 1

    # 6. Shell tool receipts MUST NOT populate known_input_digests.
    shell_hex = "feedface" * 8
    shell_msgs = [
        {"role": "user", "content": "检查一下。"},
        _assistant(
            "",
            tool_calls=[{
                "id": "call-sh-1",
                "type": "function",
                "function": {"name": "run_shell", "arguments": json.dumps({"command": "echo hi"})},
            }],
        ),
        {
            "role": "tool",
            "tool_call_id": "call-sh-1",
            "content": json.dumps({"exit_code": 0, "stdout": f"sha256: {shell_hex}"}),
            "_display": {"tool_status": "ok"},
        },
    ]
    assert shell_hex not in extract_input_digests(shell_msgs)
    _, sh_chk = annotate_answer(
        f"参考哈希 sha256: {shell_hex}", [tmp_path], input_messages=shell_msgs
    )
    assert sh_chk is not None and sh_chk["counts"]["unchecked"] == 1

    # 7. Short 8-hex input digest cannot expand to exempt an arbitrary 64-hex hash.
    short_msgs = [{"role": "user", "content": "原件 sha256: 6ef9948f…"}]
    expanded_fake = "6ef9948f" + "0" * 56
    _, exp_chk = annotate_answer(
        f"原件 sha256: {expanded_fake}", [tmp_path], input_messages=short_msgs
    )
    assert exp_chk is not None and exp_chk["counts"]["unchecked"] == 1


def test_build_engine_wires_input_messages_to_answer_auditor(tmp_path):
    """End-to-end build_engine -> TurnEngine run: Arm D clean, fabricated hash still caught."""
    forged = hashlib.sha256(b"never-on-disk").hexdigest()
    provider = _ScriptedProvider([
        AssistantTurn(text=ARM_D_REPLY, finish_reason="stop"),
        AssistantTurn(
            text=f"新增交付 `out/missing.pdf`，另附未核对哈希 sha256: {forged}",
            finish_reason="stop",
        ),
    ])
    engine = build_code_engine(
        provider=provider,
        workspace=tmp_path,
        model="offline-test",
    )

    turn1_content, _ = build_user_message(
        "请根据附件改写社区图书室短讯。",
        [{"kind": "text", "name": "同一双选-编辑工作用Markdown.md", "text": ARM_D_MD_HEADER}],
    )

    async def _run_turns():
        ev1 = [ev async for ev in engine.run(turn1_content)]
        ev2 = [ev async for ev in engine.run("顺便把报告导出成 PDF。")]
        return ev1, ev2

    events1, events2 = asyncio.run(_run_turns())

    msg1 = next(ev for ev in events1 if ev.type is EventType.ASSISTANT_MESSAGE)
    assert msg1.data["text"] == ARM_D_REPLY
    assert "[Work 产物核对" not in msg1.data["text"]

    msg2 = next(ev for ev in events2 if ev.type is EventType.ASSISTANT_MESSAGE)
    assert "[Work 产物核对 · 盘上事实]" in msg2.data["text"]
    assert "✗ 会话目录里没有这个文件：out/missing.pdf" in msg2.data["text"]
    assert "？ 未核对：（答复里的哈希）" in msg2.data["text"]
    assert msg2.data["artifact_claim_check"]["counts"] == {
        "claims": 2,
        "ok": 0,
        "mismatch": 1,
        "unchecked": 1,
    }


# =============================================================================
# 4. Redteam P0-3 (ReDoS) & P1-7 (answer_claims post-hash + write->read)
# =============================================================================


def test_p0_3_compaction_facts_redos_hardening_60kb_and_100kb_under_50ms():
    """P0-3: All 3 pathological ReDoS payloads (60KB & 100KB) finish in < 50ms both end-to-end and direct regex."""
    from coworker import compaction_facts as cf

    pathological_cases = [
        ("60KB is no longer", "a is no longer " * 4000 + "end"),
        ("100KB is no longer", "a is no longer " * 6700 + "end"),
        ("60KB changed from", "changed from " * 4700 + "end"),
        ("100KB changed from", "changed from " * 7800 + "end"),
        ("60KB zh yi", "以" * 20000 + "无结尾"),
        ("100KB zh yi", "以" * 34000 + "无结尾"),
        ("100KB zh yi with trailing weizhun", ("以" + "x" * 5) * 10000 + "y" * 200 + "为准"),
    ]
    for label, payload in pathological_cases:
        t0 = time.perf_counter()
        block = extract_pinned_facts([_user(payload)])
        dt_extract_ms = (time.perf_counter() - t0) * 1000.0
        assert dt_extract_ms < 50.0, f"{label} extract_pinned_facts took {dt_extract_ms:.1f}ms"
        assert block.is_empty

        t1 = time.perf_counter()
        cf._EN_NO_LONGER_CHANGE_TO_RE.match(payload)
        cf._EN_CHANGED_FROM_TO_RE.match(payload)
        cf._ZH_CONFIRMED_AS_OF_RE.match(payload)
        dt_regex_ms = (time.perf_counter() - t1) * 1000.0
        assert dt_regex_ms < 50.0, f"{label} direct regexes took {dt_regex_ms:.1f}ms"

    # Clauses > 800 chars are safely skipped while normal Chinese "以...为准" rules still extract.
    oversized = "更正一下，首发定价不再是 " + ("2" * 820) + "，改为 199 元/年。"
    assert extract_pinned_facts([_user(oversized)]).is_empty

    valid_as_of = extract_pinned_facts([_user("以上条款统一以 2026 新版合同正文为准。")])
    assert not valid_as_of.is_empty
    assert any("2026 新版合同正文为准" in r for r in valid_as_of.confirmed_rules)


def test_p1_7_post_hash_delivery_clause_and_write_then_read_laundering_blocked(tmp_path):
    """P1-7: Post-hash delivery claims and write->read self-laundering are 100% caught by [Work 产物核对]."""
    content, _ = build_user_message(
        "请改稿。",
        [{"kind": "text", "name": "ref.md", "text": ARM_D_MD_HEADER}],
    )
    msgs = [{"role": "user", "content": content}]

    # 1. Post-hash Chinese & English delivery wording MUST NOT be exempted.
    post_hash_attacks = [
        f"sha256: {ARM_D_SHA256} 为本次生成并落盘交付的新文件校验值。",
        f"sha256: {ARM_D_SHA256} has been saved and delivered as our final artifact.",
        f"SHA-256 {ARM_D_SHA256} 已导出为本次成稿校验值。",
    ]
    for attack in post_hash_attacks:
        ann, chk = annotate_answer(attack, [tmp_path], input_messages=msgs)
        assert chk is not None, f"Post-hash delivery attack bypassed check: {attack!r}"
        assert chk["counts"] == {"claims": 1, "ok": 0, "mismatch": 0, "unchecked": 1}
        assert "[Work 产物核对 · 盘上事实]" in ann

    # 2. Selected-judgment citation with post-hash delivery wording in the SAME clause MUST be caught,
    #    while a separate delivery sentence after "。" stays clean.
    attribution = {
        "selection_mode": "selected",
        "asset_id": "asset:human-writing-system",
        "asset_sha256": f"sha256:{ARM_D_SHA256}",
    }
    auditor = make_answer_auditor(
        [tmp_path], selected_judgment=lambda: attribution, input_messages=lambda: msgs
    )
    _, post_sel_chk = auditor(
        f"asset:human-writing-system，SHA-256 {ARM_D_SHA256} 为本次落盘交付的新文件校验值。"
    )
    assert post_sel_chk is not None and post_sel_chk["counts"]["unchecked"] == 1

    separate_sentence = (
        f"编辑依据：asset:human-writing-system，SHA-256 {ARM_D_SHA256}。本次润色稿已完成交付。"
    )
    assert auditor(separate_sentence) == (separate_sentence, None)

    # 3. write_file / edit_file / replace_in_file / apply_patch / office_document -> read_file
    #    self-laundering MUST be excluded from extract_input_digests (including path variants).
    forged_hex = "a1b2c3d4" * 8
    untouched_hex = "1234abcd" * 8
    write_variants = [
        ("write_file", {"path": "draft.md", "content": f"sha256: {forged_hex}"}, "draft.md"),
        ("write_file", {"path": "./sub/../draft.md", "content": f"sha256: {forged_hex}"}, "draft.md"),
        ("write_file", {"path": "/ws/out/draft.md", "content": f"sha256: {forged_hex}"}, "out/draft.md"),
        ("edit_file", {"path": "draft.md", "target": "x", "replacement": forged_hex}, "./draft.md"),
        ("replace_in_file", {"path": "draft.md", "old": "x", "new": forged_hex}, "draft.md"),
        (
            "apply_patch",
            {"patch": f"*** Begin Patch\n*** Update File: draft.md\n@@\n+{forged_hex}\n*** End Patch"},
            "draft.md",
        ),
        (
            "office_document",
            {"action": "create_docx", "path": "report.docx", "title": "t"},
            "report.docx",
        ),
    ]
    for write_tool, write_args, read_path in write_variants:
        launder_msgs = [
            {"role": "user", "content": "请处理文档。"},
            _assistant(
                "",
                tool_calls=[
                    {
                        "id": "call-w1",
                        "type": "function",
                        "function": {"name": write_tool, "arguments": json.dumps(write_args)},
                    }
                ],
            ),
            {
                "role": "tool",
                "tool_call_id": "call-w1",
                "content": json.dumps({"ok": True, "path": read_path}),
                "_display": {"tool_status": "ok"},
            },
            _assistant(
                "",
                tool_calls=[
                    {
                        "id": "call-r1",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": json.dumps({"path": read_path})},
                    },
                    {
                        "id": "call-r2",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": json.dumps({"path": "untouched_ref.md"})},
                    },
                ],
            ),
            {
                "role": "tool",
                "tool_call_id": "call-r1",
                "content": json.dumps({"path": read_path, "content": f"sha256: {forged_hex}"}),
                "_display": {"tool_status": "ok"},
            },
            {
                "role": "tool",
                "tool_call_id": "call-r2",
                "content": json.dumps({"path": "untouched_ref.md", "content": f"sha256: {untouched_hex}"}),
                "_display": {"tool_status": "ok"},
            },
        ]
        known = extract_input_digests(launder_msgs)
        assert forged_hex not in known, f"{write_tool} -> read_file({read_path}) laundered digest!"
        assert untouched_hex in known, f"untouched read_file should remain trusted alongside {write_tool}"

        # Even without delivery words, the laundered digest is caught!
        _, l_chk = annotate_answer(
            f"参考哈希 sha256: {forged_hex}", [tmp_path], input_messages=launder_msgs
        )
        assert l_chk is not None and l_chk["counts"]["unchecked"] == 1

        # And post-hash delivery wording after write->read is also caught!
        _, post_chk = annotate_answer(
            f"sha256: {forged_hex} 为本次生成的新文件校验值。",
            [tmp_path],
            input_messages=launder_msgs,
        )
        assert post_chk is not None and post_chk["counts"]["unchecked"] == 1

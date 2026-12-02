"""W21 §8/§8.1（第 55 回合，2026-09-27）：**回给本回合发起人本人 ⇒ 按"写"处理**。

规则：`send_message` 且 `origin.kind == "dm"` 且 **目标就是本回合入站那条消息所在的私聊对话**
（受话人＝发起人本人）⇒ 默认档自动，**必须留账**；**其余一律逐条**；**判不准就按外发处理（fail closed）**。

**红线①／红线② 一条不动**：本格只认"发回发起人自己的私聊"；群／频道、别人、别的对话一律照旧逐条
（证据＝本文件的 A／B／C 三条负向 + `test_channels_e2e`／`test_ui_refresh_e2e` 两个真实回合）。

判定在 `coworker/reply_origin.py`；origin 由引擎持有（`TurnEngine.turn_origin`，生命周期＝这一轮）。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from coworker.engine import ApprovalOutcome
from coworker.permissions import Mode
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.reply_origin import (
    REPLY_ORIGIN_REASON,
    REPLY_ORIGIN_RULE,
    reply_to_origin_target,
)
from coworker.server.manager import SessionManager

DM_ORIGIN = {
    "connector": "telegram",
    "kind": "dm",
    "channel_id": "555",
    "sender_id": "777",
    "sender_name": "Alice",
    "text": "hello",
}
TARGET_SELF = "telegram:555"


class ScriptedProvider(ProviderClient):
    def __init__(self, turns=()):
        self.turns = list(turns)

    def complete(self, **kwargs):
        return self.turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


class _OutboundMeta:
    """`requires_approval=True` ⇒ `classify()` 给 `external`（外发）。"""

    category = ""
    metadata: dict = {}
    requires_approval = True


class _Approver:
    def __init__(self):
        self.asks: list[dict] = []

    async def __call__(self, request):
        self.asks.append({"tool": request.tool_name, "reason": request.reason})
        return ApprovalOutcome.ONCE


def _engine(tmp_path, monkeypatch, *, approver, steps, mode=Mode.INTERACTIVE):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "global"))
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "vault.json"))
    mgr = SessionManager(
        workspace=tmp_path, data_dir=tmp_path / "state", provider=ScriptedProvider()
    )
    if mode is not Mode.INTERACTIVE:
        from coworker.sessions import SessionRecord

        mgr.session_store.save(SessionRecord(
            session_id="s", workspace=str(tmp_path), model="gpt-5.5",
            mode=mode.value, agent="cowork",
        ))
    engine = mgr.get_engine("s", workspace=str(tmp_path), agent="cowork", approver=approver)
    engine.compaction_settings = lambda: {"enabled": False}
    executed: list[str] = []
    if engine.registry.get("send_message") is None:
        def send_message(target="", text=""):
            executed.append(target)
            return {"ok": True, "target": target}

        send_message.__name__ = "send_message"
        engine.registry.register(
            send_message, metadata=_OutboundMeta(),
            schema={"type": "function", "function": {"name": "send_message", "parameters": {
                "type": "object", "properties": {"target": {"type": "string"},
                                                 "text": {"type": "string"}},
            }}},
        )
    engine.provider = ScriptedProvider(steps)
    return engine, executed


def _reply_steps(target):
    return [
        AssistantTurn(tool_calls=[ToolCall("c1", "send_message", {"target": target, "text": "hi"})],
                      finish_reason="tool_calls"),
        AssistantTurn(text="done"),
    ]


def _run(engine, *, source=DM_ORIGIN, text="hello"):
    async def scenario():
        return [event async for event in engine.run(text, source=source)]

    return asyncio.run(scenario())


# -- ① 判据表（纯函数；含 fail closed） -------------------------------------------------


@pytest.mark.parametrize("origin,target,expected", [
    (DM_ORIGIN, "telegram:555", "telegram:555"),                      # 私聊回本人 ✓
    (DM_ORIGIN, "telegram:555:42", "telegram:555:42"),                # 同一对话里的 thread ✓
    (DM_ORIGIN, " telegram:555 ", "telegram:555"),                    # 前后空白不影响解析 ✓
    ({**DM_ORIGIN, "kind": "channel"}, "telegram:555", ""),           # 频道 ✗
    ({**DM_ORIGIN, "kind": "group"}, "telegram:555", ""),             # 群 ✗
    (DM_ORIGIN, "telegram:999", ""),                                  # 别人 ✗（负向 C）
    (DM_ORIGIN, "telegram:5555", ""),                                 # 前缀像但不是同一对话 ✗（负向 B）
    (DM_ORIGIN, "slack:555", ""),                                     # 别的渠道 ✗（负向 B）
    (DM_ORIGIN, "555", ""),                                           # 没有平台前缀（解析不出来）✗
    (DM_ORIGIN, "#general", ""),                                      # 裸名字 ✗（不许猜）
    ({**DM_ORIGIN, "sender_id": ""}, "telegram:555", ""),             # 缺发起人 ✗
    ({**DM_ORIGIN, "channel_id": ""}, "telegram:555", ""),            # 缺对话 ✗
    ({**DM_ORIGIN, "connector": ""}, "telegram:555", ""),             # 缺渠道 ✗
    (None, "telegram:555", ""),                                       # origin 缺失 ✗（fail closed）
    ({}, "telegram:555", ""),                                         # origin 空 ✗
    ("telegram:555", "telegram:555", ""),                             # origin 不可解析 ✗
    (DM_ORIGIN, "", ""),                                              # 没给 target ✗
])
def test_the_criterion_table(origin, target, expected):
    got = reply_to_origin_target("send_message", {"target": target}, origin)
    assert got == expected, f"origin={origin} target={target!r} ⇒ {got!r}"


def test_only_send_message_is_covered():
    """别的外发工具一格都不放松（红线①）。"""
    assert reply_to_origin_target("web_fetch", {"url": "https://x"}, DM_ORIGIN) == ""
    assert reply_to_origin_target("run_shell", {"command": "curl x"}, DM_ORIGIN) == ""


# -- ② 真实回合：origin 在判定点可读 ＋ 私聊回本人不问 -----------------------------------


def test_a_real_dm_turn_reads_the_origin_at_the_decision_point(tmp_path, monkeypatch):
    approver = _Approver()
    engine, executed = _engine(tmp_path, monkeypatch, approver=approver,
                               steps=_reply_steps(TARGET_SELF))
    seen: list[dict] = []
    original = engine.permissions.reply_authority

    def spy(tool_name, arguments, metadata=None):
        seen.append({"tool": tool_name, "target": (arguments or {}).get("target"),
                     "turn_origin": dict(engine.turn_origin or {})})
        return original(tool_name, arguments, metadata)

    engine.permissions.reply_authority = spy
    _run(engine)
    assert seen, "判定点没被调用"
    assert seen[0]["turn_origin"]["connector"] == "telegram"
    assert seen[0]["turn_origin"]["kind"] == "dm"
    assert seen[0]["turn_origin"]["channel_id"] == "555"
    assert seen[0]["turn_origin"]["sender_id"] == "777"
    # 私聊回本人 ⇒ **不问人**、真的发出去了、并留了账。
    assert approver.asks == [], approver.asks
    assert executed == [TARGET_SELF], executed


def test_the_auto_allow_is_ledgered(tmp_path, monkeypatch):
    approver = _Approver()
    engine, _ = _engine(tmp_path, monkeypatch, approver=approver, steps=_reply_steps(TARGET_SELF))
    audits: list[dict] = []
    engine.audit_sink = audits.append
    _run(engine)
    rows = [row for row in audits if row.get("stage") == "reply_to_origin_allowed"]
    assert len(rows) == 1, [row.get("stage") for row in audits]
    assert rows[0]["status"] == "allowed"
    assert rows[0]["reason"] == REPLY_ORIGIN_REASON
    payload = json.loads(rows[0]["result_preview"])
    assert payload["rule"] == REPLY_ORIGIN_RULE
    assert payload["connector"] == "telegram" and payload["channel_id"] == "555"
    assert payload["sender_id"] == "777" and payload["target"] == TARGET_SELF


# -- ③ 三条负向（必给）＋ fail closed ---------------------------------------------------


@pytest.mark.parametrize("origin,target,label", [
    ({**DM_ORIGIN, "kind": "channel"}, TARGET_SELF, "A 频道"),
    ({**DM_ORIGIN, "kind": "group"}, TARGET_SELF, "A 群"),
    (DM_ORIGIN, "telegram:5555", "B 伪造 target（前缀像）"),
    (DM_ORIGIN, "slack:555", "B 伪造 target（换渠道）"),
    (DM_ORIGIN, "telegram:999", "C 另一个对话（别人）"),
])
def test_negative_abc_other_cells_still_ask(tmp_path, monkeypatch, origin, target, label):
    approver = _Approver()
    engine, executed = _engine(tmp_path, monkeypatch, approver=approver,
                               steps=_reply_steps(target))
    _run(engine, source=origin)
    assert [ask["tool"] for ask in approver.asks] == ["send_message"], (label, approver.asks)
    assert executed == [target], (label, executed)


@pytest.mark.parametrize("source", [None, {}, "telegram:555", {"kind": "dm"},
                                    {**DM_ORIGIN, "sender_id": ""}])
def test_fail_closed_without_a_usable_origin(tmp_path, monkeypatch, source):
    """origin 缺失／不可解析／字段缺一 ⇒ **回到逐条**（fail closed，不猜）。"""
    approver = _Approver()
    engine, executed = _engine(tmp_path, monkeypatch, approver=approver,
                               steps=_reply_steps(TARGET_SELF))
    _run(engine, source=source)
    assert [ask["tool"] for ask in approver.asks] == ["send_message"], (source, approver.asks)
    assert executed == [TARGET_SELF]


@pytest.mark.parametrize("junk_source", ["telegram:555", "not-a-dict", "x", b"bytes-source"])
def test_negative_non_dict_source_must_not_throw(tmp_path, monkeypatch, junk_source):
    """**类型感知的负向**（第 117 件）：`source` 被递进来一个**非 dict 的畸形值**时，引擎
    **不得抛**——第 78 件的 `turn_start` 接线写成 `dict(source) if source else {}`，
    对字符串 `"telegram:555"` 会抛 `ValueError: dictionary update sequence element #0 has
    length 1; 2 is required`，**把本该 fail-closed 的回合直接崩掉**（第 116 件修）。本用例是那条
    崩溃路径的**守门人**：畸形来源照旧 **fail-closed**（回到逐条审批），**一个都崩不得**。"""
    approver = _Approver()
    engine, executed = _engine(tmp_path, monkeypatch, approver=approver,
                               steps=_reply_steps(TARGET_SELF))
    _run(engine, source=junk_source)  # must not raise
    assert [ask["tool"] for ask in approver.asks] == ["send_message"], (junk_source, approver.asks)
    assert executed == [TARGET_SELF]


def test_the_origin_is_cleared_when_the_next_turn_has_no_source(tmp_path, monkeypatch):
    """生命周期＝这一轮：**下一轮没有来源** ⇒ origin 清空 ⇒ 那一轮又回到逐条。"""
    approver = _Approver()
    engine, _ = _engine(tmp_path, monkeypatch, approver=approver,
                        steps=_reply_steps(TARGET_SELF) + _reply_steps(TARGET_SELF))
    _run(engine)                                   # 有 origin ⇒ 不问
    assert approver.asks == []
    _run(engine, source=None)                      # 没有 origin ⇒ 逐条
    assert [ask["tool"] for ask in approver.asks] == ["send_message"], approver.asks


def test_auto_mode_uses_the_same_cell(tmp_path, monkeypatch):
    """`Mode.AUTO` 下也是**这一格**在说话（钩子在"full access"之前 ⇒ 审计里引用的是它）。"""
    approver = _Approver()
    engine, executed = _engine(tmp_path, monkeypatch, approver=approver,
                               steps=_reply_steps(TARGET_SELF), mode=Mode.AUTO)
    audits: list[dict] = []
    engine.audit_sink = audits.append
    _run(engine)
    assert executed == [TARGET_SELF] and approver.asks == []
    rows = [row for row in audits if row.get("stage") == "reply_to_origin_allowed"]
    assert rows and rows[0]["reason"] == REPLY_ORIGIN_REASON, [r.get("stage") for r in audits]

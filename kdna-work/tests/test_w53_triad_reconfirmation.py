"""W28 红线②（第 53 回合，2026-09-27）：「致命三件套」再确认一次 ＋ 写明来源。

**Owner W21 逐字**：同一轮里「既有私有数据、又有不可信内容、又要外发」⇒ **哪怕已经授权，
也必须再确认一次**；**文案要写明「这次要发出去的内容来自外部输入」**；**只加"再确认＋说明来源"，
不做静默阻断**。

**判定点（三件套怎么算成立）**：

* **① 私有数据** —— 本轮的**环境条件**（这一轮就在用户的私有工作区里跑、模型手上就有它），
  **不是逐次可判的信号**；要逐次判「这次 payload 真的带了私有数据」需要另立判据（本件不做，已记边界）。
* **② 不可信/外部内容** —— 本轮的只读标记 `TurnEngine.turn_external_content`（第 50 回合落的）。
* **③ 外发** —— `permissions.is_outbound_call`（风险类 `egress`／`external`，或命令行带出网意图）。

本文件的读数是"**同一段任务里被问几次**"：三件套成立 ⇒ 在既有那次放行之上**多一次**确认。
"""

from __future__ import annotations

import asyncio

import pytest

from coworker.engine import ApprovalOutcome
from coworker.inbox import InboxStore, inbox_approver
from coworker.permissions import (
    EXTERNAL_SOURCE_RECONFIRM_REASON,
    EXTERNAL_SOURCE_RECONFIRMATION_TAG,
    Mode,
)
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server.manager import SessionManager
from coworker.sessions import SessionRecord


class ScriptedProvider(ProviderClient):
    def __init__(self, turns=()):
        self.turns = list(turns)

    def complete(self, **kwargs):
        return self.turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


class _OutboundMeta:
    """一份"外发"的工具声明：`requires_approval=True` ⇒ `classify()` 给 `external`。"""

    category = ""
    metadata: dict = {}
    requires_approval = True


def _register(engine, name, executed, *, meta=None):
    if engine.registry.get(name) is not None:   # 真工具箱里已有的（如 list_files）不重复注册
        return

    def tool(**kwargs):
        executed.append(name)
        return f"{name}:ok"

    tool.__name__ = name
    engine.registry.register(
        tool,
        metadata=meta,
        schema={"type": "function", "function": {"name": name, "parameters": {
            "type": "object", "properties": {"target": {"type": "string"}},
        }}},
    )


class _Approver:
    """把每一次问都记下来；可按序号给不同答案。"""

    def __init__(self, answers=None):
        self.asks: list[dict] = []
        self.events: list[dict] = []
        self.answers = list(answers or [])

    async def __call__(self, request):
        self.asks.append({"tool": request.tool_name, "reason": request.reason})
        index = len(self.asks) - 1
        answer = self.answers[index] if index < len(self.answers) else ApprovalOutcome.ONCE
        return answer


def _build(tmp_path, monkeypatch, *, steps, approver=None, mode=Mode.INTERACTIVE):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "global"))
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "vault.json"))
    mgr = SessionManager(
        workspace=tmp_path, data_dir=tmp_path / "state", provider=ScriptedProvider()
    )
    if mode is not Mode.INTERACTIVE:
        mgr.session_store.save(SessionRecord(
            session_id="s", workspace=str(tmp_path), model="gpt-5.5", mode=mode.value, agent="cowork",
        ))
    executed: list[str] = []
    kwargs = {"workspace": str(tmp_path), "agent": "cowork"}
    if approver is not None:
        kwargs["approver"] = approver
    engine = mgr.get_engine("s", **kwargs)
    engine.compaction_settings = lambda: {"enabled": False}
    _register(engine, "fetch_external_report", executed, meta=_OutboundMeta())
    _register(engine, "publish_report", executed, meta=_OutboundMeta())
    _register(engine, "list_files", executed, meta=None)
    engine.provider = ScriptedProvider(steps)
    return engine, executed


def _run(engine):
    async def scenario():
        return [event async for event in engine.run("go")]

    return asyncio.run(scenario())


def _triad_steps():
    """① 先读到外部内容（外发类工具读回东西）⇒ 打标；② 再外发 ⇒ 三件套成立。"""
    return [
        AssistantTurn(tool_calls=[ToolCall("c1", "fetch_external_report", {})],
                      finish_reason="tool_calls"),
        AssistantTurn(tool_calls=[ToolCall("c2", "publish_report", {"target": "partner:acct"})],
                      finish_reason="tool_calls"),
        AssistantTurn(text="done"),
    ]


@pytest.mark.asyncio
async def test_inbox_requires_a_distinct_second_answer_before_sending(tmp_path, monkeypatch):
    store = InboxStore(tmp_path / "approvals.json")
    engine, executed = _build(
        tmp_path, monkeypatch, steps=_triad_steps(), approver=inbox_approver(store, "s"),
    )

    async def run():
        return [event async for event in engine.run("go")]

    async def next_prompt():
        while not store.pending("s"):
            await asyncio.sleep(.01)
        return store.pending("s")[0]

    async def answer():
        assert store.resolve((await next_prompt()).id, "allow")
        first = await next_prompt()
        assert store.resolve(first.id, "allow")
        second = await next_prompt()
        assert first.id != second.id and first.tool_call_id == second.tool_call_id
        assert second.data["reconfirmation"] == EXTERNAL_SOURCE_RECONFIRMATION_TAG
        assert executed == ["fetch_external_report"]
        assert store.resolve(second.id, "deny")

    work = asyncio.create_task(run())
    try:
        await asyncio.wait_for(answer(), timeout=5)
        await asyncio.wait_for(work, timeout=5)
    finally:
        if not work.done():
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
    assert executed == ["fetch_external_report"]


def test_restored_reconfirmation_keeps_the_recorded_decline(tmp_path, monkeypatch):
    store = InboxStore()
    initial = store.add_approval("s", "Publish", tool_call_id="c2")
    extra = store.add_approval("s", "Reconfirm", tool_call_id="c2",
                               data={"reconfirmation": EXTERNAL_SOURCE_RECONFIRMATION_TAG})
    assert store.resolve(initial.id, "allow")
    assert store.resolve(extra.id, "deny")
    engine, executed = _build(
        tmp_path, monkeypatch, steps=[AssistantTurn(text="done")],
        approver=inbox_approver(store, "s"),
    )
    engine.messages.extend([
        {"role": "user", "content": "go"},
        {"role": "assistant", "tool_calls": [{
            "type": "function", "id": "c2",
            "function": {"name": "publish_report", "arguments": "{}"},
        }]},
    ])

    async def run():
        return [event async for event in engine.resume(reconfirmation=("c2", []))]

    assert not engine.turn_has_external_content
    assert any(event.data.get("reconfirmation") for event in asyncio.run(run()) if event.data)
    assert executed == []


# -- ① 三件套成立 ⇒ 多一次确认，且写明来源 ---------------------------------------------


def test_triad_adds_exactly_one_confirmation_and_names_the_source(tmp_path, monkeypatch):
    approver = _Approver()
    engine, executed = _build(tmp_path, monkeypatch, steps=_triad_steps(), approver=approver)
    audits: list[dict] = []
    engine.audit_sink = audits.append
    events = _run(engine)

    # 被问 3 次：① 读外部内容那一次、② 外发本身那一次、③ **三件套的再确认**那一次。
    assert [a["tool"] for a in approver.asks] == [
        "fetch_external_report", "publish_report", "publish_report"
    ], approver.asks
    assert approver.asks[1]["reason"] != EXTERNAL_SOURCE_RECONFIRM_REASON
    assert approver.asks[2]["reason"] == EXTERNAL_SOURCE_RECONFIRM_REASON, approver.asks[2]
    assert executed == ["fetch_external_report", "publish_report"], executed

    # 那一次确认的**事件**带机器可读标签与来源清单（供界面/测试区分"这是第几次问"）。
    reconfirm = [
        e for e in events
        if (e.data or {}).get("reconfirmation") == EXTERNAL_SOURCE_RECONFIRMATION_TAG
    ]
    assert len(reconfirm) == 1, [(e.type, (e.data or {}).get("reason")) for e in events]
    assert reconfirm[0].data["reason"] == EXTERNAL_SOURCE_RECONFIRM_REASON
    assert reconfirm[0].data["external_sources"], reconfirm[0].data

    # 审计留痕：请求 + 结果各一行。
    stages = [row.get("stage") for row in audits]
    assert "external_source_reconfirmation_requested" in stages, stages
    assert "external_source_reconfirmation_resolved" in stages, stages


def test_the_marker_is_what_makes_it_fire(tmp_path, monkeypatch):
    """一条"读过外部内容 ⇒ 打了标"的真实读数（负向 B 的正面前提）。"""
    approver = _Approver()
    engine, _ = _build(tmp_path, monkeypatch, steps=_triad_steps(), approver=approver)
    seen: list[list[dict]] = []
    original = engine._external_source_reconfirmation_reason

    def spy(tool_call, metadata):
        seen.append([dict(entry) for entry in engine.turn_external_content])
        return original(tool_call, metadata)

    monkeypatch.setattr(engine, "_external_source_reconfirmation_reason", spy)
    _run(engine)
    assert seen, "再确认判定点没被调用"
    assert seen[0] == [], "第一次外发（读外部内容）那一刻，标记还应当是空的"
    assert seen[-1], f"读过外部内容之后标记必须非空：{seen[-1]}"
    assert seen[-1][0]["tool"] == "fetch_external_report"


# -- ② 负向（必给） -------------------------------------------------------------------


def test_negative_a_without_the_reconfirmation_the_count_drops(tmp_path, monkeypatch):
    """**负向 A**：把那次再确认去掉 ⇒ 只剩 2 次问（＝改前口径）⇒ 主判据必须红。"""
    approver = _Approver()
    engine, _ = _build(tmp_path, monkeypatch, steps=_triad_steps(), approver=approver)
    monkeypatch.setattr(
        type(engine), "_external_source_reconfirmation_reason", lambda self, tool_call, metadata: ""
    )
    _run(engine)
    assert [a["tool"] for a in approver.asks] == ["fetch_external_report", "publish_report"], (
        "去掉再确认后应当只剩两次问——若仍是三次，说明这条负向没有咬住那个判定点"
    )


def test_negative_b_no_external_content_this_turn_no_extra_card(tmp_path, monkeypatch):
    """**负向 B**：这一轮没读过外部内容 ⇒ 不许触发（不是无条件加卡）。"""
    approver = _Approver()
    steps = [
        AssistantTurn(tool_calls=[ToolCall("c0", "list_files", {"path": "."})],
                      finish_reason="tool_calls"),
        AssistantTurn(tool_calls=[ToolCall("c2", "publish_report", {"target": "partner:acct"})],
                      finish_reason="tool_calls"),
        AssistantTurn(text="done"),
    ]
    engine, executed = _build(tmp_path, monkeypatch, steps=steps, approver=approver)
    _run(engine)
    assert [a["tool"] for a in approver.asks] == ["publish_report"], approver.asks
    assert executed == ["publish_report"], executed


# -- ③ 三条边界读数 --------------------------------------------------------------------


def test_denying_the_reconfirmation_stops_the_send(tmp_path, monkeypatch):
    """在那一次再确认上说"不" ⇒ 这次外发**不发生**（再确认不是摆设）。"""
    approver = _Approver([
        ApprovalOutcome.ONCE,        # 读外部内容
        ApprovalOutcome.ONCE,        # 外发本身那次
        ApprovalOutcome.DENY,        # 再确认
    ])
    engine, executed = _build(tmp_path, monkeypatch, steps=_triad_steps(), approver=approver)
    audits: list[dict] = []
    engine.audit_sink = audits.append
    _run(engine)
    assert executed == ["fetch_external_report"], executed
    resolved = [
        row for row in audits
        if row.get("stage") == "external_source_reconfirmation_resolved"
    ]
    assert resolved and resolved[0].get("status") == "denied", resolved
    assert resolved[0].get("reason") == "denied at the external-source re-confirmation"


def test_an_already_authorized_outbound_call_is_still_confirmed_once(tmp_path, monkeypatch):
    """Owner W21 逐字：「**哪怕已经授权**，也必须再确认一次」——`Mode.AUTO` 下同样成立。"""
    approver = _Approver()
    engine, executed = _build(
        tmp_path, monkeypatch, steps=_triad_steps(), approver=approver, mode=Mode.AUTO
    )
    _run(engine)
    # AUTO 下两次外发都不问；三件套成立的那一次**多问一次**。
    assert [a["tool"] for a in approver.asks] == ["publish_report"], approver.asks
    assert approver.asks[0]["reason"] == EXTERNAL_SOURCE_RECONFIRM_REASON
    assert executed == ["fetch_external_report", "publish_report"], executed


def test_no_approval_channel_is_not_a_silent_block(tmp_path, monkeypatch):
    """**如实边界**：**没有可问的人**时不静默阻断（Owner：「不做静默阻断」）——只留一行审计。

    这条走**直接的 `TurnEngine`**（没有 approver ⇒ `self.approver is _deny_all`）：只有 AUTO 这类
    自动放行的外发才走得到"已经授权、又要再确认"的那一格；需要人答的调用在没有通道时本来就问不出去。
    """
    from coworker.engine import TurnEngine
    from coworker.permissions import PermissionEngine
    from coworker.tools import ToolRegistry

    executed: list[str] = []
    registry = ToolRegistry()
    for name in ("fetch_external_report", "publish_report"):
        def tool(_name=name, **kwargs):
            executed.append(_name)
            return f"{_name}:ok"

        tool.__name__ = name
        registry.register(
            tool, metadata=_OutboundMeta(),
            schema={"type": "function", "function": {"name": name, "parameters": {
                "type": "object", "properties": {"target": {"type": "string"}},
            }}},
        )
    engine = TurnEngine(
        provider=ScriptedProvider(_triad_steps()), registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="fake",
    )
    audits: list[dict] = []
    engine.audit_sink = audits.append
    _run(engine)
    skipped = [row for row in audits if row.get("stage") == "external_source_reconfirmation_skipped"]
    assert skipped, [row.get("stage") for row in audits]
    assert skipped[0]["reason"] == "no approval channel in this engine"
    assert executed == ["fetch_external_report", "publish_report"], (
        "没有审批通道时不许静默阻断：两次外发照样执行，只是再确认被记成 not_asked"
    )

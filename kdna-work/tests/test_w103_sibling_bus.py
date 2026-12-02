"""**W39① · 兄弟消息（子代理之间的直达通道）**（第 103 回合，2026-09-28）。

**外部参照（照抄口径、不假装对齐）**：**Claude Code 有 `SendMessage`／`ListAgents`；opencode 没有** ——
这是**我们自己设计**的一格。
**复用既有语义**：地址簿＝`subagents/runtime` 的活引擎注册表；投递＝既有的 `engine.queue_steering`；
发送＝**一次普通工具调用**（照走既有授权链）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from coworker.subagents import bus, runtime


class _Recorder:
    """假引擎：只记"收到了什么"（**零模型成本**地量通路的形状）。"""

    def __init__(self) -> None:
        self.inbox: list[tuple[str, dict | None]] = []

    def queue_steering(self, text: str, source: dict | None = None) -> None:
        self.inbox.append((text, source))


@pytest.fixture(autouse=True)
def _clean_bus():
    bus.reset()
    yield
    bus.reset()


def _pair(name: str = "g1") -> tuple[bus.SiblingBus, _Recorder, _Recorder]:
    b = bus.bus_for(name)
    a1, a2 = _Recorder(), _Recorder()
    for agent_id, engine in (("a1", a1), ("a2", a2)):
        b.join(agent_id, name)
        runtime.register(agent_id, engine)
    return b, a1, a2


# ── (i) 两个兄弟协作完成一件"需互相确认"的活 ────────────────────────────────


def test_two_siblings_coordinate_a_handshake_without_the_parent():
    """**A 做完前半 → 通知 B → B 做完后半并回一条确认**：整件事**不经过父**。"""

    b, a1, a2 = _pair()
    done: list[str] = []

    # A：做完自己的那一半，给兄弟发一条
    done.append("A: schema")
    first = b.send(sender="a1", recipient="a2", body="schema done — you can start")
    assert first["ok"] is True

    # B：**它自己的下一步**就拿到了那条（不是父转的）
    assert a2.inbox and a2.inbox[-1][0] == "[sibling message from a1] schema done — you can start"
    assert a2.inbox[-1][1]["kind"] == "sibling_message"
    assert a2.inbox[-1][1]["from"] == "a1"
    b.drain("a2")

    # B：做完并回一条确认；A 也直接收到
    done.append("B: migration")
    second = b.send(sender="a2", recipient="a1", body="migration done — handshake complete")
    assert second["ok"] is True
    assert a1.inbox and "handshake complete" in a1.inbox[-1][0]

    assert done == ["A: schema", "B: migration"]


# ── (ii) 消息可逐条回放 ────────────────────────────────────────────────────


def test_messages_replay_one_by_one():
    b, _a1, _a2 = _pair()
    b.send(sender="a1", recipient="a2", body="one")
    b.send(sender="a2", recipient="a1", body="two")
    b.send(sender="a1", recipient="a2", body="three")

    rows = b.transcript("g1")

    assert [(r["seq"], r["from"], r["to"], r["body"]) for r in rows] == [
        (1, "a1", "a2", "one"), (2, "a2", "a1", "two"), (3, "a1", "a2", "three")]
    assert all(r["state"] == "delivered" for r in rows)
    assert all("ts" in r and "chars" in r for r in rows)      # **审计字段齐全**


# ── (iii) 不经父转发：证据是"投递写到了收件方自己的引擎" ────────────────────


def test_delivery_lands_in_the_recipients_own_engine_not_a_parent_relay():
    b, a1, a2 = _pair()
    parent = _Recorder()                     # 父：**只是旁观者**，总线里根本没有它的成员身份

    b.send(sender="a1", recipient="a2", body="direct")

    assert len(a2.inbox) == 1                # 收件方**自己的引擎**收到了
    assert a1.inbox == []                    # 发送方没有收到自己的消息
    assert parent.inbox == []                # **父没有被经过**
    assert b.members == {"a1": "g1", "a2": "g1"}   # 父不在成员表里 ⇒ 它不参与投递


# ── 负向 A：收件方不存在／已结束 ⇒ 必须显式报错，不许静默丢 ──────────────────


@pytest.mark.parametrize("recipient,needle", [
    ("ghost", "no live sibling"),
    ("", "recipient is required"),
])
def test_negative_a_unknown_recipient_is_an_explicit_error(recipient, needle):
    b, _a1, a2 = _pair()

    out = b.send(sender="a1", recipient=recipient, body="hi")

    assert out["ok"] is False and needle in out["error"]
    assert out["record"]["state"].startswith("refused:")
    assert a2.inbox == []                                   # **没有静默投递**
    assert b.transcript("g1")[-1]["state"].startswith("refused:")   # **也留痕**


def test_negative_a_finished_recipient_is_an_explicit_error():
    b, _a1, a2 = _pair()
    b.leave("a2")                                           # 收件方**已结束**

    out = b.send(sender="a1", recipient="a2", body="hi")

    assert out["ok"] is False and "already finished" in out["error"]
    assert a2.inbox == []


def test_cross_parent_is_refused():
    b = bus.bus_for("g1")
    b.join("a1", "g1")
    b.join("b1", "g2")                                      # 另一个父的孩子
    runtime.register("b1", _Recorder())

    out = b.send(sender="a1", recipient="b1", body="hi")

    assert out["ok"] is False and "not a sibling" in out["error"]


def test_inbox_and_body_limits_are_explicit_errors():
    b, _a1, a2 = _pair()

    too_long = b.send(sender="a1", recipient="a2", body="x" * (bus.MAX_BODY_CHARS + 1))
    assert too_long["ok"] is False and "body too long" in too_long["error"]

    for _ in range(bus.MAX_PENDING_PER_AGENT):
        assert b.send(sender="a1", recipient="a2", body="tick")["ok"] is True
    full = b.send(sender="a1", recipient="a2", body="one more")
    assert full["ok"] is False and "inbox full" in full["error"]
    assert len(a2.inbox) == bus.MAX_PENDING_PER_AGENT


# ── 负向 B：绕过审批语义 ⇒ 被拦 ────────────────────────────────────────────


def test_negative_b_the_send_rides_the_existing_permission_path(tmp_path):
    """**发送就是一次普通工具调用**：**没有第二条放行路径** —— 权限引擎说不行，就**发不出去**。"""

    import asyncio
    from types import SimpleNamespace

    from coworker.server.manager import SessionManager
    from coworker.providers import ToolCall

    b, a1, a2 = _pair()
    ws = tmp_path / "ws"
    ws.mkdir()
    manager = SessionManager(workspace=ws, data_dir=tmp_path / "state")
    engine = manager.get_engine("perm", agent="cowork", workspace=str(ws))
    engine.registry.register_all(bus.sibling_message_tools(agent_id="a1", bus_name="g1"))

    # ① **走既有授权链**：正常那条路上，这条工具被权限引擎看过（决定里给得出理由）。
    spec = engine.registry.get("message_sibling")
    decision = engine.permissions.evaluate("message_sibling", {"to": "a2", "body": "hi"},
                                           spec.metadata)
    assert decision.allowed is True and decision.reason          # **有裁决、有理由** ⇒ 没有旁路

    # ② **引擎权限封套说不行**（既有语义里只能"收紧"的那一格）⇒ 调用**被拦**、消息**一条都不动**。
    engine.permissions.engine_envelope = lambda *_a, **_k: SimpleNamespace(
        allowed=False, reason="sibling messages are off for this engine")
    before = len(b.transcript("g1"))

    async def go():
        call = ToolCall(id="c1", name="message_sibling", arguments={"to": "a2", "body": "nope"})
        return [e async for e in engine._handle_tool_calls([call])]

    events = asyncio.run(go())

    assert any("denied" in str((e.data or {}).get("status", "")) for e in events)
    assert a2.inbox == []                                    # **没投出去**
    assert len(b.transcript("g1")) == before                 # **总线上一条都没多**


# ── 默认关：不注册新工具 ⇒ 池仍是 94 件 ────────────────────────────────────


def test_default_off_keeps_the_tool_pool_at_94(tmp_path):
    from coworker.server.manager import SessionManager

    ws = tmp_path / "ws"
    ws.mkdir()
    manager = SessionManager(workspace=ws, data_dir=tmp_path / "state")
    engine = manager.get_engine("pool", agent="cowork", workspace=str(ws))

    assert len(engine.registry.schemas()) == 97               # 94 原生 ＋ W33 取回那件 ＋ find_symbol ＋ office_document；**一件不删**
    assert engine.registry.get("message_sibling") is None    # **默认关 ⇒ 不挂这一件**


def test_enabled_flag_registers_the_tool_without_touching_the_default_pool(tmp_path):
    from coworker.server.manager import SessionManager

    ws = tmp_path / "ws2"
    (ws / ".coworker").mkdir(parents=True)
    (ws / ".coworker" / "config.toml").write_text("sibling_messages = true\n", encoding="utf-8")
    class _Runner:                                           # 只借 `workspace` 一个字段
        workspace = ws

    assert bus.enabled(_Runner()) is True                    # **开档可被检出**（挂工具走 runner 那条路）
    off = _Runner(); off.workspace = tmp_path / "ws"         # 默认关的那一份
    assert bus.enabled(off) is False

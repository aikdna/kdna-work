"""W28 最小红线（第 50 回合，2026-09-27）。

红线①：**外发永远逐条** —— 「一次授权」（会话内的 *始终允许*）**不许**覆盖离开这台机器的动作，
任何档位、任何持久化路径都不行。红线② 的前置小件：**「本轮含外部内容」标记**（只标记、不阻断）。

判据只认风险类（`egress`／`external` 两类都算「离开了这台机器」，`coworker/risk.py` 的定义）：
这条口径与「同类」实现的另外两种候选（命令白名单／工具名字面表）相比最小也最稳——
它是宿主代码里已经存在的那张声明表，不新增第二份名单。

**另一条路（本件当时留的边界）已在第 51 回合立成件**：经 shell（`exec` 类）把内容发出去
原本不在本类里 —— 现在由 `risk.shell_egress_reason` 判「带出网意图的命令行」，落进同一条红线①；
见 `tests/test_w51_shell_egress.py`（含「它只是提高成本，不是完备防护」的说明）。
"""

from __future__ import annotations

import asyncio

from coworker.engine import TurnEngine
from coworker.engine import ApprovalOutcome
from coworker.permissions import (
    OUTBOUND_NO_STANDING_REASON,
    OUTBOUND_RISKS,
    Mode,
    PermissionEngine,
    is_outbound,
)
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.risk import RiskClass, classify
from coworker.server.manager import SessionManager, _grants_of
from coworker.tools import ToolRegistry


class ScriptedProvider(ProviderClient):
    def __init__(self, turns):
        self.turns = list(turns)

    def complete(self, **kwargs):
        return self.turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


class _Meta:
    """The slice of aisuite tool metadata the permission engine reads."""

    def __init__(self, category="", requires_approval=False, effect=None, metadata=None):
        self.category = category
        self.requires_approval = requires_approval
        self.metadata = metadata or ({"effect": effect} if effect else {})


# -- 红线① 的判据 -----------------------------------------------------------------


def test_the_two_it_left_the_machine_classes_are_the_outbound_set():
    assert OUTBOUND_RISKS == frozenset({RiskClass.EGRESS, RiskClass.EXTERNAL})
    assert is_outbound(RiskClass.EGRESS) and is_outbound(RiskClass.EXTERNAL)
    assert not is_outbound(RiskClass.READ)
    assert not is_outbound(RiskClass.WRITE_LOCAL)
    assert not is_outbound(RiskClass.EXEC)
    # 具名的外发渠道按名字就能认（不必等运行时 metadata）。
    assert classify("web_fetch") is RiskClass.EGRESS
    assert "never covered by a standing approval" in OUTBOUND_NO_STANDING_REASON


# -- 红线① 的负向 A：把外发并入「一次授权」⇒ 必须被拒 -------------------------------


def test_negative_a_one_time_grant_refuses_to_record_an_outbound_channel(tmp_path):
    """记录这道门：`allow_tool_for_session` 对外发渠道**拒绝记录**并如实返回 False。"""
    eng = PermissionEngine(workspace_root=tmp_path, mode=Mode.INTERACTIVE)
    assert eng.allow_tool_for_session("web_fetch") is False, "外发不许被一次授权记住"
    assert "web_fetch" not in eng.session_allow_tools, "外发不许进会话白名单"
    # 具名外部服务的门也一样（工具自己声明要批准 ⇒ `external` 类）。
    assert eng.allow_tool_for_session("send_money", _Meta(requires_approval=True)) is False, "具名外部服务同样逐条"
    assert "send_money" not in eng.session_allow_tools, "external 类不许进会话白名单"
    # 非外发类照旧记（对照组：这条规则不是把「始终允许」整格关掉）。
    assert eng.allow_tool_for_session("write_file") is True, "对照组：本地写仍可被一次授权"
    assert "write_file" in eng.session_allow_tools


def test_negative_a_injected_session_allow_still_cannot_cover_outbound(tmp_path):
    """判定这道门：就算外发渠道**已经被塞进** `session_allow_tools`，它仍然要问人。"""
    meta = _Meta(requires_approval=True)
    eng = PermissionEngine(workspace_root=tmp_path, mode=Mode.INTERACTIVE)
    eng.session_allow_tools.add("send_money")  # 绕过记录门，直接注入
    d = eng.evaluate("send_money", {"target": "acct-1"}, meta)
    assert not d.allowed and d.needs_user, "external 类即使被注入也不许放行"

    # 需要批准的外发渠道（`egress` 且工具自己声明要批准）：同样不被会话白名单放行。
    gated_egress = PermissionEngine(workspace_root=tmp_path, mode=Mode.INTERACTIVE)
    gated_egress.session_allow_tools.add("web_fetch")
    d2 = gated_egress.evaluate(
        "web_fetch", {"url": "https://example.com/"}, _Meta(requires_approval=True)
    )
    assert not d2.allowed and d2.needs_user, "需要批准的外发渠道即使被注入也要问人"


def test_negative_a_persisted_grants_never_carry_outbound(tmp_path, monkeypatch):
    """持久化这道门：会话记录跨重启留下来，所以外发绝不进那份账，重载也不放行。"""
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "global"))
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "vault.json"))
    mgr = SessionManager(
        workspace=tmp_path, data_dir=tmp_path / "sessions", provider=ScriptedProvider([])
    )
    eng = mgr.get_engine("one")
    eng.permissions.session_allow_tools.update({"web_fetch", "write_file"})

    grants = _grants_of(eng)
    assert grants == {"tools": ["write_file"], "commands": []}, "外发不许进持久化账"

    # 旧记录里若本来混着一条外发（历史写下的），重载时也必须失效。
    eng.permissions.session_allow_tools.clear()
    SessionManager._apply_grants(eng, {"tools": ["web_fetch", "write_file"]})
    assert "web_fetch" not in eng.permissions.session_allow_tools, "旧记录里的外发重载后也失效"
    assert "write_file" in eng.permissions.session_allow_tools, "对照组：旧记录里的本地写照旧放行"


# -- 红线② 前置小件：「本轮含外部内容」标记（只标记、不阻断） -------------------------


def _tool_engine(tmp_path, tool_name, arguments, result="ok"):
    registry = ToolRegistry()

    def thumb(**kwargs):
        return result

    thumb.__name__ = tool_name
    registry.register(
        thumb,
        schema={"type": "function", "function": {"name": tool_name, "parameters": {
            "type": "object", "properties": {key: {"type": "string"} for key in arguments},
        }}},
    )
    engine = TurnEngine(
        provider=ScriptedProvider([
            AssistantTurn(tool_calls=[ToolCall("c1", tool_name, arguments)],
                          finish_reason="tool_calls"),
            AssistantTurn(text="done"),
        ]),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="fake",
    )
    return engine


def _run(engine):
    async def collect():
        return [event async for event in engine.run("go")]

    return asyncio.run(collect())


async def _always(_request):
    """审批桩：人点了「始终允许」。"""
    return ApprovalOutcome.ALWAYS_TOOL


def _manager_engine(tmp_path, *, approver):
    mgr = SessionManager(
        workspace=tmp_path, data_dir=tmp_path / "state", provider=ScriptedProvider([])
    )
    engine = mgr.get_engine("session", workspace=str(tmp_path), approver=approver)
    engine.compaction_settings = lambda: {"enabled": False}
    return mgr, engine


def test_marker_records_a_successful_read_from_off_the_machine(tmp_path):
    engine = _tool_engine(tmp_path, "web_fetch", {"url": "https://example.com/page"})
    _run(engine)
    assert engine.turn_external_content == [
        {"tool": "web_fetch", "target": "https://example.com/page"}
    ]
    assert engine.turn_has_external_content is True


def test_negative_marker_stays_empty_when_nothing_came_from_outside(tmp_path):
    """② 的负向：**没读过外部内容就不许打标**（本地工具走一整轮，标记仍是空的）。"""
    engine = _tool_engine(tmp_path, "list_files", {"path": "."})
    _run(engine)
    assert engine.turn_external_content == []
    assert engine.turn_has_external_content is False


def test_negative_marker_needs_a_successful_read_not_merely_an_attempt(tmp_path):
    """打标的判据是「读回来了」：执行失败的那一次不算读过。"""
    engine = _tool_engine(
        tmp_path, "web_fetch", {"url": "https://example.com/"}, result={"error": "boom"}
    )
    _run(engine)
    assert engine.turn_external_content == []
    assert engine.turn_has_external_content is False


def test_marker_lifetime_is_one_turn(tmp_path):
    """生命周期＝这一轮：下一轮开头清空（`TURN_START` 起、`TURN_END` 止）。"""
    engine = _tool_engine(tmp_path, "web_fetch", {"url": "https://example.com/"})
    _run(engine)
    assert engine.turn_has_external_content is True
    engine._turn_start_event("next turn")
    assert engine.turn_external_content == []
    assert engine.turn_has_external_content is False


# -- 红线① 在真实审批回合里的读数：同一段任务里外发被问几次 ---------------------------


def test_always_approval_on_an_outbound_tool_is_not_remembered(tmp_path, monkeypatch):
    """人在外发卡上点「始终允许」：这一次放行，但**记不下**——下一件同类仍然会问。

    改前读数：同一段任务里外发被问 **1** 次（第 2 次起由会话白名单静默放行）。
    改后读数：同一段任务里外发被问 **2** 次（点过「始终允许」的下一件照样有卡）。
    """
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "global"))
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "vault.json"))
    _manager, engine = _manager_engine(tmp_path, approver=_always)

    def send_money(target="acct"):
        return "sent"

    send_money.__name__ = "send_money"
    engine.registry.register(
        send_money,
        metadata=_Meta(requires_approval=True),
        schema={"type": "function", "function": {"name": "send_money", "parameters": {
            "type": "object", "properties": {"target": {"type": "string"}},
        }}},
    )
    audits: list[dict] = []
    engine.audit_sink = audits.append

    async def scenario():
        engine.provider = ScriptedProvider([
            AssistantTurn(tool_calls=[ToolCall("c1", "send_money", {"target": "acct-1"})],
                          finish_reason="tool_calls"),
            AssistantTurn(text="done"),
        ])
        return [event async for event in engine.run("pay it")]

    asyncio.run(scenario())

    # 记不下：名字没进会话白名单，审计里有机器可读的一行。
    assert "send_money" not in engine.permissions.session_allow_tools, "外发不许被记住"
    assert any(
        row.get("stage") == "standing_approval_refused"
        and OUTBOUND_NO_STANDING_REASON in str(row.get("reason", ""))
        for row in audits
    ), "点过「始终允许」却记不下，这件事必须留痕"

    # 改后的真实读数：第二件同类**照样有卡**（没有会话白名单这条捷径）。
    d = engine.permissions.evaluate("send_money", {"target": "acct-2"}, _Meta(requires_approval=True))
    assert not d.allowed and d.needs_user, "同一段任务里的第二件外发必须再问一次"

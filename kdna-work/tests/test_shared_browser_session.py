"""17e 共享浏览器会话的**单元判据**（不启动浏览器；真链路由
``e2e-workspace/verify_shared_browser.py`` 负责）。

这里钉死四件事，每一件都是一条可以在别人机器上复跑的断言：

1. **意图表用的是既有工具名**——``INTENT_POLICY`` 里的每个 ``tool`` 都能在连接器登记表里
   找到，且漏斗给出的风险类别与登记表的 read/write 一致。新造一个工具名 = 给漏斗留旁路，
   所以这条是"没有第二条漏斗"的机器判据，不是散文。
2. **只读浏览与会改变外部世界的操作分得开**——读不拦；``browser_click`` 一类在交互模式下
   必须批准；无人值守时出网（``egress``）进审批而不是自批。
3. **人在回路四态**——迁移有事件、非法迁移具名拒绝、接管后 agent 停手、接管作废待批动作。
4. **事件流形状与 B4 项目事件流逐字相同**，且回放与现状对账（缺事件 / 乱序会被抓）。
"""

from __future__ import annotations

import socket as _socket
from typing import Any

import pytest

from coworker.browser.session import (
    ACTION_REQUIRES_APPROVAL,
    ADDRESS_GUARD_REFUSED,
    AGENT_BLOCKED_BY_HUMAN,
    AGENT_CANNOT_SELF_APPROVE,
    APPROVAL_VOIDED_BY_TAKEOVER,
    HUMAN_ACTION_REQUIRES_TAKEOVER,
    ILLEGAL_TRANSITION,
    INTENT_POLICY,
    SESSION_CLOSED,
    SURFACE_MISMATCH,
    BrowserSessionError,
    SessionEvent,
    SessionState,
    SharedBrowserSession,
    event_shape_matches_project_stream,
)
from coworker.connectors.tool_defs import TOOL_DEFS, approval_for_tool
from coworker.permissions import Mode, PermissionEngine
from coworker.risk import RiskClass, classify

_REGISTERED = {d.name: d for d in TOOL_DEFS}


@pytest.fixture(autouse=True)
def _resolve_fixture_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    """夹具主机名解析成一个**可公开**地址，别的解析原样放行。

    ``coworker.web.guard`` 按"这个名字解析出来的地址"判目的地在不在本机网段；夹具里的
    ``shared.test`` 不是真域名，不解析就会在地址守卫那一关被拒（那是**另一条**判据）。
    这条替身解析只覆盖夹具用的两个名字，其余走真解析。
    """

    original = _socket.getaddrinfo
    fixture_hosts = {"shared.test", "shared-browser.test"}

    def resolver(host: Any, port: Any, *args: Any, **kw: Any):  # type: ignore[no-untyped-def]
        if isinstance(host, str) and host in fixture_hosts:
            return [(_socket.AF_INET, _socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        return original(host, port, *args, **kw)

    monkeypatch.setattr(_socket, "getaddrinfo", resolver)


class _Driver:
    """内存替身：只满足 :class:`coworker.browser.session.BrowserDriver` 的形状。"""

    def __init__(self, surface_id: str = "surface-1") -> None:
        self.surface_id = surface_id
        self.url = ""
        self.fact = "vans=7"
        self.clicks: list[str] = []

    def navigate(self, url: str) -> str:
        self.url = url
        self.fact = "manifest=2-pages" if url.endswith("/manifest") else "vans=7"
        return url

    def facts(self) -> dict[str, Any]:
        return {"url": self.url, "title": "Ledger", "text": self.fact}

    def click_selector(self, selector: str) -> None:
        self.clicks.append(selector)
        self.fact = "plan=3-legs"

    def type_selector(self, selector: str, text: str) -> None:
        return None

    def close(self) -> None:
        return None


def _session(driver: _Driver | None = None, **kw: Any) -> SharedBrowserSession:
    return SharedBrowserSession(driver or _Driver(), workspace="/tmp", **kw)


# ── 1. 意图表用既有工具名（"没有第二条漏斗"的机器判据） ────────────────────────
def test_every_intent_uses_a_registered_tool_name():
    for intent, policy in INTENT_POLICY.items():
        assert policy.tool in _REGISTERED, f"{intent} → {policy.tool} 不在连接器登记表里"


def test_world_changing_intents_are_exactly_the_gated_write_tools():
    """会改变外部世界的意图 = 登记表里的 ``write``（漏斗会要批准）；只读意图 = ``read``。"""

    for intent, policy in INTENT_POLICY.items():
        kind = _REGISTERED[policy.tool].kind
        assert policy.world_changing is (kind == "write"), (intent, policy.tool, kind)
        assert approval_for_tool(policy.tool) is policy.world_changing


def test_named_world_changing_intents_cover_submit_order_send():
    for intent in ("submit_form", "place_order", "send"):
        assert intent in INTENT_POLICY
        assert INTENT_POLICY[intent].world_changing is True
        assert INTENT_POLICY[intent].tool == "browser_click"


def test_read_intent_never_gates_and_navigate_is_egress():
    engine = PermissionEngine("/tmp", mode=Mode.INTERACTIVE)
    engine.unattended = False
    assert engine.evaluate("browser_snapshot", {}).allowed is True  # read：不拦
    egress = engine.evaluate("browser_open_url", {"url": "https://example.test/"})
    assert egress.allowed is True and egress.needs_user is False  # 人在场：放行
    assert classify("browser_open_url") is RiskClass.EGRESS


def test_unknown_intent_is_named_not_silently_read():
    session = _session()
    result = session.act("delete_everything", by="agent", target="#x")
    assert result["refused"] is True and result["reason"] == "unknown_intent"


def test_a_driver_without_surface_id_refuses_to_start():
    class _NoSurface:
        def navigate(self, url: str) -> str:
            return url

        def facts(self) -> dict[str, Any]:
            return {}

    with pytest.raises(BrowserSessionError):
        SharedBrowserSession(_NoSurface(), workspace="/tmp")  # type: ignore[arg-type]


# ── 2. 只读 vs 改变外部世界 ───────────────────────────────────────────────────
def test_read_runs_but_world_changing_parks_for_a_human():
    session = _session()
    session._driver.navigate("https://shared.test/ledger")
    assert session.read(by="agent")["ok"] is True
    parked = session.act("submit_form", by="agent", target="#plan")
    assert parked["reason"] == ACTION_REQUIRES_APPROVAL
    assert len(session.pending_approvals()) == 1
    assert session._driver.clicks == []  # 没批准 → 一次都没点


def test_agent_cannot_self_approve_but_a_human_can_then_it_executes():
    session = _session()
    session.act("submit_form", by="agent", target="#plan")
    token = session.pending_approvals()[0]["token"]
    assert session.approve(token, by="agent")["reason"] == AGENT_CANNOT_SELF_APPROVE
    assert session.approve(token, by="human")["ok"] is True
    done = session.act("submit_form", by="agent", target="#plan", approved_token=token)
    assert done["ok"] is True and session._driver.clicks == ["#plan"]


def test_unattended_navigation_parks_instead_of_self_approving():
    session = _session(unattended=True)
    parked = session.navigate("https://shared.test/ledger", by="agent")
    assert parked["reason"] == ACTION_REQUIRES_APPROVAL
    assert session._driver.url == ""  # 没执行
    assert len(session.pending_approvals()) == 1


def test_guard_blocked_destination_is_refused_before_the_funnel():
    session = _session()
    blocked = session.navigate("http://127.0.0.1:1/private", by="agent")
    assert blocked["reason"] == ADDRESS_GUARD_REFUSED
    assert session._driver.url == ""


# ── 3. 人在回路四态 ─────────────────────────────────────────────────────────
def test_four_states_and_their_events():
    session = _session()
    assert session.state is SessionState.AGENT_DRIVING
    assert session.take_over(by="human")["state"] == SessionState.HUMAN_DRIVING
    assert session.pause(by="human")["state"] == SessionState.PAUSED
    assert session.resume(by="human")["state"] == SessionState.AGENT_DRIVING
    assert session.close(by="human")["state"] == SessionState.CLOSED
    kinds = [event.kind for event in session.events()]
    for expected in ("take_over", "pause", "resume", "close"):
        assert expected in kinds


def test_illegal_transition_is_named():
    session = _session()
    result = session.hand_back(by="human")  # agent 还在开，没人可以交还
    assert result["reason"] == ILLEGAL_TRANSITION
    assert session.state is SessionState.AGENT_DRIVING


def test_human_must_take_over_before_driving():
    session = _session()
    result = session.navigate("https://shared.test/x", by="human")
    assert result["reason"] == HUMAN_ACTION_REQUIRES_TAKEOVER


def test_agent_stops_while_the_human_drives_and_resumes_after_handback():
    session = _session()
    session.take_over(by="human")
    assert session.read(by="agent")["reason"] == AGENT_BLOCKED_BY_HUMAN
    assert session.navigate("https://shared.test/y", by="agent")["reason"] == AGENT_BLOCKED_BY_HUMAN
    assert session.hand_back(by="human")["state"] == SessionState.AGENT_DRIVING
    assert session.read(by="agent")["ok"] is True


def test_agent_cannot_seize_or_return_the_wheel():
    session = _session()
    assert session.take_over(by="agent")["refused"] is True
    session.take_over(by="human")
    assert session.hand_back(by="agent")["refused"] is True


def test_takeover_voids_a_pending_agent_approval():
    """交接期间没有"等着就绕过审批"这条路。"""

    session = _session()
    session.act("place_order", by="agent", target="#buy")
    token = session.pending_approvals()[0]["token"]
    session.take_over(by="human")
    assert session.pending_approvals() == []
    assert session.approve(token, by="human")["reason"] == APPROVAL_VOIDED_BY_TAKEOVER
    result = session.act("place_order", by="human", target="#buy", approved_token=token)
    assert result["reason"] == APPROVAL_VOIDED_BY_TAKEOVER
    assert session._driver.clicks == []


def test_closed_session_refuses_everything_by_name():
    session = _session()
    session.close(by="human")
    for result in (
        session.read(by="agent"),
        session.navigate("https://shared.test/z", by="agent"),
        session.act("click", by="agent", target="#a"),
        session.close(by="human"),
        session.attach_view(session.surface_id, by="human"),
    ):
        assert result["reason"] == SESSION_CLOSED


# ── 人侧视图：必须是同一张页面 ───────────────────────────────────────────────
def test_view_must_attach_to_the_same_surface():
    session = _session()
    assert session.attach_view(session.surface_id)["surface_id"] == session.surface_id
    mismatch = session.attach_view("another-page")
    assert mismatch["reason"] == SURFACE_MISMATCH


# ── 4. 事件流形状与回放 ─────────────────────────────────────────────────────
def test_event_shape_is_the_b4_project_stream_shape():
    assert event_shape_matches_project_stream() is True
    with pytest.raises(BrowserSessionError):
        SessionEvent(id="x", project_id="", seq=1, kind="not_a_kind", frm="a", to="b")


def _played_session() -> SharedBrowserSession:
    session = _session()
    session.navigate("https://shared.test/ledger", by="agent")
    session.read(by="agent")
    session.take_over(by="human")
    session.navigate("https://shared.test/manifest", by="human")
    session.hand_back(by="human")
    session.read(by="agent")
    return session


def test_replay_matches_live_state_and_loses_it_when_an_event_is_dropped():
    session = _played_session()
    baseline = session.replay()
    assert baseline["match"] is True and baseline["problems"] == []
    assert baseline["replayed"]["handoffs"] == {"take_over": 1, "hand_back": 1}

    events = session.events()
    take = next(event for event in events if event.kind == "take_over")
    session._events = [event for event in events if event.seq != take.seq]
    dropped = session.replay()
    assert dropped["match"] is False or dropped["problems"], "缺一条接管必须被抓"


def test_replay_catches_reordered_transitions_even_with_contiguous_seq():
    session = _played_session()
    events = session.events()
    take = next(event for event in events if event.kind == "take_over")
    hand = next(event for event in events if event.kind == "hand_back")
    for event in events:
        if event.seq == take.seq:
            event.kind, event.refs = hand.kind, dict(hand.refs)
        elif event.seq == hand.seq:
            event.kind, event.refs = take.kind, dict(take.refs)
    session._events = events
    report = session.replay()
    assert report["seq_contiguous"] is True, "seq 仍连续——只有重放本身能抓住乱序"
    assert report["match"] is False or report["problems"]

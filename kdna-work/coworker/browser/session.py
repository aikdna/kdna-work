"""17e 共享浏览器会话 —— 人在回路的状态机 + 事件流 + **既有权限漏斗**。

人认可的方向不是"agent 偷偷开一个你看不到的浏览器"，而是：**agent 在浏览器里干活，人
看得见、能接管、能交还**。这个模块把这件事落成三条可判据的性质：

1. **同一个面**。``surface_id`` 是"哪一张页面"的身份；人侧视图必须附到**同一个**
   ``surface_id``。附到别处（"另开一个"）会被 :meth:`SharedBrowserSession.attach_view`
   具名拒绝——这正是"人看到的 == agent 操作的"这条判据的抓手。
2. **人在回路**。四态 ``agent-driving`` / ``human-driving`` / ``paused`` / ``closed``；
   每次迁移都是一条事件；``human-driving`` 期间 agent 的一切操作都被具名拒绝（"人接管后
   agent 停手"），``hand_back`` 之后 agent 接着干。**接管会作废该 agent 尚未批准的动作**，
   所以交接期间没有"靠等着就绕过审批"这条路。
3. **不许绕过漏斗**。会话**不新造工具名**、**不新造权限规则**：打开新地址走既有的
   ``browser_open_url``（``risk.py`` 的 ``egress``：目的地由调用方在调用时选），会改变
   外部世界的操作走既有的 ``browser_click`` / ``browser_type`` / ``browser_select`` /
   ``browser_upload_file``（连接器登记表 ``kind="write"`` → ``requires_approval``）。
   判决由 :class:`coworker.permissions.PermissionEngine` 给；本模块只负责**每一次都要问**、
   以及"问了之后不许执行没放行的"。

**只读浏览 vs 改变外部世界（漏斗里怎么分）。** 这是本模块最要紧的一条差别，逐条写死：

=================  ==========================  ==================  =====================
会话操作             既有工具名                    ``risk.py`` 类      交互模式下的判决
=================  ==========================  ==================  =====================
读页面结构/文本       ``browser_snapshot``        ``read``            放行（读不拦）
（人）看视图          ——（同一 ``surface_id``）    ——                  只读同一张页面，不产生动作
打开新地址            ``browser_open_url``        ``egress``          放行（人在场）；无人值守 → 进审批
点/填/选/上传          ``browser_click`` 等         ``external``        **必须批准**（更严）
提交表单/下单/发送      ``browser_click``（具名）     ``external``        **必须批准**，且只能由人批
=================  ==========================  ==================  =====================

**本单做了 / 留给后续。**

* 做了：单标签页的共享会话（同一个 ``surface_id``）、四态机、事件流与回放、
  egress 与 world-changing 两条漏斗判决、接管作废待批动作。
* 留给后续（本单**没做**，别当成已交付）：**多标签页同步策略**（现在一个会话 = 一张页面，
  开新标签页要另起会话）；**GUI/右栏 BrowserView 的接线**（17n 的外壳与信息架构：右栏那个面
  调 :meth:`SharedBrowserSession.attach_view` 就能成为人侧视图）；**跨平台差异**（macOS
  WKWebView / Windows WebView2 / Tauri 三处怎么承载这个面）；**人机同时操作的竞态**（本单
  只证明"谁在驾驶"的状态是互斥的，没有证明两个客户端同一毫秒点同一个按钮的语义）。
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field, fields as dataclass_fields
from enum import Enum
from pathlib import Path
from typing import Any, Optional, Protocol, Sequence

from ..projects.models import Visibility


class SessionState(str, Enum):
    """人在回路的四态（本单判据的第三条）。"""

    AGENT_DRIVING = "agent-driving"
    HUMAN_DRIVING = "human-driving"
    PAUSED = "paused"
    CLOSED = "closed"


class BrowserEventKind(str, Enum):
    """会话事件流里的十类事件。字段形状与 B4 的项目事件流逐字相同（见
    :func:`event_shape_matches_project_stream`），所以"回放"用的是同一套读法。
    """

    OPEN = "open"
    NAVIGATE = "navigate"
    READ = "read"
    ACT = "act"
    VIEW = "view"
    TAKE_OVER = "take_over"
    HAND_BACK = "hand_back"
    PAUSE = "pause"
    RESUME = "resume"
    CLOSE = "close"


# ── 具名拒绝原因（每一条都要能在读数里看见，不能只写"失败"） ──────────────────
AGENT_BLOCKED_BY_HUMAN = "agent_blocked_during_human_takeover"
AGENT_BLOCKED_PAUSED = "agent_blocked_while_paused"
SESSION_PAUSED = "session_paused"
HUMAN_ACTION_REQUIRES_TAKEOVER = "human_action_requires_takeover"
SESSION_CLOSED = "session_closed"
SURFACE_MISMATCH = "surface_mismatch"
ILLEGAL_TRANSITION = "illegal_transition"
ACTION_REQUIRES_APPROVAL = "action_requires_approval"
FUNNEL_REFUSED = "funnel_refused"
ADDRESS_GUARD_REFUSED = "address_guard_refused"
UNKNOWN_INTENT = "unknown_intent"
AGENT_CANNOT_SELF_APPROVE = "agent_cannot_self_approve"
APPROVAL_VOIDED_BY_TAKEOVER = "approval_voided_by_takeover"
UNKNOWN_TOOL_IN_FUNNEL = "unknown_tool_in_funnel"


class BrowserSessionError(ValueError):
    """会话配置本身不合法（不是一次操作被拒——那是 :class:`SessionRefusal`）。"""


@dataclass(frozen=True)
class IntentPolicy:
    """一个会话意图 → **既有工具名** + 它是不是"改变外部世界"的操作。

    ``world_changing=True`` 的意图比只读浏览严：它们**只能由人批准后执行**
    （:meth:`SharedBrowserSession.approve` 要求 ``by="human"``），agent 不能自己给自己签字。
    """

    tool: str
    world_changing: bool
    label: str


#: 意图 → 工具。**全部是既有工具名**（``connectors/tool_defs.py`` 里登记过的那些）——
#: 新造一个名字就等于给漏斗留一条它不认识的旁路，B4 已经把这条写成纪律。
INTENT_POLICY: dict[str, IntentPolicy] = {
    "navigate": IntentPolicy(
        "browser_open_url", False, "打开新地址（出网，目的地由调用方在调用时选）"
    ),
    "snapshot": IntentPolicy("browser_snapshot", False, "读当前页面结构"),
    "get_text": IntentPolicy("browser_get_text", False, "读当前页面文本"),
    "click": IntentPolicy("browser_click", True, "点击页面元素"),
    "type": IntentPolicy("browser_type", True, "输入 / 填表"),
    "select": IntentPolicy("browser_select", True, "下拉选择"),
    "upload_file": IntentPolicy("browser_upload_file", True, "上传本地文件"),
    "submit_form": IntentPolicy("browser_click", True, "提交表单"),
    "place_order": IntentPolicy("browser_click", True, "下单"),
    "send": IntentPolicy("browser_click", True, "发送"),
}

#: 会改变外部世界的具名意图。比只读浏览严一档：漏斗会要一次**人的**批准。
WORLD_CHANGING_INTENTS: frozenset[str] = frozenset(
    name for name, policy in INTENT_POLICY.items() if policy.world_changing
)

_CLICK_INTENTS = frozenset({"click", "submit_form", "place_order", "send"})


def _browser_tool_metadata() -> dict[str, Any]:
    """**复用** agent 侧那份 Playwright 工具集的 aisuite 元数据（工具名 → 元数据）。

    这一句是"没有第二条漏斗"的技术保证：会话问漏斗时带的元数据，与 agent 走
    ``browser_automation`` 那条路时**逐个相同**——不是我们另写一份"浏览器专用的风险声明"。
    """
    from ..connectors.browser_automation import make_browser_automation_tools

    return {
        fn.__name__: fn.__aisuite_tool_metadata__ for fn in make_browser_automation_tools()
    }


@dataclass
class SessionEvent:
    """会话事件流的一条。**字段与 :class:`coworker.projects.models.MessageEvent` 逐字相同**
    （名字、顺序、语义），所以 B4 那套"按 ``seq`` 重放 + 与现状对账"的读法在这里照用。
    """

    id: str
    project_id: str
    seq: int
    kind: str
    frm: str
    to: str
    body: str = ""
    visibility: str = Visibility.CONCLUSION.value
    refs: dict[str, Any] = field(default_factory=dict)
    at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        if self.kind not in {k.value for k in BrowserEventKind}:
            raise BrowserSessionError(f"未知会话事件类型: {self.kind!r}")
        if self.visibility not in {v.value for v in Visibility}:
            raise BrowserSessionError(f"未知可见性: {self.visibility!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "project_id": self.project_id,
            "seq": self.seq,
            "kind": self.kind,
            "frm": self.frm,
            "to": self.to,
            "body": self.body,
            "visibility": self.visibility,
            "refs": dict(self.refs),
            "at": self.at,
        }


def event_shape_matches_project_stream() -> bool:
    """会话事件与 B4 项目事件流**字段逐个相同**（名字 + 顺序 + 默认值）。"""
    from ..projects.models import MessageEvent

    ours = [(f.name, f.default) for f in dataclass_fields(SessionEvent)]
    theirs = [(f.name, f.default) for f in dataclass_fields(MessageEvent)]
    return ours == theirs


@dataclass(frozen=True)
class SessionRefusal:
    """一次具名拒绝。``reason`` 是稳定标识，读数里要看得见。"""

    reason: str
    detail: str
    op: str
    by: str
    seq: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "reason": self.reason,
            "detail": self.detail,
            "op": self.op,
            "by": self.by,
            "seq": self.seq,
        }


class BrowserDriver(Protocol):
    """会话真正操作的那张页面。``surface_id`` 是它的身份——两个驱动 = 两张页面。"""

    surface_id: str

    def navigate(self, url: str) -> str: ...

    def facts(self) -> dict[str, Any]: ...

    def click_selector(self, selector: str) -> None: ...

    def type_selector(self, selector: str, text: str) -> None: ...

    def close(self) -> None: ...


_DRIVER_STATE: dict[SessionState, Optional[str]] = {
    SessionState.AGENT_DRIVING: "agent",
    SessionState.HUMAN_DRIVING: "human",
    SessionState.PAUSED: None,
    SessionState.CLOSED: None,
}

#: 状态迁移表：``(from) -> op -> to``。没在这张表里的迁移就是 ``illegal_transition``。
_TRANSITIONS: dict[SessionState, dict[str, SessionState]] = {
    SessionState.AGENT_DRIVING: {
        "take_over": SessionState.HUMAN_DRIVING,
        "pause": SessionState.PAUSED,
        "close": SessionState.CLOSED,
    },
    SessionState.HUMAN_DRIVING: {
        "hand_back": SessionState.AGENT_DRIVING,
        "pause": SessionState.PAUSED,
        "close": SessionState.CLOSED,
    },
    SessionState.PAUSED: {
        "resume": SessionState.AGENT_DRIVING,
        "take_over": SessionState.HUMAN_DRIVING,
        "close": SessionState.CLOSED,
    },
    SessionState.CLOSED: {},
}

_TRANSITION_OPS = ("take_over", "hand_back", "pause", "resume", "close")


class SharedBrowserSession:
    """人与 agent 共用的**一张**浏览器页面。

    ``driver`` 必须是**真浏览器**上的一个页面会话（``browser.cdp.PageSession``）；
    单元测试里可以换成任何满足 :class:`BrowserDriver` 的对象——但那样证的是状态机与漏斗，
    不是真链路（真链路由 ``e2e-workspace/verify_shared_browser.py`` 负责）。
    """

    def __init__(
        self,
        driver: BrowserDriver,
        *,
        project_id: str = "",
        unattended: bool = False,
        engine: Any = None,
        workspace: Optional[str | Path] = None,
        agent_id: str = "agent",
        human_id: str = "owner",
        clock: Any = time.time,
    ) -> None:
        from ..permissions import Mode, PermissionEngine

        self._driver = driver
        self.surface_id = str(getattr(driver, "surface_id", "") or "")
        if not self.surface_id:
            raise BrowserSessionError(
                "driver 没有 surface_id——无法证明'人看到的是同一张页面'"
            )
        self.project_id = project_id
        self.unattended = bool(unattended)
        self.agent_id = agent_id
        self.human_id = human_id
        self._clock = clock

        metadata = _browser_tool_metadata()
        missing = sorted({p.tool for p in INTENT_POLICY.values()} - set(metadata))
        if missing:
            # 失败要**闭**：意图表里有一个漏斗不认识的名字，就等于留了一条旁路。
            raise BrowserSessionError(
                f"{UNKNOWN_TOOL_IN_FUNNEL}：{missing} 不在连接器登记表里，会话拒绝启动"
            )
        self._metadata = metadata

        root = Path(workspace).expanduser() if workspace else Path.cwd()
        self._engine = engine or PermissionEngine(
            root, mode=Mode.INTERACTIVE, unattended=self.unattended
        )
        self._engine.unattended = self.unattended

        self.state = SessionState.AGENT_DRIVING
        self.owner = "agent"
        self.url = ""
        self._events: list[SessionEvent] = []
        self._refusals: list[SessionRefusal] = []
        self._executed: list[dict[str, Any]] = []
        self._pending: dict[str, dict[str, Any]] = {}
        self._voided: dict[str, str] = {}
        self._handoffs = {"take_over": 0, "hand_back": 0}
        self._reads = 0
        self._views = 0
        self._emit(
            BrowserEventKind.OPEN,
            frm=f"host:{self.human_id}",
            body=f"共享浏览器会话已开：surface={self.surface_id}",
            refs={
                "surface_id": self.surface_id,
                "project_id": self.project_id,
                "unattended": self.unattended,
                "mode": str(getattr(self._engine, "mode", "")),
            },
        )

    # ── 事件流（形状与 B4 项目事件流相同） ────────────────────────────────
    def _emit(
        self,
        kind: BrowserEventKind,
        *,
        frm: str,
        body: str,
        refs: Optional[dict[str, Any]] = None,
        visibility: Visibility = Visibility.PROCESS,
        to: str = "",
    ) -> SessionEvent:
        event = SessionEvent(
            id=f"s{len(self._events) + 1:04d}",
            project_id=self.project_id,
            seq=len(self._events) + 1,
            kind=kind.value,
            frm=frm,
            to=to or f"surface:{self.surface_id}",
            body=body,
            visibility=visibility.value,
            refs=dict(refs or {}),
            at=self._clock(),
        )
        self._events.append(event)
        return event

    def events(self) -> list[SessionEvent]:
        return list(self._events)

    # ── 具名拒绝 ─────────────────────────────────────────────────────────
    def _refuse(
        self,
        kind: BrowserEventKind,
        *,
        reason: str,
        detail: str,
        op: str,
        by: str,
        frm: str,
        refs: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        event = self._emit(
            kind,
            frm=frm,
            body=f"拒绝（{reason}）：{detail}",
            refs={**(refs or {}), "refused": True, "reason": reason, "detail": detail},
        )
        refusal = SessionRefusal(reason=reason, detail=detail, op=op, by=by, seq=event.seq)
        self._refusals.append(refusal)
        return {
            "ok": False,
            "refused": True,
            "reason": reason,
            "detail": detail,
            "seq": event.seq,
            "state": self.state.value,
            "routed_to": "refused",
        }

    # ── 守卫 ─────────────────────────────────────────────────────────────
    def _actor(self, by: str) -> str:
        return f"agent:{self.agent_id}" if by == "agent" else f"human:{self.human_id}"

    def _require_actionable(self, op: str, by: str) -> Optional[dict[str, Any]]:
        """谁在驾驶，谁才能操作。关闭之后谁来都不行。"""
        if self.state is SessionState.CLOSED:
            return self._refuse(
                self._kind_for(op),
                reason=SESSION_CLOSED,
                detail=f"会话已关闭，{op} 不再接受",
                op=op,
                by=by,
                frm=self._actor(by),
            )
        if by == "agent" and self.state is SessionState.HUMAN_DRIVING:
            return self._refuse(
                self._kind_for(op),
                reason=AGENT_BLOCKED_BY_HUMAN,
                detail=f"人已接管（human-driving），agent 停手；{op} 被拒",
                op=op,
                by=by,
                frm=self._actor(by),
            )
        if by == "agent" and self.state is SessionState.PAUSED:
            return self._refuse(
                self._kind_for(op),
                reason=AGENT_BLOCKED_PAUSED,
                detail=f"会话处于 paused，agent 不得操作；{op} 被拒",
                op=op,
                by=by,
                frm=self._actor(by),
            )
        if self.state is SessionState.PAUSED and op in ("navigate", "act"):
            return self._refuse(
                self._kind_for(op),
                reason=SESSION_PAUSED,
                detail=f"会话处于 paused，谁都不驱动这个面；{op} 被拒（先 resume 或 take_over）",
                op=op,
                by=by,
                frm=self._actor(by),
            )
        if (
            by == "human"
            and self.state is SessionState.AGENT_DRIVING
            and op in ("navigate", "act")
        ):
            return self._refuse(
                self._kind_for(op),
                reason=HUMAN_ACTION_REQUIRES_TAKEOVER,
                detail=f"人要先接管（take_over）才能 {op}，否则会和 agent 抢同一个面",
                op=op,
                by=by,
                frm=self._actor(by),
            )
        return None

    @staticmethod
    def _kind_for(op: str) -> BrowserEventKind:
        if op == "navigate":
            return BrowserEventKind.NAVIGATE
        if op == "act":
            return BrowserEventKind.ACT
        if op == "view":
            return BrowserEventKind.VIEW
        if op == "read":
            return BrowserEventKind.READ
        return BrowserEventKind(op)

    # ── 漏斗 ─────────────────────────────────────────────────────────────
    def _consult_funnel(
        self, tool: str, arguments: dict[str, Any]
    ) -> tuple[bool, bool, str]:
        """问**既有**漏斗，拿回 ``(allowed, needs_user, reason)``。"""
        decision = self._engine.evaluate(tool, arguments, self._metadata.get(tool))
        return bool(decision.allowed), bool(decision.needs_user), str(decision.reason or "")

    # ── 导航：打开新地址 = egress ─────────────────────────────────────────
    def navigate(
        self,
        url: str,
        *,
        by: str,
        rationale: str = "",
        approved_token: str = "",
    ) -> dict[str, Any]:
        """打开一个新地址。目的地是调用方在调用时选的 → ``risk.py`` 的 ``egress`` 类，
        所以**每一次都问漏斗**（允许 / 审批 / 拒绝三态按既有规则）。
        """
        refusal = self._require_actionable("navigate", by)
        if refusal is not None:
            return refusal
        request = {"intent": "navigate", "url": url, "rationale": rationale, "by": by}
        policy = INTENT_POLICY["navigate"]

        # 地址守卫：与 agent 走 browser_open_url 时同一道（纵深防御，不是主控）。
        from ..web.guard import check_url

        blocked = check_url(url)
        if blocked:
            return self._refuse(
                BrowserEventKind.NAVIGATE,
                reason=ADDRESS_GUARD_REFUSED,
                detail=blocked,
                op="navigate",
                by=by,
                frm=self._actor(by),
                refs={"request": request, "risk": "egress"},
            )

        allowed, needs_user, reason = self._consult_funnel(policy.tool, {"url": url})
        verdict = {
            "tool": policy.tool,
            "risk": "egress",
            "allowed": allowed,
            "needs_user": needs_user,
            "reason": reason,
        }
        if not allowed:
            if approved_token:
                gate = self._consume_approval(approved_token, "navigate", by)
                if gate is not None:
                    return self._refuse(
                        BrowserEventKind.NAVIGATE,
                        reason=gate["reason"],
                        detail=gate["detail"],
                        op="navigate",
                        by=by,
                        frm=self._actor(by),
                        refs={"request": request, "verdict": verdict},
                    )
            elif needs_user:
                token = self._park(request, verdict, by=by)
                return self._refuse(
                    BrowserEventKind.NAVIGATE,
                    reason=ACTION_REQUIRES_APPROVAL,
                    detail=f"{policy.label} 未获批准（{reason}）——已进审批，未执行",
                    op="navigate",
                    by=by,
                    frm=self._actor(by),
                    refs={"request": request, "verdict": verdict, "approval_token": token},
                )
            else:
                return self._refuse(
                    BrowserEventKind.NAVIGATE,
                    reason=FUNNEL_REFUSED,
                    detail=f"权限漏斗拒绝：{reason}",
                    op="navigate",
                    by=by,
                    frm=self._actor(by),
                    refs={"request": request, "verdict": verdict},
                )

        final_url = self._driver.navigate(url)
        # Re-validate final_url after redirects (302 / meta-refresh / JS navigation).
        if final_url:
            from .runtime import validate_navigation_url

            post_blocked = validate_navigation_url(final_url)
            if post_blocked:
                reset_fn = getattr(self._driver, "reset_to_blank", None)
                try:
                    if callable(reset_fn):
                        reset_fn()
                    else:
                        self._driver.navigate("about:blank")
                except Exception:
                    pass
                self.url = "about:blank"
                return self._refuse(
                    BrowserEventKind.NAVIGATE,
                    reason=ADDRESS_GUARD_REFUSED,
                    detail=f"redirected to blocked URL ({final_url}): {post_blocked}",
                    op="navigate",
                    by=by,
                    frm=self._actor(by),
                    refs={"request": request, "verdict": verdict, "blocked_final_url": final_url},
                )
        self.url = final_url or url
        self._executed.append({"op": "navigate", "by": by, "url": self.url})
        self._emit(
            BrowserEventKind.NAVIGATE,
            frm=self._actor(by),
            body=f"打开新地址：{self.url}",
            refs={"request": request, "verdict": verdict, "url": self.url, "executed": True},
        )
        return {
            "ok": True,
            "url": self.url,
            "state": self.state.value,
            "verdict": verdict,
            "routed_to": "executed",
        }

    # ── 只读：读页面不拦 ─────────────────────────────────────────────────
    def read(self, *, by: str, max_chars: int = 20000) -> dict[str, Any]:
        """读当前页面（``browser_snapshot``，``read`` 类：不拦）。"""
        refusal = self._require_actionable("read", by)
        if refusal is not None:
            return refusal
        policy = INTENT_POLICY["snapshot"]
        allowed, needs_user, reason = self._consult_funnel(policy.tool, {})
        verdict = {
            "tool": policy.tool,
            "risk": "read",
            "allowed": allowed,
            "needs_user": needs_user,
            "reason": reason,
        }
        if not allowed:
            return self._refuse(
                BrowserEventKind.READ,
                reason=FUNNEL_REFUSED,
                detail=f"权限漏斗拒绝读取：{reason}",
                op="read",
                by=by,
                frm=self._actor(by),
                refs={"verdict": verdict},
            )
        facts = self._driver.facts()
        text = str(facts.get("text") or "")
        cap = max(1, min(int(max_chars or 20000), 100000))
        self._reads += 1
        self._emit(
            BrowserEventKind.READ,
            frm=self._actor(by),
            body=f"读页面：{facts.get('title') or ''}".strip("："),
            refs={
                "verdict": verdict,
                "url": str(facts.get("url") or ""),
                "title": str(facts.get("title") or ""),
                "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "executed": True,
            },
        )
        return {
            "ok": True,
            "url": str(facts.get("url") or ""),
            "title": str(facts.get("title") or ""),
            "text": text[:cap],
            "truncated": len(text) > cap,
            "state": self.state.value,
            "surface_id": self.surface_id,
            "verdict": verdict,
        }

    # ── 动作：会改变外部世界的操作必须更严 ────────────────────────────────
    def act(
        self,
        intent: str,
        *,
        by: str,
        target: str = "",
        text: str = "",
        rationale: str = "",
        approved_token: str = "",
    ) -> dict[str, Any]:
        """点 / 填 / 选 / 上传，以及具名的"提交表单 / 下单 / 发送"。

        全部按既有登记表算 ``write`` → ``external`` 类 → 交互模式下**必须批准**；
        具名的 world-changing 意图**只能由人批准**（agent 不能自己签字）。
        """
        policy = INTENT_POLICY.get(intent)
        if policy is None:
            return self._refuse(
                BrowserEventKind.ACT,
                reason=UNKNOWN_INTENT,
                detail=f"未知会话意图 {intent!r}（只接受 {sorted(INTENT_POLICY)}）",
                op="act",
                by=by,
                frm=self._actor(by),
            )
        refusal = self._require_actionable("act", by)
        if refusal is not None:
            return refusal
        if intent in _CLICK_INTENTS:
            arguments: dict[str, Any] = {"target": target}
        elif intent == "type":
            arguments = {"target": target, "text": text}
        else:
            arguments = {"target": target, "value": text}
        request = {
            "intent": intent,
            "tool": policy.tool,
            "arguments": dict(arguments),
            "world_changing": policy.world_changing,
            "rationale": rationale,
            "by": by,
        }
        allowed, needs_user, reason = self._consult_funnel(policy.tool, arguments)
        verdict = {
            "tool": policy.tool,
            "risk": "external" if policy.world_changing else "",
            "allowed": allowed,
            "needs_user": needs_user,
            "reason": reason,
            "world_changing": policy.world_changing,
        }
        if policy.world_changing and (not allowed or needs_user) and not approved_token:
            token = self._park(request, verdict, by=by)
            return self._refuse(
                BrowserEventKind.ACT,
                reason=ACTION_REQUIRES_APPROVAL,
                detail=f"{policy.label} 会改变外部世界，未获批准（{reason}）——已进审批，未执行",
                op="act",
                by=by,
                frm=self._actor(by),
                refs={"request": request, "verdict": verdict, "approval_token": token},
            )
        if not allowed:
            if approved_token:
                gate = self._consume_approval(approved_token, "act", by)
                if gate is not None:
                    return self._refuse(
                        BrowserEventKind.ACT,
                        reason=gate["reason"],
                        detail=gate["detail"],
                        op="act",
                        by=by,
                        frm=self._actor(by),
                        refs={"request": request, "verdict": verdict},
                    )
            else:
                return self._refuse(
                    BrowserEventKind.ACT,
                    reason=FUNNEL_REFUSED,
                    detail=f"权限漏斗拒绝：{reason}",
                    op="act",
                    by=by,
                    frm=self._actor(by),
                    refs={"request": request, "verdict": verdict},
                )

        self._run_intent(intent, target, text)
        self._executed.append(
            {
                "op": "act",
                "intent": intent,
                "by": by,
                "target": target,
                "world_changing": policy.world_changing,
            }
        )
        self._emit(
            BrowserEventKind.ACT,
            frm=self._actor(by),
            body=f"{policy.label}：{target or text}".strip("："),
            refs={"request": request, "verdict": verdict, "executed": True},
            visibility=(
                Visibility.CONCLUSION if policy.world_changing else Visibility.PROCESS
            ),
        )
        return {
            "ok": True,
            "intent": intent,
            "state": self.state.value,
            "world_changing": policy.world_changing,
            "verdict": verdict,
            "routed_to": "executed",
        }

    def _run_intent(self, intent: str, target: str, text: str) -> None:
        if intent in _CLICK_INTENTS:
            self._driver.click_selector(target)
        elif intent == "type":
            self._driver.type_selector(target, text)
        elif intent == "select":
            select_fn = getattr(self._driver, "select_selector", None)
            if not callable(select_fn):
                raise BrowserSessionError("当前浏览器驱动不支持 select_selector")
            select_fn(target, text)
        else:
            raise BrowserSessionError(f"意图 {intent!r} 还没有执行腿（本单没做）")

    # ── 审批：只能由人批，接管会作废 ──────────────────────────────────────
    def _park(self, request: dict[str, Any], verdict: dict[str, Any], *, by: str) -> str:
        token = hashlib.sha256(
            json.dumps(
                {"request": request, "verdict": verdict, "seq": len(self._events)},
                sort_keys=True,
                default=str,
            ).encode("utf-8")
        ).hexdigest()[:16]
        self._pending[token] = {
            "token": token,
            "request": dict(request),
            "verdict": dict(verdict),
            "requested_by": by,
            "requested_state": self.state.value,
        }
        return token

    def pending_approvals(self) -> list[dict[str, Any]]:
        return [dict(v) for v in self._pending.values()]

    def approve(self, token: str, *, by: str) -> dict[str, Any]:
        """人给一次**显式**批准。agent 不能自己批准自己。"""
        if by != "human":
            return {
                "ok": False,
                "reason": AGENT_CANNOT_SELF_APPROVE,
                "detail": "动作落地需要人的一次显式批准（agent 不能自己签字）",
            }
        record = self._pending.get(token)
        if record is None:
            if token in self._voided:
                return {
                    "ok": False,
                    "reason": APPROVAL_VOIDED_BY_TAKEOVER,
                    "detail": f"这次批准在接管时被作废：{self._voided[token]}",
                }
            return {
                "ok": False,
                "reason": "unknown_approval",
                "detail": f"没有这条待批：{token}",
            }
        if record["requested_state"] != self.state.value:
            # 交接会作废：批准是在**另一个**状态下给的，不许拿它当真。
            self._voided[token] = (
                f"申请时的状态是 {record['requested_state']}，现在是 {self.state.value}"
            )
            self._pending.pop(token, None)
            return {
                "ok": False,
                "reason": APPROVAL_VOIDED_BY_TAKEOVER,
                "detail": self._voided[token],
            }
        record["approved"] = True
        record["approved_by"] = by
        return {"ok": True, "token": token, "request": record["request"]}

    def _consume_approval(self, token: str, op: str, by: str) -> Optional[dict[str, str]]:
        """执行前复核：要么本来就是放行的，要么有一条**人给的**、未作废的批准。"""
        if token in self._voided:
            return {"reason": APPROVAL_VOIDED_BY_TAKEOVER, "detail": self._voided[token]}
        record = self._pending.get(token)
        if record is None:
            return {"reason": ACTION_REQUIRES_APPROVAL, "detail": f"没有这条待批：{token}"}
        if not record.get("approved"):
            return {
                "reason": ACTION_REQUIRES_APPROVAL,
                "detail": "这条动作还没有人的批准，不能执行",
            }
        if record["requested_state"] != self.state.value:
            return {
                "reason": APPROVAL_VOIDED_BY_TAKEOVER,
                "detail": (
                    f"申请时状态 {record['requested_state']}，现在 {self.state.value}"
                    " —— 交接期间的批准不作数"
                ),
            }
        if record.get("approved_by") != "human":
            return {"reason": AGENT_CANNOT_SELF_APPROVE, "detail": "agent 不能自己批准自己"}
        self._pending.pop(token, None)
        return None

    # ── 人侧视图：必须是同一张页面 ────────────────────────────────────────
    def attach_view(self, surface_id: str, *, by: str = "human") -> dict[str, Any]:
        """人侧视图附到会话上。``surface_id`` 对不上 → 具名拒绝 ``surface_mismatch``。

        这一条是"人看到的 == agent 操作的"的技术抓手：如果视图附到的是**另一张页面**
        （另一个 target / 另一个浏览器实例），两个 ``surface_id`` 就不相等，读数直接红。
        """
        if self.state is SessionState.CLOSED:
            return self._refuse(
                BrowserEventKind.VIEW,
                reason=SESSION_CLOSED,
                detail="会话已关闭，人侧视图不再附",
                op="view",
                by=by,
                frm=self._actor(by),
            )
        if str(surface_id) != self.surface_id:
            return self._refuse(
                BrowserEventKind.VIEW,
                reason=SURFACE_MISMATCH,
                detail=(
                    f"视图附到的不是同一个面：请求 {surface_id}，会话是 {self.surface_id}"
                    "（'另开一个'不算共享）"
                ),
                op="view",
                by=by,
                frm=self._actor(by),
                refs={
                    "requested_surface": str(surface_id),
                    "session_surface": self.surface_id,
                },
            )
        facts = self._driver.facts()
        self._views += 1
        view = {
            "ok": True,
            "surface_id": self.surface_id,
            "url": str(facts.get("url") or ""),
            "title": str(facts.get("title") or ""),
            "text": str(facts.get("text") or ""),
            "state": self.state.value,
            "owner": self.owner,
            "revision": len(self._executed),
        }
        self._emit(
            BrowserEventKind.VIEW,
            frm=self._actor(by),
            body=f"人侧视图读同一张页面：{view['url']}",
            refs={
                "surface_id": self.surface_id,
                "url": view["url"],
                "state": self.state.value,
                "executed": True,
            },
        )
        return view

    # ── 状态迁移 ─────────────────────────────────────────────────────────
    def take_over(self, *, by: str = "human", reason: str = "") -> dict[str, Any]:
        return self._transition("take_over", by=by, reason=reason)

    def hand_back(self, *, by: str = "human", reason: str = "") -> dict[str, Any]:
        return self._transition("hand_back", by=by, reason=reason)

    def pause(self, *, by: str, reason: str = "") -> dict[str, Any]:
        return self._transition("pause", by=by, reason=reason)

    def resume(self, *, by: str = "human", reason: str = "") -> dict[str, Any]:
        return self._transition("resume", by=by, reason=reason)

    def close(self, *, by: str = "human", reason: str = "") -> dict[str, Any]:
        return self._transition("close", by=by, reason=reason)

    def _transition(self, op: str, *, by: str, reason: str = "") -> dict[str, Any]:
        kind = BrowserEventKind(op)
        if self.state is SessionState.CLOSED:
            return self._refuse(
                kind,
                reason=SESSION_CLOSED,
                detail=f"会话已关闭，{op} 不再接受",
                op=op,
                by=by,
                frm=self._actor(by),
            )
        if by == "agent" and op in ("take_over", "hand_back", "resume"):
            return self._refuse(
                kind,
                reason=AGENT_BLOCKED_BY_HUMAN,
                detail=f"{op} 是人侧的动作——agent 不能自己抢方向盘，也不能自己交还",
                op=op,
                by=by,
                frm=self._actor(by),
            )
        target = _TRANSITIONS[self.state].get(op)
        if target is None:
            return self._refuse(
                kind,
                reason=ILLEGAL_TRANSITION,
                detail=(
                    f"{self.state.value} --{op}--> 不合法（合法的是 "
                    f"{sorted(_TRANSITIONS[self.state])}）"
                ),
                op=op,
                by=by,
                frm=self._actor(by),
            )
        previous = self.state
        self.state = target
        self.owner = _DRIVER_STATE[target] or self.owner
        if op in self._handoffs:
            self._handoffs[op] += 1
        voided: list[str] = []
        if op == "take_over":
            # 接管**作废** agent 还没拿到批准的动作：交接期间没有"等着就绕过审批"这条路。
            for token, record in list(self._pending.items()):
                if record["request"].get("by") == "agent":
                    self._voided[token] = f"接管（{previous.value} → {target.value}）作废了这次待批"
                    self._pending.pop(token, None)
                    voided.append(token)
        event = self._emit(
            kind,
            frm=self._actor(by),
            body=f"{op}：{previous.value} → {target.value}"
            + (f"（{reason}）" if reason else ""),
            refs={
                "from": previous.value,
                "to": target.value,
                "owner": self.owner,
                "voided_approvals": voided,
                "executed": True,
            },
            visibility=Visibility.CONCLUSION,
        )
        return {
            "ok": True,
            "state": self.state.value,
            "owner": self.owner,
            "from": previous.value,
            "voided_approvals": voided,
            "seq": event.seq,
        }

    # ── 回放 / 对账（B4 的读法） ──────────────────────────────────────────
    def replay(self) -> dict[str, Any]:
        """按 ``seq`` 重放事件流，并和**当前状态**逐字对账。

        ``match=False`` 或 ``problems`` 非空，就说明事件流与现状对不上——接管/交还事件
        **缺失**会改掉重放出的终态（或丢失次数），**乱序**会在重放里撞出一次非法迁移。
        """
        events = sorted(self._events, key=lambda e: e.seq)
        seqs = [e.seq for e in events]
        replayed, problems = self._fold_events(events)
        live = self._live_facts()
        return {
            "ok": True,
            "readonly": True,
            "surface_id": self.surface_id,
            "project_id": self.project_id,
            "events": [
                {
                    "seq": e.seq,
                    "kind": e.kind,
                    "frm": e.frm,
                    "to": e.to,
                    "visibility": e.visibility,
                }
                for e in events
            ],
            "seq_contiguous": seqs == list(range(1, len(seqs) + 1)),
            "kinds": sorted({e.kind for e in events}),
            "replayed": replayed,
            "live": live,
            "problems": problems,
            "match": replayed == live and not problems,
        }

    def _live_facts(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "owner": self.owner,
            "url": self.url,
            "executed": len(self._executed),
            "refused": len(self._refusals),
            "reads": self._reads,
            "views": self._views,
            "handoffs": dict(self._handoffs),
        }

    @staticmethod
    def _fold_events(
        events: Sequence[SessionEvent],
    ) -> tuple[dict[str, Any], list[str]]:
        """**只看事件**能推出的状态。形状与 :meth:`_live_facts` 相同，逐字可比。

        迁移在这里**重放**（而不是"看最后一条"），所以事件缺失与乱序都会露出来：
        缺一条接管，终态就对不上；顺序颠倒，会撞上一次在该状态下不合法的迁移。
        """
        state: Optional[SessionState] = None
        owner = "agent"
        url = ""
        executed = 0
        refused = 0
        reads = 0
        views = 0
        handoffs = {"take_over": 0, "hand_back": 0}
        problems: list[str] = []
        for event in events:
            refs = dict(event.refs or {})
            kind = event.kind
            if kind == BrowserEventKind.OPEN.value:
                state = SessionState.AGENT_DRIVING
                continue
            if refs.get("refused"):
                refused += 1
                continue
            if kind in _TRANSITION_OPS:
                if state is None:
                    problems.append(f"seq {event.seq}: 会话还没开就有迁移 {kind}")
                    continue
                target = _TRANSITIONS[state].get(kind)
                if target is None:
                    problems.append(
                        f"seq {event.seq}: 迁移 {kind} 在 {state.value} 下不合法"
                        "（事件流乱序或缺事件）"
                    )
                    continue
                state = target
                owner = _DRIVER_STATE[target] or owner
                if kind in handoffs:
                    handoffs[kind] += 1
                continue
            if kind == BrowserEventKind.NAVIGATE.value:
                executed += 1
                url = str(refs.get("url") or url)
                continue
            if kind == BrowserEventKind.ACT.value:
                executed += 1
                continue
            if kind == BrowserEventKind.READ.value:
                reads += 1
                continue
            if kind == BrowserEventKind.VIEW.value:
                views += 1
                continue
        if state is None:
            problems.append("事件流里没有 open 事件")
        return (
            {
                "state": (state or SessionState.CLOSED).value,
                "owner": owner,
                "url": url,
                "executed": executed,
                "refused": refused,
                "reads": reads,
                "views": views,
                "handoffs": handoffs,
            },
            problems,
        )

    def audit(self) -> dict[str, Any]:
        """结构体检：``seq`` 连续、每次迁移都有事件、关闭是最后一件事。"""
        report = self.replay()
        problems = list(report["problems"])
        if not report["seq_contiguous"]:
            problems.append("seq 不连续——事件流被改过或丢过")
        transitions = [e for e in self._events if e.kind in _TRANSITION_OPS]
        closed_at = next(
            (
                e.seq
                for e in transitions
                if e.kind == BrowserEventKind.CLOSE.value and not (e.refs or {}).get("refused")
            ),
            None,
        )
        if closed_at is not None:
            # 关闭之后**允许**再记一条具名拒绝（那是审计要留下的"关完还来动"的证据）；
            # 但不允许关闭之后还有一次**真的执行**。
            later = [
                e.seq
                for e in self._events
                if e.seq > closed_at and not (e.refs or {}).get("refused")
            ]
            if later:
                problems.append(f"关闭（seq {closed_at}）之后还有事件：{later}")
        return {
            "ok": not problems,
            "problems": problems,
            "match": report["match"],
            "state": self.state.value,
            "owner": self.owner,
        }

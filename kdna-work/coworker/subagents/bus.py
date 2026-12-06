"""**W39① · 兄弟消息（子代理之间的直达消息通道）**——第 103 回合，2026-09-28。

**要解决的问题**（本件"先量"读数见 `bench/harness-parity/sibling_census.py`）：
今天两个兄弟子代理之间**没有任何直接通路**——`SubagentRunner` 的注释写着
"**report-only return path**"（子代理只把最终 report 交回**父**），要交换信息**只能经父转发**。

**外部参照（照抄口径、不假装对齐）**：**Claude Code 有 `SendMessage`／`ListAgents`；
opencode 没有** —— 所以这是**我们自己设计、参照 Claude Code** 的一格，**不说"对齐 opencode"**。

**设计（复用既有语义，不另造一套）**：

* **地址簿＝既有的活引擎注册表**（`subagents/runtime.py` 的 `register/get_engine/deregister`）——
  **不新开一张表**；
* **投递＝既有的 steering 通路**（`engine.queue_steering`）——收件方在**它自己的下一次模型调用之前**
  收到那条消息，**不经父转发**；父只从**审计／回放**里旁观；
* **发送＝一次普通工具调用**（`message_sibling`）⇒ **照走既有的授权链**（`_authorize`／审批档位），
  **没有第二条放行路径**。

**预登记（第 103 回合）**：

| 量 | 值 | 为什么 |
| --- | --- | --- |
| `MAX_BODY_CHARS` | **500** | "短消息"——兄弟通道是**接线**，不是搬正文（搬正文有 W33 外溢那条路） |
| `MAX_PENDING_PER_AGENT` | **32** | **"多少条算爆"**：收件箱上限，超了**显式报错**（不静默丢） |
| `MAX_SENDS_PER_AGENT` | **32** | 一个子代理一轮里最多发这么多；超了**显式报错** |

**审计／回放字段**（每条消息一行，append-only）：`seq`／`group`／`from`／`to`／`chars`／`ts`／`state`
（`delivered`／`refused:<reason>`）。**正文只在记账里**（不进父的上下文）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Optional

from . import runtime as _runtime

#: **预登记常数**（见模块头那张表）。
MAX_BODY_CHARS = 500
MAX_PENDING_PER_AGENT = 32
MAX_SENDS_PER_AGENT = 32
#: 收件方收到的那条消息长什么样（**它进收件方的上下文**，所以带发送方与"这不是用户说的"）。
MESSAGE_TEMPLATE = "[sibling message from {sender}] {body}"


@dataclass
class SiblingMessage:
    """一条兄弟消息（**审计与回放的单元**）。"""

    seq: int
    group: str
    sender: str
    recipient: str
    body: str
    ts: float
    state: str

    def as_record(self) -> dict[str, Any]:
        return {"seq": self.seq, "group": self.group, "from": self.sender, "to": self.recipient,
                "chars": len(self.body), "ts": self.ts, "state": self.state, "body": self.body}


@dataclass
class SiblingBus:
    """**同一批（同一个父）之下**的消息总线。父只旁观：`transcript(group)`。"""

    name: str = "default"
    messages: list[SiblingMessage] = field(default_factory=list)
    members: dict[str, str] = field(default_factory=dict)   # agent_id -> group
    pending: dict[str, int] = field(default_factory=dict)
    sent: dict[str, int] = field(default_factory=dict)

    # -- membership --------------------------------------------------------- #
    def join(self, agent_id: str, group: str) -> None:
        self.members[str(agent_id)] = str(group)

    def leave(self, agent_id: str) -> None:
        """**收工**：离开之后**不再收得到**（负向 A 的另一半：已结束 ⇒ 显式报错）。"""

        self.members.pop(str(agent_id), None)

    def group_of(self, agent_id: str) -> Optional[str]:
        return self.members.get(str(agent_id))

    # -- addressing --------------------------------------------------------- #
    def _resolve(self, sender: str, recipient: str) -> tuple[Optional[str], Optional[str]]:
        """`(收件方的 group, 拒绝原因)`。**拒绝原因一律显式**（不静默丢）。"""

        target = str(recipient or "").strip()
        if not target:
            return None, "recipient is required"
        mine = self.members.get(str(sender))
        if mine is None:
            return None, f"sender is not on the bus: {sender}"
        if target == str(sender):
            return None, "cannot message yourself"
        theirs = self.members.get(target)
        if theirs is None:
            # **收件方不存在／已结束**（`leave` 之后就从 members 里没了）⇒ 必须显式报错。
            return None, (f"no live sibling named {target!r} — it never existed in this batch "
                          "or it has already finished")
        if theirs != mine:
            return None, f"{target!r} is not a sibling: it belongs to another parent"
        return theirs, None

    # -- the channel --------------------------------------------------------- #
    def send(self, *, sender: str, recipient: str, body: str) -> dict[str, Any]:
        """发一条短消息。返回**记账行**（`ok=False` 时 `error` 显式给出）。"""

        group, refusal = self._resolve(str(sender), str(recipient))
        text = str(body or "").strip()
        state = "delivered"
        if refusal is None and not text:
            refusal = "body is required"
        if refusal is None and len(text) > MAX_BODY_CHARS:
            refusal = f"body too long: {len(text)} chars > {MAX_BODY_CHARS}"
        # **更具体的错先报**：收件箱满 ⇒ 报"收件箱满"，而不是"你自己发太多"。
        if refusal is None and self.pending.get(str(recipient), 0) >= MAX_PENDING_PER_AGENT:
            refusal = (f"recipient inbox full: {MAX_PENDING_PER_AGENT} unread sibling messages")
        if refusal is None and self.sent.get(str(sender), 0) >= MAX_SENDS_PER_AGENT:
            refusal = f"send limit reached: {MAX_SENDS_PER_AGENT} messages per sibling"
        if refusal is not None:
            state = f"refused:{refusal}"

        # **被拒的也要能归因**：组号退回"发送方所在的组"（否则审计行会没有组、回放里看不见）。
        message = SiblingMessage(seq=len(self.messages) + 1,
                                 group=str(group or self.members.get(str(sender), "")),
                                 sender=str(sender), recipient=str(recipient), body=text,
                                 ts=time.time(), state=state)
        self.messages.append(message)
        if refusal is not None:
            return {"ok": False, "error": refusal, "record": message.as_record()}

        engine = _runtime.get_engine(str(recipient))
        if engine is None:
            # 注册表里没有活引擎 ⇒ **也不静默丢**（把刚到的那条记账改成拒绝）。
            message.state = "refused:no_live_engine"
            return {"ok": False, "error": "recipient has no live engine",
                    "record": message.as_record()}
        # **投递＝既有的 steering 通路**：收件方在它下一次模型调用之前拿到；**父不参与转发**。
        engine.queue_steering(MESSAGE_TEMPLATE.format(sender=sender, body=text),
                              {"kind": "sibling_message", "from": str(sender)})
        self.pending[str(recipient)] = self.pending.get(str(recipient), 0) + 1
        self.sent[str(sender)] = self.sent.get(str(sender), 0) + 1
        return {"ok": True, "record": message.as_record()}

    def drain(self, agent_id: str) -> int:
        """收件方**取走**它未读的条数（收件方把它交给引擎之后调用）。"""

        count = self.pending.pop(str(agent_id), 0)
        return count

    # -- 回放（父／审计只读这里）--------------------------------------------- #
    def transcript(self, group: Optional[str] = None) -> list[dict[str, Any]]:
        """**逐条回放**：按 `seq` 顺序给出（可选只看某一个 group）。"""

        return [m.as_record() for m in sorted(self.messages, key=lambda x: x.seq)
                if group is None or m.group == str(group)]


_BUSES: dict[str, SiblingBus] = {}


def group_name(runner: Any) -> str:
    """**这一批叫什么**：同一个 runner（＝同一个父）下的子代理算同一批。

    **不新开一张表**：批次名就是从 runner 身上取一个稳定标识（工作区路径 ＋ 进程）。
    """

    workspace = getattr(runner, "workspace", None)
    return f"{workspace or 'default'}#{id(runner)}"


def enabled(runner: Any) -> bool:
    """**这一档开没开**（`config.sibling_messages`，**默认关**）。"""

    try:
        from ..config import load_config

        return bool(getattr(load_config(getattr(runner, "workspace", None)), "sibling_messages", False))
    except Exception:  # noqa: BLE001 — 读不到配置＝不开（保守）
        return False


def bus_for(name: str = "default") -> SiblingBus:
    """进程内按名字取总线（**同一批＝同一个名字**）。"""

    return _BUSES.setdefault(str(name), SiblingBus(name=str(name)))


def reset(name: Optional[str] = None) -> None:
    """清掉一张（或全部）总线 —— 测试与"这一批收工"用。"""

    if name is None:
        _BUSES.clear()
    else:
        _BUSES.pop(str(name), None)


def sibling_message_tools(*, agent_id: str, bus_name: str = "default") -> list:
    """`message_sibling` —— **只在开了这一档的子代理里注册**（默认池仍是 94 件）。

    它是**一次普通工具调用** ⇒ 照走既有的授权链（`_authorize`／审批档位）；
    **没有第二条放行路径**（负向 B 就是钉这一条）。
    """

    from coworker.tools import schema as ai

    def message_sibling(to: str, body: str) -> dict:
        """Send a short message to a SIBLING subagent (same parent) working in this batch.
        The message is delivered straight to that sibling's next step — it is NOT routed
        through the parent. Keep it short: this is for coordination ("I finished the
        schema, you can start"), not for shipping artifacts.

        Args:
            to (str): the sibling's subagent id.
            body (str): the message (short; plain text).
        """

        return bus_for(bus_name).send(sender=str(agent_id), recipient=str(to), body=str(body))

    return [
        ai.tool(
            message_sibling,
            metadata=ai.ToolMetadata(
                category="message",
                risk_level="low",
                capabilities=["message"],
                requires_approval=False,
            ),
        )
    ]

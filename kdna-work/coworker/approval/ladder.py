"""授权阶梯 —— 一次批准 → 常设规则 → 白名单（阶段 17k，施工单 B8-A）。

要解决的问题只有一句话：**人批过一次之后，不该每次都再点一遍**——但"少点一次"不能
变成"没人看得见"。所以这不是一个新的放行开关，而是**把一次批准升格成一条可回放、可撤销、
有边界的规则**。

三级语义（施工单判据逐条落成代码常量，不是散文）：

* ``once`` —— **一次批准，用完即消**。等价于既有的 ``ActionApprovalStore`` 绑定：
  绑的是那一次**具体动作**，验证一次就退休。
* ``standing`` —— **常设规则**：绑到**具名目标**（这个域名 / 这个连接器目的地 / 这个目录），
  并且**必须带有效期或次数上限**（可两者都有）。到期 / 用满 → 自动回到审批。
* ``allowlist`` —— **白名单**：**长期**（没有默认期限），但**仍然可见、仍然可撤销**。
  "长期"不等于"没人管"——它照样是一条能被列出、能被撤销的条目。

两条硬边界（施工单要求"写清哪些类永不可升格，并给判据"）：

1. **不可逆类永不可升格**。判据是 ``risk.py`` 的分类（只读引用，不改）：``exec``（跑命令）
   与 ``write_local``（改本机文件）**只能停在 ``once``**——它们的后果不能被"目标名"圈住
   （同一条命令换个参数就是另一回事），把一条命令升成常设规则等于把"审批"换成"前缀匹配"。
   这条与既有实现的口径逐字一致：``permissions.standing_rule_candidate`` 从来只对
   ``external`` 风险产生候选，``connectors.tool_defs.TARGET_ARGS`` 也从不登记命令类工具。
   施工单里的动作类别 ``action_class="irreversible"`` 另外直接读绝——它是"删除/覆盖"，
   **连"这一类"都不进阶梯**。
2. **常设规则/白名单必须绑具名目标**。判据是 :func:`check_binding`：通配符、glob、
   裸域名（"所有 example.com 的页面"）一律拒绝；要的是**一个具体地址/句柄/目录**。
   没有具名目标，"这类动作"就是不可枚举的，那它不该有常设规则。

**升格是显式事件**：谁、什么时候、把哪一级升到哪一级、依据是什么，都进事件流
（:class:`LadderEvent` 的字段与 ``projects.models.MessageEvent`` **逐字相同**，由
:func:`ladder_event_shape_matches_project_stream` 机器比对）——沿用 B4/B7 的同一个形状，
不另造一套事件词汇。撤销同样是事件，且**下一次同类动作必须重新回到审批**。

**可见性只读一份**：:meth:`LadderStore.state` 就是"当前有哪些常设规则/白名单、谁批的、
什么时候到期"的**唯一**读数（规则 + 事件流一次读全），作战图读它，不另算一份。

**这个模块不执行任何动作。** 它只回答"这条规则在不在、还算不算数"，放行判决仍在
``PermissionEngine.evaluate`` 那条唯一漏斗里（``make_engine_resolver`` 把本层接进去）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field, fields as dataclass_fields
from pathlib import Path
from typing import Any, Callable, Optional

from ..risk import RiskClass, classify

LADDER_FILENAME = "ladder.json"
#: 常设规则的默认边界（施工单："带有效期或次数上限"）。先量再调。
DEFAULT_STANDING_TTL_SECONDS = 30 * 24 * 3600.0
DEFAULT_STANDING_MAX_USES = 100

#: 长期 = 没有默认期限。用一个显式哨兵表达"白名单默认不设期限"，而不是 None——
#: None 在 ``LadderRule.ttl_seconds`` 里表示"调用方没给"，两者语义不同。
NO_EXPIRY = float("inf")


class Rung:
    """三级的名字（值对象：只用来写盘和进事件 refs，不是行为类型）。"""

    ONCE = "once"
    STANDING = "standing"
    ALLOWLIST = "allowlist"


class LadderError(ValueError):
    """阶梯层的状态不合法。"""


@dataclass(frozen=True)
class TargetedBinding:
    """一次具名目标绑定的判定结果。``ok=False`` 时 ``reason`` 是稳定标识。"""

    ok: bool
    target: str = ""
    reason: str = ""
    detail: str = ""


@dataclass(frozen=True)
class PromotionAllowed:
    ok: bool = True
    rung: str = Rung.STANDING
    risk_class: str = ""
    tool: str = ""
    target: str = ""
    needs_precedent: str = ""


@dataclass(frozen=True)
class PromotionRefusal:
    ok: bool = False
    reason: str = ""
    detail: str = ""


# ── 具名目标：通配 / 裸域名一律拒绝 ─────────────────────────────────────────

_WILDCARD_CHARS = ("*", "?", "[", "]", "{", "}")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_HOST_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_BARE_HOST_RE = re.compile(r"^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def check_binding(target: str) -> TargetedBinding:
    """这个目标**是不是一个具名目标**——常设规则/白名单的必要条件。

    判据（负向对照①要打红的就是这条）：

    * 空 / 只有空白 → ``empty_target``；
    * 含通配或 glob（``*`` ``?`` ``[`` ``]`` ``{`` ``}``）→ ``wildcard_target``；
    * **裸域名 / 裸主机名**（``example.com`` / ``api.example.com``：没有 scheme、没有路径、
      没有句柄分隔）→ ``bare_domain_target``；它是"这一类目的地"的代名词，不是"这一个"；
    * 其余（``https://example.com/a`` / ``platform:chat-42`` / ``/Users/x/proj/out``）→ 具名。
    """

    text = (target or "").strip()
    if not text:
        return TargetedBinding(False, reason="empty_target", detail="目标为空")
    if any(char in text for char in _WILDCARD_CHARS):
        return TargetedBinding(
            False,
            reason="wildcard_target",
            detail=f"目标里有通配/glob：{text!r}——常设规则必须绑一个具名目标，不能绑一类目标",
        )
    if any(char.isspace() for char in text):
        return TargetedBinding(
            False, reason="malformed_target", detail=f"目标里有空白：{text!r}"
        )
    if "," in text:
        return TargetedBinding(
            False,
            reason="multiple_targets",
            detail=f"一条规则只能绑一个目标，收到 {text!r}",
        )
    if _SCHEME_RE.match(text):
        return TargetedBinding(True, target=text)
    if ":" in text or text.startswith(("/", "./", "../", "~")) or _WINDOWS_DRIVE_RE.match(text):
        return TargetedBinding(True, target=text)
    if _BARE_HOST_RE.match(text) and _HOST_RE.match(text):
        return TargetedBinding(
            False,
            reason="bare_domain_target",
            detail=(
                f"{text!r} 是裸域名——它代表「这一类目的地」，不是「这一个目的地」；"
                f"常设规则要绑到具体地址（如 https://{text}/a）或具体句柄上"
            ),
        )
    return TargetedBinding(
        False,
        reason="unnamed_target",
        detail=f"{text!r} 既不是地址、也不是句柄或路径——无法作为常设规则的绑定",
    )


# ── 可升格面：风险类 → 能达到的最高一级 ─────────────────────────────────────

#: **这就是施工单里"哪些类永不可升格"的那张表**，而且是代码而不是文档——判据可以枚举。
#: 键是 ``risk.py`` 的五类风险（权威定义只读引用）。``read`` 本来就不进闸门，写在这里
#: 只是为了让"五类都被想过一遍"可被枚举（单测核这五个键与 ``RiskClass`` 逐个相等）。
MAX_RUNG: dict[RiskClass, str] = {
    # 纯读不经审批，阶梯与它无关；封顶写成 once 以免有人误以为它能进白名单。
    RiskClass.READ: Rung.ONCE,
    # **硬边界**：跑命令 / 改本机文件只能一次一批准。
    RiskClass.EXEC: Rung.ONCE,
    RiskClass.WRITE_LOCAL: Rung.ONCE,
    # 目的地由宿主配置固定（连接器目的地）→ 可绑具名目标 → 可长期白名单。
    RiskClass.EXTERNAL: Rung.ALLOWLIST,
    # 目的地由调用方在调用时选（URL / 查询）→ 同样可绑"这一个地址"→ 可长期白名单。
    RiskClass.EGRESS: Rung.ALLOWLIST,
}

#: 动作类别 → 风险类（与 ``projects.actions.tool_call_for`` 同一套翻法；这里是只读映射）。
ACTION_RISK: dict[str, RiskClass] = {
    "write_outside_workspace": RiskClass.WRITE_LOCAL,
    "execute": RiskClass.EXEC,
    "network": RiskClass.EGRESS,
    "irreversible": RiskClass.EXEC,
}

_RUNG_ORDER = {Rung.ONCE: 0, Rung.STANDING: 1, Rung.ALLOWLIST: 2}

#: 稳定拒绝原因（负向对照直接核这几个字符串，避免"红是红了但红错地方"）。
REFUSE_IRREVERSIBLE = "never_promotable_irreversible"
REFUSE_RISK_CAP = "risk_class_caps_at_once"
REFUSE_EXEC_CAP = "never_promotable_exec"
REFUSE_UNKNOWN_RISK = "unknown_risk_class"
REFUSE_UNKNOWN_RUNG = "unknown_rung"
REFUSE_NO_TARGET = "no_named_target"
REFUSE_NO_BOUND = "no_expiry_or_use_cap"
REFUSE_NO_EVIDENCE = "no_evidence"
REFUSE_NO_APPROVER = "no_approver"
REFUSE_NO_PRECEDENT = "no_once_precedent"


def promotable_rungs(risk_class: Any) -> tuple[str, ...]:
    """这一类风险**能达到**的级（单调前缀：once ⊆ standing ⊆ allowlist）。"""

    value = risk_class.value if isinstance(risk_class, RiskClass) else str(risk_class)
    try:
        risk = RiskClass(value)
    except ValueError:
        return (Rung.ONCE,)
    cap = _RUNG_ORDER[MAX_RUNG[risk]]
    return tuple(rung for rung, rank in _RUNG_ORDER.items() if rank <= cap)


def validate_promotion(
    *,
    rung: str,
    tool: str,
    target: str,
    risk: str = "",
    action_class: str = "",
    approver: str = "",
    evidence: str = "",
) -> PromotionAllowed | PromotionRefusal:
    """把一条"升格请求"判成**允不允许**。纯函数：不看现状、不落盘、不发事件。

    拒绝原因都是稳定标识（负向对照逐条核）：

    * ``never_promotable_irreversible`` —— 动作类别是"不可逆"（删除/覆盖）。硬边界。
    * ``never_promotable_exec`` / ``risk_class_caps_at_once`` —— ``risk.py`` 的 ``exec`` /
      ``write_local``。
    * ``no_named_target``（``check_binding`` 的原因原样带出）—— 目标不具名。
    * ``no_expiry_or_use_cap`` —— ``standing`` 既没有效期、也没次数上限。
    * ``no_evidence`` / ``no_approver`` —— 缺"谁批的、依据什么"。
    * ``unknown_rung`` / ``unknown_risk_class`` / ``unknown_action_class`` —— 名字不认识
      （拒绝而不是猜）。
    """

    if rung not in _RUNG_ORDER:
        return PromotionRefusal(
            reason=REFUSE_UNKNOWN_RUNG,
            detail=f"未知授权级别: {rung!r}（只认 once/standing/allowlist）",
        )
    if rung == Rung.ONCE:
        # 一次批准不走升格——它就是既有的 ActionApprovalStore 那条路（用完即消）。
        return PromotionAllowed(
            rung=Rung.ONCE, risk_class=str(risk or ""), tool=tool, target=target
        )

    if action_class and action_class not in ACTION_RISK:
        return PromotionRefusal(
            reason="unknown_action_class",
            detail=f"未知动作类别: {action_class!r}（只接受 {sorted(ACTION_RISK)}）",
        )
    if action_class == "irreversible":
        return PromotionRefusal(
            reason=REFUSE_IRREVERSIBLE,
            detail=(
                "不可逆类（删除/覆盖）**永不升格**：它的后果不能被一个目标名圈住，"
                "每一次都必须单独由人批（施工单硬边界）"
            ),
        )

    inferred = risk or (ACTION_RISK[action_class].value if action_class else "")
    if not inferred:
        inferred = classify(tool).value
    try:
        risk_class = RiskClass(inferred)
    except ValueError:
        return PromotionRefusal(
            reason=REFUSE_UNKNOWN_RISK, detail=f"未知风险类: {inferred!r}"
        )
    if _RUNG_ORDER[rung] > _RUNG_ORDER[MAX_RUNG[risk_class]]:
        if risk_class is RiskClass.EXEC:
            reason, what = REFUSE_EXEC_CAP, "执行类命令"
        else:
            reason, what = REFUSE_RISK_CAP, "写本机文件"
        return PromotionRefusal(
            reason=reason,
            detail=(
                f"风险类 {risk_class.value} 封顶在 once：{what}的后果不能被具名目标圈住，"
                f"升格等于把审批换成匹配"
            ),
        )

    binding = check_binding(target)
    if not binding.ok:
        return PromotionRefusal(reason=REFUSE_NO_TARGET, detail=binding.detail)
    if not tool.strip():
        return PromotionRefusal(
            reason=REFUSE_NO_TARGET, detail="没写工具名——规则绑不住任何东西"
        )
    if not approver.strip():
        return PromotionRefusal(
            reason=REFUSE_NO_APPROVER, detail="升格必须记下**谁**批准的"
        )
    if not evidence.strip():
        return PromotionRefusal(
            reason=REFUSE_NO_EVIDENCE,
            detail="升格必须记下**依据**（哪一次批准、什么理由）",
        )
    return PromotionAllowed(
        rung=rung,
        risk_class=risk_class.value,
        tool=tool,
        target=binding.target,
        needs_precedent=Rung.ONCE,
    )


# ── 规则与事件 ─────────────────────────────────────────────────────────────


@dataclass
class LadderRule:
    """一条**常设规则**或**白名单**条目。``revoked_at`` 是能让它立刻失效的开关之一。"""

    id: str
    rung: str
    risk_class: str
    tool: str
    target: str
    approved_by: str
    evidence: str
    created_at: float = field(default_factory=time.time)
    #: 有效期（秒）。``None`` = 没给；``NO_EXPIRY`` = 白名单的"长期"。
    ttl_seconds: Optional[float] = None
    #: 次数上限。``None`` = 没给。有效期与次数**至少给一个**（standing 的判据）。
    max_uses: Optional[int] = None
    uses: int = 0
    revoked_at: Optional[float] = None
    revoked_by: str = ""
    revoke_reason: str = ""
    from_event: str = ""

    def expires_at(self) -> Optional[float]:
        if self.ttl_seconds is None or self.ttl_seconds == NO_EXPIRY:
            return None
        return self.created_at + float(self.ttl_seconds)

    def is_expired(self, now: Optional[float] = None) -> bool:
        expiry = self.expires_at()
        return expiry is not None and (time.time() if now is None else now) >= expiry

    def is_exhausted(self) -> bool:
        return self.max_uses is not None and self.uses >= int(self.max_uses)

    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    def active(self, now: Optional[float] = None) -> bool:
        return not self.is_revoked() and not self.is_expired(now) and not self.is_exhausted()

    def status(self, now: Optional[float] = None) -> str:
        if self.is_revoked():
            return "revoked"
        if self.is_expired(now):
            return "expired"
        if self.is_exhausted():
            return "exhausted"
        return "active"

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["expires_at"] = self.expires_at()
        payload["status"] = self.status()
        payload["remaining_uses"] = (
            None if self.max_uses is None else max(0, int(self.max_uses) - int(self.uses))
        )
        return payload

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "LadderRule":
        names = {f.name for f in dataclass_fields(cls)}
        return cls(**{k: v for k, v in (raw or {}).items() if k in names})


@dataclass
class LadderEvent:
    """升格 / 撤销 / 命中 / 一次批准 的一次留痕。

    字段与 ``coworker.projects.models.MessageEvent`` **逐字相同**（名字 + 顺序 + 默认值），
    所以回放用的是 B4/B7 的同一套读法——见 :func:`ladder_event_shape_matches_project_stream`。
    与项目事件流的差别只在**落在哪个文件**：项目事件流属于一个项目，阶梯事件属于这台机器
    的授权状态（同一个员工可能在几个项目里都用同一条常设规则）。
    """

    id: str
    project_id: str
    seq: int
    kind: str
    frm: str
    to: str
    body: str = ""
    visibility: str = "conclusion"
    refs: dict[str, Any] = field(default_factory=dict)
    at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def ladder_event_shape_matches_project_stream() -> bool:
    """阶梯事件与项目事件流**字段逐个相同**（名字 + 顺序 + 默认值）。"""

    from ..projects.models import MessageEvent

    ours = [(f.name, f.default) for f in dataclass_fields(LadderEvent)]
    theirs = [(f.name, f.default) for f in dataclass_fields(MessageEvent)]
    return ours == theirs


@dataclass(frozen=True)
class LadderDecisions:
    """漏斗里那一格的判决（``make_engine_resolver`` 的返回值形状）。"""

    allowed: bool
    reason: str = ""
    rule: str = ""
    rung: str = ""


# ── 存储：一份 ladder.json，可检视 ──────────────────────────────────────────


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:  # pragma: no cover - 平台差异
        return
    try:
        os.fsync(fd)
    except OSError:  # pragma: no cover
        pass
    finally:
        os.close(fd)


class LadderStore:
    """授权阶梯的唯一落盘点：``<state-dir>/approval/ladder.json``。

    文件里是 ``{schema_version, revision, seq, rules[], events[]}``——**规则与事件在同一个
    文件里**，因为"这条规则从哪来"和"它现在算不算数"必须能一次读全（施工单第 5 条：
    可见性只读一份，不另造状态）。原子写 + 0600，沿用 ``projects.store`` 的先例。
    """

    SCHEMA_VERSION = 1

    def __init__(self, path: Optional[str | Path] = None) -> None:
        if path is None:
            from ..secrets import state_dir

            path = state_dir() / "approval" / LADDER_FILENAME
        self.path = Path(path)
        self.rules: list[LadderRule] = []
        self.events: list[LadderEvent] = []
        self.seq = 0
        self._load()

    # -- 落盘 --------------------------------------------------------------
    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, json.JSONDecodeError) as exc:
            raise LadderError(
                f"授权阶梯文件不可读 {self.path}（{exc.__class__.__name__}）"
            ) from exc
        version = raw.get("schema_version", self.SCHEMA_VERSION)
        if version != self.SCHEMA_VERSION:
            raise LadderError(
                f"授权阶梯是 schema_version={version}，本代码只认 {self.SCHEMA_VERSION}"
            )
        self.rules = [LadderRule.from_dict(r) for r in raw.get("rules", [])]
        self.events = [LadderEvent(**e) for e in raw.get("events", [])]
        self.seq = int(raw.get("seq", len(self.events)))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": self.SCHEMA_VERSION,
            "revision": self.revision(),
            "seq": self.seq,
            "rules": [r.to_dict() for r in self.rules],
            "events": [e.to_dict() for e in self.events],
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
            _fsync_dir(self.path.parent)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def revision(self) -> str:
        """规则状态的短指纹——作战图/证据里"这份读数对应哪一版"的坐标。"""

        blob = json.dumps(
            [
                {
                    "id": r.id,
                    "rung": r.rung,
                    "uses": r.uses,
                    "revoked_at": r.revoked_at,
                    "expires_at": r.expires_at(),
                }
                for r in sorted(self.rules, key=lambda r: r.id)
            ],
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(blob).hexdigest()[:16]

    # -- 事件 --------------------------------------------------------------
    def _emit(
        self,
        *,
        kind: str,
        frm: str,
        to: str,
        body: str,
        refs: Optional[dict[str, Any]] = None,
        project_id: str = "",
        visibility: str = "conclusion",
    ) -> LadderEvent:
        self.seq += 1
        event = LadderEvent(
            id=f"l{self.seq:04d}",
            project_id=project_id,
            seq=self.seq,
            kind=kind,
            frm=frm,
            to=to,
            body=body,
            visibility=visibility,
            refs=dict(refs or {}),
        )
        self.events.append(event)
        return event

    def events_for(self, rule_id: str) -> list[LadderEvent]:
        return [
            e for e in self.events
            if str((e.refs or {}).get("rule_id", "")) == rule_id
        ]

    def seq_contiguous(self) -> bool:
        return [e.seq for e in self.events] == list(range(1, len(self.events) + 1))

    def promotion_precedent(self, rule: LadderRule) -> Optional[dict[str, Any]]:
        """这条规则升格**之前**有没有一次 ``once`` 批准的留痕？有就返回那条事件。

        判据（负向对照④要打红的就是这条）：``standing`` / ``allowlist`` 之前必须有一次
        ``once``——**先批一次，才谈得上把它升格**；升格事件之后就不再往回头看。
        """

        precedent: Optional[dict[str, Any]] = None
        for event in self.events:
            refs = dict(event.refs or {})
            if str(refs.get("rule_id", "")) != rule.id:
                continue
            if event.kind == "report" and refs.get("ladder_action") == "once":
                precedent = event.to_dict()
            elif event.kind == "review" and refs.get("ladder_action") in ("promote", "revoke"):
                break
        return precedent

    # -- 写：批准 / 升格 / 撤销 --------------------------------------------
    def record_once(
        self,
        *,
        tool: str,
        target: str = "",
        risk: str = "",
        approved_by: str = "user",
        evidence: str = "",
        project_id: str = "",
        action_class: str = "",
    ) -> tuple[str, LadderEvent]:
        """记一次 ``once`` 批准（用完即消）。这条留痕就是后面升格的**依据**。

        返回 ``(rule_id, event)``——``rule_id`` 是升格时的把手（先批一次 → 再升格同一条）。
        """

        rule_id = f"r-{uuid.uuid4().hex[:12]}"
        event = self._emit(
            kind="report",
            frm=approved_by,
            to=project_id or "workspace",
            body=f"批准一次：{tool} → {target or '(未指定目标)'}",
            project_id=project_id,
            refs={
                "ladder_action": "once",
                "rule_id": rule_id,
                "rung": Rung.ONCE,
                "tool": tool,
                "target": target,
                "risk_class": risk or classify(tool).value,
                "evidence": evidence,
                "approved_by": approved_by,
                "action_class": action_class,
            },
        )
        self.save()
        return rule_id, event

    def promote(
        self,
        *,
        rung: str,
        tool: str,
        target: str,
        approved_by: str,
        evidence: str,
        rule_id: str = "",
        risk: str = "",
        action_class: str = "",
        ttl_seconds: Optional[float] = None,
        max_uses: Optional[int] = None,
        project_id: str = "",
        task_id: str = "",
    ) -> LadderRule:
        """把一次批准**显式升格**成 ``standing`` 或 ``allowlist``。

        三道门一起把住：① :func:`validate_promotion`（可升格面 / 具名目标 / 依据齐全）；
        ② ``standing`` 必须有有效期或次数上限；③ ``once`` 先例必须在事件流里
        （**先批一次才谈升格**）。任何一道不过 → :class:`LadderError`，不落盘。

        ``rule_id`` 给定 = 升格**已有**的那条一次批准；不给 = 新开一条（此时必须已有同
        ``tool``+``target`` 的 ``once`` 先例，否则拒绝）。
        """

        allowed = validate_promotion(
            rung=rung, tool=tool, target=target, risk=risk,
            action_class=action_class, approver=approved_by, evidence=evidence,
        )
        if isinstance(allowed, PromotionRefusal):
            raise LadderError(f"{allowed.reason}: {allowed.detail}")

        if rung == Rung.STANDING:
            ttl = DEFAULT_STANDING_TTL_SECONDS if ttl_seconds is None else ttl_seconds
            cap = DEFAULT_STANDING_MAX_USES if max_uses is None else max_uses
            if not ttl and not cap:
                raise LadderError(
                    f"{REFUSE_NO_BOUND}: 常设规则必须带有效期或次数上限"
                    f"（否则它就是一条没人管的白名单）"
                )
            if ttl_seconds is not None and not ttl_seconds:
                ttl = NO_EXPIRY if max_uses else DEFAULT_STANDING_TTL_SECONDS
            if max_uses is not None and not max_uses:
                cap = None
        else:
            ttl = NO_EXPIRY if ttl_seconds is None else ttl_seconds
            cap = max_uses

        rule = LadderRule(
            id=rule_id or f"r-{uuid.uuid4().hex[:12]}",
            rung=rung,
            risk_class=allowed.risk_class,
            tool=tool,
            target=allowed.target,
            approved_by=approved_by,
            evidence=evidence,
            ttl_seconds=ttl,
            max_uses=cap,
        )
        if rule_id:
            if not any(r.id == rule_id for r in self.rules):
                # 只允许升格一条已存在的 once 留痕（同一 id）。
                event_ids = {
                    str((e.refs or {}).get("rule_id", ""))
                    for e in self.events
                    if (e.refs or {}).get("ladder_action") == "once"
                }
                if rule_id not in event_ids:
                    raise LadderError(f"{REFUSE_NO_PRECEDENT}: 没有这条一次批准的留痕 {rule_id!r}")
        precedent_rule = rule if not rule_id else LadderRule(
            id=rule_id, rung=rung, risk_class=allowed.risk_class, tool=tool,
            target=allowed.target, approved_by=approved_by, evidence=evidence,
        )
        if rung == Rung.STANDING or rung == Rung.ALLOWLIST:
            if self.promotion_precedent(precedent_rule) is None and not rule_id:
                raise LadderError(
                    f"{REFUSE_NO_PRECEDENT}: 这条规则没有 {Rung.ONCE} 先例"
                    f"——先批一次（record_once），才谈得上升格"
                )
        event = self._emit(
            kind="review",
            frm=approved_by,
            to=project_id or "workspace",
            body=f"升格为{rung_label(rung)}：{tool} → {allowed.target}",
            project_id=project_id,
            refs={
                "ladder_action": "promote",
                "rule_id": rule.id,
                "from_rung": Rung.ONCE,
                "rung": rung,
                "tool": tool,
                "target": allowed.target,
                "risk_class": allowed.risk_class,
                "evidence": evidence,
                "approved_by": approved_by,
                "action_class": action_class,
                "task_id": task_id,
                "ttl_seconds": ttl,
                "max_uses": cap,
            },
        )
        rule.from_event = event.id
        # 覆盖同 id 的旧条目（升格是"这条规则现在到了哪一级"，不是新开一条）。
        self.rules = [r for r in self.rules if r.id != rule.id]
        self.rules.append(rule)
        self.save()
        return rule

    def revoke(self, rule_id: str, *, revoked_by: str, reason: str = "") -> LadderRule:
        """撤销一条常设规则/白名单。**下一次同类动作必须重新回到审批**。"""

        rule = next((r for r in self.rules if r.id == rule_id), None)
        if rule is None:
            raise LadderError(f"没有这条规则: {rule_id!r}")
        if rule.is_revoked():
            raise LadderError(f"这条规则已经撤销过了: {rule_id!r}")
        rule.revoked_at = time.time()
        rule.revoked_by = revoked_by
        rule.revoke_reason = reason
        self._emit(
            kind="review",
            frm=revoked_by,
            to="workspace",
            body=f"撤销{rung_label(rule.rung)}：{rule.tool} → {rule.target}",
            refs={
                "ladder_action": "revoke",
                "rule_id": rule.id,
                "rung": rule.rung,
                "tool": rule.tool,
                "target": rule.target,
                "evidence": reason,
                "approved_by": revoked_by,
            },
        )
        self.save()
        return rule

    # -- 读：判决（漏斗里那一格） ------------------------------------------
    def match(
        self, tool: str, arguments: dict[str, Any], risk: Any = None
    ) -> Optional[LadderRule]:
        """哪条**在册**规则命中这次调用（并记一次使用）。没命中返回 ``None``。

        只认 ``external`` / ``egress``（``MAX_RUNG`` 的同一份表）：命令类与写本机文件
        **永远**不在这里被放行——即便有人手工往文件里塞了一条。

        ``risk`` 是漏斗**已经算过**的那一个（含用户本地覆盖与 MCP 声明）——必须用它，
        不能只看工具名重算：连接器工具的类别来自宿主配置的 metadata，名字本身查不出来。
        """

        effective = risk if isinstance(risk, RiskClass) else None
        if effective is None and isinstance(risk, str):
            try:
                effective = RiskClass(risk)
            except ValueError:
                effective = None
        if effective is None:
            effective = classify(tool)
        if _RUNG_ORDER[MAX_RUNG[effective]] < _RUNG_ORDER[Rung.STANDING]:
            return None
        args = arguments or {}
        target = ""
        for key in ("target", "url", "path", "chat", "recipient", "handle", "to"):
            value = args.get(key)
            if isinstance(value, str) and value.strip():
                target = value.strip()
                break
        now = time.time()
        for rule in self.rules:
            if rule.tool != tool or not rule.active(now):
                continue
            if rule.target and target != rule.target:
                continue
            rule.uses += 1
            self._emit(
                kind="report",
                frm="permission-engine",
                to="workspace",
                body=f"命中{rung_label(rule.rung)}：{rule.tool} → {rule.target}",
                refs={
                    "ladder_action": "used",
                    "rule_id": rule.id,
                    "rung": rule.rung,
                    "tool": rule.tool,
                    "target": rule.target,
                    "uses": rule.uses,
                    "max_uses": rule.max_uses,
                },
            )
            self.save()
            return rule
        return None

    def decide(self, tool: str, risk: Any, arguments: dict[str, Any]) -> Optional[LadderDecisions]:
        """漏斗的调法：给一个判决或 ``None``（不归阶梯管）。"""

        rule = self.match(tool, arguments or {}, risk)
        if rule is None:
            return None
        label = f"{rule.tool} → {rule.target}"
        return LadderDecisions(
            allowed=True,
            reason=f"allowed by {rule.rung}: {label}",
            rule=label,
            rung=rule.rung,
        )

    # -- 读：可见性（施工单第 5 条） ----------------------------------------
    def state(self, now: Optional[float] = None) -> dict[str, Any]:
        """**当前有哪些常设规则/白名单、谁批的、什么时候到期**的一次读取。

        作战图（B5 同源原则）读这里，不另算一份：``rules`` 是全量（含 revoked/expired，
        所以"撤销过什么"也看得见），``active`` 是当前真正生效的那几条。
        """

        stamp = time.time() if now is None else now
        rows = [r.to_dict() for r in self.rules]
        active = [r.to_dict() for r in self.rules if r.active(stamp)]
        return {
            "ok": True,
            "readonly": True,
            "revision": self.revision(),
            "rules": rows,
            "active": active,
            "counts": {
                "rules": len(self.rules),
                "active": len(active),
                "standing": sum(1 for r in active if r["rung"] == Rung.STANDING),
                "allowlist": sum(1 for r in active if r["rung"] == Rung.ALLOWLIST),
                "revoked": sum(1 for r in self.rules if r.is_revoked()),
            },
            "never_promotable": {
                "risk_classes": sorted(
                    k.value for k, cap in MAX_RUNG.items() if cap == Rung.ONCE
                ),
                "action_classes": ["irreversible"],
            },
            "events": [e.to_dict() for e in self.events],
            "seq_contiguous": self.seq_contiguous(),
        }

    # -- 读：回放 ----------------------------------------------------------
    def replay(self) -> dict[str, Any]:
        """只吃事件流重放出的规则状态，再与现状对账（沿用 B4/B7 的两步读法）。"""

        folded: dict[str, dict[str, Any]] = {}
        for event in self.events:
            refs = dict(event.refs or {})
            action = refs.get("ladder_action")
            rule_id = str(refs.get("rule_id", ""))
            if not rule_id:
                continue
            if action == "once":
                folded.setdefault(rule_id, {})["once"] = True
            elif action == "promote":
                folded.setdefault(rule_id, {}).update(
                    {
                        "rung": refs.get("rung", ""),
                        "tool": refs.get("tool", ""),
                        "target": refs.get("target", ""),
                        "risk_class": refs.get("risk_class", ""),
                        "approved_by": refs.get("approved_by", ""),
                        "evidence": refs.get("evidence", ""),
                    }
                )
            elif action == "revoke":
                folded.setdefault(rule_id, {})["revoked"] = True

        replayed: dict[str, dict[str, Any]] = {}
        for rule in self.rules:
            entry = folded.get(rule.id, {})
            replayed[rule.id] = {
                "rung": entry.get("rung", rule.rung),
                "tool": entry.get("tool", rule.tool),
                "target": entry.get("target", rule.target),
                "risk_class": entry.get("risk_class", rule.risk_class),
                "approved_by": entry.get("approved_by", rule.approved_by),
                "once": bool(entry.get("once")),
                "revoked": bool(entry.get("revoked")),
            }
        live = {
            rule.id: {
                "rung": rule.rung,
                "tool": rule.tool,
                "target": rule.target,
                "risk_class": rule.risk_class,
                "approved_by": rule.approved_by,
                "once": self.promotion_precedent(rule) is not None,
                "revoked": rule.is_revoked(),
            }
            for rule in self.rules
        }
        return {
            "ok": True,
            "readonly": True,
            "seq_contiguous": self.seq_contiguous(),
            "kinds": sorted({e.kind for e in self.events}),
            "replayed": replayed,
            "live": live,
            "match": replayed == live,
            "events": [
                {"seq": e.seq, "kind": e.kind, "frm": e.frm, "to": e.to,
                 "visibility": e.visibility}
                for e in self.events
            ],
        }

    def current_use(self, rule_id: str) -> dict[str, Any]:
        rule = next((r for r in self.rules if r.id == rule_id), None)
        if rule is None:
            raise LadderError(f"没有这条规则: {rule_id!r}")
        return rule.to_dict()


def rung_label(rung: str) -> str:
    return {
        Rung.ONCE: "一次批准",
        Rung.STANDING: "常设规则",
        Rung.ALLOWLIST: "白名单",
    }.get(rung, rung)


def make_engine_resolver(store: LadderStore) -> Callable[..., Optional[LadderDecisions]]:
    """把阶梯接进 ``PermissionEngine.evaluate`` 的那一格（见 ``permissions._decide``）。

    返回的 callable 只回答"**阶梯有没有意见**"：``None`` = 不归我管（漏斗照旧问人），
    :class:`LadderDecisions` = 命中一条在册规则。它**不能**把任何一条已有拒绝变成放行：
    硬底线、受保护路径、只读模式、无人值守出网都在漏斗更早的位置返回了。
    """

    def resolver(tool: str, risk: Any, arguments: dict[str, Any]) -> Optional[LadderDecisions]:
        return store.decide(tool, risk, arguments)

    return resolver

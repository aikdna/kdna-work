"""Employee object — a **named**, constrained execution identity (upgrade plan §4.1, 阶段 1 ②).

An employee is the *instance*; a persona is the *template*. The employee object merges the
identity that is already scattered across persona manifests, session records, roots and
config into one named thing, and adds the few fields that genuinely do not exist yet
(instance id/name, pinned model, work hours, budget policy, channel binding, routine
ownership, memory namespace).

Field-by-field provenance (design doc §3 字段归并表 — ``employees fields`` renders this):

==========================  ============  ==================================================
field                       判定            where it came from today
==========================  ============  ==================================================
``id``                      新增            persona ids are template ids; a session needs a
                                           stable *employee* handle to point at
``name``                    新增            persona ``name`` is the template name; the
                                           employee needs its own display name
``persona``                 归并            ``SessionRecord.agent`` / persona registry id
``role`` / ``icon``         归并            persona ``tagline`` / ``icon`` (overridable)
``workspace``               归并            ``SessionRecord.workspace``, ``roots[0]``
``extra_roots``             归并            ``SessionRecord.extra_roots`` (same dict shape)
``model`` (pinned)          新增语义        session ``model`` + ``prefs.json.default_model``;
                                           persona ``recommended_models`` stays ADVISORY
``model_fallback``          新增            what to do when the pin is unusable
``vision_model``            归并            ``config.vision_model``
``permission_mode``         归并            ``Mode`` five-state / persona
                                           ``default_permission_mode`` / ``config.mode``
``tools``                   归并            persona ``tools`` (catalog-expanded capability ids)
``channels``                归并（部分）      persona ``messaging``/``connectors`` + inbox
                                           routing binding (``InboxBinding``)
``memory_namespace``        新增（归属位）    memory scopes are global/workspace/session —
                                           none is employee-scoped
``skills``                  归并            persona ``skills`` / ``SkillStore``
``routines``                新增（归属位）    ``ScheduledTask`` had no owner
``work_hours``              新增            nothing today has "on duty" / pause
``budget``                  新增（在计量上）  逐轮 usage ledger has no per-employee ceiling
``owner`` / ``enabled``     新增            no owner or lifecycle state existed
==========================  ============  ==================================================

**Identity grants no capability.** Every field either points at an existing constraint or is
an attribution slot. ``tools`` can only *narrow* the persona's declared capability face,
``budget.on_exceed`` only accepts ``"warn"`` (plan §1 invariant #4 「不中途要额度」),
``permission_mode`` only supplies a *default* for new sessions, and the permission engine,
the isolated-execution backend and the inbox approval path are untouched.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field, fields as dataclass_fields
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

# Employee ids become file/registry keys and are addressable from a session's `agent`
# argument, so they follow the persona-id slug rule (filesystem-safe on every OS).
EMPLOYEE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

VALID_MODEL_FALLBACK = ("strict", "global_default")
VALID_BUDGET_WINDOWS = ("day", "week", "month", "total")
# The only action a budget may take is to warn: a ceiling is measurement + visibility, never
# an approval gate that interrupts a half-finished task (plan §1 invariant #4).
VALID_BUDGET_ACTIONS = ("warn",)
# Channels an employee may be bound to. Only transports that actually exist today; adding a
# channel here does not create one (the inbox routing layer owns delivery).
VALID_CHANNELS = ("in-app", "slack", "telegram")

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_NAMESPACE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:_.\-/]{0,127}$")
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")

# (field, 判定, source) — rendered by ``python -m coworker.employees fields`` so the
# evidence document's field table is generated, not hand-copied.
FIELD_SOURCES: tuple[tuple[str, str, str], ...] = (
    ("id", "新增", "员工实例 id；persona id 是模板 id，会话需要一个稳定的员工句柄"),
    ("name", "新增", "persona.name 是模板名；员工需要自己的显示名"),
    ("persona", "归并", "SessionRecord.agent / persona registry id"),
    ("role", "归并", "persona tagline（可覆盖）"),
    ("domain", "新增（B16）", "员工卡六字段里的「领域」（R22 §11.2）——此前只在 persona "
                              "manifest 的散文里，项目层匹配不到它"),
    ("tags", "新增（B16）", "能力标签（R22 §11.2 能力边界）；只参与项目层匹配的**排序**，"
                            "不单独放行"),
    ("criteria", "新增（B16）", "判据「怎么算做得好」（R22 §11.2）；常驻员工被聘用时，"
                                "它随分身一起进入项目"),
    ("icon", "归并", "persona icon（可覆盖）"),
    ("workspace", "归并", "SessionRecord.workspace、roots[0]"),
    ("extra_roots", "归并", "SessionRecord.extra_roots（同一 dict 形状）"),
    ("model", "新增语义（钉住）", "会话级 SessionRecord.model + prefs.json.default_model；"
                                    "persona.recommended_models 仍只推荐"),
    ("model_fallback", "新增", "钉死模型不可用时的处置（strict | global_default）"),
    ("vision_model", "归并", "config.vision_model"),
    ("permission_mode", "归并", "Mode 五态 / persona.default_permission_mode / config.mode"),
    ("tools", "归并", "persona.tools（catalog 展开的能力 id；只能收窄）"),
    ("channels", "归并（部分）", "persona messaging/connectors 布尔 + 收件箱绑定 InboxBinding"),
    ("memory_namespace", "新增（归属位）", "记忆 scope 只有 global/workspace/session，无员工维度"),
    ("skills", "归并", "persona.skills / SkillStore"),
    ("routines", "新增（归属位）", "ScheduledTask 原本没有归属者"),
    ("work_hours", "新增", "今天没有在岗时段/暂停概念"),
    ("budget", "新增（在计量上）", "usage ledger 有逐轮计量，无按员工的上限与归属"),
    ("owner", "新增", "没有所有者字段"),
    ("enabled", "新增", "没有生命周期状态"),
    ("archived", "新增", "没有归档/软删除"),
)


class EmployeeError(ValueError):
    """An employee definition is invalid, unknown, or conflicts with existing state.

    ``problems`` carries every individual problem so the CLI/API can print one human-readable
    line per issue instead of a single opaque exception string.
    """

    def __init__(self, message: str, problems: Optional[list[str]] = None) -> None:
        self.problems = list(problems or ([message] if message else []))
        super().__init__(message)


@dataclass
class WorkWindow:
    """One "on duty" window, e.g. Mon-Fri 09:00-18:00 local time."""

    days: list[str] = field(default_factory=lambda: ["mon", "tue", "wed", "thu", "fri"])
    start: str = "09:00"
    end: str = "18:00"

    def to_dict(self) -> dict[str, Any]:
        return {"days": list(self.days), "start": self.start, "end": self.end}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "WorkWindow":
        return cls(
            days=[str(d).strip().lower() for d in raw.get("days") or []],
            start=str(raw.get("start", "09:00")),
            end=str(raw.get("end", "18:00")),
        )

    def text(self) -> str:
        return f"{'-'.join(self.days) or 'no days'} {self.start}-{self.end}"


@dataclass
class WorkHours:
    """When the employee is on duty. Stage 1 records the policy; nothing enforces it yet
    (the scheduler/daemon remains the only trigger path — see the evidence doc's 未验范围)."""

    enabled: bool = False
    timezone: str = "local"
    paused: bool = False
    windows: list[WorkWindow] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "timezone": self.timezone,
            "paused": self.paused,
            "windows": [w.to_dict() for w in self.windows],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "WorkHours":
        raw = raw or {}
        return cls(
            enabled=bool(raw.get("enabled", False)),
            timezone=str(raw.get("timezone", "local") or "local"),
            paused=bool(raw.get("paused", False)),
            windows=[WorkWindow.from_dict(w) for w in raw.get("windows") or []],
        )

    def text(self) -> str:
        if not self.enabled:
            return "off (no on-duty window declared)"
        state = "paused" if self.paused else "on duty"
        windows = ", ".join(w.text() for w in self.windows) or "no window"
        return f"{state} · {windows} · {self.timezone}"


@dataclass
class Budget:
    """Per-employee budget *visibility* on top of the phase-0 usage ledger.

    ``on_exceed`` is deliberately a one-value enum: a ceiling may warn (and be shown), it may
    never gate a turn. The phase-0 ledger keeps counting regardless — the employee object does
    not add a second enforcement point.
    """

    max_tokens: Optional[int] = None
    max_calls: Optional[int] = None
    window: str = "day"
    on_exceed: str = "warn"

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_tokens": self.max_tokens,
            "max_calls": self.max_calls,
            "window": self.window,
            "on_exceed": self.on_exceed,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "Budget":
        raw = raw or {}
        def _int_or_none(value: Any) -> Optional[int]:
            if value is None or value == "":
                return None
            try:
                return int(value)
            except (TypeError, ValueError):
                return None
        return cls(
            max_tokens=_int_or_none(raw.get("max_tokens")),
            max_calls=_int_or_none(raw.get("max_calls")),
            window=str(raw.get("window", "day") or "day"),
            on_exceed=str(raw.get("on_exceed", "warn") or "warn"),
        )

    def text(self) -> str:
        parts = []
        if self.max_tokens is not None:
            parts.append(f"{self.max_tokens} tokens")
        if self.max_calls is not None:
            parts.append(f"{self.max_calls} calls")
        if not parts:
            return "unlimited (metering only)"
        return f"{' / '.join(parts)} per {self.window} · on exceed: {self.on_exceed}"


@dataclass
class ChannelBinding:
    """Where this employee is reachable. The same item/approval semantics as every other
    transport: a binding names an inbox + a channel target, it never grants a new permission."""

    channel: str = "in-app"
    target: str = ""
    inbox: str = "default"

    def to_dict(self) -> dict[str, Any]:
        return {"channel": self.channel, "target": self.target, "inbox": self.inbox}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ChannelBinding":
        return cls(
            channel=str(raw.get("channel", "in-app") or "in-app").strip().lower(),
            target=str(raw.get("target", "") or "").strip(),
            inbox=str(raw.get("inbox", "default") or "default").strip() or "default",
        )

    def text(self) -> str:
        return f"{self.channel}:{self.target}" if self.target else self.channel


def _now() -> float:
    return time.time()


@dataclass
class Employee:
    """A named execution identity. ``source`` is ``"explicit"`` for persisted employees and
    ``"derived"`` for the implicit default employee built from a persona id (legacy data)."""

    id: str
    name: str
    persona: str = "cowork"
    role: str = ""
    #: 领域（员工卡六字段之一）。项目层"优先雇佣同类常驻员工"的**硬闸门之一**：
    #: 域不相等就不命中（R22 §11.4 规则 4「按域隔离」）。空 = 不参与匹配（默认关）。
    domain: str = ""
    #: 能力标签。过闸之后只影响**排序**，不单独放行（B16）。
    tags: list[str] = field(default_factory=list)
    #: 判据「怎么算做得好」——常驻员工被聘为分身时随 Charter 进入项目。
    criteria: list[str] = field(default_factory=list)
    icon: str = ""
    workspace: str = ""
    extra_roots: list[dict[str, Any]] = field(default_factory=list)
    model: str = ""
    model_fallback: str = "strict"
    vision_model: str = ""
    permission_mode: str = ""
    tools: list[str] = field(default_factory=list)
    channels: list[ChannelBinding] = field(default_factory=list)
    memory_namespace: str = ""
    skills: list[str] = field(default_factory=list)
    routines: list[str] = field(default_factory=list)
    work_hours: WorkHours = field(default_factory=WorkHours)
    budget: Budget = field(default_factory=Budget)
    owner: str = ""
    enabled: bool = True
    archived: bool = False
    created_at: float = field(default_factory=_now)
    updated_at: float = field(default_factory=_now)
    source: str = "explicit"

    def __post_init__(self) -> None:
        """Normalize nested/raw payload shapes so validation can assume real objects."""
        self.channels = [
            c if isinstance(c, ChannelBinding) else ChannelBinding.from_dict(c)
            for c in (self.channels or [])
            if isinstance(c, (ChannelBinding, dict))
        ]
        if not isinstance(self.work_hours, WorkHours):
            self.work_hours = WorkHours.from_dict(
                self.work_hours if isinstance(self.work_hours, dict) else None
            )
        if not isinstance(self.budget, Budget):
            self.budget = Budget.from_dict(
                self.budget if isinstance(self.budget, dict) else None
            )
        for name in ("tools", "skills", "routines", "extra_roots", "tags", "criteria"):
            value = getattr(self, name)
            if value is None:
                setattr(self, name, [])
            elif not isinstance(value, list):
                setattr(self, name, list(value))

    # -- serialization ----------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "persona": self.persona,
            "role": self.role,
            "domain": self.domain,
            "tags": list(self.tags),
            "criteria": list(self.criteria),
            "icon": self.icon,
            "workspace": self.workspace,
            "extra_roots": [dict(r) for r in self.extra_roots],
            "model": self.model,
            "model_fallback": self.model_fallback,
            "vision_model": self.vision_model,
            "permission_mode": self.permission_mode,
            "tools": list(self.tools),
            "channels": [c.to_dict() for c in self.channels],
            "memory_namespace": self.memory_namespace,
            "skills": list(self.skills),
            "routines": list(self.routines),
            "work_hours": self.work_hours.to_dict(),
            "budget": self.budget.to_dict(),
            "owner": self.owner,
            "enabled": self.enabled,
            "archived": self.archived,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Employee":
        """Tolerant read: unknown keys are ignored, missing keys take the dataclass default
        (this is the "old data has no employee field" rule — it can never crash a load)."""
        data = dict(raw or {})
        kwargs: dict[str, Any] = {}
        names = {f.name for f in dataclass_fields(cls)}
        for key in names:
            if key in ("channels", "work_hours", "budget", "source"):
                continue
            if key in data:
                kwargs[key] = data[key]
        kwargs.setdefault("id", "")
        kwargs.setdefault("name", "")
        emp = cls(**kwargs)
        emp.channels = [
            ChannelBinding.from_dict(c)
            for c in data.get("channels") or []
            if isinstance(c, dict)
        ]
        raw_hours = data.get("work_hours")
        emp.work_hours = WorkHours.from_dict(raw_hours if isinstance(raw_hours, dict) else None)
        raw_budget = data.get("budget")
        emp.budget = Budget.from_dict(raw_budget if isinstance(raw_budget, dict) else None)
        emp.source = "explicit"
        return emp

    @classmethod
    def derived(cls, persona_id: str, *, name: str = "", workspace: str = "",
                model: str = "", mode: str = "") -> "Employee":
        """The implicit default employee for legacy data: id == persona id.

        Because the id equals the persona id, existing attribution (usage rows keyed by
        ``agent``, persona-default inbox routing, sessions with no employee field) already
        lines up with it — no migration has to rewrite anything for old installs to be read.
        """
        return cls(
            id=persona_id,
            name=name or persona_id,
            persona=persona_id,
            workspace=workspace,
            model=model,
            permission_mode=mode,
            source="derived",
        )

    # -- conveniences -----------------------------------------------------------
    @property
    def memory_scope(self) -> str:
        """The memory namespace this employee owns; a stable convention when unset."""
        return self.memory_namespace or f"employee:{self.id}"

    def is_explicit(self) -> bool:
        return self.source == "explicit"


def known_tool_ids() -> set[str]:
    from ..catalog import CATALOG

    return set(CATALOG)


def provider_prefix(model: str) -> Optional[str]:
    """The provider prefix of ``prefix:model`` when the prefix is a known provider."""
    from ..providers.registry import get_descriptor

    if ":" not in (model or ""):
        return None
    prefix = model.split(":", 1)[0]
    return prefix if get_descriptor(prefix) is not None else None


def validate_intrinsic(emp: Employee) -> list[str]:
    """Field-level validation that needs no registry/state. Returns human-readable problems."""
    problems: list[str] = []

    if not EMPLOYEE_ID_RE.match(emp.id or ""):
        problems.append(
            f"id {emp.id!r} is invalid: lowercase letters, digits, '-' or '_' only, "
            "starting with a letter/digit, max 64 chars (it becomes a registry key and can "
            "be passed as a session's agent)"
        )
    if not (emp.name or "").strip():
        problems.append("name is required (the employee's display name)")
    elif len(emp.name.strip()) > 80:
        problems.append("name is too long (max 80 characters)")

    if not emp.persona:
        problems.append("persona is required (the template this employee is born from)")

    if emp.model:
        if ":" in emp.model and provider_prefix(emp.model) is None:
            from ..providers.registry import provider_descriptors

            known = sorted(d.name for d in provider_descriptors())
            problems.append(
                f"model {emp.model!r} names an unknown provider prefix "
                f"{emp.model.split(':', 1)[0]!r}; known providers: {known} "
                "(a bare model id routes to openai)"
            )
    if emp.model_fallback not in VALID_MODEL_FALLBACK:
        problems.append(
            f"model_fallback must be one of {list(VALID_MODEL_FALLBACK)}, got "
            f"{emp.model_fallback!r}"
        )
    for label, value in (("enabled", emp.enabled), ("archived", emp.archived),
                         ("work_hours.enabled", emp.work_hours.enabled)):
        if not isinstance(value, bool):
            problems.append(f"{label} must be true or false, got {value!r}")
    if emp.vision_model and ":" in emp.vision_model and provider_prefix(emp.vision_model) is None:
        problems.append(f"vision_model {emp.vision_model!r} names an unknown provider prefix")

    if emp.permission_mode:
        from ..permissions import Mode

        if emp.permission_mode not in {m.value for m in Mode}:
            problems.append(
                f"permission_mode {emp.permission_mode!r} is not one of "
                f"{sorted(m.value for m in Mode)}"
            )

    if emp.workspace:
        path = Path(emp.workspace).expanduser()
        if not path.is_absolute():
            problems.append(
                f"workspace {emp.workspace!r} must be an absolute path "
                "(it is bound as the session's primary root)"
            )

    for index, root in enumerate(emp.extra_roots):
        if not isinstance(root, dict):
            problems.append(f"extra_roots[{index}] must be a mapping with a 'path'")
            continue
        raw_path = str(root.get("path", "") or "")
        if not raw_path:
            problems.append(f"extra_roots[{index}] has no 'path'")
        elif not Path(raw_path).expanduser().is_absolute():
            problems.append(f"extra_roots[{index}].path {raw_path!r} must be absolute")
        if "writable" in root and not isinstance(root["writable"], bool):
            problems.append(f"extra_roots[{index}].writable must be true or false")

    if emp.tools:
        known = known_tool_ids()
        unknown = sorted({t for t in emp.tools if t not in known})
        if unknown:
            problems.append(
                f"tools reference unknown capabilities {unknown}; known: {sorted(known)}"
            )

    for binding in emp.channels:
        if binding.channel not in VALID_CHANNELS:
            problems.append(
                f"channel {binding.channel!r} is not one of {list(VALID_CHANNELS)}"
            )
        elif binding.channel != "in-app" and not binding.target:
            problems.append(
                f"channel {binding.channel!r} needs a target "
                "(e.g. a Slack channel id or a Telegram chat id)"
            )

    if emp.memory_namespace and not _NAMESPACE_RE.match(emp.memory_namespace):
        problems.append(
            f"memory_namespace {emp.memory_namespace!r} must start alphanumeric and use "
            "letters, digits, ':', '_', '.', '-', '/' (max 128 chars)"
        )

    for skill in emp.skills:
        if not str(skill).strip():
            problems.append("skills must be non-empty names")

    for label, values in (("tags", emp.tags), ("criteria", emp.criteria)):
        if any(not str(value).strip() for value in values):
            problems.append(f"{label} must be non-empty strings")

    for routine in emp.routines:
        if not _TASK_ID_RE.match(str(routine)):
            problems.append(f"routine id {routine!r} is not a plausible automation id")

    for index, window in enumerate(emp.work_hours.windows):
        bad_days = [d for d in window.days if d not in _DAYS]
        if bad_days:
            problems.append(
                f"work_hours.windows[{index}].days has unknown days {bad_days} "
                f"(use {list(_DAYS)})"
            )
        for label, value in (("start", window.start), ("end", window.end)):
            if not _TIME_RE.match(value or ""):
                problems.append(
                    f"work_hours.windows[{index}].{label} {value!r} must be HH:MM (24h)"
                )
        if _TIME_RE.match(window.start or "") and _TIME_RE.match(window.end or ""):
            if window.start >= window.end:
                problems.append(
                    f"work_hours.windows[{index}] must start before it ends "
                    f"({window.start}-{window.end})"
                )
    if emp.work_hours.timezone and emp.work_hours.timezone.lower() != "local":
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(emp.work_hours.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            problems.append(
                f"work_hours.timezone {emp.work_hours.timezone!r} is unknown "
                "(use 'local' or an IANA zone like 'Asia/Shanghai')"
            )

    budget = emp.budget
    for label, value in (("max_tokens", budget.max_tokens), ("max_calls", budget.max_calls)):
        if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value <= 0):
            problems.append(f"budget.{label} must be a positive integer or omitted")
    if budget.window not in VALID_BUDGET_WINDOWS:
        problems.append(
            f"budget.window must be one of {list(VALID_BUDGET_WINDOWS)}, got {budget.window!r}"
        )
    if budget.on_exceed not in VALID_BUDGET_ACTIONS:
        problems.append(
            f"budget.on_exceed must be one of {list(VALID_BUDGET_ACTIONS)} — a budget may "
            "warn and be visible, never gate a turn (plan §1 invariant #4)"
        )

    return problems


@dataclass
class ModelResolution:
    """The outcome of resolving an employee's model. ``source`` is one of:

    * ``pinned`` — the employee's pinned model is used (provider configured);
    * ``pinned_fallback_global_default`` — the pin's provider is not configured and the
      employee opted into ``model_fallback="global_default"``;
    * ``global_default`` — no pin; the global default model (``prefs.json``) is used;
    * ``connected_default`` — no pin and no global default; the first configured provider's
      recommended model is used;
    * ``none`` — nothing is configured; the caller must show connect guidance.
    """

    model: str
    source: str
    ok: bool = True
    pinned: str = ""
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "source": self.source,
            "ok": self.ok,
            "pinned": self.pinned,
            "problems": list(self.problems),
            "warnings": list(self.warnings),
        }


def resolve_model(
    employee: Employee,
    *,
    global_default: str = "",
    connected_default: str = "",
    provider_available: Optional[Callable[[str], bool]] = None,
) -> ModelResolution:
    """Resolve which model an employee's session should use. Order (first hit wins):

    1. ``employee.model`` (pinned) whose provider is configured → ``pinned``;
    2. pinned but the provider is not configured:
       - ``model_fallback="strict"`` → **fail closed** (``ok=False``, ``model=""``) — never a
         silent substitution with a different model;
       - ``model_fallback="global_default"`` → fall through to step 3, flagged
         ``pinned_fallback_global_default``;
    3. ``global_default`` when non-empty → ``global_default``;
    4. ``connected_default`` → ``connected_default``;
    5. otherwise → ``ok=False`` with a "connect a provider" message.

    The persona's ``recommended_models`` is **never** consulted here: it stays a hint (it is
    surfaced separately by the resolved view). ``provider_available`` is injected so this
    function stays pure and testable; without it the pin is taken at face value.
    A ``global_default`` reached through the fallback is used verbatim without a second
    availability check — it is the user's own configured default, which the existing session
    path already trusts.
    """
    pin = (employee.model or "").strip()
    if pin:
        available = bool(provider_available(pin)) if provider_available else True
        if available:
            return ModelResolution(model=pin, source="pinned", pinned=pin)
        problem = (
            f"pinned model {pin!r} is not usable: provider "
            f"{provider_prefix(pin) or 'openai'!r} has no credentials configured"
        )
        if employee.model_fallback == "global_default":
            fallback = _fallback_model(global_default, connected_default)
            if fallback.model:
                return ModelResolution(
                    model=fallback.model,
                    source="pinned_fallback_global_default",
                    pinned=pin,
                    warnings=[problem + "; fell back per model_fallback=global_default"],
                )
            return ModelResolution(
                model="",
                source="none",
                ok=False,
                pinned=pin,
                problems=[problem, "no global default or connected provider to fall back to"],
            )
        return ModelResolution(
            model="", source="pinned_unresolved", ok=False, pinned=pin, problems=[problem]
        )

    fallback = _fallback_model(global_default, connected_default)
    if fallback.model:
        return fallback
    return ModelResolution(
        model="",
        source="none",
        ok=False,
        problems=[
            "no model configured: this employee has no pinned model, no default model is "
            "set, and no provider is connected — connect a provider first"
        ],
    )


def _fallback_model(global_default: str, connected_default: str) -> ModelResolution:
    if global_default:
        return ModelResolution(model=global_default, source="global_default")
    if connected_default:
        return ModelResolution(model=connected_default, source="connected_default")
    return ModelResolution(model="", source="none")


def resolved_view(
    employee: Employee,
    *,
    persona: Any = None,
    global_default: str = "",
    connected_default: str = "",
    provider_available: Optional[Callable[[str], bool]] = None,
    routines: Optional[Iterable[str]] = None,
) -> dict[str, Any]:
    """The effective view of an employee: every field plus what it actually resolves to and
    where each value came from. This is what ``show --resolved`` prints; it is read-only and
    is the only place the persona's advisory values are surfaced (never applied)."""
    model = resolve_model(
        employee,
        global_default=global_default,
        connected_default=connected_default,
        provider_available=provider_available,
    )
    persona_tools = list(getattr(persona, "tools", []) or [])
    persona_skills = []
    recommended_models: list[str] = []
    persona_mode = ""
    if persona is not None:
        manifest = getattr(persona, "manifest", None)
        recommended_models = list(getattr(manifest, "recommended_models", []) or [])
        persona_skills = list(getattr(manifest, "skills", []) or [])
        persona_mode = str(getattr(manifest, "default_permission_mode", "") or "")

    mode = employee.permission_mode or persona_mode or "interactive"
    mode_source = (
        "employee" if employee.permission_mode else ("persona" if persona_mode else "default")
    )
    tools = list(employee.tools) if employee.tools else persona_tools
    tools_source = "employee(narrowed)" if employee.tools else (
        "persona" if persona_tools else "none"
    )
    skills = list(employee.skills) if employee.skills else persona_skills
    skills_source = "employee" if employee.skills else (
        "persona" if persona_skills else "none"
    )
    return {
        "id": employee.id,
        "name": employee.name,
        "persona": employee.persona,
        "role": employee.role or str(getattr(persona, "tagline", "") or ""),
        "domain": employee.domain,
        "tags": list(employee.tags),
        "criteria": list(employee.criteria),
        "icon": employee.icon or str(getattr(persona, "icon", "") or ""),
        "source": employee.source,
        "enabled": employee.enabled,
        "archived": employee.archived,
        "workspace": employee.workspace,
        "extra_roots": [dict(r) for r in employee.extra_roots],
        "model": {**model.to_dict(), "fallback_policy": employee.model_fallback},
        "recommended_models": recommended_models,
        "mode": {"value": mode, "source": mode_source},
        "tools": {"value": tools, "source": tools_source},
        "channels": [c.to_dict() for c in employee.channels],
        "memory_namespace": employee.memory_scope,
        "skills": {"value": skills, "source": skills_source},
        "routines": list(routines if routines is not None else employee.routines),
        "work_hours": employee.work_hours.to_dict(),
        "budget": employee.budget.to_dict(),
        "owner": employee.owner,
    }

"""Automation data model — a scheduled task is its own persistent entity (see
docs/AUTOMATION-SCHEDULING.md). Each fire is a fresh Run of the task's instructions, recorded
in the task's own thread + working folder.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

_DOW = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _now() -> float:
    return time.time()


# -- routine run vocabulary (阶段 1 ③) -----------------------------------------
# A run's trigger. `schedule`/`catchup` are the unattended clock paths (catchup = the
# run-once-catch-up pass at startup), `event` is an inbound event, `manual` is the live
# GUI-driven run a human is watching, `test` is the headless "试跑" — a REAL run with real
# side effects, recorded and marked as such in history (it never pretends to be a preview).
VALID_TRIGGERS = ("schedule", "catchup", "event", "manual", "test")
# Terminal run statuses. `blocked` is new (阶段 1 ③): a routine whose consecutive-failure
# stop-loss tripped no longer runs itself — it records a `blocked` run and waits for a human
# confirmation. `running` is the only non-terminal one.
TERMINAL_RUN_STATUSES = ("ok", "error", "skipped", "blocked")
# Event sources a routine may subscribe to. `inbox` = inbound channel/DM traffic that already
# passes the connector allow-list (the only real inbound seam that exists today).
VALID_EVENT_SOURCES = ("inbox",)

# Stop-loss (upgrade plan §11): after this many consecutive unattended failures the routine
# stops running itself and asks a human to confirm before it runs again.
DEGRADE_AFTER_CONSECUTIVE_FAILURES = 2
DEGRADED_REASON_TEMPLATE = (
    "连续 {n} 次无人值守运行失败（最近一次：{kind}），已停止自动运行，"
    "等待人工确认后恢复 —— 升级方案 §11 止损线"
)


@dataclass
class EventTrigger:
    """One inbound-event subscription on a routine: "run me when <source>:<key> arrives".

    ``key`` is the specific event kind, or ``"*"`` for any event from that source.
    """

    source: str  # "inbox"
    key: str = "*"
    enabled: bool = True

    def matches(self, source: str, key: str) -> bool:
        if not self.enabled:
            return False
        if (self.source or "").strip().lower() != (source or "").strip().lower():
            return False
        return self.key in ("", "*") or self.key == key

    def text(self) -> str:
        return f"{self.source}:{self.key or '*'}"

    def to_dict(self) -> dict:
        return {"source": self.source, "key": self.key, "enabled": self.enabled}

    @classmethod
    def from_dict(cls, raw: dict) -> "EventTrigger":
        return cls(
            source=str(raw.get("source", "") or ""),
            key=str(raw.get("key", "*") or "*"),
            enabled=bool(raw.get("enabled", True)),
        )


def routine_dedupe_key(
    task: "ScheduledTask",
    *,
    trigger: str,
    planned_for: Optional[float] = None,
    event_id: str = "",
    run_id: str = "",
    now: Optional[float] = None,
) -> str:
    """The stable identity of ONE routine run — the idempotency key.

    * ``schedule``/``catchup`` → the *planned instant* (``planned_for``, i.e. the task's
      ``next_run`` that came due). Two ticks, a catch-up after a crash and a restart all
      resolve to the same key, so that instant can execute and deliver exactly once.
      An instant that has **not come due yet** is not a clock fire — nobody's scheduled run
      is being answered — so it gets a per-run key instead (an ad-hoc "run this now" must not
      be silently swallowed by, or mistaken for, the clock path).
    * ``event`` → the event's own id (a channel message id, or a digest the producer
      supplies). A re-delivered event maps to the same key.
    * ``manual``/``test`` → the run itself; a human asked for this run, so it never
      collides with anything else.
    """
    if trigger in ("schedule", "catchup"):
        instant = planned_for if planned_for is not None else task.next_run
        clock = time.time() if now is None else now
        if instant is not None and float(instant) <= clock + 0.5:
            return f"{task.id}@{int(instant)}"
        return f"{task.id}!{trigger}:{run_id or uuid.uuid4().hex[:12]}"
    if trigger == "event":
        return f"{task.id}#event:{event_id or 'unknown'}"
    return f"{task.id}!{trigger}:{run_id or uuid.uuid4().hex[:12]}"


def task_matches_event(task: "ScheduledTask", source: str, key: str) -> bool:
    """Does this routine subscribe to (source, key)? Disabled routines never do."""
    if not task.enabled:
        return False
    return any(
        t.matches(source, key) for t in getattr(task, "event_triggers", []) or []
    )


# -- failure classification (阶段 1 ③) ------------------------------------------
# "失败必须可见且可解释" (plan §11): the raw error string stays as the detail, and this maps
# it to a small vocabulary with a human label, so a failure row says *what kind* of thing
# went wrong and what the human can do about it — not just a stack-trace fragment.
FAILURE_KINDS = (
    "network",       # couldn't reach a provider/channel/host
    "auth",          # credential rejected / missing
    "model_missing",     # the provider answered, but that model/route is not there
    "model_no_access",   # the account may not use that model
    "provider_unavailable",  # provider 5xx, or no provider/model configured at all
    "rate_limit",    # provider throttled us
    "timeout",       # something took too long
    "approval",      # parked waiting for a human decision that never came
    "isolation",     # the isolated backend refused (phase 0 hard floor)
    "refused",       # a permission/risk refusal, or the engine intentionally declined
    "crashed",       # the process died mid-run (reaped at startup)
    "provider",      # the model provider itself errored
    "unknown",
)
FAILURE_LABELS = {
    "network": "网络/连接失败",
    "auth": "凭据被拒绝或缺失",
    "model_missing": "模型不存在或未就绪",
    "model_no_access": "账号无权使用该模型",
    "provider_unavailable": "模型或供应商不可达",
    "rate_limit": "被上游限流",
    "timeout": "超时",
    "approval": "等待人工审批未完成",
    "isolation": "隔离后端拒绝了执行",
    "refused": "被权限/风险策略拒绝",
    "crashed": "进程中断",
    "provider": "模型服务出错",
    "unknown": "未归类的失败",
}
FAILURE_ADVICE = {
    "network": "检查网络/代理，或该渠道是否仍连着；若模型跑在本机，确认本地模型服务已启动"
               "（如 ollama serve）；恢复后本 routine 会按下一个计划点继续。",
    "auth": "检查对应 provider/渠道的凭据是否已配置且仍然有效（缺失、过期、被撤销都会落到这里）。",
    "model_missing": "确认模型名有效且已就绪：本地模型要先拉取/加载（例如 ollama pull <模型>），"
                     "并确认 provider 的基础地址指向正确的服务。",
    "model_no_access": "换一个该账号可用的模型，或在 provider 控制台确认这个模型的可用性与套餐。",
    "provider_unavailable": "确认所请求的模型服务可用且已配置：本地服务要处于运行状态、地址与端口"
                            "可达，云端 provider 要已在设置里连上并有可用模型；持续 5xx 多为对方"
                            "暂时故障，稍后或降低频率再试。",
    "rate_limit": "等配额恢复，或减少计划频率。",
    "timeout": "缩小任务范围或放宽超时；连续超时同样会触发止损线。",
    "approval": "到收件箱回答那条待批事项；routine 停在了审批上。",
    "isolation": "确认容器/隔离后端可用（阶段 0 硬底线：隔离不可用即拒绝执行）。",
    "refused": "检查这条 routine 的指令是否触碰了权限/风险策略。",
    "crashed": "进程在运行中退出（已由重启回收）；确认常驻服务与单拥有者状态。",
    "provider": "查看 provider 状态/模型名是否有效。",
    "unknown": "打开该次运行的会话记录查看完整报错。",
}

# Provider-side markers. Matching is on the lowercased error text (that is all `TaskRun.error`
# carries today), so every marker is a phrase a real client actually emits.
#
# `_MODEL_ENDPOINT_HINTS` answers one question only: did this call go to a *model* endpoint?
# A 404 from a model endpoint means the model/route is not served there (an ollama without the
# model pulled answers exactly that way); an identical 404 from a routine's web fetch does not
# mean anything about a model and must keep falling through to the generic buckets.
_MODEL_ENDPOINT_HINTS = (
    "/api/chat",
    "/api/generate",
    "/chat/completions",
    "/v1/messages",
    "/v1/responses",
    "11434",  # ollama's default port
    "ollama",
    "openai",
    "anthropic",
    "generativelanguage",
    "gemini",
    "bedrock",
    "deepseek",
    "mistral",
    "groq",
    "qwen",
    "vllm",
    "lmstudio",
    "lm studio",
)
_MODEL_NOT_FOUND = (
    "model not found",
    "model_not_found",
    "no such model",
    "unknown model",
    "model does not exist",
    "model doesn't exist",
    "model is not available",
    "try pulling it first",
    "not been pulled",
    "模型不存在",
    "模型未安装",
    "模型未拉取",
)
_MODEL_NO_ACCESS = (
    "does not have access to model",
    "doesn't have access to model",
    "does not have access to ",
    "doesn't have access to ",
    "do not have access to ",
    "does not exist or you do not have access",
    "permission_error",
    "无权使用该模型",
    "没有该模型的使用权",
)
_PROVIDER_SERVER_ERRORS = (
    "internal server error",
    "bad gateway",
    "service unavailable",
    "server error '5",
    'server error "5',
    "error 500",
    "error 502",
    "error 503",
    "error 504",
    "upstream error",
    "provider unavailable",
    "provider is unavailable",
)
_PROVIDER_UNCONFIGURED = (
    "no provider",
    "connect a provider",
    "provider not configured",
    "provider is not configured",
    "provider not connected",
    "provider is not connected",
    "no model configured",
    "model not configured",
    "no llm configured",
    "未配置 provider",
    "未连接 provider",
    "没有可用 provider",
)
_QUOTA_EXHAUSTED = (
    "insufficient_quota",
    "exceeded your current quota",
    "credit balance is too low",
    "billing hard limit",
)


def classify_failure(error: Optional[str]) -> str:
    """Bucket a raw error string into FAILURE_KINDS (best-effort, ordered specific→generic)."""
    text = (error or "").lower()
    if not text:
        return "unknown"
    if "interrupt" in text or "reaped" in text or "中断" in text:
        return "crashed"
    if "isolat" in text or "backend" in text or "container" in text or "隔离" in text:
        return "isolation"
    if "rate limit" in text or "429" in text or "too many requests" in text \
            or any(marker in text for marker in _QUOTA_EXHAUSTED):
        return "rate_limit"
    if "401" in text or "403" in text or "unauthor" in text or "invalid api key" in text \
            or "invalid_api_key" in text or "authentication" in text or "credential" in text \
            or "forbidden" in text or "api_key" in text or "api-key" in text \
            or "api key not" in text or "missing credential" in text:
        return "auth"
    if "timed out" in text or "timeout" in text:
        return "timeout"
    if "approval" in text or "waiting for" in text or "审批" in text:
        return "approval"
    # Model/provider side (阶段 1 ④): a failed model call explains itself better here than in
    # the transport/refusal buckets below. This is also the most common unattended failure —
    # a local model that was never started or never pulled — so it must not read 未归类.
    model_request = any(hint in text for hint in _MODEL_ENDPOINT_HINTS)
    # Access/entitlement is checked first so the vendor's raw body ("…does not exist or you
    # do not have access to it") and the engine's friendly translation of it ("Your account
    # doesn't have access to X") land on one and the same label.
    if any(marker in text for marker in _MODEL_NO_ACCESS):
        return "model_no_access"
    if any(marker in text for marker in _MODEL_NOT_FOUND):
        return "model_missing"
    if model_request and ("404" in text or "not found" in text or "not exist" in text):
        return "model_missing"
    if any(marker in text for marker in _PROVIDER_SERVER_ERRORS) \
            or any(marker in text for marker in _PROVIDER_UNCONFIGURED):
        return "provider_unavailable"
    # Connection problems are checked before the refusal bucket so that the very common
    # transport error "connection refused" is not mistaken for a policy refusal.
    if "connection" in text or "network" in text or "dns" in text or "unreachable" in text \
            or "connect" in text or "ssl" in text or "getaddrinfo" in text \
            or "nodename" in text or "name resolution" in text:
        return "network"
    if "denied" in text or "not allowed" in text or "permission" in text or "refus" in text \
            or "policy" in text:
        return "refused"
    if "provider" in text or "model" in text or "upstream" in text:
        return "provider"
    return "unknown"


def failure_label(kind: Optional[str]) -> str:
    return FAILURE_LABELS.get(kind or "unknown", FAILURE_LABELS["unknown"])


def failure_advice(kind: Optional[str]) -> str:
    return FAILURE_ADVICE.get(kind or "unknown", FAILURE_ADVICE["unknown"])


def apply_run_summary(task: "ScheduledTask", run: Optional[TaskRun]) -> bool:
    """Fold a finished run into its task record.

    Returns True when *this* run just tripped the consecutive-failure stop-loss, so the
    caller can tell a human (the routine now records `blocked` runs instead of running).

    A test run never touches the routine's own state: its schedule, `last_status` and
    failure streak must keep describing the unattended runs, not an on-demand experiment
    (that distinction is exactly what makes the test run honest — see `TaskRun.test_run`).
    """
    if run is None or run.test_run:
        return False
    task.run_count += 1
    task.last_run = run.started_at
    task.last_status = run.status
    if run.status == "error":
        kind = run.failure_kind or classify_failure(run.error)
        run.failure_kind = kind
        task.last_failure_kind = kind
        task.consecutive_failures += 1
        if (
            task.consecutive_failures >= DEGRADE_AFTER_CONSECUTIVE_FAILURES
            and not task.awaiting_confirmation
        ):
            task.awaiting_confirmation = True
            task.degraded_reason = DEGRADED_REASON_TEMPLATE.format(
                n=task.consecutive_failures, kind=failure_label(kind)
            )
            return True
    elif run.status == "ok":
        task.consecutive_failures = 0
        task.last_failure_kind = None
    return False


# -- standing scoped approvals (UX-DECISIONS §25) --------------------------------
# An `always_allowed_tools` entry is either a bare tool name (legacy, allows the tool
# against any argument) or "tool target" — one space, tool names never contain spaces —
# binding the allowance to one exact target (channel address, recipient, …). Rules live
# on the task record so revocation is per-automation and deletion takes them along.


def rule_entry(tool: str, target: Optional[str] = None) -> str:
    return f"{tool} {target}" if target else tool


def rule_parts(entry: str) -> tuple[str, Optional[str]]:
    tool, _, target = entry.strip().partition(" ")
    return tool, (target.strip() or None)


def grant_entries(permissions: Any) -> list[str]:
    """Validate a proposed `permissions` list (from the create-tool schema or the GUI
    create payload) down to the entries actually grantable. Only `access: "write"` items
    become grants; the tool must declare a target argument (which excludes exec/destructive
    tools by construction) and the target must be non-empty. Reads are disclosure-only —
    rendered on the consent card, never stored. Anything else is dropped, fail-closed.
    """
    from ..connectors.tool_defs import target_arg_for

    entries: list[str] = []
    for item in permissions or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("access", "")).lower() != "write":
            continue
        tool = str(item.get("tool", "")).strip()
        target = str(item.get("target", "")).strip()
        if not tool or not target or target_arg_for(tool) is None:
            continue
        entry = rule_entry(tool, target)
        if entry not in entries:
            entries.append(entry)
    return entries


def _human_time(hour: int, minute: int) -> str:
    ampm = "AM" if hour < 12 else "PM"
    h12 = hour % 12 or 12
    return f"{h12}:{minute:02d} {ampm}"


@dataclass
class Schedule:
    kind: str  # "cron" | "once"
    cron: Optional[str] = None
    fire_at: Optional[str] = None  # ISO datetime for one-time
    timezone: str = (
        "local"  # 'local' = the machine's clock (a local-first tool default)
    )

    def human(self) -> str:
        """Best-effort human label ('Every day at ~7:10 PM'); falls back to the raw cron."""
        if self.kind == "once":
            return f"Once at {self.fire_at}"
        parts = (self.cron or "").split()
        if len(parts) != 5:
            return self.cron or "?"
        minute, hour, dom, month, dow = parts
        try:
            t = _human_time(int(hour), int(minute))
        except ValueError:
            return self.cron  # non-trivial cron (ranges/steps) — show as-is
        if dom == "*" and dow == "*":
            return f"Every day at ~{t}"
        if dom == "*" and dow.isdigit():
            return f"Every {_DOW[int(dow) % 7]} at ~{t}"
        if dom.isdigit() and dow == "*":
            return f"Monthly on day {dom} at ~{t}"
        return self.cron

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "cron": self.cron,
            "fire_at": self.fire_at,
            "timezone": self.timezone,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Schedule":
        return cls(
            kind=d.get("kind", "cron"),
            cron=d.get("cron"),
            fire_at=d.get("fire_at"),
            timezone=d.get("timezone", "local"),
        )


@dataclass
class ScheduledTask:
    title: str
    instructions: str
    schedule: Schedule
    workspace: str
    origin_surface: str = "cowork"  # where it was launched from (a reference)
    origin_session_id: str = ""
    agent: str = "cowork"
    # 阶段 1 ② (upgrade plan §4.1): the employee that owns this routine. "" for every task
    # created before the roster existed — an unowned routine behaves exactly as before.
    employee: str = ""
    id: str = field(default_factory=lambda: "task-" + uuid.uuid4().hex[:10])
    task_session_id: str = ""  # the task's OWN thread (set to f"__task__{id}")
    model: Optional[str] = None
    notify_on_completion: bool = True
    notify_target: Optional[str] = None  # extra messaging target ("telegram:123")
    always_allowed_tools: list[str] = field(default_factory=list)
    always_allowed_commands: list[str] = field(default_factory=list)
    enabled: bool = True
    created_at: float = field(default_factory=_now)
    updated_at: float = field(default_factory=_now)
    next_run: Optional[float] = None  # epoch seconds; computed by the store
    last_run: Optional[float] = None
    last_status: Optional[str] = None
    run_count: int = 0
    max_runs: Optional[int] = None
    # Sidebar unread tracking (UX-023): runs started after this mark count as
    # "unseen"; opening the automation's detail advances it. 0.0 = never opened.
    seen_runs_at: float = 0.0
    # -- 阶段 1 ③ routine bookkeeping (all defaulted: rows written before this change
    #    load back unchanged, which is the `from_dict` contract) ------------------
    # Inbound event subscriptions: "run me when inbox:<key> arrives".
    event_triggers: list[EventTrigger] = field(default_factory=list)
    # Delivery (where a run's result goes). The in-app Inbox is the store of record; a
    # channel address is only added when it is actually wired (see routines/delivery.py).
    deliver_inbox: bool = True
    delivery_inbox: str = "default"
    # Failure state (plan §11): the last failure's kind, the current unattended failure
    # streak, and whether the stop-loss tripped (then the routine asks before running).
    last_failure_kind: Optional[str] = None
    consecutive_failures: int = 0
    awaiting_confirmation: bool = False
    degraded_reason: str = ""
    confirmed_at: Optional[float] = None

    def __post_init__(self) -> None:
        if not self.task_session_id:
            self.task_session_id = f"__task__{self.id}"
        self.event_triggers = [
            e if isinstance(e, EventTrigger) else EventTrigger.from_dict(e)
            for e in (self.event_triggers or [])
            if isinstance(e, (EventTrigger, dict))
        ]

    def to_dict(self) -> dict:
        d = self.__dict__.copy()
        d["schedule"] = self.schedule.to_dict()
        d["event_triggers"] = [e.to_dict() for e in self.event_triggers]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "ScheduledTask":
        d = dict(d)
        d["schedule"] = Schedule.from_dict(d.get("schedule") or {})
        return cls(**d)

    # -- standing rules (§25) --------------------------------------------------
    def standing_rules(self) -> dict[str, set[str]]:
        """Target-bound entries as {tool: {targets}} — the shape the permission engine
        matches against the declared target argument."""
        out: dict[str, set[str]] = {}
        for entry in self.always_allowed_tools:
            tool, target = rule_parts(entry)
            if tool and target:
                out.setdefault(tool, set()).add(target)
        return out

    def name_allowed_tools(self) -> set[str]:
        """Legacy name-only entries (no target binding) — back-compatible behavior."""
        return {
            tool
            for tool, target in map(rule_parts, self.always_allowed_tools)
            if tool and target is None
        }

    def add_rule(self, tool: str, target: str) -> bool:
        entry = rule_entry(tool, target)
        if not tool or not target or entry in self.always_allowed_tools:
            return False
        self.always_allowed_tools.append(entry)
        return True

    def revoke_rule(self, entry: str) -> bool:
        if entry in self.always_allowed_tools:
            self.always_allowed_tools.remove(entry)
            return True
        return False

    def public(self) -> dict[str, Any]:
        """Status shape for the API/UI (no instructions truncation; never any secret)."""
        return {
            "id": self.id,
            "title": self.title,
            "instructions": self.instructions,
            "schedule": self.schedule.human(),
            "schedule_raw": self.schedule.to_dict(),
            "workspace": self.workspace,
            "agent": self.agent,
            "employee": self.employee,
            "enabled": self.enabled,
            "next_run": self.next_run,
            "last_run": self.last_run,
            "last_status": self.last_status,
            "run_count": self.run_count,
            "notify_on_completion": self.notify_on_completion,
            # 阶段 1 ③: routine shape — what the run history/insight views need to explain
            # a routine without opening the DB.
            "triggers": self.trigger_kinds(),
            "event_triggers": [e.to_dict() for e in self.event_triggers],
            "deliver_inbox": self.deliver_inbox,
            "delivery_inbox": self.delivery_inbox,
            "last_failure_kind": self.last_failure_kind,
            "consecutive_failures": self.consecutive_failures,
            "awaiting_confirmation": self.awaiting_confirmation,
            "degraded_reason": self.degraded_reason,
            "confirmed_at": self.confirmed_at,
            # UX-023: lets the detail freeze the pre-open mark for its "new" pills.
            "seen_runs_at": self.seen_runs_at,
            # Structured for the task page's revoke list; `entry` is the revoke handle.
            "always_allowed": [
                {"entry": e, "tool": t, "target": tg}
                for e, (t, tg) in (
                    (e, rule_parts(e)) for e in sorted(set(self.always_allowed_tools))
                )
            ],
        }

    def trigger_kinds(self) -> list[str]:
        """How this routine can fire, as data: 'schedule' when it has a clock, 'event' when
        it has at least one enabled subscription."""
        kinds = ["schedule"] if self.schedule.kind in ("cron", "once") else []
        if any(e.enabled for e in self.event_triggers):
            kinds.append("event")
        return kinds


@dataclass
class TaskRun:
    task_id: str
    run_id: str = field(default_factory=lambda: "run-" + uuid.uuid4().hex[:10])
    started_at: float = field(default_factory=_now)
    finished_at: Optional[float] = None
    status: str = "running"  # running | ok | error | skipped | blocked
    result_text: Optional[str] = None
    artifacts: list[str] = field(default_factory=list)
    error: Optional[str] = None
    trigger: str = "schedule"  # schedule | catchup | event | manual | test
    session_id: str = ""  # the run's own conversation thread — persisted + continuable
    # -- 阶段 1 ③ (all defaulted, so pre-change rows load back unchanged) ---------
    # The idempotency key of this run (see `routine_dedupe_key`) — the one thing that makes
    # "same scheduled run never executes/delivers twice" checkable after a crash.
    dedupe_key: str = ""
    # The planned instant this run answers (epoch seconds) for clock triggers.
    planned_for: Optional[float] = None
    # Why it failed, classified (see routines/policy.classify_failure) — human-readable
    # `error` stays the detail; `failure_kind` is the machine-side bucket.
    failure_kind: Optional[str] = None
    # A headless "试跑": a REAL run with real side effects, flagged so history never reads
    # like a preview. It does not advance the schedule or count toward the stop-loss.
    test_run: bool = False
    # The inbound event that triggered it: {source, key, event_id, digest}.
    event: dict = field(default_factory=dict)
    # Delivery record — one entry per attempt, whether it landed or not:
    # {kind: inbox|channel|degradation, target, status: delivered|failed|unwired|skipped,
    #  detail, at, message_id?}
    delivery: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.session_id:
            self.session_id = f"__run__{self.run_id}"

    def to_dict(self) -> dict:
        return self.__dict__.copy()

    def duration(self) -> Optional[float]:
        """Seconds the run took, once it finished (None while still running)."""
        if self.finished_at is None:
            return None
        return max(0.0, round(self.finished_at - self.started_at, 3))

    def public(self) -> dict:
        """History shape for the API/CLI: the stored row plus the derived fields a reader
        would otherwise have to compute (duration, delivery outcome, failure kind)."""
        d = self.to_dict()
        d["duration"] = self.duration()
        d["delivered"] = [x for x in self.delivery if x.get("status") == "delivered"]
        d["undelivered"] = [x for x in self.delivery if x.get("status") != "delivered"]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "TaskRun":
        return cls(**d)

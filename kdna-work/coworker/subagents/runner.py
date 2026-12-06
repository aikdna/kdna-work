"""C2 — subagent execution: generalized child engine + parallel gather.

Wave 10 §3.1 implementation base: generalizes ``tools/subagent.py``'s explore
mode — a child TurnEngine with its own context, restricted permissions, and a
report-only return path. ``explore`` itself stays untouched in this increment
(it becomes a registered special case in W10.2).

Security shape (red lines, §7):

* the child gets its OWN PermissionEngine — mode derived from the package's
  tool grant (default ``plan``: writes hard-blocked; ``auto`` only with an
  explicit grant, which is the revocable task_rules surface);
* the child registry never contains ``spawn_subagent`` or ``explore`` —
  no recursion;
* judgment-compliance capsules are resolved through the full load contract
  BEFORE the engine is built; any authorization gate (needs_password etc.)
  fails the whole spawn closed.

Parallelism: ``spawn_many`` = ``asyncio.gather`` over child runs (§3.1);
independent ``spawn_subagent`` tool calls in one assistant turn also ride the
parent engine's existing low-risk parallel execution.

**并发硬上限（第 71 回合）**：上面这两条派生路径合起来**同时**跑的子引擎数 ≤
``DEFAULT_SUBAGENT_MAX_CONCURRENCY``（默认 6，可配），超出的**排队**——见 :class:`SubagentConcurrencyGate`。
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Any, Optional

from coworker.tools import schema as ai

from .. import usage as usage_meter
from ..engine import TurnEngine
from ..events import EventType
from ..hooks import registry as _hook_registry
from ..permissions import ActionApprovalStore, Mode, PermissionEngine
from ..secrets import state_dir
from ..skills import SkillLoader
from ..satellites.retirement import (
    is_retired_subagent, reject_retired_subagent, retired_entry,
    retired_result, refuse_retired,
)
from ..tools import ToolRegistry
from ..tools.files import file_tools
from ..tools.git import git_tools
from ..tools.search import search_tools
from ..tools.executor_policy import (
    IsolationUnavailable,
    build_policy_executor,
    policy_from_env,
    select_backend,
)
from ..tools.shell import shell_tools
from .compliance import (
    check_compliance,
    render_compliance_blocks,
    resolve_compliance_assets,
)

# ══ **subagent 并发硬上限**（2026-09-27 第 71 回合）════════════════════════════════
#
# 改前（V2 只读读码 ＋ 本件自测）：``spawn_many`` 是**全量 ``asyncio.gather``**、工具 schema 里
# ``packages`` 只有 ``{"type": "array", "items": {}}``（**没有 ``maxItems``**）、预算只有
# **每个子代理各自**的 ``max_tool_calls`` ⇒ **一次派生几十个 ＝ 同时跑几十个子引擎**
# （内存/CPU/API 突发的那个界**不存在**）。
#
# 本件给它一条**机器能拦**的上限：**同时在跑的子引擎 ≤ 上限**，**超出的排队**（不拒绝、不裁剪、不丢活）。
# **默认 6 ＝ "先定值"**（不是测出来的最优）：2–3 个正当子代理必须**照跑并保持并发**（负向 B），
# 而"一次派生几十个"必须被拦（负向 A）。要调：环境变量 ``COWORKER_SUBAGENT_MAX_CONCURRENCY``
# 或 ``config.toml: subagent_max_concurrency``（**只认用户档**，与 ``attempt_round_limit`` 同一条规矩）。
#
# 这条闸门**只**管"同时跑几个"：**隔离三档、工具授权闭集、默认只读、审批**一个字节都不动。
DEFAULT_SUBAGENT_MAX_CONCURRENCY = 6
SUBAGENT_MAX_CONCURRENCY_ENV = "COWORKER_SUBAGENT_MAX_CONCURRENCY"


def _configured_max_concurrency() -> int:
    """上限的来路：环境变量 → 用户档 ``config.toml`` → 默认 6。**读配置失败也回落默认**——
    上限**不许**因为读不到配置而消失（fail closed）。"""
    raw = (os.environ.get(SUBAGENT_MAX_CONCURRENCY_ENV) or "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    try:
        from ..config import load_config

        value = int(getattr(load_config(), "subagent_max_concurrency", 0) or 0)
        if value > 0:
            return value
    except Exception:  # noqa: BLE001 — 配置读不到 ⇒ 用默认值（不改上限的存在性）
        pass
    return DEFAULT_SUBAGENT_MAX_CONCURRENCY


class SubagentConcurrencyGate:
    """**进程级**闸门：同时在跑的子引擎数 ≤ ``limit``；到的了槽就跑，到不了就**排队**。

    * **排队，不是拒绝也不是裁剪**：模型要的那些子代理**一个都不丢**——拒绝会把"派生 N 个"
      变成整批失败，裁剪会静默少干活。这条上限管的是**同时**跑几个（内存/CPU/突发那个界），
      不是"你能要几个"（那是预算的事，见 WORKLOG 第 71 件的读数）。
    * **跨线程、跨事件循环都算数**：批量路径在**一个** ``asyncio.run`` 里并发，单发路径各自在自己的
      线程/循环里跑，所以计数用**线程信号量**（进程一份）。
    * **批量路径不在线程里等**：`asyncio.to_thread(gate.acquire)` 看起来顺手，实测**会死锁**——
      `to_thread` 用的是该循环的**有界**默认执行器（`min(32, cpu+4)` 个线程），20 个孩子在排队时
      会把执行器线程**占满**，于是拿到槽的那几个孩子在跑自己的回合时**再要不线程** ⇒ 全批停住
      （本件实测：`n=20, limit=4` 直接挂死，见 WORKLOG 第 71 件）。所以批量路径走
      :meth:`acquire_async`：**不占线程**地等（非阻塞取槽 ＋ 退避让出事件循环）。
    * ``active``／``peak`` 是**可核读数**（测试与日志用）：``peak`` ＝ 实际达到过的最大并发。
    """

    def __init__(self, limit: Optional[int] = None) -> None:
        self._lock = threading.Lock()
        self._limit: Optional[int] = int(limit) if limit else None
        self._sem: Optional[threading.BoundedSemaphore] = (
            threading.BoundedSemaphore(self._limit) if self._limit else None
        )
        self._active = 0
        self._peak = 0

    def _ensure(self) -> threading.BoundedSemaphore:
        if self._sem is None:  # 懒读配置：import 时不碰 state-dir
            limit = _configured_max_concurrency()
            self._sem = threading.BoundedSemaphore(limit)
            self._limit = limit
        return self._sem

    @property
    def limit(self) -> int:
        with self._lock:
            return int(self._limit or _configured_max_concurrency())

    @property
    def active(self) -> int:
        with self._lock:
            return self._active

    @property
    def peak(self) -> int:
        with self._lock:
            return self._peak

    def reset(self, limit: Optional[int] = None) -> None:
        """显式重配（测试与"改配置后重新装载"用）：换一条信号量并清零读数。"""
        with self._lock:
            self._limit = int(limit) if limit else None
            self._sem = threading.BoundedSemaphore(self._limit) if self._limit else None
            self._active = 0
            self._peak = 0

    def acquire(self) -> None:
        """排队直到拿到一个槽（**阻塞的是调用它的那个线程**，不是任何事件循环）。"""
        with self._lock:
            sem = self._ensure()
        sem.acquire()
        self._enter()

    def try_acquire(self) -> bool:
        """非阻塞取槽（拿到 True）。给 :meth:`acquire_async` 用。"""
        with self._lock:
            sem = self._ensure()
        if not sem.acquire(blocking=False):
            return False
        self._enter()
        return True

    async def acquire_async(self, *, interval: float = 0.02, cap: float = 0.2) -> None:
        """**不占线程**地等一个槽：非阻塞取槽，取不到就退避让出事件循环。

        为什么不用 ``await asyncio.to_thread(self.acquire)``：那会占满该循环的**有界**默认执行器，
        让已经拿到槽的孩子**也拿不到线程去跑自己的回合** ⇒ 整批死锁（第 71 回合实测）。
        退避从 ``interval`` 起、翻倍到 ``cap`` 为止——排队延迟上界 0.2s，而子代理一轮是**秒级**的。
        """
        delay = interval
        while not self.try_acquire():
            await asyncio.sleep(delay)
            delay = min(cap, delay * 2)

    def _enter(self) -> None:
        with self._lock:
            self._active += 1
            self._peak = max(self._peak, self._active)

    def release(self) -> None:
        with self._lock:
            if self._sem is None:
                return
            self._active = max(0, self._active - 1)
            sem = self._sem
        sem.release()

    def __enter__(self) -> "SubagentConcurrencyGate":
        self.acquire()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()


#: 全进程一条（单发与批量共用同一条闸门 ⇒ 两个派生路径合起来也不超上限）。
SUBAGENT_GATE = SubagentConcurrencyGate()
from . import runtime
from .core import (
    ACCEPTED,
    CANCELLED,
    COMPLETED,
    EXHAUSTED,
    FAILED,
    REJECTED,
    RUNNING,
    SUBAGENTS_DIR,
    TERMINAL_STATES,
    SubagentStore,
    _now_iso,
    normalize_package,
    validate_package,
    validate_satellite_production_package,
)

_DEFAULT_INSTRUCTIONS = (
    "You are a task subagent working inside the user's workspace, spawned by the "
    "main agent with a specific task package. Complete the task you are given "
    "using the tools available to you.\n\n"
    "Your final message is your report — it goes back to the agent that spawned "
    "you, not to the user. Make it self-contained: state what you did, what the "
    "result is, cite evidence (paths, exit codes, quotes), and say plainly what "
    "you could not finish."
)


def _skill_dirs(workspace: Path) -> list[Path]:
    return [state_dir() / "skills", workspace / ".coworker" / "skills"]


def _skill_blocks(workspace: Path, names: list[str]) -> tuple[str, list[str]]:
    """Load L1 skill instructions by name. Unknown names are reported, never
    silently dropped."""
    if not names:
        return "", []
    loader = SkillLoader(_skill_dirs(workspace))
    blocks: list[str] = []
    missing: list[str] = []
    for name in names:
        skill = loader.get(name)
        if skill is None:
            missing.append(name)
            continue
        blocks.append(f"## Skill: {skill.name}\n{skill.instructions}")
    text = "\n\n".join(blocks)
    if missing:
        text += f"\n\n(requested skills not found: {', '.join(missing)})"
    return text, missing


def build_task_engine(
    package: dict[str, Any],
    *,
    workspace: str | Path,
    provider: Any,
    model: str,
    model_settings: Optional[dict[str, Any]] = None,
    compliance_block: str = "",
    mcp_tools: Optional[list[Any]] = None,
    tool_spill_base: Optional[str | Path] = None,
    subagent_id: Optional[str] = None,
    turn_limits: Optional[dict[str, Any]] = None,
) -> TurnEngine:
    """A child engine for a normalized task package.

    B5 §5 — MCP tools enter a subagent ONLY via an explicit grant (same discipline as
    write_file/run_shell): ``tools.grant`` contains ``mcp__<server>__<tool>`` (one tool)
    or ``mcp__<server>`` (whole server). Default fail-closed — no grant, no MCP tools.
    """
    if is_retired_subagent({"package": package}, workspace):
        refuse_retired()
    ws = str(Path(workspace).resolve())
    grant = set(package["tools"]["grant"])

    # B5 §10.2 — task package browser declaration. `browser: {"mode": "headless"|"cdp",
    # "endpoint"?: <url>}`. Default headless (无人值守). CDP mode needs an endpoint
    # (package field, else machine-level $COWORKER_BROWSER_CDP) or the child build FAILS
    # CLOSED with an explicit error — a task that declared logged-in state must never
    # silently run headless.
    browser_decl = package.get("browser") or {}
    browser_mode = str(browser_decl.get("mode") or "headless").lower()
    if browser_mode not in ("headless", "cdp"):
        raise ValueError(f"browser.mode must be 'headless' or 'cdp', got {browser_mode!r}")
    browser_endpoint = (browser_decl.get("endpoint") or "").strip() or os.environ.get(
        "COWORKER_BROWSER_CDP"
    )
    if browser_mode == "cdp" and not browser_endpoint:
        raise ValueError(
            "browser.mode=cdp requires an endpoint (task browser.endpoint or "
            "$COWORKER_BROWSER_CDP) — refusing to run headless for a logged-in task"
        )

    registry = ToolRegistry()
    # Read-only slice (the explorer's toolset): list/read/grep/git.
    replaced = {"search_files", "read_file", "read_file_lines"}
    registry.register_all(
        [
            t
            for t in ai.toolkits.files(root=ws)
            if getattr(t, "__name__", "") not in replaced
        ]
    )
    registry.register_all(file_tools(ws))
    registry.register_all(ai.toolkits.git(root=ws))
    registry.register_all(git_tools(ws))
    registry.register_all(search_tools(ws))
    # Explicit grants only — the default package cannot write or run shells.
    if grant & {"write_file", "replace_in_file"}:
        registry.register_all(
            [
                t
                for t in ai.toolkits.files(root=ws, allow_write=True)
                if getattr(t, "__name__", "") in grant
            ]
        )
    shell_executor = None
    approvals: Optional[ActionApprovalStore] = None
    if "run_shell" in grant:
        # Phase 0 (plan §4.5/§7): a subagent is background work with no human in the loop, so
        # its commands run in the isolated backend or not at all. The preflight refuses the
        # spawn up front (isolated backend required, no local fallback permitted) instead of
        # letting it burn its budget on commands that can never run; `_run_async` records the
        # refusal as a FAILED subagent. The child then mints, and the executor re-checks, the
        # same action binding a parent session uses.
        policy = policy_from_env()
        select_backend(policy, unattended=True)
        shell_executor = build_policy_executor(
            policy, cwd=Path(ws), unattended=True
        )
        approvals = ActionApprovalStore()
        registry.register_all(shell_tools(shell_executor, approvals=approvals))

    permissions = PermissionEngine(
        workspace_root=Path(ws),
        mode=Mode.AUTO if grant else Mode.PLAN,
        # 阶段 17j — **registered gap, not an oversight.** A child has no approval channel at all
        # (`TurnEngine.approver` defaults to `_deny_all`), so "route it to the Inbox" has no
        # meaning here: switching this flag on would not park an egress call, it would *refuse*
        # every one of them — including `web_search` / `web_fetch`, which the shipped subagent
        # presets explicitly grant. Closing it is a question about what a grant authorises (a
        # tool name, or an open outbound channel), which is 阶段 17k's decision, and it is
        # recorded with its cost in PHASE17J_EGRESS_MODEL_20260921.md §6 rather than settled
        # silently here.
        unattended=False,
    )

    # B5 §5 — explicit-grant MCP tool injection. A tool is included when the grant
    # names it exactly (`mcp__server__tool`) or names its server (`mcp__server`).
    if mcp_tools:
        included = [
            fn
            for fn in mcp_tools
            if _granted_mcp(fn, grant)
        ]
        if included:
            registry.register_all(included)

    persona = (package.get("persona") or "").strip()
    instructions = persona or _DEFAULT_INSTRUCTIONS
    skills_text, _ = _skill_blocks(Path(ws), package.get("skills") or [])
    if skills_text:
        instructions = f"{instructions}\n\n{skills_text}"
    if compliance_block:
        instructions = f"{instructions}\n\n{compliance_block}"

    from ..config import load_config
    from ..tools.spill import spill_root_for, spill_tools

    config = load_config(Path(ws))
    effective_spill_base = (
        tool_spill_base if tool_spill_base is not None else (state_dir() / "tool-spill")
    )
    spill_root: Optional[Path] = None
    if effective_spill_base is not None and (
        bool(getattr(config, "tool_output_spill", False))
        or bool(getattr(config, "truncate_layer", False))
    ):
        spill_root = spill_root_for(
            effective_spill_base,
            f"subagent-{subagent_id}" if subagent_id else "subagent",
        )
        registry.register_all(spill_tools(spill_root))

    if turn_limits is not None:
        effective_turn_limits = dict(turn_limits)
    elif not bool(getattr(config, "turn_limits_enabled", True)):
        effective_turn_limits = {
            "cost_limit_usd": 0.0,
            "session_cost_limit_usd": 0.0,
            "turn_token_limit": 0,
            "wall_seconds": 0.0,
            "step_limit": 0,
            "format_error_limit": 0,
        }
    else:
        effective_turn_limits = {
            "cost_limit_usd": float(getattr(config, "turn_cost_limit_usd", 0.0) or 0.0),
            "session_cost_limit_usd": float(
                getattr(config, "session_cost_limit_usd", 0.0) or 0.0
            ),
            "turn_token_limit": int(getattr(config, "turn_token_limit", 0) or 0),
            "wall_seconds": float(
                getattr(config, "turn_wall_time_limit_seconds", 0.0) or 0.0
            ),
            "step_limit": int(getattr(config, "turn_step_limit", 0) or 0),
            "format_error_limit": int(
                getattr(config, "max_consecutive_format_errors", 0) or 0
            ),
        }

    engine = TurnEngine(
        provider=provider,
        registry=registry,
        permissions=permissions,
        model=model,
        instructions=instructions,
        # W10.3 cancel: a Stop kills the in-flight foreground shell command,
        # not just the loop (mirrors the main agent's wiring).
        interrupt_hooks=(
            [shell_executor.interrupt_now] if shell_executor is not None else None
        ),
        max_iterations=package["budget"]["max_rounds"],
        tool_spill_root=spill_root,
        truncate_layer=bool(getattr(config, "truncate_layer", False)),
        context_prune=bool(getattr(config, "context_prune", False)),
        turn_limits=effective_turn_limits,
        model_settings=model_settings,
    )
    # Phase 0 wiring: the child's shell action binding needs the same executor the tools were
    # built with (the binding names that executor's cwd + environment).
    engine.approvals = approvals
    engine.executor = shell_executor
    if shell_executor is not None:
        engine.backend_decision = dict(shell_executor.backend_decision.to_dict())
    # B5 §10.2 — the declared browser mode rides on the engine so the executor can
    # surface it; the fail-closed endpoint check already happened above.
    engine.browser_mode = browser_mode  # type: ignore[attr-defined]
    engine.browser_endpoint = browser_endpoint  # type: ignore[attr-defined]
    return engine


def _granted_mcp(fn: Any, grant: set[str]) -> bool:
    """Whether an MCP callable is granted to the child engine: the grant names the
    exact tool (`mcp__server__tool`) or the whole server (`mcp__server`)."""
    meta = getattr(fn, "__aisuite_tool_metadata__", None)
    metadata = getattr(meta, "metadata", None)
    source = metadata.get("mcp_source") if isinstance(metadata, dict) else None
    if not isinstance(source, dict) or not all(
        isinstance(source.get(key), str) and source[key].strip()
        for key in ("server", "tool")
    ):
        return False
    name = getattr(fn, "__name__", None)
    return bool(isinstance(name, str) and name in grant) or "mcp__" + source["server"] in grant


class SubagentRunner:
    """Spawns and runs task-package subagents over a workspace.

    Constructed where the provider/model are known (agent assembly, goal
    executor); the GoalStore's executor consumes the same runner so the
    execution body of the goal loop IS the subagent system (W10.1).
    """

    def __init__(
        self,
        *,
        workspace: str | Path,
        provider: Any,
        model: str,
        model_settings: Optional[dict[str, Any]] = None,
        library: Any = None,
        store: Optional[SubagentStore] = None,
        # B5 §5: the parent session's MCP callables. Children see them ONLY through
        # an explicit tools.grant entry (mcp__server / mcp__server__tool) — default
        # empty = fail-closed, no MCP tools for subagents.
        mcp_tools: Optional[list[Any]] = None,
        tool_spill_base: Optional[str | Path] = None,
        session_id: Optional[str] = None,
        assistant_id: Optional[str] = None,
    ) -> None:
        self.workspace = Path(workspace)
        self.provider = provider
        self.model = model
        self.model_settings = model_settings
        self.library = library
        self.store = store or SubagentStore(workspace)
        self.mcp_tools = list(mcp_tools or [])
        self.tool_spill_base: Path = (
            Path(tool_spill_base)
            if tool_spill_base is not None
            else (state_dir() / "tool-spill")
        )
        self.session_id: Optional[str] = (session_id or "").strip() or None
        self.assistant_id: Optional[str] = (assistant_id or "").strip() or None

    # -- public API ------------------------------------------------------------- #
    def spawn(self, package: dict[str, Any], kind: str = "task") -> dict[str, Any]:
        """Validate → resolve compliance (fail-closed) → run to a terminal
        state. Blocking; use ``spawn_many`` for parallel fan-out. A child
        crash is contained: the outcome is always a record, never an
        exception escaping to the caller's session."""
        # W-8b P0: satellite-production is a reserved kind that may only be
        # created through spawn_satellite(), which injects the trusted
        # satellite_attempt binding. Generic callers cannot claim it.
        if is_retired_subagent({"kind": kind, "package": package}, self.workspace):
            return retired_result()
        prepared = self._prepare(package)
        if not prepared["ok"]:
            return prepared
        record = self.store.spawn(prepared["package"], kind=kind)
        return self._run(record, prepared)

    _SATELLITE_KIND = "satellite-production"

    @retired_entry
    def spawn_satellite(
        self,
        package: dict[str, Any],
        allowed_grants: set[str] = frozenset(),
        kind: str = "satellite-production",
        format_adapters: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Permanently retired satellite production spawn entry point."""
        return retired_result()

    @retired_entry
    def _satellite_failed_record(
        self,
        package: dict[str, Any],
        note: str,
        error: dict[str, Any],
    ) -> dict[str, Any]:
        """Persist a FAILED satellite-production record when the attempt or
        kind itself is invalid. Because the attempt is not a legal positive int,
        it is NOT written to the record (P1-C/D)."""
        subagent_id = f"sub-{uuid.uuid4().hex[:10]}"
        now = _now_iso()
        normalized = normalize_package(package)
        normalized.pop("satellite_attempt", None)
        record: dict[str, Any] = {
            "subagent_id": subagent_id,
            "kind": self._SATELLITE_KIND,
            "goal_id": normalized.get("goal_id"),
            "acceptance_ref": normalized.get("acceptance_ref"),
            "package": normalized,
            "state": FAILED,
            "verdict": None,
            "verdict_reason": None,
            "model": None,
            "workspace_info": None,
            "cleanup": None,
            "report": None,
            "tool_calls": 0,
            "cost": {"tokens": {"input": 0, "output": 0,
                                "cache_read": 0, "cache_write": 0}},
            "deviations": [],
            "compliance_assets": [],
            "runtime_info": {
                "pid": None,
                "hostname": None,
                "started_at": None,
                "heartbeat_at": None,
                "heartbeat_timeout": 60.0,
            },
            "timeline": [
                {"state": FAILED, "at": now, "note": note},
            ],
            "created_at": now,
            "updated_at": now,
            "error": error,
        }
        self.store._write(record)
        return record

    def spawn_many(self, packages: list[dict[str, Any]],
                   kind: str = "task") -> dict[str, Any]:
        """Parallel gather (§3.1). All-or-nothing validation: one bad package
        refuses the whole batch (fail-closed, no partial spawn). Crashes are
        contained per child: one dead subagent never takes down its siblings
        or the main session — it lands as a FAILED record (W10.2)."""
        # W-8b P0: the reserved satellite-production kind cannot be claimed on
        # the generic parallel path.
        if kind == "satellite-production" or any(
            is_retired_subagent({"package": package}, self.workspace) for package in packages
        ):
            return retired_result()
        prepared: list[dict[str, Any]] = []
        for pkg in packages:
            one = self._prepare(pkg)
            if not one["ok"]:
                return one
            prepared.append(one)
        records = [self.store.spawn(p["package"], kind=kind) for p in prepared]

        async def _gather() -> list[dict[str, Any]]:
            return list(
                await asyncio.gather(
                    *[
                        # **并发硬上限**（第 71 回合）：**每一孩子**先拿一个槽再跑——
                        # 批量 30 个、上限 6 ⇒ 6 个在跑、24 个排队**等**（全部照跑完，一个不丢）。
                        self._run_one_guarded(rec, prep)
                        for rec, prep in zip(records, prepared)
                    ]
                )
            )

        results = asyncio.run(_gather())
        return {"ok": True, "records": results}

    @reject_retired_subagent
    def review(self, subagent_id: str, verdict: str, reason: str = "") -> dict[str, Any]:
        """The semantic gate: the main agent's REVIEW verdict over a finished
        subagent (overrides the format gate when the report lied)."""
        record = self.store.get(subagent_id)
        if record is None:
            return {"ok": False, "error": f"no such subagent: {subagent_id}"}
        if record["state"] not in (COMPLETED, EXHAUSTED, FAILED):
            return {"ok": False,
                    "error": f"subagent is not finished (state: {record['state']})"}
        result = self.store.set_verdict(subagent_id, verdict, reason)
        # W10.6 subagent_verdict hook: observe after the verdict is written —
        # a mark rides the record; a hook error passes with the mark (裁决已
        # 写入，回滚无意义；标记可见).
        _hook_registry.run(
            "subagent_verdict",
            {"subagent_id": subagent_id, "verdict": verdict, "reason": reason},
        )
        return result

    # -- W10.3 operations ------------------------------------------------------- #
    @reject_retired_subagent
    def cancel(self, subagent_id: str, reason: str = "") -> dict[str, Any]:
        """Interrupt a running subagent. The state change to CANCELLED lands
        when the engine settles (the interrupt is asynchronous by design)."""
        record = self.store.get(subagent_id)
        if record is None:
            return {"ok": False, "error": f"no such subagent: {subagent_id}"}
        if record["state"] in TERMINAL_STATES:
            return {"ok": False,
                    "error": f"subagent already finished ({record['state']}) — "
                             "nothing to cancel"}
        outcome = runtime.cancel_subagent(subagent_id)
        if outcome == "not-found":
            return {"ok": False,
                    "error": "no live engine registered — the subagent may be "
                             "settling to a terminal state; cancel not applied "
                             "(reported honestly, never papered over)"}
        self.store.note(
            subagent_id,
            "cancel requested" + (f": {reason}" if reason else ""),
        )
        return {"ok": True, "subagent_id": subagent_id,
                "interruption": "requested"}

    @reject_retired_subagent
    def cleanup(
        self,
        subagent_id: str,
        branch_disposition: str = "keep",
        force: bool = False,
    ) -> dict[str, Any]:
        """Remove a finished subagent's git worktree (+ optional branch
        disposition). Cleanup is a DATA DECISION — dirty worktrees refuse
        without force, every step lands in the record's ``cleanup`` section,
        and nothing is dropped silently."""
        record = self.store.get(subagent_id)
        if record is None:
            return {"ok": False, "error": f"no such subagent: {subagent_id}"}
        if record["state"] not in TERMINAL_STATES:
            return {"ok": False,
                    "error": f"subagent is not finished ({record['state']}) — "
                             "cleanup refuses running worktrees"}
        if branch_disposition not in ("keep", "delete-if-merged", "delete"):
            return {"ok": False,
                    "error": "branch_disposition must be keep|delete-if-merged|delete"}
        if branch_disposition == "delete" and not force:
            return {"ok": False,
                    "error": "forced branch deletion (-D) requires force=true "
                             "(double gate: explicit disposition AND force)"}
        info = record.get("workspace_info") or {}
        if info.get("isolation") != "git":
            return {"ok": False,
                    "error": f"no worktree to clean "
                             f"(isolation={info.get('isolation') or 'unknown'})"}

        worktree = info.get("path") or ""
        branch = info.get("branch") or ""
        prev = record.get("cleanup") or {}
        ws = str(self.workspace)

        worktree_removed = bool(prev.get("worktree_removed"))
        dirty: list[str] = []
        if not worktree_removed:
            if not Path(worktree).is_dir():
                worktree_removed = True  # gone externally — record as removed
            else:
                st = subprocess.run(
                    ["git", "-C", worktree, "status", "--porcelain"],
                    capture_output=True, text=True,
                )
                dirty = [ln for ln in st.stdout.splitlines() if ln.strip()]
                if dirty and not force:
                    return {"ok": False,
                            "error": "worktree has uncommitted changes — "
                                     "refusing without force (cleanup never "
                                     "silently drops bytes)",
                            "dirty": dirty}
                rm = subprocess.run(
                    ["git", "-C", ws, "worktree", "remove", worktree]
                    + (["--force"] if force else []),
                    capture_output=True, text=True,
                )
                if rm.returncode != 0:
                    return {"ok": False,
                            "error": f"worktree remove failed: "
                                     f"{(rm.stderr or '').strip()[:200]}"}
                worktree_removed = True

        branch_deleted = bool(prev.get("branch_deleted"))
        branch_error: Optional[str] = None
        if not branch_deleted and branch and branch_disposition != "keep":
            exists = subprocess.run(
                ["git", "-C", ws, "rev-parse", "--verify", branch],
                capture_output=True, text=True,
            )
            if exists.returncode == 0:
                flag = "-d" if branch_disposition == "delete-if-merged" else "-D"
                bd = subprocess.run(
                    ["git", "-C", ws, "branch", flag, branch],
                    capture_output=True, text=True,
                )
                if bd.returncode == 0:
                    branch_deleted = True
                else:
                    branch_error = (bd.stderr or "").strip()[:200]

        cleanup_record = {
            "at": _now_iso(),
            "worktree_removed": worktree_removed,
            "branch_disposition": branch_disposition,
            "branch_deleted": branch_deleted,
            "forced": bool(force),
            "dirty_at_cleanup": dirty,
        }
        if branch_error:
            cleanup_record["branch_error"] = branch_error
        self.store.transition(
            subagent_id, record["state"],
            note=(
                f"cleanup: worktree removed, branch {branch_disposition}"
                + (" (forced)" if force else "")
            ),
            cleanup=cleanup_record,
        )
        result: dict[str, Any] = {
            "ok": True, "subagent_id": subagent_id, "cleanup": cleanup_record,
        }
        if branch_error:
            # Partial outcomes are recorded honestly, never hidden: the
            # worktree is gone but the branch stayed (e.g. -d on an unmerged
            # branch — git's own safety net).
            result["warning"] = f"branch not deleted: {branch_error}"
        return result

    def diff(self, subagent_id: str, stat_only: bool = False) -> dict[str, Any]:
        """Read-only view of what the subagent changed (the W10.3 merge aid).
        Never merges — the main agent decides with its own git tools."""
        record = self.store.get(subagent_id)
        if record is None:
            return {"ok": False, "error": f"no such subagent: {subagent_id}"}
        result = diff_subagent(self.workspace, record)
        if result.get("ok") and stat_only and result.get("kind") == "git-diff":
            result.pop("patch", None)
            result["stat_only"] = True
        return result

    # -- internals --------------------------------------------------------------- #
    def _prepare(self, package: dict[str, Any]) -> dict[str, Any]:
        if is_retired_subagent({"package": package}, self.workspace):
            return retired_result()
        problems = validate_package(package, library=self.library)
        if problems:
            return {"ok": False, "error": "invalid task package", "problems": problems}
        normalized = normalize_package(package)

        resolved: list[dict[str, Any]] = []
        if normalized["judgment_compliance"]:
            if self.library is None:
                return {"ok": False,
                        "error": "judgment_compliance requires a judgment library"}
            res = resolve_compliance_assets(
                str(self.workspace), normalized["judgment_compliance"], self.library
            )
            if not res["ok"]:
                return res
            resolved = res["assets"]

        return {"ok": True, "package": normalized, "resolved": resolved}

    def _retired_run(self, record: dict[str, Any], prepared: dict[str, Any]) -> bool:
        return any(is_retired_subagent(candidate, self.workspace) for candidate in (
            record, {"package": prepared.get("package")},
            self.store.get(record.get("subagent_id", "")),
        ))

    def _run(self, record: dict[str, Any], prepared: dict[str, Any]) -> dict[str, Any]:
        if self._retired_run(record, prepared):
            return retired_result()
        # **并发硬上限**（第 71 回合）：单发路径在**自己的线程**里排队等槽——
        # 档位满时它等，等到的孩子跑完再上。**不拒绝、不丢活**（见 `SubagentConcurrencyGate`）。
        with SUBAGENT_GATE:
            return asyncio.run(self._run_one_safe(record, prepared))

    async def _run_one_guarded(
        self, record: dict[str, Any], prepared: dict[str, Any]
    ) -> dict[str, Any]:
        """批量路径的同一个槽：`acquire_async`——**不占线程、不阻塞事件循环地排队**。"""
        await SUBAGENT_GATE.acquire_async()
        try:
            return await self._run_one_safe(record, prepared)
        finally:
            SUBAGENT_GATE.release()

    async def _run_one_safe(
        self, record: dict[str, Any], prepared: dict[str, Any]
    ) -> dict[str, Any]:
        """Crash containment (W10.2): whatever the child engine or provider
        does — raise, hang-free, die mid-stream — the outcome is a record.
        The main session never sees a subagent exception."""
        if self._retired_run(record, prepared):
            return retired_result()
        try:
            return await self._run_async(record, prepared)
        except Exception as exc:  # noqa: BLE001 — containment is the point
            self.store.transition(
                record["subagent_id"], FAILED,
                note=f"subagent crashed: {type(exc).__name__}: {exc}"[:300],
            )
            return self.store.get(record["subagent_id"])

    # -- workspace isolation (§3.4 three tiers) -------------------------------- #
    def _resolve_workspace(
        self, package: dict[str, Any], subagent_id: str
    ) -> dict[str, Any]:
        """Resolve where the child runs. Returns ``{ok, path, info}`` or a
        fail-closed error — the isolation promise never degrades silently."""
        if is_retired_subagent({"package": package}, self.workspace):
            return retired_result()
        isolation = package.get("isolation") or "shared"

        if isolation == "shared":
            return {"ok": True, "path": str(self.workspace),
                    "info": {"isolation": "shared", "path": str(self.workspace)}}

        if isolation == "dir":
            explicit = package.get("workspace")
            path = (
                Path(explicit).expanduser()
                if explicit
                else self.workspace / ".coworker" / SUBAGENTS_DIR / subagent_id / "workspace"
            )
            if not path.is_absolute():
                path = self.workspace / path
            try:
                path.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return {"ok": False,
                        "error": f"could not create isolated workspace: {exc}"}
            return {"ok": True, "path": str(path),
                    "info": {"isolation": "dir", "path": str(path)}}

        # git tier: a worktree on its own branch — writes never touch the main
        # checkout. Not a git repo / worktree fails → refuse, never downgrade.
        ws = str(self.workspace)
        check = subprocess.run(
            ["git", "-C", ws, "rev-parse", "--git-dir"],
            capture_output=True, text=True,
        )
        if check.returncode != 0:
            return {"ok": False,
                    "error": "isolation=git refused: workspace is not a git "
                             "repository (fail-closed, never degrades to shared)"}
        worktree = self.workspace / ".coworker" / "worktrees" / subagent_id
        branch = f"subagent/{subagent_id}"
        add = subprocess.run(
            ["git", "-C", ws, "worktree", "add", str(worktree), "-b", branch],
            capture_output=True, text=True,
        )
        if add.returncode != 0:
            return {"ok": False,
                    "error": f"isolation=git worktree creation failed "
                             f"(fail-closed): {(add.stderr or '').strip()[:200]}"}
        # The diff base for the W10.3 merge aid: the main workspace's HEAD at
        # spawn time — "what the child changed" is exact to this commit.
        head = subprocess.run(
            ["git", "-C", ws, "rev-parse", "HEAD"],
            capture_output=True, text=True,
        )
        base_commit = head.stdout.strip() if head.returncode == 0 else None
        return {"ok": True, "path": str(worktree),
                "info": {"isolation": "git", "path": str(worktree),
                         "branch": branch, "base_commit": base_commit}}

    async def _run_async(
        self, record: dict[str, Any], prepared: dict[str, Any]
    ) -> dict[str, Any]:
        if self._retired_run(record, prepared):
            return retired_result()
        package = prepared["package"]
        resolved = prepared.get("resolved") or []
        subagent_id = record["subagent_id"]
        model = package.get("model") or self.model
        compliance_block = render_compliance_blocks(resolved, model)

        # W10.6 subagent_spawn hook: machine rules at the spawn chokepoint
        # (after validation, before the engine starts). A matching rule refuses
        # the spawn (FAILED record — the batch philosophy: one blocked child
        # doesn't take down its siblings); a rule error also refuses (fail-
        # closed: 门前规则必须过).
        spawn_res = _hook_registry.run(
            "subagent_spawn",
            {"subagent_id": subagent_id, "package": package,
             "goal_id": package.get("goal_id")},
        )
        if spawn_res.action == "block":
            reason = (spawn_res.rule or {}).get("reason", "hook blocked")
            if spawn_res.hook_error:
                reason = f"hook_error: {reason} (blocked)"
            else:
                reason = f"hook_blocked: {reason}"
            self.store.transition(subagent_id, FAILED,
                                  note=f"spawn refused: {reason}")
            return self.store.get(subagent_id)

        # Workspace tier resolution happens now (needs the subagent_id for the
        # auto dir / worktree branch). Fail-closed → FAILED, no silent shared.
        placed = self._resolve_workspace(package, subagent_id)
        if not placed["ok"]:
            self.store.transition(subagent_id, FAILED, note=placed["error"])
            return self.store.get(subagent_id)
        ws = placed["path"]

        # Audit coordinates: which exact bytes governed this subagent, which
        # model it actually ran on, and where it ran.
        # D6: stamp runtime identity + heartbeat for restart orphan recovery.
        self.store.transition(
            subagent_id, RUNNING,
            note="engine started",
            model=model,
            workspace_info=placed["info"],
            compliance_assets=[
                {"asset_id": a["asset_id"], "version": a.get("version"),
                 "digest": a.get("digest")}
                for a in resolved
            ],
            runtime_info={
                "pid": os.getpid(),
                "hostname": os.uname().nodename,
                "started_at": _now_iso(),
                "heartbeat_at": _now_iso(),
                "heartbeat_timeout": 60.0,
            },
        )

        try:
            engine = build_task_engine(
                package,
                workspace=ws,
                provider=self.provider,
                model=model,
                model_settings=self.model_settings,
                compliance_block=compliance_block,
                mcp_tools=self.mcp_tools,
                tool_spill_base=self.tool_spill_base,
                subagent_id=subagent_id,
            )
        except IsolationUnavailable as exc:
            # The package granted run_shell but this background spawn has no isolated backend:
            # refuse the whole spawn with the reason on the record (never run it on the host).
            self.store.transition(
                subagent_id,
                FAILED,
                note=f"refused: isolated execution backend unavailable — {exc}"[:300],
            )
            return self.store.get(subagent_id)
        # Metering (plan §7 阶段 0②): a subagent's model calls are its own call path.
        # The child engine has no session of its own, so it is attributed by scope/id —
        # the ledger then answers "how much did this subagent spend?" directly.
        engine.usage_purpose = usage_meter.PURPOSE_SUBAGENT
        engine.usage_employee = f"subagent:{subagent_id}"
        engine.usage_scope_id = f"subagent:{subagent_id}"

        max_tool_calls = package["budget"]["max_tool_calls"]
        tool_calls = 0
        budget_exhausted = False
        interrupted = False
        report = ""
        status = "unknown"
        error: Optional[str] = None
        # W10.4 cost telemetry: accumulate token usage from ASSISTANT_MESSAGE
        # payloads (the engine carries the provider-reported usage there; a
        # provider that reports none stays at 0 — honest degrade).
        token_usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}

        # Register the live engine so a cancel (W10.3) can interrupt it from
        # any thread; deregister no matter how the run ends.
        runtime.register(
            subagent_id,
            engine,
            session_id=self.session_id,
            assistant_id=self.assistant_id,
        )
        # **W39①（第 103 回合）· 兄弟消息**：把这一批的**活引擎**登记进总线（**地址簿复用既有的 runtime**），
        # 并在**开了档**时给它挂上 `message_sibling`（默认关 ⇒ 池仍是 94 件）。
        from . import bus as _sibling_bus

        _bus = _sibling_bus.bus_for(_sibling_bus.group_name(self))
        _bus.join(subagent_id, _bus.name)
        if _sibling_bus.enabled(self):
            from .bus import sibling_message_tools

            engine.registry.register_all(sibling_message_tools(agent_id=subagent_id,
                                                               bus_name=_bus.name))
        try:
            async for event in engine.run(package["description"]):
                # D6: keep heartbeat fresh while the subagent is alive.
                self.store.note(
                    subagent_id,
                    "heartbeat",
                    runtime_info={
                        "pid": os.getpid(),
                        "hostname": os.uname().nodename,
                        "heartbeat_at": _now_iso(),
                        "heartbeat_timeout": 60.0,
                    },
                )
                if event.type == EventType.TOOL_STARTED:
                    tool_calls += 1
                    if tool_calls > max_tool_calls:
                        budget_exhausted = True
                        engine.request_interrupt()
                elif event.type == EventType.ASSISTANT_MESSAGE:
                    if event.data.get("text"):
                        report = event.data["text"]
                    # usage rides every assistant message (tool-call turns
                    # included — their text is None but their tokens are real)
                    usage = event.data.get("usage") or {}
                    for key in ("input", "output", "cache_read", "cache_write"):
                        token_usage[key] += max(0, int(usage.get(key, 0)))
                elif event.type == EventType.TURN_END:
                    status = event.data.get("status", "unknown")
                elif event.type == EventType.INTERRUPTED:
                    interrupted = True
                elif event.type == EventType.ERROR:
                    error = event.data.get("error", "")
                    break
        finally:
            runtime.deregister(subagent_id)
            # **收工即离场**：离开之后兄弟再发就**显式报错**（负向 A 的那一半）。
            _sibling_bus.bus_for(_sibling_bus.group_name(self)).leave(subagent_id)

        cost = {"tokens": token_usage}

        from ..turn_limits import (
            STOP_CODE_COST,
            STOP_CODE_SESSION_COST,
            STOP_CODE_STEP,
            STOP_CODE_TOKEN,
            STOP_CODE_WALL,
        )

        _limit_stop_statuses = {
            "max_iterations_exceeded",
            STOP_CODE_STEP,
            STOP_CODE_COST,
            STOP_CODE_SESSION_COST,
            STOP_CODE_TOKEN,
            STOP_CODE_WALL,
        }
        if budget_exhausted or status in _limit_stop_statuses:
            # 预算尽≠完成: exhausted is never COMPLETED. (Budget exhaustion
            # also interrupts — that interrupt is EXHAUSTED, not CANCELLED.)
            if budget_exhausted:
                note = "tool-call budget exhausted"
            elif status in ("max_iterations_exceeded", STOP_CODE_STEP):
                note = "round budget exhausted"
            else:
                note = f"resource budget exhausted ({status})"
            result = self.store.transition(
                subagent_id, EXHAUSTED,
                note=note,
                report=report or None, tool_calls=tool_calls, cost=cost,
            )
            return result["record"]
        if interrupted:
            # Stopped by explicit user decision (cancel) — its own state,
            # distinct from budget-exhausted and from crash.
            result = self.store.transition(
                subagent_id, CANCELLED,
                note="cancelled (user interrupt)",
                report=report or None, tool_calls=tool_calls, cost=cost,
            )
            return result["record"]
        if error or not report:
            result = self.store.transition(
                subagent_id, FAILED,
                note=error or f"no report produced (status: {status})",
                report=report or None, tool_calls=tool_calls, cost=cost,
            )
            return result["record"]

        gate = check_compliance(report, resolved)
        verdict = ACCEPTED if gate["accepted"] else REJECTED
        result = self.store.transition(
            subagent_id, COMPLETED,
            note="report received",
            report=report, tool_calls=tool_calls, cost=cost,
            deviations=gate["deviations"],
        )
        record = result["record"]
        self.store.set_verdict(
            subagent_id, verdict,
            "; ".join(gate["reasons"]) if gate["reasons"] else "format gate passed",
        )
        return self.store.get(subagent_id)


# --------------------------------------------------------------------------- #
# W10.3 merge aid — read-only diff of what a subagent changed (never merges)
# --------------------------------------------------------------------------- #

# git's canonical empty tree — the diff base when a repo had no HEAD at spawn.
_EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
_DIFF_MAX_BYTES = 50_000  # context-window protection for the full patch


def diff_subagent(workspace: str | Path, record: dict[str, Any]) -> dict[str, Any]:
    """What did this subagent change? git tier: the worktree state (committed
    AND uncommitted — the honest "what changed") against the ``base_commit``
    captured at spawn; after a cleanup the committed branch bytes remain as a
    fallback. dir tier: a file listing. shared tier: refused — there is no
    isolated artifact to show."""
    info = record.get("workspace_info") or {}
    isolation = info.get("isolation")
    if not isolation or isolation == "shared":
        return {"ok": False,
                "error": "shared isolation has no isolated artifacts"}
    path = info.get("path") or ""

    if isolation == "dir":
        files: list[dict[str, Any]] = []
        root = Path(path)
        if root.is_dir():
            for p in sorted(root.rglob("*")):
                if p.is_file():
                    files.append({"path": str(p.relative_to(root)),
                                  "size_bytes": p.stat().st_size})
        return {"ok": True, "kind": "file-listing", "workspace": path,
                "files": files}

    # git tier
    base = info.get("base_commit") or _EMPTY_TREE
    branch = info.get("branch") or ""
    worktree = Path(path)
    if worktree.is_dir():
        stat = subprocess.run(
            ["git", "-C", str(worktree), "diff", "--stat", base],
            capture_output=True, text=True,
        )
        full = subprocess.run(
            ["git", "-C", str(worktree), "diff", base],
            capture_output=True, text=True,
        )
        # git diff never shows UNTRACKED files — a child that writes NEW files
        # would otherwise diff empty. List them honestly (read-only: no
        # staging, no side effects).
        untracked_run = subprocess.run(
            ["git", "-C", str(worktree), "ls-files", "--others",
             "--exclude-standard"],
            capture_output=True, text=True,
        )
        untracked: list[dict[str, Any]] = []
        for name in untracked_run.stdout.splitlines():
            name = name.strip()
            if not name:
                continue
            fp = worktree / name
            untracked.append({"path": name,
                              "size_bytes": fp.stat().st_size if fp.is_file() else 0})
    else:
        # Worktree cleaned — fall back to the branch's committed bytes.
        ws = str(workspace)
        check = subprocess.run(
            ["git", "-C", ws, "rev-parse", "--verify", branch],
            capture_output=True, text=True,
        )
        if check.returncode != 0:
            return {"ok": False,
                    "error": "worktree cleaned and branch gone — no diff "
                             "available"}
        stat = subprocess.run(
            ["git", "-C", ws, "diff", "--stat", f"{base}...{branch}"],
            capture_output=True, text=True,
        )
        full = subprocess.run(
            ["git", "-C", ws, "diff", f"{base}...{branch}"],
            capture_output=True, text=True,
        )
        untracked = []  # uncommitted bytes do not survive a forced cleanup
    patch = full.stdout or ""
    truncated = len(patch) > _DIFF_MAX_BYTES
    return {
        "ok": True, "kind": "git-diff", "base_commit": base, "branch": branch,
        "stat": stat.stdout or "",
        "patch": patch[:_DIFF_MAX_BYTES] if truncated else patch,
        "truncated": truncated,
        "untracked": untracked,
    }


# --------------------------------------------------------------------------- #
# agent tools (tool path; the goal executor is the other consumer)
# --------------------------------------------------------------------------- #

def spawn_tools(runner: SubagentRunner) -> list:
    """The agent-facing subagent tools. ``spawn_subagent`` and
    ``review_subagent`` are approval-gated: spawning is autonomous execution
    (宁紧) and the semantic verdict is a steering decision."""

    def spawn_subagent(
        description: str,
        model: Optional[str] = None,
        persona: Optional[str] = None,
        skills: Optional[list] = None,
        judgment_compliance: Optional[list] = None,
        tools: Optional[dict] = None,
        budget: Optional[dict] = None,
        workspace: Optional[str] = None,
        goal_id: Optional[str] = None,
    ) -> dict:
        """Spawn a task-package subagent and wait for its report. The package
        configures model × persona × skills × judgment compliance × tools ×
        budget × workspace. Judgment-compliance assets are loaded through the
        full KDNA load contract (a locked/licensed asset refuses the spawn);
        a deviation without a citation is rejected (打回). Default tools are
        read-only — write/shell require an explicit grant.

        Args:
            description (str): The task description plus acceptance criteria.
            model (str): Optional model override (inherits the main agent's).
            persona (str): Optional role prompt (L0 capability).
            skills (list): Optional skill names to inject (L1 capability).
            judgment_compliance (list): Optional [{asset_id, governs}] refs
                (L2 capability).
            tools (dict): Optional {grant: [...], mode: plan|auto}.
            budget (dict): Optional {max_rounds, max_tool_calls}.
            workspace (str): Optional working directory (default: shared).
            goal_id (str): Optional goal this spawn serves (audit link).
        """
        package = {
            "description": description,
            "model": model,
            "persona": persona,
            "skills": skills or [],
            "judgment_compliance": judgment_compliance or [],
            "tools": tools or {},
            "budget": budget or {},
            "workspace": workspace,
            "goal_id": goal_id,
        }
        result = runner.spawn(package)
        if "subagent_id" not in result:
            return result  # validation / compliance resolution refused it
        record = result
        return {
            "subagent_id": record.get("subagent_id"),
            "state": record.get("state"),
            "verdict": record.get("verdict"),
            "tool_calls": record.get("tool_calls"),
            "deviations": record.get("deviations"),
            "report": record.get("report"),
        }

    def spawn_subagents(packages: list) -> dict:
        """Spawn several task-package subagents in parallel (asyncio gather)
        and wait for all reports. Each package has the same shape as
        spawn_subagent. One invalid package refuses the whole batch
        (fail-closed, no partial spawn).

        Args:
            packages (list): Task packages, one per subagent.
        """
        result = runner.spawn_many(packages or [])
        if not result.get("ok"):
            return result
        return {
            "ok": True,
            "subagents": [
                {
                    "subagent_id": r.get("subagent_id"),
                    "state": r.get("state"),
                    "verdict": r.get("verdict"),
                    "tool_calls": r.get("tool_calls"),
                }
                for r in result["records"]
            ],
        }

    def list_subagents() -> dict:
        """List subagent records (id, goal, state, verdict, tool calls)."""
        return {"subagents": runner.store.list()}

    def get_subagent(subagent_id: str) -> dict:
        """Read one subagent record: package, report, deviations, timeline.

        Args:
            subagent_id (str): The subagent to read.
        """
        record = runner.store.get(subagent_id)
        return {"subagent": record} if record else {"error": f"no such subagent: {subagent_id}"}

    def review_subagent(subagent_id: str, verdict: str, reason: str = "") -> dict:
        """The semantic REVIEW gate: accept or reject a finished subagent's
        report. Use this when the report LIES — claims compliance while the
        output violates a bound judgment; the deterministic format gate cannot
        catch that, this gate can.

        Args:
            subagent_id (str): The finished subagent to review.
            verdict (str): ACCEPTED or REJECTED.
            reason (str): The review reason (recorded in the audit).
        """
        return runner.review(subagent_id, verdict, reason)

    def cancel_subagent(subagent_id: str, reason: str = "") -> dict:
        """Cancel a RUNNING subagent: interrupts its engine; the record
        settles to CANCELLED (distinct from EXHAUSTED budget and FAILED
        crash). Finished subagents refuse — nothing to cancel.

        Args:
            subagent_id (str): The running subagent to cancel.
            reason (str): Optional reason (recorded on the timeline).
        """
        return runner.cancel(subagent_id, reason)

    def cleanup_subagent_workspace(
        subagent_id: str, branch_disposition: str = "keep", force: bool = False
    ) -> dict:
        """Clean up a FINISHED git-isolated subagent's worktree. Cleanup is a
        data decision: a dirty worktree refuses without force (uncommitted
        bytes are never dropped silently); every step lands in the record's
        cleanup section. Branch disposition: keep (default) |
        delete-if-merged (git -d semantics) | delete (-D, needs force).

        Args:
            subagent_id (str): The finished git-isolated subagent.
            branch_disposition (str): keep | delete-if-merged | delete.
            force (bool): Allow removing a dirty worktree / forced -D.
        """
        return runner.cleanup(subagent_id, branch_disposition, force)

    def subagent_diff(subagent_id: str, stat_only: bool = False) -> dict:
        """Read-only view of what the subagent changed (merge aid): git tier =
        worktree state vs the spawn-time base commit (committed + uncommitted);
        dir tier = file listing; shared tier refused. NEVER merges — you decide
        with your own git tools after reading.

        Args:
            subagent_id (str): The subagent whose artifacts to inspect.
            stat_only (bool): Return only the --stat summary.
        """
        return runner.diff(subagent_id, stat_only)

    specs = [
        (spawn_subagent, "medium", True),
        (spawn_subagents, "medium", True),
        (list_subagents, "low", False),
        (get_subagent, "low", False),
        (review_subagent, "medium", True),
        (cancel_subagent, "medium", True),
        (cleanup_subagent_workspace, "medium", True),
        (subagent_diff, "low", False),
    ]
    return [
        ai.tool(
            func,
            metadata=ai.ToolMetadata(
                category="subagents",
                risk_level=risk,
                capabilities=["subagents"],
                requires_approval=approval,
            ),
        )
        for func, risk, approval in specs
    ]

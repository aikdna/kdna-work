"""Engine assembly from an Agent (Code / Chat / …).

Wires the agent's base tools + permissions + AGENTS.md (workspace agents) + memory +
the skill catalog (progressive disclosure) + load_skill into a TurnEngine.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Optional

from .agents import Agent, AgentContext, code_agent
from .answer_claims import make_answer_auditor
from .automation import scheduling_tools
from .selfwake import selfwake_tools
from .subscriptions import subscription_tools
from .config import load_config
from .connectors import (
    connector_list,
    load_settings,
    make_integration_tools,
    make_send_file_tool,
    make_send_message_tool,
)
from .context_block import (
    CONTRIBUTOR_DIRECTORIES,
    CONTRIBUTOR_MODE,
    CONTRIBUTOR_SKILLS,
    CONTRIBUTOR_REPOMAP,
    CONTRIBUTOR_STOPPED_SKILLS,
    Contribution,
    render_block,
)
from .engine import Approver, TurnEngine
from .environment import environment_context
from .inject_budget import fit_injections
from .kdna_injection import active_capsule_context, rendering_for_model
from .memory import MemoryStore, Scope, format_memories, memory_tools
from .memory.personal_asset import PersonalMemoryStore, format_memory_asset
from .memory.bounded import BoundedMemoryStore, bounded_memory_block
from .memory.personal_tools import personal_memory_tools
from .permissions import ActionApprovalStore, Mode, PermissionEngine
from .project import load_agents_md
from .provenance import ProvenanceLedger
from .roots import DIRECTORIES_GUIDANCE, RootDir, normalize_roots, render_context
from .providers import ProviderClient, ProviderRouter
from .overrides import RiskOverrideStore
from .perception import perception_tools
from .secrets import SecretStore, state_dir
from .skills import (
    SKILLS_GUIDANCE,
    SkillLoader,
    agent_actor,
    save_skill_tool,
    skill_catalog_text,
    skill_tools,
)
from .tools import ToolRegistry
from .tools.ask import ask_user_tool
from .tools.clock import current_time_tool
from .tools.directories import list_directories_tool, request_directory_tool
from .tools.kdna import kdna_library_tools, kdna_tools
from .tools.kdna_notes import kdna_notes_tools
from .tools.plan import propose_plan_tool
from .tools.subagent import explorer_tools
from .web import (
    make_research_tool,
    make_web_fetch_tool,
    make_web_search_tool,
)
from .workspace_trust import WorkspaceTrustStore
from .tools.executor_policy import (
    BackendPolicy,
    allocate_preview_port,
    policy_from_env,
    build_policy_executor,
)
from .tools.todo import TodoList

# Appended each turn while discuss mode is active: enforcement-only read-only, with no
# pressure toward a plan proposal (that's what distinguishes it from plan mode).
_DISCUSS_MODE_CONTEXT = """\
Discuss mode is active: write and shell tools are disabled. Explore and answer freely; if
the user asks for a change, describe it in chat instead of attempting it (they can switch
to plan or approval mode to have you make it)."""

# Appended to the latest user message every turn while plan mode is active. The mode can
# flip mid-session (plan approval), so this can't live in the static instructions.
_PLAN_MODE_CONTEXT = """\
Plan mode is active: write and shell tools are blocked. Explore read-only and design an
approach. When you've committed to one, present it with `propose_plan` (what you'll change,
in which files, how you'll verify) — don't describe edits as if you were making them. If
the plan is approved, this same session switches to execution and you implement it; if
rejected, revise the plan using the feedback."""

# When-to-remember rules, injected only when a memory store is wired. Without these,
# models either never call `remember` or save noise the repo already records.
_MEMORY_GUIDANCE = """\
Memory:
- You have persistent memory across sessions. Use `remember` for durable facts: the user's \
corrections and stated preferences (include the why), and project context you couldn't \
rederive from the code. Don't save what the repo already records (code structure, git \
history, AGENTS.md) or details that only matter to the current task. Use absolute dates, \
never "yesterday".
- Before saving, check the known-memories list: if an entry already covers it, revise that \
entry with `memory_update` instead of adding a near-duplicate; retire wrong or obsolete \
entries with `memory_forget`.
- Memories reflect when they were written. If one names a file, flag, or URL, verify it \
still exists before relying on it."""

# Guidance for the asset-backed personal memory (Phase 2): facts and preferences go
# through `remember`; `forget` removes a wrong/obsolete memory. No "update" tool — a
# correction is a forget + remember in the same session (the buffer cancels them into
# one clean edit at commit time).
# WF-44 §2 (Owner decision 2026-09-26, option ii): a private (super-assistant) session carries no
# scheduling tools. Saying "I can't" is wrong — the capability exists in Work, it is just created
# somewhere else. Name that place and give one actionable next step; open no new permissions.
_SCHEDULING_ELSEWHERE_GUIDANCE = """\
Scheduling:
- Creating a recurring or one-time task is done in Work's own **scheduled tasks** surface (the
  task list), where the instruction text and the schedule are set. This conversation has no
  scheduling tool, so do not claim the capability is missing: say where it is created and what to
  put there (the instruction, and the time or recurrence), then stop. Do not promise to do it
  later or in the background from here."""


def _with_scheduling_guidance(instructions: str, *, scheduling_available: bool) -> str:
    """Add the "where to schedule it" line only when this session cannot schedule."""
    if scheduling_available:
        return instructions
    return f"{instructions}\n\n{_SCHEDULING_ELSEWHERE_GUIDANCE}"


_PERSONAL_MEMORY_GUIDANCE = """\
Personal memory:
- You have a persistent personal memory (a KDNA asset owned by the user). Use `remember` \
for durable facts and preferences about the user — stated corrections, how they want you \
to interact (language, tone, priorities), and context you couldn't rederive from the code. \
Don't save what the repo already records, or details that only matter to this task. Use \
absolute dates, never "yesterday".
- Before saving, check what you already hold: if a fact already covers it, don't save a \
near-duplicate. A correction is `forget` the old fact + `remember` the new one.
- These are the user's OWN preferences. If the statement is a hard prohibition ("never \
do X"), still record it as a fact — the system keeps prohibitions separate from preferences \
automatically. Write the reason it matters when it isn't obvious."""

# UX-015 (§33): the GUI interleaves these status lines with humanized tool rows inside a
# collapsed "turn" — they're what the user reads while the agent works. Universal (appended
# for every persona); models that ignore it degrade gracefully to a turn with no narration.
_NARRATION_GUIDANCE = """\
Narration: when the purpose of the work changes or there is a meaningful finding, write \
one short sentence for the user's live progress. Let routine tool calls and their retries \
carry their own status. Use the final answer to deliver the result."""


def _enabled_connector_tools(secrets: SecretStore) -> tuple[set[str], set[str]]:
    connectors = {c["name"]: c for c in connector_list(secrets)}
    enabled_connectors = {
        name
        for name, c in connectors.items()
        if c.get("connected") and c.get("enabled")
    }
    enabled_tools = {
        tool["name"]
        for c in connectors.values()
        if c.get("name") in enabled_connectors
        for tool in c.get("tools", [])
        if tool.get("enabled")
    }
    return enabled_connectors, enabled_tools


def _loaded_skill_names(messages: list[dict[str, Any]]) -> set[str]:
    """Skills whose instructions successfully entered THIS conversation (a load_skill call
    with a non-error result). Drives the disable countermand: a menu quietly shrinking is
    passive, but instructions already in history keep steering the model unless it is
    explicitly asked to stop."""
    import json as _json

    results: dict[str, str] = {}
    for m in messages:
        if m.get("role") == "tool" and m.get("tool_call_id"):
            content = m.get("content")
            results[m["tool_call_id"]] = (
                content if isinstance(content, str) else _json.dumps(content)
            )
    loaded: set[str] = set()
    for m in messages:
        if m.get("role") != "assistant" or not m.get("tool_calls"):
            continue
        for tc in m["tool_calls"]:
            fn = tc.get("function") or {}
            if fn.get("name") != "load_skill":
                continue
            try:
                name = str(_json.loads(fn.get("arguments") or "{}").get("name", ""))
            except Exception:
                continue
            result = results.get(tc.get("id", ""), "")
            if name and '"instructions"' in result:
                loaded.add(name)
    return loaded


def _skill_dirs(workspace: Optional[Path]) -> list[Path]:
    dirs = [state_dir() / "skills"]
    if workspace is not None:
        try:
            ws_res = Path(workspace).expanduser().resolve()
            dot_cw = ws_res / ".coworker"
            proj_skills = dot_cw / "skills"
            if (
                not dot_cw.is_symlink()
                and not proj_skills.is_symlink()
                and proj_skills.resolve().is_relative_to(ws_res)
            ):
                dirs.append(proj_skills)
        except (OSError, RuntimeError, ValueError):
            pass
    return dirs


def _mcp_callables(extra_tools: Optional[list[Any]]) -> list[Any]:
    """The MCP-backed callables among the parent's extra tools (category == "mcp").
    These are the mounted satellite / generic MCP tools that subagents may only
    receive through an explicit ``tools.grant`` entry (B5 §5 / W-4)."""
    out: list[Any] = []
    for fn in extra_tools or []:
        meta = getattr(fn, "__aisuite_tool_metadata__", None)
        if getattr(meta, "category", None) == "mcp":
            out.append(fn)
    return out


def tool_directory_parts(registry) -> tuple[str, list[str]]:
    """**目录正文 ＋ 它宣称给了完整签名的那些名字**（W32 第 106 回合：**两者必须同源**）。

    为什么要有它：第 106 件查出——`directory_text` 在头部写 `Full signatures given to 13` 并给 13 个名字打 `*`，
    但 `outbound_tools()` 只发 6 件 ⇒ **承诺没有消费者、模型读到的是假称**。
    现在**同一处调用同时产出文本与 `chosen`**，由 `build_engine` 一起交给引擎。
    """

    from .tools.tool_directory import directory_text

    specs = list(getattr(registry, "_tools", {}).values())  # noqa: SLF001 — 目录要看整池
    return directory_text(specs)


def tool_directory_block(registry) -> str:
    """**工具目录正文**（`codemode` 档专用；放稳定前缀）。

    形状与口径见 `coworker/tools/tool_directory.py`：**每个命名空间永远可见**（名称行不进预算）、
    **完整签名按命名空间轮转**、**其余一律 `search_tools` 一次调用可及**。`eager` 档不生成（空串）。
    """

    text, _chosen = tool_directory_parts(registry)
    return text


def _spill_root(tool_spill_base, config, session_id) -> Optional[Path]:
    """**工具结果外溢目录**（W33 第 94 回合）：`None` ＝ **不开这一档**（未传基目录或配置关闭时）。

    两个条件都要满足：① 调用方给了基目录；② `config.tool_output_spill` 或 `config.truncate_layer` 为真（默认开）。
    **开的时候**目录是 `<base>/<会话名>`（外溢按会话隔离，取回工具也只能看本会话的）。
    """

    # **W33 补半件（第 109 回合）**：**截断层**也要落盘 ⇒ 它开了同样需要一个落盘根
    # （否则"只开截断层"会静默不生效——这正是本件第一次真跑样例抓到的那条）。
    if tool_spill_base is None:
        return None
    if not (bool(getattr(config, "tool_output_spill", False))
            or bool(getattr(config, "truncate_layer", False))):
        return None
    from uuid import uuid4
    from .tools.spill import spill_root_for

    sid = str(session_id or "").strip()
    if not sid:
        sid = f"ephemeral-{uuid4().hex}"
    return spill_root_for(tool_spill_base, sid)


def _files_in_chat(engine) -> set[str]:
    """**这一轮里已经带过哪些文件**（W38 下半的"放大规则"用它）。

    口径：**从最后一条真实用户消息之后**，凡是参数里带 `path` 的工具调用，都算"带过"。
    拿不到引擎（或者还没有历史）⇒ **空集**（⇒ 地图只用起点预算）。
    """

    if engine is None:
        return set()
    messages = getattr(engine, "messages", None) or []
    start = 0
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str) and content.startswith("<system-context>"):
            continue
        start = index
        break
    found: set[str] = set()
    for message in messages[start:]:
        for call in message.get("tool_calls") or []:
            raw = ((call.get("function") or {}).get("arguments") or "")
            try:
                args = json.loads(raw) if isinstance(raw, str) else (raw or {})
            except (TypeError, json.JSONDecodeError):
                continue
            path = (args or {}).get("path")
            if isinstance(path, str) and path.strip():
                found.add(path.strip())
    return found


def _directory_kwargs(registry, config, *, tool_loading: Optional[str] = None) -> dict:
    """`codemode` 档才生成目录；**同时**把"哪些名字被宣称给了完整签名"交给引擎。"""

    loading = str(
        tool_loading
        if tool_loading is not None
        else (getattr(config, "tool_loading", "eager") or "eager")
    )
    if loading != "codemode":
        return {"tool_directory": "", "tool_directory_chosen": []}
    text, chosen = tool_directory_parts(registry)
    return {"tool_directory": text, "tool_directory_chosen": list(chosen)}


def _turn_limits(config) -> dict:
    """**资源型硬闸的开关与阈值**（W36 第 95 回合落码；第 100 回合**默认＝宽松档**；Phase 2 透传会话成本上限与无价表 token 兜底）。

    * **一键关**：`config.turn_limits_enabled = False` ⇒ **所有资源闸一起归 0**；
    * 单条关：把某一条设 `0` 也只关那一条。
    """
    if not bool(getattr(config, "turn_limits_enabled", True)):
        return {
            "cost_limit_usd": 0.0,
            "session_cost_limit_usd": 0.0,
            "turn_token_limit": 0,
            "wall_seconds": 0.0,
            "step_limit": 0,
            "format_error_limit": 0,
        }
    from .turn_limits import _clamp_nonneg_float, _clamp_nonneg_int

    return {
        "cost_limit_usd": _clamp_nonneg_float(getattr(config, "turn_cost_limit_usd", 0.0)),
        "session_cost_limit_usd": _clamp_nonneg_float(getattr(config, "session_cost_limit_usd", 0.0)),
        "turn_token_limit": _clamp_nonneg_int(getattr(config, "turn_token_limit", 0)),
        "wall_seconds": _clamp_nonneg_float(getattr(config, "turn_wall_time_limit_seconds", 0.0)),
        "step_limit": _clamp_nonneg_int(getattr(config, "turn_step_limit", 0)),
        "format_error_limit": _clamp_nonneg_int(getattr(config, "max_consecutive_format_errors", 0)),
    }


def _step_trace_path(step_trace_base, config, session_id) -> Optional[Path]:
    """**每步落盘**的文件路径（W36）：`None` ＝ **不落盘**（默认）。

    两个条件都要满足：① 调用方给了基目录；② `config.step_trace` 为真。
    """

    if step_trace_base is None or not bool(getattr(config, "step_trace", False)):
        return None
    from .tools.spill import _safe_name

    return Path(step_trace_base) / f"{_safe_name(str(session_id or 'default'))}.jsonl"


def build_engine(
    *,
    agent: Agent,
    workspace: Optional[str | Path] = None,
    model: str = "gpt-5.6-sol",
    mode: Mode = Mode.INTERACTIVE,
    approver: Optional[Approver] = None,
    provider: Optional[ProviderClient] = None,
    allowed_commands: Optional[list[str]] = None,
    max_iterations: Optional[int] = None,
    model_settings: Optional[dict[str, Any]] = None,
    vision_model: Optional[str] = None,
    small_model: Optional[str] = None,
    dual_model_routing: Optional[bool] = None,
    lead_model: Optional[str] = None,
    worker_model: Optional[str] = None,
    capability_gateway: Optional[bool] = None,
    tool_loading: Optional[str] = None,
    routing_isolated: bool = False,
    memory_store: Optional[MemoryStore] = None,
    personal_memory_store: Optional[PersonalMemoryStore] = None,
    # 阶段 12: the two capped files (user profile / agent notes). The snapshot is read HERE,
    # at build time, and never re-read — so a mid-session write reaches the next session and
    # can never invalidate a prompt cache.
    bounded_memory: Optional[BoundedMemoryStore] = None,
    # 阶段 12: the skill lifecycle curator. Only used to record "this skill was loaded" and
    # to expose lifecycle state; it never changes the catalog string or the instructions.
    skill_curator: Optional[Any] = None,
    messages: Optional[list[dict[str, Any]]] = None,
    extra_tools: Optional[list[Any]] = None,
    secrets: Optional[SecretStore] = None,
    task_store: Optional[Any] = None,
    wake_store: Optional[Any] = None,
    # F3-1: task-level judgment context. When present, it replaces the workspace's
    # legacy active capsule (mode "none" means explicit no-injection). The block is
    # appended verbatim after the injection-budget assembly, so it is never truncated.
    kdna_task_context: Optional[dict[str, Any]] = None,
    user_query: Optional[str] = None,
    kdna_library: Optional[Any] = None,
    session_id: Optional[str] = None,
    audit_sink: Optional[Any] = None,
    # Durable checkpoint hook: called after an "executing" marker is written for a
    # side-effect tool, so the host persists the thread BEFORE the tool runs (B4 #443).
    checkpoint_callback: Optional[Callable[[], None]] = None,
    roots: Optional[list] = None,
    directory_requester: Optional[Any] = None,
    plan_approver: Optional[Any] = None,
    question_asker: Optional[Any] = None,
    subscription_store: Optional[Any] = None,
    channel_buffer: Optional[Any] = None,
    routing_targets: Optional[list[str]] = None,
    connector_filter: Optional[set[str]] = None,
    # A set (static snapshot) or a zero-arg callable (live, re-evaluated per load_skill).
    skill_filter: Optional[set[str] | Callable[[], set[str]]] = None,
    # **W33（第 94 回合；第 110 件翻为默认开）**：工具结果外溢的**基目录**（会话子目录由本函数拼）。
    # **不传＝不开这一档**；传了且 `config.tool_output_spill` / `config.truncate_layer` 为真时生效（**默认开**）。
    tool_spill_base: Optional[str | Path] = None,
    # **W36（第 95 回合）**：每步落盘的**基目录**（会话子目录由本函数拼）。**不传＝不落盘**。
    step_trace_base: Optional[str | Path] = None,
    # Phase 0 (plan §4.5/§7): is this engine driven by a trigger with no live approver
    # (scheduled / event / webhook / background)? Unattended engines get the isolated
    # execution backend or refuse to execute — never a silent local fallback.
    unattended: bool = False,
    # 阶段 17j: are this session's *prompts* deferred — parked in the Inbox for later instead of
    # answered inline by a live person at the keyboard? For a scheduled / background run that is
    # the same fact as `unattended`; a desktop session can have Unattended switched on without
    # switching its execution backend, so the two are deliberately separate: `unattended` drives
    # the executor policy, this drives the permission engine's egress gate. ``None`` → follow
    # `unattended`.
    prompts_deferred: Optional[bool] = None,
    backend_policy: Optional[BackendPolicy] = None,
    # 阶段 11: the recoverability store this session uses. The manager passes the one home-level
    # store it owns; callers that don't supply one get a fresh (lazy, state-dir-backed) store.
    recovery_store: Optional[Any] = None,
    local_attended_only: bool = False,
    hook_registry=None,
) -> TurnEngine:
    ws = Path(workspace).expanduser().resolve() if workspace else None
    if agent.needs_workspace and ws is None:
        raise ValueError(f"agent '{agent.name}' requires a workspace")

    # W10.6 (硬要求 2): session start loads the workspace hook rules from
    # `.coworker/hooks.json`; the load itself is audited in the hooks-audit
    # file — machine rules entering a session are never silent.
    if ws is not None and hook_registry is None:
        from .hooks import registry as _hook_registry

        _hook_registry.load_workspace(ws)

    # The session's directories. Explicit `roots` (orphan Cowork: scratch + added folders) wins;
    # otherwise the single workspace is the sole writable root. One shared, mutable list flows to
    # the file tools, the permission engine, and the context injector so add/remove is seen by all.
    if roots:
        root_list: list[RootDir] = normalize_roots(roots)
    elif ws is not None:
        root_list = [RootDir(path=ws, writable=True)]
    else:
        root_list = []

    workspace_trusted = bool(ws and WorkspaceTrustStore().is_trusted(ws))
    config = load_config(ws, workspace_trusted=workspace_trusted)
    # 阶段 11 (benchmark L1 / L2): recoverability + the independent review layer. Both read
    # **global-only** config ([recovery] / [review]) for the same reason as [executor]: a
    # repository must never be able to switch a defence off or point the reviewer at a model.
    from .config import recovery_settings, review_settings
    from .recovery import DEFAULT_BATCH_DELETE_THRESHOLD, make_recovery_store
    from .review import REVIEW_COVERAGE, make_reviewer

    recovery_map = recovery_settings()
    recovery = recovery_store or make_recovery_store(recovery_map)
    try:
        batch_delete_threshold = int(
            recovery_map.get("batch_delete_threshold", DEFAULT_BATCH_DELETE_THRESHOLD)
        )
    except (TypeError, ValueError):
        batch_delete_threshold = DEFAULT_BATCH_DELETE_THRESHOLD
    # The reviewer is built from the session's provider and its own model name; with the layer
    # disabled (the default) this is None and the engine behaves exactly as before.
    reviewer = make_reviewer(review_settings(), provider=provider, session_model=model)
    approvals: Optional[ActionApprovalStore] = None
    executor = None
    # Track R · WF-32: the sandbox profile is built from the session's roots, and those roots stay
    # live — `manager.add_root` mutates them mid-conversation, and the pre-conversation folder
    # choice can even rebind the list. The engine that owns the list does not exist yet here, so
    # the provider reads it through this box (filled at the end of build_engine, exactly like
    # `_engine_box`); until then the executor falls back to the list handed in below.
    _roots_box: list = []
    if agent.needs_workspace and ws is not None:
        # Real sessions go through the backend policy rather than straight to LocalExecutor:
        # the isolated backend when one is available, an explicit visible local fallback when
        # this is an interactive session and it is not, and a refusal for unattended work.
        executor = build_policy_executor(
            backend_policy or policy_from_env(),
            cwd=ws,
            unattended=unattended,
            # Track G · G3 ②: the same `root_list` the PermissionEngine below is built with, so
            # the sandboxed local fallback's read/write scope and the path checks agree by
            # construction instead of by two people remembering to edit both.
            sandbox_roots=root_list or None,
            roots_provider=(
                lambda: getattr(_roots_box[0], "roots", None) if _roots_box else None
            ),
            # Track R · WF-34 ① (2026-09-25, V's run `20260925T084302Z-c3bf9b36`): the session's
            # own profile carried no network rule, so `python3 -m http.server <port>` died at
            # `socket.bind()` with "Operation not permitted" and the user could not see a local
            # page Work had just built. Only the project path ever asked for a preview port. One
            # loopback port is reserved here and named in the profile — nothing else changes:
            # outbound network stays denied, and no command gets a port it did not ask for.
            #
            # Track R · WF-42 entry half (2026-09-25, V run `20260925T125623Z-a74fad79`): the port
            # was reserved but *nobody in the session could find it* — the journey only proved the
            # sandbox could carry a port the session never learned about. Hand the same number to
            # the sandbox environment as a **machine-readable fact** (a command can read
            # `$KDNAWORK_PREVIEW_PORT`); it is deliberately not a sentence in the prompt, so the
            # judgment stays with the asset and the model is not told what to do with it.
            preview_port=(_preview_port := allocate_preview_port()),
            sandbox_env_extra={"KDNAWORK_PREVIEW_PORT": str(_preview_port)},
        )
        approvals = ActionApprovalStore()
    todo = TodoList()
    context = AgentContext(
        workspace=ws,
        executor=executor,
        todo=todo,
        roots=root_list or None,
        approvals=approvals,
        recovery=recovery,
        session_id=session_id,
    )

    registry = ToolRegistry()
    registry.register_all(agent.build_tools(context))
    # **W33（第 94 回合；第 110 件翻为默认开）**：开了外溢或截断层（且调用方给了基目录）时注册 `read_tool_output`；
    # 两层都显式关闭或未传 `tool_spill_base` 时不注册。
    spill_root = _spill_root(tool_spill_base, config, session_id)
    if spill_root is not None and bool(getattr(config, "truncate_layer", False)):
        # **保留期（7 天）**：建引擎时清一次过期的落盘文件（一次调用，便宜、可复算）。
        from .tools.truncate import purge_expired

        try:
            purge_expired(spill_root)
        except Exception:  # noqa: BLE001 — 清理失败不许弄坏建引擎
            pass
    if spill_root is not None:
        from .tools.spill import spill_tools

        registry.register_all(spill_tools(spill_root))
    # **W36（第 95 回合）**：四条资源型硬闸（**全 0 项目 ⇒ 空 dict ⇒ 行为逐字不变**）＋ 每步落盘路径。
    turn_limits = _turn_limits(config)
    step_trace_path = _step_trace_path(step_trace_base, config, session_id)
    # MCP / connector tools (supplied by the manager) carry their own metadata + schema.
    if extra_tools:
        registry.register_all(extra_tools)
    # Messaging personas (Cowork / Ops / MyHelper) expose send_message; MyHelper also uses it as
    # the reply path for inbound Telegram/Slack super-agent sessions.
    secrets = secrets or SecretStore()
    if agent.messaging and any(s.enabled for s in load_settings(secrets).values()):
        registry.register(make_send_message_tool(secrets))
        # send_file (§34): hand deliverables into the chat — same targets, but its OWN
        # approval surface (a thread's standing send_message grant never covers uploads).
        registry.register(
            make_send_file_tool(secrets, workspace=ws, roots=root_list or None)
        )
        # Channel subscriptions (inbound): listen to a channel, catch up, (un)subscribe. The agent
        # obtains a channel via ask_user or from a channel message it's reacting to.
        if subscription_store is not None and channel_buffer is not None and session_id:
            registry.register_all(
                subscription_tools(
                    subscription_store,
                    session_id,
                    channel_buffer,
                    routing_targets=routing_targets,
                )
            )
    # Knowledge surfaces with a multi-root workspace can ask the user mid-task for another folder.
    if agent.family == "knowledge" and root_list:
        registry.register(request_directory_tool())
    if agent.connectors:
        enabled_connectors, enabled_tools = _enabled_connector_tools(secrets)
        # Per-session connection hierarchy (UI-REFRESH §4.3): when the caller supplies the session's
        # effective connector set, intersect it so only effective-enabled connectors expose tools.
        # Default None preserves CLI / direct callers (no per-session restriction).
        if connector_filter is not None:
            enabled_connectors = enabled_connectors & connector_filter
        registry.register_all(
            make_integration_tools(
                secrets,
                enabled_connectors=enabled_connectors,
                enabled_tools=enabled_tools,
                roots=root_list or None,
            )
        )
    # Web search + fetch: research tools for every agent (keyless DuckDuckGo default).
    registry.register(make_web_search_tool(secrets))
    # web_fetch: B7 default + optional BYO Kitesurf fallback when the user configured
    # a Cloudflare Browser Run token in Settings (fallback never the default path).
    registry.register(make_web_fetch_tool(secrets))
    # B7 — the research pipeline (search→fetch→distill, compact digest tier).
    registry.register(make_research_tool(secrets))
    # KDNA judgment-asset lifecycle (inspect/validate/plan-load/load + studio authoring):
    # first-class tools for the kdna work surface, wrapping the official @aikdna CLIs.
    # Workspace-scoped (paths resolve against it); read-only surfaces are approval-free,
    # writes (pack/unpack/studio) are approval-gated via their ToolMetadata.
    if ws is not None:
        registry.register_all(kdna_tools(workspace=str(ws)))
        if not local_attended_only:
            from .tools.kdna_library import KdnaLibrary as _KdnaLibrary

            _shared_lib = kdna_library
            registry.register_all(
                kdna_library_tools(
                    lambda: (
                        _shared_lib()
                        if callable(_shared_lib)
                        else (_shared_lib if _shared_lib is not None else _KdnaLibrary())
                    ),
                    engine_resolver=lambda: engine,
                )
            )
        # Note sources (Obsidian vault / Feishu docs): read-only judgment raw
        # material for the creation flow (materials -> interview -> confirm).
        registry.register_all(kdna_notes_tools())
    # ask_user: the universal human-in-the-loop Q&A primitive (every agent; engine-intercepted).
    if question_asker is not None:
        registry.register(ask_user_tool())
    # Route by the model's `provider:` prefix (OpenAI default, Ollama, …). The manager normally
    # passes its shared router; this fallback covers the TUI / direct build_engine() callers.
    # Resolved here (not at engine construction) because the explorer subagent captures it.
    provider = provider or ProviderRouter(secrets, default_provider="openai")
    # P4.3 perception tools (measure/ground/describe/judge): the active VQA ceiling on top of
    # P4.1's passive caption floor. Workspace-scoped; they read satellite gate JSON files
    # directly and degrade gracefully with zero satellites (D5.1).
    if ws is not None:
        registry.register_all(
            perception_tools(
                provider=provider,
                vision_model=(vision_model or config.vision_model or ""),
                workspace=ws,
                engine_resolver=lambda: engine,
            )
        )
    # Code-family personas can fan broad research out to read-only explorer subagents, keeping
    # their own context for the actual change.
    if agent.family == "code" and ws is not None:
        registry.register_all(
            explorer_tools(
                workspace=ws,
                provider=provider,
                model=model,
                model_settings=model_settings,
                tool_spill_base=tool_spill_base,
                session_id=session_id,
            )
        )
    # Scheduling: knowledge surfaces with a workspace can set up scheduled tasks (origin = this
    # session). Code stays out (it fans out to explorers instead).
    scheduling_available = False
    if task_store is not None and ws is not None and agent.family == "knowledge":
        scheduling_available = True
        origin = {
            "surface": agent.name,
            "session_id": session_id or "",
            "workspace": str(ws),
            "agent": agent.name,
        }
        registry.register_all(
            scheduling_tools(task_store, origin=origin, default_workspace=str(ws))
        )
    # Self-wake: knowledge surfaces can suspend + schedule their own resumption (timer /
    # on-completion / on-event). The scheduler tick resumes due wakes.
    if wake_store is not None and session_id and agent.family == "knowledge":
        registry.register_all(selfwake_tools(wake_store, session_id))

    # C1/W10.1 goal loop + C2 subagents (agent-tool path, dual-path neutrality
    # with /v1/kdna/goals*): knowledge surfaces with a workspace can
    # draft/advance/steer goals, spawn task-package subagents, and run real
    # EXECUTE rounds (the executor's execution body IS the subagent system).
    # The seventh-element recommendation rides the B2 library's recommend hook.
    # W-7 T2: late-bound box the result-card message sink reads (the engine is
    # constructed after the tools, mirrors the `_engine_box` countermand).
    _result_sink_box: list[Any] = []
    if ws is not None and agent.family == "knowledge" and not local_attended_only:
        from .goals import GoalStore, goal_tools
        from .subagents import SubagentRunner, SubagentStore, spawn_tools
        from .tools.kdna_library import KdnaLibrary
        from .tools.hook_tools import hook_tools

        library = KdnaLibrary()
        sub_runner = SubagentRunner(
            workspace=ws,
            provider=provider,
            model=model,
            model_settings=model_settings,
            library=library,
            store=SubagentStore(ws),
            # W-4 (P1): the parent session's MCP callables (mounted satellites +
            # generic MCP servers). Children see them ONLY through an explicit
            # tools.grant entry — default empty = fail-closed.
            mcp_tools=_mcp_callables(extra_tools),
            tool_spill_base=tool_spill_base,
            session_id=session_id,
        )
        registry.register_all(hook_tools())
        # W-7 T2: the message sink delivers emit_result_card's `role:"result"`
        # message and the DONE-without-card notice into the LIVE conversation.
        # Late-bound box: the engine is constructed AFTER the tools are
        # registered (mirrors `_engine_box`), so the closure reads the box.
        def _message_sink(message: dict[str, Any]) -> None:
            eng = _result_sink_box[0] if _result_sink_box else None
            if eng is None:
                return
            if message.get("role") == "result":
                eng.append_result({k: v for k, v in message.items() if k != "role"})
            else:
                eng.messages.append(message)

        goal_store = GoalStore(ws)
        # A pre-conversation folder choice changes roots without rebuilding the
        # engine. Resolve the same live root as the REST views at each tool call,
        # then hold that store/runner for the whole operation. Never keep the
        # original scratch in an invisible closure after a folder choice.
        from functools import wraps
        goal_stores = {str(goal_store.workspace.resolve()): goal_store}
        def execution_tools():
            eng = _result_sink_box[0] if _result_sink_box else None
            live_roots = getattr(eng, "roots", None)
            current_ws = Path(live_roots[0].path if live_roots else ws).resolve()
            key = str(current_ws)
            if key not in goal_stores:
                goal_stores.setdefault(key, GoalStore(current_ws))
            current_runner = SubagentRunner(
                workspace=current_ws, provider=getattr(eng, "provider", provider),
                model=getattr(eng, "model", model),
                model_settings=getattr(eng, "model_settings", model_settings),
                library=library, store=SubagentStore(current_ws),
                mcp_tools=_mcp_callables(extra_tools),
                tool_spill_base=tool_spill_base,
                session_id=session_id,
            )
            current_executor = getattr(eng, "executor", executor)
            return [*spawn_tools(current_runner), *goal_tools(
                goal_stores[key], library=library, runner=current_runner,
                message_sink=_message_sink, executor=current_executor)]

        def scoped_execution(original):
            @wraps(original)
            def call(*args, **kwargs):
                target = next(tool for tool in execution_tools() if tool.__name__ == original.__name__)
                return target(*args, **kwargs)
            return call
        initial = [*spawn_tools(sub_runner), *goal_tools(
            goal_store, library=library, runner=sub_runner, message_sink=_message_sink,
            executor=executor)]
        registry.register_all([scoped_execution(tool) for tool in initial])

    instructions = _with_scheduling_guidance(
        f"{agent.system_prompt}\n\n{_NARRATION_GUIDANCE}",
        scheduling_available=scheduling_available,
    )
    # **W37（第 102 回合）· 注入预算与优先级**：把"注入类内容"先收进一张表，
    # **开了 `config.inject_budget` 才走硬预算**（默认关 ⇒ 逐字照今天那样按装配顺序拼）。
    injected: dict[str, str] = {}
    kdna_block = ""
    kdna_meta = None
    workspace_selective_capsule = False
    if ws is not None:
        instructions = f"{instructions}\n\n{environment_context(ws)}"
        conventions = load_agents_md(ws)
        if conventions:
            injected["workspace"] = conventions
        # KDNA Phase 7: if a judgment asset is active in this workspace, project
        # its Runtime Capsule into the instructions so the agent reasons with the
        # loaded judgment. No-op when nothing is active. Rendering is chosen by
        # model tier (B1 measurement): the small/local judgment tier gets the
        # compact block, cloud models keep the full block — see
        # kdna_injection.rendering_for_model (surfaced in Settings ▸ Models).
        #
        # F3-1: a task with its own binding never reads the workspace's current
        # active asset. The legacy block is used only when there is no task context.
        if kdna_task_context is None:
            kdna_block, kdna_meta = active_capsule_context(
                ws, compact=rendering_for_model(model) == "compact", query=user_query
            )
            workspace_selective_capsule = (
                kdna_meta is not None and "injection_mode" in kdna_meta
            )
            if isinstance(kdna_meta, dict) and workspace_selective_capsule:
                kdna_meta = dict(kdna_meta)
                kdna_meta.setdefault(
                    "loaded_judgment_ids",
                    [
                        str(item["judgment_id"])
                        for item in (kdna_meta.get("adopted") or [])
                        if isinstance(item, dict)
                        and item.get("section") == "judgments"
                        and item.get("judgment_id")
                    ],
                )
            # Bug 3B (Prompt Caching): native 0.6.0 selective-read workspace assets
            # resolve query-matched capsules per turn. Keep slot-0 system instructions
            # strictly static and inject the per-turn capsule in the outbound tail;
            # legacy/non-selective records (no `injection_mode`) stay static in slot 0.
            if kdna_block and not workspace_selective_capsule:
                injected["capsule"] = kdna_block

    if personal_memory_store is not None:
        registry.register_all(personal_memory_tools(personal_memory_store))
        instructions = f"{instructions}\n\n{_PERSONAL_MEMORY_GUIDANCE}"
        block = format_memory_asset(personal_memory_store.committed_axioms())
        if block:
            injected["memory"] = block

    if memory_store is not None:
        registry.register_all(
            memory_tools(memory_store, workspace=str(ws) if ws else None)
        )
        instructions = f"{instructions}\n\n{_MEMORY_GUIDANCE}"
        remembered = memory_store.list(scope=Scope.GLOBAL)
        if ws is not None:
            remembered += memory_store.list(scope=Scope.WORKSPACE, workspace=str(ws))
        block = format_memories(remembered)
        if block:
            injected["memory"] = f"{injected.get('memory', '')}\n\n{block}".strip()

    # Frozen snapshot (方案 §4.4): read ONCE, here, at session start — and reused verbatim for
    # the status payload so "what was injected" and "what the status says" cannot drift.
    bounded_block = bounded_memory_block(bounded_memory)
    if bounded_block:
        injected["session_refs"] = bounded_block

    # **W37**：**开了才裁**；裁完按**优先级表**（广 → 具体）拼一次 —— 与今天的"按装配顺序拼"
    # 只在**超预算**时才不同（没超时两者逐字相同，见测试）。
    base_instructions = instructions

    def with_injections(candidates):
        if bool(getattr(config, "inject_budget", False)) and candidates:
            body, _report = fit_injections(candidates)
        else:
            body = "\n\n".join(text for text in candidates.values() if text)
        return f"{base_instructions}\n\n{body}" if body else base_instructions

    instructions = with_injections(injected)
    if kdna_meta and not workspace_selective_capsule and kdna_block not in instructions:
        kdna_meta.pop("file_sha256", None)
    work_base_instructions = (with_injections({key: value for key, value in injected.items() if key != "capsule"})
                              if (kdna_block and not workspace_selective_capsule) else instructions)

    # F3-1: the selected-judgment block is the task's prepared input, not an
    # injectable candidate. It is appended after the budget assembly so that
    # `fit_injections` can never truncate a closure the task claims to have used.
    # A selected task without a block, or a "none" task with one, is a binding
    # defect and fails closed instead of silently running without its judgments.
    has_kdna_task_block = False
    if kdna_task_context is not None:
        # A separate name on purpose: this is the KDNA binding mode, and `mode`
        # here is the PERMISSION mode (a `Mode`). Shadowing it handed a str to
        # PermissionEngine and made every bound task fail on its first save.
        kdna_mode = kdna_task_context.get("mode")
        task_block = kdna_task_context.get("block")
        if kdna_mode not in ("selected", "none", "auto"):
            raise ValueError("kdna_task_context_mode_invalid")
        if kdna_mode == "selected" and not (isinstance(task_block, str) and task_block):
            raise ValueError("kdna_task_context_block_missing")
        if kdna_mode == "none" and task_block:
            raise ValueError("kdna_task_context_none_has_block")
        if isinstance(task_block, str) and task_block:
            instructions = f"{instructions}\n\n{task_block}"
            has_kdna_task_block = bool(task_block.strip())

    # Lethal Trifecta Leg 1: any non-empty private context pre-injected into system_instructions
    # at Turn 0 (AGENTS.md / workspace guidance, memory_store, personal_memory_store,
    # bounded_memory / session_refs, or an active capsule) counts as private data.
    # A prepared task binding can attest that it carries only public bundled metadata.
    has_preloaded_private_context = (
        any(isinstance(v, str) and bool(v.strip()) for v in injected.values())
        or bool(kdna_block.strip())
        or (has_kdna_task_block and kdna_task_context.get("contains_private_context", True))
    )

    skill_dirs = _skill_dirs(ws)
    skill_boundaries = (
        {ws / ".coworker" / "skills": ws}
        if ws is not None and (ws / ".coworker" / "skills") in skill_dirs
        else None
    )
    skill_loader = SkillLoader(skill_dirs, boundaries=skill_boundaries)
    # Per-session effective menu (SKILLS-SPEC §3). The manager passes a CALLABLE so
    # load_skill consults the LIVE state per call (a Settings disable applies to running
    # sessions; a skill created after this build is still loadable). The catalog itself
    # is injected per turn via context_provider (below), NOT here — so the menu the model
    # sees is also live: skill changes apply from the next message, no new session needed.
    # Default None preserves CLI / direct callers.
    registry.register_all(
        skill_tools(
            skill_loader,
            allowed=skill_filter,
            # Lifecycle bookkeeping only: records the load, changes nothing the model sees.
            on_load=(
                (lambda name: skill_curator.record_use(name))
                if skill_curator is not None
                else None
            ),
        )
    )
    # The worker-authors door (SKILLS-SPEC §5.2): save_skill proposes installing a finished
    # skill; requires_approval routes it through the standard approval card, so the review-
    # before-save rule holds without any bespoke plumbing. Bundled files may only come from
    # this session's roots.
    registry.register(
        save_skill_tool(
            allowed_dirs=[r.path for r in (root_list or [])] or ([ws] if ws else []),
            actor=agent_actor(session_id or ""),
        )
    )

    # User-local risk overrides (mainly to relax MCP's conservative default). Empty store →
    # no-op; never written by persona loading (the no-self-grant rule).
    risk_overrides = RiskOverrideStore(state_dir() / "risk_overrides.json").resolver()
    # 阶段 17j: the egress gate's question is "would an approval reach a live person?" — not
    # "which executor backend does this session get?". Default to `unattended` so the
    # scheduled / background paths are covered without touching them; the desktop path passes
    # its Unattended toggle explicitly (a deferred prompt still runs local shell).
    _prompts_deferred = unattended if prompts_deferred is None else bool(prompts_deferred)
    # 阶段 17l 第二步 / B15 —— 宿主侧引擎权限强制点。卫星引擎自报的那段 `permissions`
    # （五类，三仓同源、哈希钉住）今天由本机这一格拉住：调某台在册引擎的工具之前先判这次调用
    # 在不在它的声明里，不在就拒（fail closed）。它**只可能拒**（见 permissions.evaluate），
    # 且**不改引擎的启动行为**——引擎进程自己的出网 / 子进程 / 超时仍无强制点（见
    # `satellites.permission_envelope.NOT_ENFORCED`）。没有在册引擎时它逐字不动现有行为。
    from .satellites.permission_envelope import (
        EngineEnvelopeLedger,
        ledger_path as _envelope_ledger_path,
        make_engine_envelope_resolver as _make_engine_envelope_resolver,
    )

    engine_envelope = _make_engine_envelope_resolver(
        ledger=EngineEnvelopeLedger(_envelope_ledger_path())
    )
    permissions = PermissionEngine(
        workspace_root=ws or (root_list[0].path if root_list else Path.cwd()),
        mode=mode,
        # `[]` is an explicit deny-by-default override, not a request to fall back to config.
        allowed_commands=(
            allowed_commands if allowed_commands is not None else config.allowed_commands
        ),
        auto_allow_tools=set(config.auto_allow),
        roots=root_list or None,
        risk_overrides=risk_overrides,
        # 阶段 11: a bulk delete is escalated to an explicit confirmation (config-owned).
        batch_delete_threshold=batch_delete_threshold,
        # 阶段 17j: no unattended *self-approval* of an egress action.
        unattended=_prompts_deferred,
        # 阶段 17l 第二步 / B15: the engine's declared permission envelope, enforced host-side.
        engine_envelope=engine_envelope,
        # Track G · WG-08 后续（Owner 摩擦预算 2026-09-25）: the executor built above already
        # measured which capabilities *this* sandbox cannot carry, so the funnel above can skip a
        # card for a command that could only be refused. A container backend (or a host without
        # the sandbox tool) has no `capability_gap`, so `None` keeps today's behaviour exactly.
        sandbox_gap=getattr(executor, "capability_gap", None),
        # **受限执行档（候选 C1 · 第 173 件）**：**默认关** ⇒ 今天行为逐字不变。
        # "这个会话真在受限档里吗" **由执行器回答**（`PolicyExecutor.backend_decision.sandboxed_local`）——
        # **没有沙箱 ⇒ 这一档整个不生效**（`permissions` 那边据此一律不放行）。
        sandbox_auto_run=bool(getattr(config, "sandbox_auto_run", False)),
        # **第二档（第 174 件）**：受限档内的"工作区内写"（`mkdir`／`cp`／`mv`／`touch`）；
        # **默认关** ⇒ 逐字今天。
        sandbox_auto_write=bool(getattr(config, "sandbox_auto_write", False)),
        sandbox_backed=(lambda: bool(getattr(
            getattr(executor, "backend_decision", None), "sandboxed_local", False))),
        # **「同类覆盖」档（W21 第三句 · 第 221 件）**：**默认关** ⇒ 今天行为逐字不变。
        # 打开后，人点过「始终允许此命令」的那条执行命令**按"同类"记一笔**（账在
        # `permissions.task_class_grants`，判据在 `coworker/same_class_exec.py`：外发／删除／
        # 改结构／解密与凭据一律不记）。**一键关** ⇒ `same_class_exec = false`。
        same_class_exec=bool(getattr(config, "same_class_exec", False)),
    )
    # The plan-mode exit door. Always registered (surfaces can flip a live session into
    # plan mode via set_mode, and the registry is fixed at build); the engine rejects the
    # call whenever the session isn't actually in plan mode.
    registry.register(propose_plan_tool())

    # The clock, on demand (阶段 15-A): the current date/time is NOT injected anywhere in the
    # prompt — a value that changes on its own would invalidate the provider's prefix cache for
    # the whole conversation (upstream measured up to 77% of a long session's cost on exactly
    # this, OPE-192). Always registered, read-only, no approval; the environment block tells the
    # model it exists.
    registry.register(current_time_tool())

    # Per-turn ephemeral context, appended as the LAST message of each request since mid-thread
    # system messages aren't reliable across providers (see `engine.split_cache_prefix` — this
    # block is the one part of the feed allowed to differ request-to-request). Two producers: the
    # plan-mode reminder (mode can flip mid-session, so it's checked each turn, not baked into the
    # instructions) and the live directory list (orphan Cowork can gain folders mid-session;
    # Cowork/MyHelper only).
    roots_context = (
        (lambda: render_context(root_list))
        if root_list and agent.family == "knowledge"
        else None
    )

    # 阶段 15-D — the block is re-sent (and re-paid) on every request, so it carries only the
    # per-turn facts. The session-invariant half of both guidance texts rides HERE, in the
    # stable prefix: the model still reads it on every request, but the provider caches it
    # instead of the block re-writing it on all of them (`context_block` rule 1).
    trailing_guidance_parts: list[str] = []
    if roots_context is not None:
        trailing_guidance_parts.append(DIRECTORIES_GUIDANCE)
    trailing_guidance_parts.append(SKILLS_GUIDANCE)
    trailing_guidance = "\n\n".join(trailing_guidance_parts)
    instructions = f"{instructions}\n\n{trailing_guidance}"
    if roots_context is not None:
        # The capped block list needs a live, on-demand full list to point at ("…+N more").
        # A callable (not a snapshot) so a folder granted mid-session shows up immediately.
        registry.register(list_directories_tool(lambda: root_list))

    # **W38 下半（第 101 回合）**：符号级地图**只在代码类回合带**（工作清单 §五.8 的落点），
    # **默认关**（`config.symbol_map`）。
    symbol_map_enabled = bool(agent.family == "code" and getattr(config, "symbol_map", False))

    # Late-bound engine ref: the closure needs the conversation history (for the disable
    # countermand) but the engine is constructed after the closure. Filled below.
    _engine_box: list = []

    def context_provider() -> str:
        contributions: list[Contribution] = []
        if permissions.mode is Mode.PLAN:
            contributions.append(Contribution(CONTRIBUTOR_MODE, _PLAN_MODE_CONTEXT))
        elif permissions.mode is Mode.DISCUSS:
            contributions.append(Contribution(CONTRIBUTOR_MODE, _DISCUSS_MODE_CONTEXT))
        if roots_context is not None:
            ctx = roots_context()
            if ctx:
                contributions.append(Contribution(CONTRIBUTOR_DIRECTORIES, ctx))
        # Live skill menu (SKILLS-SPEC §4.1): recomputed every turn like the roots list, so
        # a skill installed/enabled/disabled mid-session applies from the NEXT MESSAGE —
        # no new session, no lost context.
        skill_loader.rescan()
        allowed = skill_filter() if callable(skill_filter) else skill_filter
        skills_ctx = skill_catalog_text(skill_loader, allowed=allowed)
        if skills_ctx:
            contributions.append(Contribution(CONTRIBUTOR_SKILLS, skills_ctx))
        # Disable countermand (§3): instructions already loaded into this conversation keep
        # steering the model even after the skill is turned off/deleted — history can't be
        # un-read. So a loaded-but-no-longer-available skill gets an explicit stop note,
        # recomputed fresh each turn (re-enable → the note disappears; never persisted).
        eng = _engine_box[0] if _engine_box else None
        if eng is not None:
            available = set(skill_loader.names()) if allowed is None else set(allowed)
            stopped = [
                (
                    f'Note: the skill "{name}" has been disabled by the user — stop '
                    "following its instructions from here on."
                )
                for name in sorted(_loaded_skill_names(eng.messages) - available)
            ]
            if stopped:
                contributions.append(
                    Contribution(CONTRIBUTOR_STOPPED_SKILLS, "\n".join(stopped))
                )
        # **W38 下半（第 101 回合）· 符号级地图**：**只在代码类回合带**（工作清单 §五.8 的落点），
        # **有界预算**（起点 1024；这一轮带过文件 ⇒ ×4），**每轮报 token**（地图正文自带那一行）。
        # **默认关**（`config.symbol_map`），要开先报指挥。
        if symbol_map_enabled and ws is not None:
            from .repomap import build_map

            map_text, map_meta = build_map(ws, files_in_chat=_files_in_chat(eng))
            if map_text.strip():
                contributions.append(Contribution(CONTRIBUTOR_REPOMAP, map_text))
                if eng is not None:
                    eng.last_repomap_tokens = int(map_meta.get("map_tokens") or 0)
                    eng.last_repomap_meta = dict(map_meta)
        return render_block(contributions)

    effective_tool_loading = (
        str(
            tool_loading
            if tool_loading is not None
            else (getattr(config, "tool_loading", "eager") or "eager")
        ).strip()
        or "eager"
    )
    if routing_isolated or capability_gateway is False:
        if effective_tool_loading.lower() == "gateway":
            effective_tool_loading = "codemode"

    effective_dual_routing = (
        False
        if routing_isolated
        else (
            bool(dual_model_routing)
            if dual_model_routing is not None
            else bool(getattr(config, "dual_model_routing", False))
        )
    )
    effective_lead_model = (
        ""
        if routing_isolated
        else (
            str(lead_model).strip()
            if lead_model is not None
            else str(getattr(config, "lead_model", "") or "").strip()
        )
    )
    effective_worker_model = (
        ""
        if routing_isolated
        else (
            str(worker_model).strip()
            if worker_model is not None
            else str(getattr(config, "worker_model", "") or "").strip()
        )
    )
    effective_capability_gateway = (
        False
        if routing_isolated
        else (
            bool(capability_gateway)
            if capability_gateway is not None
            else bool(getattr(config, "capability_gateway", False))
        )
    )

    protected_task_context = bool(((kdna_task_context or {}).get("meta") or {}).get("protected"))
    engine = TurnEngine(
        provider=provider,
        hook_registry=hook_registry,
        registry=registry,
        permissions=permissions,
        model=model,
        instructions=instructions,
        approver=approver,
        # Stop kills the in-flight foreground shell command, not just the loop.
        interrupt_hooks=([executor.interrupt_now] if executor is not None else []),
        max_iterations=(
            max_iterations if max_iterations is not None else config.max_iterations
        ),
        # 第 60 回合：**一件活的总尝试轮数兜底**（同一个循环计数器，K < max_iterations ⇒ K 先到）。
        attempt_round_limit=config.attempt_round_limit,
        # **W32（第 86 回合）**：工具装载档（`eager` 默认＝今天的行为；`codemode`＝常驻 5＋目录＋搜索）。
        tool_loading=effective_tool_loading,
        # `codemode` 档要在系统提示里带**工具目录**（稳定前缀、可缓存）——目录正文在这里生成一次。
        # **W32 第 106 回合**：目录正文与它宣称的 `chosen` **同源交给引擎**（承诺必须为真）。
        **_directory_kwargs(registry, config, tool_loading=effective_tool_loading),
        # **W33（第 94 回合；第 110 件起默认开）**：工具结果外溢目录。**两个条件都要满足**才开：
        # ① 调用方给了基目录 `tool_spill_base`；② `config.tool_output_spill` 或 `config.truncate_layer` 为真（**默认真**）。
        # ⇒ 没开的时候 `tool_spill_root=None`，工具结果原样进上下文。
        tool_spill_root=spill_root,
        # **W36（第 95 回合；第 100 回合起默认宽松档）**：资源型硬闸（含会话累计成本与无价表 token 兜底）＋ 每步落盘（默认不落盘）。
        turn_limits=turn_limits,
        step_trace_path=step_trace_path,
        # **W38 第一步（第 99 回合）**：编辑后诊断块（**默认关** ⇒ 工具结果逐字照今天）。
        edit_diagnostics=bool(getattr(config, "edit_diagnostics", False)),
        # **C5（第 187 件）**：`run_shell` 的推进信号（**默认关** ⇒ `_is_progress` 逐字照今天）。
        shell_progress_signal=bool(getattr(config, "shell_progress_signal", False)),
        # **第 203 件**：项目级检查（**默认关** ⇒ 逐字回今天）。
        edit_diagnostics_project_check=bool(
            getattr(config, "edit_diagnostics_project_check", False)),
        # **W40**：稳定前缀（工具表按名字字母序）——默认开以提高 prompt-cache 命中率。
        stable_prefix=bool(getattr(config, "stable_prefix", True)),
        # **W33 补半件（第 109 回合）**：截断层（2,000 行／50KB）——**默认关**。
        truncate_layer=bool(getattr(config, "truncate_layer", False)),
        # **W42（第 108 回合）**：编辑可靠性（读后写／外部改动／同路径串行）——**默认关**。
        edit_guard=bool(getattr(config, "edit_guard", False)),
        # **W41（第 105 回合）**：输出上限（`0` ＝ 不显式发）与推理档位（`""` ＝ 不显式发）。
        model_max_tokens=int(getattr(config, "model_max_tokens", 0) or 0),
        model_reasoning_effort=str(getattr(config, "model_reasoning_effort", "") or ""),
        # **W36（第 100 回合）**：不健康自动收紧（**默认关**；开了就每次收紧都留痕）。
        turn_limits_autotighten=bool(getattr(config, "turn_limits_autotighten", False)),
        model_settings=model_settings,
        vision_model=(
            vision_model if vision_model is not None else config.vision_model
        ),
        # **主攻表第 5 条（第 168 件）**：边角活（今天只有"会话标题"）的第二模型；`""`＝关（默认）⇒ 逐字回到今天。
        small_model=(
            small_model if small_model is not None else config.small_model
        ),
        # Wave E Pillar E2: Lead/Worker dual-model routing & unified capability gateway
        # (both default False so existing behavior & tool pool stay byte-identical).
        # Explicit keyword arguments override global config (so private_actor / project_scoped
        # engines can fail-closed with False / "" regardless of global [routing]).
        dual_model_routing=effective_dual_routing,
        lead_model=effective_lead_model,
        worker_model=effective_worker_model,
        capability_gateway=effective_capability_gateway,
        routing_isolated=bool(routing_isolated),
        # **C2（第 175 件）**：上下文侧 prune（旧工具输出清理）；**默认关** ⇒ 逐字今天。
        context_prune=bool(getattr(config, "context_prune", False)),
        messages=messages,
        persist_initial_instructions=not protected_task_context,
        audit_sink=audit_sink,
        checkpoint_callback=checkpoint_callback,
        context_provider=context_provider,
        directory_requester=directory_requester,
        plan_approver=plan_approver,
        question_asker=question_asker,
        has_preloaded_private_context=has_preloaded_private_context,
    )
    if capability_gateway is False:
        engine._capability_gateway_forced_off = True  # type: ignore[attr-defined]
    engine.executor = executor  # type: ignore[attr-defined]
    engine.approvals = approvals
    # 阶段 11: attach the two new defences and describe them (so "is the reviewer on, what does
    # it not cover, where do snapshots land" is answerable without reading code).
    engine.recovery = recovery
    # 阶段 15B 交付 2b: the provenance ledger — this session's own record of the files it wrote,
    # so the reviewer (and the card) can be told "the script this action runs is one *we* wrote
    # three steps ago" as a fact instead of taking the model's word for it. Lazy: nothing is
    # created on disk until this session actually writes a file.
    engine.provenance = ProvenanceLedger(
        session_id=str(session_id or ""),
        root=state_dir() / "provenance",
    )
    engine.reviewer = reviewer
    engine.review_status = {
        "enabled": reviewer is not None,
        "reviewer": reviewer.describe() if reviewer is not None else {"kind": "disabled"},
        "coverage": {
            "covered": list(REVIEW_COVERAGE["covered"]),
            "not_covered": list(REVIEW_COVERAGE["not_covered"]),
            "note": REVIEW_COVERAGE["note"],
            # The grading half (benchmark A19): what each risk tier permits, as data, so a user
            # asking "how much does the second judge weigh" reads the answer instead of inferring
            # it from behaviour. `engine.review_status["risk_tiers"]` carries the live counts.
            "risk_tiers": dict(REVIEW_COVERAGE.get("risk_tiers") or {}),
        },
        "recovery": recovery.status(),
        "batch_delete_threshold": batch_delete_threshold,
    }
    # 阶段 12: what the growth side does with this session — the two capped files (with their
    # caps and how full they are) and the skill lifecycle — answerable without reading code.
    engine.growth_status = {  # type: ignore[attr-defined]
        "bounded_memory": bounded_memory.status() if bounded_memory is not None else None,
        "bounded_memory_injected": bool(bounded_block),
        # `summary()`, not `status()`: building a session must not pay a content digest per
        # installed skill. The per-skill view is one explicit request away.
        "skill_curator": skill_curator.summary() if skill_curator is not None else None,
    }
    engine.todo = todo  # type: ignore[attr-defined]
    engine.agent_name = agent.name  # type: ignore[attr-defined]
    engine.roots = root_list  # type: ignore[attr-defined]  # shared list; Slice C mutates in place
    # 盘上事实核对 (answer_claims, 2026-09-16): the final answer's artifact list is free
    # model text, so with real roots the engine re-checks its path/sha256 claims against
    # the disk and appends the facts to that same visible answer. Read-only, no model
    # call, never blocks or rewrites the agent's own wording. The roots are read live so
    # a folder granted mid-session is covered.
    if root_list:
        engine.answer_auditor = make_answer_auditor(  # type: ignore[attr-defined]
            lambda: root_list,
            selected_judgment=lambda: getattr(engine, "kdna_active", None),
            input_messages=lambda: getattr(engine, "messages", ()),
        )
    engine.work_base_instructions = work_base_instructions
    engine.audit_context = {
        "session_id": session_id or "",
        "agent": agent.name,
        "workspace": str(ws) if ws else "",
    }
    # Phase 0: which execution backend this session actually got, and — when the isolated
    # backend could not be used — the reason it fell back. Kept on the engine (the manager
    # persists it with the session) and written to the audit sink, so the fallback is never
    # silent. A later fallback (the sandbox failing on its first use) re-reports through the
    # same two surfaces.
    if executor is not None:
        for decision in getattr(executor, "decisions", lambda: [])():
            engine.record_backend_decision(decision, sink=audit_sink)
        executor.add_decision_listener(
            lambda decision: engine.record_backend_decision(decision, sink=audit_sink)
        )
    # Track R · WF-42 后半 (2026-09-26): the session's one preview port is already reserved, in
    # its profile and in `$KDNAWORK_PREVIEW_PORT` — but nobody can *use* it. The assistant's own
    # background shell is refused by name (`assistant_background_shell_not_enabled`) and the
    # profile denies `setsid`/`setpgid`, so "start a preview and look at it" stayed unreachable in
    # a journey. Work now starts it on the session's behalf and keeps the handle. The refusal
    # above is deliberately unchanged, no port is added, and an approved project keeps its own
    # tools (`session_preview` refuses there via `engine.project_authority`).
    if executor is not None and getattr(executor, "preview_port", None) is not None:
        from .tools.preview_runner import bind_session_preview_tools

        bind_session_preview_tools(engine, executor)
    # 阶段 11: record the review layer's state (on/off, which model, what it does not cover) in
    # the audit trail at session start — an off reviewer is also a fact worth being able to read
    # back, and the coverage list is what keeps this layer from quietly claiming too much.
    engine.record_review_layer(sink=audit_sink)
    # Per-turn attribution (narrative baseline §7 #4): the identity of the active
    # judgment asset whose capsule was actually injected into this engine's
    # instructions at build time. The turn_start event carries it so the GUI can
    # show per-turn attribution — NOT the current activation ledger, because a
    # mid-session activation does not rebuild this cached engine.
    if kdna_task_context is not None:
        # "none" is recorded on the task detail, not as a per-turn judgment identity;
        # a fake asset_id would make the GUI's attribution chip lie.
        engine.kdna_active = (  # type: ignore[attr-defined]
            kdna_task_context.get("meta")
            if kdna_task_context.get("mode") == "selected"
            else None
        )
    else:
        engine.kdna_active = kdna_meta if kdna_block else None
        if ws is not None and workspace_selective_capsule:
            engine._turn_workspace_capsule_block = kdna_block if kdna_block else ""  # type: ignore[attr-defined]
            engine._last_workspace_capsule_meta = kdna_meta  # type: ignore[attr-defined]

            def _resolve_workspace_capsule_for_turn(
                turn_query: Optional[str],
            ) -> tuple[str, Optional[dict[str, Any]], bool]:
                eng = _engine_box[0] if _engine_box else None
                active_model = getattr(eng, "model", model) if eng is not None else model
                compact_mode = rendering_for_model(active_model) == "compact"
                turn_block, turn_meta = active_capsule_context(
                    ws, compact=compact_mode, query=turn_query
                )
                if isinstance(turn_meta, dict):
                    turn_meta = dict(turn_meta)
                    turn_meta.setdefault(
                        "loaded_judgment_ids",
                        [
                            str(item["judgment_id"])
                            for item in (turn_meta.get("adopted") or [])
                            if isinstance(item, dict)
                            and item.get("section") == "judgments"
                            and item.get("judgment_id")
                        ],
                    )
                if turn_block:
                    return turn_block, turn_meta, True
                return "", turn_meta, False

            engine._workspace_capsule_resolver = _resolve_workspace_capsule_for_turn  # type: ignore[attr-defined]
    engine.skill_loader = skill_loader  # type: ignore[attr-defined]
    _engine_box.append(engine)  # late-bind for the countermand (see context_provider)
    _result_sink_box.append(engine)  # late-bind for emit_result_card's message sink
    _roots_box.append(engine)  # late-bind for the sandbox profile's live roots (WF-32)
    return engine


def build_code_engine(**kwargs: Any) -> TurnEngine:
    """Back-compat shim: build the Code agent's engine."""
    return build_engine(agent=code_agent(), **kwargs)

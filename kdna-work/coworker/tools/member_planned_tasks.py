"""Start one named, persisted plan task from its ordinary coordinator conversation."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import re
import threading
import time

from coworker.tools.schema import ToolMetadata, tool

from ..permissions import Decision, READ_ONLY_MODES
from ..projects import AssignmentStatus, ProjectError, TaskStatus
from ..projects.models import RoleKind
from .registry import ToolExecutionError, current_tool_cancellation, current_tool_execution

LIST_PLANNED_TASKS = "list_planned_project_tasks"
START_PLANNED_TASK = "start_planned_project_task"
JUDGMENT_SELECTION_REQUIRED = "project_planned_task_judgment_selection_required"
_START_KEYS = ("task_id", "expected_assignee", "expected_attempt")
_CLAIM_TIMEOUT = 10.0
_JUDGMENT_REQUEST = re.compile(
    r"(?<![a-z0-9_-])judgment:[a-z0-9_-]+"
    r"|(?:选择|使用|选用|采用|应用|绑定)\s*(?:指定的|某个|这条|本次的|已安装的)?\s*(?:KDNA\s*)?判断"
    r"|\b(?:use|using|choose|select|apply|with)\s+(?:(?:a|an|any|the|this|specific|installed)\s+){0,3}"
    r"(?:KDNA\s+)?judg(?:e)?ments?\b",
    re.IGNORECASE,
)
_JUDGMENT_SKIP = re.compile(
    r"(?:不(?:要|必)?\s*(?:用|使用|选用|选择|应用)|(?:无需|无须)\s*(?:用|使用|选择)|跳过)"
    r"\s*(?:任何|指定的)?\s*(?:KDNA\s*)?判断"
    r"|\b(?:without|skip|no|do not use|don't use)\s+(?:(?:a|any|the)\s+)?(?:KDNA\s+)?judg(?:e)?ments?\b",
    re.IGNORECASE,
)
_ASSET_USE_ZH_EXPLICIT = r"(?:根据|依据|参照|参考|遵循|按照|采用|使用)"
_ASSET_USE_ZH = rf"(?:{_ASSET_USE_ZH_EXPLICIT}|按|用)"
_ASSET_USE_EN = r"\b(?:according to|based on|using|use|apply|follow)\b"
_ASSET_CUE_OR_VERSION = re.compile(
    rf'{_ASSET_USE_ZH_EXPLICIT}|(?:按|用)(?=\s|[《「『“"])|{_ASSET_USE_EN}|最新版|[0-9]+\.[0-9]+',
    re.IGNORECASE,
)
_ASSET_USE = re.compile(
    rf"{_ASSET_USE_ZH}\s*(?:(?P<zh>最新版(?:本)?)\s*的?\s*)?$"
    rf"|{_ASSET_USE_EN}\s+(?:the\s+)?"
    r"(?:(?P<en>latest)\s+(?:(?:version|release)\s+)?of\s+)?$",
    re.IGNORECASE,
)
_ASSET_SKIP = re.compile(
    r"(?:不(?:要|必|再)?|别|勿|未|没有|无需|无须)\s*$|\b(?:not|never|without|no need to|don['’]t)\s*$",
    re.IGNORECASE,
)
_VERSION_HINT = re.compile(
    r"\s*(?:的\s*)?(?:[@(（]\s*)?(?:(?:版本|version)\s*)?[vV]?"
    r"([0-9]+(?:\.[0-9]+){1,2}(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?"
    r"(?:\+[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?)(?![A-Za-z0-9_+-]|\.[A-Za-z0-9])",
    re.IGNORECASE,
)
_LATEST_HINT = re.compile(r"\s*(?:的\s*)?(?:最新版(?:本)?|latest(?:\s+(?:version|release))?\b)", re.IGNORECASE)
_TITLE_LINK = re.compile(r"\s*(?:$|[,，。；;！？!?的里中内所]|(?:来|进行|完成|开展))")
_TITLE_QUOTES = (("《", "》"), ("「", "」"), ("『", "』"), ("“", "”"), ('"', '"'))


def _plan_refusal(service, project, task):
    if task is None or task.project_id != project.id or task.followup or task.assistant_request_id:
        return "project_planned_task_unavailable"
    if task.status != TaskStatus.QUEUED.value:
        return "project_planned_task_not_queued"
    member = project.agent(task.assignee)
    if member is None or member.archived or not any(
        row.agent_id == member.id and row.status == AssignmentStatus.ACTIVE.value
        for row in project.assignments
    ):
        return "project_planned_task_assignee_inactive"
    if member.kind == RoleKind.REVIEWER.value or any(
        role.id == task.role_id and role.kind == RoleKind.REVIEWER.value for role in project.roles
    ):
        return "project_review_source_required"
    if member.id == project.coordinator_agent_id:
        return "project_planned_task_member_busy"
    if service.blocked_by(project, task) is not None:
        return "project_planned_task_blocked"
    return ""


def _attempt(task):
    return task.runs[-1].get("session_id") if task.runs else ""


def _mentions_label(text, label):
    label = label.strip()
    if not label:
        return False
    # Chinese labels can touch surrounding prose. ASCII names and titles
    # must not match inside a longer word such as Ann in Anna.
    word_char = r"[A-Za-z0-9_-]"
    before = rf"(?<!{word_char})" if re.fullmatch(word_char, label[0]) else ""
    after = rf"(?!{word_char})" if re.fullmatch(word_char, label[-1]) else ""
    return re.search(before + re.escape(label) + after, text) is not None


def _user_selected_task(service, project, task, text):
    identifiers = set(re.findall(r"[A-Za-z0-9_-]+", text))
    named_ids = {row.id for row in project.tasks} & identifiers
    if named_ids:
        return named_ids == {task.id}

    # Complete titles and roster names are coordinates only when they label
    # a unique target in this project. No file paths or partial titles enter.
    titles = {row.id for row in project.tasks if not row.followup and _mentions_label(text, row.title)}
    active = {row.agent_id for row in project.assignments if row.status == AssignmentStatus.ACTIVE.value}
    members = {member.id for member in project.agents if member.id in active and not member.archived
               and member.id != project.coordinator_agent_id and _mentions_label(text, member.name)}
    if titles:
        return titles == {task.id} and (not members or members == {task.assignee})
    candidates = [row for row in project.tasks if not _plan_refusal(service, project, row)]
    if members:
        return len(members) == 1 and {row.id for row in candidates if row.assignee in members} == {task.id}
    return len(candidates) == 1


def _asset_request(text, library):
    titles = {}
    for entry in library.assets(include_hidden=False):
        if entry.get("protected") or entry.get("requires_decryption"):
            continue
        title, version = entry.get("title"), entry.get("version")
        if not all(isinstance(value, str) and value.strip() for value in (title, version)):
            continue
        titles.setdefault(title.strip(), set()).add(version)

    references = set()
    skipped = False
    for title, installed_versions in titles.items():
        name = re.escape(title)
        quoted = "|".join(f"{left}{name}{right}" for left, right in _TITLE_QUOTES)
        names = re.compile(rf"(?P<quoted>{quoted})|{name}", re.IGNORECASE)
        spaced_title = re.fullmatch(r"[A-Za-z0-9_]", title[-1]) is not None
        for match in names.finditer(text):
            before, after = text[:match.start()], text[match.end():]
            is_quoted = bool(match.group("quoted"))
            cue = _ASSET_USE.search(before)
            if cue and _ASSET_SKIP.search(before[:cue.start()]):
                skipped = True
                continue
            typed_version = _VERSION_HINT.match(after)
            version = typed_version[1] if typed_version else ""
            latest = bool(_LATEST_HINT.match(after) or (cue and (cue["zh"] or cue["en"])))
            named_as_basis = cue and (is_quoted or version or latest
                                      or _TITLE_LINK.match(after)
                                      or (spaced_title and re.match(r"\s", after)))
            old_exact_reference = version in installed_versions and (is_quoted or not before.strip())
            if named_as_basis or old_exact_reference:
                mode = "exact" if version else "latest" if latest else "choose"
                references.add((title, mode, version))
    # The current picker asks for one asset. Keep the choice open if the turn
    # names multiple assets or conflicting versions.
    if len(references) != 1:
        return bool(references), skipped, None
    title, mode, version = references.pop()
    reference = {"title": title, "version_mode": mode}
    if version:
        reference["version"] = version
    return True, skipped, reference


def _judgment_request(text, proposed, get_library):
    clauses = re.split(r"[,，。；;！？!?\n]", text)
    ordinary_clauses = [clause for clause in clauses if not _JUDGMENT_SKIP.search(clause)]
    generic_request = any(_JUDGMENT_REQUEST.search(clause) for clause in ordinary_clauses)
    if len(ordinary_clauses) != len(clauses):
        return generic_request, None
    if not _ASSET_CUE_OR_VERSION.search(text):
        return generic_request or proposed, None
    named_request, skipped, reference = _asset_request(text, get_library())
    return named_request or generic_request or (proposed and not skipped), reference


def bind_member_planned_task_tools(manager, engine, session_id):
    registry, bound = engine.registry, {}
    authority_lock = threading.Lock()
    confirmed = None
    launched_turn = ""
    judgment_turn = ""
    judgment_reference = None

    def judgment_needed(anchor, proposed=False):
        nonlocal judgment_turn, judgment_reference
        with authority_lock:
            if judgment_turn == anchor["source_turn_id"]:
                return True
            required, reference = _judgment_request(anchor["text"], proposed, manager.kdna_library)
            if not required:
                return False
            # Removing a matching index entry cannot unlock a card already
            # shown for this turn. The picker still reads the current library.
            judgment_turn = anchor["source_turn_id"]
            judgment_reference = reference
            return True

    def source(name, *, executing=False):
        spec = registry.get(name)
        if spec is None or spec.func is not bound.get(name):
            raise ProjectError("project_plan_coordinator_context_required")
        if executing:
            execution = current_tool_execution.get()
            if not execution or execution[0] is not registry or execution[1] is not spec:
                raise ProjectError("project_plan_coordinator_context_required")
        if (manager._engines.get(session_id) is not engine or engine._cancel.is_set()
                or getattr(engine, "assistant_permit", None) is not None
                or getattr(engine, "project_permit", None) is not None
                or manager.unattended.is_unattended(session_id)
                or not manager._project_tool_allowed(session_id, name, registry.names())):
            raise ProjectError("project_plan_coordinator_context_required")
        anchor = manager._member_task_supplement_source(session_id, engine)
        service = manager.project_service()
        project = service.store.get(anchor["project_id"])
        if project.assistant_origin is not None or project.coordinator_agent_id != anchor["member_id"]:
            raise ProjectError("project_plan_coordinator_context_required")
        return anchor, service, project

    def planned_judgment_reference():
        try:
            anchor, _, _ = source(START_PLANNED_TASK)
        except (ProjectError, OSError, ValueError):
            return None
        with authority_lock:
            if judgment_reference and judgment_turn == anchor["source_turn_id"]:
                return dict(judgment_reference)
        return None

    def check_target(service, project, task, target):
        reason = _plan_refusal(service, project, task)
        if reason:
            raise ProjectError(reason)
        _, assignee, attempt = target
        if task.assignee != assignee:
            raise ProjectError("project_planned_task_assignee_changed")
        observed_attempt = _attempt(task)
        if not isinstance(observed_attempt, str) or (task.runs and not observed_attempt) or observed_attempt != attempt:
            raise ProjectError("project_planned_task_attempt_changed")

    def inspect_start(arguments, *, executing=False):
        anchor, service, project = source(START_PLANNED_TASK, executing=executing)
        if engine.permissions.mode in READ_ONLY_MODES:
            raise ProjectError("project_planned_task_read_only")
        if (set(arguments) - {*_START_KEYS, "choose_judgment"}
                or any(not isinstance(arguments.get(key), str) for key in _START_KEYS)
                or not isinstance(arguments.get("choose_judgment", False), bool)):
            raise ProjectError("project_planned_task_selection_required")
        target = tuple(arguments[key] for key in _START_KEYS)
        task = project.task(target[0])
        check_target(service, project, task, target)
        with authority_lock:
            if launched_turn == anchor["source_turn_id"]:
                raise ProjectError("project_planned_task_already_launched_this_turn")
        if not _user_selected_task(service, project, task, anchor["text"]):
            raise ProjectError("project_planned_task_user_selection_required")
        needs_judgment = judgment_needed(anchor, arguments.get("choose_judgment", False))
        return anchor, project, task, target, needs_judgment

    def list_planned_project_tasks(limit: int = 10, offset: int = 0):
        try:
            _, service, project = source(LIST_PLANNED_TASKS, executing=True)
            rows = [task for task in project.tasks if task.status == TaskStatus.QUEUED.value
                    and not task.followup and not task.assistant_request_id]
            result = []
            for task in rows[offset:offset + limit]:
                reason = _plan_refusal(service, project, task)
                blocker = service.blocked_by(project, task)
                member = project.agent(task.assignee)
                result.append({"task_id": task.id, "title": task.title[:200], "status": task.status,
                    "assignee": task.assignee, "assignee_name": member.name[:120] if member else "",
                    "expected_attempt": _attempt(task), "startable": not reason,
                    "reason": reason, "blocked_by": blocker.id if blocker else None})
            return {"tasks": result, "next_offset": offset + limit if offset + limit < len(rows) else None}
        except (ProjectError, OSError, ValueError) as exc:
            raise _tool_refusal(exc) from exc

    def start_planned_project_task(task_id: str, expected_assignee: str, expected_attempt: str,
                                   choose_judgment: bool = False):
        nonlocal confirmed, launched_turn
        arguments = dict(task_id=task_id, expected_assignee=expected_assignee, expected_attempt=expected_attempt,
                         choose_judgment=choose_judgment)
        try:
            anchor, project, _, target, needs_judgment = inspect_start(arguments, executing=True)
            if needs_judgment:
                raise ProjectError(JUDGMENT_SELECTION_REQUIRED)
            with authority_lock:
                if confirmed != (anchor["source_turn_id"], target):
                    raise ProjectError("project_planned_task_one_confirmation_required")
                confirmed = None
                launched_turn = anchor["source_turn_id"]
            loop = manager._event_loop
            cancelled = current_tool_cancellation.get()
            if loop is None or not loop.is_running() or cancelled is None:
                raise ProjectError("project_planned_task_live_runtime_required")
            try:
                on_loop = asyncio.get_running_loop() is loop
            except RuntimeError:
                on_loop = False
            if on_loop:
                raise ProjectError("project_planned_task_worker_thread_required")

            async def claim_once():
                claimed = loop.create_future()

                def before_claim(current, stored_task):
                    current_anchor, service, _ = source(START_PLANNED_TASK)
                    if (cancelled() or current_anchor != anchor or current.id != project.id
                            or current.coordinator_agent_id != anchor["member_id"]):
                        raise ProjectError("project_plan_coordinator_context_changed")
                    check_target(service, current, stored_task, target)
                    if not _user_selected_task(service, current, stored_task, current_anchor["text"]):
                        raise ProjectError("project_planned_task_user_selection_required")
                    if judgment_needed(current_anchor):
                        raise ProjectError(JUDGMENT_SELECTION_REQUIRED)

                # The new attempt gets its own runtime context. The host callback
                # still checks the exact initiating tool and turn before claim.
                job = contextvars.Context().run(
                    asyncio.create_task,
                    manager.run_project_task(project.id, task_id, frm=anchor["member_id"],
                                             _planned_start=(before_claim, claimed.set_result)),
                )
                manager._track_project_job(job)
                try:
                    await asyncio.wait({job, claimed}, return_when=asyncio.FIRST_COMPLETED)
                    if claimed.done():
                        return {"started": True, "project_id": project.id, "task_id": task_id,
                                "assignee": expected_assignee, "attempt": claimed.result()}
                    result = job.result()
                    raise ProjectError(result.get("error") or "project_planned_task_not_claimed")
                finally:
                    if not claimed.done() and not job.done():
                        job.cancel()

            operation = claim_once()
            try:
                future = asyncio.run_coroutine_threadsafe(operation, loop)
            except RuntimeError:
                operation.close()
                raise ProjectError("project_planned_task_live_runtime_required") from None
            deadline = time.monotonic() + _CLAIM_TIMEOUT
            while True:
                try:
                    return future.result(timeout=.05)
                except concurrent.futures.TimeoutError:
                    if cancelled() or time.monotonic() >= deadline:
                        future.cancel()
                        raise ToolExecutionError({"error": "project_planned_task_claim_unconfirmed",
                                                  "outcome": "inspect_plan_before_retry"})
        except (ProjectError, OSError, ValueError) as exc:
            raise _tool_refusal(exc) from exc

    # Preserve every existing refusal. A policy allow still needs an explicit,
    # one-time answer for this exact task in this one coordinator turn.
    evaluate = engine.permissions.evaluate

    def evaluate_planned_start(name, arguments, metadata=None):
        decision = evaluate(name, arguments, metadata)
        if name != START_PLANNED_TASK or (not decision.allowed and not decision.needs_user):
            return decision
        try:
            _, project, task, _, needs_judgment = inspect_start(arguments)
            if needs_judgment:
                return Decision(False, JUDGMENT_SELECTION_REQUIRED, needs_user=True)
            member = project.agent(task.assignee)
            return Decision(False, f"确认让 {member.name[:120]} 启动已计划任务《{task.title[:200]}》？", needs_user=True)
        except (ProjectError, OSError, ValueError) as exc:
            return Decision(False, _tool_refusal(exc).payload["error"])

    def confirm_planned_start(arguments):
        nonlocal confirmed
        try:
            anchor, _, _, target, needs_judgment = inspect_start(arguments)
            if needs_judgment:
                return False
            with authority_lock:
                confirmed = (anchor["source_turn_id"], target)
            return True
        except (ProjectError, OSError, ValueError):
            return False

    declarations = [
        (list_planned_project_tasks, False,
         "Read the named queued tasks of this conversation's project. Use the exact task_id, assignee, "
         "and expected_attempt. A unique complete task title or employee name can identify a task in the "
         "user's message. If the choice is ambiguous, show the titles and IDs and ask the user to choose "
         "one. A blocked review needs "
         "the project's existing source-bound review action on a registered author version.",
         {"limit": {"type": "integer", "minimum": 1, "maximum": 20},
          "offset": {"type": "integer", "minimum": 0, "maximum": 10000}}, []),
        (start_planned_project_task, True,
         "Propose a one-time confirmation to start exactly one named queued plan task for its recorded "
         "assignee. Pass the exact coordinates from the task list, including an empty expected_attempt "
         "for a task without prior runs. Set choose_judgment=true if the user asks for KDNA judgment "
         "input for this task. This opens the task's existing selection step; the user must choose the "
         "asset, version and judgment. A denied proposal is not permission to run it elsewhere. "
         "The returned attempt is a durable start receipt, not a result "
         "or review. Use this for the user's explicit existing-task request, never for an ad hoc request.",
         {"task_id": {"type": "string", "minLength": 1},
          "expected_assignee": {"type": "string", "minLength": 1},
          "expected_attempt": {"type": "string"},
          "choose_judgment": {"type": "boolean"}}, list(_START_KEYS)),
    ]
    for func, mutation, description, properties, required in declarations:
        wrapped = tool(func, metadata=ToolMetadata(category="project" if mutation else "search",
            risk_level="high" if mutation else "low", requires_approval=mutation,
            capabilities=["write"] if mutation else ["read"]))
        schema = {"type": "function", "function": {"name": func.__name__, "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required,
                           "additionalProperties": False}}}
        registry.register(wrapped, schema=schema)
        bound[func.__name__] = wrapped
    engine._turn_tool_loads.update(bound)
    engine.permissions.evaluate = evaluate_planned_start
    engine.confirm_planned_start = confirm_planned_start
    engine.planned_judgment_reference = planned_judgment_reference


def _tool_refusal(exc):
    if isinstance(exc, ProjectError):
        return ToolExecutionError({"error": str(exc)})
    return ToolExecutionError({"error": "project_planned_task_unavailable"})

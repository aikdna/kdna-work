"""Host-bound ordinary member tools for explicit task-scoped user quotations."""
from coworker.tools.schema import ToolMetadata, tool

from ..projects import ProjectError
from .registry import ToolExecutionError, current_tool_execution


def bind_member_task_supplement_tools(manager, engine, session_id):
    if not manager._is_member_conversation(session_id):
        return
    registry, bound = engine.registry, {}

    def guard(name):
        execution = current_tool_execution.get()
        if (not execution or execution[0] is not registry or execution[1] is not registry.get(name)
                or execution[1].func is not bound.get(name) or manager._engines.get(session_id) is not engine
                or getattr(engine, "assistant_permit", None) is not None
                or getattr(engine, "project_permit", None) is not None
                or manager.unattended.is_unattended(session_id)
                or engine._cancel.is_set()
                or not manager._project_tool_allowed(session_id, name, registry.names())):
            raise ProjectError("task_supplement_member_context_required")
        return manager._member_task_supplement_source(session_id, engine)

    def list_member_tasks(limit: int = 10, offset: int = 0):
        try:
            source = guard("list_member_tasks")
            if type(limit) is not int or not 1 <= limit <= 20 or type(offset) is not int or not 0 <= offset <= 10000:
                raise ProjectError("task_supplement_page_invalid")
            project = manager.project_service().store.get(source["project_id"])
            rows = [task for task in project.tasks if task.assignee == source["member_id"]
                    and task.status == "queued" and not task.followup]
            return {"tasks": [{"task_id": task.id, "title": task.title[:200], "status": task.status}
                              for task in rows[offset:offset + limit]],
                    "next_offset": offset + limit if offset + limit < len(rows) else None}
        except (ProjectError, OSError, ValueError) as exc:
            raise ToolExecutionError({"error": str(exc) if isinstance(exc, ProjectError)
                                      else "task_supplement_unavailable"}) from exc

    def record_task_supplement(target_task_id: str, quote: str):
        try:
            source = guard("record_task_supplement")
            result = manager.project_service().record_task_supplement(
                source["project_id"], target_task_id, source["member_id"], quote,
                source_check=lambda: guard("record_task_supplement"))
            if not result["idempotent"]:
                manager.notify_data_changed("projects")
            return result
        except (ProjectError, OSError, ValueError) as exc:
            raise ToolExecutionError({"error": str(exc) if isinstance(exc, ProjectError)
                                      else "task_supplement_unavailable"}) from exc

    declarations = [
        (list_member_tasks, False, "List only this contact member's queued ordinary tasks. "
         "Read only; never starts work or returns another member's task text.",
         {"limit": {"type": "integer", "minimum": 1, "maximum": 20},
          "offset": {"type": "integer", "minimum": 0, "maximum": 10000}}, []),
        (record_task_supplement, True, "Associate one explicit requirement from the current plain-text user turn "
         "with a selected queued task. quote must be a unique verbatim contiguous excerpt of that turn. "
         "Exclude private notes and unrelated requirements. Keeps its original provenance and follows that exact task "
         "after handoff. Never starts work, changes instructions or grants permissions. "
         "Framed skill/attachment/connector input is unsupported; ask for a plain-text supplement instead.",
         {"target_task_id": {"type": "string", "minLength": 1},
          "quote": {"type": "string", "minLength": 1, "maxLength": 4000}}, ["target_task_id", "quote"]),
    ]
    for func, mutation, description, properties, required in declarations:
        wrapped = tool(func, metadata=ToolMetadata(category="project" if mutation else "search",
            risk_level="low", requires_approval=False, capabilities=["write"] if mutation else ["read"]))
        wrapped.__coworker_schema__ = {"type": "function", "function": {"name": func.__name__,
            "description": description, "parameters": {"type": "object", "properties": properties,
                                                       "required": required, "additionalProperties": False}}}
        bound[func.__name__] = wrapped
        registry.register(wrapped)

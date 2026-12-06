"""Direct messages bound to an active project member and its exact attempt."""
from coworker.tools.schema import ToolMetadata, tool

from ..projects import ProjectError
from .registry import ToolExecutionError, current_tool_execution


def bind_project_conversation(manager, engine, run):
    runtime = manager.assistant_project_runtime
    registered = {}

    def current(name):
        entry = engine.registry.get(name)
        execution = current_tool_execution.get()
        if (entry is None or not execution or execution[:2] != (engine.registry, entry)
                or entry.func is not registered.get(name) or manager._engines.get(run.session_id) is not engine):
            raise ToolExecutionError({"error": "project_conversation_context_required"})
        return runtime.check(run, run.session_id)

    def read_project_conversation():
        project = current("read_project_conversation")
        return {
            "members": [{"id": member.id, "name": member.name, "role": member.role}
                        for member in project.agents if not member.archived],
            "coordinator": project.coordinator_agent_id,
            "messages": [message.to_dict() for message in runtime.direct_messages(project, run.member_id)[-12:]],
        }

    def send_project_message(member_id, message, request_key, reply_to=""):
        name = "send_project_message"
        try:
            receipt = runtime.post_message(run.project_id, frm=run.member_id, to=member_id,
                body=message, reply_to=reply_to, request_key=request_key, task_id=run.task_id,
                source_attempt=run.session_id, authorize=lambda: current(name))
        except ProjectError as exc:
            raise ToolExecutionError({"error": str(exc)}) from exc
        return {"ok": True, "message_id": receipt.id, "delivery": "project_conversation"}

    for fn, description, properties, required in (
        (read_project_conversation, "Read your directed project messages and current teammates.", {}, []),
        (send_project_message,
         "Send a short internal update or question to a teammate, your project lead, or the super assistant "
         "(recipient 'assistant'). Reply using a real message ID from your project conversation. "
         "Messages do not start jobs, change permissions, or deliver files externally.",
         {"member_id": {"type": "string", "minLength": 1, "maxLength": 96},
          "message": {"type": "string", "minLength": 1, "maxLength": 4000},
          "request_key": {"type": "string", "pattern": "^[A-Za-z0-9_-]{8,80}$"},
          "reply_to": {"type": "string", "maxLength": 64}}, ["member_id", "message", "request_key"]),
    ):
        wrapped = tool(fn, metadata=ToolMetadata(category="project", risk_level="low", requires_approval=False,
                       capabilities=["write"] if fn is send_project_message else ["read"]))
        wrapped.__coworker_schema__ = {"type": "function", "function": {
            "name": fn.__name__, "description": description, "parameters": {
                "type": "object", "properties": properties, "required": required, "additionalProperties": False}}}
        registered[fn.__name__] = wrapped
        engine.registry.register(wrapped)
        engine._turn_tool_loads.add(fn.__name__)

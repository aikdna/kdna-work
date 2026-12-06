import asyncio

from coworker.tools import schema as ai

from coworker.engine import ApprovalOutcome, TurnEngine
from coworker.events import EventType
from coworker.permissions import PermissionEngine
from coworker.providers import ToolCall
from coworker.tools.registry import ToolRegistry


def engine_at(root, approver=None):
    registry = ToolRegistry()
    def delegate_project_task(title: str):
        return {"created": title}
    delegate_project_task.__aisuite_tool_metadata__ = ai.ToolMetadata(
        name="delegate_project_task", category="project", requires_approval=True)
    registry.register(delegate_project_task)
    return TurnEngine(provider=None, registry=registry, permissions=PermissionEngine(root),
                      model="test", approver=approver)


def test_tool_name_grant_cannot_authorize_a_project(tmp_path):
    async def always(request):
        return ApprovalOutcome.ALWAYS_TOOL
    engine = engine_at(tmp_path, always)
    call = ToolCall(id="project-a", name="delegate_project_task", arguments={"title": "A"})
    async def run():
        return [event async for event in engine._authorize(call)]
    events = asyncio.run(run())
    assert events[-1] is False
    finished = next(event for event in events if getattr(event, "type", None) == EventType.TOOL_FINISHED)
    assert finished.data["tool_call_id"] == "project-a"
    assert finished.data["reason"] == "project_scope_requires_one_explicit_approval"
    assert not engine.permissions.session_allow_tools


def test_same_name_calls_keep_distinct_lifecycle_ids(tmp_path):
    async def once(request):
        return ApprovalOutcome.ONCE
    engine = engine_at(tmp_path, once)
    calls = [ToolCall(id="project-"+suffix, name="delegate_project_task", arguments={"title":suffix})
             for suffix in ("a", "b")]
    async def run():
        return [event async for event in engine._handle_bound_tool_calls(calls)]
    events = asyncio.run(run())
    for kind in (EventType.TOOL_PROPOSED, EventType.TOOL_STARTED, EventType.TOOL_FINISHED):
        assert [event.data["tool_call_id"] for event in events if event.type == kind] == ["project-a", "project-b"]


def test_structured_failure_is_not_a_success_and_document_text_is_not_a_failure(tmp_path):
    engine = engine_at(tmp_path)
    def browser_open_url():
        return {"error": "refusing to fetch 127.0.0.1: loopback"}
    def read_document():
        return {"content": '{"error":"this is the document"}', "data": {"error": "stored data"}}
    def inspect_failed_job():
        return {"status": "failed", "job_id": "old-job"}
    for fn in (browser_open_url, read_document, inspect_failed_job):
        engine.registry.register(fn)
    for name, expected in (("browser_open_url", "error"), ("read_document", "ok"), ("inspect_failed_job", "ok")):
        result, status = engine._execute_bound_sync(ToolCall(id=name, name=name, arguments={}))
        assert status == expected

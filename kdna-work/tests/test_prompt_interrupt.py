"""Explicit user stop retires prompts; task cancellation still permits restart."""

import asyncio

import pytest

from coworker.engine import ApprovalOutcome
from coworker.inbox import InboxStore
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server.manager import SessionManager


class ScriptedProvider(ProviderClient):
    def __init__(self, turns=()):
        self.turns = list(turns)

    def complete(self, **kwargs):
        return self.turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


def manager_engine(tmp_path, **kwargs):
    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / "state",
                             provider=ScriptedProvider())
    engine = manager.get_engine("session", workspace=str(tmp_path), **kwargs)
    engine.compaction_settings = lambda: {"enabled": False}
    return manager, engine


@pytest.mark.parametrize("kind", ["approval", "question", "directory", "plan"])
def test_explicit_stop_retires_only_own_pending_interactions(tmp_path, kind):
    manager, engine = manager_engine(tmp_path)
    item = manager.inbox.add("session", kind, "waiting")
    other = manager.inbox.add("other", kind, "other")
    notification = manager.inbox.add_notification("session", "keep")
    resolved = manager.inbox.add("session", kind, "already answered")
    manager.inbox.resolve(resolved.id, "original answer")
    executor_calls = []
    engine._interrupt_hooks.append(lambda: executor_calls.append("stop"))
    assert manager.get_engine("session") is engine
    engine.request_interrupt()
    assert manager.inbox.get(item.id).state == "resolved"
    assert "interrupt" in manager.inbox.get(item.id).resolution
    assert manager.inbox.get(other.id).state == "pending"
    assert manager.inbox.get(notification.id).state == "pending"
    assert manager.inbox.get(resolved.id).resolution == "original answer"
    assert executor_calls == ["stop"]
    assert InboxStore(manager.inbox.path).get(item.id).state == "resolved"


@pytest.mark.parametrize("timing", ["before", "scheduled"])
def test_stop_before_waiter_starts_does_not_create_prompt(tmp_path, timing):
    manager, engine = manager_engine(tmp_path)

    async def scenario():
        started = []

        async def prompt():
            started.append(True)
            item = manager.inbox.add_approval("session", "late")
            return await manager.inbox.wait(item.id)

        if timing == "before":
            engine.request_interrupt()
        else:
            asyncio.get_running_loop().call_soon(engine.request_interrupt)
        result = await engine._interruptible(prompt(), "stopped")
        assert result == "stopped"
        assert started == []
        assert manager.inbox.pending("session") == []

    asyncio.run(scenario())


def test_stop_wins_simultaneous_always_approval_without_grant(tmp_path):
    holder = {}

    async def approve(request):
        holder["engine"].request_interrupt()
        return ApprovalOutcome.ALWAYS_TOOL

    manager, engine = manager_engine(tmp_path, approver=approve)
    holder["engine"] = engine
    target = tmp_path / "never.txt"
    engine.provider = ScriptedProvider([AssistantTurn(tool_calls=[
        ToolCall(id="write", name="write_file", arguments={"path": str(target), "content": "no"})
    ], finish_reason="tool_calls")])

    async def scenario():
        return [event async for event in engine.run("write")]

    asyncio.run(scenario())
    assert not target.exists()
    assert "write_file" not in engine.permissions.session_allow_tools


def test_stopped_task_approval_cannot_mint_standing_rule(tmp_path, monkeypatch):
    manager, engine = manager_engine(tmp_path)
    minted = []
    monkeypatch.setattr(manager, "mint_task_rule", lambda *args: minted.append(args))
    from coworker.engine import PermissionRequest
    engine.request_interrupt()
    result = manager.approval_outcome("always_task", PermissionRequest("write_file", {}, None, "test"),
                                      "session")
    assert result is ApprovalOutcome.DENY
    assert minted == []


def test_plain_task_cancel_keeps_durable_prompt_pending(tmp_path):
    manager, engine = manager_engine(tmp_path)

    async def scenario():
        started = asyncio.Event()

        async def prompt():
            item = manager.inbox.add_approval("session", "restore me", tool_call_id="call")
            started.set()
            return await manager.inbox.wait(item.id)

        task = asyncio.create_task(engine._interruptible(prompt(), "stopped"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        pending = manager.inbox.pending("session")
        assert len(pending) == 1
        restored = InboxStore(manager.inbox.path)
        assert restored.get(pending[0].id).state == "pending"
        assert restored.resolve(pending[0].id, "allow")
        assert await restored.wait(pending[0].id) == "allow"

    asyncio.run(scenario())

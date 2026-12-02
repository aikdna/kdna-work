"""930 交付完整性 — a refused registration says *why* and *what to do next* (F3).

2026-09-30, the real journey: two turns in a row failed to register a delivery and the person
saw only "这轮工作记录已保留，但成果尚未完成登记；请先检查交付文件。" — no code, no file, no
next step. The model could not read it either (`notice` messages never reach a provider), so the
only way out was the user spelling out the fix on the third turn.

**What is asserted here**: the visible notice retains the failure code, declared file and
recoverable guidance. The same failed host request can still read that guidance after reload
or restore (test_delivery_hint_turn_930.py). A new independent host request receives the old
outcome only as explicitly historical facts, without inheriting its remediation. The real
7eedf4b2 journey superseded the old cross-turn "rewrite the file" expectation: it contradicted
the new user's instruction to preserve the originals.
"""

from __future__ import annotations

from pathlib import Path

from coworker.providers import AssistantTurn, ToolCall

from test_project_delivery_lifecycle import scripted, send, setup_chat  # noqa: F401
from test_project_member_conversations import direct_member  # noqa: F401


def _notices(engine) -> list[dict]:
    return [m for m in engine.messages if m.get("kind") == "project_delivery"]


def _system_context(provider) -> str:
    """Every `<system-context>` block the model was sent, newest last."""
    blocks = []
    for request in provider.inputs:
        for message in request:
            content = str(message.get("content") or "")
            if message.get("role") == "user" and content.startswith("<system-context>"):
                blocks.append(content)
    return "\n".join(blocks)


def test_a_refused_registration_names_the_code_the_file_and_the_next_step(direct_member):
    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    workspace = Path(manager.session_store.load(sid).workspace)
    (workspace / "old.md").write_text("unrelated old file", encoding="utf-8")

    scripted(provider, [AssistantTurn(text="[Result](artifact:old.md)", finish_reason="stop")])
    send(client, sid)

    (notice,) = _notices(engine)
    assert notice["code"] == "delivery_write_evidence_missing"
    assert notice["failure_files"] == ["old.md"]
    assert "delivery_write_evidence_missing" in notice["text"]
    assert "old.md" in notice["text"]
    assert "写入文件" in notice["text"]          # the concrete next step, not just "check the file"
    assert "尚未完成登记" in notice["text"]      # the sentence the surface already showed stays
    assert manager.project_service().store.get(pid).artifacts == []


def test_the_next_turn_lets_the_employee_read_the_reason(direct_member):
    """A new request can read historical failure facts, without inheriting old actions."""
    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    workspace = Path(manager.session_store.load(sid).workspace)
    (workspace / "old.md").write_text("unrelated old file", encoding="utf-8")

    scripted(provider, [AssistantTurn(text="[Result](artifact:old.md)", finish_reason="stop")])
    send(client, sid)
    assert not any("delivery_write_evidence_missing" in str(m.get("content") or "")
                   for m in engine.messages if m.get("role") != "notice"), "notice leaked to the feed"
    (notice,) = _notices(engine)

    scripted(provider, [AssistantTurn(text="好的，我会按这次要求处理。", finish_reason="stop")])
    send(client, sid, receipt=False)

    context = _system_context(provider)
    assert "delivery_write_evidence_missing" in context
    assert "old.md" in context
    assert "仅是上一轮结果，不是本轮改写要求" in context
    assert notice["failure_guidance"] not in context


def test_a_registered_turn_leaves_no_stale_hint_behind(direct_member):
    """Positive control: once a later turn registers, the reminder stops."""
    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    workspace = Path(manager.session_store.load(sid).workspace)
    (workspace / "old.md").write_text("unrelated old file", encoding="utf-8")

    scripted(provider, [AssistantTurn(text="[Result](artifact:old.md)", finish_reason="stop")])
    send(client, sid)

    scripted(provider, [
        AssistantTurn(tool_calls=[ToolCall(id="w1", name="write_file",
                                          arguments={"path": "note.md", "content": "finally"})]),
        AssistantTurn(text="[Deliverable](artifact:note.md)", finish_reason="stop"),
    ])
    send(client, sid, receipt=False)
    assert len(manager.project_service().store.get(pid).artifacts) == 1

    provider.inputs.clear()
    scripted(provider, [AssistantTurn(text="还有什么要改？", finish_reason="stop")])
    send(client, sid, receipt=False)
    assert "delivery_write_evidence_missing" not in _system_context(provider)


def test_failure_guidance_is_pure_and_names_the_worst_case_code():
    """The table lives next to the codes; an unknown code still yields a usable sentence."""
    from coworker.projects.delivery import failure_guidance  # 修前不存在 ⇒ 这条本身就是红

    assert "写入文件" in failure_guidance("delivery_write_evidence_missing", ["/tmp/a.md", "/tmp/b.md"])
    assert "a.md" in failure_guidance("delivery_write_evidence_missing", ["/tmp/a.md"])
    unknown = failure_guidance("delivery_some_new_code", [])
    assert "delivery_some_new_code" in unknown

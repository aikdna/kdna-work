"""Real local TurnEngine transport with an explicitly synthetic, input-sensitive model.

This proves the approved experience reaches execution and rollback removes it;
it does not measure a real model's learning or real customer quality.
"""
import asyncio
import json
from pathlib import Path

import pytest

from coworker.projects import MemoryLayer, ProjectError
from coworker.projects.models import SCHEMA_VERSION
from stub_model_server import StubModelServer
from test_project_task_execution import _boot_manager, _no_provider_credentials


LEARNED = "每篇末尾增加一个蓝鲸观察问题"
PRIVATE = "项目甲内部客户代号紫铜松鼠"


def _project(service, workspace, title, *, owner="owner", domain="课程讲稿"):
    project = service.start_project(title, owner=owner, workspace=str(workspace))
    service.plan_roles(project.id, [{"id": "script", "title": "讲稿"}])
    member = service.add_member(project.id, name="写手", role_id="script", domain=domain,
                                by="user")["agent"]
    return project, member


def _task(service, project, member):
    return service.dispatch(project.id, frm=project.coordinator_agent_id, to=member.id,
                            title="写一份新的课程讲稿", instructions="请生成讲稿。",
                            criteria=["正文存在"])["task"]


def _run(manager, project, task):
    result = asyncio.run(manager.run_project_task(project.id, task.id))
    assert result["ok"], result
    return result


def _fixture(tmp_path, stub, *, target="personal_memory"):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    manager = _boot_manager(tmp_path, stub, workspace=workspace)
    manager.employees.create({"id": "r-script", "name": "写手", "persona": "cowork",
                              "model": "openai:chosen-resident-model", "domain": "课程讲稿",
                              "role": "script", "skills": ["原有技能"]})
    service = manager.project_service()
    a, writer = _project(service, workspace, "甲")
    task = _task(service, a, writer)
    _run(manager, a, task)
    service.review(a.id, task.id, reviewer=a.coordinator_agent_id, verdict="accept")
    proposal = service.propose_promotion(a.id, agent_id=writer.id, task_id=task.id,
                                        content=LEARNED, target=target)
    service.remember(a.id, layer=MemoryLayer.PROJECT.value, content=PRIVATE, agent_id=writer.id)
    return manager, service, workspace, a, writer, proposal


def _input(payload):
    return json.dumps(payload["messages"], ensure_ascii=False)


@pytest.mark.parametrize("target", ["personal_memory", "skill_library"])
def test_confirmed_new_experience_changes_input_and_output_and_rollback_removes_it(tmp_path, target):
    def reply(payload):
        return "正文。蓝鲸观察问题：你注意到了什么？" if LEARNED in _input(payload) else "正文。"

    with StubModelServer(reply=reply) as stub:
        manager, service, ws, a, writer, proposal = _fixture(tmp_path, stub, target=target)
        b, consumer = _project(service, ws, "乙")
        assert consumer.resident_ref == writer.resident_ref == "r-script"
        assert LEARNED not in str(consumer.charter.to_dict())  # absent from initial skills

        # Negative control: the SAME task requirement without approval lacks the benefit.
        before = _run(manager, b, _task(service, b, consumer))
        assert "蓝鲸观察问题" not in Path(before["artifact"]).read_text()
        assert LEARNED not in _input(stub.requests[-1]["body"])

        service.decide_promotion_proposal(a.id, proposal.id, decision="accept", decided_by="user")
        active = service.store.get(a.id).skill_versions[0]
        after = _run(manager, b, _task(service, b, consumer))
        request = stub.requests[-1]["body"]
        assert request["model"] == "chosen-resident-model"
        assert LEARNED in _input(request) and PRIVATE not in _input(request)
        assert "原有技能" in _input(request) and consumer.id in _input(request)
        assert "蓝鲸观察问题" in Path(after["artifact"]).read_text()
        record = manager.session_store.load(after["session_id"])
        assert record.employee_id == "r-script"
        assert service.store.get(b.id).memories == []  # live read, no stale cloned memory

        # A declined/unconfirmed proposal must not remain active, even with its version.
        original = service.store.get(a.id)
        changed = service.store.get(a.id)
        changed.promotions[0].status = "declined"
        service.store.save(changed)
        assert service.execution_context(b.id, consumer.id)["experiences"] == []
        service.store.save(original)

        service.rollback_skill_version(a.id, skill=active.skill, version=active.version)
        revoked = _run(manager, b, _task(service, b, consumer))
        assert LEARNED not in _input(stub.requests[-1]["body"])
        assert "蓝鲸观察问题" not in Path(revoked["artifact"]).read_text()
        assert len({before["session_id"], after["session_id"], revoked["session_id"]}) == 3
        assert Path(after["artifact"]).is_file()  # prior output and audit survive revocation
        assert service.store.get(a.id).skill_versions[0].reason == LEARNED


@pytest.mark.parametrize("mutation", ["owner", "domain", "identity", "deleted_memory"])
def test_experience_scope_is_checked_at_consumption(tmp_path, mutation):
    with StubModelServer() as stub:
        manager, service, ws, a, writer, proposal = _fixture(tmp_path, stub)
        service.decide_promotion_proposal(a.id, proposal.id, decision="accept", decided_by="user")
        b, consumer = _project(service, ws, "乙")
        assert service.execution_context(b.id, consumer.id)["experiences"]
        project = service.store.get(b.id)
        if mutation == "owner":
            project.owner = "someone-else"
        elif mutation == "domain":
            project.agent(consumer.id).charter.domain = "财务"
        elif mutation == "identity":
            project.agent(consumer.id).resident_ref = "r-other"
        else:
            source = service.store.get(a.id)
            source.memories = [m for m in source.memories if not m.promoted_from]
            service.store.save(source)
        service.store.save(project)
        assert service.execution_context(b.id, consumer.id)["experiences"] == []


def test_promotion_decision_is_idempotent_and_cannot_reenable_rollback(tmp_path):
    with StubModelServer() as stub:
        manager, service, ws, a, writer, proposal = _fixture(tmp_path, stub)
        for _ in range(2):
            service.decide_promotion_proposal(a.id, proposal.id, decision="accept", decided_by="user")
        assert len(service.store.get(a.id).skill_versions) == 1
        version = service.store.get(a.id).skill_versions[0]
        service.rollback_skill_version(a.id, skill=version.skill, version=version.version)
        service.decide_promotion_proposal(a.id, proposal.id, decision="accept", decided_by="user")
        assert service.execution_context(a.id, writer.id)["experiences"] == []
        with pytest.raises(ProjectError, match="不可改写"):
            service.decide_promotion_proposal(a.id, proposal.id, decision="decline", decided_by="user")


def test_legacy_unbound_versions_are_readable_but_not_executable(tmp_path):
    with StubModelServer() as stub:
        manager, service, ws, a, writer, proposal = _fixture(tmp_path, stub)
        path = service.store.path_for(a.id)
        raw = json.loads(path.read_text())
        raw["schema_version"] = 2
        raw["skill_versions"] = [{"skill": "课程讲稿", "version": 1, "reason": LEARNED,
                                  "source_project": a.id}]
        path.write_text(json.dumps(raw))
        assert service.store.get(a.id).schema_version == SCHEMA_VERSION
        assert service.execution_context(a.id, writer.id)["experiences"] == []


def test_project_permission_narrowing_is_live_and_cannot_be_overridden_by_auto(tmp_path):
    with StubModelServer() as stub:
        manager, service, ws, a, writer, proposal = _fixture(tmp_path, stub)
        b, consumer = _project(service, ws, "乙")
        manager.employees.update("r-script", {"permission_mode": "auto"})
        run = _run(manager, b, _task(service, b, consumer))
        engine = manager._engines[run["session_id"]]
        spec = engine.registry.get("write_file")
        args = {"path": str(ws / "untouched.txt"), "content": "example"}
        assert engine.permissions.evaluate("write_file", args, spec.metadata).allowed
        changed = service.store.get(b.id)
        changed.agent(consumer.id).permissions = ["read_file"]
        changed.agent(consumer.id).charter.can = ["read_file"]
        changed.agent(consumer.id).charter.cannot = ["write_file", "run_shell"]
        service.store.save(changed)
        engine.permissions.allow_tool_for_session("write_file")
        denied = engine.permissions.evaluate("write_file", args, spec.metadata)
        assert not denied.allowed and not denied.needs_user
        assert denied.engine_envelope == "project_permission_refused"
        assert engine.permissions.evaluate("read_file", {"path": str(ws / "input.txt")},
                                           engine.registry.get("read_file").metadata).allowed
        del manager._engines[run["session_id"]]
        rebuilt = manager.get_engine(run["session_id"])
        assert not rebuilt.permissions.evaluate("write_file", args, spec.metadata).allowed
        assert not (ws / "untouched.txt").exists()


def test_project_reopen_never_injects_or_writes_unscoped_personal_memory(tmp_path):
    with StubModelServer() as stub:
        manager, service, ws, a, writer, proposal = _fixture(tmp_path, stub)
        run = _run(manager, a, _task(service, a, writer))
        engine = manager._engines[run["session_id"]]
        manager.bounded_memory.file("notes").append("GLOBAL_PRIVATE_TEST_SENTINEL")
        assert "remember" not in engine.registry.names()
        assert engine.compaction_observer is None
        del manager._engines[run["session_id"]]
        rebuilt = manager.get_engine(run["session_id"])
        assert "GLOBAL_PRIVATE_TEST_SENTINEL" not in rebuilt.system_instructions
        assert "remember" not in rebuilt.registry.names()
        assert rebuilt.compaction_observer is None


def test_archived_project_never_calls_provider(tmp_path):
    with StubModelServer() as stub:
        manager, service, ws, a, writer, proposal = _fixture(tmp_path, stub)
        task = _task(service, a, writer)
        service.archive_project(a.id)
        calls = len(stub.requests)
        result = asyncio.run(manager.run_project_task(a.id, task.id))
        assert not result["ok"] and not result["run_once"]
        assert "已归档" in result["error"]
        assert len(stub.requests) == calls

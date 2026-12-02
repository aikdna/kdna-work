"""M1 工程链：一整讲课程从计划到可用成果 + 判据复查的**工程链**验证。

判据（合成素材，如实标注——真实素材/真人验收待 M1-6）：

* course-development 模板 apply → 6 个排队任务（体系/逐讲/讲稿/PPT/素材/审校）；
* 每个**任务**接到真实执行器跑一轮（StubModelServer，loopback 真模型端点）→ REPORTED，
  产物是工作区里的真实文件；
* `evaluate_task` 用判据库把这件活的判据在**真实产物文件**上逐条复算（可机检，
  非模型裁决）——合成讲稿内容满足既有机检判据时 ``all_passed``；
* 复查红线：工作的人不能是唯一检查者 —— 由**另一个岗位**（审校）accept。

这证明的是 **B5 确认→apply→真实执行→判据复查→验收** 的整条链在一个对象模型里能跑通；
每件活的人话质量/审美不是本单判据（由 M1-6 真人验收）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from stub_model_server import StubModelServer  # noqa: E402

from coworker.projects import (  # noqa: E402
    PlaybookService,
    PlanStore,
    ProjectStore,
    TaskStatus,
)
from coworker.server.manager import SessionManager  # noqa: E402

STUB_MODEL_ID = "openai:stub-model"

#: 判据含义见 criteria.py：c-lesson-duration 认 "时长：N 分钟"；c-no-placeholder 要求
#: 没有 "TODO"/"占位"。合成讲稿要同时满足这些可机检判据，才能证明判据真的在跑。
SCRIPT_REPLY = (
    "# 第 1 讲：AI 基础介绍\n"
    "时长：10 分钟\n"
    "- 什么是 AI：机器模拟人类的认知过程\n"
    "- 为什么现在重要：数据与算力齐备\n"
    "- 本讲目标：听懂 AI 的边界\n"
)


@pytest.fixture(autouse=True)
def _no_provider_credentials(monkeypatch):
    from coworker.providers.registry import provider_descriptors

    for descriptor in provider_descriptors():
        env_key = getattr(descriptor, "env_key", None)
        if env_key:
            monkeypatch.delenv(env_key, raising=False)


def _boot(tmp_path, stub, *, workspace: Path) -> SessionManager:
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    os.environ["COWORKER_STATE_DIR"] = str(state)
    (state / "prefs.json").write_text(
        json.dumps(
            {
                "default_model": STUB_MODEL_ID,
                "scratch_base": str(tmp_path / "sessions"),
                "onboarding": {"completed": True},
            }
        ),
        encoding="utf-8",
    )
    (state / "secrets.json").write_text(
        json.dumps(
            {
                "provider:openai": {
                    "type": "api_key",
                    "api_key": "stub-key",
                    "base_url": stub.base_url,
                }
            }
        ),
        encoding="utf-8",
    )
    return SessionManager(data_dir=state, workspace=str(workspace))


def test_one_lesson_pipeline_executes_and_criteria_review_closes_loop(tmp_path):
    with StubModelServer(reply=SCRIPT_REPLY) as stub:
        workspace = tmp_path / "ws"
        workspace.mkdir(parents=True, exist_ok=True)
        manager = _boot(tmp_path, stub, workspace=workspace)
        service = manager.project_service()
        playbook = PlaybookService(service, PlanStore(manager.data_dir / "plans"))

        draft = playbook.draft(
            "制作一讲《AI 基础介绍》课程，含讲稿与课件",
            workspace=str(workspace),
            owner="owner",
        )
        playbook.confirm(draft.id, approved_by="user")
        applied = playbook.apply(draft.id)
        project = applied["project"]
        tasks = [project.task(t) for t in applied["tasks"]]
        assert len(tasks) == 6
        assert all(t.status == TaskStatus.QUEUED.value for t in tasks)

        # ── 每个任务接到真实执行器跑一轮（stub 模型真端点）──
        for task in tasks:
            out = asyncio.run(
                manager.run_project_task(
                    project.id, task.id, frm=project.coordinator_agent_id
                )
            )
            assert out["ok"] is True and out["status"] == "reported", out

        fresh = service.store.get(project.id)
        assert all(t.status == TaskStatus.REPORTED.value for t in fresh.tasks)
        assert len([a for a in fresh.artifacts if a.task_id]) == 6, "六件活各有真实产物"

        # ── 判据库在真实产物上复算：讲稿任务的判据 all_passed（合成内容满足机检）──
        script_task = next(t for t in fresh.tasks if t.title.startswith("讲稿"))
        verdict = playbook.evaluate_task(fresh.id, script_task.id)
        assert verdict["all_passed"] is True, verdict
        passed = {r["criterion_id"] for r in verdict["results"] if r["passed"]}
        assert "c-lesson-duration" in passed  # "时长：10 分钟" 被机检到
        assert "c-no-placeholder" in passed

        # ── 复查红线：由另一个岗位 accept（活的人 ≠ 检查的人；审校岗位）──
        reviewer_agent = next(
            a for a in fresh.agents if a.role == "reviewer" and not a.archived
        )
        accepted = service.review(
            fresh.id,
            script_task.id,
            reviewer=reviewer_agent.id,
            verdict="accept",
            reason="判据逐条复算全过（自动判定）",
        )
        assert accepted["accepted"] is True
        final = service.store.get(fresh.id).task(script_task.id)
        assert final.status == TaskStatus.ACCEPTED.value

        # ── 产物文件真实存在、可打开、带校验和 ──
        artifact = next(a for a in fresh.artifacts if a.task_id == script_task.id)
        body = Path(artifact.path)
        assert body.is_file()
        assert artifact.sha256 == hashlib.sha256(body.read_bytes()).hexdigest()
        assert "AI 基础介绍" in body.read_text(encoding="utf-8")


def test_apply_never_calls_the_model_and_only_run_does(tmp_path):
    """B5 的确认→apply 不该偷偷调用模型；只有「执行」这一步才触发真实引擎。"""
    with StubModelServer(reply=SCRIPT_REPLY) as stub:
        workspace = tmp_path / "ws"
        workspace.mkdir(parents=True, exist_ok=True)
        manager = _boot(tmp_path, stub, workspace=workspace)
        playbook = PlaybookService(manager.project_service(), PlanStore(manager.data_dir / "plans"))
        draft = playbook.draft("做一讲课程", workspace=str(workspace), owner="owner")
        playbook.confirm(draft.id, approved_by="user")
        applied = playbook.apply(draft.id)
        assert stub.requests == []  # 计划/确认/落成不该碰模型

        task = applied["tasks"][0]
        out = asyncio.run(
            manager.run_project_task(applied["project"].id, task, frm="coordinator")
        )
        assert out["ok"] is True
        assert any("/chat/completions" in r["path"] for r in stub.requests)
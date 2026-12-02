"""930 整合 · 04 线提案②（观察项）：交付登记成功后的**回读**不许把整轮判成"收尾失败"。

`manager._run_project_task_locked` 在 `finalize_project_delivery` 回 `registered` 之后，
用 `next(a for a in current.artifacts if a.source_session_id == session_id
and a.source_path == str(artifact_path))` 回读那条产物。两边都是**字符串**：

* 登记时刻的 `source_path` 来自 `projects/delivery.py::_read_checked`，它写的是**解析后的**
  真实路径（`Path.resolve()`）；
* `artifact_path` 来自 `_write_project_task_artifact`，用的是**原样**的工作区路径
  （`Path(workspace) / ".project-artifacts" / ...`，**不** resolve）。

工作区路径**经过符号链接**（macOS 上 `/tmp`↔`/private/tmp`、用户自建软链、容器挂载）时两者不同 ⇒
`next()` 抛 `StopIteration`；它在协程里被转成 `RuntimeError("coroutine raised StopIteration")`，
被外层 `except Exception` 接住 ⇒ 整轮报「任务执行收尾失败：RuntimeError」并把任务标成 interrupted，
**而成果其实已经登记成功**。

本文件用**真实引擎（桩 provider）＋真实临时文件**复现这条边界。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from stub_model_server import StubModelServer  # noqa: E402

from coworker.projects import PlaybookService, PlanStore, TaskStatus  # noqa: E402
from coworker.server.manager import SessionManager  # noqa: E402

STUB_MODEL_ID = "openai:stub-model"


@pytest.fixture(autouse=True)
def _no_provider_credentials(monkeypatch):
    from coworker.providers.registry import provider_descriptors

    for descriptor in provider_descriptors():
        env_key = getattr(descriptor, "env_key", None)
        if env_key:
            monkeypatch.delenv(env_key, raising=False)


def _boot_manager(tmp_path, stub, *, workspace: Path) -> SessionManager:
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    os.environ["COWORKER_STATE_DIR"] = str(state)
    (state / "prefs.json").write_text(json.dumps({
        "default_model": STUB_MODEL_ID,
        "scratch_base": str(tmp_path / "sessions"),
        "onboarding": {"completed": True},
    }), encoding="utf-8")
    (state / "secrets.json").write_text(json.dumps({
        "provider:openai": {"type": "api_key", "api_key": "stub-key", "base_url": stub.base_url},
    }), encoding="utf-8")
    return SessionManager(data_dir=state, workspace=str(workspace))


def _apply_course_plan(manager: SessionManager, workspace: Path) -> dict:
    service = manager.project_service()
    playbook = PlaybookService(service, PlanStore(manager.data_dir / "plans"))
    draft = playbook.draft("制作一讲《AI 基础介绍》视频课程，含讲稿与课件",
                           workspace=str(workspace), owner="owner")
    playbook.confirm(draft.id, approved_by="user")
    return playbook.apply(draft.id)


def _run_one_task(tmp_path, *, workspace: Path) -> tuple[dict, SessionManager, str]:
    with StubModelServer(reply="课程讲稿：第一讲。\n- 什么是 AI\n- 为什么现在重要") as stub:
        manager = _boot_manager(tmp_path, stub, workspace=workspace)
        applied = _apply_course_plan(manager, workspace)
        task = applied["tasks"][0]
        out = asyncio.run(manager.run_project_task(applied["project"].id, task, frm="coordinator"))
        return out, manager, applied["project"].id


def test_a_workspace_path_without_symlinks_still_registers_and_reads_back(tmp_path):
    """正向控制：普通（已 resolve）工作区照旧登记 ＋ 回读成功。"""

    workspace = tmp_path / "ws"
    workspace.mkdir()
    out, manager, project_id = _run_one_task(tmp_path / "plain", workspace=workspace)

    assert out["ok"] is True and out["status"] == "reported", out
    assert Path(out["artifact"]).is_file()


def test_a_symlinked_workspace_does_not_turn_a_registered_delivery_into_a_failure(tmp_path):
    """反例：工作区经过符号链接 ⇒ 登记成功但回读比不中旧口径；修前整轮报"收尾失败"。"""

    real = tmp_path / "real-ws"
    real.mkdir()
    link = tmp_path / "link-ws"
    link.symlink_to(real, target_is_directory=True)
    assert str(link) != str(real.resolve())          # 确认这条路径真的"未 resolve"

    out, manager, project_id = _run_one_task(tmp_path, workspace=link)

    assert out["ok"] is True, out
    assert out["status"] == "reported"
    artifact = Path(out["artifact"])
    assert artifact.is_file()
    assert artifact.read_text(encoding="utf-8").strip()

    fresh = manager.project_service().store.get(project_id)
    task = fresh.tasks[0]
    assert task.status == TaskStatus.REPORTED.value, "成果已登记 ⇒ 任务必须是 reported"
    registered = [a for a in fresh.artifacts if a.task_id == task.id]
    assert registered, "交付登记要留下真实产物记录"
    # 登记记录里的 source_path 是解析后的真实路径（与未 resolve 的 artifact_path 不同字面）
    assert str(registered[0].source_path).startswith(str(real.resolve()))
    assert str(registered[0].source_path) != str(link / ".project-artifacts")

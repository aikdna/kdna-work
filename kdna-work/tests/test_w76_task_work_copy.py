"""W24 第 2 步（第 76 回合）：**每任务一份工作副本**——把任务级 worktree 接进执行路径。

**改前读数（本件自测＋读码，逐字）**：

* **共用的一层**：`manager._run_project_task_locked` 的 `ws = workspace or (project.workspace or None) or None`
  ⇒ **同一项目的所有任务共用同一份工作目录**（`project.workspace`）。两件活同时写同一个文件名
  （报告、产物、构建输出）＝**互相踩**。
* **已隔离的一层**（第 1 步 ＋ 更早）：① 项目 JSON 的**读—改—写**（flock ＋ `revision` ＋ `save_with_retry`）；
  ② **同一件活**的整轮执行（`store.task_run_lock`，跨进程）；③ **产物文件名**（
  `<ws>/.project-artifacts/<project_id>/<task_id>-v<N>.md` ⇒ 两件活不会覆盖彼此的产物）；
  ④ 每次尝试的**会话 id**（`{member_session}#{task_id}#{token_hex}`）。
* **未隔离的一层（本件要补的）**：**任务写出/改动的那份工作目录**。而且——**任务级 worktree（B8-B）
  虽然能建，却在这条执行路径上从来没被读过**：`create_task_isolation` 给了隔离区，模型回合仍然
  在共用目录里跑 ⇒ **"已隔离"是装饰**。

**本件落的最小形状**：`_task_workspace()` —— **声明了隔离区的任务就在自己的副本里干活**；
没声明的**行为逐字不变**；受管执行（助手项目／独立复查）一律走既有规则。**不自动建副本**（见 WORKLOG）。

判据：① 一次**真并行**下两件活各写各的副本（证据＝产物落在两份不同的工作树里）；
② 负向 A：把接线去掉 ⇒ 两件活解析到**同一个路径**（＝同一份文件，互相踩）；
③ 负向 B：同件活仍只许一个执行者（第 1 步的锁没动）。
"""

from __future__ import annotations

import asyncio
import subprocess
import threading
import time
from pathlib import Path

import pytest

from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.projects import PlaybookService, PlanStore, ProjectStatus
from coworker.server import SessionManager


class ScriptedProvider(ProviderClient):
    def __init__(self, turns):
        self._turns = list(turns)
        self._lock = threading.Lock()

    def complete(self, *, model, messages, tools=None, **settings):
        with self._lock:
            return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)


def _project_with_two_tasks(tmp_path):
    """一个**真的 git 仓**工作区 ＋ 一个两件活的项目（走既有 playbook 那条真建项链）。"""

    ws = tmp_path / "ws"
    ws.mkdir()
    _git(ws, "init")
    _git(ws, "config", "user.email", "t@example.invalid")
    _git(ws, "config", "user.name", "t")
    (ws / "README.md").write_text("base\n", encoding="utf-8")
    _git(ws, "add", "-A")
    _git(ws, "commit", "-m", "base")

    manager = SessionManager(
        workspace=tmp_path,
        data_dir=tmp_path / ".coworker",
        provider=ScriptedProvider(
            [AssistantTurn(text="第一件交付", finish_reason="stop"),
             AssistantTurn(text="第二件交付", finish_reason="stop")]
        ),
    )
    playbook = PlaybookService(manager.project_service(), PlanStore(manager.data_dir / "plans"))
    draft = playbook.draft(
        "制作一套《AI 基础》课程：6 讲，每讲 10 分钟，含讲稿与 PPT",
        workspace=str(ws), owner="owner",
    )
    playbook.confirm(draft.id, approved_by="user")
    applied = playbook.apply(draft.id)
    project = manager.project_service().store.get(applied["project"].id)
    assert project.status == ProjectStatus.ACTIVE.value
    return manager, project, ws


def _two_tasks(project):
    """两件**不同**、**接单人不同**的活——W24 第 1 步的并行单位是"不同员工各自一件"
    （同一个员工的**上下文会话**不许被两次同时改写，那是既有闸门）。"""

    tasks = [t for t in project.tasks if t.assignee]
    first = tasks[0]
    second = next((t for t in tasks if t.assignee != first.assignee), None)
    assert second is not None, "夹具不成立：这个项目该有两件接单人不同的活"
    return first, second


# ── ① 改前"共用／已隔离／未隔离"三列读数 ────────────────────────────────────────


def test_shared_and_isolated_layers_are_pinned_before_the_change(tmp_path):
    """**共用**：两件活解析到**同一个工作目录**；**已隔离**：产物文件名带 task_id；**未隔离**：那份目录本身。"""

    manager, project, ws = _project_with_two_tasks(tmp_path)
    first, second = _two_tasks(project)
    service = manager.project_service()

    # 没有声明隔离区 ⇒ 两件活拿到的是**同一个路径**（＝共用一份工作目录）。
    ws_first = manager._task_workspace(project, first)
    ws_second = manager._task_workspace(project, second)
    assert ws_first == ws_second == str(ws)
    # 已隔离的那一层：产物名字里有 task_id（两件活不会覆盖彼此的产物）。
    assert first.id != second.id
    # 任务级 worktree 今天**不是**这条路径的输入（B8-B 的隔离区建了也不会被用）——见下面的接线断言。
    assert not (first.isolation or {})
    assert str(service.worktree_manager(str(ws)).main_workspace) == str(ws.resolve())


def test_isolated_tasks_now_run_in_their_own_copy(tmp_path):
    """**接线**：声明了隔离区的任务 ⇒ 工作目录＝**它自己的副本**；没声明的 ⇒ 逐字沿用共用那份。"""

    manager, project, ws = _project_with_two_tasks(tmp_path)
    first, second = _two_tasks(project)
    service = manager.project_service()

    created = service.isolate_task(project.id, task_id=first.id)
    assert created["ok"], created
    isolate_path = Path(created["isolation"]["path"])
    assert isolate_path.is_dir()

    project = service.store.get(project.id)
    first = project.task(first.id)
    second = project.task(second.id)
    assert manager._task_workspace(project, first) == str(isolate_path)   # 在自己副本里
    assert manager._task_workspace(project, second) == str(ws)            # 没声明 ⇒ 一个字没变
    # 隔离区**不在**主工作树里（B8-B 的既有口径：兄弟目录）。
    assert not str(isolate_path).startswith(str(ws) + "/")


# ── ① 一次**真并行**下的证据 ────────────────────────────────────────────────────


def test_two_tasks_in_parallel_each_write_their_own_copy(tmp_path):
    """**两件活真并行**（`asyncio.gather` 两个 `run_project_task`）：各自在自己的副本里出产物。"""

    manager, project, ws = _project_with_two_tasks(tmp_path)
    first, second = _two_tasks(project)
    service = manager.project_service()
    paths = {}
    for task in (first, second):
        created = service.isolate_task(project.id, task_id=task.id)
        assert created["ok"], created
        paths[task.id] = Path(created["isolation"]["path"])

    async def both():
        return await asyncio.gather(
            manager.run_project_task(project.id, first.id, frm="w76"),
            manager.run_project_task(project.id, second.id, frm="w76"),
        )

    results = asyncio.run(both())

    assert all(r.get("ok") or r.get("run_once") for r in results), results
    # **证据**：产物分别落进**两份不同的副本**里——一件活的产出没进另一件的副本，主工作树也没被写。
    for task in (first, second):
        mine = list(paths[task.id].glob(f".project-artifacts/{project.id}/{task.id}-v*.md"))
        assert mine, f"{task.id} 的产物不在它自己的副本里：{list(paths[task.id].rglob('*'))}"
        for other in (first, second):
            if other.id == task.id:
                continue
            assert not list(paths[other.id].glob(f".project-artifacts/{project.id}/{task.id}-v*.md"))
    assert not list(ws.glob(f".project-artifacts/{project.id}/*"))        # 主工作树一个产物都没有
    assert paths[first.id] != paths[second.id]


# ── ② 负向 A：把接线去掉 ⇒ 复现"两件活互相踩" ───────────────────────────────────


def test_negative_a_without_the_wiring_two_tasks_share_one_path(tmp_path, monkeypatch):
    """**负向 A**：把接线去掉（回到改前那条公式）⇒ 两件活解析到**同一个路径**
    ⇒ 同名文件就是**同一份文件**（后写的盖掉先写的）。这是路径级复现，不需要模型。"""

    manager, project, ws = _project_with_two_tasks(tmp_path)
    first, second = _two_tasks(project)
    service = manager.project_service()
    first_path = Path(service.isolate_task(project.id, task_id=first.id)["isolation"]["path"])
    second_path = Path(service.isolate_task(project.id, task_id=second.id)["isolation"]["path"])
    assert first_path != second_path        # 副本**是**两份不同的目录（机制本身在）

    project = service.store.get(project.id)
    first = project.task(first.id)
    second = project.task(second.id)
    # 接线在 ⇒ 两件活各在各的副本里（同名文件互不影响）。
    wired = {manager._task_workspace(project, first), manager._task_workspace(project, second)}
    assert wired == {str(first_path), str(second_path)}

    # **把接线去掉**（改前那条公式）⇒ 两件活都回到共用目录：同名文件就是同一份。
    def _unwired(self, project, task, *, requested=None, project_permit=None):
        if project_permit is not None:
            return getattr(project_permit, "verification_workspace", None) or requested
        return requested or (project.workspace or None) or None

    monkeypatch.setattr(SessionManager, "_task_workspace", _unwired, raising=True)
    unwired = {manager._task_workspace(project, first), manager._task_workspace(project, second)}
    assert unwired == {str(ws)}             # **同一个路径** ⇒ 互相踩（这就是改前的形状）
    (ws / "report.md").write_text("甲写的", encoding="utf-8")
    (ws / "report.md").write_text("乙写的", encoding="utf-8")     # 同一份文件被盖掉
    assert (ws / "report.md").read_text(encoding="utf-8") == "乙写的"
    # 而接线在的时候，同样的"两件活各写 report.md"落在两份不同的文件里。
    (first_path / "report.md").write_text("甲写的", encoding="utf-8")
    (second_path / "report.md").write_text("乙写的", encoding="utf-8")
    assert (first_path / "report.md").read_text(encoding="utf-8") == "甲写的"
    assert (second_path / "report.md").read_text(encoding="utf-8") == "乙写的"


# ── ③ 负向 B：同件活仍只许一个执行者（第 1 步的锁没动） ────────────────────────


def test_negative_b_same_task_still_has_exactly_one_executor(tmp_path):
    """**负向 B**：同一件活**不许两个执行者同时跑**（W24 第 1 步的 `task_run_lock` 一个字节没动）。"""

    manager, project, _ws = _project_with_two_tasks(tmp_path)
    first, _second = _two_tasks(project)
    store = manager.project_service().store
    held = threading.Event()
    release = threading.Event()

    def hold():
        with store.task_run_lock(project.id, first.id):
            held.set()
            release.wait(timeout=10)

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert held.wait(timeout=10), "夹具不成立：锁没拿到"
    try:
        refused = asyncio.run(manager.run_project_task(project.id, first.id, frm="w76"))
    finally:
        release.set()
        holder.join(timeout=10)

    assert refused.get("ok") is False, refused
    assert "已有执行者" in str(refused.get("error") or ""), refused

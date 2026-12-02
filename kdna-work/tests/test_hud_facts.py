"""阶段 17m — the two fact sources the right rail's HUD reads.

The HUD states what is running (子智能体 / 后台进程 / 自动化) and where it is (工作区 / 分支 /
未提交变更) as one line per fact. Neither number existed for a surface before this step:

  · `coworker.environment.git_snapshot` — the prompt's git block with COUNTS instead of prose;
  · `coworker.tools.shell.background_snapshot` — a process-wide, READ-ONLY view of the same
    background tasks `run_shell run_in_background` starts.

The load-bearing property of the second one is that a surface reading it must not eat the
output the agent still has to read (`shell_task_output` is incremental). That is asserted here
as a negative control: read the snapshot first, and the output must still arrive.
"""

from __future__ import annotations

import subprocess
import sys
import time
import uuid

import pytest

from coworker.environment import git_snapshot
from coworker.tools import ToolRegistry
from coworker.tools.shell import LocalExecutor, background_snapshot, shell_tools

_WIN = sys.platform == "win32"
PRINT_THEN_SLEEP = (
    'Write-Output hud_probe; Start-Sleep -Seconds 3'
    if _WIN
    else "echo hud_probe; sleep 3"
)


def _git(ws, *args):
    return subprocess.run(
        ["git", "-C", str(ws), *args], capture_output=True, text=True, check=True
    )


def _repo(tmp_path):
    ws = tmp_path / "repo"
    ws.mkdir()
    _git(ws, "init", "-q", "-b", "main")
    _git(ws, "config", "user.email", "t@t.io")
    _git(ws, "config", "user.name", "T")
    (ws / "f.txt").write_text("1\n", encoding="utf-8")
    _git(ws, "add", "-A")
    _git(ws, "commit", "-qm", "first")
    return ws


def test_git_snapshot_clean_repo(tmp_path):
    snap = git_snapshot(_repo(tmp_path))
    assert snap["is_repo"] is True
    assert snap["branch"] == "main"
    assert snap["changed"] == 0
    assert snap["untracked"] == 0
    # A branch with no upstream has NO comparison — not "0 ahead / 0 behind".
    assert snap["ahead"] is None and snap["behind"] is None
    assert snap["upstream"] is None


def test_git_snapshot_counts_tracked_and_untracked_separately(tmp_path):
    ws = _repo(tmp_path)
    (ws / "f.txt").write_text("1\n2\n3\n", encoding="utf-8")  # +2 lines, tracked
    (ws / "new.txt").write_text("x\n", encoding="utf-8")  # untracked: no line counts
    snap = git_snapshot(ws)
    assert snap["changed"] == 2
    assert snap["untracked"] == 1
    assert snap["insertions"] == 2 and snap["deletions"] == 0


def test_git_snapshot_outside_repo_is_not_a_finding(tmp_path):
    snap = git_snapshot(tmp_path)
    assert snap["is_repo"] is False
    assert snap["branch"] is None
    assert snap["changed"] == 0


def test_git_snapshot_reports_upstream_delta(tmp_path):
    ws = _repo(tmp_path)
    upstream = tmp_path / "upstream.git"
    _git(ws, "init", "-q", "--bare", str(upstream))
    _git(ws, "remote", "add", "origin", str(upstream))
    _git(ws, "push", "-q", "-u", "origin", "main")
    (ws / "f.txt").write_text("1\n2\n", encoding="utf-8")
    _git(ws, "commit", "-qam", "second")
    snap = git_snapshot(ws)
    assert snap["upstream"] == "origin/main"
    assert snap["ahead"] == 1 and snap["behind"] == 0


def test_background_snapshot_is_read_only_for_the_agents_cursor(tmp_path):
    """The HUD's read path must not consume output the agent still has to read."""
    session_id = f"hud-{uuid.uuid4().hex[:8]}"
    ex = LocalExecutor(cwd=tmp_path, default_timeout=10)
    try:
        reg = ToolRegistry()
        reg.register_all(shell_tools(ex, session_id=session_id))
        started = reg.execute(
            "run_shell", {"command": PRINT_THEN_SLEEP, "run_in_background": True}
        )
        assert started["status"] == "running" and started["task_id"]

        # Read the surface snapshot FIRST — repeatedly, the way a polling HUD would.
        mine = [t for t in background_snapshot() if t["session_id"] == session_id]
        assert len(mine) == 1
        assert mine[0]["task_id"] == started["task_id"]
        assert mine[0]["command"] == PRINT_THEN_SLEEP
        assert mine[0]["status"] == "running"
        background_snapshot()

        # The agent's own read still sees the line the task printed before we looked.
        acc = ""
        deadline = time.monotonic() + 10
        while "hud_probe" not in acc and time.monotonic() < deadline:
            acc += reg.execute("shell_task_output", {"task_id": started["task_id"]})["output"]
            time.sleep(0.1)
        assert "hud_probe" in acc

        reg.execute("shell_task_kill", {"task_id": started["task_id"]})
        exited = [t for t in background_snapshot()
                  if t["session_id"] == session_id and t["task_id"] == started["task_id"]]
        assert len(exited) == 1
        assert exited[0]["status"] == "exited"
    finally:
        ex.close()


def test_refused_command_is_not_registered_as_running_work(tmp_path):
    """A refusal is not a process: the HUD must not count it as something running.

    ⚠️ **测试跟上语义（第 149 件；产品一行没动）**：`fc3e1786`（09-24，"bind each shell
    approval to its server call"）之后，**在"已注册的工具执行"上下文里**，受保护路径的拒绝
    **不再作为返回值**，而是抛 `ToolExecutionError` —— 载荷形状没变（仍是 `refused: True` ＋
    `protected_path`），变的只是**"返回"改成"抛"**。这条断言原来期待返回值，所以自那天起
    一直红（两平台都红 ⇒ 与平台无关）。这里只把测试跟到该语义：**载荷仍要逐条核**，
    **"拒绝不算在跑"这条关键断言原样保留**。
    """
    from coworker.tools.registry import ToolExecutionError

    session_id = f"hud-{uuid.uuid4().hex[:8]}"
    (tmp_path / ".git").mkdir()
    ex = LocalExecutor(cwd=tmp_path, default_timeout=10)
    try:
        reg = ToolRegistry()
        reg.register_all(shell_tools(ex, roots=[str(tmp_path)], session_id=session_id))
        with pytest.raises(ToolExecutionError) as caught:
            reg.execute(
                "run_shell",
                {"command": "echo x > .git/config", "run_in_background": True},
            )
        # 载荷还是那条拒绝（语义没变，只是改成了"抛"）
        assert caught.value.payload.get("refused") is True, caught.value.payload
        assert caught.value.payload.get("protected_path"), caught.value.payload
        assert caught.value.payload.get("task_id") is None, caught.value.payload
        # ⭐ 关键断言原样保留：**拒绝不算"在跑"** ⇒ 这一场对话里没有任何后台任务被登记
        assert [t for t in background_snapshot() if t["session_id"] == session_id] == []
    finally:
        ex.close()


def _bg_route(tmp_path):
    """The real route, through the real app — the filter must live where the surface reads."""
    from fastapi.testclient import TestClient

    from coworker.server import SessionManager, create_app

    manager = SessionManager(workspace=tmp_path)
    return TestClient(create_app(manager))


def test_background_route_scopes_to_one_conversation(tmp_path):
    """阶段 17m 对抗审计 R5-d：进程级登记表不许让一场对话的卡片列出**另一场**的命令。"""
    session_a = f"hud-{uuid.uuid4().hex[:8]}"
    session_b = f"hud-{uuid.uuid4().hex[:8]}"
    ex = LocalExecutor(cwd=tmp_path, default_timeout=10)
    try:
        for session in (session_a, session_b):
            reg = ToolRegistry()
            reg.register_all(shell_tools(ex, session_id=session))
            started = reg.execute(
                "run_shell", {"command": PRINT_THEN_SLEEP, "run_in_background": True}
            )
            assert started["task_id"]

        client = _bg_route(tmp_path)
        scoped = client.get("/v1/background-tasks", params={"session_id": session_a}).json()
        assert [t["session_id"] for t in scoped["tasks"]] == [session_a]
        assert scoped["unscoped"] == 0  # both tasks carry a session

        # An unscoped read still shows everything (that is the honest "whole process" answer).
        everything = client.get("/v1/background-tasks").json()
        sessions = {t["session_id"] for t in everything["tasks"]}
        assert {session_a, session_b} <= sessions
    finally:
        ex.close()


def test_background_route_reports_live_tasks_it_cannot_attribute(tmp_path):
    """没有会话归属的活动任务：**说出来**，而不是算到本会话头上或悄悄丢掉。"""
    from coworker.tools import shell as shell_mod

    session = f"hud-{uuid.uuid4().hex[:8]}"
    ex = LocalExecutor(cwd=tmp_path, default_timeout=10)
    try:
        reg = ToolRegistry()
        reg.register_all(shell_tools(ex, session_id=session))
        reg.execute("run_shell", {"command": PRINT_THEN_SLEEP, "run_in_background": True})

        # An executor with no session attribution (the pre-17m shape) — its task is real work.
        shell_mod._register_background(
            {
                "task_id": "bg-unscoped-probe",
                "command": PRINT_THEN_SLEEP,
                "cwd": str(tmp_path),
                "session_id": "",
                "started_at": time.time(),
                "task": ex._bg_tasks.get("bg-1"),
            }
        )
        client = _bg_route(tmp_path)
        scoped = client.get("/v1/background-tasks", params={"session_id": session}).json()
        assert [t["session_id"] for t in scoped["tasks"]] == [session]
        assert scoped["unscoped"] >= 1
    finally:
        ex.close()
        shell_mod._BG_ENTRIES.pop("bg-unscoped-probe", None)

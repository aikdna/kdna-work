"""930 整合 · 02 线父接线：把具名有界工作合同接到**真实会话**与**回合收口**上。

02 线的合同本体（`coworker/bounded_work.py` ＋ `permissions.work_contract_resolver`）已合入，
**默认关闭、没有全局开关**：合同只能由宿主在**具名工作获批**时逐会话安装。本文件钉住三件事：

1. **合同关闭时，权限漏斗与今天逐字相同**（默认就是关闭：`work_contract_resolver is None`）；
2. **接线**：`SessionManager.install_bounded_work` 走**真实所有权校验**（会话坐标 == 合同具名的
   project/member），任何一步不成立 ⇒ fail closed（不安装 = 逐条问人）；`revoke_bounded_work`
   真实失效并还原现场；
3. **收口**：`engine.run`／`retry`／`resume` 的 `finally` 会 `close_bounded_work` —— 一次执行尝试
   结束即自然失效。

另外按指挥要求，逐项断言接线**没有**改动 `same_class_exec`／`sandbox_auto_run`／`sandbox_auto_write`／
`permission_tier`／`mode`（安装前后、撤销后逐字相同）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from coworker.bounded_work import build_contract
from coworker.permissions import Mode
from coworker.server.manager import SessionManager


def _project_with_workspace(tmp_path: Path, name: str = "pw"):
    """一个真实（非 assistant）项目 + 真实工作目录；返回 (manager, project, member, task, ws)。"""

    ws = tmp_path / name / "ws"
    ws.mkdir(parents=True)
    (ws / "src").mkdir()          # 只读源材料根
    (ws / "src" / "a.txt").write_text("synthetic\n", encoding="utf-8")
    (ws / "out").mkdir()          # 可写产物根（与只读根不重叠）
    manager = SessionManager(workspace=ws, data_dir=tmp_path / name / "state")
    service = manager.project_service()
    project = service.start_project("接线项目", goal="做一件具名工作", workspace=str(ws), owner="owner")
    service.plan_roles(project.id, [{"id": "editor", "title": "编辑", "kind": "specialist"}])
    member = service.add_member(project.id, name="编辑甲", role_id="editor",
                                domain="讲稿", by="user", force_new=True)["agent"]
    task = service.dispatch(project.id, frm=project.coordinator_agent_id, to=member.id,
                            title="写第一章", criteria=["有来源"])["task"]
    return manager, project, member, task, ws


def _live_engine(manager, project, member, task, ws, *, scope: bool = True, token: str = "a1b2c3d4e5f6"):
    """生产里那条形状的会话坐标：`<project>#<member>#<task>#<token>`。"""

    session_id = f"{project.id}#{member.id}#{task.id}#{token}"
    engine = manager.get_engine(session_id, agent="cowork", workspace=str(ws), project_scoped=True)
    assert engine is not None
    if scope:
        engine.permissions.begin_task_scope()
    manager._engines[session_id] = engine
    return session_id, engine


def _contract(project, member, task, ws, *, classes=("read", "compute", "write", "check", "small_edit")):
    return build_contract(
        project_id=project.id, member_id=member.id, task_id=task.id,
        root=ws, read_only_roots=[ws / "src"], writable_roots=[ws / "out"], action_classes=classes,
        issued_by="user",
    )


def _knobs(engine) -> dict:
    permissions = engine.permissions
    return {
        "same_class_exec": permissions.same_class_exec,
        "sandbox_auto_run": permissions.sandbox_auto_run,
        "sandbox_auto_write": permissions.sandbox_auto_write,
        "permission_tier": engine.permission_tier,
        "mode": permissions.mode,
    }


def _funnel(engine, *, ws: Path) -> list[tuple]:
    """同一组工具调用的**判定读数**（逐字比较用）。"""

    permissions = engine.permissions
    calls = [
        ("read_out", permissions.evaluate("run_shell", {"command": "cat src/a.txt"})),
        ("write_in", permissions.evaluate("write_file", {"path": str(ws / "out" / "r.txt"), "content": "x"})),
        ("egress", permissions.evaluate("run_shell", {"command": "curl https://example.com"})),
    ]
    return [
        (name, d.allowed, d.needs_user, d.rule, d.reason) for name, d in calls
    ]


# ── 1. 合同关闭（默认）＝ 与今天逐字相同 ────────────────────────────────────


def test_without_a_contract_the_funnel_is_byte_for_byte_today(tmp_path):
    manager, project, member, task, ws = _project_with_workspace(tmp_path)
    _sid, engine = _live_engine(manager, project, member, task, ws)

    assert engine.permissions.work_contract_resolver is None, "默认关闭：没有合同就没有 resolver"
    assert getattr(engine, "bounded_work", None) is None
    before = _funnel(engine, ws=ws)
    # 默认＝逐条问人：范围内写要卡、只读 shell 也要卡、外发更要卡。
    assert [row[2] for row in before] == [True, True, True], before
    assert all(row[1] is False for row in before), before  # 一条都没有被"放行"


# ── 2. 接线：所有权校验、fail closed、安装/撤销 ──────────────────────────────


def test_install_requires_a_live_engine_and_a_matching_owner(tmp_path):
    manager, project, member, task, ws = _project_with_workspace(tmp_path)
    contract = _contract(project, member, task, ws)

    # 没有 live engine ⇒ fail closed（不安装）
    assert manager.install_bounded_work("p0123456789ab#nobody#t#x", contract) == {
        "ok": False, "error": "no_live_engine"
    }

    sid, engine = _live_engine(manager, project, member, task, ws)
    # 会话坐标里的 member 与合同具名的员工不一致 ⇒ 拒，且**没有安装**
    wrong = f"{project.id}#{'another-member'}#{task.id}#{'a1b2c3d4e5f6'}"
    manager._engines[wrong] = engine
    assert manager.install_bounded_work(wrong, contract) == {
        "ok": False, "error": "bounded_work_owner_mismatch"
    }
    assert engine.permissions.work_contract_resolver is None
    assert getattr(engine, "bounded_work", None) is None

    # 正路：安装成功
    installed = manager.install_bounded_work(sid, contract, approved_by="owner")
    assert installed["ok"] is True and installed["bounded_work"]["approved_by"] == "owner"
    assert engine.permissions.work_contract_resolver is not None

    # 重复安装 ⇒ 拒（fail closed），不静默覆盖
    assert manager.install_bounded_work(sid, contract) == {
        "ok": False, "error": "bounded_work_already_installed"
    }


def test_install_needs_a_live_execution_attempt(tmp_path):
    manager, project, member, task, ws = _project_with_workspace(tmp_path, "no-scope")
    sid, engine = _live_engine(manager, project, member, task, ws)
    engine.permissions.end_task_scope()          # 没有正在进行的"本次执行尝试" ⇒ 不受理
    assert engine.permissions.task_scope == ""

    result = manager.install_bounded_work(sid, _contract(project, member, task, ws))

    assert result == {"ok": False, "error": "contract_no_active_attempt"}


def test_in_scope_runs_without_a_card_and_out_of_scope_does_not(tmp_path):
    manager, project, member, task, ws = _project_with_workspace(tmp_path, "scope")
    sid, engine = _live_engine(manager, project, member, task, ws)
    assert manager.install_bounded_work(sid, _contract(project, member, task, ws))["ok"] is True

    permissions = engine.permissions
    assert permissions.evaluate("run_shell", {"command": "cat src/a.txt"}).allowed
    assert permissions.evaluate("write_file",
                                {"path": str(ws / "out" / "r.txt"), "content": "x"}).allowed
    # 越界 / 外发**不减少**：照旧问人（合同只把"范围内"从问人变成放行）
    assert permissions.evaluate("run_shell", {"command": "curl https://example.com"}).needs_user
    # 只读根内的写**不许**被合同放行（越界 ⇒ 不放行）
    assert permissions.evaluate("write_file",
                                {"path": str(ws / "src" / "evil.txt"), "content": "x"}).allowed is False
    # **无全局放行**：另一条会话的引擎没有合同 ⇒ 同一调用照旧问人
    _other_sid, other = _live_engine(manager, project, member, task, ws, token="0f0f0f0f0f0f")
    assert other is not engine
    assert other.permissions.work_contract_resolver is None
    assert other.permissions.evaluate("write_file",
                                      {"path": str(ws / "out" / "r.txt"), "content": "x"}).needs_user


def test_revoke_invalidates_and_restores_todays_behaviour_byte_for_byte(tmp_path):
    manager, project, member, task, ws = _project_with_workspace(tmp_path, "revoke")
    sid, engine = _live_engine(manager, project, member, task, ws)
    before = _funnel(engine, ws=ws)

    assert manager.install_bounded_work(sid, _contract(project, member, task, ws))["ok"] is True
    assert manager.revoke_bounded_work(sid) == {"ok": True}

    assert engine.permissions.work_contract_resolver is None
    assert getattr(engine, "bounded_work", None) is None
    assert _funnel(engine, ws=ws) == before, "撤销后权限漏斗逐字回到合同之前"
    # 撤销不复活：再撤一次无事可做
    assert manager.revoke_bounded_work(sid) == {"ok": False}
    # 没有 live engine 也如实回
    assert manager.revoke_bounded_work("p0123456789ab#gone#t#x") == {
        "ok": False, "error": "no_live_engine"
    }


# ── 3. 接线没有动那五个开关 ────────────────────────────────────────────────


def test_wiring_leaves_the_five_knobs_untouched(tmp_path):
    manager, project, member, task, ws = _project_with_workspace(tmp_path, "knobs")
    sid, engine = _live_engine(manager, project, member, task, ws)

    before = _knobs(engine)
    assert before == {
        "same_class_exec": False,
        "sandbox_auto_run": False,
        "sandbox_auto_write": False,
        "permission_tier": "",
        "mode": Mode.INTERACTIVE,
    }, before

    assert manager.install_bounded_work(sid, _contract(project, member, task, ws))["ok"] is True
    assert _knobs(engine) == before, "安装合同不许改这五个开关"

    assert manager.revoke_bounded_work(sid)["ok"] is True
    assert _knobs(engine) == before, "撤销也不许改这五个开关"


# ── 4. 回合收口 ⇒ 合同自然失效（engine.py 三处 finally 接线）─────────────────


def test_a_turn_that_ends_closes_the_contract(tmp_path):
    manager, project, member, task, ws = _project_with_workspace(tmp_path, "turn-close")
    sid, engine = _live_engine(manager, project, member, task, ws)
    assert manager.install_bounded_work(sid, _contract(project, member, task, ws))["ok"] is True

    async def _start_then_close():
        stream = engine.run("干一件具名工作")
        first = await anext(stream)          # TURN_START：还没碰模型
        await stream.aclose()                # 生成器关闭 ⇒ run() 的 finally 跑
        return first

    first = asyncio.run(_start_then_close())

    assert first.type.value == "turn_start"
    assert engine._bounded_work_install is None, "一次尝试收口后合同必须关闭"
    assert engine.permissions.work_contract_resolver is None
    assert getattr(engine, "bounded_work", None) is None

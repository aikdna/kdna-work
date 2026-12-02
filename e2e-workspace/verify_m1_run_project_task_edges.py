"""M1-5 接缝边界独立复核 —— 项目任务执行后的重开/无重放/失败诚实。

性质：对 M1-3（`run_project_task`，提交 `c3fabd9` / `4b73313` GUI）做**独立复核**，
补既有 5 条用例没覆盖的三个边：
  1. **跨实例重开**：一次 run → reported 后，用**同一个状态目录**new 一个 SessionManager
     （模拟退出重开），同一 `session_ref` 仍能取回引擎（durable-resume 载体成立）；
  2. **不重放**：重开后把同一任务再推一次 → `run_once:false` 且 stub 请求计数不变
     （不会重复派发/重复产生外部副作用）；
  3. **失败诚实**：引擎空回答 / 引擎不可用（端口关闭）→ 任务**不**被标 reported、
     保持 interrupted，等待用户检查后明确重试、返回 `ok:false`，不伪造完成。

全部走真实执行器路径（StubModelServer loopback 真模型端点），无真实凭据/网络；
状态全在 `COWORKER_STATE_DIR`（临时目录），不碰 `~/.kdnawork`。
运行：`python e2e-workspace/verify_m1_run_project_task_edges.py`；退出码 0 = 全 PASS。
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO / "kdna-work"))

_STATE = tempfile.mkdtemp(prefix="kdna-m1-edges-")
os.environ["COWORKER_STATE_DIR"] = _STATE

from coworker.projects import PlanStore, PlaybookService, TaskStatus, session_ref  # noqa: E402
from coworker.server.manager import SessionManager  # noqa: E402

from tests.stub_model_server import StubModelServer  # noqa: E402

_PASS = 0
_FAIL = 0


def check(cond: bool, label: str) -> None:
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f"  [PASS] {label}")
    else:
        _FAIL += 1
        print(f"  [FAIL] {label}")


def _no_ambient_provider_env() -> None:
    from coworker.providers.registry import provider_descriptors

    for descriptor in provider_descriptors():
        env_key = getattr(descriptor, "env_key", None)
        if env_key:
            os.environ.pop(env_key, None)


def _boot(tmpdir: Path, stub, *, workspace: Path, state: Path) -> SessionManager:
    state.mkdir(parents=True, exist_ok=True)
    os.environ["COWORKER_STATE_DIR"] = str(state)
    prefs = {
        "default_model": "openai:stub-model",
        "scratch_base": str(tmpdir / "sessions"),
        "onboarding": {"completed": True},
    }
    (state / "prefs.json").write_text(json.dumps(prefs), encoding="utf-8")
    secrets = {
        "provider:openai": {
            "type": "api_key",
            "api_key": "stub-key",
            "base_url": stub.base_url,
        }
    }
    (state / "secrets.json").write_text(json.dumps(secrets), encoding="utf-8")
    return SessionManager(data_dir=state, workspace=str(workspace))


def _apply_course(manager: SessionManager, workspace: Path) -> tuple[str, str]:
    service = manager.project_service()
    plans = PlanStore(manager.data_dir / "plans")
    playbook = PlaybookService(service, plans)
    draft = playbook.draft(
        "制作一讲《AI 基础介绍》视频课程，含讲稿与课件",
        workspace=str(workspace),
        owner="owner",
    )
    playbook.confirm(draft.id, approved_by="user")
    applied = playbook.apply(draft.id)
    proj = applied["project"].id
    task = applied["tasks"][0]
    return proj, task


def main() -> int:
    _no_ambient_provider_env()
    tmpdir = Path(_STATE)

    print("M1-5 接缝边界独立复核（run_project_task 重开/无重放/失败诚实）")
    print("=" * 60)

    # ① 跨实例重开 + durable-resume 载体成立 -----------------------------------
    print("\n① 退出重开：同一状态目录 new 新 manager，同一 session_ref 仍取回引擎")
    with StubModelServer(reply="课程讲稿：第一讲。\n- 什么是 AI") as stub:
        ws = tmpdir / "ws-a"
        ws.mkdir(parents=True, exist_ok=True)
        state = tmpdir / "state-a"
        manager = _boot(tmpdir, stub, workspace=ws, state=state)
        proj, task = _apply_course(manager, ws)
        out = asyncio.run(manager.run_project_task(proj, task, frm="coordinator"))
        sid = out["session_id"]
        check(out["ok"] is True and out["status"] == "reported", f"①a 首跑 → reported (ok={out.get('ok')}, status={out.get('status')})")
        calls_after_first = len(stub.requests)

        # 模拟退出：丢旧 manager，用同一 state 目录 new 一个新实例
        manager2 = _boot(tmpdir, stub, workspace=ws, state=state)
        engine2 = manager2.get_engine(sid)
        check(engine2 is not None and manager2.session_store.load(sid) is not None,
              "①b 重开后实际执行 session_id 的持久记录仍在（非临时重建空会话）")

        # ② 重开后再推同一任务 → 不重放 -------------------------------------------------
        print("\n② 不重放：重开后同任务再推一次 → run_once:false，stub 请求计数不变")
        again = asyncio.run(manager2.run_project_task(proj, task, frm="coordinator"))
        check(
            again["ok"] is True and again["run_once"] is False,
            f"②a 重开后同任务不重复执行 (ok={again.get('ok')}, run_once={again.get('run_once')}, reason={again.get('reason','')[:30]})",
        )
        check(
            len(stub.requests) == calls_after_first,
            f"②b stub 请求计数不变（{calls_after_first} → {len(stub.requests)}，无重复派发）",
        )
        rec = manager2.project_service().store.get(proj).task(task)
        check(rec.status == TaskStatus.REPORTED.value, f"②c 任务仍是 REPORTED ({rec.status})")

    # ③ 引擎空回答 → 不伪造完成 ---------------------------------------------------------
    print("\n③ 失败诚实：引擎空回答 → 任务不标 reported、保持 interrupted，等待用户检查后明确重试")
    with StubModelServer(reply="") as stub:
        ws = tmpdir / "ws-c"
        ws.mkdir(parents=True, exist_ok=True)
        state = tmpdir / "state-c"
        manager = _boot(tmpdir, stub, workspace=ws, state=state)
        proj, task = _apply_course(manager, ws)
        out = asyncio.run(manager.run_project_task(proj, task, frm="coordinator"))
        rec = manager.project_service().store.get(proj).task(task)
        check(out["ok"] is False, f"③a 空回答返回 ok=false (ok={out.get('ok')}, error={out.get('error','')[:30]})")
        check(rec.status == TaskStatus.INTERRUPTED.value, f"③b 空回答任务保持 interrupted，等待用户检查后明确重试 ({rec.status})")
        check(not rec.report.get("artifacts"), "③c 空回答没有登记产物")

    # ④ 引擎不可用（端口关闭）→ 不伪造完成 ---------------------------------------------
    print("\n④ 失败诚实：引擎不可用 → 任务不标 reported、保持 interrupted，等待用户检查后明确重试")
    with StubModelServer(reply="never used") as stub:
        stub.stop()  # 端口立即关闭 → 引擎调用失败
    ws = tmpdir / "ws-d"
    ws.mkdir(parents=True, exist_ok=True)
    state = tmpdir / "state-d"
    manager = _boot(tmpdir, stub, workspace=ws, state=state)
    proj, task = _apply_course(manager, ws)
    out = asyncio.run(manager.run_project_task(proj, task, frm="coordinator"))
    rec = manager.project_service().store.get(proj).task(task)
    check(out["ok"] is False, f"④a 引擎不可用返回 ok=false (ok={out.get('ok')}, error={out.get('error','')[:40]})")
    check(rec.status == TaskStatus.INTERRUPTED.value, f"④b 引擎不可用任务保持 interrupted，等待用户检查后明确重试 ({rec.status})")

    print()
    print(f"RESULT: {_PASS} passed / {_FAIL} failed")
    return 0 if _FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

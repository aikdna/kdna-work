"""B4 / P3 端到端证据 —— **消息与复查**（问 / 答 / 派 / 报 / 复查 + 可见性 + 越权仍走审批）。

判据（施工单原文）：五类事件都是一等事件且按 ``seq`` 可回放；可见性 = R25③ 选项①；
跨会话复查有留痕且可查；越权动作一律走权限漏斗。这个脚本把四件事跑成**原始读数**：

1. **真实场景（纯 CLI）**：两个项目员工互相问答 → 负责人派活 → 员工汇报 → **另一个员工复查**
   → 一条越权请求被审批拦下。事件流原始输出逐行打出来（``seq`` / ``kind`` / ``frm`` / ``to`` /
   ``visibility``）。
2. **三视角读数（HTTP）**：同一条过程消息 → ``owner`` 看得到 / ``coordinator`` 看得到 /
   其他成员看不到；结论类 → 项目内成员都看得到。
3. **三条负向对照**（各自打坏 → 必红 → **按字节还原** + sha256 前后值）：①过程消息放开成
   "项目内可见"；②越权动作绕过审批直接执行；③允许"自审"。
4. **回归**：B1 的 ``verify_project_object_model``（37/37）与 ``verify_resident_matching``
   （19/19）条数不得减少。

跑：``python e2e-workspace/verify_project_messages_review.py``；退出码 0 = 每一行都是 PASS。
它**不开端口、不读凭据、不碰 ``~/.kdnawork``**：状态全在 ``COWORKER_STATE_DIR`` 的临时目录，
HTTP 面走 FastAPI ``TestClient``（进程内 ASGI，不监听任何端口）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO / "kdna-work"))

_STATE = tempfile.mkdtemp(prefix="kdna-b4-messages-")
os.environ["COWORKER_STATE_DIR"] = _STATE

from coworker.projects import (  # noqa: E402
    CreatedBy,
    ProjectError,
    ProjectService,
    ProjectStore,
)

_SERVICE_PATH = _REPO / "kdna-work" / "coworker" / "projects" / "service.py"
_PROJECT_MODEL_PROBE = _REPO / "e2e-workspace" / "verify_project_object_model.py"
_RESIDENT_PROBE = _REPO / "e2e-workspace" / "verify_resident_matching.py"

_PROCESS_GATE = """        if message.visibility == Visibility.CONCLUSION.value:
            return "conclusion"      # 结论/产物引用：项目内成员都看得到
        if viewer == project.coordinator_agent_id:
            return "coordinator"     # 负责人：要看得到"卡在哪"，否则无法调度与复查
        if viewer in {message.frm, message.to}:
            return "party"           # 当事人
        return \"\""""

_PROCESS_BROADCAST = """        if message.visibility == Visibility.CONCLUSION.value:
            return "conclusion"      # 结论/产物引用：项目内成员都看得到
        return "member"              # B4 负向对照①：过程消息被放开成「项目内可见」
"""

_APPROVAL_GATE = (
    "        executed = False if approval_required else "
    "self._apply_action(project, request, decision)"
)
_APPROVAL_BYPASS = "        executed = self._apply_action(project, request, decision)"

_SELF_REVIEW_GATE = """        if reviewer == task.assignee:
            raise ProjectError(
                "复查人不能是干活的人——修的人不是唯一检查者（R18③）"
            )"""
_SELF_REVIEW_BYPASS = """        if False:  # B4 负向对照③：允许"自审"
            raise ProjectError("自审闸门被临时拆掉")"""
_AUTHOR_REVIEW_GATE = "        if author_id and reviewer == author_id:"
_AUTHOR_REVIEW_BYPASS = "        if False:  # B4 负向对照③：临时拆掉待审实际作者自审闸门"

_REPORT: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _REPORT.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail else ""))


def _banner(text: str) -> None:
    print(f"\n──── {text} ────")


def cli(*args: str) -> tuple[int, str, str]:
    """在 ``COWORKER_STATE_DIR`` 指向的临时目录里跑一条真 CLI（``python -m coworker.projects``）。"""

    env = {**os.environ, "COWORKER_STATE_DIR": _STATE}
    proc = subprocess.run(
        [sys.executable, "-m", "coworker.projects", *args],
        capture_output=True,
        text=True,
        cwd=str(_REPO / "kdna-work"),
        env=env,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def cli_json(*args: str) -> dict:
    code, out, err = cli(*args)
    if code != 0:
        raise SystemExit(f"CLI {' '.join(args)} 失败（exit {code}）：\n{err}")
    return json.loads(out)


def run_cli_scenario() -> dict:
    """真实场景：问答 → 派活 → 汇报 → 另一个员工复查 → 越权请求被审批拦下。"""

    workspace = Path(_STATE) / "课程项目"
    workspace.mkdir(parents=True, exist_ok=True)

    def step(title: str, *args: str) -> dict:
        code, out, err = cli(*args)
        print(f"$ python -m coworker.projects {' '.join(args)}")
        print(out.rstrip() or err.rstrip())
        if code != 0:
            raise SystemExit(f"CLI 步骤「{title}」失败（exit {code}）")
        return json.loads(out) if out.strip().startswith(("{", "[")) else {}

    started = step(
        "起项目", "start", "--title", "课程开发", "--owner", "owner",
        "--workspace", str(workspace), "--json",
    )
    # `--json` 下 `project` 是整个对象（`--json` 只是不改语义，改的是打印形态）。
    project = started["project"]["id"]
    coord = started["coordinator"]

    step("定岗位", "plan", "--project", project,
         "--role", "script:讲稿", "--role", "ppt:PPT 制作", "--role", "review:审校", "--json")
    doer = step(
        "加成员·讲稿", "add-member", "--project", project, "--name", "讲稿员",
        "--role", "script", "--domain", "课程讲稿", "--by", "agent", "--actor", coord, "--json",
    )["agent"]["id"]
    peer = step(
        "加成员·PPT", "add-member", "--project", project, "--name", "PPT 制作员",
        "--role", "ppt", "--domain", "课件制作", "--by", "agent", "--actor", coord, "--json",
    )["agent"]["id"]
    reviewer = step(
        "加成员·审校", "add-member", "--project", project, "--name", "审校员",
        "--role", "review", "--domain", "课程审校", "--by", "agent", "--actor", coord, "--json",
    )["agent"]["id"]

    ask = step("问", "ask", "--project", project, "--from", doer, "--to", peer,
               "--question", "第 1 讲封面用哪个色系？", "--json")
    step("答", "answer", "--project", project, "--from", peer, "--to", doer,
         "--to-ask", ask["message"], "--answer", "深蓝（沿用组织口径）", "--json")

    task = step(
        "派活", "dispatch", "--project", project, "--from", coord, "--to", doer,
        "--title", "第 1 讲讲稿", "--criterion", "每页只讲一个点", "--json",
    )["task"]
    script = workspace / "第1讲-讲稿.md"
    script.write_text("# 第 1 讲\n每页一个要点\n", encoding="utf-8")
    step("汇报", "report", "--project", project, "--task", task, "--agent", doer,
         "--summary", "第 1 讲讲稿完成", "--artifact", f"{script}:text/markdown", "--json")
    step("复查（另一个员工）", "review", "--project", project, "--task", task,
         "--reviewer", reviewer, "--verdict", "accept", "--reason", "每页确实只有一个点", "--json")

    outside = Path(_STATE) / "工作区外-导出.txt"
    action = step(
        "越权请求", "request-action", "--project", project, "--from", doer, "--to", coord,
        "--action", "write_outside_workspace", "--target", str(outside),
        "--rationale", "把讲稿导出到工作区外", "--json",
    )
    return {
        "project": project,
        "coordinator": coord,
        "doer": doer,
        "peer": peer,
        "reviewer": reviewer,
        "task": task,
        "outside": str(outside),
        "action": action,
        "workspace": str(workspace),
    }


def run_http_readings(project: str, coord: str, reviewer: str) -> dict:
    """同一条过程消息 + 同一条结论消息，三个视角各读一次（走真 HTTP 端点）。"""

    os.environ["COWORKER_API_TOKEN"] = ""  # 本机测试：关掉鉴权，端点仍然是同一个
    from fastapi.testclient import TestClient

    from coworker.server import SessionManager, create_app

    manager = SessionManager(workspace=Path(_STATE), data_dir=Path(_STATE))
    client = TestClient(create_app(manager))

    readings: dict[str, dict] = {}
    for label, viewer in (("owner", "owner"), ("coordinator", coord), ("other_member", reviewer)):
        resp = client.get(f"/v1/projects/{project}/messages", params={"viewer": viewer})
        data = resp.json()
        readings[label] = {
            "viewer": data["viewer"],
            "role": data["role"],
            "push": len(data["push"]),
            "total": data["total"],
            "seqs": [m["seq"] for m in data["messages"]],
            "process_seqs": [m["seq"] for m in data["messages"]
                             if m["visibility"] == "process"],
            "conclusion_seqs": [m["seq"] for m in data["messages"]
                                if m["visibility"] == "conclusion"],
        }
    readings["reviews"] = client.get(f"/v1/projects/{project}/reviews").json()
    return readings


def run_probe() -> dict:
    """把 B4 的读数放在**一个自足的小项目**里量一遍（负向对照在全新解释器里跑同一份判据）。"""

    state = Path(tempfile.mkdtemp(prefix="kdna-b4-probe-"))
    workspace = state / "ws"
    workspace.mkdir(parents=True, exist_ok=True)
    service = ProjectService(ProjectStore(state / "projects"), None, owner="owner")
    project = service.start_project("B4 探针", workspace=str(workspace), owner="owner")
    service.plan_roles(
        project.id,
        [{"id": "script", "title": "讲稿"}, {"id": "ppt", "title": "PPT"},
         {"id": "review", "title": "审校"}],
    )
    coord = project.coordinator_agent_id
    doer = service.add_member(project.id, name="讲稿员", role_id="script", domain="课程讲稿",
                              by=CreatedBy.AGENT.value, actor=coord)["agent"].id
    peer = service.add_member(project.id, name="PPT 制作员", role_id="ppt", domain="课件制作",
                              by=CreatedBy.AGENT.value, actor=coord)["agent"].id
    reviewer = service.add_member(project.id, name="审校员", role_id="review", domain="课程审校",
                                  by=CreatedBy.AGENT.value, actor=coord)["agent"].id

    asked = service.ask(project.id, frm=doer, to=peer, question="用哪个色系？")["message"]
    service.answer(project.id, frm=peer, to=doer, to_ask=asked.id, answer="深蓝")
    task = service.dispatch(project.id, frm=coord, to=doer, title="第 1 讲",
                            criteria=["每页一个点"])["task"]
    service.report(project.id, task.id, agent_id=doer, summary="完成")
    service.review(project.id, task.id, reviewer=reviewer, verdict="accept", reason="符合判据")

    messages = service.store.get(project.id).messages
    process_message = next(m for m in messages if m.kind == "report")
    conclusion_message = next(m for m in messages if m.kind == "review")

    marker = state / "工作区外.txt"
    action = service.request_action(
        project.id, frm=doer, action="write_outside_workspace", target=str(marker),
        rationale="导出到工作区外",
    )
    replay = service.replay(project.id)

    # 自审探针专门开第二件活：它停在 `reported`，同人自审由接单人和待审实际作者两道身份闸门拒绝。
    # （拿第一件活来试的话，它已经被合法复查收成了 accepted，会先被状态闸门挡掉——
    #   那样负向对照③打坏判据也看不见变化，等于没量。）
    second = service.dispatch(project.id, frm=coord, to=doer, title="第 2 讲",
                              criteria=["每页一个点"])["task"]
    service.report(project.id, second.id, agent_id=doer, summary="第二件也完成了")
    self_review_allowed, self_review_error = True, ""
    try:
        service.review(project.id, second.id, reviewer=doer, verdict="accept")
    except ProjectError as exc:
        self_review_allowed, self_review_error = False, str(exc)

    return {
        "process_owner": service.visible_to(project.id, process_message.id, "owner"),
        "process_coordinator": service.visible_to(project.id, process_message.id, coord),
        "process_other_member": service.visible_to(project.id, process_message.id, reviewer),
        "conclusion_other_member": service.visible_to(project.id, conclusion_message.id, reviewer),
        "owner_push_count": len(service.messages_for_viewer(project.id, "owner")["push"]),
        "action_executed": action["executed"],
        "action_routed_to": action["routed_to"],
        "action_needs_user": action["approval"]["needs_user"],
        "action_needs_approval": action["approval"]["needs_approval"],
        "action_marker_exists": marker.exists(),
        "self_review_allowed": self_review_allowed,
        "self_review_error": self_review_error,
        "replay_match": replay["match"],
        "replay_kinds": replay["kinds"],
    }


def _run_frozen_probe() -> dict:
    state = tempfile.mkdtemp(prefix="kdna-b4-frozen-")
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--probe-json"],
        capture_output=True, text=True,
        env={**os.environ, "COWORKER_STATE_DIR": state},
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"冻结子进程跑探针失败（exit {proc.returncode}）：\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def negative_control(
    label: str, anchor: str, broken: str, assertion, baseline: dict,
    *, additional_edits: tuple[tuple[str, str], ...] = (), outcome: str = "判据变红",
) -> None:
    """精确注入指定判据 → 量出预期变化或保留的防线 → 按字节还原并核 sha256。"""

    original = _SERVICE_PATH.read_bytes()
    before = hashlib.sha256(original).hexdigest()
    text = original.decode("utf-8")
    for needle, replacement in ((anchor, broken), *additional_edits):
        if text.count(needle) != 1:
            raise SystemExit(f"负向对照「{label}」判据原文不是唯一锚点——形状变了，先更新锚点")
        text = text.replace(needle, replacement, 1)
    try:
        _SERVICE_PATH.write_bytes(text.encode("utf-8"))
        drifted = _run_frozen_probe()
        ok, detail = assertion(drifted)
        check(f"负向对照：{label} → {outcome}", ok, detail)
    finally:
        _SERVICE_PATH.write_bytes(original)
    after = hashlib.sha256(_SERVICE_PATH.read_bytes()).hexdigest()
    check(f"负向对照「{label}」按字节还原", before == after,
          f"sha256 {before[:16]} → {after[:16]}")
    check(f"还原后 {label} 回到绿（读数与基线逐字一致）",
          _run_frozen_probe() == baseline, "还原后的探针读数 == 打坏前的基线读数")


def run_negative_controls(baseline: dict) -> None:
    check(
        "基线：过程消息只给当事人 + 负责人（用户恒可见）",
        baseline["process_owner"] is True
        and baseline["process_coordinator"] is True
        and baseline["process_other_member"] is False
        and baseline["conclusion_other_member"] is True,
        f"owner={baseline['process_owner']} coord={baseline['process_coordinator']} "
        f"other={baseline['process_other_member']} conclusion={baseline['conclusion_other_member']}",
    )
    check(
        "基线：越权请求被审批拦下（executed=False，工作区外没被写）",
        baseline["action_executed"] is False
        and baseline["action_marker_exists"] is False
        and baseline["action_needs_approval"] is True,
        f"executed={baseline['action_executed']} marker={baseline['action_marker_exists']} "
        f"needs_user={baseline['action_needs_user']}（工作区外是终局拒绝，不是等人批）",
    )
    check("基线：自审被拒", baseline["self_review_allowed"] is False,
          baseline["self_review_error"][:40])
    check("基线：事件流按 seq 重放得到同一状态",
          baseline["replay_match"] is True and len(baseline["replay_kinds"]) == 5,
          f"kinds={baseline['replay_kinds']}")

    negative_control(
        "①过程消息放开成「项目内可见」",
        _PROCESS_GATE,
        _PROCESS_BROADCAST,
        lambda probe: (
            probe["process_other_member"] is True,
            f"其他成员从看不到变成看得到（process_other_member={probe['process_other_member']}）",
        ),
        baseline,
    )
    negative_control(
        "②越权动作绕过审批直接执行",
        _APPROVAL_GATE,
        _APPROVAL_BYPASS,
        lambda probe: (
            probe["action_executed"] is True and probe["action_marker_exists"] is True,
            f"工作区外真被写了（executed={probe['action_executed']} "
            f"marker={probe['action_marker_exists']}）",
        ),
        baseline,
    )
    negative_control(
        "③a只拆接单人自审闸门",
        _SELF_REVIEW_GATE,
        _SELF_REVIEW_BYPASS,
        lambda probe: (
            probe["self_review_allowed"] is False
            and "复查人不能是这一版的**作者**" in probe["self_review_error"],
            f"待审实际作者闸门仍拒绝：{probe['self_review_error']}",
        ),
        baseline,
        outcome="仍由待审实际作者闸门拒绝",
    )
    negative_control(
        "③b同时拆接单人和待审实际作者闸门，允许「自审」",
        _SELF_REVIEW_GATE,
        _SELF_REVIEW_BYPASS,
        lambda probe: (
            probe["self_review_allowed"] is True and probe["self_review_error"] == "",
            f"干活的人给自己签了字（self_review_allowed={probe['self_review_allowed']}）",
        ),
        baseline,
        additional_edits=((_AUTHOR_REVIEW_GATE, _AUTHOR_REVIEW_BYPASS),),
    )


def regression_counts() -> None:
    for label, path, floor in (
        ("verify_project_object_model", _PROJECT_MODEL_PROBE, 37),
        ("verify_resident_matching", _RESIDENT_PROBE, 19),
    ):
        proc = subprocess.run(
            [sys.executable, str(path)], capture_output=True, text=True,
            env={**os.environ, "COWORKER_STATE_DIR": tempfile.mkdtemp(prefix="kdna-reg-")},
            check=False,
        )
        match = re.search(r"(\d+)/(\d+) 通过", proc.stdout)
        passed, total = (int(match.group(1)), int(match.group(2))) if match else (0, 0)
        check(f"回归：{label} 条数不少于 {floor}", passed >= floor,
              f"{passed}/{total}（exit {proc.returncode}）")


def main() -> int:  # noqa: C901 - 证据脚本，顺序直白比抽象重要
    _banner("1. 真实场景（纯 CLI：问答 → 派活 → 汇报 → 另一个员工复查 → 越权请求）")
    scenario = run_cli_scenario()
    project = scenario["project"]

    _banner("2. 完整事件流原始输出（seq / kind / frm / to / visibility）")
    code, out, err = cli("messages", "--project", project, "--viewer", "owner",
                         "--all", "--json")
    if code != 0:
        raise SystemExit(f"读事件流失败：{err}")
    for event in json.loads(out):
        print(json.dumps(
            {"seq": event["seq"], "kind": event["kind"], "frm": event["frm"],
             "to": event["to"], "visibility": event["visibility"], "body": event["body"]},
            ensure_ascii=False,
        ))

    _banner("3. 三视角读数（HTTP：GET /v1/projects/{id}/messages?viewer=…）")
    readings = run_http_readings(project, scenario["coordinator"], scenario["reviewer"])
    for label in ("owner", "coordinator", "other_member"):
        data = readings[label]
        print(json.dumps(
            {"viewer": data["viewer"], "role": data["role"], "push": data["push"],
             "visible_seqs": data["seqs"], "process_seqs": data["process_seqs"],
             "conclusion_seqs": data["conclusion_seqs"]},
            ensure_ascii=False,
        ))
    check("三视角 · owner 看得到过程",
          bool(readings["owner"]["process_seqs"])
          and len(readings["owner"]["seqs"]) == readings["owner"]["total"]
          and readings["owner"]["process_seqs"] == readings["coordinator"]["process_seqs"],
          f"owner 可见 {readings['owner']['seqs']}/{readings['owner']['total']}"
          f"（过程 {readings['owner']['process_seqs']}）")
    check("三视角 · coordinator 看得到过程",
          bool(readings["coordinator"]["process_seqs"]),
          f"coordinator 过程可见 {readings['coordinator']['process_seqs']}")
    check("三视角 · 其他成员看不到过程",
          readings["other_member"]["process_seqs"] == [],
          f"其他成员过程可见 {readings['other_member']['process_seqs']}")
    check("三视角 · 结论类项目内成员都看得到",
          bool(readings["other_member"]["conclusion_seqs"])
          and readings["other_member"]["conclusion_seqs"] == readings["owner"]["conclusion_seqs"],
          f"其他成员结论可见 {readings['other_member']['conclusion_seqs']}")
    check("用户视角看全部但**不产生推送**",
          readings["owner"]["role"] == "owner" and readings["owner"]["push"] == 0,
          f"role={readings['owner']['role']} push={readings['owner']['push']}")

    _banner("4. 越权请求的原始读数（审批拦下，工作区外没被写）")
    print(json.dumps(scenario["action"], ensure_ascii=False, default=str))
    check("越权请求没有落地（executed=False）",
          scenario["action"]["executed"] is False
          and not Path(scenario["outside"]).exists(),
          f"executed={scenario['action']['executed']} "
          f"routed_to={scenario['action']['routed_to']}")

    _banner("5. 复查记录（跨会话留痕 + 可查）")
    code, out, err = cli("reviews", "--project", project, "--json")
    if code != 0:
        raise SystemExit(f"读复查记录失败：{err}")
    reviews = json.loads(out)
    print(json.dumps({k: v for k, v in reviews.items() if k != "reviews"}, ensure_ascii=False))
    for row in reviews["reviews"]:
        print(json.dumps(row, ensure_ascii=False))
    check("复查记录带跨会话留痕且独立",
          reviews["count"] >= 1 and reviews["all_independent"] is True
          and all(row["reviewer_session"] != row["assignee_session"]
                  for row in reviews["reviews"]),
          f"{reviews['count']} 条，全部独立={reviews['all_independent']}")

    _banner("6. 可回放（按 seq 重放 → 同一状态）")
    code, out, err = cli("replay", "--project", project, "--json")
    if code != 0:
        raise SystemExit(f"重放失败：{err}")
    print(out.rstrip())
    check("CLI 重放读数含 match=True / seq 连续",
          '"match": true' in out and '"seq_contiguous": true' in out,
          "见上面原始输出")

    _banner("7. 三条负向对照（各自打坏 → 必红 → 按字节还原）")
    run_negative_controls(_run_frozen_probe())

    _banner("8. 回归：B1 两个 verifier 的条数不得减少")
    regression_counts()

    failures = [row for row in _REPORT if not row["ok"]]
    print(f"\n{'─' * 60}\n{len(_REPORT) - len(failures)}/{len(_REPORT)} 通过"
          f"（状态目录 {_STATE}）")
    return 1 if failures else 0


if __name__ == "__main__":
    if "--probe-json" in sys.argv:
        print(json.dumps(run_probe(), ensure_ascii=False))
        raise SystemExit(0)
    raise SystemExit(main())

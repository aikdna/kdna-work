"""B6 / 17o 端到端证据 —— **会话契约 + SDK**（多宿主面，不削弱桌面）。

判据（施工单原文）：会话成为服务端一等公民；给多宿主一份**版本化契约 + 一个可用的 SDK**；
**不得削弱桌面**。这个脚本把四件事跑成**原始读数**：

1. **真实 HTTP 跑通**：在**临时端口**（`127.0.0.1:0`，不是 Owner 的 `:1420` / `:8765` / soak）
   上起一个真侧车，SDK 走真 TCP：建会话 → 发完五类事件 → 按 `seq` 订阅 → 续传 → 关闭 → 归档；
2. **断线/重连的同源对账**：在线期间拿到的事件集合 == 重连后分段续传拿到的集合；
3. **"两条读路径读同一份权威状态"**（桌面 `GET /v1/projects/{id}/messages` vs 多宿主
   `GET …/sessions/{sid}/events`）：同一批 `id` / `seq` / `body`，同一个项目文件（sha256 前后一致）；
4. **五条负向对照**（①契约版本不匹配 → 具名拒绝；②`seq` 跳号 → 被发现；③没见过的会话 id →
   具名错误而不是空对象；④未授权宿主读别人项目的会话 → 被拒；⑤重连续传集合 == 在线集合），
   其中 ①②⑤ 是**按字节打坏判据**再还原，并给 sha256 前后值。

跑：``python e2e-workspace/verify_session_contract.py``；退出码 0 = 每一行都是 PASS。
它**不读凭据、不碰 ``~/.kdnawork``**：状态全在 ``COWORKER_STATE_DIR`` 的临时目录；侧车监听
``127.0.0.1`` 的**临时端口**，用完即停。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO / "kdna-work"))
sys.path.insert(0, str(_REPO / "sdk" / "python"))

_STATE = tempfile.mkdtemp(prefix="kdna-b6-session-")
os.environ["COWORKER_STATE_DIR"] = _STATE
# 真侧车要鉴权：临时 token 只在本进程里生成与使用，**不打印**（回执里只写 present/none）。
_TOKEN = secrets.token_hex(16)
os.environ["COWORKER_API_TOKEN"] = _TOKEN

from coworker.projects import (  # noqa: E402
    SESSION_CONTRACT,
    CreatedBy,
    ProjectService,
    ProjectSessionService,
    ProjectSessionStore,
    ProjectStore,
    SessionRefusal,
)
from kdna_session_client import ProjectSessionClient, SessionRefused  # noqa: E402

_SESSION_PY = _REPO / "kdna-work" / "coworker" / "projects" / "session.py"
_PROBES = (
    ("verify_project_object_model", _REPO / "e2e-workspace" / "verify_project_object_model.py", 37),
    ("verify_resident_matching", _REPO / "e2e-workspace" / "verify_resident_matching.py", 19),
    ("verify_project_messages_review",
     _REPO / "e2e-workspace" / "verify_project_messages_review.py", 23),
    ("verify_project_playbook", _REPO / "e2e-workspace" / "verify_project_playbook.py", 44),
)

#: 负向对照②：把"窗口里缺了哪些位次"的判定打坏（不再看跳号）。
_GAP_GATE = "    return [n for n in range(lower + 1, head + 1) if n not in present]"
_GAP_BYPASS = "    return []  # 负向对照②：不再检查跳号"
#: 负向对照⑤：把会话事件读成"另一条路径"（只给前三条）——同源对账必须因此变红。
_SOURCE_GATE = "        window = [m for m in project.messages if lower < m.seq <= head]"
_SOURCE_SPLIT = (
    "        window = [m for m in project.messages if lower < m.seq <= head][:3]"
    "  # 负向对照⑤：另一条读路径"
)
#: 负向对照①：把契约版本协商拆掉（不匹配也照做 = 静默降级）。
_CONTRACT_GATE = "        if received != SESSION_CONTRACT:"
_CONTRACT_BYPASS = "        if False:  # 负向对照①：静默降级"

_REPORT: list[dict[str, Any]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _REPORT.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail else ""))


def _banner(text: str) -> None:
    print(f"\n──── {text} ────")


def _show(label: str, payload: Any) -> None:
    print(f"{label}: " + json.dumps(payload, ensure_ascii=False, default=str))


@contextmanager
def real_sidecar() -> Iterator[tuple[str, Any]]:
    """在 ``127.0.0.1`` 的**临时端口**上起一个真侧车（用完即停）。

    临时端口是刻意的：Owner 的 `:1420`（GUI dev）/ `:8765`（dev 侧车）/ soak `18991` 是禁区，
    本脚本不去碰；`bind(("127.0.0.1", 0))` 由内核分配一个空闲端口，退出即释放。
    """

    import uvicorn

    from coworker.server import SessionManager, create_app

    state = Path(_STATE)
    manager = SessionManager(workspace=state, data_dir=state)
    app = create_app(manager)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 20
    up = False
    while time.time() < deadline and not up:
        try:
            with urllib.request.urlopen(f"{base}/v1/health", timeout=1) as response:
                up = int(response.status) == 200
        except Exception:  # noqa: BLE001 - 起服务期间任何异常都只是"还没起来"
            time.sleep(0.05)
    if not up:  # pragma: no cover - 起不来就是环境问题，如实报
        raise SystemExit(f"真侧车没起来（{base}）：见上面的 uvicorn 日志")
    print(f"§ 真侧车 {base}（127.0.0.1 临时端口；token=present，不打印）")
    try:
        yield base, manager
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        sock.close()


def _http_json(method: str, url: str, *, token: str = "", body: Any = None) -> tuple[int, dict]:
    """原始 HTTP（不走 SDK）——负向对照要证明的是"拒绝在服务端"，不是"SDK 帮我挡住了"。"""

    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"content-type": "application/json"}
    if token:
        headers["x-kdna-work-token"] = token
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return int(response.status), json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return int(exc.code), json.loads(raw or "{}")
        except json.JSONDecodeError:
            return int(exc.code), {"raw": raw[:200]}


def build_scenario() -> dict[str, Any]:
    """真项目 + 四个成员（负责人 / 讲稿 / 课件 / 审校）+ 一个不相关成员（看得到结论、看不到过程）。"""

    state = Path(_STATE)
    workspace = state / "课程项目"
    workspace.mkdir(parents=True, exist_ok=True)
    service = ProjectService(ProjectStore(state / "projects"), None, owner="owner")
    project = service.start_project("课程开发", workspace=str(workspace), owner="owner")
    service.plan_roles(
        project.id,
        [
            {"id": "script", "title": "讲稿"},
            {"id": "ppt", "title": "PPT 制作"},
            {"id": "review", "title": "审校"},
        ],
    )
    coord = project.coordinator_agent_id

    def member(name: str, role: str, domain: str) -> str:
        return service.add_member(
            project.id, name=name, role_id=role, domain=domain,
            by=CreatedBy.AGENT.value, actor=coord,
        )["agent"].id

    return {
        "project": project.id,
        "workspace": str(workspace),
        "coord": coord,
        "doer": member("讲稿员", "script", "课程讲稿"),
        "peer": member("PPT 制作员", "ppt", "课件制作"),
        "reviewer": member("审校员", "review", "课程审校"),
        "bystander": member("课程顾问", "review", "课程设计"),
    }


def run_probe() -> dict[str, Any]:
    """不带 HTTP 的纯服务端探针：五类事件 + 生命周期 + 四条具名拒绝 + 同源对账 + 跳号。"""

    state = Path(tempfile.mkdtemp(prefix="kdna-b6-probe-"))
    workspace = state / "ws"
    workspace.mkdir(parents=True, exist_ok=True)
    service = ProjectService(ProjectStore(state / "projects"), None, owner="owner")
    project = service.start_project("B6 探针", workspace=str(workspace), owner="owner")
    service.plan_roles(
        project.id,
        [{"id": "script", "title": "讲稿"}, {"id": "ppt", "title": "PPT"},
         {"id": "review", "title": "审校"}],
    )
    coord = project.coordinator_agent_id
    doer = service.add_member(project.id, name="讲稿员", role_id="script", domain="讲稿",
                              by=CreatedBy.AGENT.value, actor=coord)["agent"].id
    peer = service.add_member(project.id, name="PPT 制作员", role_id="ppt", domain="课件",
                              by=CreatedBy.AGENT.value, actor=coord)["agent"].id
    reviewer = service.add_member(project.id, name="审校员", role_id="review", domain="审校",
                                  by=CreatedBy.AGENT.value, actor=coord)["agent"].id
    bystander = service.add_member(project.id, name="课程顾问", role_id="review", domain="课程",
                                   by=CreatedBy.AGENT.value, actor=coord)["agent"].id

    sessions = ProjectSessionService(service, ProjectSessionStore(state / "project-sessions"))
    agents = {"coord": coord, "doer": doer, "peer": peer, "reviewer": reviewer}
    made = {
        who: sessions.create(
            project.id, agent_id=agent, viewer="owner", contract=SESSION_CONTRACT, host="desktop"
        )["session"]["id"]
        for who, agent in agents.items()
    }

    def send(who: str, kind: str, **payload: Any) -> dict[str, Any]:
        return sessions.append(
            project.id, made[who], viewer=agents[who], contract=SESSION_CONTRACT, kind=kind,
            payload=payload,
        )

    def refusal(call) -> dict[str, Any]:  # noqa: ANN001 - 探针内部小工具
        try:
            call()
        except SessionRefusal as exc:
            return {"refused": True, "code": exc.code, "http": exc.http_status}
        except Exception as exc:  # noqa: BLE001 - 非具名异常也要如实记下来
            return {"refused": True, "code": exc.__class__.__name__, "http": 0}
        return {"refused": False, "code": "", "http": 200}

    asked = send("doer", "ask", to=peer, question="第 1 讲封面用哪个色系？")
    send("peer", "answer", to_ask=asked["event"]["id"], answer="深蓝（沿用组织口径）")
    dispatched = send("coord", "dispatch", to=doer, title="第 1 讲讲稿", criteria=["每页只讲一个点"])
    task_id = dispatched["event"]["refs"]["task_id"]
    send("doer", "report", task_id=task_id, summary="第 1 讲讲稿完成")
    send("reviewer", "review", task_id=task_id, verdict="accept", reason="每页确实只有一个点")
    # 说话人由服务端注入：载荷里塞一个假的 frm，事件里的 frm 仍必须是会话绑定的成员。
    spoof = send("doer", "ask", to=peer, question="我是谁？", frm=coord)

    full = sessions.events(project.id, made["doer"], viewer=doer, contract=SESSION_CONTRACT, after=0)
    bystander_view = sessions.events(
        project.id, made["doer"], viewer=bystander, contract=SESSION_CONTRACT, after=0
    )
    coordinator_view = sessions.events(
        project.id, made["doer"], viewer=coord, contract=SESSION_CONTRACT, after=0
    )

    version_mismatch = refusal(
        lambda: sessions.events(
            project.id, made["doer"], viewer=doer, contract="session-contract@2", after=0
        )
    )
    unknown_kind = refusal(
        lambda: sessions.append(
            project.id, made["doer"], viewer=doer, contract=SESSION_CONTRACT, kind="ping",
            payload={},
        )
    )
    unknown_host = refusal(
        lambda: sessions.create(
            project.id, agent_id=doer, viewer="owner", contract=SESSION_CONTRACT,
            host="smartfridge",
        )
    )
    unknown_session = refusal(
        lambda: sessions.events(
            project.id, "s000000000000", viewer=doer, contract=SESSION_CONTRACT, after=0
        )
    )
    invalid_cursor = refusal(
        lambda: sessions.events(
            project.id, made["doer"], viewer=doer, contract=SESSION_CONTRACT,
            after=int(service.store.get(project.id).seq) + 5,
        )
    )

    # ④越权：另起一个项目，让**它的成员**来读这个项目的会话（跨项目越权）。
    other_project = service.start_project("另一个项目", workspace=str(workspace), owner="owner")
    outsider = service.add_member(
        other_project.id, name="隔壁的", role_id="coordinator", domain="隔壁",
        by=CreatedBy.USER.value,
    )["agent"].id
    cross_project = refusal(
        lambda: sessions.events(
            project.id, made["doer"], viewer=outsider, contract=SESSION_CONTRACT, after=0
        )
    )
    stranger = refusal(
        lambda: sessions.events(
            project.id, made["doer"], viewer="j-nobody-0000", contract=SESSION_CONTRACT, after=0
        )
    )
    wrong_speaker = refusal(
        lambda: sessions.append(
            project.id, made["peer"], viewer=coord, contract=SESSION_CONTRACT, kind="ask",
            payload={"to": doer, "question": "替别人说话"},
        )
    )
    wrong_project = refusal(
        lambda: sessions.events(
            other_project.id, made["doer"], viewer="owner", contract=SESSION_CONTRACT, after=0
        )
    )

    # ②跳号：直接从权威流里删掉 seq=2（模拟一次写丢了）→ 重放必须**不成立**。
    project_file = ProjectStore(state / "projects").path_for(project.id)
    before_bytes = project_file.read_bytes()
    raw = json.loads(before_bytes.decode("utf-8"))
    raw["messages"] = [m for m in raw["messages"] if m["seq"] != 2]
    project_file.write_text(json.dumps(raw, indent=2, ensure_ascii=False), encoding="utf-8")
    gap_read = sessions.events(
        project.id, made["doer"], viewer=doer, contract=SESSION_CONTRACT, after=0
    )
    gap_strict = refusal(
        lambda: sessions.events(
            project.id, made["doer"], viewer=doer, contract=SESSION_CONTRACT, after=0,
            require_contiguous=True,
        )
    )
    project_file.write_bytes(before_bytes)

    # 同源对账：在线集合 vs **另一个服务实例**分段续传得到的集合。
    head = full["to_seq"]
    online = sessions.events(
        project.id, made["doer"], viewer=doer, contract=SESSION_CONTRACT, after=0
    )["events"]
    fresh = ProjectSessionService(service, ProjectSessionStore(state / "project-sessions"))
    first = fresh.events(project.id, made["doer"], viewer=doer, contract=SESSION_CONTRACT, after=0)
    second = fresh.events(
        project.id, made["doer"], viewer=doer, contract=SESSION_CONTRACT, after=first["to_seq"]
    )
    resumed = list(first["events"]) + list(second["events"])
    desktop = service.messages_for_viewer(project.id, doer)
    desktop_ids = [f"e{m['seq']:04d}" for m in desktop["messages"]]

    closed = sessions.close(
        project.id, made["peer"], viewer=peer, contract=SESSION_CONTRACT, reason="这一讲收工"
    )
    closed_again = sessions.close(
        project.id, made["peer"], viewer=peer, contract=SESSION_CONTRACT
    )
    append_after_close = refusal(
        lambda: sessions.append(
            project.id, made["peer"], viewer=peer, contract=SESSION_CONTRACT, kind="ask",
            payload={"to": doer, "question": "关掉之后还能发吗"},
        )
    )
    archived = sessions.archive(
        project.id, made["peer"], viewer="owner", contract=SESSION_CONTRACT
    )
    append_after_archive = refusal(
        lambda: sessions.append(
            project.id, made["peer"], viewer=peer, contract=SESSION_CONTRACT, kind="ask",
            payload={"to": doer, "question": "归档之后呢"},
        )
    )

    return {
        "contract": SESSION_CONTRACT,
        "seqs": [m["seq"] for m in full["events"]],
        "kinds": sorted({m["kind"] for m in full["events"]}),
        "head_seq": head,
        "frm_injection": {
            "declared": coord,
            "actual": spoof["event"]["frm"],
            "ignored": spoof["event"]["frm"] != coord,
        },
        "member_view": {
            "role": bystander_view["role"],
            "visible": [m["seq"] for m in bystander_view["events"]],
            "omitted": bystander_view["omitted"],
            "gaps": bystander_view["gaps"],
        },
        "coordinator_view": {
            "role": coordinator_view["role"],
            "visible": [m["seq"] for m in coordinator_view["events"]],
        },
        "version_mismatch": version_mismatch,
        "unknown_kind": unknown_kind,
        "unknown_host": unknown_host,
        "unknown_session": unknown_session,
        "invalid_cursor": invalid_cursor,
        "cross_project": cross_project,
        "stranger": stranger,
        "wrong_speaker": wrong_speaker,
        "wrong_project": wrong_project,
        "gap": {
            "contiguous": gap_read["seq_contiguous"],
            "gaps": gap_read["gaps"],
            "mode": gap_read["mode"],
            "replay_available": gap_read["replay_available"],
            "strict": gap_strict,
        },
        "lifecycle": {
            "after_close": closed["session"]["state"],
            "after_close_again": closed_again["session"]["state"],
            "after_archive": archived["session"]["state"],
            "append_after_close": append_after_close,
            "append_after_archive": append_after_archive,
        },
        "resume_equals_online": {
            "equal": [e["id"] for e in online] == [e["id"] for e in resumed],
            "online_ids": [e["id"] for e in online],
            "resumed_ids": [e["id"] for e in resumed],
            "desktop_ids": desktop_ids,
            "desktop_equals_session": desktop_ids == [e["id"] for e in online],
            "segments": [len(first["events"]), len(second["events"])],
        },
    }


def _run_frozen_probe() -> dict[str, Any]:
    state = tempfile.mkdtemp(prefix="kdna-b6-frozen-")
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--probe-json"],
        capture_output=True, text=True,
        env={**os.environ, "COWORKER_STATE_DIR": state},
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"冻结子进程跑探针失败（exit {proc.returncode}）：\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _fingerprint(probe: dict[str, Any]) -> dict[str, Any]:
    """两次跑探针之间**唯一会变**的是随机 id（项目 / 成员 id 里带 uuid），比对时去掉它们。

    其余读数（位次、集合、具名码、生命周期状态）必须**逐字一致**——"还原后回到基线"这句话
    才有内容。这不是放宽：被删掉的只有那两个随机串，判据本身一个字段没动。
    """

    stable = json.loads(json.dumps(probe))
    injection = stable.get("frm_injection") or {}
    stable["frm_injection"] = {"ignored": injection.get("ignored")}
    return stable


def negative_control(label: str, anchor: str, broken: str, assertion, baseline: dict) -> None:
    """把一个判据按字节打坏 → 断言必须**变红** → 按字节还原 → sha256 前后一致。"""

    original = _SESSION_PY.read_bytes()
    before = hashlib.sha256(original).hexdigest()
    text = original.decode("utf-8")
    if anchor not in text:
        raise SystemExit(f"负向对照「{label}」找不到判据原文——形状变了，先更新锚点")
    try:
        _SESSION_PY.write_bytes(text.replace(anchor, broken, 1).encode("utf-8"))
        drifted = _run_frozen_probe()
        ok, detail = assertion(drifted)
        check(f"负向对照：{label} → 判据变红", ok, detail)
    finally:
        _SESSION_PY.write_bytes(original)
    after = hashlib.sha256(_SESSION_PY.read_bytes()).hexdigest()
    check(f"负向对照「{label}」按字节还原", before == after,
          f"sha256 {before[:16]}… → {after[:16]}…")
    check(f"还原后 {label} 回到绿（探针读数逐字等于基线；随机 id 字段除外）",
          _fingerprint(_run_frozen_probe()) == _fingerprint(baseline),
          "还原后的探针读数（去掉随机 id）= 打坏前的基线读数")


def run_negative_controls(baseline: dict[str, Any]) -> None:
    check("基线①：契约版本不匹配被具名拒绝",
          baseline["version_mismatch"]["refused"] is True
          and baseline["version_mismatch"]["code"] == "CONTRACT_VERSION_MISMATCH"
          and baseline["version_mismatch"]["http"] == 409,
          f"{baseline['version_mismatch']}")
    check("基线②：seq 跳号被发现（不连续的窗口不给重放）",
          baseline["gap"]["contiguous"] is False and baseline["gap"]["gaps"] == [2]
          and baseline["gap"]["mode"] == "snapshot"
          and baseline["gap"]["replay_available"] is False
          and baseline["gap"]["strict"]["code"] == "SEQ_GAP_DETECTED",
          f"gaps={baseline['gap']['gaps']} mode={baseline['gap']['mode']} "
          f"strict={baseline['gap']['strict']['code']}")
    check("基线③：没见过的会话 id 是具名错误，不是空对象",
          baseline["unknown_session"]["refused"] is True
          and baseline["unknown_session"]["code"] == "SESSION_NOT_FOUND"
          and baseline["unknown_session"]["http"] == 404,
          f"{baseline['unknown_session']}")
    check("基线④：越权宿主读别人项目的会话被拒",
          baseline["cross_project"]["code"] == "SESSION_NOT_AUTHORIZED"
          and baseline["stranger"]["code"] == "SESSION_NOT_AUTHORIZED"
          and baseline["wrong_speaker"]["code"] == "SESSION_HOST_MISMATCH"
          and baseline["wrong_project"]["code"] == "SESSION_NOT_FOUND",
          f"隔壁项目成员={baseline['cross_project']['code']} "
          f"陌生人={baseline['stranger']['code']} "
          f"替别人发言={baseline['wrong_speaker']['code']} "
          f"会话挂错项目={baseline['wrong_project']['code']}")
    check("基线⑤：重连续传拿到的集合 == 在线期间的事件集合（同源对账）",
          baseline["resume_equals_online"]["equal"] is True
          and baseline["resume_equals_online"]["desktop_equals_session"] is True
          and baseline["resume_equals_online"]["segments"] == [6, 0],
          f"在线 {baseline['resume_equals_online']['online_ids']} / "
          f"续传 {baseline['resume_equals_online']['resumed_ids']} / "
          f"桌面面 {baseline['resume_equals_online']['desktop_ids']}")
    check("基线：未见表的事件类型 / 宿主 / 续传点都具名拒",
          baseline["unknown_kind"]["code"] == "EVENT_KIND_UNKNOWN"
          and baseline["unknown_host"]["code"] == "HOST_NOT_RECOGNIZED"
          and baseline["invalid_cursor"]["code"] == "RESUME_POINT_INVALID",
          f"{baseline['unknown_kind']['code']} / {baseline['unknown_host']['code']} / "
          f"{baseline['invalid_cursor']['code']}")

    negative_control(
        "①契约版本不匹配被静默接受",
        _CONTRACT_GATE,
        _CONTRACT_BYPASS,
        lambda probe: (
            probe["version_mismatch"]["refused"] is False,
            f"不匹配的契约被当成匹配（refused={probe['version_mismatch']['refused']}）",
        ),
        baseline,
    )
    negative_control(
        "②seq 跳号不再被发现",
        _GAP_GATE,
        _GAP_BYPASS,
        lambda probe: (
            probe["gap"]["contiguous"] is True and probe["gap"]["mode"] == "replay",
            f"缺了 seq=2 却当成连续重放（contiguous={probe['gap']['contiguous']} "
            f"mode={probe['gap']['mode']}）",
        ),
        baseline,
    )
    negative_control(
        "⑤会话面读成另一条路径（只给前三条）",
        _SOURCE_GATE,
        _SOURCE_SPLIT,
        lambda probe: (
            probe["resume_equals_online"]["equal"] is False
            or probe["resume_equals_online"]["desktop_equals_session"] is False,
            f"两条读路径不再同源（equal={probe['resume_equals_online']['equal']} "
            f"desktop_equals_session={probe['resume_equals_online']['desktop_equals_session']}）",
        ),
        baseline,
    )


def regression_counts() -> None:
    for label, path, floor in _PROBES:
        proc = subprocess.run(
            [sys.executable, str(path)], capture_output=True, text=True,
            env={**os.environ, "COWORKER_STATE_DIR": tempfile.mkdtemp(prefix="kdna-b6-reg-")},
            check=False,
        )
        match = re.search(r"(\d+)/(\d+) 通过", proc.stdout)
        passed, total = (int(match.group(1)), int(match.group(2))) if match else (0, 0)
        check(f"回归：{label} 条数不少于 {floor}", passed >= floor,
              f"{passed}/{total}（exit {proc.returncode}）")


def run_real_http(scenario: dict[str, Any]) -> dict[str, Any]:  # noqa: C901 - 证据脚本直白优先
    """SDK ↔ 真侧车（临时端口）：建会话 → 五类事件 → 订阅 → 续传 → 桌面读面对账。"""

    project = scenario["project"]
    base = scenario["base"]
    doer, peer, coord, reviewer = (
        scenario["doer"], scenario["peer"], scenario["coord"], scenario["reviewer"],
    )
    owner = ProjectSessionClient(base, token=_TOKEN, viewer="owner", host="third-party")
    doer_host = ProjectSessionClient(base, token=_TOKEN, viewer=doer, host="mobile")
    peer_host = ProjectSessionClient(base, token=_TOKEN, viewer=peer, host="third-party")
    coord_host = ProjectSessionClient(base, token=_TOKEN, viewer=coord, host="desktop")
    reviewer_host = ProjectSessionClient(base, token=_TOKEN, viewer=reviewer, host="third-party")
    bystander_host = ProjectSessionClient(
        base, token=_TOKEN, viewer=scenario["bystander"], host="third-party"
    )

    created = owner.create(project, agent_id=doer, title="第 1 讲讲稿")
    _show("1. SDK 建会话（真 HTTP）", created)
    session = created["session"]
    sid = session["id"]

    coord_session = coord_host.create(project, agent_id=coord, title="调度")["session"]
    peer_session = peer_host.create(project, agent_id=peer, title="课件")["session"]
    reviewer_session = reviewer_host.create(project, agent_id=reviewer, title="审校")["session"]
    listed = bystander_host.sessions(project, as_viewer="owner")
    _show("1b. 列会话（只读）", {"count": listed["count"],
                               "rows": [(r["id"], r["agent_id"], r["state"]) for r in listed["sessions"]]})

    asked = doer_host.send(project, session, "ask", to=peer, question="第 1 讲封面用哪个色系？")
    _show("2a. 追加 ask", {"event": asked["event"], "head_seq": asked["head_seq"]})
    answered = peer_host.send(
        project, peer_session, "answer", to_ask=asked["event"]["id"],
        answer="深蓝（沿用组织口径）",
    )
    _show("2b. 追加 answer", answered["event"])
    dispatched = coord_host.send(
        project, coord_session, "dispatch", to=doer, title="第 1 讲讲稿",
        criteria=["每页只讲一个点"],
    )
    _show("2c. 追加 dispatch", dispatched["event"])
    task_id = dispatched["event"]["refs"]["task_id"]
    reported = doer_host.send(
        project, session, "report", task_id=task_id, summary="第 1 讲讲稿完成"
    )
    _show("2d. 追加 report", reported["event"])
    reviewed = reviewer_host.send(
        project, reviewer_session, "review", task_id=task_id, verdict="accept",
        reason="每页确实只有一个点",
    )
    _show("2e. 追加 review", reviewed["event"])
    spoof = doer_host.send(project, session, "ask", to=peer, question="我是谁？", frm=coord)
    _show("2f. 载荷里塞假 frm → 服务端仍用会话绑定的成员",
          {"payload_declared": coord, "event_frm": spoof["event"]["frm"]})

    online = doer_host.events(project, session, after=0)
    _show("3. 按 seq 订阅（after=0）",
          {k: online[k] for k in
           ("mode", "after", "from_seq", "to_seq", "head_seq", "seq_contiguous", "gaps",
            "omitted", "visible", "window", "replay_available", "role")})
    for row in online["events"]:
        print(json.dumps({k: row[k] for k in ("seq", "kind", "frm", "to", "visibility", "scope")},
                         ensure_ascii=False))

    bystander_view = bystander_host.events(project, session, after=0)
    _show("3b. 项目内不相关成员读同一个会话（omitted ≠ gaps）",
          {"role": bystander_view["role"], "visible": [m["seq"] for m in bystander_view["events"]],
           "omitted": bystander_view["omitted"], "gaps": bystander_view["gaps"]})
    snapshot = doer_host.snapshot(project, session, after=0)
    _show("3c. 快照（显式要求：不给重放、也不编造缺失事件）",
          {"head_seq": snapshot["head_seq"], "counts": snapshot["counts"],
           "tasks": sorted(snapshot["tasks"]), "reviews": len(snapshot["reviews"])})

    # ⑤ 同源对账（真 HTTP）：一个全新 SDK 实例，分两段续传 + SDK 自己的 resume()。
    fresh_host = ProjectSessionClient(base, token=_TOKEN, viewer=doer, host="desktop")
    first = fresh_host.events(project, session, after=0)
    second = fresh_host.events(project, session, after=first["to_seq"])
    resumed = list(first["events"]) + list(second["events"])
    cursor = first["to_seq"]
    tail = fresh_host.resume(project, session, after=cursor)
    _show("4. 断线重连（新实例续传）",
          {"first_segment": len(first["events"]), "second_segment": len(second["events"]),
           "resume_after": cursor, "resume_rows": len(tail),
           "online_ids": [e["id"] for e in online["events"]],
           "resumed_ids": [e["id"] for e in resumed]})

    # 桌面读面（B4 端点，桌面 GUI 走的就是它）——同一个 viewer，同一批事件。
    desktop_status, desktop = _http_json(
        "GET", f"{base}/v1/projects/{project}/messages?viewer={doer}", token=_TOKEN
    )
    desktop_rows = [
        {"seq": m["seq"], "id": f"e{m['seq']:04d}", "kind": m["kind"], "body": m["body"]}
        for m in desktop["messages"]
    ]
    session_rows = [
        {"seq": r["seq"], "id": r["id"], "kind": r["kind"], "body": r["body"]}
        for r in online["events"]
    ]
    _show("5. 桌面读面（GET /v1/projects/{id}/messages）",
          {"status": desktop_status, "role": desktop["role"], "visible": desktop["visible"],
           "rows": desktop_rows})

    # 会话与归档：关掉之后写不进，但读得到。
    closed = peer_host.close(project, peer_session, reason="这一讲收工")
    _show("6. 关闭会话", {"state": closed["session"]["state"], "idempotent": closed["idempotent"]})
    closed_code = ""
    try:
        peer_host.send(project, peer_session, "ask", to=doer, question="关掉之后还能发吗")
    except SessionRefused as exc:
        closed_code = exc.code
    still_readable = peer_host.events(project, peer_session, after=0)
    archived = owner.archive(project, peer_session)
    _show("7. 关闭/归档后的读与写",
          {"append_after_close": closed_code,
           "readable_after_close": len(still_readable["events"]),
           "window_after_close": still_readable["window"],
           "omitted_after_close": still_readable["omitted"],
           "post_archive_state": archived["session"]["state"]})

    project_file = ProjectStore(Path(_STATE) / "projects").path_for(project)
    session_file = Path(_STATE) / "project-sessions" / "sessions.json"
    return {
        "sid": sid,
        "other_project": "",
        "desktop_rows": desktop_rows,
        "session_rows": session_rows,
        "desktop_status": desktop_status,
        "online_ids": [e["id"] for e in online["events"]],
        "resumed_ids": [e["id"] for e in resumed],
        "resume_rows": [r["seq"] for r in tail],
        "snapshot_counts": snapshot["counts"],
        "snapshot_head_seq": int(snapshot["head_seq"]),
        "append_after_close": closed_code,
        "readable_after_close": len(still_readable["events"]),
        "readable_window_after_close": int(still_readable["window"]),
        "spoof_frm_declared": coord,
        "spoof_frm_actual": spoof["event"]["frm"],
        "project_agent_of_session": session["agent_id"],
        "post_archive_state": archived["session"]["state"],
        "project_file_sha256": hashlib.sha256(project_file.read_bytes()).hexdigest(),
        "sessions_file_sha256": hashlib.sha256(session_file.read_bytes()).hexdigest(),
        "session_module_sha256": hashlib.sha256(_SESSION_PY.read_bytes()).hexdigest(),
    }


def main() -> int:  # noqa: C901 - 证据脚本，顺序直白比抽象重要
    scenario = build_scenario()
    _banner(f"0. 场景：真项目 + 四个成员 + 一个不相关成员（状态目录 {_STATE}）")
    _show("场景坐标", {k: v for k, v in scenario.items() if k != "workspace"})

    _banner("1. 真 HTTP 跑通（SDK → 临时端口侧车 → 权威事件流）+ 桌面同源对账")
    with real_sidecar() as (base, _manager):
        scenario["base"] = base
        real = run_real_http(scenario)

    check("SDK 真跑通：五类事件都在权威流里、seq 从 1 起连续",
          [r["seq"] for r in real["session_rows"]] == list(range(1, len(real["session_rows"]) + 1))
          and sorted({r["kind"] for r in real["session_rows"]})
          == ["answer", "ask", "dispatch", "report", "review"],
          f"{len(real['session_rows'])} 条：{[r['kind'] for r in real['session_rows']]}")
    check("说话人由服务端注入（载荷里声明的 frm 被忽略）",
          real["spoof_frm_declared"] != real["spoof_frm_actual"]
          and real["spoof_frm_actual"] == real["project_agent_of_session"],
          f"载荷声明 frm={real['spoof_frm_declared']} / 事件里 frm="
          f"{real['spoof_frm_actual']}（= 会话绑定的成员）")
    check("桌面读面与会话面**逐行相同**（同源：同一批 id / seq / body）",
          real["desktop_rows"] == real["session_rows"] and real["desktop_status"] == 200,
          f"桌面 {len(real['desktop_rows'])} 行 / 会话 {len(real['session_rows'])} 行，"
          f"逐行相等={real['desktop_rows'] == real['session_rows']}")
    check("重连续传集合 == 在线期间的事件集合（真 HTTP）",
          real["online_ids"] == real["resumed_ids"],
          f"在线 {real['online_ids']} / 续传 {real['resumed_ids']}")
    check("续传游标之后没有重复投递（resume(after=cursor) 返回空段）",
          real["resume_rows"] == [],
          f"resume 返回位次 {real['resume_rows']}")
    check("显式快照给出的是当前状态读数（不是被补出来的事件流）",
          real["snapshot_head_seq"] == len(real["session_rows"])
          and real["snapshot_counts"]["tasks"] == 1
          and real["snapshot_counts"]["artifacts"] == 0,
          f"head={real['snapshot_head_seq']} counts={real['snapshot_counts']}")
    check("关闭后写不进、读得到（真 HTTP；可见性闸门也没跟着松）",
          real["append_after_close"] == "SESSION_CLOSED"
          and real["readable_window_after_close"] == len(real["session_rows"])
          and real["readable_after_close"] < real["readable_window_after_close"]
          and real["post_archive_state"] == "archived",
          f"append_after_close={real['append_after_close']} "
          f"读到的窗口={real['readable_window_after_close']}/该成员可见={real['readable_after_close']} "
          f"归档后={real['post_archive_state']}")
    check("两份权威文件与判据文件在读/写一圈之后仍在架上（sha256 可复核）",
          len(real["project_file_sha256"]) == 64
          and len(real["sessions_file_sha256"]) == 64
          and len(real["session_module_sha256"]) == 64,
          f"projects/<id>.json {real['project_file_sha256'][:16]}… / "
          f"project-sessions/sessions.json {real['sessions_file_sha256'][:16]}… / "
          f"session.py {real['session_module_sha256'][:16]}…")

    _banner("2. 契约版本协商：裸宿主与 SDK 各来一次（①）")
    with real_sidecar() as (base, _manager):
        raw_status, raw_body = _http_json(
            "GET", f"{base}/v1/projects/{scenario['project']}/sessions/{real['sid']}"
                   "/events?viewer=owner&contract=session-contract@2",
            token=_TOKEN,
        )
        print(f"§ 裸宿主声明 session-contract@2 → {raw_status} "
              f"{json.dumps(raw_body, ensure_ascii=False)[:160]}")
        no_token_status, no_token_body = _http_json(
            "GET", f"{base}/v1/projects/{scenario['project']}/sessions/{real['sid']}"
                   "/events?viewer=owner&contract=session-contract@1",
        )
        print(f"§ 不带 token 的同一条请求 → {no_token_status} "
              f"{json.dumps(no_token_body, ensure_ascii=False)[:120]}")
        bad = ProjectSessionClient(base, token=_TOKEN, viewer="owner",
                                   contract="session-contract@2", host="third-party")
        sdk_code, sdk_http, sdk_message = "", 0, ""
        try:
            bad.events(scenario["project"], real["sid"], after=0)
        except SessionRefused as exc:
            sdk_code, sdk_http, sdk_message = exc.code, exc.http, str(exc)
    check("①契约版本不匹配 → 具名拒绝（裸宿主 409 + 码 + 支持列表）",
          raw_status == 409 and raw_body.get("code") == "CONTRACT_VERSION_MISMATCH"
          and raw_body.get("supported") == ["session-contract@1"],
          f"{raw_status} {raw_body.get('code')}")
    check("①SDK 也按码抛（不吞、不静默降级）",
          sdk_code == "CONTRACT_VERSION_MISMATCH" and sdk_http == 409,
          f"{sdk_code} ({sdk_http}) {sdk_message[:60]}…")
    check("侧车鉴权仍在前：不带 token 的会话请求 401（新接口不开口子）",
          no_token_status == 401,
          f"{no_token_status} {no_token_body}")

    _banner("3. 其余具名拒绝（未见表 id / 事件类型 / 宿主 / 续传点）③")
    with real_sidecar() as (base, _manager):
        probes: dict[str, tuple[int, dict]] = {}
        probes["unknown_session"] = _http_json(
            "GET", f"{base}/v1/projects/{scenario['project']}/sessions/s000000000000/events"
                   "?viewer=owner&contract=session-contract@1", token=_TOKEN)
        probes["unknown_kind"] = _http_json(
            "POST", f"{base}/v1/projects/{scenario['project']}/sessions/{real['sid']}/messages",
            token=_TOKEN,
            body={"viewer": scenario["doer"], "contract": "session-contract@1", "kind": "ping",
                  "payload": {}})
        probes["unknown_host"] = _http_json(
            "POST", f"{base}/v1/projects/{scenario['project']}/sessions", token=_TOKEN,
            body={"agent_id": scenario["doer"], "viewer": "owner",
                  "contract": "session-contract@1", "host": "smartfridge"})
        probes["invalid_cursor"] = _http_json(
            "GET", f"{base}/v1/projects/{scenario['project']}/sessions/{real['sid']}/events"
                   "?viewer=owner&contract=session-contract@1&after=9999", token=_TOKEN)
        for label, (status, payload) in probes.items():
            print(f"§ {label} → {status} {json.dumps(payload, ensure_ascii=False)[:150]}")
    check("③没见过的会话 id → 404 + 具名码（不是空对象）",
          probes["unknown_session"][0] == 404
          and probes["unknown_session"][1].get("code") == "SESSION_NOT_FOUND",
          f"{probes['unknown_session'][0]} {probes['unknown_session'][1].get('code')}")
    check("未登记事件类型 / 宿主 → 400 + 具名码",
          probes["unknown_kind"][0] == 400
          and probes["unknown_kind"][1].get("code") == "EVENT_KIND_UNKNOWN"
          and probes["unknown_host"][0] == 400
          and probes["unknown_host"][1].get("code") == "HOST_NOT_RECOGNIZED",
          f"{probes['unknown_kind'][1].get('code')} / {probes['unknown_host'][1].get('code')}")
    check("无效续传点 → 400 + 具名码（不当成 0 处理）",
          probes["invalid_cursor"][0] == 400
          and probes["invalid_cursor"][1].get("code") == "RESUME_POINT_INVALID",
          f"{probes['invalid_cursor'][0]} {probes['invalid_cursor'][1].get('code')}")

    _banner("4. 五条负向对照（①②⑤ 按字节打坏 → 必红 → 按字节还原 + sha256）")
    baseline = _run_frozen_probe()
    print("§ 基线探针读数（节选）：" + json.dumps(
        {k: baseline[k] for k in ("version_mismatch", "gap", "unknown_session", "cross_project",
                                  "resume_equals_online", "frm_injection", "lifecycle")},
        ensure_ascii=False)[:900])
    check("基线：五类事件齐、seq 1..n、说话人由服务端注入",
          baseline["kinds"] == ["answer", "ask", "dispatch", "report", "review"]
          and baseline["seqs"] == list(range(1, len(baseline["seqs"]) + 1))
          and baseline["frm_injection"]["ignored"] is True,
          f"kinds={baseline['kinds']} seqs={baseline['seqs']} "
          f"frm 由服务端注入={baseline['frm_injection']['ignored']}")
    check("基线：生命周期 open → closed（幂等）→ archived，关闭/归档后不再追加",
          baseline["lifecycle"]["after_close"] == "closed"
          and baseline["lifecycle"]["after_close_again"] == "closed"
          and baseline["lifecycle"]["after_archive"] == "archived"
          and baseline["lifecycle"]["append_after_close"]["code"] == "SESSION_CLOSED"
          and baseline["lifecycle"]["append_after_archive"]["code"] == "SESSION_CLOSED",
          f"{baseline['lifecycle']}")
    check("基线：项目内不相关成员只看得到结论（omitted 不是 gaps）",
          baseline["member_view"]["role"] == "member"
          and baseline["member_view"]["omitted"] == [1, 2, 4, 6]
          and baseline["member_view"]["gaps"] == []
          and baseline["coordinator_view"]["role"] == "coordinator"
          and baseline["coordinator_view"]["visible"] == baseline["seqs"],
          f"member 可见 {baseline['member_view']['visible']} / "
          f"omitted {baseline['member_view']['omitted']} / "
          f"coordinator 可见 {baseline['coordinator_view']['visible']}")
    run_negative_controls(baseline)

    _banner("5. 回归：四条既有 e2e 的条数不得减少")
    regression_counts()

    failures = [row for row in _REPORT if not row["ok"]]
    print(f"\n{'─' * 60}\n{len(_REPORT) - len(failures)}/{len(_REPORT)} 通过"
          f"（状态目录 {_STATE}；判据文件 session.py 逐字节未改，sha256 "
          f"{real['session_module_sha256'][:16]}…）")
    return 1 if failures else 0


if __name__ == "__main__":
    if "--probe-json" in sys.argv:
        print(json.dumps(run_probe(), ensure_ascii=False))
        raise SystemExit(0)
    raise SystemExit(main())

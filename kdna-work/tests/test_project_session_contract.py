"""B6 / 17o 单元门 —— 会话契约（生命周期 / 绑定不可变 / 具名拒绝 / 跳号 / 同源）。

跑：``cd kdna-work && python -m pytest tests/test_project_session_contract.py -q``

这一层是服务端语义的门（端到端的门在 ``e2e-workspace/verify_session_contract.py``：
真 HTTP + SDK + 五条负向对照 + 四条既有 e2e 的条数）。这里守的是同一批判据在**单元粒度**上
不被悄悄放宽：**每一条拒绝都要点名码**，绑定改动必须拒，建会话不许污染消息流。
"""

from __future__ import annotations

import json

import pytest

from coworker.projects import (
    REFUSAL_HTTP,
    SESSION_CONTRACT,
    CreatedBy,
    MessageKind,
    ProjectError,
    ProjectSession,
    ProjectSessionService,
    ProjectSessionStore,
    ProjectService,
    ProjectStore,
    SessionRefusal,
)


@pytest.fixture()
def world(tmp_path):
    """一个真项目 + 四个成员 + 会话服务（全是临时目录，不碰 ~/.kdnawork）。"""

    service = ProjectService(ProjectStore(tmp_path / "projects"), None, owner="owner")
    project = service.start_project("会话门", workspace=str(tmp_path / "ws"), owner="owner")
    service.plan_roles(
        project.id,
        [{"id": "script", "title": "讲稿"}, {"id": "review", "title": "审校"}],
    )
    coord = project.coordinator_agent_id

    def member(name: str, role: str) -> str:
        return service.add_member(
            project.id, name=name, role_id=role, domain=name,
            by=CreatedBy.AGENT.value, actor=coord,
        )["agent"].id

    doer, peer, reviewer = member("讲稿员", "script"), member("PPT 员", "script"), member("审校员", "review")
    sessions = ProjectSessionService(service, ProjectSessionStore(tmp_path / "project-sessions"))
    return {
        "service": service,
        "sessions": sessions,
        "project": project.id,
        "coord": coord,
        "doer": doer,
        "peer": peer,
        "reviewer": reviewer,
        "tmp_path": tmp_path,
    }


def _open(world, who: str, *, viewer: str = "owner") -> str:
    return world["sessions"].create(
        world["project"], agent_id=world[who], viewer=viewer, contract=SESSION_CONTRACT,
        host="desktop",
    )["session"]["id"]


def _code(call) -> str:
    with pytest.raises(SessionRefusal) as caught:
        call()
    return caught.value.code


# ── 契约面 ─────────────────────────────────────────────────────────────────
def test_contract_has_exactly_the_five_first_class_event_kinds():
    """这一版**不许**另造事件类型：五类就是五类（契约门 / 对象模型都按这个核）。"""

    kinds = [k.value for k in MessageKind]
    assert kinds == ["ask", "answer", "dispatch", "report", "review"]
    assert len(kinds) == 5
    assert REFUSAL_HTTP["SESSION_NOT_AUTHORIZED"] == 403
    assert REFUSAL_HTTP["CONTRACT_VERSION_MISMATCH"] == 409


def test_session_id_is_immutable_and_binding_change_is_refused(world):
    sid = _open(world, "doer")
    record = ProjectSession.from_dict(world["sessions"].store.get(sid).to_dict())
    assert record.project_id == world["project"] and record.agent_id == world["doer"]
    record.agent_id = world["peer"]  # 换人接着用 = 非法
    with pytest.raises(SessionRefusal) as caught:
        world["sessions"].store.update(record)
    assert caught.value.code == "SESSION_BINDING_MISMATCH"


def test_unknown_session_id_is_a_named_error_not_an_empty_object(world):
    assert _code(
        lambda: world["sessions"].events(
            world["project"], "s000000000000", viewer="owner", contract=SESSION_CONTRACT
        )
    ) == "SESSION_NOT_FOUND"
    assert _code(
        lambda: world["sessions"].events(
            world["project"], "not-a-session", viewer="owner", contract=SESSION_CONTRACT
        )
    ) == "SESSION_NOT_FOUND"


def test_contract_version_mismatch_is_named_and_never_downgraded(world):
    sid = _open(world, "doer")
    assert _code(
        lambda: world["sessions"].events(
            world["project"], sid, viewer="owner", contract="session-contract@2"
        )
    ) == "CONTRACT_VERSION_MISMATCH"
    assert _code(
        lambda: world["sessions"].events(
            world["project"], sid, viewer="owner", contract=""
        )
    ) == "CONTRACT_VERSION_MISMATCH"


def test_host_must_be_declared_and_known(world):
    assert _code(
        lambda: world["sessions"].create(
            world["project"], agent_id=world["doer"], viewer="owner",
            contract=SESSION_CONTRACT, host="smartfridge",
        )
    ) == "HOST_NOT_RECOGNIZED"


def test_creating_a_session_does_not_touch_the_user_visible_message_stream(world):
    """会话是实现层：开会话**不**往五类事件流里写任何东西。"""

    before = world["service"].store.get(world["project"])
    _open(world, "doer")
    after = world["service"].store.get(world["project"])
    assert after.seq == before.seq
    assert len(after.messages) == len(before.messages)


# ── 生命周期 ───────────────────────────────────────────────────────────────
def test_lifecycle_close_is_idempotent_and_archive_is_terminal(world):
    sid = _open(world, "peer")
    first = world["sessions"].close(
        world["project"], sid, viewer=world["peer"], contract=SESSION_CONTRACT, reason="收工"
    )
    again = world["sessions"].close(world["project"], sid, viewer=world["peer"], contract=SESSION_CONTRACT)
    assert first["session"]["state"] == "closed" and again["session"]["state"] == "closed"
    assert _code(
        lambda: world["sessions"].append(
            world["project"], sid, viewer=world["peer"], contract=SESSION_CONTRACT,
            kind="ask", payload={"to": world["doer"], "question": "关掉之后还能发吗"},
        )
    ) == "SESSION_CLOSED"
    archived = world["sessions"].archive(world["project"], sid, viewer="owner", contract=SESSION_CONTRACT)
    assert archived["session"]["state"] == "archived"
    # 归档不删：事件流还在（会话只是关掉入口）。
    assert world["sessions"].events(
        world["project"], sid, viewer="owner", contract=SESSION_CONTRACT
    )["ok"] is True
    # 归档也是幂等的：第二次不报错，也不改时间戳。
    again_archived = world["sessions"].archive(
        world["project"], sid, viewer="owner", contract=SESSION_CONTRACT
    )
    assert again_archived["session"]["state"] == "archived"
    assert again_archived["session"]["archived_at"] == archived["session"]["archived_at"]
    # 归档是终态：关它会被具名拒绝（不是静默忽略）。
    assert _code(
        lambda: world["sessions"].close(
            world["project"], sid, viewer="owner", contract=SESSION_CONTRACT
        )
    ) == "SESSION_CLOSED"


def test_append_after_archive_is_refused(world):
    sid = _open(world, "peer")
    world["sessions"].archive(world["project"], sid, viewer="owner", contract=SESSION_CONTRACT)
    assert _code(
        lambda: world["sessions"].append(
            world["project"], sid, viewer=world["peer"], contract=SESSION_CONTRACT,
            kind="ask", payload={"to": world["doer"], "question": "归档之后呢"},
        )
    ) == "SESSION_CLOSED"


# ── 消息：说话人由服务端注入 ───────────────────────────────────────────────
def test_speaker_is_injected_server_side_and_payload_frm_is_ignored(world):
    sid = _open(world, "doer")
    event = world["sessions"].append(
        world["project"], sid, viewer=world["doer"], contract=SESSION_CONTRACT, kind="ask",
        payload={"to": world["peer"], "question": "我是谁？", "frm": world["coord"]},
    )["event"]
    assert event["frm"] == world["doer"]
    assert event["seq"] == 1


def test_append_requires_the_bound_member_and_a_known_kind(world):
    sid = _open(world, "peer")
    assert _code(
        lambda: world["sessions"].append(
            world["project"], sid, viewer=world["coord"], contract=SESSION_CONTRACT,
            kind="ask", payload={"to": world["doer"], "question": "替别人说话"},
        )
    ) == "SESSION_HOST_MISMATCH"
    assert _code(
        lambda: world["sessions"].append(
            world["project"], sid, viewer=world["peer"], contract=SESSION_CONTRACT,
            kind="ping", payload={},
        )
    ) == "EVENT_KIND_UNKNOWN"
    assert _code(
        lambda: world["sessions"].append(
            world["project"], sid, viewer=world["peer"], contract=SESSION_CONTRACT,
            kind="ask", payload={"to": world["doer"]},
        )
    ) == "PAYLOAD_INVALID"


# ── 可见性（复用 B4，不另写一套） ──────────────────────────────────────────
def test_visibility_comes_from_the_b4_funnel(world):
    doer_sid = _open(world, "doer")
    tasks = world["sessions"].append(
        world["project"], doer_sid, viewer=world["doer"], contract=SESSION_CONTRACT, kind="ask",
        payload={"to": world["peer"], "question": "过程消息"},
    )
    dispatched = world["service"].dispatch(
        world["project"], frm=world["coord"], to=world["doer"], title="结论消息",
        criteria=["每页一个点"],
    )
    coordinator_view = world["sessions"].events(
        world["project"], doer_sid, viewer=world["coord"], contract=SESSION_CONTRACT, after=0
    )
    member_view = world["sessions"].events(
        world["project"], doer_sid, viewer=world["reviewer"], contract=SESSION_CONTRACT, after=0
    )
    assert tasks["event"]["seq"] == 1 and dispatched["task"].id
    assert [m["seq"] for m in coordinator_view["events"]] == [1, 2]
    assert [m["seq"] for m in member_view["events"]] == [2]
    assert member_view["omitted"] == [1]
    assert member_view["gaps"] == []


def test_outsiders_and_wrong_project_are_refused(world):
    sid = _open(world, "doer")
    other = world["service"].start_project("隔壁", workspace=str(world["tmp_path"] / "x"), owner="owner")
    outsider = world["service"].add_member(
        other.id, name="隔壁的", role_id="coordinator", domain="隔壁", by=CreatedBy.USER.value
    )["agent"].id
    assert _code(
        lambda: world["sessions"].events(
            world["project"], sid, viewer=outsider, contract=SESSION_CONTRACT
        )
    ) == "SESSION_NOT_AUTHORIZED"
    assert _code(
        lambda: world["sessions"].events(
            world["project"], sid, viewer="j-nobody-0000", contract=SESSION_CONTRACT
        )
    ) == "SESSION_NOT_AUTHORIZED"
    assert _code(
        lambda: world["sessions"].events(
            other.id, sid, viewer="owner", contract=SESSION_CONTRACT
        )
    ) == "SESSION_NOT_FOUND"


# ── 断线 / 重连 ────────────────────────────────────────────────────────────
def test_resume_equals_online_and_invalid_cursor_is_named(world):
    sid = _open(world, "doer")
    for index in range(3):
        world["sessions"].append(
            world["project"], sid, viewer=world["doer"], contract=SESSION_CONTRACT, kind="ask",
            payload={"to": world["peer"], "question": f"第 {index} 问"},
        )
    online = world["sessions"].events(
        world["project"], sid, viewer=world["doer"], contract=SESSION_CONTRACT, after=0
    )["events"]
    first = world["sessions"].events(
        world["project"], sid, viewer=world["doer"], contract=SESSION_CONTRACT, after=0
    )
    second = world["sessions"].events(
        world["project"], sid, viewer=world["doer"], contract=SESSION_CONTRACT,
        after=first["to_seq"],
    )
    assert [e["id"] for e in online] == [e["id"] for e in first["events"] + second["events"]]
    assert _code(
        lambda: world["sessions"].events(
            world["project"], sid, viewer=world["doer"], contract=SESSION_CONTRACT, after=99
        )
    ) == "RESUME_POINT_INVALID"


def test_seq_gap_is_detected_and_snapshot_replaces_replay(world):
    sid = _open(world, "doer")
    for index in range(3):
        world["sessions"].append(
            world["project"], sid, viewer=world["doer"], contract=SESSION_CONTRACT, kind="ask",
            payload={"to": world["peer"], "question": f"第 {index} 问"},
        )
    project_file = ProjectStore(world["tmp_path"] / "projects").path_for(world["project"])
    raw = json.loads(project_file.read_text(encoding="utf-8"))
    raw["messages"] = [m for m in raw["messages"] if m["seq"] != 2]
    project_file.write_text(json.dumps(raw, indent=2, ensure_ascii=False), encoding="utf-8")

    read = world["sessions"].events(
        world["project"], sid, viewer=world["doer"], contract=SESSION_CONTRACT, after=0
    )
    assert read["seq_contiguous"] is False and read["gaps"] == [2]
    assert read["mode"] == "snapshot" and read["replay_available"] is False
    assert read["replay_unavailable_reason"] == "seq-gap"
    assert read["snapshot"]["head_seq"] == 3
    assert _code(
        lambda: world["sessions"].events(
            world["project"], sid, viewer=world["doer"], contract=SESSION_CONTRACT, after=0,
            require_contiguous=True,
        )
    ) == "SEQ_GAP_DETECTED"


# ── HTTP 面：拒绝要带状态码 ────────────────────────────────────────────────
def test_http_surface_returns_named_refusals_with_status_codes(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("COWORKER_API_TOKEN", "")
    from fastapi.testclient import TestClient

    from coworker.server import SessionManager, create_app

    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path)
    client = TestClient(create_app(manager))
    service = manager.project_service()
    project = service.start_project("HTTP 门", workspace=str(tmp_path / "ws"), owner="owner")
    doer = service.add_member(
        project.id, name="讲稿员", role_id="coordinator", domain="讲稿",
        by=CreatedBy.USER.value,
    )["agent"].id
    created = client.post(
        f"/v1/projects/{project.id}/sessions",
        json={"agent_id": doer, "viewer": "owner", "contract": SESSION_CONTRACT, "host": "mobile"},
    )
    assert created.status_code == 200 and created.json()["session"]["host"] == "mobile"
    sid = created.json()["session"]["id"]

    mismatch = client.get(
        f"/v1/projects/{project.id}/sessions/{sid}/events",
        params={"viewer": "owner", "contract": "session-contract@2"},
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["code"] == "CONTRACT_VERSION_MISMATCH"
    assert mismatch.json()["supported"] == [SESSION_CONTRACT]

    missing = client.get(
        f"/v1/projects/{project.id}/sessions/s000000000000/events",
        params={"viewer": "owner", "contract": SESSION_CONTRACT},
    )
    assert missing.status_code == 404 and missing.json()["code"] == "SESSION_NOT_FOUND"

    unknown_host = client.post(
        f"/v1/projects/{project.id}/sessions",
        json={"agent_id": doer, "viewer": "owner", "contract": SESSION_CONTRACT,
              "host": "smartfridge"},
    )
    assert unknown_host.status_code == 400
    assert unknown_host.json()["code"] == "HOST_NOT_RECOGNIZED"

    # 既有端点语义没变：B4 的按视角取消息仍然是 200 + 同一批事实。
    messages = client.get(f"/v1/projects/{project.id}/messages", params={"viewer": "owner"})
    assert messages.status_code == 200 and messages.json()["ok"] is True


def test_project_error_from_service_writers_is_surfaced_named(world):
    """写面的闸门（这里是"只有接单的人能汇报"）在会话面上必须原样生效。"""

    sid = _open(world, "peer")
    world["sessions"].append(
        world["project"], sid, viewer=world["peer"], contract=SESSION_CONTRACT, kind="ask",
        payload={"to": world["doer"], "question": "活派给谁？"},
    )
    task = world["service"].dispatch(
        world["project"], frm=world["coord"], to=world["doer"], title="一件活",
        criteria=["每页一个点"],
    )["task"]
    assert _code(
        lambda: world["sessions"].append(
            world["project"], sid, viewer=world["peer"], contract=SESSION_CONTRACT,
            kind="report", payload={"task_id": task.id, "summary": "我没接这单"},
        )
    ) == "PAYLOAD_INVALID"

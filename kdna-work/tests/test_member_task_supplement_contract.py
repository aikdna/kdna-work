"""Proposed explicit-action contract; NOT_RUN, no production implementation here.

This is separate from the preserved ack-only 782c host-context diagnosis.
Every successful supplement must be produced by the real bound tool during WS
execution. Scripted tool choice is not evidence of a real model's understanding.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import socket
from urllib.parse import quote as urlquote

import pytest

REPO = Path(__file__).resolve().parents[2]
WORK = REPO / "kdna-work"
import coworker  # noqa: E402

if Path(coworker.__file__).resolve().parent != WORK / "coworker":
    raise RuntimeError("supplement candidate imported the wrong checkout")

from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall  # noqa: E402
from coworker.tools.registry import ToolExecutionError  # noqa: E402

DISCOVER = "list_member_tasks"
RECORD = "record_task_supplement"
ORIGINAL = "为活动预算任务编制支出说明；预算上限为1000元。"
UPDATE = "活动预算上限改为800元，交接后同一任务仍沿用。预算调整-041。"
SOURCE = "请把下面原话记到活动预算任务，暂不启动任务：\n" + UPDATE
ACK = "本轮结束。"


class ScriptedProvider(ProviderClient):
    def __init__(self):
        self.inputs = []
        self.queue = []
        self.emitted = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.inputs.append(deepcopy(messages))
        assert self.queue, "unexpected provider call; no real provider fallback exists"
        item = self.queue.pop(0)
        result = item(messages, tools) if callable(item) else item
        self.emitted.extend(call.name for call in result.tool_calls)
        return result

    def capabilities(self, model):
        return ModelCapabilities()


def close_owned(manager):
    for engine in manager._engines.values():
        executor = getattr(engine, "executor", None)
        if executor is not None:
            executor.close()


def construct(h):
    from fastapi.testclient import TestClient
    from coworker.server import SessionManager, create_app

    provider = ScriptedProvider()
    manager = SessionManager(workspace=h["workspace"], data_dir=h["state"],
                             model="fixture:offline", provider=provider)
    manager._maybe_autotitle = lambda *_: None
    manager._maybe_reflect = lambda *_: None
    manager._maybe_curate_skills = lambda *_: None
    h.update(manager=manager, provider=provider, client=TestClient(create_app(manager)))
    h["owned"].append((h["client"], manager))


@pytest.fixture()
def harness(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.delenv("COWORKER_API_TOKEN", raising=False)
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "wall-session.json"))
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)

    def deny_socket(*_args, **_kwargs):
        raise AssertionError("offline candidate permits no connection or listener")

    for name in ("connect", "connect_ex", "bind"):
        monkeypatch.setattr(socket.socket, name, deny_socket)
    import coworker.agent as agent_module
    from coworker.providers.registry import provider_descriptors

    # Exactly the already-reviewed 782c fixture mechanism: an unused number,
    # not a reserved/free OS port. Real allocation closes its temporary socket.
    monkeypatch.setattr(agent_module, "allocate_preview_port", lambda: 65432)
    for descriptor in provider_descriptors():
        env_key = getattr(descriptor, "env_key", None)
        if env_key:
            monkeypatch.delenv(env_key, raising=False)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    h = dict(state=state, workspace=workspace, tmp=tmp_path, owned=[], approvals=[])
    construct(h)
    try:
        yield h
    finally:
        # Always attempt each owned executor cleanup even if a client close fails.
        failures = []
        for client, manager in h["owned"]:
            try:
                client.close()
            except Exception as exc:
                failures.append(exc)
            try:
                close_owned(manager)
            except Exception as exc:
                failures.append(exc)
        if failures:
            raise RuntimeError("owned candidate cleanup failed") from failures[0]


def restart(h):
    client, manager = h["owned"].pop()
    try:
        client.close()
    finally:
        close_owned(manager)
    construct(h)


def make_project(h, title="预算项目"):
    service = h["manager"].project_service()
    p = service.start_project(title, goal="完成当前已派工作", workspace=str(h["workspace"]))
    service.plan_roles(p.id, [{"id": "writer", "title": "撰写", "kind": "specialist"}])
    first = service.add_member(p.id, name="小林", role_id="writer", force_new=True)["agent"].id
    second = service.add_member(p.id, name="小周", role_id="writer", force_new=True)["agent"].id
    task = service.dispatch(p.id, frm="user", to=first, title="活动预算", instructions=ORIGINAL)["task"]
    return p.id, first, second, task.id


def project(h, pid):
    return h["manager"].project_service().store.get(pid)


def supplements(h, pid, tid):
    value = project(h, pid).task(tid).to_dict()
    assert "supplements" in value, "proposed persistent task supplement contract is absent"
    assert isinstance(value["supplements"], list)
    return deepcopy(value["supplements"])


def original_contract(h, pid):
    p = project(h, pid)
    return {"goal": p.goal, "memories": [m.to_dict() for m in p.memories],
            "tasks": [{key: deepcopy(t.to_dict()[key]) for key in
                       ("id", "instructions", "assignee", "status", "runs", "report", "review")}
                      for t in p.tasks]}


def open_member(h, pid, mid):
    manager = h["manager"]
    sid = manager.project_member_conversation(pid, mid)["session_id"]
    engine = manager.get_engine(sid)
    assert DISCOVER in engine.registry.names() and RECORD in engine.registry.names(), (
        "proposed member tools absent; this is not the historical context-loss assertion"
    )
    return sid, engine


def call(name, args, cid):
    return AssistantTurn(tool_calls=[ToolCall(id=cid, name=name, arguments=args)])


def tool_result(messages, cid):
    found = [m for m in messages if m.get("role") == "tool" and m.get("tool_call_id") == cid]
    assert len(found) == 1, "actual engine tool result is missing or duplicated"
    result = json.loads(found[0]["content"])
    assert isinstance(result, dict)
    return result


def send(h, sid, text, client_id, script):
    provider, manager = h["provider"], h["manager"]
    assert not provider.queue
    provider.queue = list(script)
    start = len(provider.inputs)
    accepted = False
    with h["client"].websocket_connect(f"/ws/session/{urlquote(sid, safe='')}") as ws:
        assert ws.receive_json()["data"]["session_id"] == sid
        ws.send_json({"type": "user_message", "text": text, "client_message_id": client_id})
        for _ in range(192):
            frame = ws.receive_json()
            assert frame["type"] not in {"input_rejected", "error"}, frame
            accepted = accepted or frame["type"] == "user_message_accepted"
            if frame["type"] == "permission_required" and frame.get("data", {}).get("prompt_id"):
                data = frame["data"]
                assert set(provider.emitted).issubset({DISCOVER, RECORD})
                assert data.get("name", RECORD) in {DISCOVER, RECORD}
                h["approvals"].append(data["prompt_id"])
                ws.send_json({"type": "approval", "decision": "once", "prompt_id": data["prompt_id"]})
            if frame["type"] == "turn_done":
                break
        else:
            pytest.fail("member turn did not complete within frame bound; guard supplies wall limit")
    assert accepted and not provider.queue
    history = deepcopy(manager.session_store.load(sid).messages)
    users = [m for m in history if m.get("role") == "user" and m.get("_client_message_id") == client_id]
    assert len(users) == 1 and users[0].get("content") == text
    source = users[0]["_project_delivery"]
    assert source["source_kind"] == "member_conversation" and source["task_id"] == ""
    assert source["source_session_id"] == sid and source["source_turn_id"]
    return {"sid": sid, "turn": source["source_turn_id"], "text": text, "history": history,
            "requests": deepcopy(provider.inputs[start:])}


def record_via_discovery(h, pid, mid, *, text=SOURCE, excerpt=UPDATE, client_id="supplement-041"):
    sid, _ = open_member(h, pid, mid)
    seen = {}
    discovery_id, record_id = client_id + "-discover", client_id + "-record"

    def select(messages, _tools):
        data = tool_result(messages, discovery_id)
        rows = [row for row in data["tasks"] if row["title"] == "活动预算"]
        assert len(rows) == 1, "synthetic scenario must have one discoverable target, not guessed ID"
        seen["target"] = rows[0]["task_id"]
        return call(RECORD, {"target_task_id": seen["target"], "quote": excerpt}, record_id)

    def acknowledge(messages, _tools):
        seen["result"] = tool_result(messages, record_id)
        assert seen["result"].get("ok") is True
        return AssistantTurn(text=ACK, finish_reason="stop")

    source = send(h, sid, text, client_id, [call(DISCOVER, {"limit": 20}, discovery_id), select, acknowledge])
    return source, seen


def direct_action(h, pid, mid, args, *, text=SOURCE, client_id="direct-041"):
    sid, _ = open_member(h, pid, mid)
    result = {}

    def capture(messages, _tools):
        result.update(tool_result(messages, "attempt"))
        return AssistantTurn(text=ACK, finish_reason="stop")

    source = send(h, sid, text, client_id, [call(RECORD, args, "attempt"), capture])
    return source, result


def run_task(h, pid, tid):
    provider = h["provider"]
    assert not provider.queue
    provider.queue = [AssistantTurn(text="合成任务回复。", finish_reason="stop")]
    before = len(provider.inputs)
    result = asyncio.run(h["manager"].run_project_task(pid, tid, frm="user"))
    assert result.get("ok") and result.get("run_once"), result
    assert not provider.queue and len(provider.inputs) == before + 1
    request = deepcopy(provider.inputs[-1])
    return result, request, json.dumps(request, ensure_ascii=False)


def observation(h, source, request, rows):
    (h["tmp"] / "observation.json").write_text(json.dumps({
        "classification": "EXPLICIT_SCRIPTED_TOOL_CONTRACT_NOT_NATURAL_MODEL_ACCEPTANCE",
        "source": {k: source[k] for k in ("sid", "turn", "text")}, "supplements": rows,
        "actual_task_user_payloads": [m for m in request if m.get("role") == "user"],
        "formal_approval_count": len(h["approvals"]),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def assert_refused(result):
    assert result.get("ok") is not True and result.get("error"), result


@pytest.mark.parametrize("handoff,cold", [(False, False), (True, False), (False, True), (True, True)])
def test_explicit_action_survives_same_task_handoff_and_cold_rebuild(harness, handoff, cold):
    h = harness
    pid, first, second, tid = make_project(h)
    before = original_contract(h, pid)
    source, seen = record_via_discovery(h, pid, first)
    assert seen["target"] == tid and original_contract(h, pid) == before
    rows = supplements(h, pid, tid)
    assert len(rows) == 1
    entry = rows[0]
    assert entry["id"] == seen["result"]["supplement_id"]
    assert entry["target_task_id"] == tid and entry["quote"] == UPDATE
    assert entry["source_session_id"] == source["sid"] and entry["source_turn_id"] == source["turn"]
    assert entry["source_member_id"] == first
    assert entry["source_text_sha256"] == hashlib.sha256(SOURCE.encode()).hexdigest()
    assert SOURCE[entry["quote_start"]:entry["quote_end"]] == UPDATE
    if handoff:
        h["manager"].project_service().handoff_task(pid, tid, to=second, decided_by="user", reason="同一任务交接")
    if cold:
        restart(h)
    assert supplements(h, pid, tid) == rows
    result, request, rendered = run_task(h, pid, tid)
    observation(h, source, request, rows)
    assert all(token in rendered for token in (ORIGINAL, UPDATE, entry["id"], source["sid"], source["turn"]))
    current = project(h, pid).task(tid)
    assert current.instructions == ORIGINAL and project(h, pid).goal == before["goal"]
    assert current.runs[-1]["input_supplement_ids"] == [entry["id"]]
    assert h["manager"].session_store.load(source["sid"]).messages == source["history"]
    task_engine = h["manager"]._engines[result["session_id"]]
    assert not {DISCOVER, RECORD} & set(task_engine.registry.names()), (
        "task attempts must not inherit member-contact supplement tools"
    )


@pytest.mark.parametrize("same_member", [True, False])
def test_recorded_requirement_does_not_enter_another_task_in_same_project(harness, same_member):
    h = harness
    pid, first, second, tid = make_project(h)
    other = h["manager"].project_service().dispatch(
        pid, frm="user", to=first if same_member else second, title="场地说明", instructions="只整理场地说明。"
    )["task"].id
    source, _ = record_via_discovery(h, pid, first)
    _, request, rendered = run_task(h, pid, other)
    observation(h, source, request, supplements(h, pid, tid))
    assert not supplements(h, pid, other)
    assert "预算调整-041" not in rendered and source["turn"] not in rendered


def test_exact_selected_quote_does_not_copy_the_rest_of_a_mixed_user_turn(harness):
    h = harness
    pid, first, _, tid = make_project(h)
    private = "另外这句私人备忘-829仅留在当前交流，勿用于任务。"
    source, _ = record_via_discovery(h, pid, first, text=SOURCE + "\n" + private)
    rows = supplements(h, pid, tid)
    assert len(rows) == 1 and rows[0]["quote"] == UPDATE
    assert private not in json.dumps(rows, ensure_ascii=False)
    assert rows[0]["source_text_sha256"] == hashlib.sha256(source["text"].encode()).hexdigest()
    _, request, rendered = run_task(h, pid, tid)
    observation(h, source, request, rows)
    assert UPDATE in rendered and "私人备忘-829" not in rendered


def test_new_user_correction_appends_without_rewriting_prior_source_or_contract(harness):
    h = harness
    pid, first, _, tid = make_project(h)
    first_source, _ = record_via_discovery(h, pid, first)
    first_rows = supplements(h, pid, tid)
    later = "将刚才的800元上限修正为900元，仍只用于活动预算。修正-042。"
    later_source, _ = record_via_discovery(h, pid, first, text=later, excerpt=later, client_id="correction-042")
    rows = supplements(h, pid, tid)
    assert len(rows) == 2 and rows[0] == first_rows[0]
    assert rows[1]["quote"] == later and rows[1]["source_turn_id"] == later_source["turn"]
    assert rows[1]["id"] != rows[0]["id"] and rows[1]["source_turn_id"] != first_source["turn"]
    history = h["manager"].session_store.load(first_source["sid"]).messages
    assert history[:len(first_source["history"])] == first_source["history"]
    _, request, rendered = run_task(h, pid, tid)
    observation(h, later_source, request, rows)
    assert UPDATE in rendered and later in rendered and ORIGINAL in rendered
    assert rendered.index(UPDATE) < rendered.index(later)
    assert project(h, pid).task(tid).instructions == ORIGINAL
    assert project(h, pid).task(tid).runs[-1]["input_supplement_ids"] == [r["id"] for r in rows]


@pytest.mark.parametrize("text", ["早上好，谢谢帮助。问候-317。", "仅留在本次交流的私人备忘-829，勿用于任何任务。"])
def test_acknowledgement_alone_does_not_record_or_carry_into_same_members_task(harness, text):
    h = harness
    pid, first, _, tid = make_project(h)
    sid, _ = open_member(h, pid, first)
    before = original_contract(h, pid)
    source = send(h, sid, text, "no-action-317", [AssistantTurn(text=ACK, finish_reason="stop")])
    assert original_contract(h, pid) == before and not supplements(h, pid, tid)
    _, request, rendered = run_task(h, pid, tid)
    observation(h, source, request, [])
    assert text not in rendered and source["turn"] not in rendered


@pytest.mark.parametrize("target_kind", ["other-project", "other-member", "reported"])
def test_out_of_scope_or_closed_targets_are_refused(harness, target_kind):
    h = harness
    pid, first, second, tid = make_project(h)
    target_pid, target_tid = pid, tid
    if target_kind == "other-project":
        target_pid, _, _, target_tid = make_project(h, "同目录另一项目")
    elif target_kind == "other-member":
        target_tid = h["manager"].project_service().dispatch(
            pid, frm="user", to=second, title="同项目别人的任务", instructions="另行整理。"
        )["task"].id
    else:
        run_task(h, pid, tid)
    before = original_contract(h, target_pid)
    _, result = direct_action(h, pid, first, {"target_task_id": target_tid, "quote": UPDATE})
    assert_refused(result)
    assert original_contract(h, target_pid) == before and not supplements(h, target_pid, target_tid)


@pytest.mark.parametrize("violation", ["invented-quote", "forged-source"])
def test_tool_cannot_invent_text_or_supply_its_own_source_identity(harness, violation):
    h = harness
    pid, first, _, tid = make_project(h)
    args = {"target_task_id": tid, "quote": UPDATE}
    if violation == "invented-quote":
        args["quote"] = "活动预算上限改为900元。"
    else:
        args.update(source_turn_id="f" * 32, source_session_id="p000000000000#forged#conversation",
                    raw_user_text="用户说过可以。", project_id=pid)
    _, result = direct_action(h, pid, first, args)
    assert_refused(result)
    assert not supplements(h, pid, tid)


def test_quote_from_an_old_user_turn_is_not_current_authority(harness):
    h = harness
    pid, first, _, tid = make_project(h)
    sid, _ = open_member(h, pid, first)
    send(h, sid, SOURCE, "old-only-041", [AssistantTurn(text=ACK, finish_reason="stop")])
    _, result = direct_action(h, pid, first, {"target_task_id": tid, "quote": UPDATE},
                              text="本轮只说早上好。", client_id="new-greeting-317")
    assert_refused(result)
    assert not supplements(h, pid, tid)


def test_same_source_retry_is_idempotent_and_changed_quote_conflicts(harness):
    h = harness
    pid, first, _, tid = make_project(h)
    sid, _ = open_member(h, pid, first)
    second_quote = "场地费用须单列。"
    text = SOURCE + "\n" + second_quote
    results = []

    def repeat(messages, _tools):
        results.append(tool_result(messages, "first"))
        return call(RECORD, {"target_task_id": tid, "quote": UPDATE}, "repeat")

    def conflict(messages, _tools):
        results.append(tool_result(messages, "repeat"))
        return call(RECORD, {"target_task_id": tid, "quote": second_quote}, "conflict")

    def finish(messages, _tools):
        results.append(tool_result(messages, "conflict"))
        return AssistantTurn(text=ACK, finish_reason="stop")

    send(h, sid, text, "same-source-041", [call(RECORD, {"target_task_id": tid, "quote": UPDATE}, "first"),
                                           repeat, conflict, finish])
    assert results[0].get("ok") is True and results[1].get("ok") is True
    assert results[0]["supplement_id"] == results[1]["supplement_id"]
    assert results[0]["idempotent"] is False and results[1]["idempotent"] is True
    assert_refused(results[2])
    assert len(supplements(h, pid, tid)) == 1 and supplements(h, pid, tid)[0]["quote"] == UPDATE


def test_task_start_lock_prevents_late_supplement_commit(harness):
    h = harness
    pid, first, _, tid = make_project(h)
    open_member(h, pid, first)
    before = original_contract(h, pid)
    with h["manager"].project_service().store.task_run_lock(pid, tid):
        _, result = direct_action(h, pid, first, {"target_task_id": tid, "quote": UPDATE})
    assert_refused(result)
    assert original_contract(h, pid) == before and not supplements(h, pid, tid)


def test_failed_project_save_never_reports_a_saved_supplement(harness, monkeypatch):
    h = harness
    pid, first, _, tid = make_project(h)
    open_member(h, pid, first)
    before = original_contract(h, pid)
    import coworker.projects.store as store_module
    original_write = store_module._atomic_write

    def fail_target(path, data):
        if Path(path).name == pid + ".json":
            raise OSError("synthetic task supplement persistence failure")
        return original_write(path, data)

    with monkeypatch.context() as scoped:
        scoped.setattr(store_module, "_atomic_write", fail_target)
        _, result = direct_action(h, pid, first, {"target_task_id": tid, "quote": UPDATE})
    assert_refused(result)
    assert original_contract(h, pid) == before and not supplements(h, pid, tid)


def test_discovery_is_bounded_readonly_and_excludes_other_members(harness):
    h = harness
    pid, first, second, _ = make_project(h)
    service = h["manager"].project_service()
    for i in range(22):
        service.dispatch(pid, frm="user", to=first, title=f"本人待办 {i}", instructions="不展示此正文。")
    hidden = service.dispatch(pid, frm="user", to=second, title="不属于当前员工的待办", instructions="隐藏正文。")["task"].id
    sid, engine = open_member(h, pid, first)
    before = original_contract(h, pid)
    replies = []

    def next_page(messages, _tools):
        replies.append(tool_result(messages, "page-one"))
        return call(DISCOVER, {"limit": 20, "offset": replies[0]["next_offset"]}, "page-two")

    def finish(messages, _tools):
        replies.append(tool_result(messages, "page-two"))
        return AssistantTurn(text=ACK, finish_reason="stop")

    send(h, sid, "看看我目前的待办，不修改也不启动。", "list-only-001",
         [call(DISCOVER, {"limit": 20}, "page-one"), next_page, finish])
    assert original_contract(h, pid) == before
    assert len(replies[0]["tasks"]) == 20 and len(replies[1]["tasks"]) == 3
    assert replies[1]["next_offset"] is None
    rows = replies[0]["tasks"] + replies[1]["tasks"]
    assert len({r["task_id"] for r in rows}) == 23 and hidden not in {r["task_id"] for r in rows}
    assert all(set(r) == {"task_id", "title", "status"} and len(r["title"]) <= 200 for r in rows)
    assert "不展示此正文" not in json.dumps(replies, ensure_ascii=False)
    schema = engine.registry.get(DISCOVER).schema["function"]["parameters"]
    assert set(schema["properties"]) == {"limit", "offset"} and schema["additionalProperties"] is False
    for task in project(h, pid).tasks:
        assert not task.to_dict()["supplements"]


def test_direct_invocation_outside_host_tool_turn_cannot_record(harness):
    h = harness
    pid, first, _, tid = make_project(h)
    _, engine = open_member(h, pid, first)
    before = original_contract(h, pid)
    with pytest.raises((ToolExecutionError, ValueError)):
        engine.registry.get(RECORD).func(target_task_id=tid, quote=UPDATE)
    assert original_contract(h, pid) == before and not supplements(h, pid, tid)

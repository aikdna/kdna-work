"""The desktop composer keeps its normal input and binds an exact optional judgment."""

import hashlib

from fastapi.testclient import TestClient

from coworker.server import SessionManager, create_app
from test_message_receipts import Provider, close_engines, drain
from test_task_judgment import _block_from_messages, _library_asset, _selection, requires_cli


def turn(ws, payload):
    ws.send_json({"type": "user_message", **payload})
    frames = drain(ws)
    assert [frame["type"] for frame in frames].count("user_message_accepted") == 1
    return next(frame["data"] for frame in frames if frame["type"] == "turn_start")


@requires_cli
def test_default_desktop_socket_keeps_long_input_attachments_and_exact_judgment_after_restart(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(tmp_path / "library"))
    library, asset = _library_asset(tmp_path)
    selection = _selection(asset)
    provider = Provider()
    session = "desktop-ordinary"
    url = f"/ws/session/{session}?agent=cowork"
    original = "请根据所选判断完成初稿。\n" + "保留材料原文中的具体条件和适用范围。\n" * 12
    attachment = {"kind": "text", "name": "活动材料.txt", "text": "登记时间 17:00。"}
    first = {"client_message_id": "initial", "text": original, "attachments": [attachment],
             "judgment_selection": selection}

    manager = SessionManager(data_dir=state, provider=provider, model="local:fixture")
    manager._kdna_library = library
    manager._maybe_autotitle = lambda *_: None
    try:
        with TestClient(create_app(manager)).websocket_connect(url) as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready" and ready["data"]["work_judgment_available"] is True
            event = turn(ws, first)
            assert event["kdna"]["judgment_ids"] == selection["judgment_ids"]
            ws.send_json({"type": "user_message", **first, "judgment_selection": "none"})
            assert ws.receive_json()["data"]["code"] == "client_message_id_conflict"
        snapshot = manager.session_messages_snapshot(session)
        judgment = snapshot["work_judgment"]
        assert judgment["selection"] == selection
        assert judgment["read"]["body_judgment_ids"] == selection["judgment_ids"]
        assert judgment["hashes"]["prepared_block_sha256"] == "sha256:" + hashlib.sha256(
            _block_from_messages(provider.inputs[0]).encode("utf-8")).hexdigest()
        user = next(message for message in snapshot["messages"] if message["role"] == "user")
        assert user["_display"]["text"] == original.strip()
        assert user["_display"]["attachments"][0]["name"] == attachment["name"]
        assert len(provider.inputs) == 1
    finally:
        close_engines(manager)

    reopened_provider = Provider()
    reopened = SessionManager(data_dir=state, provider=reopened_provider, model="local:fixture")
    reopened._maybe_autotitle = lambda *_: None
    try:
        with TestClient(create_app(reopened)).websocket_connect(url) as ws:
            ready = ws.receive_json()
            assert ready["data"]["snapshot"]["work_judgment"] == judgment
            ws.send_json({"type": "user_message", **first})
            assert ws.receive_json()["type"] == "user_message_accepted"
            assert not reopened_provider.inputs
            event = turn(ws, {"client_message_id": "revision", "text": "只改第二段，其余原文保持。"})
            assert event["kdna"]["version"] == selection["asset_version"]
        assert len(reopened_provider.inputs) == 1
        assert _block_from_messages(reopened_provider.inputs[0]) == _block_from_messages(provider.inputs[0])
        assert library.set_state(selection["asset_id"], "disabled", selection["asset_version"])["ok"]
        with TestClient(create_app(reopened)).websocket_connect(url) as ws:
            ready = ws.receive_json()["data"]
            assert ready["snapshot"]["work_judgment"] == judgment
            ws.send_json({"type": "user_message", "client_message_id": "refused", "text": "再改一处。"})
            frames = drain(ws)
            assert [frame["type"] for frame in frames] == ["input_rejected", "turn_done"]
            assert frames[0]["data"]["code"].startswith("KDNA_TASK_BINDING_")
        assert len(reopened_provider.inputs) == 1
        assert "refused" not in [message.get("_client_message_id") for message in reopened.session_messages(session)]
    finally:
        close_engines(reopened)


def test_default_desktop_can_send_long_input_and_attachments_without_selecting_judgment(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    provider = Provider()
    manager = SessionManager(data_dir=state, provider=provider, model="local:fixture")
    manager._maybe_autotitle = lambda *_: None
    draft = "请用附件整理活动简报。\n" + "列出资料中确凿的限制。\n" * 16
    source = {"kind": "text", "name": "来源.txt", "text": "请在星期五前确认。"}
    try:
        with TestClient(create_app(manager)).websocket_connect("/ws/session/work-ordinary?agent=cowork") as ws:
            ready = ws.receive_json()["data"]
            assert ready["work_judgment_available"] is True
            event = turn(ws, {"client_message_id": "plain", "text": draft, "attachments": [source]})
            assert "work_judgment" not in event
        snapshot = manager.session_messages_snapshot("work-ordinary")
        user = next(message for message in snapshot["messages"] if message["role"] == "user")
        assert "work_judgment" not in snapshot
        assert user["_display"]["text"] == draft.strip()
        assert user["_display"]["attachments"][0]["name"] == source["name"]
        assert len(provider.inputs) == 1
        assert not any("<task-judgment-context>" in str(message.get("content")) for message in provider.inputs[0])
    finally:
        close_engines(manager)

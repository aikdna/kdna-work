"""阶段 6 — the item body travels a **direct** desktop ⇄ device path, never through the relay.

The frozen frame boundary forbids a body (and every N1–N8 name at any depth) on the relay, so the
decision was not "widen the whitelist" but "use a second, narrow channel": the phone fetches
``GET /mobile/inbox/items/{item_id}/body`` straight from the desktop, authenticated with the
device access token it already holds (the relay is the issuer; the desktop verifies the signature
and re-reads its own roster, exactly like the frame path).

What these tests pin down:

* the route serves the body to an **active paired device** and nothing else;
* every refusal reuses the vocabulary that already exists (``invalid_token`` / ``unknown_device`` /
  ``device_revoked`` / ``untrusted_device_token`` / ``unknown_item``) — no new refusal code;
* the response is ``Cache-Control: no-store``, the audit row is metadata only, and the body never
  appears in any file the desktop writes (canary grep);
* the outbound relay frame for the same item still carries no body, so the boundary is unchanged;
* the route is exempt from the GUI's sidecar token (a phone does not hold it) **but not** from
  authentication: without a device token it is 401, and the GUI's own routes are unaffected.

Nothing here opens a real socket: the app is driven in-process, and no external request is made.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from coworker.devices import DeviceRegistry, STATE_REVOKED
from coworker.provenance import ProvenanceLedger
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.secrets import state_dir
from coworker.server import SessionManager, create_app
from coworker.sessions import SessionRecord
from coworker.tasks import new_task_id, task_item_id, task_session_id

FIXTURES = Path(__file__).parent / "fixtures"
VECTORS = json.loads((FIXTURES / "device_token_vectors.json").read_text(encoding="utf-8"))
ANCHORS = json.loads((FIXTURES / "signing_key_anchor_set.json").read_text(encoding="utf-8"))

ISSUER_KEY = VECTORS["issuer"]["public_key"]
CLAIM = VECTORS["vectors"][0]
ALIEN = VECTORS["wrong_issuer"]["token"]
DEVICE_ID = CLAIM["device_id"]
BEFORE_EXPIRY = 1_700_000_000.0

#: The body is a canary: it must come out of this route and appear nowhere else.
CANARY_BODY = "只有电脑该看到的正文：先写草稿，再上线，最后复盘。"

OPEN_DOC = ANCHORS["published"]["window_open"]
OPEN = float(ANCHORS["moments"]["window_open"]["epoch"])
PREVIOUS_KEY_TOKEN = {
    entry["name"]: entry["token"] for entry in ANCHORS["tokens"]
}["signed-by-previous-key-in-window"]


class NoTurnsProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        raise AssertionError("no model turns expected")

    def capabilities(self, model):
        return ModelCapabilities()


class StubCloud:
    """A relay stand-in: it records every frame the desktop would have written."""

    relay_url = "ws://127.0.0.1:9/relay"

    def __init__(self) -> None:
        self.frames: list[dict] = []

    def state(self) -> str:
        return "live"

    async def send(self, frame: dict, **kwargs) -> bool:
        self.frames.append(json.loads(json.dumps(frame)))
        return True


def _manager(tmp_path, *, clock=None, workspace=None) -> SessionManager:
    manager = SessionManager(data_dir=tmp_path / "data", provider=NoTurnsProvider(), workspace=workspace)
    manager.devices = DeviceRegistry(
        tmp_path / "data" / "devices.json", clock=clock or (lambda: BEFORE_EXPIRY)
    )
    return manager


def _paired(tmp_path, *, approve_relay: bool = True):
    """A desktop with one approved device, one pending item with a body, and an app to drive."""
    manager = _manager(tmp_path)
    manager.devices.register(device_name="iPhone", platform="ios", device_id=DEVICE_ID)
    if approve_relay:
        manager.install_relay_trust(ISSUER_KEY, source="ws://127.0.0.1:9/relay")
    item = manager.inbox.add_approval("s1", "Run the deploy?", body=CANARY_BODY)
    return manager, TestClient(create_app(manager)), item


def _body_url(item_id: str) -> str:
    return f"/mobile/inbox/items/{item_id}/body"


def _pair_second_phone(manager):
    challenge = manager.begin_device_pairing()
    assert manager.submit_device_pairing(
        pairing_id=challenge["pairing_id"], code=challenge["code"],
        device_name="Second phone", platform="ios",
    )["ok"]
    approved = asyncio.run(manager.decide_device_pairing(challenge["pairing_id"], approve=True))
    return {"Authorization": f"Bearer {approved['credentials']['access_token']}"}


def _register_dispatched_task(manager):
    task_id = new_task_id()
    manager.tasks.accept(task_id=task_id, text="读我的任务", device_id=DEVICE_ID)
    return task_id


# -- the happy path -----------------------------------------------------------------------
def test_an_active_paired_device_reads_the_body_directly(tmp_path):
    manager, client, item = _paired(tmp_path)
    response = client.get(
        _body_url(item.id), headers={"Authorization": f"Bearer {CLAIM['token']}"}
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload == {
        "ok": True,
        "item_id": item.id,
        "revision": 1,
        "body": CANARY_BODY,
        "source": "desktop",
    }
    # A body response is never cacheable, and the audit row is metadata only.
    assert response.headers["cache-control"] == "no-store"
    rows = manager.list_inbox_audit(action="body")
    assert [row["result"] for row in rows] == ["served"]
    assert rows[0]["device_id"] == DEVICE_ID and rows[0]["item_id"] == item.id
    assert CANARY_BODY not in json.dumps(rows, ensure_ascii=False)


def test_a_task_result_is_visible_only_to_the_dispatching_device(tmp_path):
    manager, client, ordinary_item = _paired(tmp_path)
    other_phone_headers = _pair_second_phone(manager)
    task_id = _register_dispatched_task(manager)
    session_id = task_session_id(task_id)
    manager.tasks.mark_running(task_id, session_id=session_id)
    manager.tasks.record_workspace_judgment(
        task_id, {"asset_id": "asset:sample", "version": "1.0.0"}, session_id=session_id,
    )
    manager.tasks.mark_answered(task_id, result_text=CANARY_BODY, answered_via="task")
    asyncio.run(manager._publish_task_result(task_id))

    own_headers = {"Authorization": f"Bearer {CLAIM['token']}"}
    result_url = _body_url(task_item_id(task_id))
    own_result = client.get(result_url, headers=own_headers)
    assert own_result.status_code == 200
    assert own_result.json()["body"] == CANARY_BODY
    assert "judgment" not in own_result.json()

    for url in (result_url, result_url + "?include_judgment=1", result_url + "?include_delivery=1"):
        refused = client.get(url, headers=other_phone_headers)
        assert refused.status_code == 404
        assert refused.json()["code"] == "unknown_item"
    ordinary = client.get(_body_url(ordinary_item.id) + "?include_judgment=1", headers=other_phone_headers)
    assert ordinary.status_code == 200
    assert "judgment" not in ordinary.json()


@pytest.mark.parametrize("write_in_run", [True, False])
def test_mobile_delivery_reopens_only_the_markdown_written_during_that_dispatch(tmp_path, write_in_run):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager, client, _ = _paired(tmp_path)
    headers = {"Authorization": f"Bearer {CLAIM['token']}"}
    other_headers = _pair_second_phone(manager)
    task_id = _register_dispatched_task(manager)
    session_id = task_session_id(task_id)
    manager.session_store.save(SessionRecord(session_id=session_id, workspace=str(workspace),
                                             model="", mode="unattended", agent="code"))
    report = workspace / "review.md"
    markdown = ("# 代码审查\n\n结论需要实跑记录。\n依据 [judgment:fresh-evidence]。\n\n"
                "引用错误编号 [judgment:fresh-evidence-extra]。\n\n"
                "```md\n代码示例 [judgment:fresh-evidence]\n```\n\n"
                "描述格式 `[judgment:fresh-evidence]`。\n")
    response_text = "[审查记录](artifact:review.md)"
    if write_in_run:
        manager.tasks.mark_running(task_id, session_id=session_id)
    report.write_text(markdown, encoding="utf-8")
    ledger = ProvenanceLedger(session_id=session_id, root=state_dir() / "provenance")
    write = ledger.record_write(tool="write_file", path=report.name, target=str(report),
                               step=1, existed_before=False)
    assert write is not None
    if write_in_run:
        manager._retain_task_artifact_write(session_id, write)
    else:
        manager.tasks.mark_running(task_id, session_id=session_id)
    manager.tasks.record_workspace_judgment(task_id, {
        "asset_id": "asset:review", "version": "1.0.2", "adopted": [
            {"section": "judgments", "index": 1, "digest": "123456789abc",
             "judgment_id": "judgment:fresh-evidence"},
        ],
    }, session_id=session_id)
    manager.tasks.mark_answered(task_id, result_text=response_text, answered_via="task")
    asyncio.run(manager._publish_task_result(task_id))
    url = _body_url(task_item_id(task_id))
    assert "delivery" not in client.get(url, headers=headers).json()
    assert client.get(url + "?include_delivery=1", headers=other_headers).status_code == 404

    report.write_text("Later manual revision", encoding="utf-8")
    reopened = _manager(tmp_path, workspace=workspace)
    reopened.install_relay_trust(ISSUER_KEY, source="ws://127.0.0.1:9/relay")
    result = TestClient(create_app(reopened)).get(url + "?include_delivery=1", headers=headers)
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    data = result.json()
    assert data["judgment"]["asset_version"] == "1.0.2"
    if write_in_run:
        assert data["delivery"] == {
            "name": "review.md", "markdown": markdown, "sha256": hashlib.sha256(markdown.encode()).hexdigest(),
            "citations": [{"start_line": 3, "end_line": 4, "judgment_ids": ["judgment:fresh-evidence"]}],
        }
        assert str(workspace) not in result.text
        assert markdown not in json.dumps(reopened.list_inbox_audit(action="body"), ensure_ascii=False)
    else:
        assert "delivery" not in data
    assert report.read_text(encoding="utf-8") == "Later manual revision"


def test_companion_write_approval_body_is_desktop_only(tmp_path):
    manager, client, _ = _paired(tmp_path)
    item = manager.inbox.add_approval("s1", "Save a review?", body=CANARY_BODY,
                                     data={"companion_write_approval": True})
    for headers in ({"Authorization": f"Bearer {CLAIM['token']}"}, _pair_second_phone(manager)):
        response = client.get(_body_url(item.id), headers=headers)
        assert response.status_code == 404 and CANARY_BODY not in response.text


def test_legacy_task_body_just_below_the_phone_limit_keeps_its_bytes(tmp_path):
    manager, client, _ = _paired(tmp_path)
    task_id = _register_dispatched_task(manager)
    item_id = task_item_id(task_id)
    session_id = task_session_id(task_id)
    expected = {"ok": True, "item_id": item_id, "revision": 1, "body": "", "source": "desktop"}
    empty_json = json.dumps(expected, separators=(",", ":")).encode()
    limit = 1024 * 1024
    expected["body"] = "a" * (limit - len(empty_json) - 1)
    expected_bytes = json.dumps(expected, separators=(",", ":")).encode()
    manager.tasks.mark_running(task_id, session_id=session_id)
    manager.tasks.record_workspace_judgment(
        task_id, {"asset_id": "asset:sample", "version": "1.0.0"}, session_id=session_id,
    )
    manager.tasks.mark_answered(task_id, result_text=expected["body"], answered_via="task")
    asyncio.run(manager._publish_task_result(task_id))

    response = client.get(_body_url(item_id), headers={"Authorization": f"Bearer {CLAIM['token']}"})
    assert response.status_code == 200
    assert len(response.content) == limit - 1
    assert hashlib.sha256(response.content).digest() == hashlib.sha256(expected_bytes).digest()


@pytest.mark.parametrize("capture", ["before_run", "failed_run", "after_run"])
def test_task_body_does_not_report_judgment_without_a_matching_completed_run(tmp_path, capture):
    manager, client, _ = _paired(tmp_path)
    task_id = _register_dispatched_task(manager)
    session_id = task_session_id(task_id)
    metadata = {"asset_id": "asset:sample", "version": "1.0.0"}
    if capture == "before_run":
        manager.tasks.record_workspace_judgment(task_id, metadata, session_id=session_id)
    manager.tasks.mark_running(task_id, session_id=session_id)
    if capture == "failed_run":
        manager.tasks.record_workspace_judgment(task_id, metadata, session_id=session_id)
        manager.tasks.mark_failed(task_id, failure_kind="model_failed", error=CANARY_BODY)
    else:
        manager.tasks.mark_answered(task_id, result_text=CANARY_BODY, answered_via="task")
        if capture == "after_run":
            manager.tasks.record_workspace_judgment(task_id, metadata, session_id=session_id)
    asyncio.run(manager._publish_task_result(task_id))

    response = client.get(
        _body_url(task_item_id(task_id)) + "?include_judgment=1",
        headers={"Authorization": f"Bearer {CLAIM['token']}"},
    )
    assert response.status_code == 200
    assert response.json()["body"] == CANARY_BODY
    assert "judgment" not in response.json()


def test_the_body_never_reaches_a_file_this_desktop_writes(tmp_path):
    """The canary is served and then exists only in the response: no log, no audit, no state."""
    manager, client, item = _paired(tmp_path)
    assert client.get(
        _body_url(item.id), headers={"Authorization": f"Bearer {CLAIM['token']}"}
    ).status_code == 200
    written = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in sorted((tmp_path / "data").rglob("*"))
        if path.is_file()
    )
    assert item.id in written  # the audit trail records WHICH item (metadata, S6)
    assert CANARY_BODY not in written  # ... and never the body itself


def test_the_relay_frame_for_the_same_item_still_carries_no_body(tmp_path):
    """The direct channel exists precisely so the frame boundary never has to be widened."""
    manager, _client, item = _paired(tmp_path)
    cloud = StubCloud()
    manager._relay_hub = cloud
    records = asyncio.run(manager.mirror_inbox_item(item))
    assert [record.status for record in records] == ["delivered"], records
    frames = [frame for frame in cloud.frames if frame["kind"] == "inbox_item"]
    assert len(frames) == 1
    # The gate accepted the frame, and the frame carries the summary — never the body.
    assert frames[0]["item"]["item_id"] == item.id
    assert CANARY_BODY not in json.dumps(cloud.frames, ensure_ascii=False)
    assert "body" not in frames[0]["item"]


# -- refusals: the existing vocabulary, no new code --------------------------------------
@pytest.mark.parametrize(
    "headers, expect_code",
    [
        ({}, "invalid_token"),
        ({"Authorization": "Bearer "}, "invalid_token"),
        ({"Authorization": "Basic abc"}, "invalid_token"),
        # With an anchor installed, every token this desktop cannot resolve is judged against the
        # relay path, so an unparseable one is "not my issuer's" (phase-4 behaviour, unchanged).
        ({"Authorization": "Bearer not-a-token"}, "untrusted_device_token"),
        ({"Authorization": f"Bearer {ALIEN}"}, "untrusted_device_token"),
    ],
)
def test_a_request_without_a_usable_device_token_is_refused_by_name(tmp_path, headers, expect_code):
    manager, client, item = _paired(tmp_path)
    response = client.get(_body_url(item.id), headers=headers)
    assert response.status_code == 401
    assert response.json()["code"] == expect_code
    assert CANARY_BODY not in response.text
    assert [row["result"] for row in manager.list_inbox_audit(action="body")] == [expect_code]


def test_a_revoked_device_loses_the_body_channel_immediately(tmp_path):
    manager, client, item = _paired(tmp_path)
    assert manager.devices.revoke(DEVICE_ID, reason="phone lost")["ok"] is True
    assert manager.devices.get(DEVICE_ID).state == STATE_REVOKED
    response = client.get(
        _body_url(item.id), headers={"Authorization": f"Bearer {CLAIM['token']}"}
    )
    assert response.status_code == 401 and response.json()["code"] == "device_revoked"
    assert CANARY_BODY not in response.text


def test_an_unknown_device_is_refused_even_with_a_perfectly_signed_token(tmp_path):
    manager = _manager(tmp_path)
    manager.install_relay_trust(ISSUER_KEY)
    item = manager.inbox.add_approval("s1", "Run the deploy?", body=CANARY_BODY)
    client = TestClient(create_app(manager))
    response = client.get(
        _body_url(item.id), headers={"Authorization": f"Bearer {CLAIM['token']}"}
    )
    assert response.status_code == 401 and response.json()["code"] == "unknown_device"


def test_without_a_relay_anchor_the_channel_refuses_a_relay_token(tmp_path):
    manager, client, item = _paired(tmp_path, approve_relay=False)
    response = client.get(
        _body_url(item.id), headers={"Authorization": f"Bearer {CLAIM['token']}"}
    )
    assert response.status_code == 401 and response.json()["code"] == "invalid_token"


def test_an_unknown_item_is_refused_without_leaking_anything(tmp_path):
    manager, client, _item = _paired(tmp_path)
    response = client.get(
        "/mobile/inbox/items/does-not-exist/body",
        headers={"Authorization": f"Bearer {CLAIM['token']}"},
    )
    assert response.status_code == 404 and response.json()["code"] == "unknown_item"
    assert CANARY_BODY not in response.text
    assert [row["result"] for row in manager.list_inbox_audit(action="body")] == ["unknown_item"]


# -- the multi-anchor gate applies here too ------------------------------------------------
def test_a_previous_rotation_keys_token_can_read_the_body_inside_its_window(tmp_path):
    manager = _manager(tmp_path, clock=lambda: OPEN)
    manager.devices.register(device_name="iPhone", device_id=DEVICE_ID)
    manager.install_relay_trust(
        OPEN_DOC["public_key"], key_id=OPEN_DOC["key_id"], keys=OPEN_DOC["keys"]
    )
    item = manager.inbox.add_approval("s1", "Run the deploy?", body=CANARY_BODY)
    client = TestClient(create_app(manager))
    response = client.get(
        _body_url(item.id), headers={"Authorization": f"Bearer {PREVIOUS_KEY_TOKEN}"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["body"] == CANARY_BODY


# -- the sidecar gate steps aside for exactly this one route --------------------------------
def test_the_sidecar_token_is_not_required_here_but_still_gates_the_gui(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_API_TOKEN", "phase-6-local-sidecar-token")
    manager, client, item = _paired(tmp_path)
    # The GUI surface still needs its own token...
    assert client.get("/v1/devices").status_code == 401
    # ...while the phone's own device token is what this route accepts.
    device_call = client.get(
        _body_url(item.id), headers={"Authorization": f"Bearer {CLAIM['token']}"}
    )
    assert device_call.status_code == 200, device_call.text
    # A device token is not a sidecar token: it opens this route and nothing else.
    assert client.get(
        "/v1/devices", headers={"Authorization": f"Bearer {CLAIM['token']}"}
    ).status_code == 401

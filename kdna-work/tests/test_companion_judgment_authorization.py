"""A sealed phone dispatch can consume exactly one desktop-protected judgment authorization."""

import asyncio
import hashlib
import json
import os
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from coworker.edge import judgment_authorization
from coworker.edge.judgment_authorization import MobileJudgmentProvider
from coworker.mobile_relay import encode_task_payload
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ProviderRouter, ToolCall
from coworker.providers.anthropic_provider import AnthropicProvider
from coworker.server.app import create_app
from coworker.server.manager import SessionManager
from coworker.server.protected_task_routes import MOBILE_JUDGMENT_AUTHORIZATION_ROUTE as ROUTE
from coworker.task_judgment import KdnaTaskBindingError
from coworker.tasks import STATE_ANSWERED, new_task_id, task_item_id, task_session_id
from coworker.tools import kdna_native, kdna_protection
from coworker.tools.kdna_authoring import create_from_draft
from coworker.tools.kdna_library import KdnaLibrary

from test_companion_write_approval import Phone, RelayCapture, decision, until
from test_protected_task_authorization import NOW, SENTINELS, _auth_payload, _protected_draft, requires_cli


MODEL = "openai:gpt-4o"
TEXT = "Review the fictional desk checklist and save one Markdown report."
JUDGMENT_ID = "judgment:fixture-mobile-boundary"
FIXTURE_PASSWORD = "synthetic test-only package password"
DESKTOP_HEADERS = {"x-kdna-work-token": "fixture-sidecar-token"}
OUTPUT_FILE = "review.md"
MARKDOWN = f"# Review\n\nCheck the stated boundary before applying it. [{JUDGMENT_ID}]\n"


class FixtureProvider(ProviderClient):
    def __init__(self):
        self.calls = []

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls.append((model, list(messages)))
        if not any(JUDGMENT_ID in str(message["content"]) for message in messages if message["role"] == "system"):
            return AssistantTurn(text="Ordinary task completed.")
        if not any(message["role"] == "tool" for message in messages):
            return AssistantTurn(tool_calls=[ToolCall("write-review", "write_file", {
                "path": OUTPUT_FILE, "content": MARKDOWN,
            })])
        return AssistantTurn(text="[Read the report](artifact:review.md)")


@pytest.fixture
async def runtime(tmp_path, monkeypatch):
    workspace = tmp_path / "default-workspace"
    workspace.mkdir()
    state = tmp_path / "state"
    library = tmp_path / "library"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    monkeypatch.setenv("COWORKER_LIBRARY_DIR", str(library))
    monkeypatch.setenv("KDNWORK_EDGE_MODE", "sealed")
    monkeypatch.setenv("COWORKER_API_TOKEN", DESKTOP_HEADERS["x-kdna-work-token"])
    key_store = kdna_protection.InMemoryKeyStore()
    monkeypatch.setattr(kdna_protection, "_default_key_store", lambda: key_store)
    manager = SessionManager(workspace=workspace, data_dir=state, model=MODEL, provider=FixtureProvider())
    manager._mobile_relay_hub = RelayCapture()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(manager)),
                                     base_url="http://127.0.0.1") as http:
            yield manager, http
    finally:
        jobs = [job for task_id in manager.task_runner.running()
                if (job := manager._task_jobs.get(task_id)) is not None and manager.task_runner.stop(task_id)]
        await asyncio.gather(*jobs, return_exceptions=True)
        await manager.aclose()


async def import_export(tmp_path, http, *, rewrap=False, multiple=False):
    """Hand off a local password-protected export through the Library import route."""
    source = KdnaLibrary(tmp_path / "source-library")
    draft = _protected_draft()
    earlier_id = "judgment:fixture-earlier"
    draft["issues"] = [{**draft["issues"][0], "id": JUDGMENT_ID}]
    if multiple:
        draft["issues"].insert(0, {**_protected_draft()["issues"][1], "id": earlier_id})
    created = await asyncio.to_thread(create_from_draft, draft, language="en", library=source, now=NOW)
    assert created["ok"], created.get("code")
    source_path = str(source.root / created["file"])
    if multiple:
        catalog = await asyncio.to_thread(kdna_native.read, source_path, mode="catalog")
        assert catalog["ok"], catalog.get("error")
        assert [row["judgment_id"] for row in catalog["catalog"]] == [earlier_id, JUDGMENT_ID]
    export = tmp_path / "export.kdna"
    result = await asyncio.to_thread(kdna_native.protect, source_path, str(export),
                                     passphrase=FIXTURE_PASSWORD)
    assert result["ok"], result.get("code")
    before = export.read_bytes()
    payload = {"path": str(export), "label": "Imported fixture", "rewrap_to_vault": rewrap}
    bad = await http.post("/v1/library/protected-import", headers=DESKTOP_HEADERS,
                          json={**payload, "password": "wrong test-only package password"})
    assert bad.status_code == 403 and bad.json()["code"] == "KDNA_PROTECTION_AUTHENTICATION_FAILED"
    imported = await http.post("/v1/library/protected-import", headers=DESKTOP_HEADERS,
                               json={**payload, "password": FIXTURE_PASSWORD})
    assert imported.status_code == 200 and imported.json()["ok"], imported.json().get("code")
    assert export.read_bytes() == before
    entry = imported.json()["entry"]
    selection = {"asset_id": created["asset_id"], "asset_version": created["version"], "judgment_ids": [JUDGMENT_ID]}
    assert entry["asset_id"] == selection["asset_id"] and entry["version"] == selection["asset_version"]
    assert entry["protected"] is True
    original_digest = "sha256:" + hashlib.sha256(before).hexdigest()
    assert (entry["asset_sha256"] == original_digest) is not rewrap
    return selection, entry


async def dispatch(manager, phone, *, text=TEXT, task_id=None, nonce="", sealed=True):
    task_id = task_id or new_task_id()
    frame = phone.frame(manager, task_item_id(task_id), encode_task_payload(task_id=task_id, text=text, nonce=nonce),
                        seal=sealed)
    return task_id, await manager.accept_mobile_frame(frame)


def authorization_request(phone, selection, entry, **changes):
    return {"device_id": phone.device_id, "text": TEXT, "selection": selection,
            "protected_authorization": _auth_payload(selection, entry), **changes}


async def arm(http, request):
    reply = await http.post(ROUTE, headers=DESKTOP_HEADERS, json=request)
    assert reply.status_code == 200, reply.json().get("code")
    assert reply.headers["cache-control"] == "no-store"
    return reply.json()["authorization"]


@requires_cli
@pytest.mark.skipif(os.name != "posix", reason="requires local file approval with descriptor-relative publishing")
async def test_phone_report_uses_one_protected_judgment_and_keeps_verified_receipt_after_restart(runtime, tmp_path):
    manager, http = runtime
    phone = await Phone().pair(manager)
    other = await Phone().pair(manager)
    selection, entry = await import_export(tmp_path, http, multiple=True)
    chosen = tmp_path / "selected-workspace"
    chosen.mkdir()
    request = authorization_request(phone, selection, entry, workspace=str(chosen),
                                    protected_authorization=_auth_payload(
                                        selection, entry, unlock_method="password", password=FIXTURE_PASSWORD,
                                    ))
    for headers in ({}, {"authorization": f"Bearer {phone.token}"}):
        denied = await http.post(ROUTE, headers=headers, json=request)
        assert denied.status_code == 401 and denied.headers["cache-control"] == "no-store"
    permit = await arm(http, request)
    assert permit["text"] == TEXT and permit["workspace"] == str(chosen)
    assert permit["device_name"] == "Fixture iPhone" and permit["device_id"] == phone.device_id
    remaining = datetime.fromisoformat(permit["expires_at"].replace("Z", "+00:00")) - datetime.now(timezone.utc)
    assert 295 <= remaining.total_seconds() <= 300
    assert permit["selection"] == selection
    assert FIXTURE_PASSWORD not in json.dumps(permit)
    live_authorization = manager._mobile_judgment_authorizations[phone.device_id]
    pending = await http.get(ROUTE + "/pending", headers=DESKTOP_HEADERS)
    assert pending.headers["cache-control"] == "no-store" and pending.json()["authorizations"] == [permit]
    conflict = await http.post(ROUTE, headers=DESKTOP_HEADERS, json=request)
    assert conflict.status_code == 409 and conflict.json()["code"] == "mobile_judgment_authorization_pending"

    revoke = ROUTE + "/revoke-asset"
    other_asset = await http.post(revoke, headers=DESKTOP_HEADERS, json={
        "device_id": phone.device_id, "file_sha256": "1" * 64,
    })
    assert other_asset.json()["cancelled"] == 0
    assert manager.pending_mobile_judgment_authorizations() == [permit]
    exact = {"device_id": phone.device_id, "file_sha256": entry["asset_sha256"]}
    unauthorized = await http.post(revoke, headers={"authorization": f"Bearer {phone.token}"}, json=exact)
    assert unauthorized.status_code == 401
    assert (await http.post(revoke, headers=DESKTOP_HEADERS, json=exact)).json()["cancelled"] == 1
    assert (await http.post(revoke, headers=DESKTOP_HEADERS, json=exact)).json()["cancelled"] == 0
    assert manager.devices.is_active(phone.device_id) and manager.devices.is_active(other.device_id)
    permit = await arm(http, request)
    live_authorization = manager._mobile_judgment_authorizations[phone.device_id]

    for sender, text, sealed in [(other, TEXT, True), (phone, TEXT + " Clarify.", True), (phone, TEXT, False)]:
        generic_id, generic = await dispatch(manager, sender, text=text, sealed=sealed)
        assert generic.get("created") and manager.tasks.get(generic_id).judgment_binding is None, generic
        await until(lambda: manager.tasks.get(generic_id).state == STATE_ANSWERED)
    assert manager.pending_mobile_judgment_authorizations() == [permit]

    task_id = new_task_id()
    nonce = "matching-phone-dispatch"
    replies = await asyncio.gather(*(dispatch(manager, phone, task_id=task_id, nonce=nonce) for _ in range(3)))
    assert sum(bool(reply.get("created")) for _, reply in replies) == 1, replies
    session_id = task_session_id(task_id)
    approval, = await until(lambda: manager.inbox.pending(session_id))
    engine = manager._engines[session_id]
    assert chosen == Path(manager.session_store.load(session_id).workspace)
    assert not (chosen / OUTPUT_FILE).exists()
    assert not manager.pending_mobile_judgment_authorizations()
    auth = manager.tasks.get(task_id).judgment_binding["protected_authorization"]
    assert auth["protected_asset_sha256"] == entry["asset_sha256"] and auth["selected_judgment_ids"] == [JUDGMENT_ID]
    assert auth["unlock_method"] == "password" and not live_authorization._prepared
    assert SENTINELS[3] in engine._current_instructions
    assert all(SENTINELS[3] not in snapshot for snapshot in (engine.work_base_instructions, engine.context_provider()))
    assert SENTINELS[3] not in json.dumps(manager.session_store.load(session_id).messages)
    offer = manager._companion_write_approvals[approval.id]
    assert (await manager.accept_mobile_frame(phone.frame(manager, approval.id, decision(offer))))["resolved"]
    await until(lambda: manager.inbox.get(task_item_id(task_id)))
    final = manager.tasks.get(task_id)
    assert final.state == STATE_ANSWERED and final.attempts == 1 and final.workspace_judgment is None, final.to_dict()
    assert not manager.is_running(session_id) and session_id not in manager._engines
    assert engine.kdna_active is None and engine._last_outbound_messages is None
    assert all(SENTINELS[3] not in snapshot for snapshot in (
        engine._initial_directory_base_instructions, engine._directory_base_instructions, engine._current_instructions,
    ))
    assert (chosen / OUTPUT_FILE).read_text() == MARKDOWN
    assert not list(Path(manager.default_workspace).iterdir())
    judgment_systems = [str(message["content"]) for model, messages in manager.provider.calls for message in messages
                        if message["role"] == "system" and JUDGMENT_ID in str(message["content"])]
    unselected = _protected_draft()["issues"][1]["judgment"]
    assert judgment_systems and all(SENTINELS[3] in prompt and "internal private advisory" in prompt
                                    and unselected not in prompt for prompt in judgment_systems)
    assert all(model == MODEL for model, _ in manager.provider.calls)

    # A retry of the already-recorded task must not consume a later grant to the same phone.
    later = await arm(http, request)
    _, repeated = await dispatch(manager, phone, task_id=task_id, nonce=nonce)
    assert repeated["ok"] and not repeated["created"] and manager.pending_mobile_judgment_authorizations() == [later]
    cancelled = await http.delete(ROUTE + "/" + later["permit_id"], headers=DESKTOP_HEADERS)
    assert cancelled.json() == {"ok": True, "cancelled": True} and cancelled.headers["cache-control"] == "no-store"
    assert (await http.delete(ROUTE + "/" + permit["permit_id"], headers=DESKTOP_HEADERS)).json()["cancelled"] is False

    result_path = f"/mobile/inbox/items/{task_item_id(task_id)}/body?include_delivery=1"
    origin_headers = {"authorization": f"Bearer {phone.token}"}
    assert (await http.get(result_path, headers={"authorization": f"Bearer {other.token}"})).status_code == 404
    result = await http.get(result_path, headers=origin_headers)
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    body = result.json()
    item, = body["judgment"]["items"]
    assert item["digest"] != final.judgment_binding["hashes"]["content_sha256"]
    assert body["judgment"] == {"mode": "workspace_active", "authorization_scope": "task",
                                "asset_id": selection["asset_id"], "asset_version": selection["asset_version"],
                                "file_sha256": entry["asset_sha256"].removeprefix("sha256:"),
                                "items": [{"section": "selection", "index": 1, "judgment_id": JUDGMENT_ID,
                                           "digest": item["digest"]}]}
    assert body["delivery"] == {"name": OUTPUT_FILE, "sha256": hashlib.sha256(MARKDOWN.encode()).hexdigest(),
                                "markdown": MARKDOWN, "citations": [{"start_line": 3, "end_line": 3,
                                                                     "judgment_ids": [JUDGMENT_ID]}]}
    assert all(JUDGMENT_ID not in json.dumps(frame) and SENTINELS[3] not in json.dumps(frame)
               for frame in manager._mobile_relay_hub.frames)
    for root in (manager.data_dir, manager.kdna_library().root, chosen):
        for file in (path for path in root.rglob("*") if path.is_file()):
            data = file.read_bytes()
            assert all(value.encode() not in data for value in (*SENTINELS[2:], FIXTURE_PASSWORD)), file.name

    (chosen / OUTPUT_FILE).write_text("A later edit")
    cold = SessionManager(workspace=manager.default_workspace, data_dir=manager.data_dir, model=MODEL,
                          provider=FixtureProvider())
    try:
        assert cold.pending_mobile_judgment_authorizations() == []
        assert cold.get_engine(session_id).kdna_active is None
        assert SENTINELS[3] not in cold.get_engine(session_id)._current_instructions
        with pytest.raises(KdnaTaskBindingError, match="authorization is unavailable"):
            cold.prepare_task_kdna_context(task_id, mobile_execution=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(cold)),
                                     base_url="http://127.0.0.1") as client:
            same = await client.get(result_path, headers=origin_headers)
        assert same.status_code == 200 and same.json() == body
        assert not cold.provider.calls
    finally:
        await cold.aclose()


@requires_cli
async def test_wrong_digest_expired_changed_model_or_asset_and_revoked_phone_never_attach(runtime, tmp_path, monkeypatch):
    manager, http = runtime
    phone = await Phone().pair(manager)
    other = await Phone().pair(manager)
    selection, entry = await import_export(tmp_path, http, rewrap=True)
    request = authorization_request(phone, selection, entry)
    for authorization, expected in [
        (_auth_payload(selection, entry, authorized=False), "KDNA_TASK_PROTECTED_AUTHORIZATION_REQUIRED"),
        (_auth_payload(selection, entry, asset_sha256="sha256:" + "0" * 64), "KDNA_TASK_PROTECTED_ASSET_MISMATCH"),
        (_auth_payload(selection, entry, password=FIXTURE_PASSWORD), "KDNA_TASK_PROTECTED_AUTHORIZATION_INVALID"),
    ]:
        denied = await http.post(ROUTE, headers=DESKTOP_HEADERS, json={**request, "protected_authorization": authorization})
        assert denied.status_code == 400 and denied.json()["code"] == expected
        assert FIXTURE_PASSWORD not in denied.text and denied.headers["cache-control"] == "no-store"
    permit = await arm(http, request)
    real = manager._mobile_judgment_authorizations[phone.device_id]
    monkeypatch.setitem(manager._mobile_judgment_authorizations, phone.device_id, replace(real, deadline=0))
    declined_id, expired = await dispatch(manager, phone)
    assert expired["code"] == "mobile_judgment_authorization_expired" and manager.tasks.get(declined_id) is None
    assert not real._prepared
    assert manager.pending_mobile_judgment_authorizations() == []
    assert (await http.delete(ROUTE + "/" + permit["permit_id"], headers=DESKTOP_HEADERS)).json()["cancelled"]

    await arm(http, request)
    monkeypatch.setattr(manager, "model", "openai:gpt-4o-mini")
    declined_id, wrong_model = await dispatch(manager, phone)
    assert wrong_model["code"] == "KDNA_TASK_PROTECTED_TARGET_MISMATCH" and manager.tasks.get(declined_id) is None
    monkeypatch.setattr(manager, "model", MODEL)
    installed = manager.kdna_library().root / entry["file"]
    original = installed.read_bytes()
    installed.write_bytes(original + b"changed ciphertext")
    declined_id, stale = await dispatch(manager, phone)
    assert stale["code"] == "KDNA_TASK_BINDING_ASSET_CHANGED" and manager.tasks.get(declined_id) is None
    installed.write_bytes(original)
    assert not manager.provider.calls

    other_permit = await arm(http, {**request, "device_id": other.device_id})
    original_authorization = manager._mobile_judgment_authorizations[phone.device_id]
    assert (await manager.revoke_device(phone.device_id))["ok"]
    denied_id, revoked = await dispatch(manager, phone)
    assert not revoked["ok"] and manager.tasks.get(denied_id) is None and not original_authorization._prepared
    assert manager.pending_mobile_judgment_authorizations() == [other_permit]
    other_account = manager._wall_account_id()
    monkeypatch.setattr(manager, "_wall_account_id", lambda: "another-account")
    denied_id, wrong_account = await dispatch(manager, other)
    assert not wrong_account["ok"] and manager.tasks.get(denied_id) is None
    assert manager.pending_mobile_judgment_authorizations() == []
    assert not manager.provider.calls and not manager.task_runner.running()

    surviving = manager._mobile_judgment_authorizations[other.device_id]
    manager.assistant_access.invalidate()
    assert not surviving._prepared
    monkeypatch.setattr(manager, "_wall_account_id", lambda: other_account)
    monkeypatch.setattr(judgment_authorization, "AUTHORIZATION_LIFETIME", 0.03)
    timed = await arm(http, {**request, "device_id": other.device_id})
    assert timed["permit_id"] != other_permit["permit_id"]
    timed_authorization = manager._mobile_judgment_authorizations[other.device_id]
    assert timed_authorization._prepared
    await until(lambda: not timed_authorization._prepared)
    declined_id, expired = await dispatch(manager, other)
    assert expired["code"] == "mobile_judgment_authorization_expired" and manager.tasks.get(declined_id) is None


def test_authorized_provider_never_falls_back_or_calls_a_different_model(monkeypatch):
    router = ProviderRouter(fallback_model="openai:gpt-4o-mini")
    calls = []

    def unavailable(*, model, settings, **_):
        calls.append((model, settings["cache_prompt"]))
        raise TimeoutError("fixture provider timed out")

    monkeypatch.setattr(router, "_prepare_stream", unavailable)
    monkeypatch.setattr(router, "_complete_once", unavailable)
    protected = MobileJudgmentProvider(router, "openai", "gpt-4o")
    for method in (protected.stream, protected.complete):
        with pytest.raises(TimeoutError):
            method(model=MODEL, messages=[{"role": "system", "content": "local fixture prompt"}])
        with pytest.raises(KdnaTaskBindingError, match="authorized model changed"):
            method(model="openai:gpt-4o-mini", messages=[])
    assert calls == [(MODEL, False), (MODEL, False)]
    request = AnthropicProvider(api_key="fixture-only")._request_kwargs(
        model="claude-sonnet-4-6", tools=None, settings={"cache_prompt": False},
        messages=[{"role": "system", "content": "fixture system"}, {"role": "user", "content": "fixture user"}],
    )
    assert request["system"] == "fixture system" and "cache_control" not in json.dumps(request["messages"])

from __future__ import annotations

import sys
from types import ModuleType
from unittest.mock import Mock, call

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def soul_api(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    keyring = ModuleType("keyring")
    blocked_keyring_calls = [
        Mock(side_effect=AssertionError("System keyring access is forbidden in route tests"))
        for _ in range(3)
    ]
    keyring.get_password, keyring.set_password, keyring.delete_password = blocked_keyring_calls
    monkeypatch.setitem(sys.modules, "keyring", keyring)

    from coworker.server.soul_routes import register_soul_routes

    service = Mock()
    manager = Mock(spec=["soul_service", "has_configured_llm", "notify_soul_candidates_updated"])
    manager.soul_service.return_value = service
    manager.has_configured_llm.return_value = True
    app = FastAPI()

    @app.middleware("http")
    async def restricted_context(request, call_next):
        if request.headers.get("X-Test-Soul-Restricted"):
            request.scope["assistant_guard"] = object()
        return await call_next(request)

    register_soul_routes(app, manager)
    with TestClient(app) as client:
        yield client, manager, service

    for keyring_call in blocked_keyring_calls:
        keyring_call.assert_not_called()


@pytest.mark.parametrize("initialized", [False, True])
def test_status_only_reports_service_state(soul_api, initialized):
    client, manager, service = soul_api
    document = {"ok": True, "initialized": initialized, "locked": initialized}
    service.status.return_value = document

    response = client.get("/v1/soul/status")

    assert response.status_code == 200
    assert response.json() == document
    manager.soul_service.assert_called_once_with()
    manager.has_configured_llm.assert_not_called()
    manager.notify_soul_candidates_updated.assert_not_called()
    assert service.mock_calls == [call.status()]


def test_unlock_without_body_returns_the_service_document(soul_api):
    client, _, service = soul_api
    status = {"ok": True, "initialized": True, "locked": False, "pending_candidate_count": 2}
    document = {"ok": True, "status": status}
    service.unlock.return_value = document

    response = client.post("/v1/soul/unlock")

    assert response.status_code == 200
    assert response.json() == document
    assert service.mock_calls == [call.unlock()]


def test_only_explicit_legacy_choice_uses_the_old_key(soul_api):
    client, _, service = soul_api
    needs_choice = {"ok": False, "code": "SOUL_LEGACY_KEY_AVAILABLE", "error": "Legacy key available"}
    unlocked = {"ok": True, "status": {"ok": True, "initialized": True, "locked": False}}
    service.unlock.side_effect = [needs_choice, unlocked]

    response = client.post("/v1/soul/unlock", json={"legacy_key": False})
    assert response.status_code == 409
    assert response.json() == needs_choice
    assert service.mock_calls == [call.unlock()]

    response = client.post("/v1/soul/unlock", json={"legacy_key": True})
    assert response.status_code == 200
    assert response.json() == unlocked
    assert service.mock_calls == [call.unlock(), call.unlock(legacy_key=True)]


@pytest.mark.parametrize("body", [[], {"legacy_key": "true"}, {"legacy_key": 1}, {"legacy_key": None}])
def test_unlock_rejects_non_boolean_legacy_choice(soul_api, body):
    client, manager, service = soul_api

    response = client.post("/v1/soul/unlock", json=body)

    assert response.status_code == 400
    assert response.json()["code"] == "SOUL_UNLOCK_INVALID"
    manager.soul_service.assert_not_called()
    service.unlock.assert_not_called()


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("unlock", None),
        ("unlock", {"legacy_key": True}),
        ("bootstrap", {}),
        ("import/apply", {"initialize_if_missing": True}),
    ],
)
def test_restricted_actor_cannot_request_soul_key_access(soul_api, path, body):
    client, manager, _ = soul_api

    response = client.post(
        f"/v1/soul/{path}",
        headers={"X-Test-Soul-Restricted": "yes"},
        json=body,
    )

    assert response.status_code == 403
    assert response.json()["code"] == "SOUL_RESTRICTED_CONTEXT"
    manager.soul_service.assert_not_called()


@pytest.mark.parametrize(
    ("code", "http_status"),
    [
        ("SOUL_LOCKED", 423),
        ("SOUL_KEY_BUSY", 409),
        ("SOUL_KEY_TIMEOUT", 503),
        ("SOUL_KEY_UNAVAILABLE", 503),
        ("SOUL_NOT_INITIALIZED", 400),
    ],
)
def test_unlock_preserves_specific_failure_code(soul_api, code, http_status):
    client, _, service = soul_api
    document = {"ok": False, "code": code, "error": "Soul vault unavailable"}
    service.unlock.return_value = document

    response = client.post("/v1/soul/unlock")

    assert response.status_code == http_status
    assert response.json() == document


def test_bootstrap_key_failure_does_not_broadcast(soul_api):
    client, manager, service = soul_api
    document = {"ok": False, "code": "SOUL_KEY_TIMEOUT", "error": "Soul key access timed out"}
    service.bootstrap.return_value = document

    response = client.post("/v1/soul/bootstrap")

    assert response.status_code == 503
    assert response.json() == document
    service.bootstrap.assert_called_once()
    manager.notify_soul_candidates_updated.assert_not_called()


@pytest.mark.parametrize(
    ("method", "path", "body", "service_method"),
    [
        ("POST", "candidates/receipt/confirm", {}, "confirm_candidate"),
        ("PATCH", "settings", {"muted": True}, "update_settings"),
        ("POST", "grow/corpus", {"source_type": "paste", "text": "Synthetic text"}, "create_corpus_job"),
        ("POST", "import/preview", {"content_b64": "YQ=="}, "preview_import"),
        ("POST", "fork-export", {"export_passphrase": "synthetic-passphrase"}, "fork_export"),
        ("GET", "raw-read", None, "read_raw_kdna_bytes"),
        ("GET", "raw-read?format=binary", None, "read_raw_kdna_bytes"),
    ],
)
def test_locked_operations_report_lock_without_unlocking(soul_api, method, path, body, service_method):
    client, _, service = soul_api
    document = {"ok": False, "code": "SOUL_LOCKED", "error": "Soul vault is locked"}
    operation = getattr(service, service_method)
    operation.return_value = document

    response = client.request(method, f"/v1/soul/{path}", json=body)

    assert response.status_code == 423
    assert response.json() == document
    operation.assert_called_once()
    service.bootstrap.assert_not_called()
    service.unlock.assert_not_called()


def test_import_requires_explicit_permission_to_initialize(soul_api):
    client, _, service = soul_api
    needs_initialization = {"ok": False, "code": "SOUL_NOT_INITIALIZED", "error": "Soul is not initialized"}
    restored = {"ok": True, "applied": 1}
    service.apply_import.side_effect = [needs_initialization, restored]
    payload = {
        "preview_id": "preview",
        "mode": "direct_restore",
        "decisions": [{"item_id": "judgment", "action": "accept"}],
    }

    response = client.post("/v1/soul/import/apply", json=payload)
    assert response.status_code == 400
    assert response.json() == needs_initialization
    service.apply_import.assert_called_once_with(**payload, initialize_if_missing=False)

    response = client.post("/v1/soul/import/apply", json={**payload, "initialize_if_missing": True})
    assert response.status_code == 200
    assert response.json() == restored
    assert service.apply_import.call_args == call(**payload, initialize_if_missing=True)
    service.bootstrap.assert_not_called()
    service.unlock.assert_not_called()


@pytest.mark.parametrize("flag", [None, "true", 1])
def test_import_rejects_non_boolean_permission(soul_api, flag):
    client, manager, service = soul_api

    response = client.post(
        "/v1/soul/import/apply",
        json={"preview_id": "preview", "mode": "direct_restore", "decisions": [], "initialize_if_missing": flag},
    )

    assert response.status_code == 400
    assert response.json()["code"] == "SOUL_IMPORT_INVALID"
    manager.soul_service.assert_not_called()
    service.apply_import.assert_not_called()

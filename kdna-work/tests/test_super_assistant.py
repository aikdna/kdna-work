from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest
from fastapi.testclient import TestClient

from coworker import account_wall
from coworker.server import SessionManager, create_app
from coworker.super_assistant import AssistantIdentityError, SuperAssistantStore


def test_identity_is_account_bound_and_survives_rename_reopen(tmp_path):
    store = SuperAssistantStore(tmp_path)
    first = store.save("account-a", "小知")
    assert store.save("account-a", "小知") == first
    second = store.save("account-b", "小知")
    assert second["id"] != first["id"]
    renamed = store.save("account-a", "知知", rename=True, identity_id=first["id"])
    assert renamed["id"] == first["id"]
    assert renamed["created_at"] == first["created_at"]
    assert SuperAssistantStore(tmp_path).get("account-a") == renamed
    assert store.get("account-b") == second
    assert store.path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(AssistantIdentityError, match="identity_mismatch"):
        store.save("account-b", "越界", rename=True, identity_id=first["id"])
    with pytest.raises(AssistantIdentityError, match="identity_already_named"):
        store.save("account-a", "新主体")


def test_concurrent_creation_has_one_stable_identity(tmp_path):
    with ThreadPoolExecutor(max_workers=8) as pool:
        values = list(pool.map(lambda _: SuperAssistantStore(tmp_path).save("account", "小知"), range(24)))
    assert len({value["id"] for value in values}) == 1


@pytest.mark.parametrize("damage", ["missing", "empty", "garbage", "missing-schema", "wrong-schema"])
def test_damage_never_silently_recreates_identity(tmp_path, damage):
    store = SuperAssistantStore(tmp_path)
    store.save("account", "小知")
    if damage == "missing":
        store.path.unlink()
    elif damage in {"empty", "garbage"}:
        store.path.write_bytes(b"" if damage == "empty" else b"not a database")
    else:
        with sqlite3.connect(store.path) as db:
            db.execute("DROP TABLE identity")
            if damage == "wrong-schema":
                db.execute("CREATE TABLE identity (subject TEXT, id TEXT, name TEXT, created_at REAL, updated_at REAL)")
    for operation in [lambda: store.get("account"), lambda: store.save("account", "另一位")]:
        with pytest.raises(AssistantIdentityError):
            operation()


@pytest.mark.parametrize("name", ["", "  ", "a" * 49, "bad\nname", 42, None])
def test_name_validation(tmp_path, name):
    with pytest.raises(AssistantIdentityError, match="invalid_name"):
        SuperAssistantStore(tmp_path).save("account", name)
    assert not (tmp_path / "super-assistant.sqlite3").exists()


def test_api_never_uses_client_owner_or_leaks_another_identity(tmp_path, monkeypatch):
    current = {"enabled": True, "signed_in": True, "user_id": "account-a"}
    monkeypatch.setattr(account_wall, "status", lambda: dict(current))
    manager = SessionManager(data_dir=tmp_path)
    client = TestClient(create_app(manager))
    response = client.get("/v1/super-assistant")
    assert response.headers["cache-control"] == "private, no-store"
    first = response.json()
    assert first["identity"] is None
    assert first["capabilities"]["conversation"] is True
    assert all(not first["capabilities"][key] for key in ("memory", "judgment", "learning", "delegation"))
    assert client.post("/v1/super-assistant", json={"name": "小知", "owner": "account-b", "context": first["context"]}).status_code == 400
    created = client.post("/v1/super-assistant", json={"name": "小知", "context": first["context"]}).json()["identity"]
    assert client.get("/v1/employees").json()["employees"] == []
    assert client.get("/v1/sessions").json()["sessions"] == []
    current["user_id"] = "account-b"
    second = client.get("/v1/super-assistant").json()
    assert second["identity"] is None
    assert created["id"] not in str(second)
    assert client.post("/v1/super-assistant", json={"name": "late-save", "context": first["context"]}).status_code == 409
    assert client.patch("/v1/super-assistant", json={"name": "越界", "id": created["id"], "context": second["context"]}).status_code == 409
    current["signed_in"] = False
    assert client.get("/v1/super-assistant").json() == {"ok": True, "authenticated": False, "identity": None}
    assert client.post("/v1/super-assistant", json={"name": "匿名", "context": second["context"]}).status_code == 401
    current.update(signed_in=True, user_id="account-a")
    assert client.get("/v1/super-assistant").json()["identity"] == created


def test_account_status_failure_does_not_create_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(account_wall, "status", lambda: (_ for _ in ()).throw(OSError("unavailable")))
    client = TestClient(create_app(SessionManager(data_dir=tmp_path)))
    assert client.get("/v1/super-assistant").json()["authenticated"] is False
    assert client.post("/v1/super-assistant", json={"name": "小知"}).status_code == 503
    assert not (tmp_path / "super-assistant.sqlite3").exists()

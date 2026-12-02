"""Tests for the model API-key settings path (Tauri desktop Phase 2).

A Tauri-launched sidecar doesn't inherit the shell env, so the key may live only in the
SecretStore. These cover: the env→store resolver, the status shape (never leaks the key),
and the REST round-trip. No network, no model calls.
"""

from __future__ import annotations

from pathlib import Path

from coworker.providers import resolve_api_key
from coworker.secrets import SecretStore


def test_resolve_api_key_prefers_env(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-123")
    secrets = SecretStore(path=tmp_path / "secrets.json")
    secrets.put("provider:openai", {"type": "api_key", "api_key": "sk-store-999"})
    assert resolve_api_key(secrets) == "sk-env-123"


def test_resolve_api_key_falls_back_to_store(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    secrets = SecretStore(path=tmp_path / "secrets.json")
    assert resolve_api_key(secrets) is None
    secrets.put("provider:openai", {"type": "api_key", "api_key": "sk-store-999"})
    assert resolve_api_key(secrets) == "sk-store-999"


def test_settings_rest_roundtrip(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server.app import create_app
    from coworker.server.manager import SessionManager

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(data_dir=tmp_path / "data")
    client = TestClient(create_app(manager))

    before = client.get("/v1/settings").json()
    assert (
        before["has_key"] is False
        and before["source"] is None
        and before["provider"] == "openai"
    )
    assert before["onboarded"] is False and before["model"] in before["models"]

    set_resp = client.post(
        "/v1/settings/model-key", json={"api_key": "sk-secret-xyz"}
    ).json()
    assert (
        set_resp["ok"] is True
        and set_resp["has_key"] is True
        and set_resp["source"] == "store"
    )

    after = client.get("/v1/settings").json()
    assert after["has_key"] is True
    # the key value is never returned by either endpoint
    assert "sk-secret-xyz" not in str(set_resp) and "api_key" not in after

    # empty key is rejected
    assert (
        client.post("/v1/settings/model-key", json={"api_key": "  "}).json()["ok"]
        is False
    )


def test_default_model_and_onboarding_persist(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server.app import create_app
    from coworker.server.manager import SessionManager

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    data_dir = tmp_path / "data"
    client = TestClient(create_app(SessionManager(data_dir=data_dir)))

    # set a default model + mark onboarded
    assert (
        client.post("/v1/settings/default-model", json={"model": "gpt-4o"}).json()[
            "model"
        ]
        == "gpt-4o"
    )
    assert (
        client.post("/v1/settings/onboarded", json={"value": True}).json()["onboarded"]
        is True
    )
    assert (
        client.post("/v1/settings/default-model", json={"model": " "}).json()["ok"]
        is False
    )

    # a fresh manager over the same data dir restores both from prefs.json
    reborn = SessionManager(data_dir=data_dir)
    assert reborn.model == "gpt-4o"
    s = reborn.get_settings()
    assert s["onboarded"] is True and s["model"] == "gpt-4o"


def test_nav_layout_setting_roundtrips(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server.app import create_app
    from coworker.server.manager import SessionManager

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    data_dir = tmp_path / "data"
    client = TestClient(create_app(SessionManager(data_dir=data_dir)))

    # defaults to "flat"
    assert client.get("/v1/settings").json()["nav_layout"] == "flat"

    resp = client.post("/v1/settings/nav-layout", json={"nav_layout": "grouped"}).json()
    assert resp == {"ok": True, "nav_layout": "grouped"}
    assert client.get("/v1/settings").json()["nav_layout"] == "grouped"

    # unknown value falls back to flat; persists across a restart
    assert (
        client.post("/v1/settings/nav-layout", json={"nav_layout": "bogus"}).json()[
            "nav_layout"
        ]
        == "flat"
    )
    client.post("/v1/settings/nav-layout", json={"nav_layout": "grouped"})
    reborn = SessionManager(data_dir=data_dir)
    assert reborn.get_settings()["nav_layout"] == "grouped"


def test_scratch_base_setting_persists_and_drives_provisioning(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from coworker.server.app import create_app
    from coworker.server.manager import SessionManager

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    data_dir = tmp_path / "data"
    client = TestClient(create_app(SessionManager(data_dir=data_dir)))

    # Defaults to the base space sessions dir (kdna work rebrand of the upstream ~/OpenWorker
    # default). The base space follows an explicit COWORKER_STATE_DIR (isolation guard,
    # 2026-09-19), so this isolated instance defaults inside its own state and can never write
    # the shared ~/.kdnawork/sessions. The byte-identical `~/.kdnawork/sessions` default — with
    # no override in play — is pinned in tests/test_base_space_isolation.py.
    assert (
        client.get("/v1/settings").json()["scratch_base"]
        == str(tmp_path / "state" / "sessions")
    )

    base = tmp_path / "my coworker files"
    resp = client.post("/v1/settings/scratch-base", json={"path": str(base)}).json()
    assert resp["ok"] is True and resp["scratch_base"] == str(base)
    assert base.is_dir()  # created on set
    assert (
        client.post("/v1/settings/scratch-base", json={"path": " "}).json()["ok"]
        is False
    )

    # persists across a restart and actually drives where scratch dirs are provisioned
    reborn = SessionManager(data_dir=data_dir)
    assert reborn.get_settings()["scratch_base"] == str(base)
    scratch = reborn._provision_scratch("sess-xyz")
    assert Path(scratch) == (base / "sess-xyz").resolve() and Path(scratch).is_dir()


def test_ollama_models_gated_on_liveness(tmp_path, monkeypatch):
    """`ollama:*` entries show only while a local Ollama answers — keyless must not mean
    always-present (a stray ollama:<junk> pref would otherwise render forever)."""
    from coworker.server.manager import SessionManager

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(data_dir=tmp_path / "data")
    manager.add_model("ollama:llama3.3")

    monkeypatch.setattr(SessionManager, "_ollama_alive", lambda self: False)
    assert "ollama:llama3.3" not in manager.get_settings()["models"]

    monkeypatch.setattr(SessionManager, "_ollama_alive", lambda self: True)
    assert "ollama:llama3.3" in manager.get_settings()["models"]


def test_configured_ollama_pulled_models_join_picker(tmp_path, monkeypatch):
    """Upstream #386: a configured, LIVE Ollama's pulled models appear in the picker
    WITHOUT a manual add — `_curated_models` merges `_ollama_models()`."""
    from types import SimpleNamespace

    import httpx

    from coworker.server.manager import SessionManager

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(data_dir=tmp_path / "data")

    # a fake Ollama answering /api/version + /api/tags with two pulled models
    def fake_get(url, **kw):
        if url.endswith("/api/version"):
            return SimpleNamespace(status_code=200)
        if url.endswith("/api/tags"):
            return SimpleNamespace(json=lambda: {"models": [
                {"name": "qwen3.5:4b", "size": 1},
                {"name": "llama3.2:3b", "size": 1},
            ]})
        return SimpleNamespace(status_code=404)

    monkeypatch.setattr(httpx, "get", fake_get)
    manager.secrets.put("provider:ollama", {"base_url": "http://127.0.0.1:11434"})
    monkeypatch.setattr(SessionManager, "_ollama_alive", lambda self: True)

    models = manager.get_settings()["models"]
    assert "ollama:qwen3.5:4b" in models
    assert "ollama:llama3.2:3b" in models


def test_compaction_context_window_override_roundtrip(tmp_path, monkeypatch):
    """B4 #441 — per-model context-window override persists, reaches the engine's
    compaction config, and clears on tokens=None.

    Without a cached engine, its actual outbound tool set is unmeasured. Persist a
    structurally valid override with that explicit status; runtime still validates
    the actual tool set. A registry-wide guessed floor must not reject small models.
    """
    from coworker.server.manager import SessionManager

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(data_dir=tmp_path / "data")

    res = manager.set_compaction_context_window("ollama:qwen3.5:4b", 8_192)
    assert res["ok"] is True
    assert res["validation"] == "unmeasured"
    assert res["validated_engines"] == 0 and manager._engines == {}
    assert res["context_window_overrides"] == {"ollama:qwen3.5:4b": 8_192}

    # survives a restart (persisted prefs) and feeds the live settings getter
    reborn = SessionManager(data_dir=tmp_path / "data")
    assert reborn.compaction_settings()["context_window_overrides"] == {
        "ollama:qwen3.5:4b": 8_192
    }

    # clears on None
    res2 = reborn.set_compaction_context_window("ollama:qwen3.5:4b", None)
    assert res2["ok"] is True
    assert res2["validation"] == "unmeasured"
    assert res2["context_window_overrides"] == {}

    # validation
    assert reborn.set_compaction_context_window("", 8192)["ok"] is False
    assert reborn.set_compaction_context_window("m", 50)["ok"] is False


def test_ollama_configured_flag_is_liveness_gated_not_keyless(tmp_path, monkeypatch):
    """Honesty red line: a machine with NO local Ollama must not report the provider as
    'configured' — keyless ≠ present. The provider list and model_ready must follow
    the liveness probe, not the descriptor's needs_key shortcut."""
    from coworker.server.manager import SessionManager

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(data_dir=tmp_path / "data")

    # No local Ollama → NOT configured, model_ready false for an ollama default.
    monkeypatch.setattr(SessionManager, "_ollama_alive", lambda self: False)
    by_name = {p["name"]: p for p in manager.get_providers()}
    assert by_name["ollama"]["configured"] is False
    manager.set_default_model("ollama:qwen3-coder:30b")
    assert manager.get_settings()["model_ready"] is False

    # Live local Ollama → configured True again.
    monkeypatch.setattr(SessionManager, "_ollama_alive", lambda self: True)
    by_name = {p["name"]: p for p in manager.get_providers()}
    assert by_name["ollama"]["configured"] is True
    assert manager.get_settings()["model_ready"] is True


def test_ollama_liveness_cache_is_keyed_on_base_url(tmp_path, monkeypatch):
    """Regression (2026-08-14): the 30s liveness cache must be keyed on the configured
    base_url. Switching the Ollama endpoint mid-session has to re-probe — otherwise a
    dead endpoint inherits the old server's liveness (and model list), and a live
    endpoint stays hidden, for up to 30s."""
    from coworker.server.manager import SessionManager
    from coworker.tools import ollama_setup

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    manager = SessionManager(data_dir=tmp_path / "data")

    probes = []
    alive_by_base = {"http://10.0.0.1:11434": True, "http://10.0.0.2:11434": False}

    def fake_server_alive(base, timeout=0.8):
        probes.append(base)
        return alive_by_base[base]

    monkeypatch.setattr(ollama_setup, "server_alive", fake_server_alive)

    manager.set_provider("ollama", {"base_url": "http://10.0.0.1:11434"})
    assert manager._ollama_alive() is True
    assert manager._ollama_alive() is True  # warm cache: no second probe
    assert probes == ["http://10.0.0.1:11434"]

    # Endpoint change must bypass the warm cache even inside the 30s window.
    manager.set_provider("ollama", {"base_url": "http://10.0.0.2:11434"})
    assert manager._ollama_alive() is False
    assert probes[-1] == "http://10.0.0.2:11434"

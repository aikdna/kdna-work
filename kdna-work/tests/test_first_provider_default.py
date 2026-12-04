"""Provider setup publishes a usable default to the current process and its first chat."""

import pytest
from fastapi.testclient import TestClient

from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ProviderRouter, provider_descriptors
from coworker.providers.registry import get_descriptor
from coworker.server import SessionManager, create_app


@pytest.fixture
def first_setup(tmp_path, monkeypatch):
    for descriptor in provider_descriptors():
        if descriptor.env_key:
            monkeypatch.delenv(descriptor.env_key, raising=False)
    monkeypatch.setattr(SessionManager, "_ollama_alive", lambda self: False)
    monkeypatch.setattr(SessionManager, "_maybe_autotitle", lambda *_: None)
    monkeypatch.setattr(SessionManager, "_maybe_learn_personal_context", lambda *_, **__: None)

    routed_models = []

    class LocalFixture(ProviderClient):
        def capabilities(self, model):
            return ModelCapabilities()

        def complete(self, *, model, messages, tools=None, **settings):
            return AssistantTurn(text="First reply", finish_reason="stop")

    def local_client(_router, model):
        routed_models.append(model)
        return LocalFixture()

    monkeypatch.setattr(ProviderRouter, "_client_for", local_client)
    manager = SessionManager(data_dir=tmp_path / "records")
    return manager, TestClient(create_app(manager)), routed_models


def save_provider(client, provider):
    body = {"name": provider, "fields": {"api_key": "isolated-fixture-only"}}
    saved = client.post("/v1/providers", json=body)
    assert saved.status_code == 200 and saved.json()["ok"] is True
    return saved.json()


@pytest.mark.parametrize("entry", ["provider", "legacy_key"])
def test_first_openai_save_is_ready_for_a_same_process_chat(first_setup, entry):
    manager, client, routed_models = first_setup
    before = client.get("/v1/settings").json()
    assert before["model"] == "" and before["model_ready"] is False
    chosen = get_descriptor("openai").recommended_model
    with client.websocket_connect("/ws/session/first-configured-chat?agent=chat") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "ready" and ready["data"]["model"] == ""
        if entry == "provider":
            saved = save_provider(client, "openai")
            assert saved["recommended_model"] == chosen
        else:
            response = client.post("/v1/settings/model-key", json={"api_key": "isolated-fixture-only"})
            saved = response.json()
            assert response.status_code == 200 and saved["ok"] is True

        provider = next(row for row in client.get("/v1/providers").json() if row["name"] == "openai")
        assert provider["configured"] is True and "api_key" not in provider["values"]
        after = client.get("/v1/settings").json()
        assert (manager.model, after["model"], after["model_ready"]) == (chosen, chosen, True)
        assert chosen in after["models"]
        if entry == "legacy_key":
            assert saved["model"] == chosen and saved["model_ready"] is True

        ws.send_json({"type": "user_message", "text": "Start with my new default"})
        for _ in range(30):
            event = ws.receive_json()
            assert event["type"] not in {"error", "input_rejected"}, event
            if event["type"] == "turn_done":
                break
        else:
            pytest.fail("the first turn did not finish")
    assert routed_models == [chosen]
    history = client.get("/v1/sessions/first-configured-chat/messages").json()["messages"]
    assert [message["content"] for message in history if message["role"] == "assistant"] == ["First reply"]
    assert SessionManager(data_dir=manager.data_dir).model == chosen


def test_second_provider_and_later_profile_save_preserve_the_existing_model(first_setup):
    manager, client, _ = first_setup
    save_provider(client, "anthropic")
    chosen = "anthropic:" + get_descriptor("anthropic").recommended_model
    assert manager.model == chosen
    save_provider(client, "openai")
    assert manager.model == chosen

    custom = "gpt-user-defined"
    selected = client.post("/v1/settings/default-model", json={"model": custom}).json()
    assert selected["ok"] is True and selected["model_ready"] is True
    save_provider(client, "anthropic")
    after = client.get("/v1/settings").json()
    assert after["model"] == custom and after["model_ready"] is True
    assert SessionManager(data_dir=manager.data_dir).model == custom


def test_saved_profile_without_recommendation_is_not_a_ready_default(first_setup, monkeypatch):
    manager, client, routed_models = first_setup
    suggested = manager._suggested_models
    monkeypatch.setattr(manager, "_suggested_models", lambda name: [] if name == "openai" else suggested(name))
    assert save_provider(client, "openai")["recommended_model"] == get_descriptor("openai").recommended_model

    after = client.get("/v1/settings").json()
    assert after["has_key"] is True and manager.model == after["model"] == ""
    assert after["model_ready"] is False
    assert routed_models == []

    custom = "gpt-user-defined"
    selected = client.post("/v1/settings/default-model", json={"model": custom}).json()
    assert selected["ok"] is True and selected["model"] == custom and selected["model_ready"] is True


def test_unconfigured_background_ollama_never_hijacks_default_or_empty_assistant(tmp_path, monkeypatch):
    """A background Ollama daemon that the user never configured must not silently
    become the default model or linger on an untouched (0-message) session once a
    real provider (e.g. DeepSeek) is configured."""
    from coworker.sessions import SessionRecord

    for descriptor in provider_descriptors():
        if descriptor.env_key:
            monkeypatch.delenv(descriptor.env_key, raising=False)
    monkeypatch.setattr(SessionManager, "_ollama_alive", lambda self: True)

    mgr = SessionManager(data_dir=tmp_path / "records")
    # Background Ollama is alive, but provider:ollama was NEVER configured → no phantom qwen3-coder:30b.
    assert mgr.model == ""
    assert "ollama:qwen3-coder:30b" not in mgr.get_settings()["models"]

    # Even if an earlier untouched session carried a stale unconfigured ollama model,
    # configuring DeepSeek + setting default realigns it immediately.
    stale_sid = "sa-stale-empty"
    mgr.session_store.save(
        SessionRecord(
            session_id=stale_sid,
            workspace=str(tmp_path),
            model="ollama:qwen3-coder:30b",
            mode="interactive",
            agent="cowork",
        )
    )
    mgr.set_provider("deepseek", {"api_key": "sk-test-deepseek"})
    assert mgr.model.startswith("deepseek:")
    assert mgr.session_store.load(stale_sid).model == mgr.model
    assert "ollama:qwen3-coder:30b" not in mgr.get_settings()["models"]

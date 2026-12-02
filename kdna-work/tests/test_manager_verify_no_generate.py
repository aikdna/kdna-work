"""W1 R1 — public manager.verify_provider chain is a NON-GENERATING configuration check.

The manager merges form/stored field values, builds the provider call, and delegates to
verify_provider_key. We drive the REAL manager→registry call path (the registry function is
NOT mocked; only httpx and the SecretStore write side are instrumented). Assertions:
  - verify never issues a generation POST (no chat/completions, no /api/chat) — for a
    no-model form and for a form carrying an explicit model field;
  - verify does not persist credentials (SecretStore.put is never called);
  - an explicit model field is legal config and is never sent as a generation.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from coworker.server.manager import SessionManager
from coworker.secrets import SecretStore


class _Requests:
    def __init__(self) -> None:
        self.gets: list[tuple[str, dict]] = []
        self.posts: list[tuple[str, dict]] = []


def _make_response(status: int, body: dict | None = None, json_ok: bool = True):
    if json_ok:
        return SimpleNamespace(status_code=status, json=lambda: body)
    return SimpleNamespace(status_code=status, json=lambda: (_ for _ in ()).throw(ValueError("no json")))


def _stub_httpx(monkeypatch, reqs):
    def fake_get(url, **kwargs):
        reqs.gets.append((url, kwargs))
        if "/api/version" in url:
            return _make_response(200, {"version": "0.1.0"})
        if "/api/tags" in url:
            return _make_response(200, {"models": [{"name": "llama3"}]})
        return _make_response(200, {"data": [{"id": "gpt-5.6-sol"}]})

    def fake_post(url, **kwargs):
        reqs.posts.append((url, kwargs))
        raise AssertionError("verify must never issue a generation POST")

    monkeypatch.setattr("httpx.get", fake_get)
    monkeypatch.setattr("httpx.post", fake_post)


@pytest.fixture
def manager_and_spy(tmp_path, monkeypatch):
    """A real Manager over a private state dir, whose SecretStore.put is spy-able and whose
    SecretStore itself is a spy instance, so we can prove verify writes nothing."""
    writes: list[tuple[str, dict]] = []
    real = SecretStore()

    class SpyStore(SecretStore):
        def put(self, profile: str, data: dict) -> None:
            writes.append((profile, data))
            return real.put(profile, data)

    monkeypatch.setattr("coworker.server.manager.SecretStore", SpyStore)
    manager = SessionManager(workspace=str(tmp_path / "ws"), model="")
    manager.secrets = SpyStore()  # real writes land in isolated state dir
    return manager, writes


def test_manager_verify_openai_no_model_zero_generations(monkeypatch, manager_and_spy):
    manager, writes = manager_and_spy
    reqs = _Requests()
    _stub_httpx(monkeypatch, reqs)
    writes.clear()
    res = manager.verify_provider("openai", {"api_key": "sk-synthetic"})
    assert res["ok"] is True
    assert reqs.posts == [], "verify with no explicit model must not generate"
    assert writes == [], "verify must not persist credentials"


def test_manager_verify_with_explicit_model_still_zero_generations(monkeypatch, manager_and_spy):
    manager, writes = manager_and_spy
    reqs = _Requests()
    _stub_httpx(monkeypatch, reqs)
    writes.clear()
    res = manager.verify_provider(
        "openai", {"api_key": "sk-synthetic", "model": "user-selected"}
    )
    assert res["ok"] is True
    assert reqs.posts == [], "a model form field must not trigger a generation during verify"
    assert writes == []


def test_manager_verify_bad_key_never_generates(monkeypatch, manager_and_spy):
    manager, writes = manager_and_spy
    reqs = _Requests()

    def fake_get(url, **kwargs):
        reqs.gets.append((url, kwargs))
        if "/api/version" in url:
            return _make_response(200, {"version": "0.1.0"})
        if "/api/tags" in url:
            return _make_response(200, {"models": [{"name": "llama3"}]})
        return _make_response(401, {"error": {"message": "invalid"}})

    def fake_post(url, **kwargs):
        reqs.posts.append((url, kwargs))
        raise AssertionError("no generation POST")

    monkeypatch.setattr("httpx.get", fake_get)
    monkeypatch.setattr("httpx.post", fake_post)
    writes.clear()
    res = manager.verify_provider("openai", {"api_key": "sk-bad"})
    assert res["ok"] is False
    assert reqs.posts == []
    assert writes == []
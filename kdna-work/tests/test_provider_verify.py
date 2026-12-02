"""Tests for provider key detection + the live (read-only, NON-GENERATING) Test/verify path.

Since W1 rework (registry.go: verify_provider_key is a configuration/credential check only):
the single httpx.get is monkeypatched so no network is touched, and we assert that a
generation POST is NEVER issued during verify (no chat/completions, no /api/chat). Success
requires a 2xx HTTP status AND a body whose model list matches the endpoint's contract.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from coworker.providers import detect_provider, verify_provider_key


# -- detect_provider ------------------------------------------------------------
@pytest.mark.parametrize(
    "key,expected",
    [
        ("sk-ant-api03-abc", "anthropic"),
        ("sk-or-v1-abc", "openrouter"),
        ("AIzaSyAbc123", "gemini"),
        ("sk-proj-abc", "openai"),
        ("sk_live_abc", "openai"),
        ("", None),
        ("   ", None),
        ("nonsense", None),
    ],
)
def test_detect_provider(key, expected):
    assert detect_provider(key) == expected


# -- verify_provider_key: status-code + body mapping and per-provider request shape -------
# List succeeds ONLY with the endpoint's model-list field present. Requests are captured so
# we can assert verify NEVER issues a generation POST.
class _Requests:
    def __init__(self) -> None:
        self.gets: list[tuple[str, dict]] = []
        self.posts: list[tuple[str, dict]] = []


def _make_response(status: int, body: dict | None = None, json_ok: bool = True):
    if json_ok:
        return SimpleNamespace(status_code=status, json=lambda: body)
    return SimpleNamespace(status_code=status, json=lambda: (_ for _ in ()).throw(ValueError("no json")))


def _stub_httpx(monkeypatch, reqs: _Requests, get_resp, post_resp=None):
    def fake_get(url, **kwargs):
        reqs.gets.append((url, kwargs))
        return get_resp()

    def fake_post(url, **kwargs):
        reqs.posts.append((url, kwargs))
        if post_resp is not None:
            return post_resp()
        raise AssertionError("verify must never issue a generation POST")

    monkeypatch.setattr("httpx.get", fake_get)
    monkeypatch.setattr("httpx.post", fake_post)


def test_verify_openai_ok(monkeypatch):
    reqs = _Requests()
    _stub_httpx(
        monkeypatch,
        reqs,
        get_resp=lambda: _make_response(200, {"object": "list", "data": [{"id": "gpt-5.6-sol"}]}),
    )
    assert verify_provider_key("openai", api_key="sk-x") == {"ok": True}
    assert reqs.gets[0][0] == "https://api.openai.com/v1/models"
    assert reqs.gets[0][1]["headers"]["Authorization"] == "Bearer sk-x"
    assert reqs.posts == []  # zero generation calls during a successful verify


def test_verify_openai_custom_endpoint(monkeypatch):
    reqs = _Requests()
    _stub_httpx(
        monkeypatch,
        reqs,
        get_resp=lambda: _make_response(200, {"object": "list", "data": [{"id": "m"}]}),
    )
    verify_provider_key("openai", api_key="sk-x", base_url="https://gw.example/openai/v1/")
    # trailing slash trimmed, /models appended to the custom endpoint
    assert reqs.gets[0][0] == "https://gw.example/openai/v1/models"
    assert reqs.posts == []


def test_verify_openai_empty_model_list_is_valid(monkeypatch):
    """An empty list is a legitimate list result for the configured surface — it proves
    reachability/credentials, NOT generation permission (no generation claim is made)."""
    reqs = _Requests()
    _stub_httpx(monkeypatch, reqs, get_resp=lambda: _make_response(200, {"data": []}))
    res = verify_provider_key("openai", api_key="sk-x")
    assert res["ok"] is True
    assert reqs.posts == []


@pytest.mark.parametrize(
    "status,needle",
    [
        (400, "HTTP 400"),
        (401, "Invalid API key"),
        (403, "Invalid API key"),
        (404, "HTTP 404"),
        (429, "HTTP 429"),
        (500, "HTTP 500"),
        (502, "HTTP 502"),
        (302, "HTTP 302"),
    ],
)
def test_verify_list_status_fails(monkeypatch, status, needle):
    reqs = _Requests()
    _stub_httpx(monkeypatch, reqs, get_resp=lambda: _make_response(status, {"data": []}))
    res = verify_provider_key("openai", api_key="sk-bad")
    assert res["ok"] is False
    assert needle in res["error"]
    assert reqs.posts == []


def test_verify_anthropic_headers(monkeypatch):
    reqs = _Requests()
    _stub_httpx(
        monkeypatch,
        reqs,
        get_resp=lambda: _make_response(200, {"data": [{"id": "claude-fable-5"}]}),
    )
    verify_provider_key("anthropic", api_key="sk-ant-x")
    assert reqs.gets[0][0] == "https://api.anthropic.com/v1/models"
    assert reqs.gets[0][1]["headers"]["x-api-key"] == "sk-ant-x"
    assert "anthropic-version" in reqs.gets[0][1]["headers"]
    assert reqs.posts == []


def test_verify_gemini_key_param(monkeypatch):
    reqs = _Requests()
    _stub_httpx(
        monkeypatch,
        reqs,
        get_resp=lambda: _make_response(200, {"models": [{"name": "gemini-3.6-flash"}]}),
    )
    verify_provider_key("gemini", api_key="AIza-x")
    assert reqs.gets[0][1]["params"]["key"] == "AIza-x"
    assert reqs.posts == []


def test_verify_ollama_uses_native_tags_no_key(monkeypatch):
    reqs = _Requests()
    _stub_httpx(
        monkeypatch,
        reqs,
        get_resp=lambda: _make_response(200, {"models": [{"name": "llama3"}]}),
    )
    verify_provider_key("ollama", base_url="http://localhost:11434")
    # resolve_base probes /api/version first (existing tool behaviour), then verify hits
    # the native /api/tags. None of these is a generation POST.
    assert any("/api/tags" in u for u, _ in reqs.gets)
    assert all("headers" not in kw for _, kw in reqs.gets)  # keyless
    assert reqs.posts == []


def test_verify_ollama_falls_back_to_ipv4_when_localhost_shadowed(monkeypatch):
    reqs = _Requests()
    get_calls: list[str] = []

    def fake_get(url, **kw):
        if "localhost" in url:
            raise TimeoutError("::1 shadowed")
        get_calls.append(url)
        return _make_response(200, {"models": [{"name": "llama3"}]})

    monkeypatch.setattr("httpx.get", fake_get)
    monkeypatch.setattr("httpx.post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no POST")))
    res = verify_provider_key("ollama", base_url="http://localhost:11434")
    assert res["ok"] is True
    assert get_calls[-1] == "http://127.0.0.1:11434/api/tags"


def test_verify_network_error_is_clean(monkeypatch):
    reqs = _Requests()
    _stub_httpx(
        monkeypatch,
        reqs,
        get_resp=lambda: (_ for _ in ()).throw(ConnectionError("boom")),
    )
    res = verify_provider_key("openai", api_key="sk-x")
    assert res["ok"] is False
    assert "Couldn't reach" in res["error"]
    assert reqs.posts == []


# -- R2: structured success bodies only ------------------------------------------------
@pytest.mark.parametrize(
    "body",
    [
        {"error": {"message": "boom"}},  # 2xx error shape
        {},  # 2xx empty object
        {"data": "not-a-list"},
        {"models": {"name": "x"}},
        None,
    ],
)
def test_verify_2xx_with_invalid_body_fails(monkeypatch, body):
    reqs = _Requests()
    _stub_httpx(monkeypatch, reqs, get_resp=lambda: _make_response(200, body))
    res = verify_provider_key("openai", api_key="sk-x")
    assert res["ok"] is False
    assert reqs.posts == []


def test_verify_2xx_non_json_fails(monkeypatch):
    reqs = _Requests()
    _stub_httpx(monkeypatch, reqs, get_resp=lambda: _make_response(200, None, json_ok=False))
    res = verify_provider_key("openai", api_key="sk-x")
    assert res["ok"] is False
    assert reqs.posts == []


# -- F3: an explicit error must not be masked by an empty model list ------------------------
def test_verify_error_cannot_coexist_with_model_list(monkeypatch):
    """W1-second-review F3: a 2xx body carrying an explicit error must fail even when an
    otherwise-valid model list is present — an empty list must never hide an error."""
    for body in [
        {"error": {"message": "synthetic error"}, "data": []},
        {"error": "synthetic operation failed", "data": []},
    ]:
        reqs = _Requests()
        _stub_httpx(monkeypatch, reqs, get_resp=lambda body=body: _make_response(200, body))
        res = verify_provider_key("openai", api_key="sk-x")
        assert res["ok"] is False, f"explicit error masked by empty list: {body}"
        assert reqs.posts == []


def test_verify_null_error_with_empty_list_is_valid(monkeypatch):
    """error: null is not a contradiction; an empty list still proves reachability/credentials."""
    reqs = _Requests()
    _stub_httpx(monkeypatch, reqs, get_resp=lambda: _make_response(200, {"error": None, "data": []}))
    res = verify_provider_key("openai", api_key="sk-x")
    assert res["ok"] is True
    assert reqs.posts == []


# -- R1: verify never generates, and manager preserves explicit model without using it -----
def test_verify_never_issues_generation_for_any_status(monkeypatch):
    """The configuration check never POSTs a generation, across success and failure statuses."""
    for status, body in [
        (200, {"data": [{"id": "m"}]}),
        (200, {"data": []}),
        (401, None),
        (500, None),
    ]:
        reqs = _Requests()
        _stub_httpx(
            monkeypatch,
            reqs,
            get_resp=lambda status=status, body=body: _make_response(status, body),
        )
        verify_provider_key("openai", api_key="sk-x")
        assert reqs.posts == [], f"generation POST issued for status {status}"
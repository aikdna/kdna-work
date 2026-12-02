"""B1c — ollama_setup tests: recommendation evidence constants, detection,
digest-pinned pulls and the measured parameter profile.

A fake Ollama server (stdlib http.server on a random port) plays the native
API: /api/version, /api/tags, and /api/pull as an NDJSON progress stream, so
the pull state machine is exercised end-to-end without a real Ollama.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from coworker.tools import ollama_setup as setup

PINNED_QWEN = (
    "sha256:81fb60c7daa80fc1123380b98970b320ae233409f0f71a72ed7b9b0d62f40490"
)
PINNED_LLAMA = (
    "sha256:dde5aa3fc5ffc17176b5e8bdc82f587b24b2678c6c66101bf7da77af9f7ccdff"
)


# --------------------------------------------------------------------------- #
# evidence constants — the recommendation is a measurement, not a guess
# --------------------------------------------------------------------------- #

def test_recommended_list_is_the_b1_verdict():
    names = [m["name"] for m in setup.RECOMMENDED_MODELS]
    assert names == ["qwen3.5:4b", "llama3.2:3b"]  # default first, low-bandwidth second
    assert setup.RECOMMENDED_MODELS[0]["role"] == "default"
    assert setup.RECOMMENDED_MODELS[1]["role"] == "low-bandwidth"


def test_digests_are_pinned_committed_coordinates():
    """Self-contained: the pinned digests are COMMITTED constants — the
    manifest_digest on each RECOMMENDED_MODELS entry + the PINNED_* literals
    here. The B1 sweep's bench/results/*.json are human-readable evidence
    DISPLAY, never a test dependency (they are gitignored runtime artifacts —
    a clean environment would fail if the test read them)."""
    import re

    digests = {m["name"]: m["manifest_digest"] for m in setup.RECOMMENDED_MODELS}
    assert digests["qwen3.5:4b"] == PINNED_QWEN
    assert digests["llama3.2:3b"] == PINNED_LLAMA
    for m in setup.RECOMMENDED_MODELS:
        # digest format is the pull-verification contract: sha256:<64 hex>
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", m["manifest_digest"]), m
        # the measured verdict is committed prose, not a runtime read
        assert m.get("verdict"), m
        # evidence is provenance metadata only — relative paths under
        # bench/results, existence NOT asserted (干净环境可过)
        for ev in m.get("evidence", []):
            assert ev.startswith("bench/results/"), ev


def test_param_profile_is_the_measured_one():
    assert setup.PARAM_PROFILE == {"think": False, "temperature": 0.2, "num_predict": 300}


def test_small_tier_membership():
    assert setup.is_small_tier("qwen3.5:4b")
    assert setup.is_small_tier("ollama:qwen3.5:4b")
    assert setup.is_small_tier("ollama:llama3.2:3b")
    assert not setup.is_small_tier("ollama:qwen3-coder:30b")
    assert not setup.is_small_tier("gpt-5.5")


def test_normalize_base_url_strips_v1():
    assert setup.normalize_base_url(None) == setup.DEFAULT_OLLAMA_URL
    assert setup.normalize_base_url("http://h:1/v1/") == "http://h:1"
    assert setup.normalize_base_url("http://h:1") == "http://h:1"


def test_candidate_urls_add_ipv4_fallback_for_localhost():
    assert setup._candidate_urls("http://localhost:11434") == [
        "http://localhost:11434",
        "http://127.0.0.1:11434",
    ]
    # non-localhost hosts get no rewrite
    assert setup._candidate_urls("http://box:11434") == ["http://box:11434"]


def test_resolve_base_falls_back_when_localhost_shadowed(monkeypatch):
    # The real-world failure mode measured on the dev machine: localhost resolves
    # to ::1 first and times out against an IPv4-only Ollama; 127.0.0.1 answers.
    class _Resp:
        status_code = 200

    def fake_get(url, **kw):
        if "localhost" in url:
            raise TimeoutError("timed out")
        return _Resp()

    import httpx

    monkeypatch.setattr(httpx, "get", fake_get)
    assert setup.resolve_base("http://localhost:11434") == "http://127.0.0.1:11434"
    assert setup.server_alive("http://localhost:11434") is True


def test_resolve_base_returns_original_when_nothing_answers(monkeypatch):
    import httpx

    def fake_get(url, **kw):
        raise ConnectionError("refused")

    monkeypatch.setattr(httpx, "get", fake_get)
    assert setup.resolve_base("http://localhost:9") == "http://localhost:9"
    assert setup.server_alive("http://localhost:9") is False


# --------------------------------------------------------------------------- #
# digest read from the manifest store (same coordinate the sweep recorded)
# --------------------------------------------------------------------------- #

def _write_manifest(home: Path, model: str, digest: str) -> None:
    name, tag = model.split(":")
    p = home / ".ollama/models/manifests/registry.ollama.ai/library" / name / tag
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(
            {
                "layers": [
                    {"mediaType": "application/vnd.ollama.image.license", "digest": "sha256:other"},
                    {"mediaType": "application/vnd.ollama.image.model", "digest": digest, "size": 123},
                ]
            }
        ),
        encoding="utf-8",
    )


def test_installed_model_digest_reads_model_layer(tmp_path):
    _write_manifest(tmp_path, "qwen3.5:4b", PINNED_QWEN)
    assert setup.installed_model_digest("qwen3.5:4b", home=tmp_path) == PINNED_QWEN
    assert setup.installed_model_digest("missing:1b", home=tmp_path) is None


# --------------------------------------------------------------------------- #
# fake Ollama server
# --------------------------------------------------------------------------- #

class _FakeOllama(BaseHTTPRequestHandler):
    installed = ["llama3.2:3b"]
    pull_events: list[dict] = []

    def log_message(self, *a):  # silence
        pass

    def _json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/version":
            return self._json({"version": "0.9.9-fake"})
        if self.path == "/api/tags":
            return self._json(
                {"models": [{"name": n, "size": 1000} for n in self.installed]}
            )
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        if self.path == "/api/pull":
            length = int(self.headers.get("Content-Length", 0))
            req = json.loads(self.rfile.read(length) or b"{}")
            model = req.get("model", "")
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            for ev in self.pull_events:
                self.wfile.write((json.dumps(ev) + "\n").encode())
                self.wfile.flush()
            if model not in self.installed:
                self.installed.append(model)
            return
        return self._json({"error": "not found"}, 404)


@pytest.fixture()
def fake_ollama(tmp_path, monkeypatch):
    # Reset the handler's shared class state so tests never see each other's models.
    _FakeOllama.installed = ["llama3.2:3b"]
    _FakeOllama.pull_events = []
    # Deterministic manifest store: an empty fake HOME, never the developer's real
    # ~/.ollama (a dev machine that already pulled a pinned model would flip
    # digest_match to True and change the assertions' meaning).
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    server = HTTPServer(("127.0.0.1", 0), _FakeOllama)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_detect_against_fake_server(fake_ollama):
    snap = setup.detect(fake_ollama)
    assert snap["server_alive"] is True
    assert snap["server_version"] == "0.9.9-fake"
    names = [m["name"] for m in snap["models"]]
    assert "llama3.2:3b" in names
    rec_row = next(m for m in snap["models"] if m["recommended"])
    assert rec_row["name"] == "llama3.2:3b"
    # empty fake HOME -> no manifest store -> digest unknown -> match is False
    assert rec_row.get("digest") is None
    assert rec_row["digest_match"] is False


def test_detect_dead_server():
    snap = setup.detect("http://127.0.0.1:1")  # nothing listens there
    assert snap["server_alive"] is False
    assert snap["models"] == []
    assert snap["install"]["url"].startswith("https://ollama.com/download")


def test_pull_manager_happy_path_and_digest_verify(fake_ollama, tmp_path, monkeypatch):
    _FakeOllama.pull_events = [
        {"status": "pulling manifest"},
        {"status": "downloading", "completed": 50, "total": 100},
        {"status": "success"},
    ]
    # point the manifest-store read at a fake HOME carrying the pinned digest
    _write_manifest(tmp_path, "qwen3.5:4b", PINNED_QWEN)
    monkeypatch.setenv("HOME", str(tmp_path))

    pm = setup.PullManager(fake_ollama)
    res = pm.start("qwen3.5:4b")
    assert res["ok"] and res["started"]
    for _ in range(100):
        st = pm.status("qwen3.5:4b")
        if st["state"] in ("done", "error"):
            break
        time.sleep(0.05)
    assert st["state"] == "done", st
    assert st["digest"] == PINNED_QWEN
    assert st["digest_match"] is True


def test_pull_manager_digest_mismatch_flagged(fake_ollama, tmp_path, monkeypatch):
    _FakeOllama.pull_events = [{"status": "success"}]
    _write_manifest(tmp_path, "qwen3.5:4b", "sha256:deadbeef")
    monkeypatch.setenv("HOME", str(tmp_path))

    pm = setup.PullManager(fake_ollama)
    pm.start("qwen3.5:4b")
    for _ in range(100):
        st = pm.status("qwen3.5:4b")
        if st["state"] in ("done", "error"):
            break
        time.sleep(0.05)
    assert st["state"] == "done"
    assert st["digest_match"] is False  # upstream re-tag: surface, don't block


def test_pull_manager_rejects_off_list_models(fake_ollama):
    pm = setup.PullManager(fake_ollama)
    res = pm.start("gpt-5.5")
    assert not res["ok"]
    assert "recommended list" in res["error"]


def test_pull_manager_error_path(fake_ollama):
    _FakeOllama.pull_events = [{"error": "pull model manifest: file does not exist"}]
    pm = setup.PullManager(fake_ollama)
    pm.start("llama3.2:3b")
    for _ in range(100):
        st = pm.status("llama3.2:3b")
        if st["state"] in ("done", "error"):
            break
        time.sleep(0.05)
    assert st["state"] == "error"
    assert "file does not exist" in st["error"]

"""Phase 1A — KDNA Work Ollama / AIKDNA-Forge-9B fusion, hardware-tiered num_ctx,
_ThinkStreamFilter, /v2/ namespace & verified GGUF create, private dual-model lock,
and quality-contract.json 1.1.0 mirror parity tests.
"""

from __future__ import annotations

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coworker import compaction
from coworker import config as cfg_mod
from coworker import kdna_injection as injection
from coworker import kdna_quality_contract as qc
from coworker.providers.base import AssistantTurn, StreamChunk
from coworker.providers import matrix
from coworker.providers.ollama_provider import (
    OllamaProvider,
    _ThinkStreamFilter,
    _strip_think,
    _tool_calls_from,
    ollama_output_limit,
)
from coworker.providers.router import ProviderRouter
from coworker.server.creation_studio_routes import register_creation_studio_routes
from coworker.tools import local_tier as lt
from coworker.tools import ollama_setup as setup

GIB = lt.GIB


def _hw(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "os": "darwin",
        "arch": "arm64",
        "cpu": "Apple M1",
        "mem_total_bytes": 16 * GIB,
        "mem_available_bytes": 8 * GIB,
        "gpu": {"kind": "apple_unified", "name": "Apple M1", "vram_total_bytes": None},
        "disk_free_bytes": 40 * GIB,
        "disk_path": "/tmp",
        "readings": {},
    }
    base.update(over)
    return base


# --------------------------------------------------------------------------- #
# 1. _ThinkStreamFilter state machine & streaming tool-call hardening
# --------------------------------------------------------------------------- #

def test_think_filter_single_char_streaming_suppresses_and_routes() -> None:
    sample = "<think>secret reasoning chain</think>\n\nHello world"

    f_drop = _ThinkStreamFilter(emit_reasoning=False)
    vis, rsn = [], []
    for ch in sample:
        v, r = f_drop.feed(ch)
        vis.append(v)
        rsn.append(r)
    v_tail, r_tail = f_drop.flush()
    vis.append(v_tail)
    rsn.append(r_tail)
    assert "".join(vis) == "Hello world"
    assert "".join(rsn) == ""

    f_keep = _ThinkStreamFilter(emit_reasoning=True)
    vis2, rsn2 = [], []
    for ch in sample:
        v, r = f_keep.feed(ch)
        vis2.append(v)
        rsn2.append(r)
    v_tail2, r_tail2 = f_keep.flush()
    vis2.append(v_tail2)
    rsn2.append(r_tail2)
    assert "".join(vis2) == "Hello world"
    assert "".join(rsn2) == "secret reasoning chain"


def test_think_filter_split_tags_nested_unclosed_and_orphan_cases() -> None:
    # Split open & close tags across chunks
    f = _ThinkStreamFilter(emit_reasoning=False)
    out = []
    for chunk in ["<th", "ink>abc", "</thi", "nk>ok"]:
        v, _ = f.feed(chunk)
        out.append(v)
    out.append(f.flush()[0])
    assert "".join(out) == "ok"

    # Nested <think> blocks must not exit on inner </think>
    assert _strip_think("<think>a<think>b</think>c</think>final") == "final"

    # Unclosed <think> at EOF must never leak into visible text
    f_unclosed = _ThinkStreamFilter(emit_reasoning=True)
    v1, r1 = f_unclosed.feed("<think>running out of tokens before closing...")
    v2, r2 = f_unclosed.flush()
    assert (v1 + v2) == ""
    assert "running out of tokens" in (r1 + r2)

    # Multi-block <think>
    assert _strip_think("<think>one</think>Hi <think>two</think>there") == "Hi there"

    # Template-prefilled `<think>` mode handles multi-chunk, split closing tags, and 1-char streams
    for chunks_in in (
        ["prefilled ", "thought\n</think>\n", "Answer"],
        ["prefilled </thi", "nk>\nAnswer"],
        list("prefilled thought\n</think>\nAnswer"),
    ):
        f_pre = _ThinkStreamFilter(emit_reasoning=False, prefilled_think=True)
        out_pre = [f_pre.feed(c)[0] for c in chunks_in]
        out_pre.append(f_pre.flush()[0])
        assert "".join(out_pre) == "Answer"

    # Leading whitespace-only orphan `</think>` (including split whitespace chunks & 1-char streams)
    for ws_chunks, expected in [
        (["\n</thi", "nk>\nAnswer"], "Answer"),
        (["  \n", "</think>\nHi"], "Hi"),
        (list("  \n</think>\nAnswer"), "Answer"),
        (["\n", "</thi", "nk>\nDone"], "Done"),
        (["  ", "Hello </think> world"], "  Hello </think> world"),
    ]:
        f_lead = _ThinkStreamFilter(emit_reasoning=False)
        out_lead = [f_lead.feed(c)[0] for c in ws_chunks]
        out_lead.append(f_lead.flush()[0])
        assert "".join(out_lead) == expected

    # Non-streaming `_strip_think` and single-chunk `feed` NEVER corrupt normal prose mentioning `</think>`
    prose = "A" * 100 + " Use </think> as a stop tag."
    assert _strip_think(prose) == prose
    f_lit = _ThinkStreamFilter(emit_reasoning=False)
    assert (f_lit.feed("Use </think> as a stop tag.")[0] + f_lit.flush()[0]) == "Use </think> as a stop tag."


def test_tool_calls_cross_chunk_start_index_prevents_id_collision() -> None:
    c1 = _tool_calls_from(
        {"tool_calls": [{"function": {"name": "kdna_lint", "arguments": {"path": "a.kdna"}}}]},
        start_index=0,
    )
    c2 = _tool_calls_from(
        {"tool_calls": [{"function": {"name": "kdna_lint", "arguments": {"path": "b.kdna"}}}]},
        start_index=len(c1),
    )
    assert c1[0].id == "call_0_kdna_lint"
    assert c2[0].id == "call_1_kdna_lint"
    assert c1[0].id != c2[0].id


class _FakePhase1AOllama(BaseHTTPRequestHandler):
    last_payload: dict[str, Any] = {}
    stream_events: list[dict[str, Any]] = []
    complete_response: dict[str, Any] = {"message": {"content": "OK"}, "done": True}
    create_payloads: list[dict[str, Any]] = []
    uploaded_blobs: dict[str, bytes] = {}

    def log_message(self, *a: Any) -> None:
        pass

    def _send_json(self, obj: dict[str, Any], status: int = 200) -> None:
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_HEAD(self) -> None:
        if self.path.startswith("/api/blobs/"):
            digest = self.path[len("/api/blobs/") :]
            status = 200 if digest in _FakePhase1AOllama.uploaded_blobs else 404
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(404)
        self.end_headers()

    def do_GET(self) -> None:
        if self.path == "/api/version":
            return self._send_json({"version": "0.10.0-fake"})
        return self._send_json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        if self.path.startswith("/api/blobs/"):
            digest = self.path[len("/api/blobs/") :]
            body = self.rfile.read(length)
            actual = "sha256:" + hashlib.sha256(body).hexdigest()
            if actual != digest:
                return self._send_json({"error": "digest mismatch"}, 400)
            _FakePhase1AOllama.uploaded_blobs[digest] = body
            self.send_response(201)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        req = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/api/create":
            # Enforce real Ollama >= 0.5.5 contract: referenced blobs must exist in /api/blobs first.
            for fname, digest in (req.get("files") or {}).items():
                if digest not in _FakePhase1AOllama.uploaded_blobs:
                    return self._send_json({"error": f"file does not exist: {fname} ({digest})"}, 400)
            _FakePhase1AOllama.create_payloads.append(req)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            for ev in ({"status": "reading model metadata"}, {"status": "success"}):
                self.wfile.write((json.dumps(ev) + "\n").encode("utf-8"))
                self.wfile.flush()
            return
        if self.path == "/api/chat":
            _FakePhase1AOllama.last_payload = req
            if req.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                for ev in _FakePhase1AOllama.stream_events:
                    self.wfile.write((json.dumps(ev) + "\n").encode("utf-8"))
                    self.wfile.flush()
                return
            return self._send_json(_FakePhase1AOllama.complete_response)
        return self._send_json({"error": "not found"}, 404)


@pytest.fixture()
def fake_ollama_p1a() -> str:
    _FakePhase1AOllama.last_payload = {}
    _FakePhase1AOllama.create_payloads = []
    _FakePhase1AOllama.uploaded_blobs = {}
    _FakePhase1AOllama.complete_response = {"message": {"content": "OK"}, "done": True}
    _FakePhase1AOllama.stream_events = [
        {"message": {"content": "OK"}, "done": True, "done_reason": "stop"}
    ]
    srv = HTTPServer(("127.0.0.1", 0), _FakePhase1AOllama)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_stream_strips_cross_chunk_think_and_routes_native_thinking_and_dedups_tools(
    fake_ollama_p1a: str,
) -> None:
    _FakePhase1AOllama.stream_events = [
        {"message": {"thinking": "native hidden chain", "content": "<th"}, "done": False},
        {"message": {"content": "ink>hidden body</thi"}, "done": False},
        {
            "message": {
                "content": "nk>\nVisible ",
                "tool_calls": [{"function": {"name": "kdna_lint", "arguments": {"path": "a"}}}],
            },
            "done": False,
        },
        {
            "message": {
                "content": "answer.",
                "tool_calls": [{"function": {"name": "kdna_lint", "arguments": {"path": "b"}}}],
            },
            "done": True,
            "done_reason": "stop",
        },
    ]
    provider = OllamaProvider(base_url=fake_ollama_p1a)
    chunks = list(
        provider.stream(
            model="aikdna-forge:9b",
            messages=[{"role": "user", "content": "hi"}],
        )
    )
    text_deltas = "".join(c.text_delta for c in chunks if c.text_delta)
    reasoning_deltas = "".join(c.reasoning_delta for c in chunks if c.reasoning_delta)
    final_turn = next(c.turn for c in chunks if c.turn is not None)
    assert text_deltas == "Visible answer."
    assert reasoning_deltas == ""  # think=False for aikdna-forge:9b suppresses reasoning deltas
    assert final_turn.text == "Visible answer."
    assert [tc.id for tc in final_turn.tool_calls] == ["call_0_kdna_lint", "call_1_kdna_lint"]

    # When caller explicitly opts into think=True, both native thinking & <think> stream to reasoning_delta
    chunks_think = list(
        provider.stream(
            model="aikdna-forge:9b",
            messages=[{"role": "user", "content": "hi"}],
            think=True,
        )
    )
    assert "native hidden chain" in "".join(c.reasoning_delta for c in chunks_think if c.reasoning_delta)
    assert "hidden body" in "".join(c.reasoning_delta for c in chunks_think if c.reasoning_delta)
    assert "".join(c.text_delta for c in chunks_think if c.text_delta) == "Visible answer."


def test_complete_raises_on_http_200_error_body(fake_ollama_p1a: str) -> None:
    _FakePhase1AOllama.complete_response = {"error": "model 'missing' not found"}
    provider = OllamaProvider(base_url=fake_ollama_p1a)
    with pytest.raises(RuntimeError, match="not found"):
        provider.complete(model="aikdna-forge:9b", messages=[{"role": "user", "content": "hi"}])


# --------------------------------------------------------------------------- #
# 2. Hardware-tiered num_ctx, model_param_profile & Modelfile guard
# --------------------------------------------------------------------------- #

def test_hardware_tiered_num_ctx_and_forge_9b_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    matrix._reset_hardware_cache_for_tests()
    assert lt.ollama_context_ceiling(_hw(mem_total_bytes=12 * GIB))["max_num_ctx"] == 12_288
    assert lt.ollama_context_ceiling(_hw(mem_total_bytes=16 * GIB))["max_num_ctx"] == 16_384
    assert lt.ollama_context_ceiling(_hw(mem_total_bytes=24 * GIB))["max_num_ctx"] == 24_576
    assert lt.ollama_context_ceiling(_hw(mem_total_bytes=32 * GIB))["max_num_ctx"] == 32_768
    assert lt.ollama_context_ceiling(_hw(mem_total_bytes=None))["max_num_ctx"] == 12_288
    assert (
        lt.ollama_context_ceiling(
            _hw(gpu={"kind": "discrete", "name": "RTX 4090", "vram_total_bytes": 24 * GIB})
        )["max_num_ctx"]
        == 32_768
    )

    # 12 GiB host blocks installing aikdna-forge:9b
    verdict_12g = lt.check_install("aikdna-forge:9b", _hw(mem_total_bytes=12 * GIB))
    assert verdict_12g["ok"] is False
    assert verdict_12g["code"] == "memory_below_floor"

    # Forge placeholder is never recommended on general path even on 128 GiB host
    rec_128g = lt.recommend(_hw(mem_total_bytes=128 * GIB, disk_free_bytes=200 * GIB))
    assert rec_128g["model"] == "qwen3.5:4b"
    summary = lt.summary_for_ui(_hw(mem_total_bytes=16 * GIB))
    assert any(r["model"] == "aikdna-forge:9b" and r["measured"] is False for r in summary["forge_tier"])

    # 7 GiB constrained hosts keep the baseline 12,288 Ollama context budget floor
    assert matrix.context_budget_for("ollama:qwen3:0.6b", hardware=_hw(mem_total_bytes=7 * GIB)) == 12_288
    assert matrix.context_budget_for("ollama:aikdna-forge:9b", hardware=_hw(mem_total_bytes=7 * GIB)) == 12_288

    # 16 GiB Apple Silicon unlocks 16,384 for aikdna-forge:9b (both context_budget_for & GUI fill meter)
    monkeypatch.setattr(lt, "probe_hardware", lambda: _hw(mem_total_bytes=16 * GIB))
    matrix._reset_hardware_cache_for_tests()
    assert matrix.context_budget_for("ollama:aikdna-forge:9b") == 16_384
    assert matrix.model_context_windows()["ollama:aikdna-forge:9b"] == 16_384

    provider = OllamaProvider(base_url="http://127.0.0.1:11434")
    # ~13,500 token payload fits cleanly inside 16,384 (13,500 + 2,048 + 256 = 15,804 -> 16,384)
    big_msg = [{"role": "user", "content": "word " * 11_000}]
    payload = provider._payload(
        model="aikdna-forge:9b",
        messages=big_msg,
        tools=None,
        stream=False,
        settings={"context_window": matrix.context_budget_for("ollama:aikdna-forge:9b")},
    )
    assert payload["think"] is False
    assert payload["truncate"] is False and payload["shift"] is False
    assert payload["options"]["temperature"] == 0.2
    assert payload["options"]["num_ctx"] == 16_384
    assert payload["options"]["num_predict"] == 2_048
    # Modelfile anti-loop guard: never override these keys
    for forbidden in ("repeat_last_n", "repeat_penalty", "top_p", "stop"):
        assert forbidden not in payload["options"]

    # 24 GiB host scales GUI fill meter & output reserve to 24,576 / 3,072
    monkeypatch.setattr(lt, "probe_hardware", lambda: _hw(mem_total_bytes=24 * GIB))
    matrix._reset_hardware_cache_for_tests()
    assert matrix.model_context_windows()["ollama:aikdna-forge:9b"] == 24_576
    p24 = provider._payload(
        model="aikdna-forge:9b",
        messages=[{"role": "user", "content": "short"}],
        tools=None,
        stream=False,
        settings={"context_window": 24_576},
    )
    assert p24["options"]["num_predict"] == 3_072

    # 32 GiB host: short prompt stays bucketed (does NOT waste 32K KV cache), reserve=4,096, >32,768 fails closed
    monkeypatch.setattr(lt, "probe_hardware", lambda: _hw(mem_total_bytes=32 * GIB))
    matrix._reset_hardware_cache_for_tests()
    assert matrix.context_budget_for("ollama:aikdna-forge:9b") == 32_768
    assert matrix.model_context_windows()["ollama:aikdna-forge:9b"] == 32_768
    short_payload = provider._payload(
        model="aikdna-forge:9b",
        messages=[{"role": "user", "content": "short prompt"}],
        tools=None,
        stream=False,
        settings={"context_window": 32_768},
    )
    assert short_payload["options"]["num_ctx"] <= 8_192
    assert short_payload["options"]["num_predict"] == 4_096

    huge_msg = [{"role": "user", "content": "word " * 35_000}]
    with pytest.raises(compaction.SummaryFailure) as exc_info:
        provider._payload(
            model="aikdna-forge:9b",
            messages=huge_msg,
            tools=None,
            stream=False,
            settings={"context_window": 32_768},
        )
    assert exc_info.value.code == "outbound_context_limit"
    matrix._reset_hardware_cache_for_tests()


def test_forge_9b_uses_full_kdna_rendering_while_small_tier_stays_compact() -> None:
    assert injection.rendering_for_model("ollama:qwen3.5:4b") == "compact"
    assert injection.rendering_for_model("ollama:llama3.2:3b") == "compact"
    assert injection.rendering_for_model("ollama:aikdna-forge:9b") == "full"
    assert setup.is_small_tier("ollama:aikdna-forge:9b") is False
    prof = setup.model_param_profile("ollama:aikdna-forge:9b")
    assert prof is not None and prof["think"] is False and prof["kdna_rendering"] == "full"


def test_ollama_kdna_create_tool_enforces_4096_num_predict_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lt, "probe_hardware", lambda: _hw(mem_total_bytes=16 * GIB))
    matrix._reset_hardware_cache_for_tests()
    provider = OllamaProvider(base_url="http://127.0.0.1:11434")
    create_tool = [{"type": "function", "function": {"name": "kdna_create", "parameters": {}}}]

    # On 16 GiB hardware, forge default reserve is 2048 without kdna_create,
    # but rises to >= 4096 when kdna_create is in tools so multi-judgment JSON never truncates.
    p_plain = provider._payload(
        model="aikdna-forge:9b",
        messages=[{"role": "user", "content": "hello"}],
        tools=None,
        stream=False,
        settings={"context_window": 16_384},
    )
    assert p_plain["options"]["num_predict"] == 2_048

    p_create = provider._payload(
        model="aikdna-forge:9b",
        messages=[{"role": "user", "content": "create a 10-judgment work"}],
        tools=create_tool,
        stream=False,
        settings={"context_window": 16_384},
    )
    assert p_create["options"]["num_predict"] == 4_096

    # Explicit higher caller setting is preserved above the 4096 floor.
    p_higher = provider._payload(
        model="aikdna-forge:9b",
        messages=[{"role": "user", "content": "create a large work"}],
        tools=create_tool,
        stream=False,
        settings={"context_window": 16_384, "max_tokens": 6_144},
    )
    assert p_higher["options"]["num_predict"] == 6_144

    # Small-tier & unmeasured Ollama models also receive the >= 4096 floor for kdna_create.
    assert ollama_output_limit("qwen3.5:4b", {}, tools=create_tool) == 4_096
    assert ollama_output_limit("custom-local:8b", {"num_predict": 1024}, tools=create_tool) == 4_096
    matrix._reset_hardware_cache_for_tests()


# --------------------------------------------------------------------------- #
# 3. /v2/ namespace resolution & verified_gguf_modelfile install + smoke gate
# --------------------------------------------------------------------------- #

def test_registry_repo_and_tag_resolves_namespaces_without_v2_library_404(tmp_path: Path) -> None:
    assert setup.registry_repo_and_tag("aikdna/aikdna-forge:9b") == (
        "registry.ollama.ai",
        "aikdna/aikdna-forge",
        "9b",
    )
    assert setup.registry_repo_and_tag("ollama:aikdna/aikdna-forge:9b") == (
        "registry.ollama.ai",
        "aikdna/aikdna-forge",
        "9b",
    )
    assert setup.registry_repo_and_tag("qwen3.5:4b") == (
        "registry.ollama.ai",
        "library/qwen3.5",
        "4b",
    )
    assert setup.registry_repo_and_tag("hf.co/aikdna/AIKDNA-Forge-9B-GGUF:Q5_K_M") == (
        "hf.co",
        "aikdna/AIKDNA-Forge-9B-GGUF",
        "Q5_K_M",
    )
    assert "/v2/aikdna/aikdna-forge/manifests/9b" in setup._registry_manifest_url(
        "aikdna/aikdna-forge:9b"
    )
    assert "/v2/library/aikdna" not in setup._registry_manifest_url("aikdna/aikdna-forge:9b")

    # Manifest store lookup for namespaced model
    mp = tmp_path / ".ollama/models/manifests/registry.ollama.ai/aikdna/aikdna-forge/9b"
    mp.parent.mkdir(parents=True, exist_ok=True)
    digest = "sha256:" + "a" * 64
    mp.write_text(
        json.dumps({"layers": [{"mediaType": setup.MODEL_MEDIA_TYPE, "digest": digest}]}),
        encoding="utf-8",
    )
    assert setup.installed_model_digest("aikdna/aikdna-forge:9b", home=tmp_path) == digest


def test_create_verified_local_model_gates_and_happy_path(
    fake_ollama_p1a: str, tmp_path: Path
) -> None:
    gguf = tmp_path / "AIKDNA-Forge-9B-Q5_K_M.gguf"
    gguf.write_bytes(b"GGUF-FAKE-WEIGHTS-FOR-UNIT-TEST")
    good_sha = "sha256:" + hashlib.sha256(gguf.read_bytes()).hexdigest()

    good_mf = tmp_path / "Modelfile.good"
    good_mf.write_text(
        'FROM ./AIKDNA-Forge-9B-Q5_K_M.gguf\n'
        'PARAMETER repeat_last_n 1536\n'
        'PARAMETER num_ctx 16384\n'
        'PARAMETER stop "<|im_end|>"\n'
        'LICENSE """Apache-2.0\nAIKDNA-Forge-9B"""\n'
        'TEMPLATE """{{ .Prompt }}"""\n'
        'SYSTEM """Local forging agent."""\n',
        encoding="utf-8",
    )

    # Negative 1: GGUF SHA-256 mismatch
    r_bad_sha = setup.create_verified_local_model(
        name="aikdna-forge:9b",
        gguf_path=gguf,
        expected_gguf_sha256="sha256:" + "0" * 64,
        modelfile_template=good_mf,
        base_url=fake_ollama_p1a,
    )
    assert r_bad_sha["ok"] is False and r_bad_sha["code"] == "KDNA_OLLAMA_GGUF_DIGEST_MISMATCH"

    # Negative 1b: Missing Modelfile returns structured error (never uncaught FileNotFoundError)
    r_no_mf = setup.create_verified_local_model(
        name="aikdna-forge:9b",
        gguf_path=gguf,
        expected_gguf_sha256=good_sha,
        modelfile_template=tmp_path / "does-not-exist.modelfile",
        base_url=fake_ollama_p1a,
    )
    assert r_no_mf["ok"] is False and r_no_mf["code"] == "KDNA_OLLAMA_MODELFILE_NOT_FOUND"

    # Negative 2: Non-Apache-2.0 license
    bad_lic = tmp_path / "Modelfile.badlic"
    bad_lic.write_text(
        'LICENSE """Proprietary-No-Reuse"""\nTEMPLATE """{{ .Prompt }}"""\n',
        encoding="utf-8",
    )
    r_bad_lic = setup.create_verified_local_model(
        name="aikdna-forge:9b",
        gguf_path=gguf,
        expected_gguf_sha256=good_sha,
        modelfile_template=bad_lic,
        base_url=fake_ollama_p1a,
    )
    assert r_bad_lic["ok"] is False and r_bad_lic["code"] == "KDNA_OLLAMA_LICENSE_UNVERIFIED"

    # Negative 3: Missing TEMPLATE block
    no_tpl = tmp_path / "Modelfile.notpl"
    no_tpl.write_text('LICENSE """Apache-2.0"""\n', encoding="utf-8")
    r_no_tpl = setup.create_verified_local_model(
        name="aikdna-forge:9b",
        gguf_path=gguf,
        expected_gguf_sha256=good_sha,
        modelfile_template=no_tpl,
        base_url=fake_ollama_p1a,
    )
    assert r_no_tpl["ok"] is False and r_no_tpl["code"] == "KDNA_OLLAMA_TEMPLATE_MISSING"

    # Negative 4: Post-install smoke fails closed on raw <think> leak
    _FakePhase1AOllama.stream_events = [
        {"message": {"content": "<think>leaked</think>OK"}, "done": True}
    ]
    r_bad_smoke = setup.create_verified_local_model(
        name="aikdna-forge:9b",
        gguf_path=gguf,
        expected_gguf_sha256=good_sha,
        modelfile_template=good_mf,
        base_url=fake_ollama_p1a,
    )
    assert r_bad_smoke["ok"] is False and r_bad_smoke["code"] == "KDNA_OLLAMA_SMOKE_FAILED"

    # Positive: clean GGUF uploaded to /api/blobs + Apache-2.0 + TEMPLATE + clean 2-turn smoke
    _FakePhase1AOllama.uploaded_blobs.clear()
    _FakePhase1AOllama.stream_events = [{"message": {"content": "OK"}, "done": True}]
    r_ok = setup.create_verified_local_model(
        name="aikdna-forge:9b",
        gguf_path=gguf,
        expected_gguf_sha256=good_sha,
        modelfile_template=good_mf,
        base_url=fake_ollama_p1a,
    )
    assert r_ok["ok"] is True and r_ok["code"] == "created"
    assert r_ok["blob_uploaded"] is True
    assert good_sha in _FakePhase1AOllama.uploaded_blobs
    assert len(r_ok["smoke"]["turns"]) == 2


# --------------------------------------------------------------------------- #
# 4. Private dual-model isolation ([forge] config + Creation Studio routes)
# --------------------------------------------------------------------------- #

def test_forge_config_is_global_only_and_workspace_cannot_weaken_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_dir = tmp_path / "state"
    ws = tmp_path / "repo"
    (ws / ".coworker").mkdir(parents=True)
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state_dir))

    saved = cfg_mod.save_forge_settings(forge_model="ollama:aikdna-forge:9b", forge_privacy_lock=True)
    assert saved == cfg_mod.ForgeConfig(forge_model="ollama:aikdna-forge:9b", forge_privacy_lock=True)

    # Hostile workspace config attempts to disable lock and hijack forge_model to cloud
    (ws / ".coworker" / "config.toml").write_text(
        'forge_privacy_lock = false\nforge_model = "anthropic:claude-sonnet-4-6"\n'
        '[forge]\nforge_privacy_lock = false\nforge_model = "anthropic:claude-sonnet-4-6"\n',
        encoding="utf-8",
    )
    loaded = cfg_mod.load_config(workspace=ws)
    assert loaded.forge_privacy_lock is True
    assert loaded.forge_model == "ollama:aikdna-forge:9b"


def test_private_forging_blocks_cloud_egress_and_forbids_cloud_fallback(tmp_path: Path) -> None:
    cloud_calls: list[dict[str, Any]] = []

    class _FakeManager:
        def __init__(self, forge_cfg: cfg_mod.ForgeConfig, router: Any) -> None:
            self.data_dir = tmp_path / "state"
            self.model = "anthropic:claude-sonnet-4-6"
            self.provider = router
            self._forge_cfg = forge_cfg

        def forge_config(self) -> cfg_mod.ForgeConfig:
            return self._forge_cfg

        def provider_complete(self, model: str, messages: Any, tools: Any = None, **kwargs: Any) -> Any:
            return self.provider.complete(model=model, messages=messages, tools=tools, **kwargs)

    # Case A: forge_privacy_lock=True + empty forge_model + cloud session model -> 403, 0 cloud calls
    class _CloudSpy:
        def complete(self, **kw: Any) -> AssistantTurn:
            cloud_calls.append(kw)
            return AssistantTurn(text="SHOULD NOT HAPPEN")

    app_a = FastAPI()
    mgr_a = _FakeManager(cfg_mod.ForgeConfig(forge_model="", forge_privacy_lock=True), _CloudSpy())
    register_creation_studio_routes(app_a, manager=mgr_a, state_dir_override=tmp_path / "studio_a")
    client_a = TestClient(app_a)
    created = client_a.post(
        "/v1/kdna/studio/sessions", json={"starting_path": "interview", "domain": "ops"}
    ).json()
    draft_id = created["session"]["draft_id"]

    resp_403 = client_a.post(
        f"/v1/kdna/studio/sessions/{draft_id}/turn",
        json={"message": "private notes", "private_forging": True},
    )
    assert resp_403.status_code == 403
    assert resp_403.json()["code"] == "KDNA_FORGE_PRIVACY_LOCAL_MODEL_REQUIRED"
    assert cloud_calls == []

    # Case A2: Private voice turn (voice.private=True) WITHOUT top-level private_forging -> blocks 403!
    resp_voice_403 = client_a.post(
        f"/v1/kdna/studio/sessions/{draft_id}/turn",
        json={"voice": {"raw_text": "my private voice transcript", "audio_id": "aud-123.m4a", "private": True}},
    )
    assert resp_voice_403.status_code == 403
    assert resp_voice_403.json()["code"] == "KDNA_FORGE_PRIVACY_LOCAL_MODEL_REQUIRED"
    assert cloud_calls == []

    # Case A3: Real nested `session["source_asset"]` (protected/kdna:me:) WITHOUT explicit flag -> MUST block 403!
    from coworker.kdna_creation_studio import CreationStudioStore

    store_a = CreationStudioStore(tmp_path / "studio_a")
    sess = store_a.get_session(draft_id)
    assert sess is not None
    sess["source_asset"] = {"asset_id": "kdna:me:secret-policy", "protected": True, "mode": "revise"}
    store_a.save_session(sess)
    resp_sa_403 = client_a.post(
        f"/v1/kdna/studio/sessions/{draft_id}/turn",
        json={"message": "revise my protected rule"},
    )
    assert resp_sa_403.status_code == 403
    assert resp_sa_403.json()["code"] == "KDNA_FORGE_PRIVACY_LOCAL_MODEL_REQUIRED"
    assert cloud_calls == []

    # Case A4: Session created with private_forging/privateInput/private_input persists lock!
    for create_flag in ({"private_forging": True}, {"privateInput": True}, {"private_input": True}):
        priv_created = client_a.post(
            "/v1/kdna/studio/sessions",
            json={"starting_path": "interview", "domain": "ops", **create_flag},
        ).json()
        priv_draft_id = priv_created["session"]["draft_id"]
        assert priv_created["session"].get("private_forging") is True
        resp_stage_403 = client_a.post(f"/v1/kdna/studio/sessions/{priv_draft_id}/stage-a/generate", json={})
        assert resp_stage_403.status_code == 403
        assert resp_stage_403.json()["code"] == "KDNA_FORGE_PRIVACY_LOCAL_MODEL_REQUIRED"
    assert cloud_calls == []

    # Case A4b: Multi-turn latching — Turn 1 private voice on local Ollama MUST latch the session so
    # Turn 2 (without explicit private flag) CANNOT leak Turn 1 secret to cloud!
    local_turn_calls: list[tuple[str, Any]] = []

    class _LocalAndCloudRouter:
        def complete(
            self,
            *,
            model: str,
            messages: Any,
            tools: Any = None,
            allow_fallback: bool = True,
            **kw: Any,
        ) -> AssistantTurn:
            if model.startswith("ollama:"):
                local_turn_calls.append((model, allow_fallback))
                return AssistantTurn(text="Local ack.")
            cloud_calls.append({"model": model, "messages": messages, "allow_fallback": allow_fallback})
            return AssistantTurn(text="CLOUD EXFILTRATED")

    app_latch = FastAPI()
    mgr_latch = _FakeManager(
        cfg_mod.ForgeConfig(forge_model="ollama:aikdna-forge:9b", forge_privacy_lock=True),
        _LocalAndCloudRouter(),
    )
    register_creation_studio_routes(app_latch, manager=mgr_latch, state_dir_override=tmp_path / "studio_latch")
    client_latch = TestClient(app_latch)
    latch_id = client_latch.post(
        "/v1/kdna/studio/sessions", json={"starting_path": "interview", "domain": "ops"}
    ).json()["session"]["draft_id"]
    r_t1 = client_latch.post(
        f"/v1/kdna/studio/sessions/{latch_id}/turn",
        json={
            "message": "TOP_SECRET_CONFESSION_XYZ",
            "voice": {"raw_text": "TOP_SECRET_CONFESSION_XYZ", "audio_id": "aud-1.m4a", "private": True},
        },
    )
    assert r_t1.status_code == 200
    assert local_turn_calls and all(m == "ollama:aikdna-forge:9b" and af is False for m, af in local_turn_calls)
    r_t2 = client_latch.post(
        f"/v1/kdna/studio/sessions/{latch_id}/turn",
        json={"message": "summarize what I just told you"},
    )
    assert r_t2.status_code == 200
    assert cloud_calls == [], f"Turn 2 leaked private Turn 1 transcript to cloud: {cloud_calls}"
    assert len(local_turn_calls) >= 2 and all(af is False for _, af in local_turn_calls)

    # Case A5: PRIVACY_NAMESPACES material (`kdna:memory-auto:*`) blocks subsequent /stage-a/generate -> 403!
    sess["source_asset"] = None
    sess["materials"] = [{"id": "mat-1", "asset_id": "kdna:memory-auto:diary", "title": "Auto"}]
    store_a.save_session(sess)
    resp_mat_403 = client_a.post(f"/v1/kdna/studio/sessions/{draft_id}/stage-a/generate", json={})
    assert resp_mat_403.status_code == 403
    assert resp_mat_403.json()["code"] == "KDNA_FORGE_PRIVACY_LOCAL_MODEL_REQUIRED"
    assert cloud_calls == []

    # Case B: forge_privacy_lock=True + local Ollama times out + cloud fallback_model set ->
    # MUST pass allow_fallback=False so cloud fallback is NEVER invoked!
    class _TimeoutOllama:
        def complete(self, **kw: Any) -> AssistantTurn:
            raise httpx.ReadTimeout("local ollama timed out")

    class _CloudFallbackSpy:
        def complete(self, **kw: Any) -> AssistantTurn:
            cloud_calls.append(kw)
            return AssistantTurn(text="CLOUD LEAK")

    router = ProviderRouter(fallback_model="anthropic:claude-sonnet-4-6")
    router._clients["ollama"] = _TimeoutOllama()
    router._clients["anthropic"] = _CloudFallbackSpy()

    app_b = FastAPI()
    mgr_b = _FakeManager(
        cfg_mod.ForgeConfig(forge_model="ollama:aikdna-forge:9b", forge_privacy_lock=True),
        router,
    )
    register_creation_studio_routes(app_b, manager=mgr_b, state_dir_override=tmp_path / "studio_b")
    client_b = TestClient(app_b)
    created_b = client_b.post(
        "/v1/kdna/studio/sessions", json={"starting_path": "interview", "domain": "ops"}
    ).json()
    draft_id_b = created_b["session"]["draft_id"]

    # Map-reduce or turn hits local Ollama timeout; cloud fallback MUST receive 0 calls.
    try:
        resp_b = client_b.post(
            f"/v1/kdna/studio/sessions/{draft_id_b}/turn",
            json={"message": "private voice transcript", "private_forging": True},
        )
        # Either handled cleanly as an offline/error turn or raised timeout — never cloud leak!
        assert "CLOUD LEAK" not in resp_b.text
    except httpx.ReadTimeout:
        pass
    assert cloud_calls == []


# --------------------------------------------------------------------------- #
# 5. quality-contract.json 1.1.0 third mirror parity (SHA-256 a2cda37d...)
# --------------------------------------------------------------------------- #

def test_quality_contract_110_mirror_matches_theater1_sha256() -> None:
    mirror = Path(__file__).resolve().parents[1] / "coworker" / "data" / "quality-contract.json"
    digest = hashlib.sha256(mirror.read_bytes()).hexdigest()
    assert digest == "a2cda37d5a1060b336fcffd2279c18cb176a6439a68d4389268c9fe527fe5af0"
    loaded = qc.load_quality_contract()
    assert loaded["version"] == "1.1.0"
    rule_ids = [r["id"] for r in loaded["craft_rules"]]
    assert len(rule_ids) == 9
    assert "highest_question_form" in rule_ids


def test_uninstalled_forge_9b_is_not_phantom_in_picker_and_explicit_add_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    from coworker.providers.registry import provider_descriptors
    from coworker.server.manager import SessionManager

    for d in provider_descriptors():
        if d.env_key:
            monkeypatch.delenv(d.env_key, raising=False)
    monkeypatch.setattr(SessionManager, "_ollama_alive", lambda self: True)
    monkeypatch.setattr(SessionManager, "_ollama_models", lambda self: [])

    mgr = SessionManager(data_dir=tmp_path)
    assert "ollama:aikdna-forge:9b" not in mgr.get_settings()["models"]

    added = mgr.add_model("ollama:aikdna-forge:9b")
    assert added["ok"] is True
    assert "ollama:aikdna-forge:9b" in mgr.get_settings()["models"]

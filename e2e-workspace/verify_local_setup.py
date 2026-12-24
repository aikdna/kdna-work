"""B1c E2E — first-run "run locally" flow against the real REST surface.

A FAKE Ollama server (stdlib http.server) plays the native API — /api/version,
/api/tags, /api/pull (NDJSON progress) and /api/chat — and records every chat
request body. The script then walks the exact product path a fresh user takes:

    status (detection)          -> server seen, recommended list digest-pinned
    demo BEFORE setup           -> refused (nothing active — negative control)
    pull qwen3.5:4b             -> progress to done, pinned digest verified
    pull off-list model         -> refused
    finish without confirmed    -> refused (activation is never silent)
    finish {model, confirmed}   -> model becomes default, official sample pack
                                   installed + activated, evidence receipt written
    demo turn                   -> capsule injected (compact), measured param
                                   profile on the wire, judgment reply returned

No real Ollama or model download is needed — deterministic in CI. The pinned
digests asserted here are the B1 sweep measurement coordinates.
"""

import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

os.environ["COWORKER_API_TOKEN"] = ""  # disable auth for testing

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "kdna-work"))

PINNED_QWEN = (
    "sha256:81fb60c7daa80fc1123380b98970b320ae233409f0f71a72ed7b9b0d62f40490"
)

CHAT_REQUESTS: list[dict] = []
INSTALLED = ["llama3.2:3b"]  # the fake server starts with one model present


class FakeOllama(BaseHTTPRequestHandler):
    def log_message(self, *a):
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
            return self._json({"models": [{"name": n, "size": 1000} for n in INSTALLED]})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/api/pull":
            model = body.get("model", "")
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            for ev in (
                {"status": "pulling manifest"},
                {"status": "downloading", "completed": 50, "total": 100},
                {"status": "success"},
            ):
                self.wfile.write((json.dumps(ev) + "\n").encode())
                self.wfile.flush()
            if model not in INSTALLED:
                INSTALLED.append(model)
            return
        if self.path == "/api/chat":
            CHAT_REQUESTS.append(body)
            reply = "选事实。依据：激活的判断公理规定事实准确性优先于表达流畅性。"
            return self._json(
                {
                    "message": {"role": "assistant", "content": reply},
                    "done": True,
                    "prompt_eval_count": 500,
                    "eval_count": 40,
                }
            )
        return self._json({"error": "not found"}, 404)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="local-setup-e2e-")).resolve()

    # Fake Ollama server
    server = HTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake_url = f"http://127.0.0.1:{server.server_address[1]}"

    # Fake HOME carrying a manifest store whose model-layer digest MATCHES the
    # pinned B1 measurement coordinate — the post-pull verification must see it.
    fake_home = tmp / "home"
    # manifest store layout: .../library/<name>/<tag> (name and tag split)
    manifest = (
        fake_home / ".ollama/models/manifests/registry.ollama.ai/library/qwen3.5/4b"
    )
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(
        json.dumps(
            {
                "layers": [
                    {
                        "mediaType": "application/vnd.ollama.image.model",
                        "digest": PINNED_QWEN,
                        "size": 3400000000,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    os.environ["HOME"] = str(fake_home)
    os.environ["COWORKER_STATE_DIR"] = str(tmp / "state")

    from fastapi.testclient import TestClient  # noqa: E402
    from coworker.server.app import create_app  # noqa: E402
    from coworker.server.manager import SessionManager  # noqa: E402
    from coworker.tools import local_tier as _local_tier  # noqa: E402

    # Deterministic hardware floor for CI runners (e.g., Linux 16 GB VMs whose
    # /proc/meminfo MemTotal reports ~15.6 GiB < COMFORT_MEMORY_BYTES after kernel
    # reservation). Uses local_tier.probe_hardware's built-in test-only overrides
    # so the real pull_preflight / memory_verdict / disk_verdict logic still runs.
    _real_probe = _local_tier.probe_hardware
    _ci_hw_overrides = {
        "mem_total_bytes": _local_tier.COMFORT_MEMORY_BYTES,
        "mem_available_bytes": _local_tier.COMFORT_MEMORY_BYTES,
        "disk_free_bytes": 40 * _local_tier.GIB,
    }

    def _deterministic_probe(overrides=None, **kwargs):
        merged = dict(_ci_hw_overrides)
        if overrides:
            merged.update(overrides)
        return _real_probe(overrides=merged, **kwargs)

    ws = tmp / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    manager = SessionManager(workspace=str(ws))
    manager.secrets.put("provider:ollama", {"base_url": fake_url})
    app = create_app(manager)
    client = TestClient(app)

    try:
        with patch.object(
            _local_tier, "probe_hardware", side_effect=_deterministic_probe
        ):
            # 1. status — fake server detected, recommendation list digest-pinned
            r = client.get("/v1/local-setup/status")
            d = r.json()
            assert r.status_code == 200 and d["ok"]
            assert d["server_alive"] is True and d["server_version"] == "0.9.9-fake"
            rec = {m["name"]: m for m in d["recommended"]}
            assert list(rec) == ["qwen3.5:4b", "llama3.2:3b"]
            assert rec["qwen3.5:4b"]["manifest_digest"] == PINNED_QWEN
            assert rec["qwen3.5:4b"]["installed"] is False
            assert rec["llama3.2:3b"]["installed"] is True
            assert d["param_profile"] == {"think": False, "temperature": 0.2, "num_predict": 300}
            print("✓ status: detection + digest-pinned recommendation + measured param profile")

            # 2. negative control — demo before any setup is refused (asymmetry rule)
            r = client.post("/v1/local-setup/demo", json={})
            assert not r.json()["ok"]
            print("✓ demo before setup → refused (no active judgment)")

            # 3. pull off-list model → refused
            r = client.post("/v1/local-setup/pull", json={"model": "gpt-5.5"})
            assert not r.json()["ok"]
            print("✓ pull off-list model → refused")

            # 4. pull the default recommendation → progress to done + digest match
            r = client.post("/v1/local-setup/pull", json={"model": "qwen3.5:4b"})
            d = r.json()
            assert d["ok"] and d["started"], d
            st = None
            for _ in range(200):
                st = client.get("/v1/local-setup/pull/progress", params={"model": "qwen3.5:4b"}).json()
                if st["state"] in ("done", "error"):
                    break
                time.sleep(0.05)
            assert st and st["state"] == "done", st
            assert st["digest"] == PINNED_QWEN and st["digest_match"] is True
            print(f"✓ pull qwen3.5:4b → done, digest pinned & matched ({PINNED_QWEN[:19]}…)")

            # 5. finish without confirmed → refused (activation is never silent)
            r = client.post("/v1/local-setup/finish", json={"model": "qwen3.5:4b"})
            assert not r.json()["ok"]
            print("✓ finish without confirmed → refused")

            # 5b. 17q — a model whose bytes do NOT match the measured digest cannot be wired in
            # silently. The pull already surfaced the mismatch (test above); this is the gate that
            # stops it becoming the default model, and the named acknowledgment that lifts it.
            mismatched = manifest.read_text().replace(PINNED_QWEN, "sha256:" + "ab" * 32)
            manifest.write_text(mismatched, encoding="utf-8")
            r = client.post("/v1/local-setup/finish", json={"model": "qwen3.5:4b", "confirmed": True})
            d = r.json()
            assert not d["ok"] and d["code"] == "digest_mismatch", d
            assert "sha256:" + "ab" * 32 in d["digest"] and d["pinned_digest"] == PINNED_QWEN
            assert manager.model != "ollama:qwen3.5:4b", "a mismatched model must not become the default"
            r = client.post(
                "/v1/local-setup/finish",
                json={"model": "qwen3.5:4b", "confirmed": True, "accept_digest_mismatch": True},
            )
            d = r.json()
            assert d["ok"], d
            receipt = json.loads((ws / ".coworker/local-setup-receipt.json").read_text())
            assert receipt["digest_match"] is False and receipt["digest_mismatch_accepted"] is True
            print("✓ finish with a mismatched digest → refused, then allowed only by named acknowledgment")
            manifest.write_text(
                json.dumps(
                    {
                        "layers": [
                            {
                                "mediaType": "application/vnd.ollama.image.model",
                                "digest": PINNED_QWEN,
                                "size": 3400000000,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            # 6. finish — model becomes default, official pack installed + activated
            r = client.post("/v1/local-setup/finish", json={"model": "qwen3.5:4b", "confirmed": True})
            d = r.json()
            assert d["ok"], d
            assert d["model"] == "ollama:qwen3.5:4b"
            assert manager.model == "ollama:qwen3.5:4b"
            sample = ROOT / "kdna-work/coworker/data/samples/kdna-whitepaper-2.2.2.zh-CN.kdna"
            installed = Path(d["asset"])
            assert installed == ws / "kdna-samples" / sample.name
            assert installed.read_bytes() == sample.read_bytes()
            assert d["activation"]["state"] == "active"
            receipt = json.loads((ws / ".coworker/local-setup-receipt.json").read_text())
            assert receipt["model"] == "qwen3.5:4b" and receipt["digest_match"] is True
            assert receipt["param_profile"]["think"] is False
            print(f"✓ finish → default model {d['model']}, pack active ({d['activation']['asset_id']})")

            # 7. demo turn — judgment visibly at work
            r = client.post("/v1/local-setup/demo", json={})
            d = r.json()
            assert d["ok"], d
            assert d["reply"] and "事实" in d["reply"]
            assert d["injection"]["rendering"] == "compact" and d["injection"]["chars"] > 0
            wire = CHAT_REQUESTS[-1]
            assert wire["think"] is False
            assert wire["options"]["temperature"] == 0.2
            assert wire["options"]["num_predict"] >= 300
            system_block = wire["messages"][0]
            assert system_block["role"] == "system"
            assert "Active KDNA judgment asset" in system_block["content"]
            print(
                "✓ demo turn → capsule injected (compact, "
                f"{d['injection']['chars']} chars), param profile on the wire, judgment reply returned"
            )

            # 8. stale-model guard — a pre-setup default model (cloud id) must never be sent
            # to Ollama; the demo falls back to the receipt-wired local model.
            n_before = len(CHAT_REQUESTS)
            r = client.post("/v1/local-setup/demo", json={"model": "gpt-5.6-sol"})
            d = r.json()
            assert d["ok"], d
            assert d["model"] == "ollama:qwen3.5:4b"
            assert CHAT_REQUESTS[-1]["model"] == "qwen3.5:4b"
            assert len(CHAT_REQUESTS) == n_before + 1
            print("✓ demo with stale cloud model → falls back to the receipt-wired local model")
    finally:
        server.shutdown()
    print("\nALL LOCAL-SETUP E2E CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())

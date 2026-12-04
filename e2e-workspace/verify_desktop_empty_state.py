#!/usr/bin/env python3
"""Desktop empty-state KDNA chain E2E (decision 2026-08-07).

The desktop sidecar launches the backend WITHOUT ``--cwd``, so the server starts
with ``default_workspace = None`` and the kdna ecosystem is fail-closed until the
user establishes a task workspace. This proves the real chain on that empty-state
path:

  1. no workspace yet -> /v1/kdna/activation fails closed;
  2. GUI opens/creates a workspace -> POST /v1/workspaces/open (the runtime
     setter) -> /v1/kdna/activation now reachable;
  3. user activates the demo asset (confirmed) in that workspace;
  4. a WS turn over a session bound to that workspace carries the injected
     judgment on turn_start (engine built with the ledger present) and the
     assistant message streams.

This is the round-8 WS-level E2E re-run WITHOUT ``--cwd`` (previously it passed
a workspace explicitly, which only proved "attribution is correct when a
workspace exists" — not the desktop empty state).
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ["COWORKER_API_TOKEN"] = ""  # disable auth for testing

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "kdna-work"))

from fastapi.testclient import TestClient  # noqa: E402
from coworker.server.app import create_app  # noqa: E402
from coworker.server.manager import SessionManager  # noqa: E402
from coworker.providers import AssistantTurn, ProviderClient, ModelCapabilities  # noqa: E402

ASSET = ROOT / "e2e-workspace" / "judgment.kdna"
EXPECTED_ASSET_ID = "kdna:example:content-review"


class ScriptedProvider(ProviderClient):
    """Deterministic turns: the turn_start injection check needs no real model."""

    def __init__(self, text: str) -> None:
        self._text = text

    def complete(self, *, model, messages, tools=None, **settings):
        return AssistantTurn(text=self._text, finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def main() -> int:
    if not ASSET.is_file():
        print(f"SKIP: asset not found at {ASSET}", file=sys.stderr)
        return 0

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        ws = base / "task-workspace"
        ws.mkdir()

        # -- manager WITHOUT --cwd: the desktop empty state -----------------------
        manager = SessionManager(
            workspace=None, data_dir=base / "data", provider=ScriptedProvider("done")
        )
        client = TestClient(create_app(manager))
        assert manager.default_workspace is None, "desktop must start workspace-less"

        # 1. A new desktop shows an empty activation state without adopting a folder.
        d = client.get("/v1/kdna/activation").json()
        assert d == {"ok": True, "workspace": None, "active": None, "assets": []}, d
        print("✓ activation is empty before opening a workspace")

        # 2. establish the workspace through the GUI's endpoint (runtime setter)
        opened = client.post("/v1/workspaces/open", json={"path": str(ws)}).json()
        assert opened["ok"], opened
        assert manager.default_workspace == str(ws.resolve())
        d = client.get("/v1/kdna/activation").json()
        assert d["workspace"] == str(ws.resolve()), d
        print(f"✓ open_workspace anchored kdna to {ws.resolve()}")

        # 3. activate the demo asset (user-authorized)
        act = client.post(
            "/v1/kdna/activate", json={"asset": str(ASSET), "confirmed": True}
        ).json()
        assert act["ok"], act
        assert act["activation"]["asset_id"] == EXPECTED_ASSET_ID
        print(f"✓ activated {EXPECTED_ASSET_ID}")

        # 4. WS turn on a session bound to the established workspace. The desktop
        #    GUI's cowork session connects with NO workspace param — the engine
        #    resolves to the now-anchored default_workspace, so injection reads the
        #    ledger the kdna routes just wrote.
        sid = "desktop-empty-state"
        with client.websocket_connect(f"/ws/session/{sid}?agent=cowork") as wsconn:
            assert wsconn.receive_json()["type"] == "ready"
            wsconn.send_json({"type": "user_message", "text": "start working"})
            seen_turn_start_kdna = None
            saw_assistant = False
            while True:
                ev = wsconn.receive_json()
                if ev["type"] == "turn_start" and "kdna" in ev.get("data", {}):
                    seen_turn_start_kdna = ev["data"]["kdna"]
                if ev["type"] == "assistant_message" and ev.get("data", {}).get("text"):
                    saw_assistant = True
                if ev["type"] == "turn_done":
                    break

        assert seen_turn_start_kdna is not None, "turn_start must carry the injected kdna"
        assert seen_turn_start_kdna.get("asset_id") == EXPECTED_ASSET_ID, seen_turn_start_kdna
        assert saw_assistant, "assistant message must stream"
        print(
            f"✓ turn_start carried injected judgment "
            f"{seen_turn_start_kdna.get('asset_id')} (title={seen_turn_start_kdna.get('title')!r})"
        )

    print("\n✅ desktop empty-state KDNA chain passed (no --cwd)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

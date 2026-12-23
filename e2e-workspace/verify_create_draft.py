"""E2E verification: legacy 0.1 POST /v1/kdna/create/draft is explicitly retired.

Verifies the retired route fails closed with HTTP 410 Gone and directs callers
to Creation Studio (POST /v1/kdna/studio/sessions).

Uses FastAPI TestClient (no server process). Runs anywhere (no network, no LLM).
"""
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

os.environ["COWORKER_API_TOKEN"] = ""  # disable auth for testing

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "kdna-work"))

from fastapi.testclient import TestClient

from coworker.server.app import create_app

PASS = []
FAIL = []


def check(label, cond, detail=""):
    (PASS if cond else FAIL).append(label)
    mark = "✓" if cond else "✗"
    print(f"  {mark} {label}" + (f"  — {detail}" if detail and not cond else ""))


manager = MagicMock()
manager.default_workspace = str(REPO_ROOT / "e2e-workspace")
manager.provider_complete = None
manager.model = ""
client = TestClient(create_app(manager))

print("\n── 1. Retired POST /v1/kdna/create/draft returns explicit 410 Gone ──")
r = client.post("/v1/kdna/create/draft", json={"intent": "帮团队做代码评审取舍"})
body = r.json()
check("HTTP 410", r.status_code == 410, f"got {r.status_code}")
check("ok is False", body.get("ok") is False, str(body))
check("error == KDNA_LEGACY_DRAFT_RETIRED", body.get("error") == "KDNA_LEGACY_DRAFT_RETIRED", str(body))
check("replacement == /v1/kdna/studio/sessions", body.get("replacement") == "/v1/kdna/studio/sessions", str(body))
check("message points to Creation Studio", "studio" in (body.get("message") or "").lower(), str(body))

print("\n── 2. Empty payload still returns explicit 410 Gone ──")
r2 = client.post("/v1/kdna/create/draft", json={"intent": "   "})
b2 = r2.json()
check("HTTP 410 on empty intent", r2.status_code == 410, f"got {r2.status_code}")
check("ok is False on empty intent", b2.get("ok") is False, str(b2))

print(f"\n{'═' * 56}")
print(f"  {len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("  FAILED: " + ", ".join(FAIL))
    sys.exit(1)
print("  ALL RETIRED CREATE-DRAFT CHECKS PASSED ✅")

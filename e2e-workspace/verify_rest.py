"""E2E REST endpoint verification using FastAPI TestClient (no server process needed)."""
import os, sys, json
os.environ["COWORKER_API_TOKEN"] = ""  # disable auth for testing
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "kdna-work"))

from fastapi.testclient import TestClient  # noqa: E402
from coworker.server.app import create_app  # noqa: E402
from coworker.server.manager import SessionManager  # noqa: E402

# A real SessionManager (not MagicMock): kdna routes resolve asset paths against
# manager.current_workspace, and a mock's repr leaks as a bogus path.
manager = SessionManager(workspace=str(REPO_ROOT / "e2e-workspace"))

app = create_app(manager)
client = TestClient(app)

def check(label, resp, expect_keys=None):
    data = resp.json()
    ok = resp.status_code == 200
    if expect_keys:
        ok = ok and all(k in data for k in expect_keys)
    print(f"  [{'PASS' if ok else 'FAIL'}] {label} (status={resp.status_code})")
    if not ok:
        print(f"    response: {json.dumps(data, indent=2, default=str)[:300]}")
        raise SystemExit(f"FAILED: {label}")
    return data

print("KDNA REST endpoint E2E verification")
print("=" * 55)

print("\n1. GET /v1/kdna/status")
d = check("status endpoint", client.get("/v1/kdna/status"), ["workspace", "backend"])
print(f"    backend: {d['backend']}")

print("\n2. GET /v1/kdna/assets")
d = check("assets listing", client.get("/v1/kdna/assets"), ["assets", "workspace"])
print(f"    found {len(d['assets'])} asset(s): {[a['name'] for a in d['assets']]}")

print("\n3. POST /v1/kdna/validate")
d = check("validate", client.post("/v1/kdna/validate", json={"asset": "judgment.kdna"}), ["ok", "engine"])
print(f"    engine={d['engine']}, overall_valid={d.get('validation',{}).get('overall_valid')}")
assert d["ok"] is True

print("\n4. POST /v1/kdna/plan-load")
d = check("plan-load", client.post("/v1/kdna/plan-load", json={"asset": "judgment.kdna"}), ["ok", "engine"])
plan = d.get("plan", {})
print(f"    engine={d['engine']}, state={plan.get('state')}, can_load_now={plan.get('can_load_now')}")
assert d["ok"] is True
assert plan["can_load_now"] is True

print("\n5. POST /v1/kdna/load")
d = check("load", client.post("/v1/kdna/load", json={"asset": "judgment.kdna", "profile": "compact"}), ["ok", "engine"])
capsule = d.get("capsule", {})
print(f"    engine={d['engine']}, type={capsule.get('type')}, asset_id={capsule.get('asset',{}).get('asset_id')}")
assert d["ok"] is True
assert capsule["type"] == "kdna.runtime-capsule"

print("\n" + "=" * 55)
print("ALL REST ENDPOINTS VERIFIED ✅")
print(f"\n  Engine: {d['engine']} (in-process, zero Node)")
print(f"  Asset: {capsule['asset']['asset_id']} v{capsule['asset']['version']}")
print(f"  Capsule: {capsule['type']} ({capsule.get('profile')} profile)")

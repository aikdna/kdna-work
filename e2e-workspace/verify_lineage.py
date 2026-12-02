"""E2E verification for the KDNA lineage/provenance REST endpoint.

Uses FastAPI TestClient (no server process needed) against a real .kdna asset.
Confirms the endpoint surfaces the *actual* provenance fields a container
carries (manifest.lineage, creator, evolution.changelog/stages) rather than
fabricating a graph.
"""
import os, sys, json
os.environ["COWORKER_API_TOKEN"] = ""  # disable auth for testing
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "kdna-work"))

from fastapi.testclient import TestClient  # noqa: E402
from coworker.server.app import create_app  # noqa: E402
from coworker.server.manager import SessionManager  # noqa: E402

# A real SessionManager (not MagicMock): the lineage route resolves asset paths
# against manager.current_workspace, and a mock's repr leaks as a bogus path.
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
        print(f"    response: {json.dumps(data, indent=2, default=str)[:400]}")
        raise SystemExit(f"FAILED: {label}")
    return data

print("KDNA lineage/provenance REST E2E verification")
print("=" * 55)

print("\n1. POST /v1/kdna/lineage (real asset)")
d = check(
    "lineage endpoint",
    client.post("/v1/kdna/lineage", json={"asset": "judgment.kdna"}),
    ["ok", "engine", "asset_id", "lineage", "changelog", "stages"],
)
assert d["ok"] is True, "lineage should succeed on a real asset"
assert d["engine"] == "python-core", f"expected python-core, got {d['engine']}"
print(f"    asset_id={d['asset_id']} version={d['version']}")

print("\n2. lineage block reflects manifest.lineage")
lin = d["lineage"]
assert lin["type"] == "original", f"expected 'original', got {lin}"
assert lin["fork_of"] is None and lin["derived_from"] is None
print(f"    type={lin['type']} fork_of={lin['fork_of']} derived_from={lin['derived_from']}")
print("  [PASS] lineage block matches manifest")

print("\n3. creator + timestamps surfaced")
assert d["creator"]["name"] == "KDNA Demo"
assert d["created_at"], "created_at should be present"
print(f"    creator={d['creator']['name']} created_at={d['created_at']} license={d['license']}")
print("  [PASS] provenance identity surfaced")

print("\n4. evolution: changelog + stages")
assert len(d["changelog"]) >= 1, "changelog should have at least one entry"
assert len(d["stages"]) >= 1, "stages should have at least one entry"
print(f"    changelog versions: {[c['version'] for c in d['changelog']]}")
print(f"    stages: {[s['name'] for s in d['stages']]}")
print("  [PASS] evolution history surfaced")

print("\n5. missing asset path is rejected")
d = check("missing asset rejected", client.post("/v1/kdna/lineage", json={}), ["ok", "error"])
assert d["ok"] is False
print(f"    error={d['error']}")
print("  [PASS] guard works")

print("\n" + "=" * 55)
print("ALL LINEAGE REST TESTS PASSED ✅")

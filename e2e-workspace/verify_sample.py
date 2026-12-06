"""REST e2e for the KDNA first-run sample endpoints (Phase 10).

Verifies:
  - GET  /v1/kdna/sample          → bundled sample metadata (from the asset)
  - POST /v1/kdna/sample/install  → copies sample into workspace, idempotent
  - the installed asset is discoverable via GET /v1/kdna/assets
  - the installed asset passes inspect + validate (it is a real, valid asset)

Run: python3 e2e-workspace/verify_sample.py
"""
import sys
import tempfile
from pathlib import Path

PLATFORM = Path(__file__).resolve().parents[1] / "kdna-work"
SAMPLE = PLATFORM / "coworker/data/samples/kdna-whitepaper-2.1.0.zh-CN.kdna"
sys.path.insert(0, str(PLATFORM))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from coworker.server.kdna_routes import register_kdna_routes


class _FakeManager:
    def __init__(self, ws: str):
        self.default_workspace = ws

    @property
    def current_workspace(self) -> str:
        # kdna routes resolve asset paths against current_workspace (the real
        # SessionManager returns default_workspace; a mock with only the latter
        # would leak a bogus path into every workspace-relative route).
        return self.default_workspace


def main() -> int:
    ws = str(Path(tempfile.mkdtemp(prefix="kdna-sample-e2e-")).resolve())
    app = FastAPI()
    register_kdna_routes(app, _FakeManager(ws))
    client = TestClient(app)
    checks = 0

    # 1. sample metadata is available and reflects from the real asset
    r = client.get("/v1/kdna/sample").json()
    assert r["ok"] and r["available"], f"sample not available: {r}"
    assert r["name"] == SAMPLE.name, r["name"]
    assert r["size_bytes"] == SAMPLE.stat().st_size
    info = r["info"]
    assert info and info["ok"], f"sample lineage failed: {info}"
    assert info["title"] == "AIKDNA白皮书", info.get("title")
    assert info["version"] == "2.1.0", info.get("version")
    assert info["asset_id"] == "asset:kdna-whitepaper"
    print(f"  ✓ GET /v1/kdna/sample → {info['title']} v{info['version']} ({r['size_bytes']} B)")
    checks += 1

    # 2. install copies the sample into the workspace
    r = client.post("/v1/kdna/sample/install").json()
    assert r["ok"] and not r["already_present"], f"install failed: {r}"
    installed = Path(r["path"])
    assert installed == Path(ws) / "kdna-samples" / SAMPLE.name
    assert installed.read_bytes() == SAMPLE.read_bytes()
    print(f"  ✓ POST /v1/kdna/sample/install → {installed.relative_to(ws)}")
    checks += 1

    # 3. install is idempotent
    r = client.post("/v1/kdna/sample/install").json()
    assert r["ok"] and r["already_present"], f"not idempotent: {r}"
    print("  ✓ install is idempotent (already_present=True)")
    checks += 1

    # 4. the installed asset is discoverable by the asset scan
    r = client.get("/v1/kdna/assets").json()
    assert "assets" in r, r
    names = [a["name"] for a in r["assets"]]
    assert SAMPLE.name in names, f"installed asset not scanned: {names}"
    print(f"  ✓ asset scan finds installed sample: {names}")
    checks += 1

    # 5. the installed asset is a real, valid asset (inspect + validate)
    asset_path = str(installed)
    r = client.post("/v1/kdna/inspect", json={"asset": asset_path}).json()
    assert r["ok"], f"inspect failed: {r}"
    print("  ✓ installed asset passes inspect")
    r = client.post("/v1/kdna/validate", json={"asset": asset_path}).json()
    assert r["ok"], f"validate failed: {r}"
    print("  ✓ installed asset passes validate")
    checks += 1

    print(f"\n  SAMPLE E2E: {checks} checks passed ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())

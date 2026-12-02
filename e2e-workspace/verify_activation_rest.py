"""REST-level verification of the Phase 6 activation endpoints."""
import os
import sys
from pathlib import Path

os.environ["COWORKER_API_TOKEN"] = ""  # disable auth for testing

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kdna-work"))

from fastapi.testclient import TestClient  # noqa: E402
from coworker.server.app import create_app  # noqa: E402
from coworker.server.manager import SessionManager  # noqa: E402

_ROOT = Path(__file__).resolve().parents[1]
ASSET = str(_ROOT / "e2e-workspace" / "judgment.kdna")
WS = str(_ROOT / "e2e-workspace")


def main() -> int:
    if not Path(ASSET).exists():
        print("SKIP: asset not found")
        return 0

    manager = SessionManager(workspace=WS)
    app = create_app(manager)
    client = TestClient(app)

    # 1. GET activation status (empty)
    r = client.get("/v1/kdna/activation")
    assert r.status_code == 200
    d = r.json()
    assert d["workspace"] == WS
    print(f"✓ GET /v1/kdna/activation → workspace={d['workspace']}")

    # 2. Activate without confirmed → refused
    r = client.post("/v1/kdna/activate", json={"asset": ASSET})
    d = r.json()
    assert not d["ok"], "must refuse without confirmed"
    print("✓ POST activate without confirmed → refused")

    # 3. Activate with confirmed → success
    r = client.post("/v1/kdna/activate", json={"asset": ASSET, "confirmed": True})
    d = r.json()
    assert d["ok"], f"activation failed: {d}"
    assert d["activation"]["asset_id"] == "kdna:example:content-review"
    print(f"✓ POST activate confirmed → {d['activation']['asset_id']} v{d['activation']['version']}")

    # 4. Status now shows active
    r = client.get("/v1/kdna/activation")
    d = r.json()
    assert d["active"] is not None
    assert d["active_record"]["state"] == "active"
    print("✓ GET activation → active record present")

    # 5. Deactivate
    r = client.post("/v1/kdna/deactivate", json={})
    assert r.json()["ok"]
    r = client.get("/v1/kdna/activation")
    assert r.json()["active"] is None
    print("✓ POST deactivate → cleared")

    # 6. Re-enable (rollback)
    r = client.post("/v1/kdna/activation/state", json={"asset": ASSET, "state": "active"})
    assert r.json()["ok"]
    r = client.get("/v1/kdna/activation")
    assert r.json()["active"] is not None
    print("✓ POST activation/state → rollback works")

    print("\nALL REST ACTIVATION TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

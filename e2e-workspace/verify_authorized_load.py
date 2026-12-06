#!/usr/bin/env python3
"""B0 — authorized-load e2e for password-protected KDNA assets.

Drives the REAL REST contract (plan-load → load / activate) against a committed
conformance password-protected asset. The unpacked fixture directory is packed
back into a container with the SDK's own deterministic pack (same as the JS
authorization conformance test).

Proves:
  1. plan-load without a password → needs_password (and NO payload content);
  2. plan-load with a password → KDNA_AUTH_PASSWORD_UNVERIFIED;
  3. load WITHOUT a password → denied, and the response carries no capsule;
  4. load with the CORRECT password → a compact capsule with real judgment content;
  5. load with a WRONG password → denied, no capsule (fail closed);
  6. activate with the correct password + confirmed → full GUI activation path.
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

# The committed authorization conformance fixture (password Argon2id profile).
FIXTURE_DIR = ROOT / ".conformance-upstream" / "conformance" / "authorization" / "fixtures" / "password-valid"
PASSWORD = "KDNA-AUTHORIZATION-CONFORMANCE-2026"

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    CHECKS.append((name, cond, detail))


def main() -> int:
    if not FIXTURE_DIR.is_dir():
        print(f"SKIP: conformance fixture missing ({FIXTURE_DIR})", file=sys.stderr)
        return 0

    from coworker.tools.kdna_legacy_container import pack_source

    with tempfile.TemporaryDirectory() as tmp:
        asset = Path(tmp) / "protected.kdna"
        asset.write_bytes(pack_source(FIXTURE_DIR))

        manager = SessionManager(workspace=str(ROOT / "e2e-workspace"))
        app = create_app(manager)
        client = TestClient(app)
        body = {"asset": str(asset)}

        # 1. plan-load without password -> needs_password, no payload content
        r = client.post("/v1/kdna/plan-load", json=body)
        d = r.json()
        plan = d.get("plan") or {}
        check(
            "plan-load (no password) -> needs_password",
            d.get("ok") and plan.get("state") == "needs_password",
            f"state={plan.get('state')}",
        )
        check(
            "plan carries NO judgment content",
            not (plan.get("context") or {}).get("axioms"),
            "plan must be a decision, not payload",
        )

        # 2. plan-load with password -> KDNA_AUTH_PASSWORD_UNVERIFIED
        r = client.post("/v1/kdna/plan-load", json={**body, "password": PASSWORD})
        d = r.json()
        plan2 = d.get("plan") or {}
        codes = {i.get("code") for i in (plan2.get("issues") or [])}
        check(
            "plan-load (with password) -> PASSWORD_UNVERIFIED",
            "KDNA_AUTH_PASSWORD_UNVERIFIED" in codes,
            f"state={plan2.get('state')} codes={sorted(codes)}",
        )

        # 3. load WITHOUT password -> denied, no capsule leak
        r = client.post("/v1/kdna/load", json=body)
        d = r.json()
        check(
            "load without password -> denied",
            not d.get("ok") and "capsule" not in d,
            f"ok={d.get('ok')}",
        )

        # 4. load with CORRECT password -> compact capsule with real content
        r = client.post("/v1/kdna/load", json={**body, "password": PASSWORD})
        d = r.json()
        capsule = d.get("capsule") or {}
        check(
            "load with correct password -> capsule",
            d.get("ok") and capsule.get("type") == "kdna.runtime-capsule",
        )
        check(
            "capsule has real judgment content (axioms)",
            bool((capsule.get("context") or {}).get("axioms")),
            f"content keys={sorted((capsule.get('context') or {}).keys())[:6]}",
        )

        # 5. load with WRONG password -> denied, no capsule (fail closed)
        r = client.post("/v1/kdna/load", json={**body, "password": "wrong-password"})
        d = r.json()
        check(
            "load with wrong password -> denied + no capsule",
            not d.get("ok") and "capsule" not in d,
            f"ok={d.get('ok')}",
        )

        # 6. activate with correct password + confirmed -> full path
        r = client.post(
            "/v1/kdna/activate",
            json={**body, "password": PASSWORD, "confirmed": True},
        )
        d = r.json()
        check(
            "activate with password + confirmed -> active",
            d.get("ok") and d.get("activation", {}).get("state") == "active",
            f"asset_id={d.get('activation', {}).get('asset_id')}",
        )

    failed = [(n, d) for n, ok, d in CHECKS if not ok]
    for name, ok, detail in CHECKS:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))
    print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

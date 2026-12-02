"""Verify the KDNA activation lifecycle against the real e2e asset.

Runs: status → activate (must require confirmation) → activate (confirmed) →
status shows active → deactivate → set_state rollback → status.
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kdna-work"))

from coworker.tools.kdna_activation import KdnaActivationStore  # noqa: E402

ASSET = str(Path(__file__).resolve().parents[1] / "e2e-workspace" / "judgment.kdna")


def main() -> int:
    if not Path(ASSET).exists():
        print(f"SKIP: asset not found at {ASSET}")
        return 0

    # Use a throwaway workspace so we don't pollute the real e2e workspace.
    with tempfile.TemporaryDirectory() as tmp:
        store = KdnaActivationStore(tmp)

        # 1. Empty status
        st = store.status()
        assert st["active"] is None, "fresh store should have no active asset"
        assert st["assets"] == [], "fresh store should have no records"
        print("✓ empty status")

        # 2. Activation without confirmation must be refused
        r = store.activate(ASSET, confirmed=False)
        assert not r["ok"], "activation without confirmed must fail"
        print("✓ refuses activation without explicit authorization")

        # 3. Confirmed activation runs the full contract
        r = store.activate(ASSET, profile="compact", confirmed=True)
        assert r["ok"], f"confirmed activation should succeed: {r}"
        rec = r["activation"]
        print(f"✓ activated: engine={r.get('engine')} asset_id={rec['asset_id']} "
              f"version={rec['version']} digest={rec['digest']}")

        # 4. Status now shows it active
        st = store.status()
        assert st["active"] == str(Path(ASSET).resolve()), "asset should be active"
        assert st["active_record"]["state"] == "active"
        assert len(st["assets"]) == 1
        print("✓ status reflects active asset")

        # 5. Capsule summary was persisted (compact projection, not raw payload)
        cap = st["active_record"]["capsule_summary"]
        assert isinstance(cap, dict) and cap, "capsule summary should be a non-empty dict"
        print(f"✓ capsule summary persisted ({len(str(cap))} chars)")

        # 6. Deactivate
        r = store.deactivate()
        assert r["ok"]
        st = store.status()
        assert st["active"] is None
        assert st["assets"][0]["state"] == "disabled", "record retained as disabled"
        print("✓ deactivated, record retained for rollback")

        # 7. Rollback — re-enable via set_state
        r = store.set_state(str(Path(ASSET).resolve()), "active")
        assert r["ok"]
        st = store.status()
        assert st["active"] == str(Path(ASSET).resolve())
        print("✓ rollback re-activation works")

        # 8. Persistence across store instances (file-first)
        store2 = KdnaActivationStore(tmp)
        st2 = store2.status()
        assert st2["active"] == str(Path(ASSET).resolve())
        print("✓ state persists across store instances (file-first)")

    print("\nALL ACTIVATION TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

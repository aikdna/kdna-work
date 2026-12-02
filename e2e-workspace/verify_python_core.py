"""E2E verification: Python Core full consumption contract against a real .kdna file.

Contract: inspect → validate → plan-load → load → Runtime Capsule
"""
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "kdna-work"))

from coworker.tools import kdna_core as C

ASSET = str(REPO_ROOT / "e2e-workspace" / "judgment.kdna")
WS = str(REPO_ROOT / "e2e-workspace")

def section(title):
    print(f"\n{'═' * 60}")
    print(f"  {title}")
    print(f"{'═' * 60}")

def show(label, result):
    print(f"\n▶ {label}")
    print(f"  engine: {result.get('engine', '?')}")
    print(f"  ok: {result.get('ok')}")
    # Print payload (truncated)
    for key in ("layout", "validation", "plan", "capsule"):
        if key in result:
            val = result[key]
            text = json.dumps(val, indent=2, ensure_ascii=False, default=str)
            if len(text) > 1500:
                text = text[:1500] + "\n  ... (truncated)"
            print(f"  {key}:")
            for line in text.split("\n"):
                print(f"    {line}")
    if not result.get("ok"):
        print(f"  error: {result.get('error', result.get('stderr', '?'))}")

# ─── 1. Core status ───────────────────────────────────────────────────────────
section("0. Python Core status")
status = C.core_status()
print(f"  available: {status['available']}")
print(f"  version: {status['version']}")
assert status["available"], "Python Core not available!"

# ─── 2. Inspect ───────────────────────────────────────────────────────────────
section("1. INSPECT (container layout)")
r_inspect = C.inspect(ASSET, workspace=WS)
show("inspect", r_inspect)
assert r_inspect["ok"], f"inspect failed: {r_inspect}"
assert r_inspect["engine"] == "python-core"

# ─── 3. Validate ──────────────────────────────────────────────────────────────
section("2. VALIDATE (five-gate)")
r_validate = C.validate(ASSET, workspace=WS)
show("validate", r_validate)
assert r_validate["ok"], f"validate failed: {r_validate}"
assert r_validate["engine"] == "python-core"

# ─── 4. Plan-load ─────────────────────────────────────────────────────────────
section("3. PLAN-LOAD (decision tree)")
r_plan = C.plan_load(ASSET, workspace=WS)
show("plan_load", r_plan)
assert r_plan["ok"], f"plan_load failed: {r_plan}"
assert r_plan["engine"] == "python-core"

# ─── 5. Load → Runtime Capsule ────────────────────────────────────────────────
section("4. LOAD → Runtime Capsule (compact profile)")
r_load = C.load(ASSET, profile="compact", workspace=WS)
show("load", r_load)
assert r_load["ok"], f"load failed: {r_load}"
assert r_load["engine"] == "python-core"

# Verify capsule structure
capsule = r_load.get("capsule", {})
assert capsule.get("type") == "kdna.runtime-capsule", f"unexpected capsule type: {capsule.get('type')}"

# ─── Summary ──────────────────────────────────────────────────────────────────
section("RESULT")
print("""
  ✅ inspect    → python-core → container layout OK
  ✅ validate   → python-core → five-gate validation OK
  ✅ plan-load  → python-core → LoadPlan decision tree OK
  ✅ load       → python-core → Runtime Capsule (compact) OK

  Full consumption contract verified against a real .kdna file.
  Engine: Python Core v0.6.0 (in-process, zero Node dependency).
""")

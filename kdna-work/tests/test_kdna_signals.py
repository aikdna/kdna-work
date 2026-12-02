"""Standalone smoke test for the judgment-in-work signal store (coworker/kdna_signals.py).

Runs without OpenWorker deps. Exercises the Wave 8 hard constraints: opt-in
gate (off by default), outcome/source whitelists, no free-text leakage channel,
aggregation honesty, rotation, corrupt-line tolerance.

Usage: python3 tests/test_kdna_signals.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from coworker import kdna_signals as S  # noqa: E402

CHECKS = []


def check(name: str, cond: bool, detail: str = "") -> None:
    CHECKS.append((name, cond, detail))


with tempfile.TemporaryDirectory() as tmp:
    store = S.SignalStore(Path(tmp))

    # --- opt-in gate ---------------------------------------------------------- #
    check("off by default", store.enabled() is False)
    r = store.record("kdna:team:code-review", "helped")
    check("record while disabled -> structured refusal", r["ok"] is False and r["error"] == "signals_disabled")
    check("disabled record writes nothing", not (Path(tmp) / "signals.jsonl").exists())

    store.set_enabled(True)
    check("gate opens", store.enabled() is True)

    # --- validation ------------------------------------------------------------ #
    r = store.record("", "helped")
    check("empty asset_id rejected", r["ok"] is False and r["error"] == "asset_id_required")
    r = store.record("kdna:x:y", "amazing")
    check("outcome whitelist (no free-form verdicts)", r["ok"] is False and "invalid_outcome" in r["error"])
    r = store.record("kdna:x:y", "helped", source="vibes")
    check("source whitelist (host_reported vs observed discipline)", r["ok"] is False and "invalid_source" in r["error"])

    # --- recording: no content channel by construction -------------------------- #
    r = store.record("kdna:team:code-review", "helped", asset_version="0.1.0", session_id="sess1")
    check("record ok", r["ok"] is True)
    sig = r["recorded"]
    check("signal schema is exactly the safe coordinate set",
          set(sig.keys()) == {"asset_id", "asset_version", "outcome", "source", "session_id", "ts"},
          f"got {sorted(sig.keys())}")
    check("no free-text field exists in the schema",
          all(k not in sig for k in ("note", "content", "text", "task", "comment")))
    check("default source is user_reported", sig["source"] == "user_reported")
    check("timestamp present", isinstance(sig["ts"], int) and sig["ts"] > 0)

    store.record("kdna:team:code-review", "helped")
    store.record("kdna:team:code-review", "hindered", source="observed")
    store.record("kdna:my:writing", "neutral")

    # --- summary --------------------------------------------------------------- #
    s = store.summary()
    check("summary ok with framing label", s["ok"] is True and s["framing"] == "local_usage_record_not_quality_score")
    check("total counted", s["total_signals"] == 4)
    review = next(a for a in s["assets"] if a["asset_id"] == "kdna:team:code-review")
    check("outcome distribution exact", (review["helped"], review["neutral"], review["hindered"]) == (2, 0, 1))
    check("source distribution exact", (review["user_reported"], review["observed"]) == (2, 1))
    check("first/last timestamps tracked", review["first_ts"] is not None and review["last_ts"] >= review["first_ts"])
    check("sorted by usage", s["assets"][0]["asset_id"] == "kdna:team:code-review")

    s_one = store.summary(asset_id="kdna:my:writing")
    check("per-asset filter", s_one["total_signals"] == 1 and s_one["assets"][0]["neutral"] == 1)

    # --- export (claimant-scoped eval input) ------------------------------------- #
    e = store.export()
    check("export names the claimant", e["claimant"] == "kdna-work")
    check("export carries all signals", e["signal_count"] == 4 and len(e["signals"]) == 4)

    # --- corrupt line tolerance ---------------------------------------------------- #
    with (Path(tmp) / "signals.jsonl").open("a", encoding="utf-8") as fh:
        fh.write("not json\n{broken\n")
    s2 = store.summary()
    check("corrupt lines never break the log", s2["ok"] is True and s2["total_signals"] == 4)

    # --- rotation ------------------------------------------------------------------ #
    store2 = S.SignalStore(Path(tmp) / "rot")
    store2.set_enabled(True)
    S._MAX_SIGNALS = 10
    for i in range(12):
        store2.record("kdna:x:y", "helped")
    remaining = store2.export()["signal_count"]
    check("rotation keeps newest half", remaining == 10 - 10 // 2 + 2, f"got {remaining}")

if __name__ == "__main__":
    # --- report ------------------------------------------------------------------ #
    failed = [c for c in CHECKS if not c[1]]
    for name, ok, detail in CHECKS:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))
    print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed")
    sys.exit(1 if failed else 0)

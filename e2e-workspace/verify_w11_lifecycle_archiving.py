"""W11 e2e — lifecycle + facet archiving acceptance.

Four acceptance gates (TASK-QUEUE W11):

  1. **1000-asset facet retrieval stays responsive** across the five facets — the
     flat-JSON in-memory index must keep iPhone-photos-style facet browsing fast at
     library scale (1000 real five-gate assets). Judged by the SAME protocol as
     `verify_library_scale.py`: exact counts first, then a three-tier wall-clock
     (median / p90 / worst) over one pinned measurement, with periodic-injection
     negative controls. The old single-sample `worst < 100ms` line is gone — see the
     measurement block for what replaced it and what that costs.
  2. **five-facet correctness** on a mixed-type library (five lifecycle values +
     five facets) — each facet's members are exact.
  3. **one-shot clean → restore → reindex rebuild** — a cleaned one-shot asset is
     recoverable: trash is visible, restore returns it, and a rebuild from disk
     keeps the cleaned state recoverable.
  4. **soul anti-auto-modification negative control** — automation cleaning or
     re-typing a soul asset is REFUSED, and the refusal is audited.

Deterministic: fresh temp library per run, no network.
"""

import os
import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["COWORKER_API_TOKEN"] = ""  # disable auth for testing

_TMP = Path(tempfile.mkdtemp(prefix="kdna-w11-e2e-"))
os.environ["COWORKER_LIBRARY_DIR"] = str(_TMP / "library")
os.environ.pop("COWORKER_LIBRARY_ONESHOT_IDLE_DAYS", None)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kdna-work"))

from coworker.tools import kdna_core  # noqa: E402
from coworker.tools.kdna_library import (  # noqa: E402
    ASSETS_DIR,
    HIGH_FREQ_USE_THRESHOLD,
    KdnaLibrary,
    TRASH_DIR,
)

DOMAINS = ["code-review", "content-review", "weekly-report", "defect-triage", "email-triage"]
PER = 200  # 200 × 5 = 1000 assets

#: The five facets the archive exposes, in the order the report prints them.
FACETS = ("domain", "time", "frequency", "source", "soul")

#: Timed repetitions. 20 × 5 facets = 100 samples per run, which is what makes the
#: p90 tier meaningful: `KDNA_W11_FACET_FAULT_EVERY=3` slows ~33 of them, and a third
#: of the calls going slow is a regression while one hiccup is not.
FACET_REPS = int(os.environ.get("KDNA_W11_FACET_REPS") or 20)


def _build(tmp: Path, asset_id: str, title: str, *, keywords, asset_type="domain"):
    out = tmp / f"src-{asset_id.replace(':', '.')}.kdna"
    kdna_core.create(
        asset_id=asset_id,
        title=title,
        version="0.1.0",
        asset_type=asset_type,
        axioms=[{"one_sentence": "公理", "full_statement": "公理的完整陈述。"}],
        highest_question="问题?",
        boundaries=["边界"],
        summary=f"{title} 摘要",
        keywords=keywords,
        out=out,
    )
    return str(out)


def _backdate(lib: KdnaLibrary, asset_id: str, days: int) -> None:
    import json as _json

    data = _json.loads(lib.index_path.read_text(encoding="utf-8"))
    old = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    for e in data["assets"]:
        if e["asset_id"] == asset_id:
            e["added_at"] = old
    lib._write_index(data)


def main() -> int:
    src_tmp = Path(tempfile.mkdtemp(prefix="w11-src-"))
    lib = KdnaLibrary()

    # ---- gate 1: 1000-asset scale, facet < 100 ms worst --------------------
    t0 = time.perf_counter()
    for domain in DOMAINS:
        for i in range(PER):
            lib.install(
                _build(src_tmp, f"kdna:w11:{domain}:{i:03d}", f"{domain} 判断 {i:03d}",
                       keywords=[f"{domain}-topic", f"kw-{domain}-{i:03d}"]),
                source="official-pack",
            )
    build_s = time.perf_counter() - t0
    assert lib.status()["asset_count"] == 1000, lib.status()["asset_count"]

    # Measurement protocol (2026-09-21, C10 补 — the facet path, same 口径 as
    # `verify_library_scale.py`). What this gate guards is "1000 assets keep facet
    # browsing responsive on a normal machine". It used to take ONE wall-clock sample
    # per facet and compare the worst of those five numbers to a 100ms line, so a
    # single scheduling hiccup on this shared Mac (the CI `visual` job and a local GUI
    # rehearsal compete for the same CPU) turned the gate red with no regression:
    # run 35562869172 measured `{'domain': 31.0, 'time': 29.8, 'frequency': 42.5,
    # 'source': 43.3, 'soul': 121.5}` — four facets a third of the budget and one
    # outlier — and died on `worst 121.5ms exceeds the 100ms red line`.
    #
    # So the judgement is now, in this order:
    #   * COUNTED INVARIANTS FIRST. A facet whose members no longer partition the whole
    #     index is the regression the timing was proxying for ("it got slow because it
    #     stopped being an in-memory filter"), and a count says so exactly instead of
    #     approximately. Each partition facet must cover all 1000 assets exactly once,
    #     `frequency` must rank all 1000, and `soul` must hold exactly the soul rows.
    #   * THEN the wall-clock, three tiers over ONE pinned protocol:
    #       - WARM-UP — two discarded passes per facet (JIT, page cache, index load);
    #       - MEASURE — FACET_REPS × 5 timed calls, printing median / p90 / worst;
    #       - JUDGE — `median < 100ms` (the budget), `p90 < 100ms` (tail guard: a third
    #         of the calls going slow is a regression, one hiccup is not) and
    #         `worst < 1000ms` (hang guard: a call that never comes back must fail).
    #   * AND a same-run ratio (facet median / raw-index median, both sampled in the same
    #     loop). It is PRINTED and quoted in every failure text, not asserted: it is the
    #     number that tells a red apart — the whole machine being slow leaves the ratio
    #     near its usual ~1, while a facet regression drives it up. The judgement stays
    #     absolute on purpose, matching `verify_library_scale.py`; a machine slow enough
    #     to push the facet median past 100ms is still a red, and the ratio in that
    #     message is the evidence for whether it was the machine.
    # Negative controls (inert by default):
    #   * `KDNA_W11_FACET_FAULT_MS` — sleep that long inside EVERY timed call (proves
    #     the median tier);
    #   * `KDNA_W11_FACET_FAULT_EVERY=N` — inject only on every Nth timed call (proves
    #     the p90 tier: with N=3 about a third of the samples slow down, the median
    #     stays put and p90 must go red); `_EVERY` with no `_MS` does nothing;
    #   * `KDNA_W11_FACET_FAULT_EVERY=100` with a `_MS` above 1000 — one single hang,
    #     which leaves median and p90 green and must trip the worst/hang guard.
    fault_ms = float(os.environ.get("KDNA_W11_FACET_FAULT_MS") or 0)
    fault_every = int(os.environ.get("KDNA_W11_FACET_FAULT_EVERY") or 0)
    for facet in FACETS:  # warm-up (discarded)
        for _ in range(2):
            assert lib.facets(facet)["ok"]

    calls: list[str] = []
    for _ in range(FACET_REPS):
        calls.extend(FACETS)
    timings: list[float] = []
    baselines: list[float] = []
    payloads: dict[str, dict] = {}
    injected = 0
    for index, facet in enumerate(calls, start=1):
        # The same-run baseline is the raw index read every facet is derived from, taken
        # in the same loop so both see the same machine load.
        tb = time.perf_counter()
        lib.assets(include_disabled=True)
        baselines.append((time.perf_counter() - tb) * 1000.0)
        inject = bool(fault_ms) and (not fault_every or index % fault_every == 0)
        t0 = time.perf_counter()
        result = lib.facets(facet)
        if inject:
            injected += 1
            time.sleep(fault_ms / 1000)
        timings.append((time.perf_counter() - t0) * 1000.0)
        payloads[facet] = result
    for facet, result in payloads.items():
        assert result["ok"], result
    ordered = sorted(timings)
    median = statistics.median(timings)
    worst = max(timings)
    p90 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.9))]
    baseline_median = statistics.median(baselines)
    ratio = median / baseline_median if baseline_median else float("inf")
    # Per-facet medians (the shape the old gate printed) — the calls cycle through
    # FACETS, so each facet's samples are a stride slice of the timed list.
    per_facet = {
        facet: round(statistics.median(timings[FACETS.index(facet)::len(FACETS)]), 1)
        for facet in FACETS
    }
    print(
        f"· {len(timings)} timed facet calls at 1000 assets: median {median:.3f}ms, "
        f"p90 {p90:.3f}ms, worst {worst:.3f}ms (guards: median <100ms, p90 <100ms, "
        f"worst <1000ms); per-facet median {per_facet}; same-run baseline median "
        f"{baseline_median:.3f}ms → facet/baseline ratio {ratio:.2f}"
        + (f"; injected {injected} slow call(s)" if injected else "")
    )

    # -- counts first: every facet still partitions the whole index -------------
    f_all = lib.facets()
    assert f_all["ok"], f_all
    buckets = f_all["facets"]
    covered = {
        "domain": sum(len(v) for v in buckets["domain"].values()),
        "time": sum(len(v) for v in buckets["time"].values()),
        "source": sum(len(v) for v in buckets["source"].values()),
        "frequency": len(buckets["frequency"]),
        "soul": len(buckets["soul"]),
    }
    assert covered["domain"] == 1000, f"domain facet covers {covered['domain']} of 1000: {covered}"
    assert covered["time"] == 1000, f"time facet covers {covered['time']} of 1000: {covered}"
    assert covered["source"] == 1000, f"source facet covers {covered['source']} of 1000: {covered}"
    assert covered["frequency"] == 1000, (
        f"frequency facet ranks {covered['frequency']} of 1000: {covered}"
    )
    assert covered["soul"] == 0, (
        f"soul facet holds {covered['soul']} rows, but no asset here is soul: {covered}"
    )
    # A bucket set that no longer matches the index's own distinct values is a collapsed
    # facet, and it is a count, not a stopwatch reading. (`_build` gives every asset here
    # `asset_type="domain"`, so the expected set is derived from the entries rather than
    # hard-coded to DOMAINS.)
    entries_now = lib.assets(include_disabled=True)
    expected_domains = {e.get("domain") or "unknown" for e in entries_now}
    expected_sources = {e.get("source") or "unknown" for e in entries_now}
    assert set(buckets["domain"]) == expected_domains, (
        f"domain facet buckets {sorted(buckets['domain'])} != the index's distinct domains "
        f"{sorted(expected_domains)}"
    )
    assert set(buckets["source"]) == expected_sources, (
        f"source facet buckets {sorted(buckets['source'])} != the index's distinct sources "
        f"{sorted(expected_sources)}"
    )
    print(f"✓ facet counts: every partition facet covers all 1000 assets exactly once {covered}")

    assert median < 100, (
        f"facet median too slow at 1000 assets: {median:.2f}ms (<100ms budget; p90 "
        f"{p90:.2f}ms, worst {worst:.2f}ms, facet/baseline ratio {ratio:.2f}; per-facet "
        f"median {per_facet})"
    )
    assert p90 < 100, (
        f"facet p90 too slow at 1000 assets: {p90:.2f}ms (<100ms tail guard; a third of the "
        f"calls going slow is a regression, not jitter — median {median:.2f}ms, worst "
        f"{worst:.2f}ms, same-run baseline median {baseline_median:.3f}ms, facet/baseline "
        f"ratio {ratio:.2f}, per-facet median {per_facet})"
    )
    assert worst < 1000, (
        f"a facet call hung: {worst:.2f}ms (<1000ms hang guard; median {median:.2f}ms, p90 "
        f"{p90:.2f}ms, same-run baseline median {baseline_median:.3f}ms, facet/baseline ratio "
        f"{ratio:.2f}, per-facet median {per_facet})"
    )
    print(
        f"✓ 1000 assets built in {build_s:.1f}s; facet within all three guards "
        f"(median {median:.3f}ms < 100ms, p90 {p90:.3f}ms < 100ms, worst {worst:.3f}ms "
        f"< 1000ms)"
    )

    # ---- gate 2: five-facet correctness on a mixed-type library -------------
    lib2 = KdnaLibrary(_TMP / "library2")  # separate root — the facet gate is exact
    lib2.install(_build(src_tmp, "kdna:mix:os", "一次性", keywords=["once"]), lifecycle="one-shot")
    lib2.install(_build(src_tmp, "kdna:mix:soul", "灵魂", keywords=["soul"], asset_type="core"), lifecycle="soul")
    lib2.install(_build(src_tmp, "kdna:mix:mem", "记忆", keywords=["mem"]), lifecycle="memory-auto",
                 provenance={"kind": "memory", "context_ref": "s:1"})
    lib2.install(_build(src_tmp, "kdna:mix:user", "用户", keywords=["u"]))
    r = lib2.install(_build(src_tmp, "kdna:mix:hf", "高频", keywords=["hf"]), source="official-pack")
    for _ in range(HIGH_FREQ_USE_THRESHOLD):
        lib2.touch_usage(r["entry"]["asset_id"])
    f = lib2.facets()
    assert len(f["facets"]["soul"]) == 1 and f["facets"]["soul"][0]["asset_id"] == "kdna:mix:soul"
    assert set(f["facets"]["source"]) == {"official-pack", "local"}
    assert len(f["facets"]["time"]["today"]) == 5
    assert f["facets"]["frequency"][0]["asset_id"] == "kdna:mix:hf"
    os_asset = next(e for e in lib2.assets() if e["asset_id"] == "kdna:mix:os")
    assert os_asset["lifecycle"] == "one-shot"
    print("✓ five-facet correctness on a mixed-type library (five lifecycle values + five facets)")

    # ---- gate 3: one-shot clean → restore → reindex rebuild -----------------
    one = lib2.install(_build(src_tmp, "kdna:cr:os", "待清", keywords=["c"]), lifecycle="one-shot")
    aid = one["entry"]["asset_id"]
    assert lib2.clean(aid)["ok"] is True
    entry = next(e for e in lib2.assets() if e["asset_id"] == aid)
    assert entry["state"] == "cleaned" and entry["file"].startswith(f"{TRASH_DIR}/")
    assert (lib2.root / TRASH_DIR).is_dir()
    assert lib2.restore(aid)["ok"] is True
    entry = next(e for e in lib2.assets() if e["asset_id"] == aid)
    assert entry["state"] == "enabled" and (lib2.root / ASSETS_DIR / Path(entry["file"]).name).is_file()
    # reindex rebuild after a re-clean keeps the cleaned asset recoverable
    assert lib2.clean(aid)["ok"] is True
    rr = lib2.reindex()
    assert rr["ok"] and rr["rebuilt"] == 6
    cleaned = next(e for e in lib2.assets() if e["asset_id"] == aid)
    assert cleaned["state"] == "cleaned"
    assert lib2.restore(aid)["ok"] is True
    print("✓ one-shot clean → restore → reindex rebuild: cleaned asset stays recoverable")

    # ---- gate 4: soul anti-auto-modification negative control ----------------
    soul_id = "kdna:mix:soul"
    before = next(e for e in lib2.assets() if e["asset_id"] == soul_id)
    assert lib2.clean(soul_id, actor="automation")["ok"] is False
    assert lib2.set_lifecycle(soul_id, "one-shot", actor="automation")["ok"] is False
    after = next(e for e in lib2.assets() if e["asset_id"] == soul_id)
    assert after["lifecycle"] == before["lifecycle"] == "soul"
    assert after["state"] == "enabled"
    # the refusal is audited (.audit.log)
    log = (lib2.root / ".audit.log").read_text(encoding="utf-8")
    assert "soul" in log.lower(), "soul refusal must be audited"
    print("✓ soul anti-auto-modification: automation rejected + audit record present")

    print("\nALL W11 LIFECYCLE + FACET ARCHIVING E2E CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())

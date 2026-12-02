"""B2 deepening e2e — 100-asset scale readiness for C3.

C3's ~100-asset library must survive three things (TASK-QUEUE B2 深化):

  1. **<100 ms red line at 100 assets, with SAME-DOMAIN recommend priority**:
     when several assets in ONE domain match a query, the most relevant must
     rank first — not random / insertion order. Stress-tested with 100 real
     five-gate assets (20 × 5 domains).
  2. **Five query families spot-checked** — keyword / title / summary /
     domain-filtered / CJK bigram: a typical query from each family must put the
     CORRECT asset first.
  3. **recommend-hook output contract** for the goals 7th-element consumer
     (recommend_steering → set_steering_recommendations → bind_steering →
     decision audit): the recommendations list must carry asset_id/title/score,
     and the goals flow must bind and audit them.

Deterministic: fresh temp library per run (COWORKER_LIBRARY_DIR), no network.
"""

import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

os.environ["COWORKER_API_TOKEN"] = ""  # disable auth for testing

_TMP = Path(tempfile.mkdtemp(prefix="kdna-library-scale-e2e-"))
os.environ["COWORKER_LIBRARY_DIR"] = str(_TMP / "library")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kdna-work"))

from coworker.tools import kdna_core  # noqa: E402
from coworker.tools.kdna_library import ASSETS_DIR, INDEX_NAME, KdnaLibrary  # noqa: E402

DOMAINS = ["code-review", "content-review", "weekly-report", "defect-triage", "email-triage"]
PER = 20  # 20 × 5 = 100 assets


def asset_spec(domain: str, i: int) -> dict:
    """Crafted spec for asset i in `domain` (0-based). The special indices drive
    the five-family spot-checks and the same-domain priority test."""
    if i == 4:
        return {
            "title": f"{domain} 特定判断",
            "summary": f"该领域最具针对性的判断资产，覆盖 {domain} 的核心取舍。",
            "keywords": [f"{domain}-topic", f"{domain}-specific", "中文判断"],
        }
    if i == 9:
        return {
            "title": f"{domain} 判断 {i:02d}",
            "summary": "这个摘要包含一个独特短语：优先保护少数用户数据。",
            "keywords": [f"{domain}-topic", f"kw-{domain}-{i:02d}"],
        }
    if i == 12:
        return {
            "title": f"{domain} 判断 {i:02d}",
            "summary": f"第{i}号{domain}判断资产。",
            "keywords": [f"{domain}-topic", "中文判断"],
        }
    if domain == "defect-triage" and i == 15:
        return {
            "title": f"{domain} 判断 {i:02d}",
            "summary": f"第{i}号{domain}判断资产，聚焦数据一致性。",
            "keywords": [f"{domain}-topic", "数据一致性"],
        }
    return {
        "title": f"{domain} 判断 {i:02d}",
        "summary": f"第{i}号{domain}判断资产，覆盖 scenario-{i % 5}。",
        "keywords": [f"{domain}-topic", f"kw-{domain}-{i:02d}"],
    }


def make_assets(src_dir: Path) -> list[Path]:
    paths: list[Path] = []
    for domain in DOMAINS:
        for i in range(PER):
            spec = asset_spec(domain, i)
            out = src_dir / f"{domain}-{i:02d}.kdna"
            res = kdna_core.create(
                asset_id=f"kdna:e2e:scale:{domain}:{i:02d}",
                title=spec["title"],
                version="0.1.0",
                asset_type=domain,
                axioms=[{"one_sentence": f"{domain} 公理 {i:02d}",
                         "full_statement": f"{domain} 公理 {i:02d} 完整陈述。"}],
                highest_question=f"{domain} {i:02d} 是否成立?",
                boundaries=[f"{domain} 边界 {i:02d}"],
                summary=spec["summary"],
                keywords=spec["keywords"],
                language="zh",
                out=str(out),
            )
            assert res.get("ok"), res
            paths.append(Path(res["path"]))
    return paths


def main() -> int:
    src = _TMP / "src"
    src.mkdir(parents=True, exist_ok=True)
    assets = make_assets(src)
    N = len(assets)
    assert N == 100, f"expected 100 assets, got {N}"
    print(f"✓ created {N} five-gate assets (5 domains × {PER})")

    lib = KdnaLibrary()
    for p in assets:
        res = lib.install(str(p), source="e2e-scale")
        assert res["ok"], res
    assert lib.status()["index_health"] == "ok" and lib.status()["asset_count"] == 100
    entries = {p.name for p in lib.root.iterdir()}
    assert entries == {INDEX_NAME, ASSETS_DIR}, entries
    print("✓ installed 100 assets; layout pure")

    # -- 1. <100ms red line at 100 assets + same-domain priority ----------------- #
    queries = [
        ("kw-code-review-07", None),
        ("code-review-topic code-review-specific", None),
        ("中文判断", None),
        ("数据一致性", None),
        ("kw-email-triage-19", "email-triage"),
        ("kw-defect-triage-03", None),
    ]
    # Measurement protocol (2026-09-20, C7 second red; three-tier judgement after the adversarial
    # audit of the same day). The line this gate guards is "100 assets stay responsive on a normal
    # machine". It used to take the WORST of 36 wall-clock samples, and this runner is a shared Mac
    # (the CI `visual` job and a local GUI rehearsal compete for the same CPU), so one scheduling
    # hiccup turned the gate red with no regression at all: run 35514562885 failed at `110.49ms`
    # while a local harness ran on the same machine.
    #
    # Judging only the median (the first repair) was itself a RELAXATION — 17 of 36 samples could
    # be arbitrarily slow and the gate still passed (the audit measured `exit=0` with
    # `worst=203–213ms`). So the judgement is three tiers over ONE pinned protocol:
    #   * WARM-UP — two discarded passes per query (JIT, page cache, index load, first-touch IO);
    #   * MEASURE — the same 36 timed calls, printing median / p90 / worst;
    #   * JUDGE — `median < 100ms` (the budget), `p90 < 100ms` (tail guard: a third of the queries
    #     going slow is a regression, one hiccup is not) and `worst < 1000ms` (hang guard: a call
    #     that never comes back must fail, without calling a shared machine's 110ms jitter a defect).
    # Negative controls (inert by default):
    #   * `KDNA_SCALE_FAULT_MS` — sleep that long inside EVERY timed call (proves the median tier);
    #   * `KDNA_SCALE_FAULT_EVERY=N` — inject only on every Nth timed call (proves the p90 tier:
    #     with N=3 about a third of the 36 samples slow down, the median stays put and p90 must go
    #     red); `KDNA_SCALE_FAULT_EVERY` with no `_MS` does nothing.
    fault_ms = float(os.environ.get("KDNA_SCALE_FAULT_MS") or 0)
    fault_every = int(os.environ.get("KDNA_SCALE_FAULT_EVERY") or 0)
    for q, domain in queries:
        for _ in range(2):  # warm-up (discarded)
            lib.search(q=q, domain=domain)
            lib.recommend(q)
    calls: list[tuple[str, str, str | None]] = []
    for q, domain in queries:
        for _ in range(3):
            calls.append(("search", q, domain))
            calls.append(("recommend", q, domain))
    timings: list[float] = []
    injected = 0
    for index, (kind, q, domain) in enumerate(calls, start=1):
        inject = bool(fault_ms) and (not fault_every or index % fault_every == 0)
        t0 = time.perf_counter()
        if kind == "search":
            lib.search(q=q, domain=domain)
        else:
            lib.recommend(q)
        if inject:
            injected += 1
            time.sleep(fault_ms / 1000)
        timings.append((time.perf_counter() - t0) * 1000)
    ordered = sorted(timings)
    median = statistics.median(timings)
    worst = max(timings)
    p90 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.9))]
    print(
        f"· 36 timed calls at 100 assets: median {median:.3f}ms, p90 {p90:.3f}ms, "
        f"worst {worst:.3f}ms (guards: median <100ms, p90 <100ms, worst <1000ms"
        + (f"; injected {injected} slow call(s)" if injected else "")
        + ")"
    )
    assert median < 100, (
        f"search/recommend median too slow at 100 assets: {median:.2f}ms (<100ms budget; "
        f"p90 {p90:.2f}ms, worst {worst:.2f}ms)"
    )
    assert p90 < 100, (
        f"search/recommend p90 too slow at 100 assets: {p90:.2f}ms (<100ms tail guard; a third of "
        f"the queries going slow is a regression, not jitter — median {median:.2f}ms, "
        f"worst {worst:.2f}ms)"
    )
    assert worst < 1000, (
        f"search/recommend worst call hung: {worst:.2f}ms (<1000ms hang guard; median "
        f"{median:.2f}ms, p90 {p90:.2f}ms)"
    )
    print(
        f"✓ 100-asset search/recommend within all three guards "
        f"(median {median:.3f}ms < 100ms, p90 {p90:.3f}ms < 100ms, worst {worst:.3f}ms < 1000ms)"
    )

    # same-domain priority: several code-review assets match the topic, but the
    # ONE with the extra `code-review-specific` keyword + title must rank first.
    res = lib.recommend("code-review-topic code-review-specific")
    recs = res["recommendations"]
    top = recs[0]
    assert top["asset_id"] == "kdna:e2e:scale:code-review:04", (
        f"same-domain priority: top is {top['asset_id']}, expected code-review:04\n"
        + "; ".join(f"{r['asset_id']}({r['score']})" for r in recs[:5])
    )
    assert all(r["domain"] == "code-review" for r in recs[:5])  # same-domain tier first
    print("✓ same-domain recommend priority: code-review:04 (extra specific keyword) ranks first")

    # -- 2. five query families — top hit must be correct ------------------------ #
    checks = [
        ("keyword", "kw-code-review-07", "kdna:e2e:scale:code-review:07"),
        ("title", "code-review 特定", "kdna:e2e:scale:code-review:04"),
        ("summary", "优先保护少数用户数据", "kdna:e2e:scale:code-review:09"),
        ("cjk-bigram", "数据一致性", "kdna:e2e:scale:defect-triage:15"),
    ]
    for family, q, expect in checks:
        res = lib.search(q=q, limit=3)
        got = res[0]["asset_id"]
        assert got == expect, f"[{family}] query {q!r}: top {got}, expected {expect}"
        print(f"  ✓ {family:13} {q!r:30} → {got}")

    # domain-filtered family
    res = lib.search(q="defect-triage-specific", domain="defect-triage")
    assert res and all(r["domain"] == "defect-triage" for r in res)
    assert res[0]["asset_id"] == "kdna:e2e:scale:defect-triage:04"
    print(f"  ✓ {'domain-filter':13} {'defect-triage-specific'} (domain=defect-triage) → "
          f"defect-triage:04, all in-domain")

    # -- 3. recommend-hook output contract for the goals 7th-element consumer ---- #
    rec = lib.recommend("defect-triage-topic defect-triage-specific")
    assert rec["ok"] and rec["method"] == "keyword+usage" and rec["query"]
    assert isinstance(rec["recommendations"], list) and rec["recommendations"]
    for r in rec["recommendations"]:
        for field in ("asset_id", "title", "score", "keywords", "domain", "summary"):
            assert field in r, f"recommend entry missing {field}: {sorted(r)}"
        assert isinstance(r["asset_id"], str) and r["asset_id"].startswith("kdna:")
        assert isinstance(r["score"], int) and r["score"] >= 0
    # scores are non-increasing (priority ordering is the contract)
    scores = [r["score"] for r in rec["recommendations"]]
    assert scores == sorted(scores, reverse=True), f"recommend not priority-sorted: {scores}"
    print("✓ recommend output shape: ok/query/method/recommendations[].{asset_id,title,score,"
          "keywords,domain,summary}, priority-sorted")

    # the goals consumer flow: recommend_steering → set_steering_recommendations →
    # bind_steering_assets → decision audit
    from coworker.goals.core import GoalStore  # noqa: E402

    gws = _TMP / "goals-ws"
    gws.mkdir(parents=True, exist_ok=True)
    store = GoalStore(gws)
    created = store.create("verify scale", {
        "desired_end_state": "done", "verification_evidence": "a check passes",
    })
    assert created["ok"], created
    gid = created["goal"]["goal_id"]
    recs = lib.recommend("code-review-topic code-review-specific")["recommendations"]
    store.set_steering_recommendations(gid, recs, source="b2-recommend")
    steering = store.get(gid)["contract"]["steering_judgment"]
    assert steering["source"] == "b2-recommend"
    assert steering["recommendations"][0]["asset_id"] == "kdna:e2e:scale:code-review:04"
    bind = store.bind_steering_assets(
        gid, [{"asset_id": "kdna:e2e:scale:code-review:04", "governs": "合并与否的取舍"}]
    )
    assert bind["ok"]
    # a DONE goal materializes the decision audit naming the bound steering asset
    store.activate(gid)
    store.advance(gid, "EXECUTE", tool_calls=1)
    store.advance(gid, "VERIFY", evidence={"exit_code": 0})
    store.advance(gid, "REVIEW")
    store.advance(gid, "DONE", evidence={"exit_code": 0})
    da = store.get(gid)["decision_audit"]
    assert da["steering_judgments"][0]["asset_id"] == "kdna:e2e:scale:code-review:04", da
    print("✓ goals 7th-element flow: recommend → steering_judgment → bind → decision audit")

    print("\nALL LIBRARY-SCALE E2E CHECKS PASSED (100 assets)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

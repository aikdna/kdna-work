"""B2 deepening — search/recommend logic at 100-asset scale (synthetic index).

The e2e (verify_library_scale.py) builds 100 REAL five-gate assets; this unit test
covers the same search/recommend behavior with a synthetic 100-entry index so CI
gets scale coverage in milliseconds (no .kdna creation):

  * same-domain multi-asset recommend priority — the most relevant ranks first;
  * five query families (keyword / title / summary / domain-filtered / CJK bigram)
    with the top hit correct;
  * recommend output contract for the goals 7th-element consumer — every entry
    carries asset_id/title/score, priority-sorted.
"""

from __future__ import annotations

import json

from coworker.tools.kdna_library import INDEX_NAME, KdnaLibrary

DOMAINS = ["code-review", "content-review", "weekly-report", "defect-triage", "email-triage"]
PER = 20


def _spec(domain: str, i: int) -> dict:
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


def _seed(lib: KdnaLibrary) -> None:
    """Write a synthetic 100-entry index (the same shape install() produces)."""
    lib.assets_dir.mkdir(parents=True, exist_ok=True)
    entries = []
    for domain in DOMAINS:
        for i in range(PER):
            s = _spec(domain, i)
            entries.append({
                "asset_id": f"kdna:e2e:scale:{domain}:{i:02d}",
                "version": "0.1.0",
                "title": s["title"],
                "summary": s["summary"],
                "domain": domain,
                "language": "zh",
                "license": "Apache-2.0",
                "keywords": s["keywords"],
                "file": f"assets/x-{domain}-{i:02d}.kdna",
                "size_bytes": 1,
                "sha256": "sha256:0",
                "source": "synthetic",
                "added_at": "2026-08-05T00:00:00+00:00",
                "state": "enabled",
            })
    lib._write_index({"schema_version": 1, "updated_at": "now", "assets": entries})


def _lib(tmp_path) -> KdnaLibrary:
    lib = KdnaLibrary(tmp_path / "library")
    _seed(lib)
    assert lib.status()["asset_count"] == 100
    return lib


def test_same_domain_priority(tmp_path):
    lib = _lib(tmp_path)
    recs = lib.recommend("code-review-topic code-review-specific")["recommendations"]
    top = recs[0]
    assert top["asset_id"] == "kdna:e2e:scale:code-review:04", (
        "; ".join(f"{r['asset_id']}({r['score']})" for r in recs[:5])
    )
    # the same-domain tier is first (the whole domain beats the off-domain stragglers)
    assert all(r["domain"] == "code-review" for r in recs[:5])


def test_five_query_families_top_hit(tmp_path):
    lib = _lib(tmp_path)
    cases = [
        ("keyword", "kw-code-review-07", "kdna:e2e:scale:code-review:07"),
        ("title", "code-review 特定", "kdna:e2e:scale:code-review:04"),
        ("summary", "优先保护少数用户数据", "kdna:e2e:scale:code-review:09"),
        ("cjk-bigram", "数据一致性", "kdna:e2e:scale:defect-triage:15"),
    ]
    for family, q, expect in cases:
        got = lib.search(q=q, limit=3)[0]["asset_id"]
        assert got == expect, f"[{family}] {q!r}: top {got}, expected {expect}"
    # domain-filtered family
    res = lib.search(q="defect-triage-specific", domain="defect-triage")
    assert res and all(r["domain"] == "defect-triage" for r in res)
    assert res[0]["asset_id"] == "kdna:e2e:scale:defect-triage:04"


def test_recommend_output_contract(tmp_path):
    lib = _lib(tmp_path)
    rec = lib.recommend("defect-triage-topic defect-triage-specific")
    assert rec["ok"] and rec["method"] == "keyword+usage" and rec["query"]
    assert isinstance(rec["recommendations"], list) and rec["recommendations"]
    for r in rec["recommendations"]:
        for field in ("asset_id", "title", "score", "keywords", "domain", "summary"):
            assert field in r, f"missing {field}: {sorted(r)}"
        assert isinstance(r["score"], int) and r["score"] >= 0
    scores = [r["score"] for r in rec["recommendations"]]
    assert scores == sorted(scores, reverse=True), f"not priority-sorted: {scores}"


def test_empty_and_missing_match(tmp_path):
    lib = _lib(tmp_path)
    assert lib.search(q="完全不存在的内容") == []
    assert lib.search(q="", limit=5)  # empty query returns top entries

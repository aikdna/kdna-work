"""B7 — OPTIONAL live web-search smoke (explicit opt-in, never on the default CI path).

Runs the research pipeline against the REAL keyless web (ddgs default provider)
with the same assertions the deterministic e2e
(`verify_b7_research_pipeline.py`) makes. Network-dependent by design: engines
behind the ddgs rotation (Google/Yahoo among them) have repeatedly timed out in
CI, which is why this smoke is gated — it must never block the main CI.

Opt-in: run explicitly with LIVE_WEB=1 (`LIVE_WEB=1 python3 e2e-workspace/verify_b7_research_live.py`),
or via the `live_web` workflow_dispatch input in .github/workflows/ci.yml
(non-blocking job). Without the gate it exits 0 with SKIPPED.
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ["COWORKER_API_TOKEN"] = ""
os.environ["COWORKER_LIBRARY_DIR"] = str(Path(tempfile.mkdtemp(prefix="b7-live-")) / "library")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kdna-work"))

from coworker.tools import kdna_core  # noqa: E402
from coworker.tools.kdna_library import KdnaLibrary  # noqa: E402
from coworker.web import make_research_tool  # noqa: E402


def main() -> int:
    if os.environ.get("LIVE_WEB") != "1":
        print("SKIPPED: LIVE_WEB=1 not set — opt-in live web-search smoke, not on the "
              "default CI path")
        return 0

    tool = make_research_tool()

    # ---- 1 + 2: real query → digest + sources, compact tier -----------------
    out = tool("Playwright connect_over_cdp browser automation", max_results=3)
    if "error" in out and "no sources fetched" in out.get("error", ""):
        print("SKIPPED: network unavailable (no sources fetched) — no fabricated pass")
        return 0
    assert not out.get("error"), out
    assert out["sources"], "sources must be non-empty"
    assert out["digest"], "digest must be non-empty"
    for s in out["sources"]:
        assert s["url"].startswith("http"), s
    dt = out["digest_tokens"]
    assert dt <= 1200, f"digest {dt} tokens exceeds the ≤1200 compact tier"
    print(f"✓ real query → {len(out['sources'])} sources, {len(out['digest'])} digest "
          f"lines, {dt} tokens (≤1200 compact tier); raw {out['raw_tokens']} tokens")

    # ---- 3: quarantine marker on a web-derived kdna asset -------------------
    tmp = Path(tempfile.mkdtemp(prefix="b7-q-"))
    src = tmp / "web-capture.kdna"
    res = kdna_core.create(
        asset_id="kdna:b7:live:1",
        title="网页结论",
        version="0.1.0",
        asset_type="domain",
        axioms=[{"one_sentence": "公理", "full_statement": "陈述。"}],
        highest_question="?",
        boundaries=[],
        summary="来自网页的未审验结论",
        keywords=["web"],
        out=src,
        quarantine={
            "reason": "unverified web content",
            "source_url": out["sources"][0]["url"],
            "fetched_at": out["sources"][0]["fetched_at"],
        },
    )
    assert res.get("ok") is True, res
    lib = KdnaLibrary()
    installed = lib.install(str(src))
    assert installed["ok"] is True, installed
    entry = installed["entry"]
    assert entry["quarantine"] and entry["quarantine"]["reason"] == "unverified web content"
    assert entry["quarantine"]["source_url"].startswith("http")
    # discoverable through the library index
    found = next(e for e in lib.assets() if e["asset_id"] == "kdna:b7:live:1")
    assert found["quarantine"]["reason"] == "unverified web content"
    print("✓ web-derived asset carries the quarantine marker through the library index")

    print("\nALL B7 LIVE WEB-SEARCH SMOKE CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())

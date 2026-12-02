"""B2 E2E — judgment library: pure .kdna + JSON index at the 20-asset scale.

Acceptance walked here:
  1. 20 assets (10 domains × distinct keywords, created through the real
     five-gate pipeline) install into the library — layout stays PURE
     (library.json + assets/*.kdna, nothing else — what Drive carries as-is);
  2. domain/keyword retrieval at < 100 ms (max of 12 timed queries asserted);
  3. corrupt the index the way a sync conflict would → status reports corrupt →
     reindex rebuilds from the files and search works again;
  4. the contract-7th-element recommend hook returns ranked whole-library hits;
  5. the same flows over the real REST surface (TestClient).

Deterministic: fresh temp library per run (COWORKER_LIBRARY_DIR), no network.
"""

import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

os.environ["COWORKER_API_TOKEN"] = ""  # disable auth for testing

_TMP = Path(tempfile.mkdtemp(prefix="kdna-library-e2e-"))
os.environ["COWORKER_LIBRARY_DIR"] = str(_TMP / "library")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kdna-work"))

from coworker.tools import kdna_core  # noqa: E402
from coworker.tools.kdna_library import ASSETS_DIR, INDEX_NAME, KdnaLibrary  # noqa: E402

DOMAINS = ["style", "domain", "role", "process", "review"]
N = 20


def make_assets(src_dir: Path) -> list[Path]:
    paths: list[Path] = []
    for i in range(N):
        domain = DOMAINS[i % len(DOMAINS)]
        out = src_dir / f"asset-{i:02d}.kdna"
        res = kdna_core.create(
            asset_id=f"kdna:e2e:lib-{i:02d}",
            title=f"库测试判断 {i:02d}",
            version="0.1.0",
            asset_type=domain,
            axioms=[{"one_sentence": f"公理{i:02d}", "full_statement": f"公理{i:02d}完整陈述。"}],
            highest_question=f"判断{i:02d}是否成立?",
            boundaries=[f"边界{i:02d}"],
            summary=f"第{i:02d}号测试判断资产，覆盖场景 scenario-{i % 5}",
            keywords=[f"kw-{i:02d}", f"scenario-{i % 5}", "判断库"],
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
    print(f"✓ created {N} five-gate assets")

    lib = KdnaLibrary()

    # 1. install all 20
    for p in assets:
        res = lib.install(str(p), source="e2e")
        assert res["ok"], res
    st = lib.status()
    assert st["index_health"] == "ok" and st["asset_count"] == N, st
    # layout purity: nothing but library.json + assets/*.kdna
    entries = {p.name for p in lib.root.iterdir()}
    assert entries == {INDEX_NAME, ASSETS_DIR}, entries
    assert all(p.suffix == ".kdna" for p in (lib.root / ASSETS_DIR).iterdir())
    print(f"✓ installed {N} assets; layout pure ({INDEX_NAME} + {ASSETS_DIR}/*.kdna)")

    # 2. retrieval latency at the 20-asset scale (< 100 ms acceptance)
    queries = [
        ("kw-03", None),
        ("判断库", None),
        ("scenario-2", None),
        ("库测试判断 11", None),
        ("不存在命中词", None),
        ("kw-19", "style"),
    ]
    timings: list[float] = []
    for q, domain in queries:
        for _ in range(2):  # twice per query: cold + warm
            t0 = time.perf_counter()
            lib.search(q=q, domain=domain)
            timings.append((time.perf_counter() - t0) * 1000)
    worst = max(timings)
    assert worst < 100, f"search too slow: {worst:.2f}ms (acceptance <100ms)"
    print(
        f"✓ 12 searches at 20 assets: median {statistics.median(timings):.3f}ms, "
        f"worst {worst:.3f}ms (<100ms acceptance)"
    )

    # 3. search correctness at scale
    res = lib.search(q="kw-07")
    assert [r["asset_id"] for r in res] == ["kdna:e2e:lib-07"], res
    res = lib.search(q="判断库", domain="style")
    assert len(res) == N // len(DOMAINS) and all(r["domain"] == "style" for r in res)
    print("✓ keyword + domain retrieval correct at scale")

    # 4. recommend — the contract-7th-element hook. The scenario-3 tier (4 assets)
    # must rank ABOVE the rest (every asset shares the 判断库 keyword, so the
    # scenario token is what separates them).
    rec = lib.recommend("scenario-3 的判断")
    assert rec["ok"] and rec["recommendations"]
    n_tier = N // 5
    top = rec["recommendations"][:n_tier]
    rest = rec["recommendations"][n_tier:]
    assert all("scenario-3" in (r.get("keywords") or []) for r in top), top
    assert all("scenario-3" not in (r.get("keywords") or []) for r in rest), rest
    print(f"✓ recommend hook: scenario-3 tier ({n_tier}) ranked above the rest")

    # 5. corrupt index → detected → rebuild → search again
    lib.index_path.write_text('{"torn": ', encoding="utf-8")  # sync-conflict style
    assert lib.status()["index_health"] == "corrupt"
    rebuilt = lib.reindex()
    assert rebuilt["ok"] and rebuilt["rebuilt"] == N, rebuilt
    assert lib.status()["index_health"] == "ok"
    assert [r["asset_id"] for r in lib.search(q="kw-07")] == ["kdna:e2e:lib-07"]
    print("✓ corrupt index detected → reindex rebuilt 20/20 → search works")

    # 6. the same surface over REST
    from fastapi.testclient import TestClient  # noqa: E402
    from coworker.server.app import create_app  # noqa: E402
    from coworker.server.manager import SessionManager  # noqa: E402

    manager = SessionManager(workspace=str(_TMP / "ws"))
    client = TestClient(create_app(manager))

    r = client.get("/v1/library/status")
    assert r.json()["asset_count"] == N
    r = client.get("/v1/library/search", params={"q": "kw-11"})
    assert [x["asset_id"] for x in r.json()["results"]] == ["kdna:e2e:lib-11"]
    r = client.get("/v1/library/recommend", params={"q": "scenario-1"})
    assert r.json()["ok"] and r.json()["recommendations"]
    # install over REST: a fresh asset, then uninstall
    extra = kdna_core.create(
        asset_id="kdna:e2e:rest-extra",
        title="REST 安装测试",
        axioms=[{"one_sentence": "x"}],
        keywords=["rest"],
        language="zh",
        out=str(src / "rest-extra.kdna"),
    )
    r = client.post("/v1/library/install", json={"asset": extra["path"], "source": "e2e-rest"})
    assert r.json()["ok"], r.json()
    assert client.get("/v1/library/status").json()["asset_count"] == N + 1
    r = client.post("/v1/library/state", json={"asset_id": "kdna:e2e:rest-extra", "state": "disabled"})
    assert r.json()["ok"]
    r = client.post("/v1/library/uninstall", json={"asset_id": "kdna:e2e:rest-extra"})
    assert r.json()["ok"]
    assert client.get("/v1/library/status").json()["asset_count"] == N
    print("✓ REST surface: status/search/recommend/install/state/uninstall")

    print("\nALL LIBRARY E2E CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())

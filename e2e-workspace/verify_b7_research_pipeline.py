"""B7 — research pipeline e2e (deterministic, zero external network).

1. A research query → a compact digest + sources (the compound tool composes the
   web layer: fixed-query local search fixture → guarded fetch → distill).
2. Compact tier measured: digest_tokens ≤ 1200 (the ~1k minimal-philosophy budget).
3. Quarantine marker: a web-derived kdna asset carries manifest quarantine metadata
   and it reaches the library index entry (discoverable, auditable).

The search leg is the deterministic local fixture in
``fixtures/b7_research_fixture.py`` (fixed query → fixed result set); the fetch
leg is the REAL guarded ``web_fetch`` (address guard, pinning, HTML→text) served
by a stubbed httpx transport — no DNS, no sockets, nothing leaves the machine.
The original live-search run of this e2e (the ddgs keyless default rotates
engines incl. Google/Yahoo, which timed out and blocked CI repeatedly) is kept
as the explicit opt-in smoke: ``e2e-workspace/verify_b7_research_live.py``
(LIVE_WEB=1, never on the default CI path).
"""

import importlib.util
import os
import sys
import tempfile
from pathlib import Path

os.environ["COWORKER_API_TOKEN"] = ""
os.environ["COWORKER_LIBRARY_DIR"] = str(Path(tempfile.mkdtemp(prefix="b7-e2e-")) / "library")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kdna-work"))

import httpx  # noqa: E402

import coworker.web.guard as guard  # noqa: E402
from coworker.secrets import SecretStore  # noqa: E402
from coworker.tools import kdna_core  # noqa: E402
from coworker.tools.kdna_library import KdnaLibrary  # noqa: E402
from coworker.web import (  # noqa: E402
    make_research_tool,
    make_web_fetch_tool,
    make_web_search_tool,
)

_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "b7_research_fixture.py"


def _load_fixture():
    spec = importlib.util.spec_from_file_location("b7_research_fixture", _FIXTURE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    fx = _load_fixture()
    real_httpx_client = httpx.Client
    orig_getaddrinfo = guard.socket.getaddrinfo

    def _fixture_client(**kw):
        class _FixtureTransport(httpx.BaseTransport):
            def handle_request(self, request):
                # DNS pinning (web.guard._pinned) rewrites request.url to the
                # vetted literal address; the logical host survives in the
                # Host header — match pages on the logical host + path.
                host = (request.headers.get("host") or request.url.host or "").split(":")[0]
                page = fx.page_for(host, request.url.path)
                if page is None:
                    return httpx.Response(
                        503, content=b"b7 fixture: unexpected request", request=request
                    )
                status, ctype, body = page
                return httpx.Response(
                    status, headers={"content-type": ctype}, content=body, request=request
                )

        kw["transport"] = _FixtureTransport()
        return real_httpx_client(**kw)

    # Fresh empty secret store: the BYO browser-run fallback is guaranteed
    # absent, so the fetch leg behaves identically on every machine.
    secrets = SecretStore(
        str(Path(tempfile.mkdtemp(prefix="b7-e2e-sec-")) / "secrets.json")
    )

    try:
        httpx.Client = _fixture_client
        # Fail-closed DNS: only the fixture hostname "resolves"; a fetch of
        # anything else raises instead of touching real DNS.
        guard.socket.getaddrinfo = fx.fixture_resolve

        search = make_web_search_tool(provider=fx.FixtureSearchProvider())
        fetch = make_web_fetch_tool(secrets)
        tool = make_research_tool(search_tool=search, fetch_tool=fetch)

        # ---- 1 + 2: fixed query → digest + sources, compact tier ---------------
        out = tool(fx.QUERY, max_results=3)
        assert not out.get("error"), out
        assert out["sources"], "sources must be non-empty"
        assert out["digest"], "digest must be non-empty"
        for s in out["sources"]:
            assert s["url"].startswith("http"), s
        dt = out["digest_tokens"]
        assert dt <= 1200, f"digest {dt} tokens exceeds the ≤1200 compact tier"
        print(f"✓ fixed query → {len(out['sources'])} sources, {len(out['digest'])} digest "
              f"lines, {dt} tokens (≤1200 compact tier); raw {out['raw_tokens']} tokens")

        # Fixture-exact shapes (additive; the assertions above are unchanged):
        # the unreachable source must land in the per-source error list, not be
        # swallowed, and script/style noise must not leak through the guarded
        # fetch into the digest.
        assert [s["url"] for s in out["sources"]] == [
            fx.RESULTS[0]["url"],
            fx.RESULTS[1]["url"],
        ], out
        assert [e["url"] for e in out["errors"]] == [fx.RESULTS[2]["url"]], out
        assert all(e["reason"].startswith("fetch failed") for e in out["errors"]), out
        assert "must never reach the digest" not in "\n".join(out["digest"]), out["digest"]
        print("✓ fetch failure listed per-source; script noise stripped by the guarded fetch")

        # ---- 3: quarantine marker on a web-derived kdna asset -------------------
        tmp = Path(tempfile.mkdtemp(prefix="b7-q-"))
        src = tmp / "web-capture.kdna"
        res = kdna_core.create(
            asset_id="kdna:b7:web:1",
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
        found = next(e for e in lib.assets() if e["asset_id"] == "kdna:b7:web:1")
        assert found["quarantine"]["reason"] == "unverified web content"
        print("✓ web-derived asset carries the quarantine marker through the library index")

        print("\nALL B7 RESEARCH PIPELINE E2E CHECKS PASSED")
        return 0
    finally:
        httpx.Client = real_httpx_client
        guard.socket.getaddrinfo = orig_getaddrinfo


if __name__ == "__main__":
    sys.exit(main())

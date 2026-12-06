"""Lightweight pre-cleanup vs post-cleanup ablation measurements for Work v0.1.8.

Quantifies concrete latency & false-positive gains from:
  1. Persistent CLI ``--session`` pool vs cold per-call Node subprocesses.
  2. Bounded concurrent URL fetching vs serial fetch loop.
  3. Scoped ``_NAMED_TITLE`` regex vs legacy catch-all ``《...》`` false-positive rate.
  4. All-provider intermediate-step low-thinking config (while main replies never
     default to ``low``).
"""

from __future__ import annotations

import http.server
import os
import re
import socketserver
import statistics
import threading
import time
from pathlib import Path
from typing import Any

from coworker import call_params as _call_params
from coworker import decision_review as _decision_review
from coworker.providers.anthropic_provider import AnthropicProvider
from coworker.providers.gemini_provider import GeminiProvider
from coworker.tools import kdna_native
from coworker.tools.kdna_library import KdnaLibrary
from coworker.web import research as _web_research

from .assets_builder import build_benchmark_library

# Legacy pre-cleanup _NAMED_TITLE regex from v0.1.5 / v0.1.7 that fired on ANY
# Chinese book/document/spec title enclosed in 《...》.
_LEGACY_NAMED_TITLE_RE = re.compile(r"《([^《》\n]{2,40})》")


def _ablate_cli_session_pool(library_root: Path) -> dict[str, Any]:
    built = build_benchmark_library(library_root, include_protected=False)
    lib: KdnaLibrary = built["library"]
    assets = built["assets"]
    wp_entry = assets.get("asset:kdna-whitepaper") or assets["bench.release.gate"]
    wp_id, wp_ver = wp_entry["asset_id"], wp_entry["version"]
    rg_entry = assets["bench.release.gate"]
    rg_id, rg_ver = rg_entry["asset_id"], rg_entry["version"]

    # 1) Cold one-shot subprocess path (pre-cleanup behavior)
    kdna_native.close_read_sessions()
    os.environ["COWORKER_KDNA_DISABLE_SESSION_POOL"] = "1"
    cold_ms: list[float] = []
    try:
        for aid, ver in ((wp_id, wp_ver), (wp_id, wp_ver), (rg_id, rg_ver), (rg_id, rg_ver)):
            t0 = time.perf_counter()
            res = lib.native_read(aid, ver, mode="catalog")
            elapsed = (time.perf_counter() - t0) * 1000.0
            if not res.get("ok"):
                raise RuntimeError(f"cold native_read failed for {aid}: {res}")
            cold_ms.append(round(elapsed, 2))
    finally:
        os.environ.pop("COWORKER_KDNA_DISABLE_SESSION_POOL", None)

    # 2) Warm persistent --session pool path (post-cleanup v0.1.8 behavior)
    kdna_native.close_read_sessions()
    warm_first_ms: list[float] = []
    warm_steady_ms: list[float] = []
    for aid, ver in ((wp_id, wp_ver), (rg_id, rg_ver)):
        t0 = time.perf_counter()
        res1 = lib.native_read(aid, ver, mode="catalog")
        t1 = (time.perf_counter() - t0) * 1000.0
        if not res1.get("ok"):
            raise RuntimeError(f"warm first native_read failed for {aid}: {res1}")
        warm_first_ms.append(round(t1, 2))

        for _ in range(2):
            t2 = time.perf_counter()
            res2 = lib.native_read(aid, ver, mode="catalog")
            t3 = (time.perf_counter() - t2) * 1000.0
            if not res2.get("ok"):
                raise RuntimeError(f"warm steady native_read failed for {aid}: {res2}")
            warm_steady_ms.append(round(t3, 2))
    kdna_native.close_read_sessions()

    cold_med = round(statistics.median(cold_ms), 2)
    warm_med = round(statistics.median(warm_steady_ms), 2)
    speedup = round(cold_med / max(warm_med, 0.1), 2)
    return {
        "cold_subprocess_samples_ms": cold_ms,
        "cold_median_ms": cold_med,
        "warm_first_spawn_samples_ms": warm_first_ms,
        "warm_session_steady_samples_ms": warm_steady_ms,
        "warm_steady_median_ms": warm_med,
        "steady_speedup_x": speedup,
    }


def _ablate_web_research_concurrency() -> dict[str, Any]:
    delay_s = 0.20

    class _SlowHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            time.sleep(delay_s)
            body = f"<html><head><title>Doc {self.path}</title></head><body><p>Body {self.path}</p></body></html>".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    class _ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    server = _ThreadedServer(("127.0.0.1", 0), _SlowHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        rows = [
            {"url": f"http://127.0.0.1:{port}/doc-{i}", "title": f"Doc {i}", "snippet": f"Snippet {i}"}
            for i in range(5)
        ]

        def _fetch(url: str) -> dict[str, Any]:
            import urllib.request

            with urllib.request.urlopen(url, timeout=5) as resp:
                html = resp.read().decode("utf-8")
            return {"ok": True, "url": url, "text": html, "title": url}

        t0 = time.perf_counter()
        serial_results = [_fetch(r["url"]) for r in rows]
        serial_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        research_fn = _web_research.make_research_tool(
            secrets=None,
            search_tool=lambda query, max_results=5: {"results": rows[:max_results]},
            fetch_tool=lambda url: _fetch(url),
        )
        t1 = time.perf_counter()
        res = research_fn("ablation concurrency", max_results=5)
        concurrent_ms = round((time.perf_counter() - t1) * 1000.0, 2)
        fetched_urls = [s.get("url") for s in (res.get("sources") or [])]
        order_preserved = fetched_urls == [r["url"] for r in serial_results]
    finally:
        server.shutdown()
        server.server_close()

    return {
        "urls": 5,
        "simulated_per_url_delay_ms": int(delay_s * 1000),
        "serial_ms": serial_ms,
        "concurrent_ms": concurrent_ms,
        "speedup_x": round(serial_ms / max(concurrent_ms, 0.1), 2),
        "deterministic_order_preserved": order_preserved,
    }


def _ablate_named_title_false_positives() -> dict[str, Any]:
    samples = [
        "本报告依据《KDNA 协议白皮书 2.1.0》的核心判断编写，明确给出边界与引用核验。",
        "详见《生产发布与故障处置门禁规范》中的 j:no-unverified-prod-push 条款。",
        "审计依据《企业采购与预算风控审计准则》与《Q4 基础设施采购审计报告》交叉复核。",
        "请参考《跨端消费行为契约》与《软件发布合规指南》完成上线前最终审批。",
        "团队已按照《数据安全管理手册》对配置中的敏感令牌做了脱敏处理。",
        "本次架构评审同时对照《创业敏捷速度优先架构立场》与《强监管金融支付合规上线标准》。",
    ]
    legacy_hits = 0
    post_hits = 0
    details: list[dict[str, Any]] = []
    for text in samples:
        legacy_matches = _LEGACY_NAMED_TITLE_RE.findall(text)
        post_matches: list[str] = []
        if _decision_review._VENUE_OR_EXHIBITION_CONTEXT.search(text):
            post_matches = [
                title
                for title in _decision_review._NAMED_TITLE.findall(text)
                if not _decision_review._NON_VENUE_TITLE_SUFFIX.search(title.strip())
            ]
        legacy_hits += int(bool(legacy_matches))
        post_hits += int(bool(post_matches))
        details.append({
            "legacy_false_positives": legacy_matches,
            "post_cleanup_unquoted_named_claims": post_matches,
        })
    return {
        "sample_count": len(samples),
        "pre_cleanup_false_positive_docs": legacy_hits,
        "pre_cleanup_false_positive_rate": round(legacy_hits / len(samples), 4),
        "post_cleanup_false_positive_docs": post_hits,
        "post_cleanup_false_positive_rate": round(post_hits / len(samples), 4),
        "details": details,
    }


def _ablate_intermediate_thinking_policy() -> dict[str, Any]:
    ap = AnthropicProvider(api_key="test-placeholder", thinking_budget=8192)
    main_kwargs = ap._request_kwargs(
        model="claude-sonnet-4-5",
        messages=[{"role": "user", "content": "hi"}],
        tools=None,
        settings={},
    )
    inter_kwargs = ap._request_kwargs(
        model="claude-sonnet-4-5",
        messages=[{"role": "user", "content": "review json"}],
        tools=None,
        settings=_call_params.intermediate_low_thinking_settings(provider="anthropic:claude-sonnet-4-5"),
    )
    gp = GeminiProvider(api_key="test-placeholder")
    g_main = gp._request_kwargs(
        model="gemini-3-flash-preview",
        messages=[{"role": "user", "content": "hi"}],
        tools=None,
        settings={},
    )
    g_inter = gp._request_kwargs(
        model="gemini-3-flash-preview",
        messages=[{"role": "user", "content": "review json"}],
        tools=None,
        settings=_call_params.intermediate_low_thinking_settings(provider="gemini:gemini-3-flash-preview"),
    )
    return {
        "main_reasoning_default": _call_params.REASONING_DEFAULT,
        "main_never_defaults_low": _call_params.REASONING_DEFAULT != "low",
        "anthropic_main_thinking": main_kwargs.get("thinking"),
        "anthropic_intermediate_thinking": inter_kwargs.get("thinking"),
        "gemini_main_thinking_config": g_main["config"].get("thinking_config"),
        "gemini_intermediate_thinking_config": g_inter["config"].get("thinking_config"),
    }


def run_ablation(work_dir: Path) -> dict[str, Any]:
    """Run all 4 lightweight pre-vs-post cleanup ablations."""
    return {
        "cli_session_pool": _ablate_cli_session_pool(work_dir / "ablation_lib"),
        "web_research_concurrency": _ablate_web_research_concurrency(),
        "named_title_regex_false_positives": _ablate_named_title_false_positives(),
        "intermediate_thinking_policy": _ablate_intermediate_thinking_policy(),
    }

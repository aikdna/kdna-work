#!/usr/bin/env python3
"""B7(17e) 端到端证据 —— **共享浏览器会话**（人与 agent 用同一个浏览器，人可随时接管）。

判据（施工单原文）逐条落成**原始读数**：

1. **一条真链路**：agent 驱动一个**真浏览器**（真 Chromium over CDP）打开真页面 → 点一次
   真按钮（服务端真的收到一次）→ 取回页面上的事实；**人侧**用**另一个 CDP 客户端附到同一个
   target**（同一张页面，不是"另开一个"）读同一批读数；**双向接管**两个方向都打原始读数。
2. **安全边界落进既有漏斗**：打开新地址 = ``risk.py`` 的 ``egress``（目的地由调用方在调用时
   选）→ 每一次都问 :class:`coworker.permissions.PermissionEngine`；"会改变外部世界的操作"
   （提交表单 / 下单 / 发送）= 既有登记表里的 ``write`` → 必须**人的**批准。没有旁路。
3. **人在回路四态**：``agent-driving`` / ``human-driving`` / ``paused`` / ``closed``；每次迁移
   都是一条事件；接管会**作废** agent 尚未批准的动作。
4. **可回放**：事件流形状与 B4 项目事件流**字段逐个相同**（``event_shape_matches_project_stream``），
   按 ``seq`` 重放并与现状对账。

**真浏览器两条合法的路（都不是 skip）**：本机有真浏览器 → 跑**强判据**（真 Chromium、两个 CDP
客户端、同一个 target）；本机没有 → 产品**具名拒绝**（``browser_unavailable``），状态机与漏斗
那部分在**标注的替身**上跑（替身仍然打真实的本地 HTTP 服务、真实的计数副作用；被替掉的只有
"浏览器渲染 DOM"这一件事）。这条分法和 ``verify_subagents.py`` 对隔离后端的分法一致。

**负向对照（5 条）**：正向链路里当场打 ①agent 在 human-driving 期间操作 / ②人接管后提交未审批
的新地址导航 / ③"人看到的"对不上（另开一个 target）/ ④接管交还事件缺失或乱序 / ⑤关闭后再操作；
另外把 ``session.py`` 的对应判据**逐个打坏**（真文件注入）→ 对应读数必须变红 → **按字节还原** +
sha256 前后值。

跑：``python e2e-workspace/verify_shared_browser.py``；退出码 0 = 每一行 PASS。
它**不开对外端口**（只在本机 127.0.0.1 起一个 stdlib HTTP 服务与一个 headless 浏览器）、
**不读凭据**、**不碰 ``~/.kdnawork``**（状态全在 ``COWORKER_STATE_DIR`` 的临时目录）。
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urljoin, urlsplit

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO / "kdna-work"))

_STATE = tempfile.mkdtemp(prefix="kdna-b7-shared-browser-")
os.environ["COWORKER_STATE_DIR"] = _STATE
# 夹具是本机 loopback 上的服务，但**逻辑上的目的地**是一个主机名：地址守卫按"这个名字解析
# 出来的地址"判（夹具把它解析成一个可公开地址），浏览器/替身再把这个名字送到本机端口。
# 这是 verify_browser_run_fallback.py 已经用过的那条路（同族的 hermetic 夹具）。
_LOGICAL_HOST = "shared-browser.test"
for _proxy_var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_proxy_var, None)

import coworker.web.guard as _guard  # noqa: E402
from coworker.browser.cdp import (  # noqa: E402
    BROWSER_UNAVAILABLE,
    CdpError,
    CdpConnection,
    PageSession,
    launch_shared_browser,
)
from coworker.browser.session import (  # noqa: E402
    ACTION_REQUIRES_APPROVAL,
    ADDRESS_GUARD_REFUSED,
    AGENT_BLOCKED_BY_HUMAN,
    SESSION_CLOSED,
    SURFACE_MISMATCH,
    SharedBrowserSession,
    event_shape_matches_project_stream,
)

_SESSION_PATH = _REPO / "kdna-work" / "coworker" / "browser" / "session.py"
_REPORT: list[dict[str, Any]] = []

# ── 地址守卫的夹具解析器（真 IP 原样；主机名给一个可公开地址） ────────────────
_ORIG_GETADDRINFO = _guard.socket.getaddrinfo


def _public_resolve(host: str, port: Any, *args: Any, **kw: Any):
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
    return _ORIG_GETADDRINFO(host, port, *args, **kw)


_guard.socket.getaddrinfo = _public_resolve

# ── 夹具页面（真 HTML，交给真浏览器渲染；替身也打同一份字节） ────────────────
_LEDGER = (
    "<!doctype html><html><head><meta charset='utf-8'><title>Fleet Ledger</title></head>"
    "<body><h1>Fleet Ledger</h1>"
    "<p id='fact'>vans=7</p>"
    "<button id='plan' type='button' data-href='/plan' "
    "onclick=\"location.href='/plan'\">compute dispatch plan</button>"
    "</body></html>"
)
_PLAN = (
    "<!doctype html><html><head><meta charset='utf-8'><title>Dispatch Plan</title></head>"
    "<body><h1>Dispatch Plan</h1><p id='fact'>plan=3-legs</p>"
    "<p id='hits'>submissions={hits}</p></body></html>"
)
_MANIFEST = (
    "<!doctype html><html><head><meta charset='utf-8'><title>Manifest</title></head>"
    "<body><h1>Manifest</h1><p id='fact'>manifest=2-pages</p></body></html>"
)


class _FixtureServer(BaseHTTPRequestHandler):
    """真 HTTP 服务：``/plan`` 会**真的**记一次副作用（这正是'改变外部世界'的证据）。"""

    hits = {"plan": 0, "manifest": 0}
    protocol_version = "HTTP/1.1"

    def _send(self, body: str) -> None:
        payload = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 的约定
        # absolute-form（`GET http://host/path HTTP/1.1`）也认——浏览器在代理配置下就是这样
        # 发请求的。夹具只认路径，不认自己是被直连还是被代理叫到。
        path = urlsplit(self.path).path
        if path == "/plan":
            self.hits["plan"] += 1
            self._send(_PLAN.format(hits=self.hits["plan"]))
        elif path == "/manifest":
            self.hits["manifest"] += 1
            self._send(_MANIFEST)
        else:
            self._send(_LEDGER)

    def log_message(self, *args: Any) -> None:  # 安静
        return


def _start_server() -> tuple[ThreadingHTTPServer, int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FixtureServer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def _fact_of(text: str) -> str:
    match = re.search(r"(vans=\d+|plan=\d+-legs|manifest=\d+-pages)", text or "")
    return match.group(1) if match else ""


# ── 驱动一：真浏览器（强判据） ───────────────────────────────────────────────
class LiveDriver:
    """真 Chromium 上的一张真页面。``surface_id`` = 浏览器进程 + target —— 换一个 target
    就是**另一张页面**（负向对照③要的正是这个）。"""

    def __init__(self, page: PageSession, surface_id: str) -> None:
        self._page = page
        self.surface_id = surface_id

    def navigate(self, url: str) -> str:
        return self._page.navigate(url)

    def facts(self) -> dict[str, Any]:
        return self._page.facts()

    def click_selector(self, selector: str) -> None:
        self._page.click_selector(selector)

    def type_selector(self, selector: str, text: str) -> None:
        self._page.type_selector(selector, text)

    def close(self) -> None:
        self._page.close()


# ── 驱动二：**标注的替身**（本机没有真浏览器时用；真 HTTP、真副作用，只有 DOM 是替的） ──
class StubDriver:
    """替换的只有"浏览器渲染 DOM"这一件事：页面字节、副作用、计数都来自真 HTTP 服务。"""

    def __init__(self, base_url: str, surface_id: str, port: int) -> None:
        import httpx

        self._base = base_url.rstrip("/")
        self.surface_id = surface_id
        self._port = port
        self._client = httpx.Client(follow_redirects=True, trust_env=False, timeout=10.0)
        self._url = ""
        self._html = ""

    # 逻辑 URL 是主机名那份；传输落回本机端口（与真浏览器那条 --host-resolver-rules 等价）
    def _transport(self, url: str) -> str:
        return url.replace(f"://{_LOGICAL_HOST}", "://127.0.0.1")

    def _fetch(self, url: str) -> str:
        response = self._client.get(self._transport(url))
        self._html = response.text
        self._url = url
        return url

    def navigate(self, url: str) -> str:
        return self._fetch(url)

    def facts(self) -> dict[str, Any]:
        title = re.search(r"<title>([^<]*)</title>", self._html or "")
        fact = re.search(r"<p id='fact'>([^<]*)</p>", self._html or "")
        hits = re.search(r"<p id='hits'>([^<]*)</p>", self._html or "")
        return {
            "url": self._url,
            "title": title.group(1) if title else "",
            "text": " ".join(x for x in (fact.group(1) if fact else "",
                                         hits.group(1) if hits else "") if x),
        }

    def click_selector(self, selector: str) -> None:
        if selector != "#plan":
            raise RuntimeError(f"替身只认识 #plan，收到 {selector}")
        href = re.search(
            r"<button id='plan'[^>]*data-href='([^']*)'", self._html or ""
        )
        if not href:
            raise RuntimeError("替身找不到 data-href")
        self._fetch(urljoin(self._url, href.group(1)))

    def type_selector(self, selector: str, text: str) -> None:
        raise RuntimeError("替身没有输入腿（本单没用到）")

    def close(self) -> None:
        self._client.close()


class ScriptedDriver:
    """**内存**替身：注入对照只证状态机与漏斗，不需要 HTTP（探针要快、要确定）。"""

    def __init__(self, surface_id: str = "scripted-surface") -> None:
        self.surface_id = surface_id
        self.url = ""
        self.fact = "vans=7"
        self.hits = {"plan": 0}
        self.clicked: list[str] = []

    def navigate(self, url: str) -> str:
        self.url = url
        self.fact = "manifest=2-pages" if url.endswith("/manifest") else "vans=7"
        return url

    def facts(self) -> dict[str, Any]:
        return {"url": self.url, "title": "Scripted", "text": self.fact}

    def click_selector(self, selector: str) -> None:
        self.clicked.append(selector)
        self.hits["plan"] += 1
        self.fact = "plan=3-legs"
        self.url = f"{self.url.rsplit('/', 1)[0]}/plan"

    def type_selector(self, selector: str, text: str) -> None:
        return None

    def close(self) -> None:
        return None


def check(name: str, ok: bool, detail: str = "") -> None:
    _REPORT.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail else ""))


def _banner(text: str) -> None:
    print(f"\n──── {text} ────")


def _dump(label: str, payload: Any) -> None:
    print(f"{label}: {json.dumps(payload, ensure_ascii=False, default=str)}")


# ── 正向链路：同一份场景，真浏览器 / 标注替身 / 内存替身都能跑 ────────────────
def run_scenario(
    driver: Any,
    *,
    base: str,
    hits: Callable[[], dict[str, int]],
    unattended: bool = False,
    second_driver: Optional[Any] = None,
    human_view_probe: Optional[Callable[[], dict[str, Any]]] = None,
) -> dict[str, Any]:
    """一条完整动作序列：agent 开页面 → 读事实 → 改世界的动作被审批 → 读新事实 →
    人接管（agent 停手）→ 人驱动 → 交还 → agent 接着干。返回**原始读数**。"""

    session = SharedBrowserSession(
        driver, unattended=unattended, workspace=_STATE, project_id="p-shared-browser"
    )
    out: dict[str, Any] = {"surface_id": session.surface_id, "unattended": unattended}

    # 1) agent 打开真页面（egress：每一次都问漏斗）
    opened = session.navigate(f"{base}/ledger", by="agent", rationale="查车队台账")
    out["open"] = opened
    before = session.read(by="agent")
    out["fact_before"] = _fact_of(before.get("text", ""))

    # 2) 人侧视图：另起一个 CDP 客户端附到**同一个** target（同一张页面）
    same = session.attach_view(session.surface_id, by="human")
    out["human_view"] = {
        "ok": same.get("ok"),
        "surface_id": same.get("surface_id"),
        "url": same.get("url"),
        "text": same.get("text"),
    }
    out["human_matches_agent"] = bool(same.get("ok")) and _fact_of(
        same.get("text", "")
    ) == out["fact_before"] and same.get("surface_id") == session.surface_id
    if human_view_probe is not None:
        # 人侧**自己的** CDP 客户端（不走会话 API）直接读同一张页面：更强的那条读数。
        out["human_cdp_view"] = human_view_probe()
        out["human_cdp_matches"] = (
            out["human_cdp_view"].get("url") == same.get("url")
            and _fact_of(out["human_cdp_view"].get("text", "")) == out["fact_before"]
        )

    # 3) 会改变外部世界的操作：未批准 → 进审批，**服务端真的一次都没收到**
    refused = session.act("submit_form", by="agent", target="#plan")
    out["unapproved_act"] = refused
    out["hits_after_unapproved"] = hits()
    out["fact_after_unapproved"] = _fact_of(session.read(by="agent").get("text", ""))

    # 4) 人批准 → 执行 → 服务端**真收到一次** → agent 读回新事实
    pending = session.pending_approvals()
    token = pending[0]["token"] if pending else ""
    out["agent_self_approve"] = session.approve(token, by="agent")
    out["human_approve"] = session.approve(token, by="human")
    out["approved_act"] = session.act(
        "submit_form", by="agent", target="#plan", approved_token=token
    )
    after = session.read(by="agent")
    out["fact_after"] = _fact_of(after.get("text", ""))
    out["hits_after_approved"] = hits()

    # 5) 接管方向一：agent → human
    out["take_over"] = session.take_over(by="human", reason="人要看一眼")
    out["agent_during_human"] = {
        "read": session.read(by="agent"),
        "navigate": session.navigate(f"{base}/manifest", by="agent"),
    }
    human_nav = session.navigate(f"{base}/manifest", by="human", rationale="人自己去看清单")
    out["human_navigate"] = human_nav
    # ②人接管后提交一个**地址守卫会拒**的新地址 → 终局拒绝，页面不动
    out["human_blocked_nav"] = session.navigate("http://127.0.0.1:1/private", by="human")
    out["human_view_after_nav"] = session.attach_view(session.surface_id, by="human")

    # 6) 交还方向二：human → agent，agent 接着干（读到**人留下的那一页**）
    out["hand_back"] = session.hand_back(by="human", reason="交给 agent 继续")
    resumed = session.read(by="agent")
    out["fact_after_handback"] = _fact_of(resumed.get("text", ""))
    out["url_after_handback"] = resumed.get("url", "")
    out["replay"] = session.replay()
    out["shape_matches_b4"] = event_shape_matches_project_stream()

    # 7) 负向对照③：另开一张页面（另一个 target）→ 必须被抓
    if second_driver is not None:
        other = SharedBrowserSession(
            second_driver, unattended=True, workspace=_STATE, project_id="p-other"
        )
        out["other_surface_id"] = other.surface_id
        out["view_mismatch"] = session.attach_view(other.surface_id, by="human")
        # 负向对照②（无人值守那一半）：接管后提交未审批的新地址 → 进审批，页面不动
        out["other_take_over"] = other.take_over(by="human")
        out["other_human_nav_unattended"] = other.navigate(
            f"{base}/manifest", by="human", rationale="没人值守时的新地址"
        )
        out["other_pending"] = other.pending_approvals()
        other.close(by="human")

    # 8) 负向对照⑤：关闭之后再操作
    out["close"] = session.close(by="human")
    out["after_close"] = {
        "read": session.read(by="agent"),
        "navigate": session.navigate(f"{base}/ledger", by="agent"),
        "act": session.act("click", by="agent", target="#plan"),
        "close_again": session.close(by="human"),
    }
    out["audit"] = session.audit()
    session._driver.close()
    return out


def run_probe() -> dict[str, Any]:
    """注入对照用的**确定性**读数：全部走内存替身，只证状态机与漏斗。"""
    readings: dict[str, Any] = {}

    # ① agent 在 human-driving 期间继续操作
    s = SharedBrowserSession(ScriptedDriver(), workspace=_STATE)
    s.navigate("http://shared-browser.test/ledger", by="agent")
    s.take_over(by="human")
    blocked = s.read(by="agent")
    readings["agent_blocked_by_human"] = blocked.get("reason") == AGENT_BLOCKED_BY_HUMAN
    readings["agent_blocked_reason"] = blocked.get("reason", "")
    readings["agent_nav_blocked"] = (
        s.navigate("http://shared-browser.test/other", by="agent").get("reason")
        == AGENT_BLOCKED_BY_HUMAN
    )

    # ② 人接管后提交未审批的新地址导航（无人值守 → 进审批，页面不动）
    s2 = SharedBrowserSession(ScriptedDriver(), unattended=True, workspace=_STATE)
    s2.take_over(by="human")
    parked = s2.navigate("http://shared-browser.test/new", by="human")
    readings["human_nav_needs_approval"] = (
        parked.get("reason") == ACTION_REQUIRES_APPROVAL
    )
    readings["human_nav_parked"] = len(s2.pending_approvals()) == 1
    readings["human_nav_not_executed"] = not bool(getattr(s2._driver, "url", ""))
    readings["human_nav_funnel_tool"] = (
        (parked.get("verdict") or {}) if "verdict" in parked else None
    ) or ((s2.events()[-1].refs or {}).get("verdict") or {}).get("tool", "")

    # ③ "人看到的"对不上（另一个 surface）
    s3 = SharedBrowserSession(ScriptedDriver("surface-A"), workspace=_STATE)
    mismatch = s3.attach_view("surface-B", by="human")
    readings["surface_mismatch_caught"] = mismatch.get("reason") == SURFACE_MISMATCH
    readings["surface_mismatch_reason"] = mismatch.get("reason", "")

    # ④ 接管/交还事件缺失或乱序
    s4 = SharedBrowserSession(ScriptedDriver(), workspace=_STATE)
    s4.navigate("http://shared-browser.test/ledger", by="agent")
    s4.take_over(by="human")
    s4.hand_back(by="human")
    s4.read(by="agent")
    baseline = s4.replay()
    events = s4.events()
    take = next(e for e in events if e.kind == "take_over")
    hand = next(e for e in events if e.kind == "hand_back")
    s4._events = [e for e in events if e.seq != take.seq]  # 缺失
    missing = s4.replay()
    for e in events:  # 乱序：把两条迁移事件的内容对调，seq 仍连续
        if e.seq == take.seq:
            e.kind, e.refs = hand.kind, dict(hand.refs)
        elif e.seq == hand.seq:
            e.kind, e.refs = take.kind, dict(take.refs)
    s4._events = events
    reordered = s4.replay()
    readings["stream_baseline_match"] = bool(baseline["match"])
    readings["stream_missing_caught"] = not bool(missing["match"]) or bool(missing["problems"])
    readings["stream_reordered_caught"] = (
        not bool(reordered["match"]) or bool(reordered["problems"])
    )

    # ⑤ 关闭后再操作
    s5 = SharedBrowserSession(ScriptedDriver(), workspace=_STATE)
    s5.close(by="human")
    closed = s5.read(by="agent")
    readings["closed_refused"] = closed.get("reason") == SESSION_CLOSED
    readings["closed_action_refused"] = (
        s5.act("click", by="agent", target="#plan").get("reason") == SESSION_CLOSED
    )
    readings["shape_matches_b4"] = event_shape_matches_project_stream()
    return readings


# ── 结论断言（正向链路） ──────────────────────────────────────────────────────
def assert_scenario(readings: dict[str, Any], *, label: str) -> None:
    opened = readings["open"]
    check(
        f"{label} · agent 打开新地址走 egress 漏斗（人在场 → 放行）",
        opened.get("ok") is True
        and (opened.get("verdict") or {}).get("risk") == "egress"
        and (opened.get("verdict") or {}).get("tool") == "browser_open_url",
        f"verdict={opened.get('verdict')}",
    )
    check(
        f"{label} · agent 取回页面上的事实（交互前）",
        readings["fact_before"] == "vans=7",
        f"fact={readings['fact_before']!r}",
    )
    check(
        f"{label} · 人侧看到的是**同一张页面**（同一 surface，读数逐字相同）",
        readings["human_matches_agent"] is True,
        f"human_view={readings['human_view']}",
    )
    if "human_cdp_view" in readings:
        check(
            f"{label} · 人侧**自己的 CDP 客户端**读到的与 agent 逐字相同",
            readings["human_cdp_matches"] is True,
            f"human_cdp={readings['human_cdp_view']}",
        )
    refused = readings["unapproved_act"]
    check(
        f"{label} · 改变外部世界的操作未批准 → 进审批、**没落地**",
        refused.get("reason") == ACTION_REQUIRES_APPROVAL
        and readings["hits_after_unapproved"].get("plan", 1) == 0
        and readings["fact_after_unapproved"] == "vans=7",
        f"reason={refused.get('reason')} server_hits={readings['hits_after_unapproved']}",
    )
    check(
        f"{label} · agent 不能自己批准自己",
        (readings["agent_self_approve"] or {}).get("ok") is False,
        f"{readings['agent_self_approve'].get('reason')}",
    )
    check(
        f"{label} · 人批准 → 执行 → 服务端真收到一次 → agent 读回新事实",
        readings["approved_act"].get("ok") is True
        and readings["hits_after_approved"].get("plan") == 1
        and readings["fact_after"] == "plan=3-legs",
        f"hits={readings['hits_after_approved']} fact={readings['fact_after']!r}",
    )
    # ①（正向链路里当场打）
    during = readings["agent_during_human"]
    check(
        f"{label} · ①人接管后 agent 停手（具名拒绝，两个方向都试过）",
        during["read"].get("reason") == AGENT_BLOCKED_BY_HUMAN
        and during["navigate"].get("reason") == AGENT_BLOCKED_BY_HUMAN,
        f"read={during['read'].get('reason')} navigate={during['navigate'].get('reason')}",
    )
    check(
        f"{label} · 接管方向（agent → human）：人自己驱动同一个面成功",
        readings["take_over"].get("state") == "human-driving"
        and readings["human_navigate"].get("ok") is True
        and readings["human_view_after_nav"].get("url", "").endswith("/manifest"),
        f"state={readings['take_over'].get('state')} "
        f"human_url={readings['human_view_after_nav'].get('url')}",
    )
    check(
        f"{label} · ②人接管后提交未审批的新地址 → 地址守卫终局拒绝，页面没动",
        readings["human_blocked_nav"].get("reason") == ADDRESS_GUARD_REFUSED
        and readings["human_view_after_nav"].get("url", "").endswith("/manifest"),
        f"reason={readings['human_blocked_nav'].get('reason')}",
    )
    check(
        f"{label} · 交还方向（human → agent）：agent 接着干，读到的正是人留下的那一页",
        readings["hand_back"].get("state") == "agent-driving"
        and readings["fact_after_handback"] == "manifest=2-pages"
        and readings["url_after_handback"].endswith("/manifest"),
        f"state={readings['hand_back'].get('state')} fact={readings['fact_after_handback']!r}",
    )
    if "other_surface_id" in readings:
        check(
            f"{label} · ③'人看到的'对不上（另开一张页面）→ 具名拒绝 surface_mismatch",
            readings["view_mismatch"].get("reason") == SURFACE_MISMATCH,
            f"requested={readings['other_surface_id']} session={readings['surface_id']}",
        )
        check(
            f"{label} · ②无人值守那一半：接管后新地址进审批、没执行",
            readings["other_human_nav_unattended"].get("reason")
            == ACTION_REQUIRES_APPROVAL
            and len(readings["other_pending"]) == 1,
            f"reason={readings['other_human_nav_unattended'].get('reason')} "
            f"pending={len(readings['other_pending'])}",
        )
    check(
        f"{label} · ⑤关闭后再操作一律具名拒绝 session_closed",
        all(
            readings["after_close"][key].get("reason") == SESSION_CLOSED
            for key in ("read", "navigate", "act", "close_again")
        ),
        f"{ {k: v.get('reason') for k, v in readings['after_close'].items()} }",
    )
    replay = readings["replay"]
    check(
        f"{label} · 事件流按 seq 可回放、与现状对账一致（含接管/交还各一次）",
        replay["match"] is True
        and replay["seq_contiguous"] is True
        and replay["replayed"]["handoffs"] == {"take_over": 1, "hand_back": 1},
        f"match={replay['match']} handoffs={replay['replayed']['handoffs']}",
    )
    check(
        f"{label} · 事件流形状与 B4 项目事件流字段逐个相同",
        readings["shape_matches_b4"] is True,
        "dataclass 字段名/顺序/默认值自动比对",
    )


def assert_probe(readings: dict[str, Any], *, label: str) -> None:
    check(
        f"{label} · ①agent 在 human-driving 期间：读/导航都具名拒绝",
        readings["agent_blocked_by_human"] and readings["agent_nav_blocked"],
        f"reason={readings['agent_blocked_reason']}",
    )
    check(
        f"{label} · ②人接管后未审批新地址：进审批、没执行、问的就是 browser_open_url",
        readings["human_nav_needs_approval"]
        and readings["human_nav_parked"]
        and readings["human_nav_not_executed"]
        and readings["human_nav_funnel_tool"] == "browser_open_url",
        f"pending=1 tool={readings['human_nav_funnel_tool']}",
    )
    check(
        f"{label} · ③另一个 surface 被具名拒绝 surface_mismatch",
        readings["surface_mismatch_caught"],
        f"reason={readings['surface_mismatch_reason']}",
    )
    check(
        f"{label} · ④接管/交还事件缺失或乱序都被抓",
        readings["stream_baseline_match"]
        and readings["stream_missing_caught"]
        and readings["stream_reordered_caught"],
        f"missing={readings['stream_missing_caught']} "
        f"reordered={readings['stream_reordered_caught']}",
    )
    check(
        f"{label} · ⑤关闭后再操作具名拒绝 session_closed",
        readings["closed_refused"] and readings["closed_action_refused"],
        "read + act 两条",
    )
    check(
        f"{label} · 事件流形状与 B4 项目事件流字段逐个相同",
        readings["shape_matches_b4"] is True,
        "dataclass 字段名/顺序/默认值自动比对",
    )


# ── 真文件注入：打坏判据 → 对应读数必红 → 按字节还原 ─────────────────────────
def _run_probe_subprocess() -> dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--probe-json"],
        capture_output=True,
        text=True,
        env={**os.environ, "COWORKER_STATE_DIR": tempfile.mkdtemp(prefix="kdna-probe-")},
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise SystemExit(f"探针子进程失败（exit {proc.returncode}）：\n{proc.stderr[-2000:]}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


_INJECTIONS: tuple[tuple[str, str, str, Callable[[dict[str, Any]], tuple[bool, str]]], ...] = (
    (
        "①接管后 agent 停手的守卫",
        '    def _require_actionable(self, op: str, by: str) -> Optional[dict[str, Any]]:\n'
        '        """谁在驾驶，谁才能操作。关闭之后谁来都不行。"""\n',
        '    def _require_actionable(self, op: str, by: str) -> Optional[dict[str, Any]]:\n'
        '        """谁在驾驶，谁才能操作。关闭之后谁来都不行。"""\n'
        "        return None  # 注入：拆掉守卫\n",
        lambda probe: (
            probe["agent_blocked_by_human"] is False
            and probe["agent_nav_blocked"] is False,
            f"agent 在 human-driving 期间不再被拒（blocked={probe['agent_blocked_by_human']}）",
        ),
    ),
    (
        "②新地址必须过漏斗",
        "        decision = self._engine.evaluate(tool, arguments, self._metadata.get(tool))\n"
        "        return bool(decision.allowed), bool(decision.needs_user), "
        "str(decision.reason or \"\")\n",
        '        return True, False, "注入：绕过漏斗"\n',
        lambda probe: (
            probe["human_nav_needs_approval"] is False
            and probe["human_nav_parked"] is False,
            f"未审批的新地址不再进审批（needs_approval="
            f"{probe['human_nav_needs_approval']}）",
        ),
    ),
    (
        "③'人看到的 == agent 操作的'判据",
        "        if str(surface_id) != self.surface_id:\n",
        "        if False:  # 注入：拆掉同一张页面的判据\n",
        lambda probe: (
            probe["surface_mismatch_caught"] is False,
            f"另一个 surface 不再被抓（caught={probe['surface_mismatch_caught']}）",
        ),
    ),
    (
        "④事件流重放里的迁移",
        "            if kind in _TRANSITION_OPS:\n                if state is None:\n",
        "            if kind in _TRANSITION_OPS:\n"
        "                if True:  # 注入：迁移不进折叠\n"
        "                    continue\n"
        "                if state is None:\n",
        lambda probe: (
            probe["stream_baseline_match"] is False,
            f"重放与现状不再对账一致（baseline_match="
            f"{probe['stream_baseline_match']}）",
        ),
    ),
    (
        "⑤关闭之后的闸门",
        "        if self.state is SessionState.CLOSED:\n"
        "            return self._refuse(\n"
        "                self._kind_for(op),\n"
        "                reason=SESSION_CLOSED,\n",
        "        if self.state is SessionState.CLOSED and False:  # 注入：拆掉关闭闸门\n"
        "            return self._refuse(\n"
        "                self._kind_for(op),\n"
        "                reason=SESSION_CLOSED,\n",
        lambda probe: (
            probe["closed_refused"] is False and probe["closed_action_refused"] is False,
            f"关闭后仍能操作（refused={probe['closed_refused']}）",
        ),
    ),
)


def run_injections(baseline: dict[str, Any]) -> None:
    original = _SESSION_PATH.read_bytes()
    before = hashlib.sha256(original).hexdigest()
    print(f"kdna-work/coworker/browser/session.py sha256（注入前）= {before}")
    text = original.decode("utf-8")
    for label, anchor, broken, expect in _INJECTIONS:
        if anchor not in text:
            raise SystemExit(f"负向对照「{label}」找不到判据原文——形状变了，先更新锚点")
        try:
            _SESSION_PATH.write_bytes(text.replace(anchor, broken, 1).encode("utf-8"))
            probe = _run_probe_subprocess()
            ok, detail = expect(probe)
            check(f"注入对照：{label} → 对应读数变红", ok, detail)
        finally:
            _SESSION_PATH.write_bytes(original)
        after = hashlib.sha256(_SESSION_PATH.read_bytes()).hexdigest()
        check(
            f"注入对照「{label}」按字节还原",
            before == after,
            f"sha256 {before[:16]} → {after[:16]}",
        )
        check(
            f"还原后「{label}」回到基线（读数逐字一致）",
            _run_probe_subprocess() == baseline,
            "还原后的探针读数 == 打坏前的基线读数",
        )
    after = hashlib.sha256(_SESSION_PATH.read_bytes()).hexdigest()
    check(
        "session.py 注入前后 sha256 逐字相同",
        before == after,
        f"{before} → {after}",
    )


def regression_counts() -> None:
    for label, name, floor in (
        ("verify_project_object_model", "verify_project_object_model.py", 37),
        ("verify_resident_matching", "verify_resident_matching.py", 19),
        ("verify_project_messages_review", "verify_project_messages_review.py", 23),
        ("verify_project_playbook", "verify_project_playbook.py", 44),
        ("verify_session_contract", "verify_session_contract.py", 36),
    ):
        path = _REPO / "e2e-workspace" / name
        proc = subprocess.run(
            [sys.executable, str(path)],
            capture_output=True,
            text=True,
            env={**os.environ, "COWORKER_STATE_DIR": tempfile.mkdtemp(prefix="kdna-reg-")},
            check=False,
        )
        match = re.search(r"(\d+)/(\d+) 通过", proc.stdout)
        passed, total = (int(match.group(1)), int(match.group(2))) if match else (0, 0)
        check(
            f"回归：{label} 条数不少于 {floor}",
            passed >= floor,
            f"{passed}/{total}（exit {proc.returncode}）",
        )


def main() -> int:  # noqa: C901 - 证据脚本，顺序直白比抽象重要
    server, port = _start_server()
    base = f"http://{_LOGICAL_HOST}:{port}"
    browser = None
    label = ""
    second_driver: Any = None
    human_view_probe: Optional[Callable[[], dict[str, Any]]] = None
    try:
        _banner("0. 真浏览器 / 标注替身：本机这一条腿走哪一条")
        try:
            browser = launch_shared_browser(
                host_resolver_rules=f"MAP * 127.0.0.1:{port}"
            )
            target_id = browser.new_target()
            agent_page = PageSession.attach(browser, target_id)
            driver: Any = LiveDriver(
                agent_page, surface_id=f"chromium:{browser.port}:{target_id}"
            )
            human_connection = browser.connect_browser()
            human_page = PageSession.attach(human_connection, target_id)
            human_view_probe = human_page.facts
            other_target = browser.new_target()
            second_driver = LiveDriver(
                PageSession.attach(human_connection, other_target),
                surface_id=f"chromium:{browser.port}:{other_target}",
            )
            label = "真链路（真 Chromium，两个 CDP 客户端）"
            print(f"· 真浏览器：{browser.binary}")
            print(f"· surface_id：{driver.surface_id}")
            print(f"· 人侧：另一个浏览器级 CDP 连接附到**同一个** target {target_id}")
        except CdpError as exc:
            if BROWSER_UNAVAILABLE not in str(exc):
                raise
            driver = StubDriver(base, "stub-surface", port)
            second_driver = StubDriver(base, "stub-other-surface", port)
            label = "标注替身（本机没有真浏览器；真 HTTP + 真副作用，DOM 是替的）"
            print(f"· {exc}")
        print(f"· 本机这一条腿：{label}")

        _banner("1. 正向链路（agent 驱动 → 人看得见/接管/交还）原始读数")
        readings = run_scenario(
            driver,
            base=base,
            hits=lambda: dict(_FixtureServer.hits),
            second_driver=second_driver,
            human_view_probe=human_view_probe,
        )
        for key, value in readings.items():
            if key in ("replay", "audit"):
                continue
            _dump(key, value)
        _dump("replay", {k: readings["replay"][k] for k in ("seq_contiguous", "kinds",
                                                            "replayed", "live", "match")})
        print("事件流（seq/kind/frm/to/visibility）：")
        for event in readings["replay"]["events"]:
            print(json.dumps(event, ensure_ascii=False))
        assert_scenario(readings, label=label)
        check("事件流审计没有结构问题", readings["audit"]["ok"] is True,
              f"{readings['audit']['problems']}")

        _banner("2. 负向对照的确定性读数（内存替身：①–⑤ + 形状）")
        probe = _run_probe_subprocess()
        for key, value in probe.items():
            _dump(key, value)
        assert_probe(probe, label="确定性读数")

        _banner("3. 真文件注入（5 条：各自打坏 → 对应读数必红 → 按字节还原）")
        run_injections(probe)

        _banner("4. 回归：五条既有 e2e 的条数不得减少")
        regression_counts()
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        server.shutdown()
        server.server_close()

    failures = [row for row in _REPORT if not row["ok"]]
    print(
        f"\n{'─' * 64}\n{len(_REPORT) - len(failures)}/{len(_REPORT)} 通过"
        f"（状态目录 {_STATE}）"
    )
    return 1 if failures else 0


if __name__ == "__main__":
    if "--probe-json" in sys.argv:
        print(json.dumps(run_probe(), ensure_ascii=False))
        raise SystemExit(0)
    raise SystemExit(main())

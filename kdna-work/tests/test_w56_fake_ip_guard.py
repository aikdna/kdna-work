"""第 56 回合（2026-09-27）：地址闸门对**代理 fake-IP 段**（`198.18.0.0/15`）的那一格。

**症状（两处独立读数）**：用代理类 DNS（Shadowrocket/Clash/Surge…）的机器上，**任何**公网域名都解析到
`198.18.x.x`（fake-IP 段）⇒ 地址闸门照旧拒，但拒的理由是 **"a private network"**：

```
refusing to fetch www.rfc-editor.org (198.18.0.167): a private network
```

**这不是"本机私网"**：命中的是"这个域名由代理解析"，而**我们能核对的地址不是真正的目的地**。
**本件的选择**：**不放宽 SSRF 红线**（照旧拒），**只把这一格的拒法改成"人话原因＋可操作下一步"**
（顾问四件套里"两者取其一"，取后者；理由＝放行到真地址需要信任代理的解析结果，那等于放宽守门的结构，
而派单明确要求"若必须放宽 SSRF 的其它部分就停下报我"）。
"""

from __future__ import annotations

import ipaddress
import socket

import pytest

from coworker.web import guard

#: 用户看到的那一行（改前；V run99／W19 两处读数一致）。
BEFORE_LINE = "refusing to fetch www.rfc-editor.org (198.18.0.167): a private network"


def _resolves_to(monkeypatch, *ips: str):
    """让 `guard` 里的那次解析返回这几条答案（顺序即答案顺序）。"""
    def fake(*_a, **_k):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ips]

    monkeypatch.setattr(guard.socket, "getaddrinfo", fake)


def _old_guard(monkeypatch):
    """负向 A：把这一格改回"一律当私网"（＝把 fake-IP 判定挪走，落回 `is_private`）。"""
    monkeypatch.setattr(guard, "_FAKE_IP", ipaddress.ip_network("0.0.0.0/32"))


# -- ① 改前/改后：用户看到的那一行 -----------------------------------------------------


def test_before_the_round_the_line_is_the_one_the_user_saw(monkeypatch):
    """负向 A 的前半：把判定改回去 ⇒ **逐字复现**用户看到的那一行。"""
    _resolves_to(monkeypatch, "198.18.0.167")
    _old_guard(monkeypatch)
    assert guard.check_url("https://www.rfc-editor.org/") == BEFORE_LINE


def test_after_the_round_the_line_says_what_happened_and_what_to_do(monkeypatch):
    _resolves_to(monkeypatch, "198.18.0.167")
    reason = guard.check_url("https://www.rfc-editor.org/")
    assert reason != BEFORE_LINE
    assert "refusing to fetch www.rfc-editor.org (198.18.0.167)" in reason
    assert "198.18.0.0/15" in reason and "fake-IP" in reason
    assert "not this machine's network" in reason          # 关键澄清：不是本机私网
    assert "Next step:" in reason and "retry" in reason    # 可操作下一步


def test_fake_ip_still_is_not_silent_and_nothing_is_fetched(monkeypatch):
    """**不许静默拒**：拒得有话说，而且**一个包都没发**（拒绝发生在连接之前）。"""
    _resolves_to(monkeypatch, "198.18.0.167")
    calls: list[str] = []

    class _Client:
        def get(self, url, **kwargs):  # pragma: no cover — 走到这里就是失败
            calls.append(url)
            raise AssertionError("must never connect to a fake-IP address")

    with pytest.raises(PermissionError) as excinfo:
        guard.get_checked(_Client(), "https://www.rfc-editor.org/")
    assert "198.18.0.0/15" in str(excinfo.value)
    assert calls == []


def test_the_tool_surface_carries_the_same_sentence(monkeypatch):
    """工具面（`web_fetch`）与闸门**同一句话**——用户/模型看到的就是它。"""
    from coworker.web.fetch import make_web_fetch_tool

    class _Fallback:
        def fetch(self, url, max_chars=None):  # pragma: no cover — 走到这里就是失败
            raise AssertionError("fallback must not run for a refused address")

    _resolves_to(monkeypatch, "198.18.0.167")
    monkeypatch.delenv("COWORKER_ALLOW_TUN_FAKE_IP", raising=False)
    monkeypatch.setattr(guard, "detect_active_http_proxy", lambda _url: None)
    monkeypatch.setattr(guard, "has_tun_fake_ip_route", lambda: False)
    tool = make_web_fetch_tool(None, fetcher=_Fallback())
    result = tool("https://www.rfc-editor.org/")
    assert "198.18.0.0/15" in result["error"]
    assert "Next step:" in result["error"]


# -- ② SSRF 红线不动：其它类照旧、各自的理由照旧 -----------------------------------------


@pytest.mark.parametrize("url,needle", [
    ("http://127.0.0.1:11434/api/tags", "loopback"),
    ("http://[::1]:8080/", "loopback"),
    ("http://169.254.169.254/latest/meta-data/", "link-local"),
    ("http://10.0.0.5/admin", "private"),
    ("http://192.168.1.1/", "private"),
    ("http://172.16.4.4/", "private"),
    ("http://100.64.0.1/", "CGNAT"),
    ("http://0.0.0.0/", "refusing to fetch"),
])
def test_other_classes_keep_their_own_reasons(url, needle):
    reason = guard.check_url(url)
    assert reason and needle in reason, url
    assert "fake-IP" not in reason, url      # 别的类**不许**被改口成这一句


def test_a_split_horizon_name_is_still_refused(monkeypatch):
    """一个公网答案 + 一个私网答案 ⇒ 照旧拒（本件不动这条）。"""
    _resolves_to(monkeypatch, "93.184.216.34", "10.0.0.5")
    reason = guard.check_url("http://split.example/")
    assert reason and "private" in reason


def test_a_public_name_resolving_publicly_is_allowed(monkeypatch):
    _resolves_to(monkeypatch, "93.184.216.34")
    assert guard.check_url("https://example.com/") is None


def test_the_cell_is_exactly_this_range(monkeypatch):
    """这一格就是 `198.18.0.0/15`：**紧邻**的两段不受影响（不越界、也不漏）。"""
    for inside in ("198.18.0.0", "198.18.0.167", "198.19.255.255"):
        assert "fake-IP" in (guard.check_url(f"http://{inside}/") or ""), inside
    for outside in ("198.17.255.255", "198.20.0.0"):
        assert guard.check_url(f"http://{outside}/") is None, outside

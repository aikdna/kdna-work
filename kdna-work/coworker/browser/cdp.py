"""真浏览器的 CDP 驱动 —— 17e 共享浏览器会话的"引擎侧那一半"。

**为什么要自己讲 CDP。** "人和 agent 用同一个浏览器"的技术含义是：**一个**浏览器进程，
**两个**客户端可以同时附到**同一个 target（同一张页面）**上；而不是"agent 开一个、
人开一个，看到的其实不是一回事"。CDP 本身就是这个形状——
浏览器级 WebSocket + ``Target.attachToTarget(flatten=true)``；第二个客户端附到同一个
``targetId`` 上，读到的是同一份 DOM。这个文件就是这条链路的最小白描。

**为什么不用 Playwright。** ``coworker/connectors/browser_automation.py`` 那条路（agent
侧的既有实现）需要 Playwright 的 Python 包；本单的第一条判据是"真浏览器 + 双客户端",
而 CDP 直接就是。（那份 Playwright 工具集在本单里仍然被**完整复用**——复用的是它的
**权限身份**：工具名与 aisuite 元数据，见 ``session._browser_tool_metadata``。）

**依赖。** 无新增：``websockets`` 已在项目依赖里（``coworker/web/browser_run.py`` 用的是
同一个客户端），``httpx`` 用来读 ``/json/version``。

**进程与磁盘。** 每次 ``Chromium(...)`` 用一个临时 profile 目录，``close()`` 杀掉进程并
删掉它；``--remote-debugging-port=0`` 由内核分配端口（不撞 Owner 的 :1420 / :8765 /
soak :18991）。``DevToolsActivePort`` 文件读出真实端口，不扫端口。
"""

from __future__ import annotations

import base64
import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

_DEVNULL = subprocess.DEVNULL

#: 找真浏览器的地方。第一条命中即可；``SHARED_BROWSER_CHROMIUM`` / ``CHROMIUM_PATH``
#: 优先（CI 与别的机器上如果浏览器在别处，用环境变量告诉门即可）。
_BINARY_PATTERNS: tuple[str, ...] = (
    "~/Library/Caches/ms-playwright/chromium-*/chrome-mac*/Google Chrome for Testing.app/"
    "Contents/MacOS/Google Chrome for Testing",
    "~/Library/Caches/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-mac*/"
    "chrome-headless-shell",
    "~/Library/Caches/ms-playwright/chromium-*/chrome-linux*/chrome",
    "~/Library/Caches/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux*/"
    "chrome-headless-shell",
    "~/AppData/Local/ms-playwright/chromium-*/chrome-win*/chrome.exe",
    "~/AppData/Local/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-win*/"
    "chrome-headless-shell.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
)

#: 读页面事实的那段 JS。与 ``coworker/web/browser_run.py`` 的抽取语义**同族**（先删脚本/
#: 样式，再取可见文本），但这里返回的是"当前这一张页面的状态"，不重新导航。
FACTS_JS = (
    "(() => {"
    "const c=document.body?document.body.cloneNode(true):null;"
    "if(c){c.querySelectorAll('script, style, noscript, svg, head, iframe, canvas, video,"
    " audio, template, link, meta, title').forEach(n=>n.remove());}"
    "const txt=(c&&c.innerText?c.innerText:'').replace(/\\n{3,}/g,'\\n\\n').trim();"
    "return {url:location.href,title:document.title,text:txt,"
    "ready:document.readyState};"
    "})()"
)

#: 页面可见控件与结构快照 JS（与 ``coworker/connectors/browser_automation.py`` 共用同一份实现）。
SNAPSHOT_JS = """
() => {
  const visible = (el) => {
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    return style && style.visibility !== 'hidden' && style.display !== 'none' && rect.width > 0 && rect.height > 0;
  };
  const labelFor = (el) => {
    if (el.labels && el.labels.length) return Array.from(el.labels).map(l => l.innerText.trim()).filter(Boolean).join(' ');
    const id = el.getAttribute('id');
    if (id) {
      const label = document.querySelector(`label[for="${CSS.escape(id)}"]`);
      if (label) return label.innerText.trim();
    }
    return '';
  };
  const describe = (el, i) => ({
    index: i,
    tag: el.tagName.toLowerCase(),
    type: el.getAttribute('type') || '',
    id: el.getAttribute('id') || '',
    name: el.getAttribute('name') || '',
    role: el.getAttribute('role') || '',
    aria: el.getAttribute('aria-label') || '',
    label: labelFor(el),
    placeholder: el.getAttribute('placeholder') || '',
    text: (el.innerText || el.value || '').trim().slice(0, 200),
    href: el.getAttribute('href') || '',
    selectorHint: el.getAttribute('id') ? `#${CSS.escape(el.getAttribute('id'))}` : (el.getAttribute('name') ? `[name="${el.getAttribute('name')}"]` : '')
  });
  const controls = Array.from(document.querySelectorAll('a,button,input,textarea,select,[role="button"],[contenteditable="true"]'))
    .filter(visible)
    .slice(0, 120)
    .map(describe);
  return {
    title: document.title,
    url: location.href,
    text: document.body ? document.body.innerText : '',
    controls
  };
}
"""

_FIND_TARGET_JS = """
((target) => {
  const raw = String(target || '').trim();
  if (!raw) return null;
  const visible = (el) => {
    const s = window.getComputedStyle(el);
    const r = el.getBoundingClientRect();
    return s && s.visibility !== 'hidden' && s.display !== 'none' && r.width > 0 && r.height > 0;
  };
  const byText = (needle) => {
    const low = needle.toLowerCase();
    const cands = Array.from(document.querySelectorAll('a,button,input,textarea,select,[role="button"],[contenteditable="true"],label'));
    return cands.find((el) => visible(el) && ((el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('placeholder') || '').toLowerCase().includes(low))) || null;
  };
  if (raw.startsWith('text=')) {
    return byText(raw.slice(5).trim());
  }
  if (raw.startsWith('role=')) {
    const spec = raw.slice(5);
    const idx = spec.indexOf(':');
    const role = (idx >= 0 ? spec.slice(0, idx) : spec).trim().toLowerCase();
    const name = (idx >= 0 ? spec.slice(idx + 1) : '').trim().toLowerCase();
    const cands = Array.from(document.querySelectorAll('*')).filter((el) => {
      if (!visible(el)) return false;
      const r = (el.getAttribute('role') || '').toLowerCase();
      const tag = el.tagName.toLowerCase();
      const matchRole = r === role || (role === 'button' && (tag === 'button' || (tag === 'input' && ['button','submit'].includes((el.type||'').toLowerCase())))) || (role === 'link' && tag === 'a') || (role === 'textbox' && (tag === 'textarea' || tag === 'input'));
      if (!matchRole) return false;
      if (!name) return true;
      const label = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().toLowerCase();
      return label.includes(name);
    });
    return cands[0] || null;
  }
  try {
    const el = document.querySelector(raw);
    if (el) return el;
  } catch (_err) {
    return byText(raw);
  }
  return null;
})
"""


class CdpError(RuntimeError):
    """一次 CDP 调用失败（协议错误、连接断了、浏览器没起来）。"""


class CdpNavigationBlockedError(CdpError):
    """导航或跳转目标被 SSRF / 地址守卫阻断。"""


#: 具名拒绝原因：本机没有真浏览器。调用方据此走"标注的替身"那条路，**不是 skip**。
BROWSER_UNAVAILABLE = "browser_unavailable"


def find_chromium() -> Optional[str]:
    """一个可用的真浏览器可执行文件路径，或 ``None``（没装就如实说没装）。"""
    for name in ("SHARED_BROWSER_CHROMIUM", "CHROMIUM_PATH", "CHROME_PATH"):
        explicit = os.environ.get(name)
        if explicit and Path(explicit).is_file():
            return explicit
    for pattern in _BINARY_PATTERNS:
        matches = sorted(glob.glob(os.path.expanduser(pattern)))
        for match in reversed(matches):
            if Path(match).is_file():
                return match
    return None


class CdpConnection:
    """浏览器级 CDP 连接：一条 WebSocket，按 ``id`` 收响应，按 ``sessionId`` 分目标。"""

    def __init__(self, ws_url: str, *, open_timeout: float = 20.0) -> None:
        try:
            from websockets.sync.client import connect as ws_connect
        except Exception as exc:  # pragma: no cover - 依赖缺失要具名，不要静默
            raise CdpError(f"websockets 不可用，无法连 CDP：{exc}") from exc
        try:
            self._ws = ws_connect(ws_url, open_timeout=open_timeout, max_size=None)
        except Exception as exc:
            raise CdpError(f"连不上 CDP 端点 {ws_url}：{exc}") from exc
        self._id = 0
        self._event_handlers: dict[str, list[Callable[[dict[str, Any]], None]]] = {}

    def add_event_handler(
        self, method: str, handler: Callable[[dict[str, Any]], None]
    ) -> None:
        self._event_handlers.setdefault(method, []).append(handler)

    def remove_event_handler(
        self, method: str, handler: Callable[[dict[str, Any]], None]
    ) -> None:
        handlers = self._event_handlers.get(method)
        if not handlers:
            return
        try:
            handlers.remove(handler)
        except ValueError:
            pass
        if not handlers:
            self._event_handlers.pop(method, None)

    def _dispatch_event(self, payload: dict[str, Any]) -> None:
        method = payload.get("method")
        if not isinstance(method, str) or not method:
            return
        handlers = list(self._event_handlers.get(method) or ())
        for handler in handlers:
            try:
                handler(payload)
            except Exception:
                pass

    def send_noreply(
        self,
        method: str,
        params: Optional[dict[str, Any]] = None,
        *,
        session_id: Optional[str] = None,
    ) -> None:
        """发送一条 CDP 指令但不阻塞等待响应（供事件回调如 Fetch.failRequest/continueRequest 使用）。"""
        self._id += 1
        message: dict[str, Any] = {"id": self._id, "method": method, "params": params or {}}
        if session_id:
            message["sessionId"] = session_id
        try:
            self._ws.send(json.dumps(message))
        except Exception as exc:
            raise CdpError(f"CDP {method} 发送失败：{exc}") from exc

    def poll_events(self, timeout: float = 0.05) -> None:
        """在给定时间内消费并派发到达的 CDP 事件。"""
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            try:
                raw = self._ws.recv(timeout=remaining)
            except TimeoutError:
                return
            except Exception:
                return
            if isinstance(raw, (bytes, bytearray)):
                raw = raw.decode("utf-8", errors="replace")
            try:
                msg = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if isinstance(msg, dict) and "method" in msg and "id" not in msg:
                self._dispatch_event(msg)

    def call(
        self,
        method: str,
        params: Optional[dict[str, Any]] = None,
        *,
        session_id: Optional[str] = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        self._id += 1
        req_id = self._id
        message: dict[str, Any] = {"id": req_id, "method": method, "params": params or {}}
        if session_id:
            message["sessionId"] = session_id
        try:
            self._ws.send(json.dumps(message))
        except Exception as exc:
            raise CdpError(f"CDP {method} 发送失败：{exc}") from exc
        deadline = time.monotonic() + timeout
        while True:
            if time.monotonic() > deadline:
                raise CdpError(f"CDP {method} 超时（{timeout}s）")
            try:
                raw = self._ws.recv(timeout=max(0.1, deadline - time.monotonic()))
            except Exception as exc:
                raise CdpError(f"CDP {method} 收包失败：{exc}") from exc
            if isinstance(raw, (bytes, bytearray)):
                raw = raw.decode("utf-8", errors="replace")
            try:
                response = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if not isinstance(response, dict):
                continue
            if "id" not in response and "method" in response:
                self._dispatch_event(response)
                continue
            if response.get("id") != req_id:
                continue  # 别人的响应（含 send_noreply 的 ACK）跳过
            if response.get("error"):
                raise CdpError(f"CDP {method}: {response['error']}")
            return response.get("result") or {}

    def close(self) -> None:
        try:
            self._ws.close()
        except Exception:
            pass


def launch_shared_browser(
    *,
    binary: Optional[str] = None,
    host_resolver_rules: Optional[str] = None,
    **kw: Any,
) -> Chromium:
    """起一个真浏览器；**找不到就具名拒绝**（``browser_unavailable``），不假装有浏览器。

    调用方（e2e 门 / 未来的桌面宿主）据此分两条合法的路：有真浏览器 → 跑强判据；没有 →
    如实报告"本机没有真浏览器"，并在**标注的替身**上跑状态机与漏斗那部分。两条都不是 skip。
    """
    resolved = binary or find_chromium()
    if not resolved:
        raise CdpError(
            f"{BROWSER_UNAVAILABLE}：本机没有可用的浏览器可执行文件"
            "（设 SHARED_BROWSER_CHROMIUM 指向一个真浏览器，或先装一个）"
        )
    return Chromium(resolved, host_resolver_rules=host_resolver_rules, **kw)


class Chromium:
    """一个真浏览器进程 + 一个浏览器级 CDP 连接。

    ``host_resolver_rules`` 直接透给 ``--host-resolver-rules``：夹具需要让浏览器把某个
    主机名解析到本机的一个端口（真页面由本机 stdlib HTTP 服务器提供），而**地址守卫**看到
    的是那个主机名解析出来的（可公开的）地址。两条路互不干扰。
    """

    def __init__(
        self,
        binary: Optional[str] = None,
        *,
        host_resolver_rules: Optional[str] = None,
        extra_args: Sequence[str] = (),
        profile_dir: Optional[str] = None,
        startup_timeout: float = 25.0,
    ) -> None:
        resolved = binary or find_chromium()
        if not resolved:
            raise CdpError("找不到可用的浏览器可执行文件（设 SHARED_BROWSER_CHROMIUM 或装一个）")
        self.binary = resolved
        self._profile = profile_dir or tempfile.mkdtemp(prefix="kdna-shared-browser-")
        self._owns_profile = profile_dir is None
        args = [
            resolved,
            "--headless=new",
            "--remote-debugging-port=0",
            f"--user-data-dir={self._profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--no-sandbox",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-client-side-phishing-detection",
            # 一台配了系统代理的机器上，Chromium 会把请求以 absolute-form 发给代理，
            # 夹具那个本机服务就会看到整条 URL 而不是路径。共享浏览器要连的是地址本身，
            # 所以显式直连（--no-proxy-server），不受宿主代理设置影响。
            "--no-proxy-server",
            "--proxy-bypass-list=*",
            "--disable-default-apps",
            "--disable-sync",
            "--metrics-recording-only",
            "--mute-audio",
            "--window-size=1280,900",
        ]
        if host_resolver_rules:
            args.append(f"--host-resolver-rules={host_resolver_rules}")
        args.extend(str(a) for a in extra_args)
        args.append("about:blank")
        self._proc = subprocess.Popen(args, stdout=_DEVNULL, stderr=_DEVNULL)
        self._port = self._wait_for_devtools_port(startup_timeout)
        self._connection = CdpConnection(self._browser_ws_url())

    # -- 启动 ---------------------------------------------------------------
    def _wait_for_devtools_port(self, timeout: float) -> int:
        marker = Path(self._profile) / "DevToolsActivePort"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise CdpError(f"浏览器进程启动即退出（exit {self._proc.returncode}）")
            if marker.is_file():
                lines = marker.read_text(encoding="utf-8", errors="replace").splitlines()
                if lines and lines[0].strip().isdigit():
                    return int(lines[0].strip())
            time.sleep(0.05)
        raise CdpError(f"浏览器在 {timeout}s 内没有写出 DevToolsActivePort")

    def _browser_ws_url(self) -> str:
        import httpx

        endpoint = f"http://127.0.0.1:{self._port}/json/version"
        try:
            payload = httpx.get(endpoint, timeout=10.0).json()
        except Exception as exc:
            raise CdpError(f"读不到浏览器 CDP 端点 {endpoint}：{exc}") from exc
        ws_url = str(payload.get("webSocketDebuggerUrl") or "")
        if not ws_url:
            raise CdpError(f"浏览器没有给出 webSocketDebuggerUrl：{payload}")
        return ws_url

    # -- 目标 ---------------------------------------------------------------
    @property
    def port(self) -> int:
        return self._port

    def call(
        self, method: str, params: Optional[dict[str, Any]] = None, **kw: Any
    ) -> dict[str, Any]:
        return self._connection.call(method, params, **kw)

    def add_event_handler(
        self, method: str, handler: Callable[[dict[str, Any]], None]
    ) -> None:
        self._connection.add_event_handler(method, handler)

    def remove_event_handler(
        self, method: str, handler: Callable[[dict[str, Any]], None]
    ) -> None:
        self._connection.remove_event_handler(method, handler)

    def send_noreply(
        self,
        method: str,
        params: Optional[dict[str, Any]] = None,
        *,
        session_id: Optional[str] = None,
    ) -> None:
        self._connection.send_noreply(method, params, session_id=session_id)

    def poll_events(self, timeout: float = 0.05) -> None:
        self._connection.poll_events(timeout=timeout)

    def connect_browser(self) -> CdpConnection:
        """**另一个**浏览器级客户端。人侧视图走这条（同一浏览器、同一 target）。"""
        return CdpConnection(self._browser_ws_url())

    def new_target(self, url: str = "about:blank") -> str:
        result = self.call("Target.createTarget", {"url": url})
        target_id = str(result.get("targetId") or "")
        if not target_id:
            raise CdpError(f"Target.createTarget 没给 targetId：{result}")
        return target_id

    def close_target(self, target_id: str) -> None:
        try:
            self.call("Target.closeTarget", {"targetId": target_id})
        except CdpError:
            pass

    def close(self) -> None:
        self._connection.close()
        try:
            self._proc.terminate()
            self._proc.wait(timeout=10)
        except Exception:
            try:
                self._proc.kill()
                self._proc.wait(timeout=5)
            except Exception:
                pass
        if self._owns_profile:
            shutil.rmtree(self._profile, ignore_errors=True)


class PageSession:
    """一张页面上的一个 CDP 会话（``flatten``）。**同一个 target 可以有很多个**——
    agent 一个、人一个，读到的是同一张页面。

    ``caller`` 可以是 :class:`Chromium`（agent 走的那条连接），也可以是
    :meth:`Chromium.connect_browser` 拿到的**另一个**浏览器级连接（人侧走的那条）：两条
    连接附到**同一个** ``target_id``，就是"共用同一个浏览器"的技术含义。
    """

    def __init__(
        self,
        caller: Any,
        target_id: str,
        session_id: str,
        *,
        url_validator: Optional[Callable[[str], Optional[str]]] = None,
    ) -> None:
        self._caller = caller
        self.target_id = target_id
        self.session_id = session_id
        self._enabled = False
        self._url_validator = url_validator

    @classmethod
    def attach(
        cls,
        caller: Any,
        target_id: str,
        *,
        url_validator: Optional[Callable[[str], Optional[str]]] = None,
    ) -> "PageSession":
        attached = caller.call(
            "Target.attachToTarget", {"targetId": target_id, "flatten": True}
        )
        session_id = str(attached.get("sessionId") or "")
        if not session_id:
            raise CdpError(f"Target.attachToTarget 没给 sessionId：{attached}")
        page = cls(caller, target_id, session_id, url_validator=url_validator)
        page.enable()
        return page

    # -- 基础 ---------------------------------------------------------------
    def call(
        self, method: str, params: Optional[dict[str, Any]] = None, **kw: Any
    ) -> dict[str, Any]:
        return self._caller.call(method, params, session_id=self.session_id, **kw)

    def enable(self) -> None:
        if self._enabled:
            return
        self.call("Page.enable")
        self._enabled = True

    def evaluate(self, expression: str) -> Any:
        result = self.call(
            "Runtime.evaluate", {"expression": expression, "returnByValue": True}
        )
        if result.get("exceptionDetails"):
            detail = result["exceptionDetails"]
            raise CdpError(f"页面脚本抛错：{detail.get('text')} {detail.get('exception', {})}")
        return (result.get("result") or {}).get("value")

    def facts(self) -> dict[str, Any]:
        """当前这张页面的可见事实：``{url, title, text}``。"""
        value = self.evaluate(FACTS_JS) or {}
        return {
            "url": str(value.get("url") or ""),
            "title": str(value.get("title") or ""),
            "text": str(value.get("text") or ""),
        }

    def snapshot(self, *, max_chars: int = 20000) -> dict[str, Any]:
        """复用 ``SNAPSHOT_JS`` 抽取页面标题、URL、可见正文与可交互控件列表。"""
        data = self.evaluate(f"({SNAPSHOT_JS.strip()})()") or {}
        text = re.sub(r"\n{3,}", "\n\n", str(data.get("text") or ""))
        cap = max(1, min(int(max_chars or 20000), 100000))
        return {
            "title": str(data.get("title") or ""),
            "url": str(data.get("url") or ""),
            "text": text[:cap],
            "truncated": len(text) > cap,
            "controls": list(data.get("controls") or []),
        }

    def controls(self) -> list[dict[str, Any]]:
        """返回当前页面可见可交互控件（复用 ``SNAPSHOT_JS``）。"""
        return list(self.snapshot().get("controls") or [])

    def screenshot(self, format: str = "png", *, full_page: bool = False) -> bytes:
        """经 CDP ``Page.captureScreenshot`` 抓取当前页面图像字节。"""
        fmt = str(format or "png").strip().lower()
        if fmt not in ("png", "jpeg", "webp"):
            raise CdpError(f"不支持的截图格式：{format!r}（仅支持 png/jpeg/webp）")
        self.enable()
        params: dict[str, Any] = {"format": fmt}
        if full_page:
            params["captureBeyondViewport"] = True
        result = self.call("Page.captureScreenshot", params)
        raw_b64 = str(result.get("data") or "")
        if not raw_b64:
            raise CdpError("CDP Page.captureScreenshot 未返回图片数据")
        try:
            return base64.b64decode(raw_b64)
        except Exception as exc:
            raise CdpError(f"CDP 截图 base64 解码失败：{exc}") from exc

    def _default_url_validator(self) -> Callable[[str], Optional[str]]:
        if self._url_validator is not None:
            return self._url_validator
        from .runtime import validate_navigation_url

        return validate_navigation_url

    def reset_to_blank(self) -> None:
        """强制导航回 ``about:blank``（用于阻断越界跳转后清空页面）。"""
        try:
            self.call("Page.navigate", {"url": "about:blank"})
        except Exception:
            pass

    def navigate(
        self,
        url: str,
        *,
        settle: float = 0.15,
        timeout: float = 20.0,
        url_validator: Optional[Callable[[str], Optional[str]]] = None,
    ) -> str:
        """真导航：启用 CDP ``Fetch.requestPaused`` 逐跳校验 + 导航后复检 ``final_url``。

        任何初始 URL、HTTP 3xx 跳转或 meta-refresh/JS 跳转落入非公网/非法协议目标，
        立即以 ``Fetch.failRequest`` 阻断，并强制回退 ``about:blank`` 抛出
        :class:`CdpNavigationBlockedError`。
        """
        validator = url_validator if url_validator is not None else self._default_url_validator()
        initial_blocked = validator(url)
        if initial_blocked:
            raise CdpNavigationBlockedError(f"navigation blocked ({url}): {initial_blocked}")

        self.enable()
        blocked_nav: list[tuple[str, str]] = []
        fetch_enabled = False
        add_handler = getattr(self._caller, "add_event_handler", None)
        remove_handler = getattr(self._caller, "remove_event_handler", None)
        send_noreply = getattr(self._caller, "send_noreply", None)
        poll_events = getattr(self._caller, "poll_events", None)

        def _on_request_paused(event: dict[str, Any]) -> None:
            ev_sid = event.get("sessionId")
            if ev_sid and ev_sid != self.session_id:
                return
            params = event.get("params") or {}
            req_id = str(params.get("requestId") or "")
            if not req_id:
                return
            req = params.get("request") or {}
            req_url = str(req.get("url") or "")
            resource_type = str(params.get("resourceType") or "")
            # Allow internal about:blank reset only; validate all documents and all http(s) requests.
            check_target = False
            if resource_type == "Document":
                check_target = req_url.strip().lower() != "about:blank"
            elif req_url.strip().lower().startswith(("http://", "https://")):
                check_target = True
            reason = validator(req_url) if check_target else None
            if reason is not None:
                if resource_type == "Document" or not blocked_nav:
                    blocked_nav.append((req_url, reason))
                try:
                    if callable(send_noreply):
                        send_noreply(
                            "Fetch.failRequest",
                            {"requestId": req_id, "errorReason": "BlockedByClient"},
                            session_id=self.session_id,
                        )
                    else:
                        self.call(
                            "Fetch.failRequest",
                            {"requestId": req_id, "errorReason": "BlockedByClient"},
                        )
                except Exception:
                    pass
                return
            try:
                if callable(send_noreply):
                    send_noreply(
                        "Fetch.continueRequest",
                        {"requestId": req_id},
                        session_id=self.session_id,
                    )
                else:
                    self.call("Fetch.continueRequest", {"requestId": req_id})
            except Exception:
                pass

        if callable(add_handler):
            add_handler("Fetch.requestPaused", _on_request_paused)
            try:
                self.call(
                    "Fetch.enable",
                    {"patterns": [{"urlPattern": "*", "requestStage": "Request"}]},
                )
                fetch_enabled = True
            except CdpError:
                fetch_enabled = False

        try:
            self.call("Page.navigate", {"url": url})
            deadline = time.monotonic() + timeout
            url_now = ""
            while time.monotonic() < deadline:
                if callable(poll_events):
                    poll_events(0.05)
                if blocked_nav:
                    break
                try:
                    state = self.evaluate("document.readyState") or ""
                except CdpError:
                    state = ""
                if state:
                    url_now = str(self.evaluate("location.href") or "")
                    if state == "complete":
                        break
                if not callable(poll_events):
                    time.sleep(0.05)
            if settle and not blocked_nav:
                settle_deadline = time.monotonic() + settle
                while time.monotonic() < settle_deadline:
                    if callable(poll_events):
                        poll_events(min(0.05, max(0.01, settle_deadline - time.monotonic())))
                    else:
                        time.sleep(min(0.05, max(0.01, settle_deadline - time.monotonic())))
                    if blocked_nav:
                        break
            if blocked_nav:
                bad_target, bad_reason = blocked_nav[0]
                if fetch_enabled:
                    try:
                        self.call("Fetch.disable")
                    except Exception:
                        pass
                    fetch_enabled = False
                self.reset_to_blank()
                raise CdpNavigationBlockedError(
                    f"redirect/navigation blocked ({bad_target}): {bad_reason}"
                )
            try:
                final_url = str(self.evaluate("location.href") or "") or url_now
            except CdpError:
                final_url = url_now
            if final_url:
                final_blocked = validator(final_url)
                if final_blocked:
                    if fetch_enabled:
                        try:
                            self.call("Fetch.disable")
                        except Exception:
                            pass
                        fetch_enabled = False
                    self.reset_to_blank()
                    raise CdpNavigationBlockedError(
                        f"redirected to blocked URL ({final_url}): {final_blocked}"
                    )
            return final_url
        finally:
            if fetch_enabled:
                try:
                    self.call("Fetch.disable")
                except Exception:
                    pass
            if callable(remove_handler):
                remove_handler("Fetch.requestPaused", _on_request_paused)

    def click_selector(self, selector: str) -> None:
        """真交互：``HTMLElement.click()`` 会像用户点击一样派发事件（含表单提交）。

        点完等页面落定（``location.href`` 变了就再等 ``readyState``）——点击常常会触发导航，
        不等就回头读事实会读到上一张页面。支持 CSS 选择器以及 ``text=`` / ``role=`` 定位。
        """
        before = str(self.evaluate("location.href") or "")
        ok = self.evaluate(
            f"(() => {{const el = ({_FIND_TARGET_JS.strip()})({json.dumps(selector)});"
            "if(!el){return false;}el.click();return true;})()"
        )
        if not ok:
            raise CdpError(f"页面上找不到要点的元素：{selector}")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            try:
                now = str(self.evaluate("location.href") or "")
                state = str(self.evaluate("document.readyState") or "")
            except CdpError:
                now, state = "", ""
            if now != before and state == "complete":
                time.sleep(0.2)
                return
            time.sleep(0.05)

    def type_selector(self, selector: str, text: str, *, clear: bool = True) -> None:
        ok = self.evaluate(
            f"(() => {{const el = ({_FIND_TARGET_JS.strip()})({json.dumps(selector)});"
            "if(!el){return false;}el.focus();"
            f"const next = {json.dumps(text)};"
            f"const clear = {'true' if clear else 'false'};"
            "if (el.isContentEditable) {"
            "  el.textContent = clear ? next : ((el.textContent || '') + next);"
            "} else {"
            "  el.value = clear ? next : ((el.value || '') + next);"
            "}"
            "el.dispatchEvent(new Event('input',{bubbles:true}));"
            "el.dispatchEvent(new Event('change',{bubbles:true}));return true;})()"
        )
        if not ok:
            raise CdpError(f"页面上找不到要填的元素：{selector}")

    def select_selector(self, selector: str, value: str) -> None:
        ok = self.evaluate(
            f"(() => {{const el = ({_FIND_TARGET_JS.strip()})({json.dumps(selector)});"
            "if(!el || el.tagName.toLowerCase() !== 'select'){return false;}"
            f"const want = {json.dumps(value)};"
            "let matched = false;"
            "for (const opt of Array.from(el.options || [])) {"
            "  if (opt.value === want || (opt.text || '').trim() === want) {"
            "    el.value = opt.value; matched = true; break;"
            "  }"
            "}"
            "if (!matched) return false;"
            "el.dispatchEvent(new Event('input',{bubbles:true}));"
            "el.dispatchEvent(new Event('change',{bubbles:true}));return true;})()"
        )
        if not ok:
            raise CdpError(f"页面上找不到下拉框或选项：{selector} -> {value}")

    def wait_for_selector(self, selector: str, *, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.05, timeout)
        while time.monotonic() < deadline:
            try:
                found = self.evaluate(
                    f"Boolean(({_FIND_TARGET_JS.strip()})({json.dumps(selector)}))"
                )
            except CdpError:
                found = False
            if found:
                return True
            time.sleep(0.05)
        return False

    def close(self) -> None:
        try:
            self._caller.call("Target.detachFromTarget", {"sessionId": self.session_id})
        except CdpError:
            pass

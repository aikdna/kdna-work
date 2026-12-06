"""Playwright-backed browser automation tools for Cowork.

The dependency is optional. If Playwright or its browser binaries are not installed, the
tools return a clear setup error instead of breaking engine construction.
"""

from __future__ import annotations

import base64
import re
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Callable, Optional

from coworker.tools import schema as ai

from ..browser.cdp import SNAPSHOT_JS as _SNAPSHOT_JS
from ..browser.runtime import (
    get_browser_runtime,
    resolve_safe_screenshot_path,
    validate_navigation_url,
    write_screenshot_bytes_nofollow,
)
from ..browser.session import (
    ADDRESS_GUARD_REFUSED,
    AGENT_BLOCKED_BY_HUMAN,
    AGENT_BLOCKED_PAUSED,
    SESSION_CLOSED,
    SessionState,
)
from ..web.guard import check_url


def _meta(
    name: str, *, approval: bool = False, capabilities: Optional[list[str]] = None
):
    return ai.ToolMetadata(
        name=name,
        category="connector",
        risk_level="medium" if approval else "low",
        capabilities=capabilities or ["browser"],
        requires_approval=approval,
    )


def _schema(
    name: str, description: str, properties: dict[str, Any], required: list[str]
) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


def _attach(fn: Callable[..., Any], schema: dict[str, Any], *, approval: bool = True):
    from .tool_defs import approval_for_tool

    name = schema["function"]["name"]
    # §36: the tool registry's read/write kind wins for registered tools — reads never gate.
    approval = approval_for_tool(name, default=approval)
    fn.__coworker_schema__ = schema
    fn.__aisuite_tool_metadata__ = _meta(name, approval=approval)
    fn.__doc__ = schema["function"]["description"]
    return fn


class _BrowserController:
    def __init__(self, cdp_endpoint: Optional[str] = None) -> None:
        # B5 §10.2 — dual mode. None (default) → launch a dedicated headless Chromium;
        # a CDP endpoint → ATTACH the user's Chrome via connect_over_cdp (logged-in
        # state). CDP unreachable FAILS CLOSED with an explicit error — never a silent
        # fallback to headless (a task that declared logged-in state must not get an
        # unauthenticated run).
        self._cdp_endpoint = (cdp_endpoint or "").strip() or None
        self._lock = threading.RLock()
        self._playwright = None
        self._browser = None
        self._context = None
        self._page = None
        self._error: Optional[str] = None
        self._human_locked: bool = False
        self._paused: bool = False
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="coworker-browser"
        )
        self._state: dict[str, Any] = {
            "open": False,
            "url": "",
            "title": "",
            "status": "closed",
            "last_action": "",
            "last_result": "",
            "last_error": "",
            "screenshot_data_url": "",
            "updated_at": None,
            "controls": [],
        }

    def _touch(self, **changes: Any) -> None:
        self._state.update(changes)
        self._state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def _refresh_page_state(self) -> None:
        if self._page is None:
            self._touch(open=False, status="closed", url="", title="", controls=[])
            return
        try:
            snap = _snapshot(self._page, 2000)
            self._touch(
                open=True,
                status="open",
                url=self._page.url,
                title=self._page.title(),
                controls=snap.get("controls", [])[:30],
            )
        except Exception as exc:
            self._touch(open=True, status="error", last_error=str(exc))

    def _setup_error(self, exc: Exception) -> dict[str, str]:
        return {
            "error": (
                "Interactive browser automation requires Playwright. Install it with "
                "`pip install playwright` and `python -m playwright install chromium`."
            ),
            "details": str(exc),
        }

    def page(self):
        with self._lock:
            if self._error:
                return None, {"error": self._error}
            if self._page is not None:
                return self._page, None
            try:
                from playwright.sync_api import sync_playwright

                self._playwright = sync_playwright().start()
                if self._cdp_endpoint:
                    # B5 §10.2 CDP attach: connect to the user's Chrome. Unreachable →
                    # explicit fail-closed error; NEVER silently fall back to headless.
                    self._browser = self._playwright.chromium.connect_over_cdp(
                        self._cdp_endpoint
                    )
                    default_ctx = next(
                        (c for c in self._browser.contexts if c.pages), None
                    )
                    if default_ctx is not None:
                        self._context = default_ctx
                        self._page = default_ctx.pages[0]
                    else:
                        self._context = self._browser.contexts[0] if self._browser.contexts else None
                        if self._context is None:
                            raise RuntimeError("CDP browser has no usable context")
                        self._page = self._context.new_page()
                else:
                    self._browser = self._playwright.chromium.launch(headless=True)
                    self._context = self._browser.new_context(
                        viewport={"width": 1280, "height": 900}
                    )
                    self._page = self._context.new_page()
                self._touch(
                    open=True,
                    status="open",
                    last_action="open browser"
                    + (f" (cdp: {self._cdp_endpoint})" if self._cdp_endpoint else ""),
                    last_error="",
                )
                return self._page, None
            except Exception as exc:
                detail = str(exc)
                if self._cdp_endpoint and self._page is None:
                    # Fail-closed: a declared CDP attach that cannot connect must not
                    # degrade to a headless run.
                    err = (
                        "CDP endpoint unreachable — could not attach to Chrome at "
                        f"{self._cdp_endpoint}. Check --remote-debugging-port and that "
                        "Chrome is running, or switch the task back to headless mode."
                    )
                    self._touch(open=False, status="error", last_error=f"{err} ({detail[:200]})")
                    return None, {"error": err, "details": detail}
                self._touch(open=False, status="error", last_error=str(exc))
                return None, self._setup_error(exc)

    def _submit(self, fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        return self._executor.submit(fn).result()

    def close(self) -> dict[str, Any]:
        return self._submit(self._close_locked)

    def _close_locked(self) -> dict[str, Any]:
        with self._lock:
            try:
                if self._context is not None:
                    self._context.close()
                if self._browser is not None:
                    self._browser.close()
                if self._playwright is not None:
                    self._playwright.stop()
            except Exception as exc:
                return {"error": str(exc)}
            finally:
                self._playwright = None
                self._browser = None
                self._context = None
                self._page = None
                self._human_locked = False
                self._paused = False
                self._touch(open=False, status="closed", url="", title="", controls=[])
            return {"ok": True}

    def state(self) -> dict[str, Any]:
        return self._submit(self._state_locked)

    def _state_locked(self) -> dict[str, Any]:
        with self._lock:
            self._refresh_page_state()
            return dict(self._state)

    def screenshot(self, *, create: bool = False) -> dict[str, Any]:
        return self._submit(lambda: self._screenshot_locked(create=create))

    def _screenshot_locked(self, *, create: bool = False) -> dict[str, Any]:
        with self._lock:
            if not create and self._page is None:
                return {
                    "ok": False,
                    "refused": True,
                    "reason": SESSION_CLOSED,
                    "detail": "共享浏览器会话尚未打开或已关闭",
                    "error": "shared browser session is closed",
                }
            page, err = self.page()
            if err:
                return err
            try:
                png = page.screenshot(full_page=False)
                data_url = "data:image/png;base64," + base64.b64encode(png).decode(
                    "ascii"
                )
                self._touch(
                    screenshot_data_url=data_url,
                    last_action="screenshot",
                    last_result="ok",
                    last_error="",
                )
                self._refresh_page_state()
                return {"ok": True, **dict(self._state)}
            except Exception as exc:
                self._touch(
                    last_action="screenshot", last_result="error", last_error=str(exc)
                )
                return {"error": str(exc)}

    def call(self, action: str, fn: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            with self._lock:
                page, err = self.page()
                if err:
                    return err
                self._touch(last_action=action, last_result="running", last_error="")
                try:
                    out = fn(page)
                except Exception as exc:
                    out = {"error": str(exc)}
                if "error" in out:
                    self._touch(
                        last_action=action,
                        last_result="error",
                        last_error=str(out["error"]),
                    )
                else:
                    self._refresh_page_state()
                    self._touch(last_action=action, last_result="ok", last_error="")
                return out

        return self._submit(run)


_BROWSER = _BrowserController()


def _playwright_available() -> bool:
    """检查 Playwright 是否可用（兼容测试注入的 ``sys.modules['playwright.sync_api']``）。"""
    if "playwright.sync_api" in sys.modules:
        return True
    try:
        return find_spec("playwright") is not None
    except (ImportError, ValueError):
        return False


def _should_use_shared_runtime() -> bool:
    """是否走 ``BrowserRuntimeManager`` + ``SharedBrowserSession``（CDP 路径）。

    规则：
    * 若显式配置了外部 ``cdp_endpoint``（附着用户个人 Chrome），严禁静默降级，必须走
      Playwright ``connect_over_cdp`` 的 fail-closed 路径；
    * 否则只要共享运行时已活跃（含 ``human-driving`` / ``paused``），或本机未安装 Playwright
      且 Playwright 页面未打开，即无缝走 ``BrowserRuntimeManager`` + ``SharedBrowserSession``。
    """
    if _BROWSER._cdp_endpoint:
        return False
    runtime = get_browser_runtime()
    if runtime.is_active():
        return True
    if not _playwright_available() and not _BROWSER._state.get("open"):
        return True
    return False


def _agent_blocked_by_runtime(op: str) -> Optional[dict[str, Any]]:
    """当共享运行时或旧 Playwright 控制器处于 ``human-driving`` / ``paused`` 时，硬阻断一切 agent 工具。

    该检查先于 ``_should_use_shared_runtime()`` 执行，确保即使已装 Playwright 或设置了
    ``cdp_endpoint``，agent 也绝无法绕过人机接管或暂停锁。
    """
    runtime = get_browser_runtime()
    sess = runtime.session
    if sess is not None and sess.state in (SessionState.HUMAN_DRIVING, SessionState.PAUSED):
        return runtime.require_agent_active(op)
    if _BROWSER._human_locked:
        detail = f"人已接管（human-driving），agent 停手；{op} 被拒"
        return {
            "ok": False,
            "refused": True,
            "reason": AGENT_BLOCKED_BY_HUMAN,
            "detail": detail,
            "error": detail,
            "session_state": SessionState.HUMAN_DRIVING.value,
        }
    if _BROWSER._paused:
        detail = f"会话处于 paused，agent 不得操作；{op} 被拒"
        return {
            "ok": False,
            "refused": True,
            "reason": AGENT_BLOCKED_PAUSED,
            "detail": detail,
            "error": detail,
            "session_state": SessionState.PAUSED.value,
        }
    return None


def browser_state() -> dict[str, Any]:
    runtime = get_browser_runtime()
    if _should_use_shared_runtime() or (
        not _BROWSER._state.get("open") and not _BROWSER._cdp_endpoint
    ):
        return runtime.state()
    st = _BROWSER.state()
    is_open = bool(st.get("open"))
    if not is_open:
        sess_state = SessionState.CLOSED.value
        owner = ""
    elif _BROWSER._human_locked:
        sess_state = SessionState.HUMAN_DRIVING.value
        owner = "human"
    elif _BROWSER._paused:
        sess_state = SessionState.PAUSED.value
        owner = ""
    else:
        sess_state = SessionState.AGENT_DRIVING.value
        owner = "agent"
    st.setdefault("session_state", sess_state)
    st.setdefault("surface_id", "")
    st.setdefault("owner", owner)
    st.setdefault("pending_approval_count", 0)
    st.setdefault("pending_approvals", [])
    st.setdefault("voided_approvals", [])
    st.setdefault("voided_approval_count", len(st["voided_approvals"]))
    st.setdefault("recent_events", [])
    st.setdefault("cdp_available", runtime.cdp_available())
    return st


def browser_take_screenshot(*, create: bool = False) -> dict[str, Any]:
    if _should_use_shared_runtime():
        return get_browser_runtime().screenshot(create=create)
    return _BROWSER.screenshot(create=create)


def browser_close_session() -> dict[str, Any]:
    runtime = get_browser_runtime()
    _BROWSER._human_locked = False
    _BROWSER._paused = False
    if runtime.is_active():
        res = runtime.close(by="human")
        if _BROWSER._page is not None:
            _BROWSER.close()
        return res
    if _should_use_shared_runtime():
        return runtime.close(by="human")
    return _BROWSER.close()


def browser_take_over(reason: str = "") -> dict[str, Any]:
    runtime = get_browser_runtime()
    if runtime.is_active():
        res = runtime.take_over(by="human", reason=reason)
        if res.get("ok") and _BROWSER._state.get("open"):
            _BROWSER._human_locked = True
            _BROWSER._paused = False
        return res
    if _BROWSER._state.get("open"):
        _BROWSER._human_locked = True
        _BROWSER._paused = False
        return {
            "ok": True,
            "state": SessionState.HUMAN_DRIVING.value,
            "session_state": SessionState.HUMAN_DRIVING.value,
            "surface_id": "",
            "pending_approval_count": 0,
            "voided_approvals": [],
            "voided_approval_count": 0,
        }
    return runtime.take_over(by="human", reason=reason)


def browser_hand_back(reason: str = "") -> dict[str, Any]:
    runtime = get_browser_runtime()
    if runtime.is_active():
        res = runtime.hand_back(by="human", reason=reason)
        if res.get("ok"):
            _BROWSER._human_locked = False
        return res
    if _BROWSER._state.get("open") and _BROWSER._human_locked:
        _BROWSER._human_locked = False
        return {
            "ok": True,
            "state": SessionState.AGENT_DRIVING.value,
            "session_state": SessionState.AGENT_DRIVING.value,
            "surface_id": "",
            "pending_approval_count": 0,
            "voided_approvals": [],
            "voided_approval_count": 0,
        }
    return runtime.hand_back(by="human", reason=reason)


def browser_pause(reason: str = "") -> dict[str, Any]:
    runtime = get_browser_runtime()
    if runtime.is_active():
        res = runtime.pause(by="human", reason=reason)
        if res.get("ok") and _BROWSER._state.get("open"):
            _BROWSER._paused = True
        return res
    if _BROWSER._state.get("open"):
        _BROWSER._paused = True
        return {
            "ok": True,
            "state": SessionState.PAUSED.value,
            "session_state": SessionState.PAUSED.value,
            "surface_id": "",
            "pending_approval_count": 0,
            "voided_approvals": [],
            "voided_approval_count": 0,
        }
    return runtime.pause(by="human", reason=reason)


def browser_resume(reason: str = "") -> dict[str, Any]:
    runtime = get_browser_runtime()
    if runtime.is_active():
        res = runtime.resume(by="human", reason=reason)
        if res.get("ok"):
            _BROWSER._paused = False
            _BROWSER._human_locked = False
        return res
    if _BROWSER._state.get("open") and _BROWSER._paused:
        _BROWSER._paused = False
        _BROWSER._human_locked = False
        return {
            "ok": True,
            "state": SessionState.AGENT_DRIVING.value,
            "session_state": SessionState.AGENT_DRIVING.value,
            "surface_id": "",
            "pending_approval_count": 0,
            "voided_approvals": [],
            "voided_approval_count": 0,
        }
    return runtime.resume(by="human", reason=reason)


def browser_navigate(url: str, *, by: str = "human") -> dict[str, Any]:
    return get_browser_runtime().navigate(url, by=by)


def _cap(value: int, default: int = 20000, upper: int = 100000) -> int:
    try:
        return max(1, min(int(value or default), upper))
    except Exception:
        return default


def _target_locator(page, target: str):
    target = target.strip()
    if target.startswith("text="):
        return page.get_by_text(target[5:], exact=False).first
    if target.startswith("role="):
        role_name = target[5:]
        role, _, name = role_name.partition(":")
        return page.get_by_role(role.strip(), name=name.strip() or None).first
    try:
        return page.locator(target).first
    except Exception:
        return page.get_by_text(target, exact=False).first


def _safe_call(fn: Callable[[], Any]) -> dict[str, Any]:
    try:
        return fn()
    except Exception as exc:
        return {"error": str(exc)}


def _browser_call(action: str, fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    return _BROWSER.call(action, lambda _page: fn())


def _snapshot(page, max_chars: int) -> dict[str, Any]:
    data = page.evaluate(_SNAPSHOT_JS)
    text = re.sub(r"\n{3,}", "\n\n", str(data.get("text") or ""))
    cap = _cap(max_chars)
    return {
        "title": data.get("title"),
        "url": data.get("url"),
        "text": text[:cap],
        "truncated": len(text) > cap,
        "controls": data.get("controls") or [],
    }


def make_browser_automation_tools(
    cdp_endpoint: Optional[str] = None,
) -> list[Callable[..., Any]]:
    """B5 §10.2 — build the browser toolset for one engine's session. `cdp_endpoint`
    None (default) → dedicated headless Chromium; set → attach the user's Chrome
    (connect_over_cdp, logged-in state). The shared controller takes the mode for this
    session's tools; a fresh session gets a clean controller."""
    if cdp_endpoint:
        _BROWSER._cdp_endpoint = (cdp_endpoint or "").strip() or None
    tools: list[Callable[..., Any]] = []

    def browser_open_url(
        url: str, wait_until: str = "domcontentloaded"
    ) -> dict[str, Any]:
        blocked_state = _agent_blocked_by_runtime("navigate")
        if blocked_state is not None:
            return blocked_state
        # Strict scheme + SSRF guard (rejects file://, javascript:, data:, metadata, private IPs).
        blocked = validate_navigation_url(url) or check_url(url)
        if blocked:
            return {"error": blocked}
        if _should_use_shared_runtime():
            return get_browser_runtime().navigate(url, by="agent")

        def _goto_checked(page):
            page.goto(url, wait_until=wait_until, timeout=30000)
            final_url = str(getattr(page, "url", "") or "")
            post_blocked = validate_navigation_url(final_url) if final_url else None
            if post_blocked:
                try:
                    page.goto("about:blank", timeout=5000)
                except Exception:
                    pass
                detail = f"redirected to blocked URL ({final_url}): {post_blocked}"
                return {
                    "ok": False,
                    "refused": True,
                    "reason": ADDRESS_GUARD_REFUSED,
                    "detail": detail,
                    "error": detail,
                }
            return {"ok": True, "url": final_url}

        return _BROWSER.call("open_url", _goto_checked)

    browser_open_url.__name__ = "browser_open_url"
    tools.append(
        _attach(
            browser_open_url,
            _schema(
                "browser_open_url",
                "Open a URL in the local Playwright browser session.",
                {"url": {"type": "string"}, "wait_until": {"type": "string"}},
                ["url"],
            ),
            approval=True,
        )
    )

    def browser_snapshot(max_chars: int = 20000) -> dict[str, Any]:
        blocked_state = _agent_blocked_by_runtime("snapshot")
        if blocked_state is not None:
            return blocked_state
        if _should_use_shared_runtime():
            return get_browser_runtime().snapshot(by="agent", max_chars=max_chars)
        return _BROWSER.call("snapshot", lambda page: _snapshot(page, max_chars))

    browser_snapshot.__name__ = "browser_snapshot"
    tools.append(
        _attach(
            browser_snapshot,
            _schema(
                "browser_snapshot",
                "Return the current page text plus visible controls and selector hints.",
                {"max_chars": {"type": "integer"}},
                [],
            ),
            approval=True,
        )
    )

    def browser_get_text(max_chars: int = 20000) -> dict[str, Any]:
        blocked_state = _agent_blocked_by_runtime("get_text")
        if blocked_state is not None:
            return blocked_state
        if _should_use_shared_runtime():
            return get_browser_runtime().read(by="agent", max_chars=max_chars)

        def run(page):
            text = re.sub(
                r"\n{3,}", "\n\n", page.locator("body").inner_text(timeout=5000)
            )
            cap = _cap(max_chars)
            return {
                "url": page.url,
                "title": page.title(),
                "text": text[:cap],
                "truncated": len(text) > cap,
            }

        return _BROWSER.call("get_text", run)

    browser_get_text.__name__ = "browser_get_text"
    tools.append(
        _attach(
            browser_get_text,
            _schema(
                "browser_get_text",
                "Read visible text from the current browser page.",
                {"max_chars": {"type": "integer"}},
                [],
            ),
            approval=True,
        )
    )

    def browser_click(target: str) -> dict[str, Any]:
        blocked_state = _agent_blocked_by_runtime("click")
        if blocked_state is not None:
            return blocked_state
        if _should_use_shared_runtime():
            return get_browser_runtime().click(target, by="agent", host_approved=True)
        return _BROWSER.call(
            "click",
            lambda page: (
                _target_locator(page, target).click(timeout=10000),
                {"ok": True, "url": page.url},
            )[1],
        )

    browser_click.__name__ = "browser_click"
    tools.append(
        _attach(
            browser_click,
            _schema(
                "browser_click",
                "Click a visible page element by CSS selector, text=label, role=button:Name, or text fallback. Requires approval.",
                {"target": {"type": "string"}},
                ["target"],
            ),
            approval=True,
        )
    )

    def browser_type(target: str, text: str, clear: bool = True) -> dict[str, Any]:
        blocked_state = _agent_blocked_by_runtime("type")
        if blocked_state is not None:
            return blocked_state
        if _should_use_shared_runtime():
            return get_browser_runtime().type_text(
                target, text, by="agent", clear=clear, host_approved=True
            )

        def run(page):
            loc = _target_locator(page, target)
            if clear:
                loc.fill(text, timeout=10000)
            else:
                loc.type(text, timeout=10000)
            return {"ok": True, "url": page.url}

        return _BROWSER.call("type", run)

    browser_type.__name__ = "browser_type"
    tools.append(
        _attach(
            browser_type,
            _schema(
                "browser_type",
                "Fill or type into an input, textarea, or editable element. Requires approval.",
                {
                    "target": {"type": "string"},
                    "text": {"type": "string"},
                    "clear": {"type": "boolean"},
                },
                ["target", "text"],
            ),
            approval=True,
        )
    )

    def browser_select(target: str, value: str) -> dict[str, Any]:
        blocked_state = _agent_blocked_by_runtime("select")
        if blocked_state is not None:
            return blocked_state
        if _should_use_shared_runtime():
            return get_browser_runtime().select(
                target, value, by="agent", host_approved=True
            )
        return _BROWSER.call(
            "select",
            lambda page: (
                _target_locator(page, target).select_option(value, timeout=10000),
                {"ok": True, "url": page.url},
            )[1],
        )

    browser_select.__name__ = "browser_select"
    tools.append(
        _attach(
            browser_select,
            _schema(
                "browser_select",
                "Select an option in a dropdown by selector and option value/label. Requires approval.",
                {"target": {"type": "string"}, "value": {"type": "string"}},
                ["target", "value"],
            ),
            approval=True,
        )
    )

    def browser_upload_file(target: str, path: str) -> dict[str, Any]:
        blocked_state = _agent_blocked_by_runtime("upload_file")
        if blocked_state is not None:
            return blocked_state
        if _should_use_shared_runtime():
            blocked = get_browser_runtime().require_agent_active("upload_file")
            if blocked is not None:
                return blocked
            return {"error": "browser_upload_file requires Playwright"}
        file_path = Path(path).expanduser().resolve()
        if not file_path.exists():
            return {"error": f"file not found: {file_path}"}
        return _BROWSER.call(
            "upload_file",
            lambda page: (
                _target_locator(page, target).set_input_files(
                    str(file_path), timeout=10000
                ),
                {"ok": True, "path": str(file_path)},
            )[1],
        )

    browser_upload_file.__name__ = "browser_upload_file"
    tools.append(
        _attach(
            browser_upload_file,
            _schema(
                "browser_upload_file",
                "Upload a local file through a file input. Requires approval.",
                {"target": {"type": "string"}, "path": {"type": "string"}},
                ["target", "path"],
            ),
            approval=True,
        )
    )

    def browser_wait(milliseconds: int = 1000, target: str = "") -> dict[str, Any]:
        blocked_state = _agent_blocked_by_runtime("wait")
        if blocked_state is not None:
            return blocked_state
        if _should_use_shared_runtime():
            return get_browser_runtime().wait(
                milliseconds=milliseconds, target=target, by="agent"
            )

        def run(page):
            if target:
                _target_locator(page, target).wait_for(
                    timeout=max(1, int(milliseconds or 1000))
                )
            else:
                page.wait_for_timeout(max(1, min(int(milliseconds or 1000), 30000)))
            return {"ok": True, "url": page.url}

        return _BROWSER.call("wait", run)

    browser_wait.__name__ = "browser_wait"
    tools.append(
        _attach(
            browser_wait,
            _schema(
                "browser_wait",
                "Wait for a duration or for a target element to appear.",
                {"milliseconds": {"type": "integer"}, "target": {"type": "string"}},
                [],
            ),
            approval=True,
        )
    )

    def browser_screenshot(path: str = "") -> dict[str, Any]:
        blocked_state = _agent_blocked_by_runtime("screenshot")
        if blocked_state is not None:
            return blocked_state
        if _should_use_shared_runtime():
            return get_browser_runtime().screenshot_to_file(
                path=path, by="agent", full_page=True
            )

        runtime = get_browser_runtime()
        out, path_err = resolve_safe_screenshot_path(path, workspace=runtime._workspace)
        if path_err is not None or out is None:
            msg = path_err or "invalid screenshot path"
            return {
                "ok": False,
                "refused": True,
                "reason": "screenshot_path_refused",
                "detail": msg,
                "error": msg,
            }

        def run(page):
            fmt = "jpeg" if out.suffix.lower() in (".jpg", ".jpeg") else "png"
            try:
                raw = page.screenshot(full_page=True, type=fmt)
            except TypeError:
                raw = page.screenshot(full_page=True)
            write_screenshot_bytes_nofollow(out, bytes(raw))
            return {"ok": True, "path": str(out), "url": page.url}

        return _BROWSER.call("screenshot", run)

    browser_screenshot.__name__ = "browser_screenshot"
    tools.append(
        _attach(
            browser_screenshot,
            _schema(
                "browser_screenshot",
                "Save a full-page screenshot (.png/.jpg/.jpeg) inside the managed screenshot or workspace directory and return the local path.",
                {"path": {"type": "string"}},
                [],
            ),
            approval=True,
        )
    )

    def browser_close() -> dict[str, Any]:
        blocked_state = _agent_blocked_by_runtime("close")
        if blocked_state is not None:
            return blocked_state
        if _should_use_shared_runtime():
            return get_browser_runtime().close(by="agent")
        return browser_close_session()

    browser_close.__name__ = "browser_close"
    tools.append(
        _attach(
            browser_close,
            _schema(
                "browser_close",
                "Close the local Playwright browser session.",
                {},
                [],
            ),
            approval=True,
        )
    )

    return tools

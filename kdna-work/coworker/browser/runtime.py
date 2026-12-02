"""SharedBrowserSession + CDP 单实例运行时管理器。

把 17e 的共享浏览器状态机（:class:`coworker.browser.session.SharedBrowserSession`）与
真浏览器 CDP 驱动（:mod:`coworker.browser.cdp`）接成单一宿主运行时：

* 单实例生命周期：受 ``RLock`` 保护，统一管理 Chromium 进程 + ``PageSession`` +
  ``SharedBrowserSession``；
* 严格 URL/SSRF 守卫：只接受 ``http://`` 与 ``https://``，拒绝 ``file://``、
  ``javascript:``、``data:``、云厂商 metadata 地址及所有内网/回环/保留段；
* 向后兼容 ``/v1/browser/state`` 既有载荷字段，增量返回 ``session_state``、
  ``surface_id``、``owner``、``pending_approval_count``、``voided_approvals``、
  ``recent_events``、``cdp_available``；
* 人机接管：``take_over()`` 立刻切 ``human-driving`` 并作废全部 agent 待批动作，
  ``human-driving`` / ``paused`` 态从内核硬阻断 agent 一切操作。
"""

from __future__ import annotations

import base64
import ipaddress
import os
import secrets
import stat
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from ..protected_paths import protected_reason
from ..web.guard import check_url, extract_embedded_ipv4s
from ..workspace_safe import is_sensitive_credential_path
from .cdp import (
    BROWSER_UNAVAILABLE,
    CdpError,
    CdpNavigationBlockedError,
    Chromium,
    PageSession,
    find_chromium,
    launch_shared_browser,
)
from .session import (
    ACTION_REQUIRES_APPROVAL,
    ADDRESS_GUARD_REFUSED,
    AGENT_BLOCKED_BY_HUMAN,
    AGENT_BLOCKED_PAUSED,
    SESSION_CLOSED,
    BrowserDriver,
    SessionState,
    SharedBrowserSession,
)

#: 显式拒绝的云厂商 / 元数据主机名（纵深防御，早于 DNS 解析直接拦截）。
_BLOCKED_METADATA_HOSTS = frozenset(
    {
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
        "instance-data.ec2.internal",
        "169.254.169.254",
        "100.100.100.200",
        "fd00:ec2::254",
    }
)

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_ALLOWED_SCREENSHOT_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg"})


def managed_screenshot_dir() -> Path:
    """受管截图临时目录（独立于 ``/tmp`` 根目录，避免固定文件名抢注/符号链接覆写）。"""
    root = Path(tempfile.gettempdir()).resolve() / "kdna-work-screenshots"
    root.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    return root


def resolve_safe_screenshot_path(
    path: str = "", *, workspace: Optional[str | Path] = None
) -> tuple[Optional[Path], Optional[str]]:
    """严格校验浏览器截图输出路径，防止免审批读工具覆写任意文件。

    规则：
    1. 未指定 ``path`` 时，始终在受管临时截图目录内生成随机时间戳 ``.png`` 文件；
    2. 显式传入 ``path`` 时：
       - 禁止控制字符、``~`` 展开与 ``..`` 路径穿越；
       - 仅允许 ``.png`` / ``.jpg`` / ``.jpeg`` 扩展名；
       - 必须严格落在当前 ``workspace``（若已配置）或受管截图目录内；
       - 根目录以下不得经过任何符号链接，目标本身也不得为符号链接；
       - 必须通过 ``protected_reason`` 与 ``is_sensitive_credential_path`` 检查。
    """
    managed_dir = managed_screenshot_dir()
    raw = str(path or "").strip()
    if not raw:
        fname = f"browser-screenshot-{int(time.time() * 1000)}-{secrets.token_hex(4)}.png"
        return managed_dir / fname, None

    if any(ch in raw for ch in ("\x00", "\r", "\n")):
        return None, "refusing screenshot path: illegal control characters"
    if raw.startswith("~") or "/~" in raw or "\\~" in raw:
        return None, "refusing screenshot path: home-directory expansion (~) is not allowed"

    raw_path = Path(raw)
    if ".." in raw_path.parts:
        return None, "refusing screenshot path: parent traversal ('..') is not allowed"

    suffix = raw_path.suffix.lower()
    if suffix not in _ALLOWED_SCREENSHOT_EXTENSIONS:
        return (
            None,
            f"refusing screenshot path '{raw}': only .png/.jpg/.jpeg extensions are allowed",
        )

    allowed_roots: list[Path] = []
    ws_root: Optional[Path] = None
    if workspace is not None and str(workspace).strip():
        try:
            ws_root = Path(workspace).expanduser().resolve()
            allowed_roots.append(ws_root)
        except OSError:
            ws_root = None
    allowed_roots.append(managed_dir)

    candidate = raw_path if raw_path.is_absolute() else (ws_root or managed_dir) / raw_path
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        return None, f"refusing screenshot path: could not resolve ({exc})"

    matched_root: Optional[Path] = None
    for root in allowed_roots:
        try:
            resolved.relative_to(root)
        except ValueError:
            continue
        if resolved != root:
            matched_root = root
            break

    if matched_root is None:
        return (
            None,
            "refusing screenshot path outside managed screenshot or workspace directory",
        )

    # Check symlinks from candidate up to matched_root (without triggering false positives
    # on system-level symlinks above matched_root such as /var -> /private/var on macOS).
    cur = candidate
    while True:
        if cur.is_symlink():
            return None, f"refusing screenshot path through symlink: {cur}"
        try:
            if cur.resolve() == matched_root:
                break
        except OSError:
            return None, "refusing screenshot path: invalid ancestor"
        parent = cur.parent
        if parent == cur:
            break
        cur = parent

    prot = protected_reason(resolved, roots=[matched_root])
    if prot is not None:
        return None, f"refusing screenshot path: {prot}"
    sens = is_sensitive_credential_path(raw) or is_sensitive_credential_path(str(resolved))
    if sens is not None:
        return None, f"refusing screenshot path: {sens}"

    return resolved, None


def write_screenshot_bytes_nofollow(dest: Path, raw: bytes) -> None:
    """使用 ``O_NOFOLLOW`` 原子写入截图字节，阻断符号链接覆写与 TOCTOU 竞态。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_symlink():
        raise PermissionError(f"refusing to write screenshot to symlink: {dest}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(dest), flags, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PermissionError(f"refusing to write screenshot to non-regular file: {dest}")
        view = memoryview(raw)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
    finally:
        os.close(fd)


def validate_navigation_url(url: str) -> Optional[str]:
    """严格校验浏览器导航目标；合法返回 ``None``，非法返回人话拒绝原因。

    规则：
    1. 仅允许 ``http://`` 与 ``https://``，明确拒绝 ``file://``、``javascript:``、
       ``data:``、``chrome://``、``about:`` 等协议；
    2. 拒绝控制字符与空主机名；
    3. 显式拒绝常见云厂商 metadata 主机名（含解包后的 IPv4-mapped / 6to4 / Teredo / NAT64 IP）；
    4. 复用 :func:`coworker.web.guard.check_url` 阻断回环/私网/link-local/CGNAT/
       fake-IP、非规范八进制/十六进制/短写 IPv4 以及 DNS 重绑定解析到内网的地址。
    """
    raw = str(url or "").strip()
    if not raw:
        return "url is required"
    if any(ch in raw for ch in ("\r", "\n", "\x00")):
        return "url contains illegal control characters"
    parts = urlsplit(raw)
    scheme = (parts.scheme or "").lower()
    if scheme not in _ALLOWED_SCHEMES:
        return f"refusing scheme '{scheme or 'empty'}': url must start with http:// or https://"
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        return "url has no host"
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        candidates = [str(literal)]
        for emb in extract_embedded_ipv4s(literal):
            candidates.append(str(emb))
        for cand in candidates:
            if cand in _BLOCKED_METADATA_HOSTS:
                guard_reason = check_url(raw)
                detail = f" ({guard_reason})" if guard_reason else f" ({cand})"
                return f"refusing to navigate to metadata/internal host {host}{detail}"
    if host in _BLOCKED_METADATA_HOSTS or host.endswith(".internal"):
        return f"refusing to navigate to metadata/internal host {host}"
    return check_url(raw)


class _CdpPageDriver:
    """将真浏览器 ``Chromium`` + ``PageSession`` 适配为 :class:`BrowserDriver`。"""

    def __init__(
        self,
        chromium: Chromium,
        page: PageSession,
        target_id: str,
        surface_id: str,
    ) -> None:
        self._chromium = chromium
        self._page = page
        self._target_id = target_id
        self.surface_id = surface_id
        self._closed = False

    def navigate(self, url: str) -> str:
        return self._page.navigate(url, url_validator=validate_navigation_url)

    def reset_to_blank(self) -> None:
        self._page.reset_to_blank()

    def facts(self) -> dict[str, Any]:
        return self._page.facts()

    def snapshot(self, *, max_chars: int = 20000) -> dict[str, Any]:
        return self._page.snapshot(max_chars=max_chars)

    def controls(self) -> list[dict[str, Any]]:
        return self._page.controls()

    def screenshot(self, format: str = "png", *, full_page: bool = False) -> bytes:
        return self._page.screenshot(format=format, full_page=full_page)

    def click_selector(self, selector: str) -> None:
        self._page.click_selector(selector)

    def type_selector(self, selector: str, text: str, *, clear: bool = True) -> None:
        self._page.type_selector(selector, text, clear=clear)

    def select_selector(self, selector: str, value: str) -> None:
        self._page.select_selector(selector, value)

    def wait_for_selector(self, selector: str, *, timeout: float = 5.0) -> bool:
        return self._page.wait_for_selector(selector, timeout=timeout)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._page.close()
        except Exception:
            pass
        try:
            self._chromium.close_target(self._target_id)
        except Exception:
            pass
        try:
            self._chromium.close()
        except Exception:
            pass


def _default_cdp_driver_factory() -> _CdpPageDriver:
    chromium = launch_shared_browser()
    try:
        target_id = chromium.new_target("about:blank")
        page = PageSession.attach(
            chromium, target_id, url_validator=validate_navigation_url
        )
    except Exception:
        chromium.close()
        raise
    surface_id = f"cdp:{chromium.port}:{target_id}"
    return _CdpPageDriver(chromium, page, target_id, surface_id)


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class BrowserRuntimeManager:
    """管理单实例 ``Chromium`` + ``SharedBrowserSession`` 生命周期的宿主运行时。"""

    def __init__(
        self,
        *,
        driver_factory: Optional[Callable[[], Any]] = None,
        workspace: Optional[str | Path] = None,
        engine: Any = None,
        unattended: bool = False,
        project_id: str = "",
        max_recent_events: int = 20,
    ) -> None:
        self._lock = threading.RLock()
        self._driver_factory = driver_factory
        self._workspace = workspace
        self._engine = engine
        self._unattended = bool(unattended)
        self._project_id = project_id
        self._max_recent_events = max(1, int(max_recent_events))

        self._driver: Optional[Any] = None
        self._session: Optional[SharedBrowserSession] = None
        self._voided_approvals: list[str] = []
        self._meta: dict[str, Any] = {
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

    # -- 状态与查询 ------------------------------------------------------------
    def cdp_available(self) -> bool:
        if self._driver_factory is not None:
            return True
        if self._driver is not None:
            return True
        return find_chromium() is not None

    def is_active(self) -> bool:
        with self._lock:
            return (
                self._session is not None
                and self._session.state is not SessionState.CLOSED
            )

    @property
    def session(self) -> Optional[SharedBrowserSession]:
        with self._lock:
            return self._session

    def _touch(self, **changes: Any) -> None:
        self._meta.update(changes)
        self._meta["updated_at"] = _utc_now()

    def _refresh_cached_page(self) -> None:
        if self._session is None or self._session.state is SessionState.CLOSED:
            return
        if self._driver is None:
            return
        try:
            snap_fn = getattr(self._driver, "snapshot", None)
            if callable(snap_fn):
                snap = snap_fn(max_chars=2000) or {}
                self._touch(
                    url=str(snap.get("url") or self._session.url or ""),
                    title=str(snap.get("title") or ""),
                    controls=list(snap.get("controls") or [])[:30],
                    status="open",
                )
                return
            facts = self._driver.facts() or {}
            controls_fn = getattr(self._driver, "controls", None)
            controls = list(controls_fn()[:30]) if callable(controls_fn) else []
            self._touch(
                url=str(facts.get("url") or self._session.url or ""),
                title=str(facts.get("title") or ""),
                controls=controls,
                status="open",
            )
        except Exception as exc:
            self._touch(status="error", last_error=str(exc))

    def state(self) -> dict[str, Any]:
        """返回兼容旧 ``/v1/browser/state`` 的状态快照并增量附带共享会话状态。"""
        with self._lock:
            sess = self._session
            active = sess is not None and sess.state is not SessionState.CLOSED
            if active:
                self._refresh_cached_page()
            pending = sess.pending_approvals() if sess is not None else []
            recent = (
                [ev.to_dict() for ev in sess.events()[-self._max_recent_events :]]
                if sess is not None
                else []
            )
            session_state = (
                sess.state.value if sess is not None else SessionState.CLOSED.value
            )
            owner = sess.owner if active and sess is not None else ""
            surface_id = sess.surface_id if sess is not None else ""
            status = self._meta["status"] if active else (
                "error" if self._meta["status"] == "error" and self._meta["last_error"] else "closed"
            )
            return {
                "open": active,
                "url": self._meta["url"] if active else "",
                "title": self._meta["title"] if active else "",
                "status": status,
                "last_action": self._meta["last_action"],
                "last_result": self._meta["last_result"],
                "last_error": self._meta["last_error"],
                "screenshot_data_url": self._meta["screenshot_data_url"] if active else "",
                "updated_at": self._meta["updated_at"],
                "controls": list(self._meta["controls"]) if active else [],
                # 增量共享浏览器会话字段
                "session_state": session_state,
                "surface_id": surface_id,
                "owner": owner,
                "pending_approval_count": len(pending),
                "pending_approvals": pending,
                "voided_approvals": list(self._voided_approvals),
                "voided_approval_count": len(self._voided_approvals),
                "recent_events": recent,
                "cdp_available": self.cdp_available(),
            }

    # -- 会话创建 --------------------------------------------------------------
    def _ensure_session_locked(
        self, *, create: bool = True
    ) -> tuple[Optional[SharedBrowserSession], Optional[dict[str, Any]]]:
        if self._session is not None and self._session.state is not SessionState.CLOSED:
            return self._session, None
        if not create:
            return None, {
                "ok": False,
                "refused": True,
                "reason": SESSION_CLOSED,
                "detail": "共享浏览器会话尚未打开或已关闭",
                "error": "shared browser session is closed",
            }
        factory = self._driver_factory or _default_cdp_driver_factory
        try:
            driver = factory()
        except CdpError as exc:
            msg = str(exc)
            reason = BROWSER_UNAVAILABLE if BROWSER_UNAVAILABLE in msg else "cdp_error"
            self._touch(status="error", last_action="open", last_result="error", last_error=msg)
            return None, {"ok": False, "error": msg, "reason": reason}
        except Exception as exc:
            msg = str(exc)
            self._touch(status="error", last_action="open", last_result="error", last_error=msg)
            return None, {"ok": False, "error": msg, "reason": "browser_launch_failed"}

        try:
            session = SharedBrowserSession(
                driver,
                project_id=self._project_id,
                unattended=self._unattended,
                engine=self._engine,
                workspace=self._workspace,
            )
        except Exception as exc:
            try:
                driver.close()
            except Exception:
                pass
            msg = str(exc)
            self._touch(status="error", last_action="open", last_result="error", last_error=msg)
            return None, {"ok": False, "error": msg, "reason": "session_init_failed"}

        self._driver = driver
        self._session = session
        self._voided_approvals = []
        self._touch(
            status="open",
            url="",
            title="",
            controls=[],
            screenshot_data_url="",
            last_action="open",
            last_result="ok",
            last_error="",
        )
        return session, None

    def ensure_session(self) -> tuple[Optional[SharedBrowserSession], Optional[dict[str, Any]]]:
        with self._lock:
            return self._ensure_session_locked(create=True)

    # -- 人在回路状态迁移 ------------------------------------------------------
    def _wrap_transition(self, op: str, res: dict[str, Any]) -> dict[str, Any]:
        sess = self._session
        ok = bool(res.get("ok"))
        if ok:
            if op == "take_over":
                for tok in res.get("voided_approvals") or []:
                    if tok not in self._voided_approvals:
                        self._voided_approvals.append(str(tok))
            self._touch(last_action=op, last_result="ok", last_error="")
        else:
            detail = str(res.get("detail") or res.get("reason") or f"{op} refused")
            self._touch(last_action=op, last_result="refused", last_error=detail)
        out = dict(res)
        if not ok and "error" not in out:
            out["error"] = str(out.get("detail") or out.get("reason") or f"{op} refused")
        out["session_state"] = (
            sess.state.value if sess is not None else SessionState.CLOSED.value
        )
        out["surface_id"] = sess.surface_id if sess is not None else ""
        out["pending_approval_count"] = (
            len(sess.pending_approvals()) if sess is not None else 0
        )
        voided_list = (
            list(res.get("voided_approvals") or [])
            if op == "take_over"
            else list(self._voided_approvals)
        )
        out["voided_approvals"] = voided_list
        out["voided_approval_count"] = len(voided_list)
        return out

    def take_over(self, *, by: str = "human", reason: str = "") -> dict[str, Any]:
        """立刻切 ``human-driving`` 并作废所有待批 agent 动作。"""
        with self._lock:
            sess, err = self._ensure_session_locked(create=False)
            if err is not None or sess is None:
                return err or {"ok": False, "error": "no active session", "reason": SESSION_CLOSED}
            res = sess.take_over(by=by, reason=reason)
            return self._wrap_transition("take_over", res)

    def hand_back(self, *, by: str = "human", reason: str = "") -> dict[str, Any]:
        """从 ``human-driving`` 交还控制权给 agent。"""
        with self._lock:
            sess, err = self._ensure_session_locked(create=False)
            if err is not None or sess is None:
                return err or {"ok": False, "error": "no active session", "reason": SESSION_CLOSED}
            res = sess.hand_back(by=by, reason=reason)
            return self._wrap_transition("hand_back", res)

    def pause(self, *, by: str = "human", reason: str = "") -> dict[str, Any]:
        """暂停会话（人机均不得驱动页面，硬阻断 agent）。"""
        with self._lock:
            sess, err = self._ensure_session_locked(create=False)
            if err is not None or sess is None:
                return err or {"ok": False, "error": "no active session", "reason": SESSION_CLOSED}
            res = sess.pause(by=by, reason=reason)
            return self._wrap_transition("pause", res)

    def resume(self, *, by: str = "human", reason: str = "") -> dict[str, Any]:
        """从 ``paused`` 恢复到 ``agent-driving``。"""
        with self._lock:
            sess, err = self._ensure_session_locked(create=False)
            if err is not None or sess is None:
                return err or {"ok": False, "error": "no active session", "reason": SESSION_CLOSED}
            res = sess.resume(by=by, reason=reason)
            return self._wrap_transition("resume", res)

    def close(self, *, by: str = "human", reason: str = "") -> dict[str, Any]:
        """关闭共享会话并回收底层浏览器进程。

        当会话由人接管（``human-driving``）或处于 ``paused`` 时，禁止 ``by="agent"``
        绕过人直接关掉浏览器。
        """
        with self._lock:
            sess = self._session
            if sess is None or sess.state is SessionState.CLOSED:
                self._teardown_driver_locked()
                self._touch(
                    status="closed",
                    url="",
                    title="",
                    controls=[],
                    screenshot_data_url="",
                    last_action="close",
                    last_result="ok",
                    last_error="",
                )
                return {
                    "ok": True,
                    "state": SessionState.CLOSED.value,
                    "session_state": SessionState.CLOSED.value,
                    "surface_id": sess.surface_id if sess is not None else "",
                }
            if by == "agent" and sess.state is SessionState.HUMAN_DRIVING:
                detail = "人已接管（human-driving），agent 不得关闭共享浏览器"
                self._touch(last_action="close", last_result="refused", last_error=detail)
                return {
                    "ok": False,
                    "refused": True,
                    "reason": AGENT_BLOCKED_BY_HUMAN,
                    "detail": detail,
                    "error": detail,
                    "state": sess.state.value,
                    "session_state": sess.state.value,
                }
            if by == "agent" and sess.state is SessionState.PAUSED:
                detail = "会话处于 paused，agent 不得关闭共享浏览器"
                self._touch(last_action="close", last_result="refused", last_error=detail)
                return {
                    "ok": False,
                    "refused": True,
                    "reason": AGENT_BLOCKED_PAUSED,
                    "detail": detail,
                    "error": detail,
                    "state": sess.state.value,
                    "session_state": sess.state.value,
                }
            res = sess.close(by=by, reason=reason)
            self._teardown_driver_locked()
            self._touch(
                status="closed",
                url="",
                title="",
                controls=[],
                screenshot_data_url="",
                last_action="close",
                last_result="ok" if res.get("ok") else "error",
                last_error="" if res.get("ok") else str(res.get("detail") or ""),
            )
            return {
                **res,
                "session_state": SessionState.CLOSED.value,
                "surface_id": sess.surface_id,
            }

    def _teardown_driver_locked(self) -> None:
        if self._driver is not None:
            try:
                self._driver.close()
            except Exception:
                pass
            self._driver = None

    # -- 导航 / 读取 / 截图 / 动作 --------------------------------------------
    def navigate(
        self,
        url: str,
        *,
        by: str = "agent",
        rationale: str = "",
        approved_token: str = "",
    ) -> dict[str, Any]:
        """导航到指定 URL。先执行严格协议与 SSRF 校验，再经 ``SharedBrowserSession`` 鉴权与执行。"""
        blocked = validate_navigation_url(url)
        if blocked:
            with self._lock:
                self._touch(last_action="navigate", last_result="refused", last_error=blocked)
                state_val = (
                    self._session.state.value
                    if self._session is not None
                    else SessionState.CLOSED.value
                )
            return {
                "ok": False,
                "refused": True,
                "reason": ADDRESS_GUARD_REFUSED,
                "detail": blocked,
                "error": blocked,
                "state": state_val,
                "session_state": state_val,
            }

        with self._lock:
            was_closed = self._session is None or self._session.state is SessionState.CLOSED
            sess, err = self._ensure_session_locked(create=True)
            if err is not None or sess is None:
                return err or {"ok": False, "error": "could not start browser session"}
            if was_closed and by == "human":
                # 冷启动下由人主动导航时，先切到 human-driving，避免人必须先点接管再开页。
                sess.take_over(by="human", reason="human initiated navigation")
            try:
                res = sess.navigate(
                    url.strip(),
                    by=by,
                    rationale=rationale,
                    approved_token=approved_token,
                )
            except CdpNavigationBlockedError as exc:
                msg = str(exc)
                self._touch(
                    url="about:blank",
                    title="",
                    controls=[],
                    last_action="navigate",
                    last_result="refused",
                    last_error=msg,
                )
                return {
                    "ok": False,
                    "refused": True,
                    "reason": ADDRESS_GUARD_REFUSED,
                    "detail": msg,
                    "error": msg,
                    "state": sess.state.value,
                    "session_state": sess.state.value,
                    "surface_id": sess.surface_id,
                }
            except Exception as exc:
                msg = str(exc)
                self._touch(last_action="navigate", last_result="error", last_error=msg)
                return {
                    "ok": False,
                    "error": msg,
                    "state": sess.state.value,
                    "session_state": sess.state.value,
                }
            if res.get("ok"):
                final_url = str(res.get("url") or "")
                post_blocked = validate_navigation_url(final_url) if final_url else None
                if post_blocked:
                    reset_fn = getattr(self._driver, "reset_to_blank", None)
                    try:
                        if callable(reset_fn):
                            reset_fn()
                        elif self._driver is not None:
                            self._driver.navigate("about:blank")
                    except Exception:
                        pass
                    sess.url = "about:blank"
                    detail = f"redirected to blocked URL ({final_url}): {post_blocked}"
                    self._touch(
                        url="about:blank",
                        title="",
                        controls=[],
                        last_action="navigate",
                        last_result="refused",
                        last_error=detail,
                    )
                    return {
                        "ok": False,
                        "refused": True,
                        "reason": ADDRESS_GUARD_REFUSED,
                        "detail": detail,
                        "error": detail,
                        "state": sess.state.value,
                        "session_state": sess.state.value,
                        "surface_id": sess.surface_id,
                    }
                self._refresh_cached_page()
                self._touch(last_action="navigate", last_result="ok", last_error="")
                return {
                    **res,
                    "session_state": sess.state.value,
                    "surface_id": sess.surface_id,
                }
            detail = str(res.get("detail") or res.get("reason") or "navigation refused")
            self._touch(last_action="navigate", last_result="refused", last_error=detail)
            return {
                **res,
                "error": detail,
                "session_state": sess.state.value,
                "surface_id": sess.surface_id,
            }

    def read(self, *, by: str = "agent", max_chars: int = 20000) -> dict[str, Any]:
        with self._lock:
            sess, err = self._ensure_session_locked(create=True)
            if err is not None or sess is None:
                return err or {"ok": False, "error": "could not start browser session"}
            try:
                res = sess.read(by=by, max_chars=max_chars)
            except Exception as exc:
                msg = str(exc)
                self._touch(last_action="get_text", last_result="error", last_error=msg)
                return {"ok": False, "error": msg}
            if res.get("ok"):
                self._refresh_cached_page()
                self._touch(last_action="get_text", last_result="ok", last_error="")
                return {**res, "session_state": sess.state.value}
            detail = str(res.get("detail") or res.get("reason") or "read refused")
            self._touch(last_action="get_text", last_result="refused", last_error=detail)
            return {**res, "error": detail, "session_state": sess.state.value}

    def snapshot(self, *, by: str = "agent", max_chars: int = 20000) -> dict[str, Any]:
        with self._lock:
            sess, err = self._ensure_session_locked(create=True)
            if err is not None or sess is None:
                return err or {"ok": False, "error": "could not start browser session"}
            try:
                res = sess.read(by=by, max_chars=max_chars)
            except Exception as exc:
                msg = str(exc)
                self._touch(last_action="snapshot", last_result="error", last_error=msg)
                return {"ok": False, "error": msg}
            if not res.get("ok"):
                detail = str(res.get("detail") or res.get("reason") or "snapshot refused")
                self._touch(last_action="snapshot", last_result="refused", last_error=detail)
                return {**res, "error": detail, "session_state": sess.state.value}
            controls: list[dict[str, Any]] = []
            try:
                snap_fn = getattr(self._driver, "snapshot", None)
                if callable(snap_fn):
                    snap = snap_fn(max_chars=max_chars) or {}
                    controls = list(snap.get("controls") or [])
                else:
                    controls_fn = getattr(self._driver, "controls", None)
                    if callable(controls_fn):
                        controls = list(controls_fn() or [])
            except Exception:
                controls = []
            self._touch(
                url=str(res.get("url") or ""),
                title=str(res.get("title") or ""),
                controls=controls[:30],
                status="open",
                last_action="snapshot",
                last_result="ok",
                last_error="",
            )
            return {
                **res,
                "controls": controls,
                "session_state": sess.state.value,
            }

    def screenshot_bytes(self, format: str = "png", *, full_page: bool = False) -> bytes:
        """抓取当前共享页面的图像字节（默认 PNG）。"""
        with self._lock:
            sess = self._session
            if sess is None or sess.state is SessionState.CLOSED or self._driver is None:
                raise CdpError("共享浏览器会话未打开，无法截图")
            shot_fn = getattr(self._driver, "screenshot", None)
            if not callable(shot_fn):
                raise CdpError("当前浏览器驱动不支持 screenshot()")
            return bytes(shot_fn(format=format, full_page=full_page))

    def screenshot(
        self, format: str = "png", *, full_page: bool = False, create: bool = False
    ) -> dict[str, Any]:
        """供 ``/v1/browser/screenshot`` 使用：抓取截图并刷新 ``screenshot_data_url``。

        默认 ``create=False``，无活跃会话时返回 ``session_closed``（不触发拉起 Chromium）。
        """
        with self._lock:
            sess, err = self._ensure_session_locked(create=create)
            if err is not None or sess is None:
                return err or {"ok": False, "error": "shared browser session is closed", "reason": SESSION_CLOSED}
            try:
                raw = self.screenshot_bytes(format=format, full_page=full_page)
                mime = "image/png" if format.lower() == "png" else f"image/{format.lower()}"
                data_url = f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")
                self._touch(
                    screenshot_data_url=data_url,
                    last_action="screenshot",
                    last_result="ok",
                    last_error="",
                )
                return {"ok": True, **self.state()}
            except Exception as exc:
                msg = str(exc)
                self._touch(last_action="screenshot", last_result="error", last_error=msg)
                return {"error": msg}

    def screenshot_to_file(
        self, path: str = "", *, by: str = "agent", full_page: bool = True
    ) -> dict[str, Any]:
        with self._lock:
            sess, err = self._ensure_session_locked(create=True)
            if err is not None or sess is None:
                return err or {"error": "could not start browser session"}
            if by == "agent":
                blocked = self.require_agent_active("screenshot")
                if blocked is not None:
                    return blocked
            out, path_err = resolve_safe_screenshot_path(path, workspace=self._workspace)
            if path_err is not None or out is None:
                msg = path_err or "invalid screenshot path"
                self._touch(last_action="screenshot", last_result="refused", last_error=msg)
                return {
                    "ok": False,
                    "refused": True,
                    "reason": "screenshot_path_refused",
                    "detail": msg,
                    "error": msg,
                    "session_state": sess.state.value,
                }
            try:
                fmt = "jpeg" if out.suffix.lower() in (".jpg", ".jpeg") else "png"
                raw = self.screenshot_bytes(format=fmt, full_page=full_page)
                write_screenshot_bytes_nofollow(out, raw)
                mime = "image/jpeg" if fmt == "jpeg" else "image/png"
                data_url = f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")
                self._touch(
                    screenshot_data_url=data_url,
                    last_action="screenshot",
                    last_result="ok",
                    last_error="",
                )
                return {
                    "ok": True,
                    "path": str(out),
                    "url": self._meta["url"] or sess.url,
                    "session_state": sess.state.value,
                }
            except Exception as exc:
                msg = str(exc)
                self._touch(last_action="screenshot", last_result="error", last_error=msg)
                return {"error": msg}

    def require_agent_active(self, op: str) -> Optional[dict[str, Any]]:
        """校验 agent 此刻允许操作共享浏览器；``human-driving`` / ``paused`` / ``closed`` 均硬阻断。"""
        with self._lock:
            sess = self._session
            if sess is None or sess.state is SessionState.CLOSED:
                return {
                    "ok": False,
                    "refused": True,
                    "reason": SESSION_CLOSED,
                    "detail": f"会话已关闭，{op} 被拒",
                    "error": f"会话已关闭，{op} 被拒",
                    "session_state": SessionState.CLOSED.value,
                }
            if sess.state is SessionState.HUMAN_DRIVING:
                detail = f"人已接管（human-driving），agent 停手；{op} 被拒"
                self._touch(last_action=op, last_result="refused", last_error=detail)
                return {
                    "ok": False,
                    "refused": True,
                    "reason": AGENT_BLOCKED_BY_HUMAN,
                    "detail": detail,
                    "error": detail,
                    "session_state": sess.state.value,
                }
            if sess.state is SessionState.PAUSED:
                detail = f"会话处于 paused，agent 不得操作；{op} 被拒"
                self._touch(last_action=op, last_result="refused", last_error=detail)
                return {
                    "ok": False,
                    "refused": True,
                    "reason": AGENT_BLOCKED_PAUSED,
                    "detail": detail,
                    "error": detail,
                    "session_state": sess.state.value,
                }
            return None

    def act(
        self,
        intent: str,
        *,
        by: str = "agent",
        target: str = "",
        text: str = "",
        rationale: str = "",
        approved_token: str = "",
    ) -> dict[str, Any]:
        """直接经 ``SharedBrowserSession.act`` 执行意图（保留完整审批与拒绝语义）。"""
        with self._lock:
            sess, err = self._ensure_session_locked(create=True)
            if err is not None or sess is None:
                return err or {"ok": False, "error": "could not start browser session"}
            try:
                res = sess.act(
                    intent,
                    by=by,
                    target=target,
                    text=text,
                    rationale=rationale,
                    approved_token=approved_token,
                )
            except Exception as exc:
                msg = str(exc)
                self._touch(last_action=intent, last_result="error", last_error=msg)
                return {"ok": False, "error": msg, "session_state": sess.state.value}
            if res.get("ok"):
                self._refresh_cached_page()
                self._touch(last_action=intent, last_result="ok", last_error="")
                return {**res, "url": self._meta["url"] or sess.url, "session_state": sess.state.value}
            detail = str(res.get("detail") or res.get("reason") or f"{intent} refused")
            self._touch(last_action=intent, last_result="refused", last_error=detail)
            return {**res, "error": detail, "session_state": sess.state.value}

    def approve(self, token: str, *, by: str = "human") -> dict[str, Any]:
        with self._lock:
            sess, err = self._ensure_session_locked(create=False)
            if err is not None or sess is None:
                return err or {"ok": False, "error": "no active session", "reason": SESSION_CLOSED}
            return sess.approve(token, by=by)

    def _run_tool_act_locked(
        self,
        sess: SharedBrowserSession,
        intent: str,
        *,
        by: str,
        target: str,
        text: str = "",
        host_approved: bool = False,
    ) -> dict[str, Any]:
        """执行 ``click`` / ``type`` 等交互动作。

        * 若会话处于 ``human-driving`` / ``paused`` / ``closed``，``sess.act`` 直接返回内核硬阻断；
        * 若调用方来自已完成宿主权限门（``TurnEngine`` / ``PermissionEngine``）批准的工具入口
          （``host_approved=True``），且会话处于 ``agent-driving``，则通过一次人侧审批令牌完成
          ``SharedBrowserSession`` 的事件闭环，避免双重卡死且保持事件流可回放一致。
        """
        res = sess.act(intent, by=by, target=target, text=text)
        if (
            not res.get("ok")
            and host_approved
            and by == "agent"
            and sess.state is SessionState.AGENT_DRIVING
            and res.get("reason") == ACTION_REQUIRES_APPROVAL
        ):
            pending = sess.pending_approvals()
            token = pending[-1]["token"] if pending else ""
            if token:
                approved = sess.approve(token, by="human")
                if approved.get("ok"):
                    res = sess.act(
                        intent,
                        by=by,
                        target=target,
                        text=text,
                        approved_token=token,
                    )
        return res

    def click(
        self, target: str, *, by: str = "agent", host_approved: bool = False
    ) -> dict[str, Any]:
        with self._lock:
            sess, err = self._ensure_session_locked(create=True)
            if err is not None or sess is None:
                return err or {"ok": False, "error": "could not start browser session"}
            try:
                res = self._run_tool_act_locked(
                    sess, "click", by=by, target=target, host_approved=host_approved
                )
            except Exception as exc:
                msg = str(exc)
                self._touch(last_action="click", last_result="error", last_error=msg)
                return {"ok": False, "error": msg, "session_state": sess.state.value}
            if res.get("ok"):
                self._refresh_cached_page()
                self._touch(last_action="click", last_result="ok", last_error="")
                return {**res, "url": self._meta["url"] or sess.url, "session_state": sess.state.value}
            detail = str(res.get("detail") or res.get("reason") or "click refused")
            self._touch(last_action="click", last_result="refused", last_error=detail)
            return {**res, "error": detail, "session_state": sess.state.value}

    def type_text(
        self,
        target: str,
        text: str,
        *,
        by: str = "agent",
        clear: bool = True,
        host_approved: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            sess, err = self._ensure_session_locked(create=True)
            if err is not None or sess is None:
                return err or {"ok": False, "error": "could not start browser session"}
            if by == "agent":
                blocked = self.require_agent_active("type")
                if blocked is not None:
                    return blocked
            try:
                if not clear and hasattr(self._driver, "type_selector"):
                    # 仍走 SharedBrowserSession 状态机与事件审计，但在 append 模式下透传 clear=False
                    orig = self._driver.type_selector

                    def _append_type(sel: str, val: str) -> None:
                        orig(sel, val, clear=False)

                    self._driver.type_selector = _append_type  # type: ignore[assignment]
                    try:
                        res = self._run_tool_act_locked(
                            sess,
                            "type",
                            by=by,
                            target=target,
                            text=text,
                            host_approved=host_approved,
                        )
                    finally:
                        self._driver.type_selector = orig  # type: ignore[assignment]
                else:
                    res = self._run_tool_act_locked(
                        sess,
                        "type",
                        by=by,
                        target=target,
                        text=text,
                        host_approved=host_approved,
                    )
            except Exception as exc:
                msg = str(exc)
                self._touch(last_action="type", last_result="error", last_error=msg)
                return {"ok": False, "error": msg, "session_state": sess.state.value}
            if res.get("ok"):
                self._refresh_cached_page()
                self._touch(last_action="type", last_result="ok", last_error="")
                return {**res, "url": self._meta["url"] or sess.url, "session_state": sess.state.value}
            detail = str(res.get("detail") or res.get("reason") or "type refused")
            self._touch(last_action="type", last_result="refused", last_error=detail)
            return {**res, "error": detail, "session_state": sess.state.value}

    def select(
        self,
        target: str,
        value: str,
        *,
        by: str = "agent",
        host_approved: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            sess, err = self._ensure_session_locked(create=True)
            if err is not None or sess is None:
                return err or {"ok": False, "error": "could not start browser session"}
            if by == "agent":
                blocked = self.require_agent_active("select")
                if blocked is not None:
                    return blocked
            select_fn = getattr(self._driver, "select_selector", None)
            if not callable(select_fn):
                return {"ok": False, "error": "current CDP browser driver does not support select"}
            try:
                res = self._run_tool_act_locked(
                    sess,
                    "select",
                    by=by,
                    target=target,
                    text=value,
                    host_approved=host_approved,
                )
            except Exception as exc:
                msg = str(exc)
                self._touch(last_action="select", last_result="error", last_error=msg)
                return {"ok": False, "error": msg, "session_state": sess.state.value}
            if res.get("ok"):
                self._refresh_cached_page()
                self._touch(last_action="select", last_result="ok", last_error="")
                return {**res, "url": self._meta["url"] or sess.url, "session_state": sess.state.value}
            detail = str(res.get("detail") or res.get("reason") or "select refused")
            self._touch(last_action="select", last_result="refused", last_error=detail)
            return {**res, "error": detail, "session_state": sess.state.value}

    def wait(
        self, *, milliseconds: int = 1000, target: str = "", by: str = "agent"
    ) -> dict[str, Any]:
        with self._lock:
            sess, err = self._ensure_session_locked(create=True)
            if err is not None or sess is None:
                return err or {"ok": False, "error": "could not start browser session"}
            if by == "agent":
                blocked = self.require_agent_active("wait")
                if blocked is not None:
                    return blocked
            ms = max(1, min(int(milliseconds or 1000), 30000))
            if target:
                wait_fn = getattr(self._driver, "wait_for_selector", None)
                if callable(wait_fn):
                    found = wait_fn(target, timeout=ms / 1000.0)
                    if not found:
                        msg = f"timed out waiting for {target}"
                        self._touch(last_action="wait", last_result="error", last_error=msg)
                        return {"ok": False, "error": msg, "session_state": sess.state.value}
            else:
                time.sleep(ms / 1000.0)
            self._refresh_cached_page()
            self._touch(last_action="wait", last_result="ok", last_error="")
            return {
                "ok": True,
                "url": self._meta["url"] or sess.url,
                "session_state": sess.state.value,
            }


_RUNTIME_LOCK = threading.Lock()
_DEFAULT_RUNTIME: Optional[BrowserRuntimeManager] = None


def get_browser_runtime() -> BrowserRuntimeManager:
    global _DEFAULT_RUNTIME
    with _RUNTIME_LOCK:
        if _DEFAULT_RUNTIME is None:
            _DEFAULT_RUNTIME = BrowserRuntimeManager()
        return _DEFAULT_RUNTIME


def set_browser_runtime(runtime: Optional[BrowserRuntimeManager]) -> None:
    """注入或重置默认运行时实例（用于测试或宿主装配）。"""
    global _DEFAULT_RUNTIME
    with _RUNTIME_LOCK:
        _DEFAULT_RUNTIME = runtime


__all__ = [
    "BrowserRuntimeManager",
    "get_browser_runtime",
    "managed_screenshot_dir",
    "resolve_safe_screenshot_path",
    "set_browser_runtime",
    "validate_navigation_url",
    "write_screenshot_bytes_nofollow",
]

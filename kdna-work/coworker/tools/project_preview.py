"""A project-owned localhost preview, separate from the shared browser.

The host starts one sandboxed server at one assigned loopback port. A fresh
browser context may contact only that origin; redirects/subresources are checked
too. Neither an arbitrary localhost URL nor the user's logged-in browser is used.
"""
from __future__ import annotations

import socket
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from coworker.tools import schema as ai

from ..connectors.browser_automation import _BrowserController, _snapshot, _target_locator
from ..permissions import current_action_approval
from .preview_runner import listener_owned_by
from .project_executor import project_profile, _under, _close_owned_group
from .registry import ToolExecutionError, current_tool_execution


def same_preview_origin(url: str, port: int) -> bool:
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "http" and parsed.hostname == "127.0.0.1"
                and parsed.port == port and parsed.username is None and parsed.password is None)
    except ValueError:
        return False


class _PreviewBrowser(_BrowserController):
    def __init__(self, preview):
        super().__init__()
        self.preview = preview

    def page(self):
        self.preview.check()
        if self._page is not None:
            return self._page, None
        try:
            from playwright.sync_api import sync_playwright
            self._playwright = sync_playwright().start()
            self._browser = self._playwright.chromium.launch(headless=True,
                env=self.preview.executor._env,
                args=["--disable-background-networking", "--disable-component-update"])
            self._context = self._browser.new_context(viewport={"width": 1280, "height": 900},
                service_workers="block", accept_downloads=False)

            def route(request):
                try:
                    self.preview.check()
                    if not same_preview_origin(request.request.url, self.preview.port):
                        return request.abort("blockedbyclient")
                    return request.continue_()
                except Exception:
                    return request.abort("blockedbyclient")
            self._context.route("**/*", route)
            # A WebSocket must not become a second, uninspected network channel.
            # Old Playwright without this API is refused before page creation.
            if not hasattr(self._context, "route_web_socket"):
                raise RuntimeError("project_preview_websocket_guard_unavailable")
            self._context.route_web_socket("**/*", lambda ws: ws.close())
            self._page = self._context.new_page()
            return self._page, None
        except Exception as exc:
            self._close_locked()
            return None, {"error": "project_preview_browser_unavailable", "detail": str(exc)[:200]}


class ProjectPreview:
    def __init__(self, executor):
        self.executor = executor
        self.proc = None
        self.port = 0
        self.browser = None
        self.logs = deque(maxlen=60)
        self._closed = False

    def check(self):
        if self._closed:
            raise RuntimeError("project_preview_closed")
        self.executor.check()
        if self.proc is not None and self.proc.poll() is not None:
            raise RuntimeError("project_preview_server_exited")

    def _owned_listener(self):
        # One judgement, two callers (WF-42 后半): the implementation lives in
        # `preview_runner.listener_owned_by` so the project path and the session path cannot grow
        # two opinions about who owns the port. Behaviour is unchanged — the same `lsof` call,
        # the same process-group comparison, the same False when the leader has departed.
        return listener_owned_by(self.proc, self.port)

    def start(self, command):
        self.check()
        if self.proc is not None:
            raise RuntimeError("project_preview_already_running")
        if "{port}" not in command:
            raise ValueError("project_preview_command_requires_port_placeholder")
        if self.executor._container is not None:
            raise RuntimeError("project_preview_container_port_mapping_not_enabled")
        # The listener is accepted only after it is proved to belong to this new
        # process group. A competing service winning the free-port race is refused.
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            self.port = reservation.getsockname()[1]
        self.executor._resolve()  # materialize safe HOME/TMPDIR and verify the permit
        profile = project_profile(self.executor.workspace, self.executor.writable_roots, preview_port=self.port)
        self.proc = subprocess.Popen(["/usr/bin/sandbox-exec", "-p", profile, "/bin/bash", "-c",
                                     command.replace("{port}", str(self.port))],
            cwd=self.executor.binding_cwd(), env=self.executor._env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
        proc = self.proc
        def consume():
            for line in proc.stdout:
                self.logs.append(line[:1000])
        threading.Thread(target=consume, daemon=True).start()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            self.check()
            if self._owned_listener():
                return {"ok": True, "url": f"http://127.0.0.1:{self.port}/", "scope": "project-owned preview only"}
            time.sleep(.1)
        self.close()
        raise RuntimeError("project_preview_listener_not_owned_or_not_ready")

    def inspect(self, *, path="/", action="inspect", target="", text="", file=""):
        self.check()
        if not self._owned_listener():
            raise RuntimeError("project_preview_listener_identity_lost")
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("project_preview_path_must_be_relative")
        if action not in {"inspect", "click", "fill", "upload"}:
            raise ValueError("project_preview_action_invalid")
        if self.browser is None:
            self.browser = _PreviewBrowser(self)
        url = f"http://127.0.0.1:{self.port}{path}"
        def operate(page):
            if action == "inspect":
                page.goto(url, wait_until="domcontentloaded", timeout=8000)
            elif action == "click":
                _target_locator(page, target).click(timeout=4000)
            elif action == "fill":
                _target_locator(page, target).fill(text, timeout=4000)
            else:
                local = (self.executor.workspace / file).resolve(strict=True)
                if not _under(local, self.executor.workspace) or not local.is_file() or local.stat().st_size > 8 * 1024 * 1024:
                    raise ValueError("project_preview_upload_outside_scope_or_too_large")
                _target_locator(page, target).set_input_files(str(local), timeout=4000)
            self.check()
            if not same_preview_origin(page.url, self.port):
                raise RuntimeError("project_preview_navigation_outside_scope")
            screenshot = self.executor.writable_roots[0] / ".work-runtime" / "preview.png"
            if not _under(screenshot.resolve(), self.executor.writable_roots[0]):
                raise ValueError("project_preview_screenshot_path_changed")
            page.screenshot(path=str(screenshot), full_page=False)
            return {"ok": True, **_snapshot(page, 16000), "screenshot": str(screenshot),
                    "visual_judgment": "Screenshot captured; visual quality requires an image-capable reviewer."}
        return self.browser.call("project preview " + action, operate)

    def close(self):
        self._closed = True
        if self.browser is not None:
            self.browser.close()
            self.browser._executor.shutdown(wait=False, cancel_futures=True)
            self.browser = None
        proc, self.proc = self.proc, None
        if proc is not None:
            _close_owned_group(proc)


def bind_project_preview_tools(engine, executor):
    preview = ProjectPreview(executor)
    executor.preview = preview
    bound = {}
    def guard(name):
        current = current_tool_execution.get()
        if not current or current[0] is not engine.registry or current[1].func is not bound[name]:
            raise ToolExecutionError({"error": "project_preview_bound_context_required"})
        executor.check()

    def project_preview_start(command: str):
        """Start this project's local web app using {port}, bound to 127.0.0.1.

        Example: python3 -m http.server {port} --bind 127.0.0.1. Runs inside the
        approved project sandbox; remote requests are disabled. Use project_preview
        to inspect/operate it; do not use browser_open_url for localhost.
        """
        nonlocal preview
        guard("project_preview_start")
        if preview._closed:
            preview = ProjectPreview(executor)
            executor.preview = preview
        context = current_action_approval.get()
        if engine.approvals is not None:
            if context is None or context[0] is not engine.approvals:
                raise ToolExecutionError({"error": "project_preview_approval_binding_required"})
            engine.approvals.verify("project_preview_start", {"command": command}, cwd=executor.binding_cwd(),
                                    env=executor.environment(), binding=context[1])
        try:
            return preview.start(command)
        except Exception:
            preview.close()
            raise

    def project_preview(action: str = "inspect", route: str = "/", target: str = "", text: str = "", file: str = ""):
        """Inspect, click, fill, upload or stop this project's owned local preview.

        Returns real DOM text/controls and a screenshot path. Uploads can only read
        files inside this project. No arbitrary URL, user browser or external origin.
        """
        guard("project_preview")
        if action == "stop":
            preview.close()
            return {"ok": True, "stopped": True}
        return preview.inspect(action=action, path=route, target=target, text=text, file=file)

    for fn in (project_preview_start, project_preview):
        fn.__aisuite_tool_metadata__ = ai.ToolMetadata(name=fn.__name__, category="project-preview",
            risk_level="medium", requires_approval=True)
        bound[fn.__name__] = fn
        engine.registry.register(fn)
    return preview

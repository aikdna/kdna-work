"""B5 §10.2 — Playwright connect_over_cdp dual-mode + fail-closed.

The browser controller is dual-mode: headless launch (default, 无人值守) or CDP
attach to the user's Chrome (logged-in state). A declared CDP endpoint that cannot
be reached FAILS CLOSED with an explicit error — it must never silently fall back to
a headless run (an unauthenticated run would mislead the task's consumer).
"""

from __future__ import annotations

from types import SimpleNamespace

from coworker.connectors.browser_automation import _BrowserController


class _FakePage:
    url = "https://fake.example/"

    def title(self):
        return "fake"


class _FakeContext:
    def __init__(self, pages=None):
        self.pages = pages if pages is not None else []

    def new_page(self):
        return _FakePage()


def _patch_playwright(monkeypatch, *, attach=None, launch=None, connect_raises=None):
    class FakeChromium:
        def connect_over_cdp(self, endpoint):
            if connect_raises:
                raise connect_raises
            return attach

        def launch(self, **kw):
            return launch

    class FakePlaywright:
        def __init__(self):
            self.chromium = FakeChromium()

        def start(self):
            return self

    # playwright is an optional dependency — inject a fake module so the controller's
    # `from playwright.sync_api import sync_playwright` resolves without the real lib.
    import sys
    import types

    fake_pkg = types.ModuleType("playwright")
    fake_sync = types.ModuleType("playwright.sync_api")
    fake_sync.sync_playwright = FakePlaywright
    monkeypatch.setitem(sys.modules, "playwright", fake_pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_sync)


def test_cdp_unreachable_fails_closed_explicit(monkeypatch):
    _patch_playwright(
        monkeypatch,
        attach=None,
        launch=SimpleNamespace(),  # must NOT be used
        connect_raises=ConnectionRefusedError("cannot connect"),
    )
    ctl = _BrowserController(cdp_endpoint="http://127.0.0.1:9222")
    page, err = ctl.page()
    assert page is None
    assert err and "CDP endpoint unreachable" in err["error"]
    assert "9222" in err["error"]
    # fail-closed: launch was never reached (the error is the CDP one, not a fallback)
    assert "CDP endpoint unreachable" in ctl._state["last_error"]
    assert ctl._state["status"] == "error"


def test_cdp_attaches_to_user_chrome(monkeypatch):
    page = _FakePage()
    ctx = _FakeContext(pages=[page])
    _patch_playwright(monkeypatch, attach=SimpleNamespace(contexts=[ctx]))
    ctl = _BrowserController(cdp_endpoint="http://127.0.0.1:9222")
    got, err = ctl.page()
    assert err is None
    assert got is page  # the user Chrome's existing page, not a fresh launch
    assert ctl._state["status"] == "open"
    assert "cdp" in ctl._state["last_action"].lower()


def test_headless_default_launches_dedicated_browser(monkeypatch):
    fresh_page = _FakePage()
    fresh_ctx = _FakeContext(pages=[])

    class FakeChromium:
        def __init__(self):
            self.launch_called = False

        def launch(self, **kw):
            self.launch_called = True
            return SimpleNamespace(new_context=lambda **k: fresh_ctx)

        def connect_over_cdp(self, endpoint):  # pragma: no cover
            raise AssertionError("headless default must not connect_over_cdp")

    class FakePlaywright:
        def __init__(self):
            self.chromium = FakeChromium()

        def start(self):
            return self

    import sys
    import types

    fake_pkg = types.ModuleType("playwright")
    fake_sync = types.ModuleType("playwright.sync_api")
    fake_sync.sync_playwright = FakePlaywright
    monkeypatch.setitem(sys.modules, "playwright", fake_pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_sync)
    ctl = _BrowserController()  # no cdp_endpoint
    got, err = ctl.page()
    assert err is None
    assert got is not None
    assert ctl._state["status"] == "open"
    # headless default: launch was used, connect_over_cdp never (asserted in the fake)

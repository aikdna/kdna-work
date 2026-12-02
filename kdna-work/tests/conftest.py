"""Shared pytest fixtures.

`fake_slack` boots the in-process FakeSlack harness on an ephemeral port and points the Slack
adapter at it via `SLACK_API_URL`, so the real `SlackAdapter` / `slack_bolt` stack runs
end-to-end with no network, tokens, or the Slack app console. See
`coworker.testing.fake_slack` and `platform/docs/FAKE-SLACK-SPEC.md`.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Checkout-identity import guard  (added 2026-09-15, evidence-reproducibility
# checkpoint).  See docs/checkpoints/general-agent-closure/evidence/
# EVIDENCE_REPRODUCIBILITY_AND_W6_BASELINE_20260915.md for the full record.
#
# The repository `.venv` carries editable installs of `coworker` and `kdna`
# whose `__editable__*.pth` finders map those packages to the MAIN checkout's
# source tree.  The finder is *appended* to `sys.meta_path`, so it only wins
# when the ordinary `PathFinder(sys.path)` fails to find the package first.
#
# That makes the graded code depend on HOW pytest was started:
#   * `python -m pytest`  -> CPython prepends the CWD (`<checkout>/kdna-work`),
#                            so PathFinder resolves THIS checkout's `coworker`.
#   * bare `pytest`       -> `sys.path[0]` is the console-script dir
#                            (`<venv>/bin`) and pytest only prepends the test
#                            module's basedir (`<checkout>/kdna-work/tests`).
#                            Neither is `<checkout>/kdna-work`, so PathFinder
#                            misses and the editable finder silently resolves
#                            `import coworker` to the MAIN checkout.
#
# Measured on one worktree/tip: bare `pytest` graded the W4 regression files
# against the main checkout (`8 failed`); `python -m pytest` on the same files
# gave `26 passed`.  A green/red result must never depend on that.
#
# The guard (1) CORRECTS by prepending this checkout's import roots to
# `sys.path` before any test module is imported, and (2) FAILS FAST if
# `coworker`/`kdna` still resolve to a foreign tree.
# `KDNWORK_IMPORT_GUARD=assert-only` disables step 1 and is a negative-control
# hook used by the evidence package to prove step 2 actually fires.
# ---------------------------------------------------------------------------

import os
import sys
from pathlib import Path

_KDNA_WORK_ROOT = Path(__file__).resolve().parent.parent  # <checkout>/kdna-work
_CHECKOUT_ROOT = _KDNA_WORK_ROOT.parent  # <checkout>
_KDNA_SDK_ROOT = _CHECKOUT_ROOT / "vendor" / "kdna-python-sdk"
_LOCAL_IMPORT_ROOTS = (_KDNA_WORK_ROOT, _KDNA_SDK_ROOT)
_IMPORT_GUARD_MODE = os.environ.get("KDNWORK_IMPORT_GUARD", "fix").strip().lower()


def _prepend_local_import_roots() -> None:
    """Step 1 (correction): make this checkout win over the editable finder."""
    for root in reversed(_LOCAL_IMPORT_ROOTS):
        root_str = str(root)
        if root_str in sys.path:
            sys.path.remove(root_str)
        sys.path.insert(0, root_str)


def _assert_module_is_local(module_name: str, expected_root: Path) -> None:
    """Step 2 (fail fast): the module under test must come from this checkout."""
    module = sys.modules.get(module_name)
    if module is None:
        return
    package_file = getattr(module, "__file__", None)
    if package_file is None:
        return
    actual = Path(package_file).resolve()
    if expected_root in actual.parents:
        return
    raise RuntimeError(
        f"kdna-work import guard: `import {module_name}` resolved to a DIFFERENT checkout.\n"
        f"    expected under : {expected_root}\n"
        f"    actually loaded: {actual}\n"
        f"    cwd            : {Path.cwd()}\n"
        f"    sys.path[0:3]  : {sys.path[0:3]}\n"
        "A stale editable install (__editable__*.pth in the venv) is shadowing this\n"
        "checkout's source tree, so the suite would grade another checkout's code.\n"
        "Correct it by running the suite as `python -m pytest` from this checkout's\n"
        "kdna-work directory, by running bare `pytest` with this guard active (it\n"
        "prepends the right roots), or by reinstalling the venv from this checkout\n"
        "(`pip install -e kdna-work`).  Do not trust a green/red result produced\n"
        "with KDNWORK_IMPORT_GUARD=assert-only against a foreign checkout."
    )


if _IMPORT_GUARD_MODE != "assert-only":
    _prepend_local_import_roots()

import coworker  # noqa: E402  (imported only after the path correction above)

_assert_module_is_local("coworker", _KDNA_WORK_ROOT)
_assert_module_is_local("kdna", _KDNA_SDK_ROOT)

import pytest
import pytest_asyncio

from coworker.testing.fake_slack import FakeSlack

# kdna work: the six standalone kdna scripts are executed directly by `make test`
# (they drive sys.exit() gates and stub aisuite into sys.modules at import time).
# Letting pytest import them during collection poisons later modules (their stub
# injection breaks coworker.mcp imports) and double-runs them — exclude from
# pytest collection; `make test` remains their authoritative gate.
collect_ignore = [
    "test_kdna_tools.py",
    "test_kdna_mcp.py",
    "test_kdna_notes.py",
    "test_kdna_extract.py",
    "test_kdna_interview.py",
    "test_kdna_signals.py",
]


@pytest.fixture(scope="session")
def official_060_samples() -> Path:
    return _KDNA_WORK_ROOT / "tests/fixtures/native-060-samples"


@pytest.fixture
def offline_046_cli(monkeypatch) -> None:
    from coworker.tools.kdna_native import ENV_CLI_JS

    configured = os.environ.get(ENV_CLI_JS)
    local_cli = _KDNA_WORK_ROOT / "packaging/native-runtime/node_modules/@aikdna/kdna-cli/src/cli.js"
    cli = Path(configured).expanduser() if configured else local_cli
    if not cli.is_file():
        message = "Install the locked native runtime or set " + ENV_CLI_JS
        if os.environ.get("CI") == "true":
            pytest.fail(message)
        pytest.skip(message)
    monkeypatch.setenv(ENV_CLI_JS, str(cli.resolve()))


@pytest.fixture(autouse=True)
def _isolated_state_dir(tmp_path, monkeypatch):
    """EVERY test gets an isolated SecretStore/state dir. Without this, any test that builds
    a SessionManager reads the developer's real machine-global state — including their cloud
    sign-in, which made test session creation emit REAL telemetry to prod (found 2026-07-03
    as burst noise in the ocw-connect-telemetry-events table)."""
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "coworker-state"))
    monkeypatch.delenv("COWORKER_API_TOKEN", raising=False)
    # Isolate the login wall's token vault too. By default account_wall.WallVault
    # reads/writes the OS keyring (macOS Keychain / Windows Credential Manager),
    # which persists REAL dev-machine sessions (service "kdna-work.wall"). A
    # test machine with a real stored session made test_wall_status_off_by_default
    # report signed_in=True despite the wall being off. Force the file-backed
    # vault into the per-test tmp dir so every test sees a clean, empty vault.
    monkeypatch.setenv("KDNWORK_WALL_VAULT", "file")
    monkeypatch.setenv("KDNWORK_WALL_VAULT_FILE", str(tmp_path / "wall-session.json"))
    # Strip ambient proxy vars: the FakeSlack harness and other in-process
    # servers bind localhost, but aiohttp/slack_sdk honor HTTP(S)_PROXY from
    # the developer shell and route loopback traffic into the local proxy,
    # where it times out (surfaced 2026-08-15 as 7 "environmental" timeout
    # failures on a dev machine running a 127.0.0.1 proxy). Tests here are
    # hermetic by design; none may legitimately need a proxy.
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(var, raising=False)


@pytest_asyncio.fixture
async def fake_slack(monkeypatch):
    """A running FakeSlack control object; `SLACK_API_URL` is set to it for the test's duration."""
    fake = FakeSlack()
    await fake.start()
    monkeypatch.setenv("SLACK_API_URL", fake.api_url)
    try:
        yield fake
    finally:
        await fake.stop()

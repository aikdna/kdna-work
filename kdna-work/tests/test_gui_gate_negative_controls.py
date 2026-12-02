"""Negative controls for the desktop GUI's four audit gates (work order 2026-09-19, P1).

Why this file exists
--------------------
The 派活 P0 (a dispatched task's 继续 bounced straight back to the previous conversation
whenever the code surface was off — the factory default) shipped through three separate gates
because each could report green on a surface it had not really exercised:

  1. ``e2e/tasks-surface.spec.ts`` — asserted only "the task surface disappeared and the
     conversation surface is visible", never WHICH conversation;
  2. ``scripts/gui_journey_check.cjs`` — never clicked 继续 at all;
  3. ``scripts/gui_axe_audit.cjs`` — non-required surfaces printed ``[skip]`` without failing,
     and the exit code ignored uncaught page errors;
  4. ``scripts/gui_visual_check.cjs`` — reached the KDNA create form through ``clickIfVisible``
     and threw the result away.

A gate is worth what its red state is worth, so every repair is pinned by proving the gate FAILS
when the thing it guards is broken. Nothing here weakens a gate: the two node harnesses take an
explicit, test-only fault (``GUI_AUDIT_FAULT`` / ``GUI_VISUAL_FAULT``) and, with that variable
unset — every real CI run — the injection code is inert.

How each control is exercised
-----------------------------
  1. ``e2e/tasks-surface.spec.ts`` "…factory default" — the fix itself is the control: with the
     guard exemption removed the spec fails (``data-session`` came back as the resumed
     conversation, not ``__task__…``). Run it from the GUI dir:
         npx playwright test e2e/tasks-surface.spec.ts -g "factory default"
     The spec is hermetic (network-level API mock), so this is fast and needs no backend.
  2. The same spec asserts ``data-session``/``data-agent`` after 800ms of settling, which is the
     property the old "surface disappeared" assertion lacked.
  3/4. Injected faults, below.

``scripts/gui_journey_check.cjs`` needs a REAL backend, so its red state is captured manually
with ``scripts/negctl_gui_env.sh`` (see the 2026-09-19 evidence doc): with a seeded openable task
the beat prints "✅ 继续 opened __task__<id> on agent code and it stayed open for 1.5s" and the
run exits 0; with the guard exemption removed the same seed prints
"❌ 继续 did not hold the task's thread … saw [\"b1e588a3-b0d\"]" and exits 1. That harness starts
its own backend and vite on isolated ports and never touches a developer's instance.

These controls need a browser toolchain (the GUI's ``node_modules``). Where it is absent — e.g.
a Python-only environment — the test SKIPS and says so rather than passing.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.request import Request, urlopen

import pytest

#: Repo root (…/kdna-work), resolved from …/kdna-work/tests/.
REPO = Path(__file__).resolve().parents[2]
GUI = REPO / "kdna-work" / "surfaces" / "gui"
SCRIPTS = REPO / "scripts"

#: Isolated ports. The developer's own vite/backend live on 1420/8765, the e2e harness on 5199 and
#: the manual gate harness on 1423/18776; these must never reach any of them.
PORT = int(os.environ.get("GUI_NEGCTL_PORT", "5207"))
BACKEND_PORT = int(os.environ.get("GUI_NEGCTL_BACKEND_PORT", "5208"))
BASE = f"http://127.0.0.1:{PORT}"
BACKEND = f"http://127.0.0.1:{BACKEND_PORT}"
TOKEN = "negctl-token-alpha"
SERVER_BIN = REPO / ".venv" / "bin" / "kdna-work-server"


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _http_ok(url: str, token: str = "") -> bool:
    headers = {"X-Kdna-Work-Token": token} if token else {}
    try:
        with urlopen(Request(url, headers=headers), timeout=2) as res:
            return 200 <= res.status < 300
    except Exception:
        return False


def _api(url: str, token: str, *, method: str = "GET", body: dict | None = None):
    """One JSON request against the throwaway backend (the GUI's own token header)."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"X-Kdna-Work-Token": token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    with urlopen(Request(url, data=data, method=method, headers=headers), timeout=5) as res:
        return json.loads(res.read() or b"{}")


def _name_the_super_assistant() -> None:
    """Belt for ``ca086015``'s naming wall, through the product's own endpoint.

    A signed-in account with no identity makes ``App.tsx`` render the naming form INSTEAD of
    ``[data-testid="app-root"]``, so the GUI never boots and every axe step measures a page that
    does not exist. The ``KDNWORK_WALL_VAULT=file`` pin below is what normally keeps this from
    happening (CI is signed out); this call is the fallback for an environment that still reports a
    signed-in account — it clears the wall the way the real form does. ``GET`` hands back the
    freshness ``context`` the ``POST`` must carry, so the name is bound by the product's own rules
    (no fixture-only back door). Signed out ⇒ no wall ⇒ nothing to do.
    """
    try:
        snapshot = _api(f"{BACKEND}/v1/super-assistant", TOKEN)
    except Exception:
        return  # signed out (or no route to ask): the GUI's own boot path decides, as in CI
    if snapshot.get("authenticated") is not True or snapshot.get("identity"):
        return
    context = snapshot.get("context")
    if not context:
        pytest.skip("the backend reported a signed-in account but named no freshness context")
    try:
        _api(f"{BACKEND}/v1/super-assistant", TOKEN, method="POST",
             body={"name": "小知", "context": context})
    except Exception as exc:  # a wall we cannot clear would grade a page the gate never reaches
        pytest.skip(f"the super-assistant naming wall could not be cleared: {exc!r}")


@pytest.fixture(scope="module")
def gui_server():
    """A throwaway backend + vite for the GUI, on isolated ports, torn down afterwards.

    The GUI will not render ``[data-testid="app-root"]`` until its backend answers, so both are
    needed: a vite-only harness makes every gate fail for the wrong reason (HARNESS FAIL, exit 2)
    and proves nothing about the gate. The backend's state dir is pinned inside a temp dir, so
    ``~/.kdnawork`` is never read or written.
    """
    if shutil.which("npx") is None:
        pytest.skip("the GUI gate negative controls need npx on PATH")
    if not SERVER_BIN.is_file():
        pytest.skip(f"the GUI gate negative controls need the server binary at {SERVER_BIN}")
    for dep in ("playwright-core", "vite"):
        if not (GUI / "node_modules" / dep).is_dir():
            pytest.skip(f"the GUI's node_modules/{dep} is not installed")
    for port, label in ((PORT, "vite"), (BACKEND_PORT, "backend")):
        if _port_open(port):
            pytest.skip(f"port {port} is already in use; refusing to grade a foreign {label}")

    state_dir = tempfile.mkdtemp(prefix="kdna-negctl-state.")
    backend_log = REPO / ".negctl-backend.log"
    vite_log = REPO / ".negctl-vite.log"
    # CI installs the backend with `pip install -e ./kdna-work`, so the checkout under test and the
    # importable package are the same tree. A worktree's `.venv` symlinks the main checkout's venv,
    # whose editable finder points at THAT tree — a same-tree frontend then talks to a stale
    # backend (the 2026-09-30 triage measured 174/175 404s that way). PYTHONPATH is consulted
    # before the editable finder (which only appends itself to sys.meta_path), so it pins the
    # server to THIS checkout without touching the shared venv.
    checkout_path = os.pathsep.join((str(REPO / "kdna-work"), str(REPO / "vendor" / "kdna-python-sdk")))
    inherited = os.environ.get("PYTHONPATH", "")
    backend_env = {
        **os.environ,
        "COWORKER_API_TOKEN": TOKEN,
        "COWORKER_STATE_DIR": state_dir,
        # CI's runner has no keychain, so `account_wall.status()` reports signed-out and the GUI
        # boots straight to `[data-testid="app-root"]`. On a developer's Mac the SAME temp state dir
        # still reads the real keychain: signed IN, no super-assistant identity (that store lives in
        # the temp dir), and `ca086015`'s naming wall then renders INSTEAD of app-root — every axe
        # step would measure a page that never boots. Pinning the vault to its own file (the
        # documented switch "for hermetic tests / headless CI where no keyring backend exists") puts
        # the account where CI has it, instead of inheriting whoever is signed in on this machine.
        "KDNWORK_WALL_VAULT": "file",
        "PYTHONPATH": checkout_path + (os.pathsep + inherited if inherited else ""),
    }
    with backend_log.open("wb") as backend_sink:
        backend = subprocess.Popen(
            [str(SERVER_BIN), "--cwd", state_dir, "--port", str(BACKEND_PORT)],
            cwd=str(REPO),
            env=backend_env,
            stdout=backend_sink,
            stderr=subprocess.STDOUT,
        )
    deadline = time.time() + 90
    while time.time() < deadline and not _http_ok(f"{BACKEND}/v1/health", TOKEN):
        if backend.poll() is not None:
            pytest.skip(f"the backend exited early (see {backend_log.name})")
        time.sleep(0.5)
    if not _http_ok(f"{BACKEND}/v1/health", TOKEN):
        backend.terminate()
        pytest.skip(f"the backend never answered on {BACKEND} (see {backend_log.name})")
    _name_the_super_assistant()

    with vite_log.open("wb") as vite_sink:
        vite = subprocess.Popen(
            ["npx", "vite", "--port", str(PORT), "--strictPort", "--host", "127.0.0.1"],
            cwd=str(GUI),
            env={
                **os.environ,
                "VITE_COWORKER_HTTP": BACKEND,
                "VITE_COWORKER_WS": BACKEND.replace("http://", "ws://"),
                "VITE_COWORKER_API_TOKEN": TOKEN,
            },
            stdout=vite_sink,
            stderr=subprocess.STDOUT,
        )
    try:
        deadline = time.time() + 90
        while time.time() < deadline and not _port_open(PORT):
            if vite.poll() is not None:
                pytest.skip(f"vite exited early (see {vite_log.name})")
            time.sleep(0.5)
        if not _port_open(PORT):
            pytest.skip(f"vite never bound {PORT} (see {vite_log.name})")
        yield BASE
    finally:
        for proc in (vite, backend):
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:  # pragma: no cover - teardown belt
                proc.kill()
        vite_log.unlink(missing_ok=True)
        backend_log.unlink(missing_ok=True)
        shutil.rmtree(state_dir, ignore_errors=True)


def _run_gate(script: str, env_extra: dict[str, str], timeout: int = 600) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "GUI_URL": BASE,
        "AUDIT_WORKSPACE": "/tmp/kdna-negctl-ws",
        **env_extra,
    }
    return subprocess.run(
        ["node", str(SCRIPTS / script)],
        cwd=str(REPO),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


class TestAxeAuditGate:
    """``scripts/gui_axe_audit.cjs`` must go red when an audited page throws (P1.3)."""

    def test_uncaught_page_error_fails_the_gate_and_the_conclusion_is_honest(self, gui_server):
        # Pre-fix the exit code counted only P0 violations and unreached REQUIRED steps, so a page
        # that booted and then threw was still graded green. The fault makes every themed page
        # throw once, after boot. The same run also exercises the honest-coverage half: a surface
        # the audit could not reach must be named, so green is never read as "all scanned".
        done = _run_gate("gui_axe_audit.cjs", {"GUI_AUDIT_FAULT": "pageerror"})
        output = done.stdout + done.stderr
        assert done.returncode == 1, f"the axe gate passed a page that threw:\n{output[-3000:]}"
        assert "injected page error" in output
        assert "NOT AUDITED" in done.stdout, done.stdout[-2000:]

    def test_a_locator_that_arrives_late_is_rescued_and_says_so(self, gui_server):
        # 阶段 A 收口 补 (2026-09-21). CI run 35584783085's dark theme died in step
        # `06c-connectors-email-wizard` with `TimeoutError: locator.waitFor: Timeout 8000ms exceeded.`
        # — the light theme passed the same step on the same build, and the log named neither the
        # locator nor an attempt. The fault hides ONE door for 60s in front of that step's first
        # attempt, so the step's own (unchanged) budget has to fail and a later attempt has to settle.
        # The audit's verdict must not change either: a rescue is ANNOUNCED, never a quieter green.
        done = _run_gate("gui_axe_audit.cjs", {"GUI_AUDIT_FAULT": "late-anchor"})
        output = done.stdout + done.stderr
        assert done.returncode == 0, f"the bounded retry did not rescue the late locator:\n{output[-3000:]}"
        assert "settled on attempt" in output, output[-2000:]
        assert 'waiting for locator(\'[data-testid="rail-mode-work"]\')' in output, output[-2000:]
        assert "step reset" in output, output[-2000:]

    def test_every_step_survives_a_refused_first_attempt(self, gui_server):
        # The same loop, exercised for EVERY step instead of only the one a real failure happens to
        # hit: attempt 1 of each step refuses before touching the page, so the boot reset and the
        # retry run everywhere. The audit must still be green and say `settled on attempt N` each
        # time — a retry that silently changed what a step audits would show up as a red here.
        done = _run_gate(
            "gui_axe_audit.cjs", {"GUI_AUDIT_FAULT": "first-attempt-fails"}, timeout=1200
        )
        output = done.stdout + done.stderr
        assert done.returncode == 0, f"a step did not survive the retry path:\n{output[-3000:]}"
        assert output.count("settled on attempt") >= 30, output[-2000:]
        assert "requiredStepsFailed: 0" in output, output[-2000:]


class TestVisualCheckGate:
    """``scripts/gui_visual_check.cjs`` must go red when the KDNA create form is unreachable (P1.4)."""

    def test_the_kdna_create_form_is_a_hard_requirement(self, gui_server):
        # Pre-fix this was `await clickIfVisible(...)` with the result dropped: the form could be
        # missing and the theme still reported OK. The fault removes the panel's only door, so the
        # create control can never appear.
        #
        # Budget raised 600s → 1800s (2026-09-30): a wall-clock ceiling, not a judgement. Measured
        # on this machine against the SAME-SOURCE backend (the 930 fixture repair), the harness now
        # walks every section to the end — it used to die at the `15-longtitle-collapsed-panel`
        # TypeError, which ended the run early — and the full pass takes ~11m50s wall. The verdict
        # asserted below is unchanged.
        done = _run_gate("gui_visual_check.cjs", {"GUI_VISUAL_FAULT": "form"}, timeout=1800)
        output = done.stdout + done.stderr
        assert done.returncode == 1, f"the visual gate passed with no KDNA create form:\n{output[-3000:]}"
        assert "create form did not open" in output or "not clickable" in output


class TestE2eContinueGate:
    """``e2e/tasks-surface.spec.ts`` pins the active conversation, not just the surface (P1.1)."""

    def test_the_continue_specs_pass(self):
        if shutil.which("npx") is None:
            pytest.skip("the GUI e2e gate needs npx on PATH")
        if not (GUI / "node_modules" / "@playwright" / "test").is_dir():
            pytest.skip("the GUI's node_modules/@playwright/test is not installed")
        done = subprocess.run(
            ["npx", "playwright", "test", "e2e/tasks-surface.spec.ts", "--workers=2", "--reporter=line"],
            cwd=str(GUI),
            capture_output=True,
            text=True,
            timeout=600,
        )
        assert done.returncode == 0, (done.stdout + done.stderr)[-4000:]

    def test_the_continue_specs_assert_the_thread_identity(self):
        # The repair itself: the spec must name the session and the persona, not only the surface.
        spec = (GUI / "e2e" / "tasks-surface.spec.ts").read_text(encoding="utf-8")
        assert '__task__t0123456789ab' in spec
        assert '"data-agent", "code"' in spec
        assert 'surfaces: { cowork: true, chat: false, code: false }' in spec

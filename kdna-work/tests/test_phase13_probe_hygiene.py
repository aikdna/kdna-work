"""The phase-13 probe script must not touch the environment of whoever imports it.

`tests/phase13_audit_probe.py` is a *script* (run with `../.venv/bin/python
tests/phase13_audit_probe.py`), but it sits under `tests/`, so pytest imports it when its path
is passed explicitly (`pytest tests/phase13_audit_probe.py tests/test_usage_metering.py`). Its
module-level `os.environ` writes used to point `COWORKER_STATE_DIR` / `KDNWORK_USAGE_LEDGER` at
its own scratch directory for the rest of the session, which made two tests in an unrelated
file fail (`test_local_setup_demo_turn_is_metered_through_the_router` recorded `purpose='main'`,
`test_summary_and_export_by_session_day_employee` read the wrong ledger) — a red that pointed
at the wrong file. The owner-side verification run of 2026-09-19 found it; this test pins the
fix so the importer's environment stays exactly as it was.

Deliberately a subprocess check: the property is about *importing* the module in a fresh
interpreter, which cannot be observed from inside this one without leaving the environment
mutated for every later test in the session.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

_KDNA_WORK = Path(__file__).resolve().parents[1]
_PROBE = _KDNA_WORK / "tests" / "phase13_audit_probe.py"

# Importing must be inert for these two: they are what the probe used to overwrite.
_WATCHED = ("COWORKER_STATE_DIR", "KDNWORK_USAGE_LEDGER")

_IMPORT_AND_REPORT = """
import importlib.util, json, os, sys
before = {k: os.environ.get(k) for k in WATCHED}
spec = importlib.util.spec_from_file_location("phase13_audit_probe_under_test", PROBE)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
after = {k: os.environ.get(k) for k in WATCHED}
print(json.dumps({"before": before, "after": after}))
""".replace("WATCHED", repr(list(_WATCHED))).replace("PROBE", repr(str(_PROBE)))


def test_importing_the_probe_leaves_the_environment_alone():
    result = subprocess.run(
        [sys.executable, "-c", _IMPORT_AND_REPORT],
        cwd=_KDNA_WORK,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload["after"] == payload["before"], (
        "importing tests/phase13_audit_probe.py rewrote the caller's environment: "
        f"{payload}"
    )


def test_the_probe_still_runs_as_a_script():
    """The isolation the probe needs is real in its documented mode — as the script itself."""
    result = subprocess.run(
        [sys.executable, str(_PROBE)],
        cwd=_KDNA_WORK,
        capture_output=True,
        text=True,
        timeout=900,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    assert "ALL PHASE 13 PROBES PASSED" in result.stdout

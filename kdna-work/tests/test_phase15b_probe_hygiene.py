"""The phase-15B probes must be import-safe and must actually run as scripts.

Same lesson as `test_phase15a_probe_hygiene.py`: these files live under `tests/`, so pytest
imports them whenever their path is passed explicitly. A probe that writes `os.environ` at
module scope poisons the whole session (state dir, ledger); one that cannot run standalone is
not evidence. Both are pinned here.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

_KDNA_WORK = Path(__file__).resolve().parents[1]
_PROBES = (
    _KDNA_WORK / "tests" / "phase15b_owner_lock_probe.py",
    _KDNA_WORK / "tests" / "phase15b_reviewer_input_probe.py",
)

_WATCHED = ("COWORKER_STATE_DIR", "KDNWORK_USAGE_LEDGER", "KDNWORK_USAGE_PRICING_FILE")

_IMPORT_AND_REPORT = """
import importlib.util, json, os, sys
before = {k: os.environ.get(k) for k in WATCHED}
spec = importlib.util.spec_from_file_location("phase15b_probe_under_test", PROBE)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
after = {k: os.environ.get(k) for k in WATCHED}
print(json.dumps({"before": before, "after": after}))
"""


def _probe_id(path: Path) -> str:
    return path.stem


def test_importing_each_probe_leaves_the_environment_alone():
    for probe in _PROBES:
        script = _IMPORT_AND_REPORT.replace("WATCHED", repr(list(_WATCHED))).replace(
            "PROBE", repr(str(probe))
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=_KDNA_WORK,
            capture_output=True,
            text=True,
            timeout=300,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        assert result.returncode == 0, f"{_probe_id(probe)}: {result.stderr}"
        payload = json.loads(result.stdout.strip().splitlines()[-1])
        assert payload["after"] == payload["before"], (
            f"importing {probe.name} rewrote the caller's environment: {payload}"
        )


def test_the_owner_lock_probe_runs_as_a_script():
    result = subprocess.run(
        [sys.executable, str(_PROBES[0])],
        cwd=_KDNA_WORK,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    assert "PHASE15B OWNER-LOCK PROBE: PASS" in result.stdout
    # It must show the mechanism, not just a verdict.
    assert "'heartbeat_at'" in result.stdout
    assert "负向对照" in result.stdout


def test_the_reviewer_input_probe_runs_as_a_script():
    result = subprocess.run(
        [sys.executable, str(_PROBES[1])],
        cwd=_KDNA_WORK,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    assert "PHASE15B REVIEWER INPUT PROBE: CLEAN" in result.stdout
    assert "一条真实请求的原样" in result.stdout

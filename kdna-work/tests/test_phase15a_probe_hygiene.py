"""The phase-15A audit probe must not touch the environment of whoever imports it.

`tests/phase15a_prompt_cache_probe.py` is a script (`../.venv/bin/python
tests/phase15a_prompt_cache_probe.py`), but it sits under `tests/`, so pytest imports it
whenever its path is passed explicitly. The phase-13 probe shipped with module-level
`os.environ` writes and poisoned the whole session's state dir/ledger (owner-side review
found it on 2026-09-19). This file pins the fix for the new probe the same way: the env
writes happen inside `main()`, so importing the module changes nothing — while running it as
the script still isolates itself (mktemp state dir, own ledger, own price table).

Second pinned property (owner-side review, same day): `--tree <path>` must measure the tree it
names. The venv's editable install pins `coworker` to THIS checkout, so a probe copied into an
extracted old tree silently measured the current checkout while looking like an old-tree run.
The probe now inserts `<tree>/kdna-work` at `sys.path[0]` before importing and hard-guards the
result — a tree that does not provide `coworker` must fail loudly and print no numbers.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

_KDNA_WORK = Path(__file__).resolve().parents[1]
_PROBE = _KDNA_WORK / "tests" / "phase15a_prompt_cache_probe.py"

_WATCHED = ("COWORKER_STATE_DIR", "KDNWORK_USAGE_LEDGER", "KDNWORK_USAGE_PRICING_FILE")

_IMPORT_AND_REPORT = """
import importlib.util, json, os, sys
before = {k: os.environ.get(k) for k in WATCHED}
spec = importlib.util.spec_from_file_location("phase15a_probe_under_test", PROBE)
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
        "importing tests/phase15a_prompt_cache_probe.py rewrote the caller's environment: "
        f"{payload}"
    )


def test_the_probe_still_runs_as_a_script():
    """The isolation it needs is real in its documented mode — as the script itself, in a
    `mktemp` state dir. A one-turn session keeps this bounded."""
    result = subprocess.run(
        [sys.executable, str(_PROBE), "--turns", "1", "--rounds", "1"],
        cwd=_KDNA_WORK,
        capture_output=True,
        text=True,
        timeout=900,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
    assert "cache_read_share=" in result.stdout
    assert "price table" in result.stdout


def test_tree_flag_measures_the_named_tree(tmp_path):
    """`--tree <this checkout>` imports this checkout's `coworker` and says so."""
    repo = _KDNA_WORK.parent  # checkout root that contains kdna-work/
    result = subprocess.run(
        [sys.executable, str(_PROBE), "--tree", str(repo), "--turns", "1", "--rounds", "1"],
        cwd=_KDNA_WORK,
        capture_output=True,
        text=True,
        timeout=900,
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    assert "tree guard OK" in result.stdout
    assert str(_KDNA_WORK / "coworker" / "__init__.py") in result.stdout
    assert "cache_read_share=" in result.stdout


def test_tree_flag_accepts_the_kdna_work_dir_itself():
    result = subprocess.run(
        [sys.executable, str(_PROBE), "--tree", str(_KDNA_WORK), "--turns", "1", "--rounds", "0"],
        cwd=_KDNA_WORK,
        capture_output=True,
        text=True,
        timeout=900,
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    assert "tree guard OK" in result.stdout


def test_tree_flag_refuses_a_tree_without_coworker_and_prints_no_numbers(tmp_path):
    """The counterexample the owner reproduced: the editable finder would happily hand back
    THIS checkout's `coworker`. The guard must fail loudly instead of printing numbers."""
    empty = tmp_path / "not-a-checkout"
    empty.mkdir()
    result = subprocess.run(
        [sys.executable, str(_PROBE), "--tree", str(empty), "--turns", "1", "--rounds", "1"],
        cwd=_KDNA_WORK,
        capture_output=True,
        text=True,
        timeout=900,
    )
    assert result.returncode != 0, result.stdout[-2000:]
    assert "请求的树没有被导入" in result.stderr
    assert str(_KDNA_WORK / "coworker" / "__init__.py") in result.stderr  # what got imported
    # No measurement may be printed when the guard fails.
    assert "PROMPT SIDE" not in result.stdout
    assert "cache_read_share=" not in result.stdout

"""WF-28: a writable granted folder must also be readable (V run 20260925T061230Z-dba98bc6).

The general execution path hands the session's user-granted folders to the shared profile
generator: writable ones as ``writable_roots``, read-only ones as ``read_roots``. The old formula
put only ``workspace + read_roots`` in the read set, so a folder the user had just granted
read-write landed in ``file-write*`` but not in ``file-read*`` — `ls`/`cat` inside it died with
"Operation not permitted" while the host-side file tools kept working. This test pins the profile
text itself (the shared generator is the one place both execution paths read), so a future edit
that drops writable roots from the read set turns it red.

Deliberately NOT in ``test_local_sandbox.py``: that file belongs to the Track G lane working in the
same module. The real-sandbox before/after (rc=1 → rc=0) is a live re-walk for the V lane.
"""
import json
import re
from pathlib import Path

from coworker.tools.project_executor import project_profile

READ_RULE = "(allow file-read* file-map-executable"
WRITE_RULE = "(allow file-write*"


def _rule(profile: str, prefix: str) -> str:
    lines = [line for line in profile.splitlines() if line.startswith(prefix)]
    assert lines, f"profile has no rule starting with {prefix!r}"
    return lines[0]


def _paths(rule: str) -> set[str]:
    """The exact (subpath "…") literals of one rule — parsing, not substring matching, because the
    same path legitimately appears in the write rule too."""
    return set(re.findall(r'\(subpath ("(?:[^"\\]|\\.)*")\)', rule))


def test_a_writable_granted_root_lands_in_the_read_set(tmp_path):
    workspace = tmp_path / "ws"
    granted = tmp_path / "granted"
    workspace.mkdir()
    granted.mkdir()
    profile = project_profile(workspace, [granted], read_roots=[])
    read = _paths(_rule(profile, READ_RULE))
    assert json.dumps(str(granted)) in read, "a writable grant must be readable too (WF-28)"
    assert json.dumps(str(workspace)) in read
    assert json.dumps(str(granted)) in _paths(_rule(profile, WRITE_RULE))


def test_a_read_only_root_stays_out_of_the_write_set(tmp_path):
    workspace = tmp_path / "ws"
    granted = tmp_path / "granted"
    readonly = tmp_path / "reference"
    for path in (workspace, granted, readonly):
        path.mkdir()
    profile = project_profile(workspace, [granted], read_roots=[readonly])
    read = _paths(_rule(profile, READ_RULE))
    write = _paths(_rule(profile, WRITE_RULE))
    assert json.dumps(str(readonly)) in read
    assert json.dumps(str(readonly)) not in write
    assert json.dumps(str(granted)) in write and json.dumps(str(granted)) in read

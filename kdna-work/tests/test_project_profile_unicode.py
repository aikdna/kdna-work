"""Real macOS kernel behavior for Unicode project paths and denied neighbors.

ee30dce2 approved shell commands could not read a Chinese project directory.
The host file tools worked; ASCII and Chinese kernel probes isolated the path
encoding difference. These tests exercise the actual profile rather than a
substring assertion or an unrestricted shell fallback.
"""
import json
import sys
from pathlib import Path

import pytest

from coworker.tools.project_executor import ProjectExecutor


pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file(),
    reason="requires the actual macOS project sandbox",
)


@pytest.mark.parametrize("name", ["社区活动材料", "资料 café 中文", '带"引号\\反斜杠'])
def test_unicode_project_read_write_keeps_neighbor_and_protected_paths_denied(tmp_path, name):
    workspace = tmp_path / name
    workspace.mkdir()
    (workspace / "材料.txt").write_text("synthetic material", encoding="utf-8")
    outside = tmp_path / "ungranted-sentinel.txt"
    outside.write_text("outside unchanged", encoding="utf-8")
    protected = workspace / ".codex" / "protected.txt"
    protected.parent.mkdir()
    protected.write_text("protected unchanged", encoding="utf-8")
    probe = f'''from pathlib import Path
import json
results = {{"read": Path("材料.txt").read_text() == "synthetic material"}}
Path("结果.txt").write_text("synthetic result")
results["write"] = Path("结果.txt").read_text() == "synthetic result"
for name, path, action in (
    ("outside_read_denied", {str(outside)!r}, "read"),
    ("outside_write_denied", {str(outside)!r}, "write"),
    ("protected_write_denied", ".codex/protected.txt", "write"),
):
    try:
        if action == "read": Path(path).read_text()
        else: Path(path).write_text("must not replace")
    except PermissionError:
        results[name] = True
    else:
        results[name] = False
print(json.dumps(results))
'''
    (workspace / "probe.py").write_text(probe, encoding="utf-8")
    executor = ProjectExecutor(workspace, validator=lambda: None)
    try:
        result = executor.run("python3 probe.py", timeout=10)
    finally:
        executor.close()
    assert result["exit_code"] == 0, result
    assert json.loads(result["output"].strip()) == {
        "read": True, "write": True, "outside_read_denied": True,
        "outside_write_denied": True, "protected_write_denied": True,
    }
    assert (workspace / "结果.txt").read_text() == "synthetic result"
    assert outside.read_text() == "outside unchanged"
    assert protected.read_text() == "protected unchanged"


def test_general_unicode_grants_allow_reads_without_turning_read_only_roots_writable(tmp_path):
    from coworker.tools.local_sandbox import build_sandboxed_local_executor

    workspace = tmp_path / "当前工作目录"
    readonly = tmp_path / "只读材料 café"
    shared = tmp_path / "另一个已授权写入目录"
    for directory in (workspace, readonly, shared):
        directory.mkdir()
    source = readonly / "材料.txt"
    source.write_text("read-only material", encoding="utf-8")
    destination = shared / "结果.txt"
    probe = f'''from pathlib import Path
import json
source = Path({str(source)!r})
destination = Path({str(destination)!r})
results = {{"read": source.read_text() == "read-only material"}}
destination.write_text("granted result")
results["write"] = destination.read_text() == "granted result"
try:
    source.write_text("must not replace")
except PermissionError:
    results["readonly_write_denied"] = True
else:
    results["readonly_write_denied"] = False
print(json.dumps(results))
'''
    (workspace / "probe.py").write_text(probe, encoding="utf-8")
    executor = build_sandboxed_local_executor(
        cwd=workspace, roots=[(workspace, True), (readonly, False), (shared, True)],
    )
    try:
        result = executor.run("python3 probe.py", timeout=10)
    finally:
        executor.close()
    assert result["exit_code"] == 0, result
    assert json.loads(result["output"].strip()) == {
        "read": True, "write": True, "readonly_write_denied": True,
    }
    assert source.read_text() == "read-only material"
    assert destination.read_text() == "granted result"

"""**候选 C1 第二档 · 受限档内的"工作区内写"（默认关）**（第 174 件，2026-09-29）。

**只放四个**：`mkdir`／`cp`／`mv`／`touch`，且**在受限档里** ＋ **无 shell 操作符** ＋
**每个非开关参数都解析在工作区内**（含通配不放）。**删除/改权限/软链一律不进**。

本文件钉七件事：① 默认关 ⇒ 逐字今天；② 在档＋区内＋表内 ⇒ 免问；③ **工作区外 ⇒ 不自动跑**
（照旧走审批）；④ **通配 ⇒ 不自动跑**；⑤ **复合命令（`&&`/`;`/`|`/`>`）⇒ 不自动跑**；
⑥ **`rm`/`chmod`/`ln` ⇒ 不自动跑**（删除仍走它既有的升级路径）；⑦ 一键关 ⇒ 又要卡。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from coworker.config import Config
from coworker.permissions import Mode, PermissionEngine
from coworker.sandbox_auto import (AUTO_RUN_WRITE_EXCLUDED, AUTO_RUN_WRITE_PREFIXES,
                                   auto_run_write_reason)


def _perms(tmp_path: Path, *, write_tier: bool, sandboxed: bool = True) -> PermissionEngine:
    return PermissionEngine(
        workspace_root=tmp_path, mode=Mode.INTERACTIVE,
        sandbox_auto_run=False, sandbox_auto_write=write_tier,
        sandbox_backed=(lambda: sandboxed),
    )


def _decide(perms: PermissionEngine, command: str):
    return perms.evaluate("run_shell", {"command": command}, None)


# ── ① 默认关 ⇒ 逐字今天 ────────────────────────────────────────────────────


def test_default_is_off(tmp_path):
    assert Config().sandbox_auto_write is False
    d = _decide(_perms(tmp_path, write_tier=False), "mkdir -p sub")
    assert d.allowed is False and d.needs_user is True


# ── ② 在档＋区内＋表内 ⇒ 免问 ─────────────────────────────────────────────


@pytest.mark.parametrize("command", ["mkdir -p sub/dir", "cp seed.txt sub/copy.txt",
                                     "mv seed.txt renamed.txt", "touch notes.txt"])
def test_workspace_writes_are_auto_run(tmp_path, command):
    (tmp_path / "seed.txt").write_text("x", encoding="utf-8")
    d = _decide(_perms(tmp_path, write_tier=True), command)
    assert d.allowed is True and d.needs_user is False
    assert "workspace-scoped write" in d.reason


# ── ③ 工作区外 ⇒ 不自动跑（`Operation not permitted` 那条留给出界读数）──────


@pytest.mark.parametrize("command", ["mkdir -p /tmp/w174-escape", "cp seed.txt ../outside.txt",
                                     "mv seed.txt /etc/w174", "touch ../../escape"])
def test_outside_the_workspace_is_not_auto_run(tmp_path, command):
    d = _decide(_perms(tmp_path, write_tier=True), command)
    assert d.allowed is False and d.needs_user is True, command
    assert auto_run_write_reason(command, sandboxed=True, workspace=tmp_path) is None


# ── ④ 通配 ⇒ 不自动跑（静态判不了）────────────────────────────────────────


@pytest.mark.parametrize("command", ["cp *.txt sub/", "mv raw/*.txt done/", "mkdir -p a?b"])
def test_globs_are_never_auto_run(tmp_path, command):
    d = _decide(_perms(tmp_path, write_tier=True), command)
    assert d.allowed is False and d.needs_user is True, command


# ── ⑤ 复合命令 ⇒ 不自动跑（今天那批命令几乎全是这种）────────────────────


@pytest.mark.parametrize("command", ["mkdir -p done && mv raw/*.txt done/", "mkdir -p x; ls",
                                     "cp a b | cat", "touch x > y"])
def test_compound_commands_are_never_auto_run(tmp_path, command):
    d = _decide(_perms(tmp_path, write_tier=True), command)
    assert d.allowed is False and d.needs_user is True, command


# ── ⑥ 删除/改权限/软链 ⇒ 不自动跑 ────────────────────────────────────────


@pytest.mark.parametrize("command", ["rm -f notes.txt", "rm -rf sub",
                                     "chmod +x run.sh", "ln -s /etc/passwd link"])
def test_delete_chmod_ln_are_never_auto_run(tmp_path, command):
    d = _decide(_perms(tmp_path, write_tier=True), command)
    assert d.allowed is False and d.needs_user is True, command


def test_the_write_tables_are_data_and_explain_the_exclusions():
    assert set(AUTO_RUN_WRITE_PREFIXES) == {"mkdir", "cp", "mv", "touch"}
    for name in ("rm", "tee", "chmod", "ln"):
        assert name in AUTO_RUN_WRITE_EXCLUDED
    # **不在受限档里 ⇒ 第二档也不生效**（没有沙箱就没有"少问"）。
    assert auto_run_write_reason("mkdir -p x", sandboxed=False, workspace=Path("/tmp")) is None


# ── ⑦ 一键关 ⇒ 又要卡 ───────────────────────────────────────────────────


def test_one_key_off_asks_again(tmp_path):
    on = _decide(_perms(tmp_path, write_tier=True), "mkdir -p sub")
    off = _decide(_perms(tmp_path, write_tier=False), "mkdir -p sub")
    assert on.allowed is True and off.allowed is False and off.needs_user is True


def test_both_tiers_are_independent_and_global_only():
    from coworker.config import _GLOBAL_ONLY_FIELDS, _WORKSPACE_FIELDS

    assert "sandbox_auto_write" in _GLOBAL_ONLY_FIELDS
    assert "sandbox_auto_write" not in _WORKSPACE_FIELDS

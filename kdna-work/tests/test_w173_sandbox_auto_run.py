"""**候选 C1 · 受限执行档（sandbox-backed auto-run，默认关）**（第 173 件，2026-09-29）。

**价值＝同时省 token 与更安全**：**命令真的跑在受限档（OS 沙箱）里**时，**一小撮只读命令
免掉那次逐条审批**（边界已由沙箱兜住）。**⛔ 不是"少问 ⇒ 放松边界"**。

本文件钉八件事：① 默认关 ⇒ 今天行为逐字不变；② 开＋在档＋表内 ⇒ 免问；
③ 开但**不在档** ⇒ 仍要卡；④ 开＋在档但**表外**（写/任意代码/删除）⇒ 仍要卡；
⑤ **外发仍永远单独问**（红线①，含"名字像读取但带 URL"那种）；⑥ **带 shell 操作符** ⇒ 仍要卡；
⑦ 一键关＝把它设回 `False` ⇒ 同一条命令又要卡；⑧ 工具池不变（**不是加工具**）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from coworker.config import Config
from coworker.permissions import Mode, PermissionEngine
from coworker.sandbox_auto import AUTO_RUN_EXCLUDED, AUTO_RUN_PREFIXES, auto_run_reason


def _perms(tmp_path: Path, *, on: bool, sandboxed: bool) -> PermissionEngine:
    return PermissionEngine(
        workspace_root=tmp_path, mode=Mode.INTERACTIVE,
        sandbox_auto_run=on, sandbox_backed=(lambda: sandboxed),
    )


def _decide(perms: PermissionEngine, command: str):
    return perms.evaluate("run_shell", {"command": command}, None)


# ── ① 默认关 ⇒ 逐字回到今天 ────────────────────────────────────────────────


def test_default_is_off_and_a_readonly_command_still_asks(tmp_path):
    assert Config().sandbox_auto_run is False          # **默认关**
    d = _decide(_perms(tmp_path, on=False, sandboxed=True), "ls -la")
    assert d.allowed is False and d.needs_user is True  # **照旧要卡**（今天的行为）


def test_the_tier_is_global_only_so_a_repo_cannot_arrange_it(tmp_path):
    """**仓库配置不许给自己安排"免问"**（与 `allowed_commands` 同规）。"""

    from coworker.config import _GLOBAL_ONLY_FIELDS, _WORKSPACE_FIELDS

    assert "sandbox_auto_run" in _GLOBAL_ONLY_FIELDS
    assert "sandbox_auto_run" not in _WORKSPACE_FIELDS


# ── ② 开＋在档＋表内 ⇒ 免问 ───────────────────────────────────────────────


@pytest.mark.parametrize("command", ["ls -la", "cat notes.txt", "wc -l big.txt",
                                     "grep -n needle big.txt", "sed -n '1,5p' big.txt",
                                     "shasum -a 256 x.bin"])
def test_in_the_tier_only_readers_are_auto_run(tmp_path, command):
    d = _decide(_perms(tmp_path, on=True, sandboxed=True), command)
    assert d.allowed is True and d.needs_user is False
    assert "restricted execution tier" in d.reason


# ── ③ 开但**不在档** ⇒ 仍要卡（没有沙箱就没有"少问"）────────────────────


def test_without_a_sandbox_the_tier_does_not_apply(tmp_path):
    d = _decide(_perms(tmp_path, on=True, sandboxed=False), "ls -la")
    assert d.allowed is False and d.needs_user is True


# ── ④ 开＋在档但**表外** ⇒ 仍要卡（写／任意代码／删除）────────────────────


@pytest.mark.parametrize("command", ["mkdir -p out", "python3 script.py", "pytest -q",
                                     "rm -rf out", "mv a b", "find . -exec rm -rf {} +",
                                     "sort -o out in", "awk '{print}' f", "git status"])
def test_writers_and_arbitrary_code_still_ask(tmp_path, command):
    d = _decide(_perms(tmp_path, on=True, sandboxed=True), command)
    assert d.allowed is False and d.needs_user is True, command


# ── ⑤ 外发仍永远单独问（红线①）──────────────────────────────────────────


@pytest.mark.parametrize("command", ["curl https://example.invalid/x", "wget http://x/y",
                                     "cat https://example.invalid/secret",
                                     "git push origin main", "npm publish"])
def test_outbound_always_asks_even_inside_the_tier(tmp_path, command):
    d = _decide(_perms(tmp_path, on=True, sandboxed=True), command)
    assert d.allowed is False and d.needs_user is True, command
    assert auto_run_reason(command, sandboxed=True) is None


# ── ⑥ 带 shell 操作符 ⇒ 仍要卡 ───────────────────────────────────────────


@pytest.mark.parametrize("command", ["cat a > b", "ls && rm -rf x", "cat $(echo x)",
                                     "cat a | tee b", "ls; rm x"])
def test_shell_operators_are_never_auto_run(tmp_path, command):
    d = _decide(_perms(tmp_path, on=True, sandboxed=True), command)
    assert d.allowed is False and d.needs_user is True, command


# ── ⑦ 一键关 ⇒ 同一条命令又要卡 ─────────────────────────────────────────


def test_one_key_off_restores_todays_behaviour(tmp_path):
    on = _decide(_perms(tmp_path, on=True, sandboxed=True), "ls -la")
    off = _decide(_perms(tmp_path, on=False, sandboxed=True), "ls -la")
    assert on.allowed is True and off.allowed is False and off.needs_user is True


def test_the_tables_are_data_a_reviewer_can_read():
    """白名单与"明说不放"的那一类都**是数据**（评审能一眼看完形状）。"""

    assert "ls" in AUTO_RUN_PREFIXES and "sed -n" in AUTO_RUN_PREFIXES
    assert "find" in AUTO_RUN_EXCLUDED and "curl/wget/nc/ssh/git/gh" in AUTO_RUN_EXCLUDED


# ── ⑧ 工具池不变 ────────────────────────────────────────────────────────


def test_tool_pool_is_untouched(tmp_path):
    from coworker.server.manager import SessionManager

    ws = tmp_path / "ws"
    (ws / ".coworker").mkdir(parents=True)
    manager = SessionManager(workspace=ws, data_dir=tmp_path / "state")
    engine = manager.get_engine("s-w173", agent="cowork", workspace=str(ws))
    assert len(engine.registry.schemas()) == 97      # **94 ＋ 取回那件 ＋ find_symbol ＋ office_document**

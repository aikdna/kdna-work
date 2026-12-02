"""**C5（第 187 件）：`run_shell` 的推进信号 —— ⛔ 默认关**。

**缺口的来历（第 166 件点名）**：`_is_progress`（`engine.py:211`）**只认"成功的写入"**
（`risk.WRITE_TOOLS`）⇒ **`run_shell` 的真推进读不出来** ⇒ 一条**只走 shell** 的合法长活
（跑测试／装依赖／反复落产物的探测）会被"同工具连击 N＝20"那条早停切掉。

**本件补的那条信号**（`config.shell_progress_signal`，**默认 `False`**）：开着时，一次 `run_shell`
在满足任一条时**也算推进**：

* **(S1)** 这次调用**让工作区的字节指纹变了**（新增／删除／内容变化；**排除** `.git/`／`.coworker/`／
  `__pycache__/`／`*.pyc|pyo`）；
* **(S2)** 同一个 `(工具, 目标)` **由失败转为成功**。

**⛔ 本件没动任何阈值**：`NO_PROGRESS_LIMIT` 仍是 20、`repeated_failure`／`attempt_rounds_exceeded` 的
K 也一个没动 —— **只改"什么算推进"，不碰"几次算太多"**（第 166 件的硬口径）。
"""

from __future__ import annotations

import asyncio

from coworker import engine as engine_module
from coworker.config import Config
from coworker.engine import (
    NO_PROGRESS_CODE,
    NO_PROGRESS_LIMIT,
    TurnEngine,
    _workspace_fingerprint,
)
from coworker.events import EventType
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.tools import ToolRegistry


class _ScriptProvider(ProviderClient):
    """按序发同一条 `run_shell`；用完就停。"""

    def __init__(self, command_for, steps: int):
        self.command_for = command_for
        self.steps = steps
        self.served = 0

    def complete(self, **kwargs):
        i = self.served
        self.served += 1
        if i >= self.steps:
            return AssistantTurn(text="done", finish_reason="stop")
        return AssistantTurn(
            tool_calls=[ToolCall(f"c{i}", name="run_shell",
                                 arguments={"command": self.command_for(i)})],
            finish_reason="tool_calls")

    def capabilities(self, model):
        return ModelCapabilities()


def _engine(tmp_path, command_for, steps, *, shell_progress_signal: bool):
    """一个**假 `run_shell`**：`advance` 时真往工作区落一行（＝真推进）；否则零副作用。"""

    registry = ToolRegistry()

    def run_shell(command: str = "", **kwargs):
        if command.startswith("ADVANCE"):
            with (tmp_path / "notes.txt").open("a", encoding="utf-8") as handle:
                handle.write(f"{command}\n")
        return {"exit_code": 0, "output": command}

    registry.register(
        run_shell,
        schema={"type": "function", "function": {"name": "run_shell", "parameters": {
            "type": "object", "properties": {"command": {"type": "string"}},
        }}},
    )
    return TurnEngine(
        provider=_ScriptProvider(command_for, steps),
        registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="fake",
        max_iterations=200,
        attempt_round_limit=40,
        shell_progress_signal=shell_progress_signal,
    )


def _turn_end(engine):
    async def scenario():
        return [event async for event in engine.run("go")]

    events = asyncio.run(scenario())
    return [e for e in events if e.type is EventType.TURN_END][-1].data


def _shell_results(engine) -> int:
    return len([m for m in engine.messages if m.get("role") == "tool"])


# ── ① 默认关 ＋ ⛔ 阈值一个没动 ────────────────────────────────────────────────


def test_the_flag_is_off_by_default_and_no_threshold_moved():
    """**默认关**（⇒ 行为逐字照今天）；**阈值一个都没动**（第 166 件的硬口径）。"""

    assert Config().shell_progress_signal is False
    assert NO_PROGRESS_LIMIT == 20                    # ⛔ 没放宽
    assert engine_module.NO_PROGRESS_CODE == "no_progress_same_tool"


# ── ② 一键关：`False` ⇒ 逐字回今天（纯 shell 长探测仍在第 20 条被切）────────────────


def test_off_is_todays_behaviour(tmp_path):
    """**一键关**：`shell_progress_signal = False` ⇒ 30 步只走 shell 的长探测**仍在第 20 步被切**。"""

    engine = _engine(tmp_path, lambda i: f"ADVANCE {i}", 30, shell_progress_signal=False)
    end = _turn_end(engine)
    assert end["status"] == NO_PROGRESS_CODE
    assert _shell_results(engine) == NO_PROGRESS_LIMIT == 20


# ── ③ 正向：开着时，**真在推进**的纯 shell 长探测能继续 ──────────────────────────


def test_on_lets_a_real_shell_only_probe_continue(tmp_path):
    """**能继续**：每步都真落一行（工作区字节变了）⇒ 30 步**跑完**、不再被切。"""

    engine = _engine(tmp_path, lambda i: f"ADVANCE {i}", 30, shell_progress_signal=True)
    end = _turn_end(engine)
    assert end["status"] == "completed", end
    assert _shell_results(engine) == 30
    assert len((tmp_path / "notes.txt").read_text(encoding="utf-8").splitlines()) == 30


# ── ④ 负向（真跑）：⛔ 不许把"烧"读成"推进" ─────────────────────────────────────


def test_negative_a_burn_with_fresh_output_is_still_not_progress(tmp_path):
    """**输出每次都新、但工作区一个字节没动 ⇒ 不算推进**（`date` 那种）。仍停在第 20 步。"""

    engine = _engine(tmp_path, lambda i: f"date +%s%N # {i}", 400, shell_progress_signal=True)
    end = _turn_end(engine)
    assert end["status"] == NO_PROGRESS_CODE
    assert _shell_results(engine) == NO_PROGRESS_LIMIT


def test_negative_a_varying_command_burn_is_still_not_progress(tmp_path):
    """**命令每次都不同、成功、零副作用 ⇒ 不算推进**（不撞"同目标反复失败"那条）。仍停在第 20 步。"""

    engine = _engine(tmp_path, lambda i: f"echo burn-{i}", 400, shell_progress_signal=True)
    end = _turn_end(engine)
    assert end["status"] == NO_PROGRESS_CODE
    assert _shell_results(engine) == NO_PROGRESS_LIMIT


# ── ⑤ 负向：缓存**不许**当推进（第 187 件实测到的真陷阱）──────────────────────────


def test_negative_python_caches_are_excluded_from_the_fingerprint(tmp_path):
    """**排除名单的必要性**：T4 那种"重跑失败测试"的**第一趟**会写一个 `__pycache__/*.pyc` ——
    不排除的话，**烧的第一步**就会被读成推进。"""

    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "calc.cpython-314.pyc").write_bytes(b"\x00\x01")
    (tmp_path / "mod.pyc").write_bytes(b"\x00\x01")
    (tmp_path / "real.py").write_text("x = 1\n", encoding="utf-8")

    fp = _workspace_fingerprint(tmp_path)
    assert set(fp) == {"real.py"}, fp


def test_negative_the_fingerprint_is_fail_safe(tmp_path):
    """**fail-safe**：根不存在／读不到 ⇒ `None`（＝**不表态**，绝不许把回合弄坏）。"""

    assert _workspace_fingerprint(tmp_path / "nope") is None
    assert _workspace_fingerprint("") is None
    assert _workspace_fingerprint(None) is None


# ── ⑥ (S2) 由失败转成功 ────────────────────────────────────────────────────


def test_transition_from_failure_to_success_counts(tmp_path):
    """`(S2)`：同一条目标**由失败转为成功**算推进；拒绝／超时／报错**不算**。"""

    engine = _engine(tmp_path, lambda i: f"echo {i}", 1, shell_progress_signal=True)
    ok = {"exit_code": 0}
    call = ToolCall("t", name="run_shell", arguments={"command": "pytest"})

    assert engine._shell_progress(ok, "ok", call, had_failed=True) is True
    assert engine._shell_progress({"refused": True}, "ok", call, had_failed=True) is False
    assert engine._shell_progress({"timed_out": True}, "ok", call, had_failed=True) is False
    assert engine._shell_progress(ok, "error", call, had_failed=True) is False


def test_non_shell_tools_are_unaffected(tmp_path):
    """这条信号**只管 `run_shell`**：别的工具（读类）走它 ⇒ 一律 `False`。"""

    engine = _engine(tmp_path, lambda i: f"echo {i}", 1, shell_progress_signal=True)
    call = ToolCall("t", name="read_file", arguments={"path": "a"})
    assert engine._shell_progress({"exit_code": 0}, "ok", call, had_failed=True) is False


# ── ⑦ 上界仍在：把这条早停整条关掉 ⇒ 由 K＝40（`attempt_rounds_exceeded`）兜住 ────────────


def test_upper_bound_still_bounds_a_shell_burn(tmp_path, monkeypatch):
    """**不失控**：把"无进展早停"整条关掉 ⇒ 一条只走 shell 的烧**仍被 K＝40 兜住**。"""

    monkeypatch.setattr(engine_module, "NO_PROGRESS_LIMIT", 10 ** 9)
    engine = _engine(tmp_path, lambda i: f"echo burn-{i}", 400, shell_progress_signal=True)
    engine.attempt_round_limit = 7
    end = _turn_end(engine)
    assert end["status"] == "attempt_rounds_exceeded", end
    assert _shell_results(engine) == 7

"""**W36 · 资源型硬闸 ＋ 每步落盘 ＋ 结构化退出**（第 95 回合，2026-09-28）。

**依据**（本件"先量"读数，`bench/harness-parity/turn_budget_census.py`）：真产物 188 行里
**步数最大 34／墙钟最大 141 s**；**成本 today 不可知（`cost_known` 0/188）**；
**连续格式错误今天没有任何上限**（一个一直吐坏格式的 provider 能连跑 **40** 次才被 K 兜住）。

**硬验收**：(i) 四类退出各有稳定 `stop_code`；(ii) 每步轨迹可回放；(iii) 运行读数进模型那处；
**(iv) 负向 A：关掉成本闸 ⇒ 照样跑到既有上限**（证明闸在起作用）；**(v) 负向 B：墙钟到点 ⇒ 按 code 收口**。
**默认全关** ⇒ 行为逐字不变。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server.manager import SessionManager
from coworker.turn_limits import STOP_CODE_COST, STOP_CODE_FORMAT, STOP_CODE_STEP, STOP_CODE_WALL


class _ToolLoop(ProviderClient):
    """每一轮都请求同一个无害工具（让回合一直转下去）。"""

    def __init__(self, *, mangled: bool = False) -> None:
        self.calls = 0
        self.seen_contexts: list[str] = []
        self._mangled = mangled

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        for msg in reversed(messages or []):
            if isinstance(msg.get("content"), str) and "<system-context>" in msg["content"]:
                self.seen_contexts.append(msg["content"])
                break
        return AssistantTurn(
            tool_calls=[ToolCall(id=f"c{self.calls}", name="list_files", arguments={"path": "."},
                                 parse_error=self._mangled)],
            finish_reason="tool_calls",
        )

    def capabilities(self, model):
        return ModelCapabilities()


class _SlowToolLoop(_ToolLoop):
    """每调用一次模型就**把假表往前推 `step_s` 秒**（墙钟闸要的就是这个）。"""

    def __init__(self, box: list, step_s: float, **kw) -> None:
        super().__init__(**kw)
        self._box, self._step_s = box, step_s

    def complete(self, *, model, messages, tools=None, **settings):
        turn = super().complete(model=model, messages=messages, tools=tools, **settings)
        self._box[0] += self._step_s
        return turn


def _engine(tmp_path: Path, name: str, **cfg):
    ws = tmp_path / name / "ws"
    (ws / ".coworker").mkdir(parents=True)
    (ws / ".coworker" / "config.toml").write_text(
        "\n".join(f"{k} = {v}" for k, v in cfg.items()) + "\n", encoding="utf-8"
    )
    manager = SessionManager(workspace=ws, data_dir=tmp_path / name / ".coworker")
    return manager.get_engine(name, agent="cowork", workspace=str(ws))


def _run(engine, provider) -> list:
    engine.provider = provider
    events = []

    async def go():
        async for event in engine.run("go"):
            events.append(event)

    asyncio.run(go())
    return events


def _turn_end(events) -> dict:
    from coworker.events import EventType

    ends = [e for e in events if e.type is EventType.TURN_END]
    assert ends, "应有 TURN_END"
    return ends[-1].data or {}


# ── 默认全关：行为逐字不变 ──────────────────────────────────────────────────────


# ── 默认档（**第 100 回合把它从"全关"翻成"宽松档默认开"**）────────────────────────


def test_default_is_the_loose_profile_and_one_key_off_restores_old_behaviour(tmp_path):
    """**改后**：默认＝宽松档（100 步／3600 s／3 次格式错误／$3.0）；**改前**＝四项全 0。

    **一键关**（`turn_limits_enabled = false`）⇒ 四条一起归 0 ＝ 回到"改前"的行为。
    """

    from coworker.turn_limits import (LOOSE_COST_USD, LOOSE_FORMAT_ERRORS, LOOSE_STEP_LIMIT,
                                      LOOSE_WALL_SECONDS)

    engine = _engine(tmp_path, "loose")
    assert engine._budget.enabled is True                    # **默认就是开的**
    assert engine._budget.step_limit == LOOSE_STEP_LIMIT == 100
    assert engine._budget.wall_seconds == LOOSE_WALL_SECONDS == 3600.0
    assert engine._budget.format_error_limit == LOOSE_FORMAT_ERRORS == 3
    assert engine._budget.cost_limit_usd == LOOSE_COST_USD == 3.0
    assert engine._step_trace.enabled is False               # 每步落盘仍默认关

    off = _engine(tmp_path, "offswitch", turn_limits_enabled="false")
    assert off._budget.enabled is False                      # **一键关**
    assert off._budget.runtime_note() == ""                  # ⇒ 提示里一个字都不加
    assert "runtime budget" not in json.dumps(off._outbound_messages(), ensure_ascii=False)


def test_runtime_line_reaches_the_model_only_when_a_gate_is_on(tmp_path):
    on = _engine(tmp_path, "steps", turn_step_limit=5)
    assert on._budget.enabled is True
    on._start_budget()
    feed = json.dumps(on._outbound_messages(), ensure_ascii=False)
    assert "runtime budget" in feed                        # **进模型那一处看得见**
    assert "step limit 5" in feed

    off = _engine(tmp_path, "nosteps", turn_limits_enabled="false")
    off._start_budget()
    assert "runtime budget" not in json.dumps(off._outbound_messages(), ensure_ascii=False)


# ── (i) 四类退出各有稳定 stop_code ─────────────────────────────────────────────


def test_step_limit_stops_with_stable_code(tmp_path):
    engine = _engine(tmp_path, "steplimit", turn_step_limit=3)
    provider = _ToolLoop()
    events = _run(engine, provider)

    assert _turn_end(events)["stop_code"] == STOP_CODE_STEP
    assert provider.calls == 3                              # **恰好在第 3 步收口**
    exits = [m for m in engine.messages if m.get("role") == "exit"]
    assert exits and exits[-1]["stop_code"] == STOP_CODE_STEP
    assert exits[-1]["runtime"]["n_model_calls"] == 3


def test_wall_time_stops_with_stable_code(tmp_path):
    engine = _engine(tmp_path, "wall", turn_wall_time_limit_seconds=1)
    box = [0.0]
    engine._budget.clock = lambda: box[0]                   # 假表（由 provider 推进）
    provider = _SlowToolLoop(box, 10.0)
    events = _run(engine, provider)

    data = _turn_end(events)
    assert data["stop_code"] == STOP_CODE_WALL
    assert data["limit_seconds"] == 1
    assert provider.calls == 1                              # 一次调用后就到点


def test_format_error_limit_stops_with_stable_code(tmp_path):
    engine = _engine(tmp_path, "format", max_consecutive_format_errors=3)
    provider = _ToolLoop(mangled=True)
    events = _run(engine, provider)

    data = _turn_end(events)
    assert data["stop_code"] == STOP_CODE_FORMAT
    assert data["consecutive"] == 3
    assert provider.calls == 3


def test_cost_limit_stops_with_stable_code(tmp_path, monkeypatch):
    pricing = tmp_path / "prices.json"
    pricing.write_text(json.dumps({"prices": {"*": {"input": 1_000.0, "output": 1_000.0}}}),
                       encoding="utf-8")
    monkeypatch.setenv("KDNWORK_USAGE_PRICING_FILE", str(pricing))
    engine = _engine(tmp_path, "cost", turn_cost_limit_usd=0.000001)
    usage = type("U", (), {"input": 1_000, "output": 1_000, "cache_read": 0, "cache_write": 0})()
    engine._start_budget()                                  # 先开账（价目表这时才被取到）
    engine._budget.note_model_call(usage)                   # 一次调用就把那一丁点额度花掉
    assert engine._budget.exceeded(steps=1)[0] == STOP_CODE_COST
    events = _run(engine, _ToolLoop())
    assert _turn_end(events)["stop_code"] == STOP_CODE_COST


# ── (iii) 运行读数回给模型 ──────────────────────────────────────────────────────


def test_model_sees_the_runtime_readings_mid_turn(tmp_path):
    engine = _engine(tmp_path, "readings", turn_step_limit=5, turn_wall_time_limit_seconds=600)
    provider = _ToolLoop()
    _run(engine, provider)

    assert provider.seen_contexts, "至少一次请求里应带 <system-context>"
    last = provider.seen_contexts[-1]
    assert "model calls" in last and "elapsed" in last
    assert "cost" in last


# ── (ii) 每步落盘可回放 ────────────────────────────────────────────────────────


def test_step_trace_is_written_and_replayable(tmp_path):
    engine = _engine(tmp_path, "trace", turn_step_limit=3, step_trace="true")
    _run(engine, _ToolLoop())

    path = engine._step_trace.path
    assert path is not None and path.is_file()
    rows = engine._step_trace.replay(path)
    kinds = [r["kind"] for r in rows]
    assert kinds[0] == "turn_start" and kinds[-1] == "exit"
    steps = [r for r in rows if r["kind"] == "step"]
    assert [r["step"] for r in steps] == [1, 2, 3]          # **每一步一行**
    assert all(r["tool_calls"] == ["list_files"] for r in steps)
    # 轨迹是**自含的**：退出那一行带 code 与运行读数。
    assert rows[-1]["stop_code"] == STOP_CODE_STEP
    assert "n_model_calls" in rows[-1]["runtime"]


def test_exit_record_never_reaches_the_provider(tmp_path):
    engine = _engine(tmp_path, "hidden", turn_step_limit=2)
    _run(engine, _ToolLoop())

    assert any(m.get("role") == "exit" for m in engine.messages)   # 记录里有
    feed = engine._outbound_messages()
    assert not any(m.get("role") == "exit" for m in feed)          # **provider 那份里没有**
    assert "stop_code" not in json.dumps(feed, ensure_ascii=False)


# ── (iv)(v) 两条负向 ───────────────────────────────────────────────────────────


def test_negative_a_without_the_cost_gate_it_burns_to_the_existing_cap(tmp_path, monkeypatch):
    """**闸关着 ⇒ 不会被它停**：同一个永远转圈的 provider，
    开闸（步数 3）时第 3 步就收口；**关闸**时一直烧到既有那层（K）为止。"""
    # **第 930 件起补一句**：这条烧用的形状是"每次都发同一个 `list_files`" ⇒ 新加的
    # "跨工具重复签名"那条（阈值 6）会在 K＝7 之前先停它。这里把那条挂成不生效，
    # 才量得到本条要证的"四条资源闸关掉后由 K 兜住"。
    from coworker import engine as engine_module

    monkeypatch.setattr(engine_module, "REPEATED_CALL_LIMIT", 10 ** 9)

    gated = _engine(tmp_path, "gated", turn_step_limit=3)
    gated_provider = _ToolLoop()
    gated_events = _run(gated, gated_provider)
    assert (gated_events and _turn_end(gated_events)["stop_code"] == STOP_CODE_STEP)
    assert gated_provider.calls == 3                           # **闸在起作用**

    ungated = _engine(tmp_path, "ungated")                     # **四条闸全关**
    ungated.attempt_round_limit = 7
    ungated_provider = _ToolLoop()
    ungated_events = _run(ungated, ungated_provider)
    data = _turn_end(ungated_events)
    assert data["status"] == "attempt_rounds_exceeded"         # **既有那层**才收得住
    assert data.get("stop_code") is None                       # 不是四条闸
    assert ungated_provider.calls == 7                         # **真的烧到既有上限**


def test_negative_b_wall_clock_trips_cleanly_not_half_dead(tmp_path):
    """墙钟到点 ⇒ **按 stop_code 收口**：有 TURN_END、有 exit 记录、有轨迹行，**不吞错、不半死**。"""

    from coworker.events import EventType

    engine = _engine(tmp_path, "wallb", turn_wall_time_limit_seconds=1, step_trace="true")
    box = [0.0]
    engine._budget.clock = lambda: box[0]
    events = _run(engine, _SlowToolLoop(box, 9.0))

    ends = [e for e in events if e.type is EventType.TURN_END]
    assert len(ends) == 1                                     # **恰好一条收口**（没有半死）
    assert (ends[0].data or {})["stop_code"] == STOP_CODE_WALL
    errors = [e for e in events if e.type is EventType.ERROR]
    assert errors and errors[-1].data.get("reason") == STOP_CODE_WALL
    rows = engine._step_trace.replay(engine._step_trace.path)
    assert rows[-1]["stop_code"] == STOP_CODE_WALL

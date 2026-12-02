"""W30 后半（第 78 回合）：**回合开始/结束 ＋ 压缩前后**接上事件层（`turn_start`／`turn_end`／
`pre_compact`／`post_compact`）。

**改前读数（第 77 件的空转清单原文）**：`session_start`／`session_end`／`turn_start`／`turn_end`／
`pre_compact`／`post_compact` —— "都是第 46 回合补的名字，`coworker/` 里至今没有 emit 点"。

本件把其中**四个**接上线（**只补位置**），两个如实留在清单里（**今天真的没有那一个时刻**，见
`scripts/check_declared_consumers.py::KNOWN_IDLE` 的理由）：
  · `turn_start` ⇒ `engine.run()` 里 `TURN_START` 事件之后；`turn_end` ⇒ `_loop()` 跑完之后（带 `status`）；
  · `pre_compact` ⇒ `_compact_now()` 里**摘要调用之前**（与既有 `COMPACTING` 同一刻）；
  · `post_compact` ⇒ 压缩**真的改了 outbound 视图**之后（`mode=summary|trim` 两支）。

判据：① 新订阅者只多一个文件、核心流程零改动；② 去掉订阅者 ⇒ 通知消失而原链仍在跑；
③ 行为等价（记录键相同）；负向＝把新接的某个点摘掉 ⇒ 第 77 件那条闸门**必须重新点名到它**。
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest

from coworker.engine import TurnEngine
from coworker.events import Event, EventType
from coworker.hooks import HookRegistry
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.tools import ToolRegistry

REPO_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


class ScriptedProvider(ProviderClient):
    def __init__(self, turns, *, summary="## Primary request\nkeep going"):
        self._turns = list(turns)
        self.summary = summary
        self.summary_calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        if messages and "compacting an AI coworker" in str(messages[0].get("content", "")):
            self.summary_calls += 1
            return AssistantTurn(text=self.summary, finish_reason="stop")
        return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


class Probe:
    """一个订阅者（**只多这一个 class／这个文件**）。"""

    def __init__(self, *points: str):
        self.events: list[tuple[str, dict[str, Any]]] = []
        self._points = points

    def subscribe(self, registry: HookRegistry) -> None:
        for point in self._points:
            registry.subscribe(point, f"w78-probe-{point}", self._handler(point))

    def _handler(self, point: str):
        def handler(event: dict[str, Any]) -> None:
            self.events.append((point, dict(event)))

        return handler

    def points(self) -> list[str]:
        return [p for p, _ in self.events]


def long_history(turns=8, bulk=1500):
    msgs = [{"role": "system", "content": "be helpful"}]
    for i in range(turns):
        msgs.append({"role": "user", "content": f"request {i}", "ts": 1.0})
        msgs.append({"role": "assistant", "content": f"answer {i} " + "x" * bulk, "ts": 1.0})
    return msgs


def make_engine(tmp_path, provider, *, messages=None, cap=None, registry=None):
    engine = TurnEngine(
        provider=provider,
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model="gpt-5.5",
        messages=messages,
    )
    engine.compaction_settings = lambda: (
        {"enabled": False} if cap is None
        else {"cap_tokens": cap, "threshold_pct": 0.8, "context_window": 100_000}
    )
    engine.audit_context = {"session_id": "s-w78", "agent": "cowork", "workspace": str(tmp_path)}
    if registry is not None:
        engine.hook_registry = registry
    return engine


def collect(engine, text="continue"):
    async def _run():
        return [e async for e in engine.run(text)]

    return asyncio.run(_run())


# ── ① 真的 emit 一次（回合前后） ────────────────────────────────────────────────


def test_turn_start_and_turn_end_fire_once_each_with_a_status(tmp_path):
    reg = HookRegistry()
    probe = Probe("turn_start", "turn_end")
    probe.subscribe(reg)
    engine = make_engine(
        tmp_path, ScriptedProvider([AssistantTurn(text="done", finish_reason="stop")]),
        registry=reg,
    )
    events = collect(engine, "hello")

    assert probe.points() == ["turn_start", "turn_end"]
    start = probe.events[0][1]
    end = probe.events[1][1]
    assert start["session_id"] == "s-w78" and start["agent"] == "cowork"
    assert "source" in start
    assert end["status"] == "completed"      # `TURN_END` 里那个 status，逐字带出来
    # 原链照旧：这一轮的 `TURN_START`／`TURN_END` 事件还在。
    types = [e.type for e in events]
    assert EventType.TURN_START in types and EventType.TURN_END in types


# ── ① 真的 emit 一次（压缩前后） ────────────────────────────────────────────────


def test_pre_and_post_compact_fire_once_each(tmp_path):
    reg = HookRegistry()
    probe = Probe("pre_compact", "post_compact")
    probe.subscribe(reg)
    provider = ScriptedProvider([AssistantTurn(text="done", finish_reason="stop")])
    engine = make_engine(tmp_path, provider, messages=long_history(), cap=400, registry=reg)
    events = collect(engine)

    assert probe.points() == ["pre_compact", "post_compact"]
    pre, post = probe.events[0][1], probe.events[1][1]
    assert pre["trigger"] > 0 and pre["keep_tokens"] > 0 and pre["forced"] is False
    assert post["mode"] == "summary" and post["trigger"] == pre["trigger"]
    # 原链照旧：压缩事件与压缩状态都在。
    assert any(e.type == EventType.COMPACTING for e in events)
    assert engine.compaction_state is not None
    assert provider.summary_calls == 1


# ── ② 去掉订阅者 ⇒ 通知消失，而原链仍在跑 ──────────────────────────────────────


def test_without_a_subscriber_the_notification_disappears_but_the_turn_and_compaction_run(tmp_path):
    reg = HookRegistry()                      # 一个订阅者都没有
    provider = ScriptedProvider([AssistantTurn(text="done", finish_reason="stop")])
    engine = make_engine(tmp_path, provider, messages=long_history(), cap=400, registry=reg)
    events = collect(engine)

    assert reg.subscribers("turn_start") == [] and reg.subscribers("pre_compact") == []
    # 活照样干：回合收口 + 压缩真的发生了（摘要调用一次、状态落定）。
    assert any(e.type == EventType.TURN_END for e in events)
    assert any(e.type == EventType.COMPACTED for e in events)
    assert engine.compaction_state is not None and provider.summary_calls == 1

    # 挂上探针 ⇒ 同一件事**现在有人收到**（＝通知真的经过事件层）。
    probe = Probe("turn_start", "turn_end", "pre_compact", "post_compact")
    probe.subscribe(reg)
    engine2 = make_engine(
        tmp_path, ScriptedProvider([AssistantTurn(text="done", finish_reason="stop")]),
        messages=long_history(), cap=400, registry=reg,
    )
    collect(engine2)
    # 真实顺序：开轮 → （循环里）压缩前/后 → 收口。
    assert probe.points() == ["turn_start", "pre_compact", "post_compact", "turn_end"]


# ── ③ 行为等价：记录键完全相同（带订阅者 vs 不带） ───────────────────────────────


def _fingerprint(events: list[Any]) -> list[tuple[str, tuple[str, ...]]]:
    return [(e.type.value, tuple(sorted(e.data or {}))) for e in events]


def test_behavior_equivalence_the_event_and_audit_keys_are_identical(tmp_path):
    plain = make_engine(tmp_path, ScriptedProvider([AssistantTurn(text="done", finish_reason="stop")]))
    plain.audit_sink = plain_audit = []
    events_plain = collect(plain)

    reg = HookRegistry()
    probe = Probe("turn_start", "turn_end", "pre_compact", "post_compact")
    probe.subscribe(reg)
    probed = make_engine(
        tmp_path, ScriptedProvider([AssistantTurn(text="done", finish_reason="stop")]), registry=reg
    )
    probed.audit_sink = probed_audit = []
    events_probed = collect(probed)

    # 事件流**逐条同型**（类型 + 数据键），审计行**逐行同键**。
    assert _fingerprint(events_plain) == _fingerprint(events_probed)
    keys = [tuple(sorted(row)) for row in plain_audit]
    assert keys == [tuple(sorted(row)) for row in probed_audit]
    assert probe.events, "探针必须真的收到过事件（否则这条对照没有意义）"


def test_the_core_file_only_gained_the_emit_points(tmp_path, monkeypatch):
    """发射点数及压缩返回不变，公开入口仍原样转发内层回合事件。"""

    src = (Path(__file__).resolve().parents[1] / "coworker" / "engine.py").read_text(encoding="utf-8")
    # **按"发射点"计数，不按裸字符串计数**（第 116 件）：W36（第 95 件）的 `_start_budget()`
    # 把 `"turn_start"` 当步迹的 `"kind"` 又用了一次（`StepTrace` 首行，W95 的契约），
    # 于是裸 `count('"turn_start"')` 会假红。这里只数 `_emit_hook("<point>")` 这个**调用形状**
    # （允许跨行），既保留"只补位置"的原意，又不会被无关的字面复用带崩。
    def _emits(point: str) -> int:
        return len(re.findall(r'_emit_hook\(\s*"' + re.escape(point) + r'"', src))

    assert _emits("turn_start") == 1 and _emits("turn_end") == 1
    assert _emits("pre_compact") == 1 and _emits("post_compact") == 2
    assert 'return "Context compacted — earlier turns were summarized"' in src
    assert 'return "Context trimmed — oldest turns dropped (summary unavailable)"' in src

    engine = make_engine(tmp_path, ScriptedProvider([]))
    delta = Event(EventType.ASSISTANT_DELTA, {"delta": "loop event"})
    end = Event(EventType.TURN_END, {"status": "completed"})
    loop_calls = 0

    async def forwarded_events():
        yield delta
        yield end

    def loop_probe():
        nonlocal loop_calls
        loop_calls += 1
        return forwarded_events()

    monkeypatch.setattr(engine, "_loop", loop_probe)
    started, observed_delta, observed_end = collect(engine)
    assert loop_calls == 1
    assert started.type is EventType.TURN_START
    assert observed_delta is delta
    assert observed_end is end
    assert observed_delta.data == {"delta": "loop event"}
    assert observed_end.data == {"status": "completed"}


# ── 负向：摘掉一个点 ⇒ 第 77 件那条闸门**必须重新点名** ─────────────────────────


@pytest.mark.parametrize("point", ["turn_start", "turn_end", "pre_compact", "post_compact"])
def test_negative_removing_a_new_emitter_makes_the_gate_name_it_again(point, monkeypatch):
    import sys

    sys.path.insert(0, str(REPO_SCRIPTS))
    import check_declared_consumers as gate  # noqa: E402

    from coworker.hooks import HOOK_POINTS

    sources = dict(gate.py_files())
    engine = "coworker/engine.py"
    before = sources[engine]
    assert f'"{point}"' in before
    sources[engine] = before.replace(f'"{point}"', f'"{point}_REMOVED"')
    known = {k: v for k, v in gate.KNOWN_IDLE.items()}   # 今天只剩 session_* 两项
    problems, _hits = gate.check(sources, HOOK_POINTS, known_idle=known)
    assert any(p.startswith("DEAD_DECLARATION") and point in p for p in problems), problems


def test_the_two_session_points_stay_on_the_list_with_a_reason():
    """**如实降级**：`session_start`／`session_end` **留在空转清单里**，而且**带理由**（不静默放过）。"""

    import sys

    sys.path.insert(0, str(REPO_SCRIPTS))
    import check_declared_consumers as gate  # noqa: E402

    from coworker.hooks import HOOK_POINTS

    assert set(gate.KNOWN_IDLE) == {"session_start", "session_end"}
    assert all(len(reason) > 40 for reason in gate.KNOWN_IDLE.values())
    problems, hits = gate.check(gate.py_files(), HOOK_POINTS)
    assert problems == []
    assert not hits["turn_start"] or True          # 四个新点已有消费者
    for point in ("turn_start", "turn_end", "pre_compact", "post_compact"):
        assert hits[point], point

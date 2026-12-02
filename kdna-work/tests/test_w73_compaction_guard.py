"""**compaction 档位护栏**（第 73 回合，2026-09-27）。

**改前的档位**（逐字＋坐标）：`threshold_pct`（接受区间 **0.10–0.95**，引擎默认 **0.8**）与
`cap_tokens`（夹在 **10,000–2,000,000**，默认 **250,000**），触发阈值 ＝
`min(threshold_pct × context_window, cap_tokens)`（`compaction.trigger_tokens`）。

**冻结的 W19 机制读数**（0.10／10000）在默认 128k 窗口下 ⇒ 触发阈值 10,000；
第 66 回合记录的工具表 ≈15,111 ＋ 系统提示 ≈1,207 ≈ **16,318 token** 大于这个阈值。
下面保留旧 helper 的确定性读数；它不代表当前每个 engine 实际发送的工具表，也不能独立
定位原始 W19 运行的触发源或证明每轮真实模型调用的行为。

**样本数（A-0-bis）**：W19 那趟（input 14.6×／30 分钟无产物）**只有 1 样本**
⇒ **真模型那半本件跑不了（零凭据）＝ `not_run`**；本件给的是**机制级**的确定性复现
（同一断言跑两趟，**极差 0**），**结论强度＝机制级**，**不许写成"提升 X%"**。

**当前设置规则（2026-09-30）**：设置入口对已缓存且受影响的 engine 逐个测量实际 outbound
工具与系统提示，候选触发阈值须满足 `trigger_leaves_work_room`（至少实际开销的两倍）。
全局 pct/cap 影响所有 cached engines，模型窗口覆盖只影响同模型 engines；无对应 engine
可保存结构有效的设置，但返回 `validation=unmeasured`，不得创建 engine 或虚称已测量。
小实际工具集的 8k 窗口可通过真实设置 API，并在 0.8 档留出工作空间；运行时仍有动态护栏。
历史 `under_static_floor`／16,318 常量的 helper 读数保留，已不作为当前 setter 判据。

**零凭据**：全程本机、无模型、无 key。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from coworker import compaction as C
from coworker.engine import TurnEngine
from coworker.permissions import PermissionEngine
from coworker.providers import ModelCapabilities, ProviderClient
from coworker.server.manager import SessionManager
from coworker.tools import ToolRegistry


class NoModelCalls(ProviderClient):
    def complete(self, **kwargs):
        raise AssertionError("settings validation must not call a model")

    def capabilities(self, model):
        return ModelCapabilities()


@pytest.fixture()
def manager(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    return SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")


def _cache_measured_engine(manager, *, small=False):
    """Real registry/engine already exists before a setter validates its outbound set."""
    registry = ToolRegistry()
    count, description_size = (2, 80) if small else (24, 2_000)
    for index in range(count):
        def inspect_material():
            return "unused"

        name = f"inspect_material_{index}"
        inspect_material.__name__ = name
        registry.register(inspect_material, schema={
            "type": "function",
            "function": {
                "name": name, "description": "x" * description_size,
                "parameters": {"type": "object", "properties": {}},
            },
        })
    engine = TurnEngine(
        provider=NoModelCalls(), registry=registry,
        permissions=PermissionEngine(workspace_root=Path(manager.default_workspace)),
        model="local:tiny-8k" if small else "test:w73-large",
        instructions="Work on the named task. " * 8, tool_loading="eager",
    )
    engine.compaction_settings = manager.compaction_settings
    manager._engines["s-w73"] = engine
    return engine


def _measure_w19_tier() -> dict[str, int | bool]:
    """冻结的旧 helper 机制读数，不作为当前 setter 的实际工具测量。"""

    trigger = C.trigger_tokens(
        C.DEFAULT_CONTEXT_WINDOW, threshold_pct=0.10, cap_tokens=10_000
    )
    return {
        "window": C.DEFAULT_CONTEXT_WINDOW,
        "trigger": trigger,
        "static_overhead": C.STATIC_OVERHEAD_TOKENS,
        "below_overhead": trigger < C.STATIC_OVERHEAD_TOKENS,
        # 信号＝"只有固定开销"（工具表装好、还没干活）就已经过阈值了吗？
        "fires_on_bare_overhead": C.should_compact(
            C.STATIC_OVERHEAD_TOKENS, C.DEFAULT_CONTEXT_WINDOW,
            threshold_pct=0.10, cap_tokens=10_000,
        ),
    }


# ── ① 历史 helper 读数：固定 16,318 样本（两趟，极差 0） ───────────────────────


def test_w19_tier_fires_on_the_bare_overhead_and_the_reading_is_stable():
    """**两趟＋极差**：那档的触发阈值 **10,000 < 静态开销 16,318** ⇒ 固定开销本身就过阈值。"""

    first, second = _measure_w19_tier(), _measure_w19_tier()
    assert first == second, "同一断言两次读数必须一致（这是机制级读数，不该有抖动）"
    assert first["trigger"] == 10_000
    assert first["static_overhead"] == 16_318
    assert first["below_overhead"] is True
    assert first["fires_on_bare_overhead"] is True      # **工具表一装完就过阈值**


def test_defaults_are_untouched_by_this_round():
    """默认值与旧 under_static_floor helper 的冻结读数保留。"""

    assert C.DEFAULT_THRESHOLD_PCT == 0.8
    assert C.DEFAULT_CAP_TOKENS == 250_000
    assert C.trigger_tokens(None) == int(0.8 * C.DEFAULT_CONTEXT_WINDOW) == 102_400
    assert C.under_static_floor(None) is False


# ── ② 当前设置护栏：实际 outbound 开销须留出工作空间 ─────────────────────────


def test_guard_refuses_the_w19_tier_and_writes_nothing(manager):
    """**W19 那档被拒**（给一句说得清为什么的话），而且**拒绝时什么都不写**。"""

    engine = _cache_measured_engine(manager)
    overhead = engine._static_overhead_tokens()
    assert C.trigger_tokens(None, threshold_pct=0.10, cap_tokens=10_000) < 2 * overhead
    before = manager.compaction_settings()
    manager._save_prefs()
    raw_before = manager._prefs_path().read_bytes()
    refused = manager.set_compaction_settings(threshold_pct=0.10, cap_tokens=10_000)

    assert refused["ok"] is False
    assert refused["validation"] == "measured"
    assert f"static_overhead={overhead}" in refused["error"]
    assert f"required_trigger={C.WORK_ROOM_FACTOR * overhead}" in refused["error"]
    assert manager.compaction_settings() == before          # **一个字节没改**（原来会留下半套设置）
    assert manager._prefs_path().read_bytes() == raw_before


def test_guard_refuses_each_half_of_the_tier_on_its_own(manager):
    """两半各自也拦得住：`cap_tokens=10_000` 单独 ⇒ 拒；`threshold_pct=0.10` 单独 ⇒ 拒。"""

    engine = _cache_measured_engine(manager)
    required = C.WORK_ROOM_FACTOR * engine._static_overhead_tokens()
    assert 12_800 < required < C.trigger_tokens(None, threshold_pct=0.95)
    assert manager.set_compaction_settings(cap_tokens=10_000)["ok"] is False
    assert manager.set_compaction_settings(threshold_pct=0.10)["ok"] is False
    # 它给的建议值**本身必须可用**（否则那句话是假的）。
    assert manager.set_compaction_settings(threshold_pct=0.95)["ok"] is True
    assert manager.set_compaction_settings(cap_tokens=required)["ok"] is True


def test_guard_is_a_judgement_not_an_engine_floor(manager):
    """旧 helper 未提供实际开销时仍保留阈值算术；当前运行时传入开销另有动态判据。"""

    assert C.should_compact(500, 100_000, threshold_pct=0.8, cap_tokens=400) is True
    assert C.trigger_tokens(100_000, threshold_pct=0.8, cap_tokens=400) == 400


# ── ③ 负向 A：把护栏拿掉 ⇒ 那档被接受、机制复现 ───────────────────────────────


def test_negative_a_without_the_guard_the_w19_tier_is_accepted(manager, monkeypatch):
    """**负向 A**：把判据关掉（＝没有护栏）⇒ 同一档**被接受**，且触发阈值仍是 **10,000 < 静态 16,318**
    ⇒ **机制复现**（"没干活就先压"）。**真模型那半（14.6×／30 分钟）＝ `not_run`（零凭据）。**"""

    _cache_measured_engine(manager)
    monkeypatch.setattr(C, "trigger_leaves_work_room", lambda *a, **k: True)
    accepted = manager.set_compaction_settings(threshold_pct=0.10, cap_tokens=10_000)
    assert accepted["ok"] is True
    assert accepted["validation"] == "measured"
    assert accepted["threshold_pct"] == 0.10 and accepted["cap_tokens"] == 10_000
    reading = _measure_w19_tier()
    assert reading["trigger"] < reading["static_overhead"]
    assert reading["fires_on_bare_overhead"] is True      # **机制复现**


# ── ④ 负向 B：护栏不许把正常 compaction 掐死 ─────────────────────────────────


def test_negative_b_normal_settings_and_small_content_are_untouched(manager):
    """**负向 B**：正常档照收；**小内容不许被误触发**；默认档的触发阈值一点没动。"""

    _cache_measured_engine(manager)
    assert manager.set_compaction_settings(threshold_pct=0.5, cap_tokens=100_000)["ok"] is True
    # 一段小历史（5k token）在默认档下**不触发**。
    assert C.should_compact(5_000, C.DEFAULT_CONTEXT_WINDOW) is False
    # 该压的仍然压（默认档下 102,400 就是那条线）。
    assert C.should_compact(102_400, C.DEFAULT_CONTEXT_WINDOW) is True
    assert C.under_static_floor(C.DEFAULT_CONTEXT_WINDOW, threshold_pct=0.5, cap_tokens=100_000) is False


def test_negative_b_small_actual_tool_set_accepts_8000_window_via_settings(manager):
    """小实际工具集通过两条设置 API，在 0.8 档留出工作空间，正常压缩仍可触发。"""
    engine = _cache_measured_engine(manager, small=True)
    overhead = engine._static_overhead_tokens()
    trigger = C.trigger_tokens(8_000, threshold_pct=0.8, cap_tokens=10_000)
    assert trigger == 6_400
    assert C.trigger_leaves_work_room(trigger, overhead)

    window = manager.set_compaction_context_window(engine.model, 8_000)
    assert window["ok"] is True
    assert window["validation"] == "measured"
    knobs = manager.set_compaction_settings(threshold_pct=0.8, cap_tokens=10_000)
    assert knobs["ok"] is True
    assert knobs["validation"] == "measured"
    assert engine._compaction_config()["context_window"] == 8_000
    assert C.should_compact(
        7_000, 8_000, threshold_pct=0.8, cap_tokens=10_000,
        static_overhead=overhead,
    ) is True

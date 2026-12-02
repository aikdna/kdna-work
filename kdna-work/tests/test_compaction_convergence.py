"""**压缩收敛判据**（930 线 · outbound_history_930，2026-09-30）。

**要钉住的那件事**：出站请求 ＝ **固定开销**（工具表 ＋ 系统提示——压缩一个字都动不了）
＋ **历史正文**（压缩唯一能动的那部分）。**触发阈值若连固定开销都装不下，压缩定义性不收敛**：
压完固定开销还在，请求仍然 ≥ 阈值 ⇒ 下一轮再压 ⇒ 每轮压一次、每轮掉不出去。

930 D 组（产品自己的压缩窗接口把窗压到 4000）就是这个形状：24 次主调用配 25 次压缩调用、
出站常年 3–8 条（2–3 条是压缩块自己）、材料正文一次都不在出站里 ⇒ 模型说"文件夹里只有三份
材料"、反复重写脚本、不交成品。本文件同时给"改前"的机器复现（零模型、脚本化 provider）与
"改后"的读数。

**八条**：① 判据本身；② **不递参＝逐字接线前的行为**；③ 倍率＝第 73 回合那条规则换成**本会话
实测**的固定开销；④ **正向控制**：小窗模型＋小工具面照压（护栏不许掐死小窗那条路）；
⑤ **正向控制**：微小 cap 的既有档位照压（OPE-27 夹具没被动）；⑥ 端到端：窗 4000 **改前逐轮
压缩／改后不压**（材料正文重新留在出站里）；⑦ 端到端：窗 20000 压缩一次后收敛；
⑧ **负向**：把判据掐掉 ⇒ 逐轮压缩复现（证明是这个判据，不是别的东西）。⑨ **窗口覆盖入口**
（`manager.set_compaction_context_window`）拒收"触发线落在固定开销以内"的窗，且拒收时**什么都不写**。

⚠️ `engine.py` 的接线**已经落地**（930 指挥授权本线落地，见提交记录）：所以"改前"那半**不能**
再靠"不接线"构造（接线后 `hook=False` 也不压），本文件用 `_disable_judgement()`——
**显式关掉"引擎把本会话固定开销递给判据"这一格**，逐字等于接线前那条调用形状。

后继预算检查另成保护：4000窗判据配对实验两腿显式关闭summary输入预算与main出站预算，旧规则腿另关判据，
仍保留原行为断言；这不是运行冻结旧源码或实际模型。正向超大历史用独立128k摘要窗口，
主窗口仍20k，不把不合法的摘要请求交给忽略窗口的脚本provider。

**零凭据**：全程本机、无模型、无 key、无网络。
"""

from __future__ import annotations

import asyncio

import pytest

from coworker import compaction as C
from coworker.engine import TurnEngine
from coworker.permissions import PermissionEngine
from coworker.providers import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)
from coworker.providers.base import TokenUsage
from coworker.tools import ToolRegistry

#: 930 工装实测的固定开销形状：10 件工具 ＋ 9,150 字系统提示 ≈ **3,016 token**
#: （见 `docs/evidence/outbound-history-930/readings/d4000-before.json`）。
SESSION_OVERHEAD = 3_016
#: 三份材料各带一个**只在正文里出现**的标记——"材料还在不在出站里"就认这三条。
MATERIALS = {
    "a.csv": "日期,姓名,部门,金额,类别,备注\n2026-07-03,林岚,内容组,320.00,交通,机场快线\n" + "x" * 400,
    "b.md": "# 2026Q3 报销口径\n1. 「设备」与「培训」属于资本/发展支出，不计入日常合计。\n" + "y" * 400,
    "c.md": "# 团队说明\n上季度有一笔未结的历史挂账，不在本季度明细里。\n" + "z" * 400,
}
MATERIAL_MARKERS = {
    "a.csv": "机场快线",
    "b.md": "资本/发展支出",
    "c.md": "历史挂账",
}
MATERIAL_ORDER = ("a.csv", "b.md", "c.md")


def read_material(name: str = "a.csv") -> str:
    """读完一份材料并返回全文。"""

    return MATERIALS.get(name, "(no such material)")


def list_files(path: str = "材料") -> str:
    """列出目录里的文件。"""

    return "、".join(MATERIAL_ORDER)


#: 另外 8 件占位工具：把工具表的估算抬到真实 cowork 档的量级（930 工装实测 tools=10）。
for _index in range(8):
    def _stub(index: int = _index, query: str = "") -> str:  # noqa: D401
        """占位工具（只为工具表体积）。"""

        return f"stub {index}"

    _stub.__name__ = f"stub_tool_{_index}"
    globals()[_stub.__name__] = _stub


def _visible_materials(engine: TurnEngine) -> int:
    """出站里还剩几份材料的**正文**（路径/文件名不算）。"""

    import json

    blob = json.dumps(engine._outbound_messages(), ensure_ascii=False, default=str)
    return sum(1 for marker in MATERIAL_MARKERS.values() if marker in blob)


# ── 脚本化 provider：按"provider 如实计 prompt"的口径回报 usage ───────────────


class ScriptedProvider(ProviderClient):
    """主回合：先读材料／列目录若干轮，再收尾；摘要调用另计一路。"""

    def __init__(self, *, overhead: int = SESSION_OVERHEAD, iterations: int = 4) -> None:
        self.overhead = overhead
        self.iterations = iterations
        self.main_calls = 0
        self.compaction_calls = 0
        self.engine: TurnEngine | None = None
        self.outbound: list[int] = []
        self.materials_visible: list[int] = []

    def capabilities(self, model: str) -> ModelCapabilities:
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings) -> AssistantTurn:
        if messages and "compacting an AI coworker" in str(messages[0].get("content", "")):
            self.compaction_calls += 1
            return AssistantTurn(text="## Primary request and intent\n整理报销汇总", finish_reason="stop")
        prompt = self.overhead + C.estimate_tokens([dict(m) for m in messages])
        index = self.main_calls
        self.main_calls += 1
        if self.engine is not None:
            self.outbound.append(len(self.engine._outbound_messages()))
            self.materials_visible.append(_visible_materials(self.engine))
        usage = TokenUsage(input=prompt, output=40)
        if index >= self.iterations:
            return AssistantTurn(text="汇总说明写好了。", finish_reason="stop", usage=usage)
        if index == 0:
            call = ToolCall(id=f"c{index}", name="list_files", arguments={"path": "材料"})
        else:
            name = MATERIAL_ORDER[(index - 1) % len(MATERIAL_ORDER)]
            call = ToolCall(id=f"c{index}", name="read_material", arguments={"name": name})
        return AssistantTurn(tool_calls=[call], finish_reason="tool_calls", usage=usage)


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register_all([read_material, list_files])
    registry.register_all([
        globals()[f"stub_tool_{index}"] for index in range(8)
    ])
    return registry


def _disable_judgement(engine: TurnEngine) -> None:
    """**显式关掉判据**（本文件里"改前"那半的构造）：让引擎不再把本会话固定开销递给
    `compaction.should_compact` ⇒ **逐字等于接线前那条调用形状**（`static_overhead=None` 时
    `should_compact` 就是老口径 `signal >= trigger`）。

    `engine.py` 的接线已经落地（`_static_overhead_tokens()` + `_compaction_due` 里那一行），
    所以"改前"**不能**再靠"不接线"来构造——那样在接线后的树上拿不到逐轮压缩的读数
    （`hook=False` 也照样不压）。判据本身照旧在 `coworker/compaction.py`，这里只关**递参**这一格。
    """

    engine._static_overhead_tokens = lambda: None  # type: ignore[method-assign]


def _long_history(turns: int = 30, bulk: int = 2_000) -> list[dict]:
    """在先会话：系统提示按 930 工装实测的 9,150 字给；正文用**assistant 文本**堆
    （不用 tool 结果——`strip_consumed_tool_results` 会把上一轮的工具结果清掉，
    拿它堆量会测不到压缩那一层；也不用一堆 user 消息——那会把压缩块的
    "用户消息原文"清单撑大，同样掩掉要测的东西）。"""

    messages = [{"role": "system", "content": "You are the user's named Super Assistant. " + "x" * 9_100}]
    messages.append({"role": "user", "content": "上一轮的工作请求"})
    for i in range(turns):
        messages.append({"role": "assistant", "content": f"上一轮的分析 {i} " + "x" * bulk})
    return messages


def _journey(tmp_path, *, window, iterations=4, seed_turns=0, judgement: bool = True,
             budgets: bool = True, summary_window=None):
    provider = ScriptedProvider(iterations=iterations)
    engine = TurnEngine(
        provider=provider,
        registry=_registry(),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model="deepseek:deepseek-flash",
        messages=_long_history(turns=seed_turns) if seed_turns else None,
    )
    engine.compaction_settings = lambda: {
        "threshold_pct": 0.8, "cap_tokens": 250_000, "context_window": window,
    }
    if summary_window is not None:
        config = engine.compaction_settings()
        engine.compaction_settings = lambda: {
            **config, "model": "summary-stub",
            "context_window_overrides": {"summary-stub": summary_window},
        }
    # provider "如实计 prompt"：固定开销 ＝ 本会话自己的工具表 ＋ 系统提示——**判据用的同一份读数**
    # （`engine._static_overhead_tokens()`）。先取真值，再（可选）关判据。
    overhead = engine._static_overhead_tokens()
    if not judgement:
        _disable_judgement(engine)
    provider.engine = engine
    provider.overhead = overhead

    async def go():
        return [event async for event in engine.run("把 材料 文件夹整理成一份汇总说明")]

    with pytest.MonkeyPatch.context() as controls:
        if not budgets:
            # Explicit synthetic counterfactual: disable both request budget gates.
            # It does not execute the frozen historical engine or represent production.
            controls.setattr(engine, "_check_outbound_context", lambda *a, **k: {})
            actual_summary = C._summarize_span
            def unknown_summary_window(*args, **kwargs):
                return actual_summary(*args, **{**kwargs, "context_window": None})
            controls.setattr(C, "_summarize_span", unknown_summary_window)
        events = asyncio.run(go())
    return engine, provider, events


# ── ① 判据 ─────────────────────────────────────────────────────────────────


def test_judgement_refuses_a_trigger_that_cannot_hold_its_own_overhead():
    """窗 4000 ⇒ 触发 3200 < 2 × 3016 ⇒ 判据说不收敛（D 组那一档）。"""

    trigger = C.trigger_tokens(4_000, threshold_pct=0.8, cap_tokens=250_000)
    assert trigger == 3_200
    assert C.trigger_leaves_work_room(trigger, SESSION_OVERHEAD) is False
    # 判据接上之后：真 usage 6,000（＝静态 3,016 ＋ 历史 ≈3k）也不再逐轮压。
    assert C.should_compact(6_000, 4_000, threshold_pct=0.8,
                            cap_tokens=250_000, static_overhead=SESSION_OVERHEAD) is False


def test_judgement_is_a_ratio_not_a_new_magic_number():
    """倍率沿用第 73 回合的 `MIN_TRIGGER_TOKENS = 2 × STATIC_OVERHEAD_TOKENS`（同一规则、
    换成**本会话实测**的那份固定开销）；边界**卡在** 2×（不是"差不多"）。"""

    assert C.WORK_ROOM_FACTOR == 2
    assert C.MIN_TRIGGER_TOKENS == 2 * C.STATIC_OVERHEAD_TOKENS
    assert C.trigger_leaves_work_room(2 * SESSION_OVERHEAD, SESSION_OVERHEAD) is True
    assert C.trigger_leaves_work_room(2 * SESSION_OVERHEAD - 1, SESSION_OVERHEAD) is False


# ── ② 不递参 ⇒ 逐字接线前的行为（判据不是偷偷改行为） ─────────────────────


def test_without_the_wiring_the_old_rule_is_byte_identical():
    """`static_overhead` 不给（＝今天的全部调用点）：还是 `signal >= trigger` 一说为准。"""

    assert C.should_compact(6_000, 4_000) is True
    assert C.should_compact(3_199, 4_000) is False
    assert C.should_compact(3_200, 4_000) is True


# ── ④⑤ 正向控制：小窗模型、微小 cap 的既有档位都不许被掐死 ─────────────────


def test_small_window_models_with_a_small_tool_surface_still_compact():
    """8k 小窗 ＋ 小工具面（1,200）：触发 6,400 ≥ 2,400 ⇒ 照压（第 73 回合的负向 B 仍然成立）。"""

    assert C.should_compact(7_000, 8_000, threshold_pct=0.8,
                            cap_tokens=250_000, static_overhead=1_200) is True
    assert C.trigger_leaves_work_room(C.trigger_tokens(8_000), 1_200) is True


def test_tiny_cap_tiers_still_fire_when_the_overhead_is_small():
    """`cap_tokens=400` 那类夹具（OPE-27 既有档）在固定开销很小（无工具、一行系统提示）时照压。"""

    assert C.should_compact(500, 100_000, threshold_pct=0.8,
                            cap_tokens=400, static_overhead=10) is True
    # 但 cap 比固定开销还小（W19 那档的同类形状）时，判据同样说不收敛。
    assert C.should_compact(5_000, 100_000, threshold_pct=0.8,
                            cap_tokens=400, static_overhead=16_318) is False


# ── ⑥⑦ 端到端：窗 4000 逐轮压缩 vs 窗 20000 压一次就收敛 ──────────────────


def test_window_4000_stops_thrashing_once_the_judgement_is_wired(tmp_path):
    """**改前必红／改后必绿**：同一趟脚本化旅程、同一个窗 4000。

    改前（**显式关掉判据递参及两个请求预算检查**，为合成反控）：**每一轮**都触发压缩
    （`compaction_calls ≈ main_calls`），出站条数被压住不动，而且**同时最多只看得到 1 份材料**
    （刚读的那一份；上一轮读的已经被压掉）——这就是 J2 D 组的形状（模型说"文件夹里只有三份材料"
    就是"看不到自己刚读过的东西"）。
    改后仍显式关闭两个预算gate，仅隔离已接线判据：一次都不压，出站**随历史增长**，三份材料正文同时留在出站里。两腿均为合成反事实，不证明4k物理预算可发。
    """

    engine, provider, _ = _journey(tmp_path / "before", window=4_000, iterations=4,
                                   seed_turns=26, judgement=False, budgets=False)
    before_calls, before_compactions = provider.main_calls, provider.compaction_calls
    assert before_compactions >= before_calls - 1, "改前应当逐轮压缩"
    # 第 0 次调用还没到压缩检查点（估算信号没过线），从第 1 次起才是被压住的形状。
    assert max(provider.outbound[1:]) - min(provider.outbound[1:]) <= 3, "改前出站条数应当被压住不动"
    assert max(provider.materials_visible[1:]) <= 1, "改前同时最多只看得到 1 份材料"

    engine, provider, _ = _journey(tmp_path / "after", window=4_000, iterations=4,
                                   seed_turns=26, budgets=False)
    # 判据在这条会话上确实是"该关"的（本会话实测的固定开销 > 触发线的一半）。
    assert engine._static_overhead_tokens() >= C.trigger_tokens(4_000) // C.WORK_ROOM_FACTOR
    assert provider.compaction_calls == 0, "改后不该再逐轮压缩"
    assert provider.outbound == sorted(provider.outbound) and provider.outbound[-1] > provider.outbound[0]
    assert provider.materials_visible[-1] == len(MATERIAL_ORDER), "改后三份材料应当都在出站里"
    assert engine.compaction_state is None



def test_real_window_4000_refuses_oversized_uncompressed_history(tmp_path):
    """真实预算开启：判据抑制反复压缩后，超窗原历史仍不能发送。"""
    from coworker.events import EventType

    engine, provider, events = _journey(tmp_path, window=4_000, iterations=4,
                                        seed_turns=26, budgets=True)
    assert engine._static_overhead_tokens() >= C.trigger_tokens(4_000) // C.WORK_ROOM_FACTOR
    assert provider.main_calls == 0 and provider.compaction_calls == 0
    assert provider.outbound == [] and provider.materials_visible == []
    assert engine.compaction_state is None
    assert any(e.type == EventType.ERROR and e.data.get("reason") == "outbound_context_limit"
               for e in events)
    assert any(e.type == EventType.TURN_END and e.data.get("status") == "outbound_context_limit"
               for e in events)


def test_window_20000_compaction_is_untouched_and_converges(tmp_path):
    """**正向控制**：窗 20000（触发 16,000 ≥ 2 × 3,016）判据放行 —— 到线压**一次**，
    之后出站随历史增长、不再压；真的超预算时仍按既有规则裁剪。"""

    # Raw summary input plus BASE output needs its own verified summary window.
    # Actual main remains 20k with both request budget gates enabled.
    engine, provider, _ = _journey(tmp_path, window=20_000, iterations=4, seed_turns=26,
                                   summary_window=128_000)
    assert provider.compaction_calls == 1
    assert engine.compaction_state is not None
    assert provider.outbound[-1] > provider.outbound[1]


def test_a_genuine_over_budget_history_still_compacts_with_the_judgement_wired(tmp_path):
    """**正向控制**：窗 20000＋20 万 token 的在先历史（远超触发线）照压，且只压需要的量。"""

    engine, provider, _ = _journey(tmp_path, window=20_000, iterations=2, seed_turns=60,
                                   summary_window=128_000)
    assert provider.compaction_calls == 1
    state = engine.compaction_state
    assert state is not None and state.boundary_index > 0
    # 压完之后第一次调用的出站估算必须掉到触发线以内（收敛，不再逐轮压）。
    assert C.estimate_tokens(engine._outbound_messages()) < C.trigger_tokens(20_000)


# ── ⑧ 负向：把判据掐掉 ⇒ 逐轮压缩复现 ─────────────────────────────────────


def test_negative_a_without_the_judgement_the_thrash_comes_back(tmp_path, monkeypatch):
    """**负向 A**：接线照旧，只把判据 `trigger_leaves_work_room` 掐成 True ⇒ 窗 4000 立刻退回
    并显式关闭两个请求预算检查；逐轮压缩、材料掉出出站只用于机制隔离反控。"""

    engine, provider, _ = _journey(tmp_path / "wired", window=4_000, iterations=4,
                                   seed_turns=26, budgets=False)
    assert provider.compaction_calls == 0

    monkeypatch.setattr(C, "trigger_leaves_work_room", lambda *a, **k: True)
    engine, provider, _ = _journey(tmp_path / "unjudged", window=4_000, iterations=4,
                                   seed_turns=26, budgets=False)
    assert provider.compaction_calls >= provider.main_calls - 1
    assert max(provider.materials_visible) <= 1


def test_negative_b_the_default_window_is_never_touched(tmp_path):
    """**负向 B**：默认档（窗 None ⇒ 128k，触发 102,400）判据一概放行，行为一个字不动。"""

    assert C.trigger_leaves_work_room(C.trigger_tokens(None), SESSION_OVERHEAD) is True
    engine, provider, _ = _journey(tmp_path, window=None, iterations=4, seed_turns=4)
    assert provider.compaction_calls == 0
    assert provider.materials_visible[-1] == len(MATERIAL_ORDER)


# ── ⑨ 窗口覆盖入口：同一判据，拒收"触发线落在固定开销以内"的窗 ───────────────


def _manager(tmp_path):
    from coworker.server.manager import SessionManager

    return SessionManager(workspace=tmp_path / "ws", data_dir=tmp_path / "state")


def _manager_with_measured_engine(tmp_path):
    manager = _manager(tmp_path)
    engine = TurnEngine(
        provider=ScriptedProvider(), registry=_registry(),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model="deepseek:deepseek-flash", messages=_long_history(turns=0),
    )
    engine.compaction_settings = manager.compaction_settings
    manager._engines["s-settings"] = engine
    return manager, engine


def test_window_override_refuses_a_window_whose_trigger_has_no_work_room(tmp_path):
    """Reject 4000 against an existing engine's actual tool set, without mutation.

    An unrelated model has no measured engine; 8192 is allowed for a measured
    small tool set. These outcomes must not be governed by a global 16318 guess.
    """

    manager, engine = _manager_with_measured_engine(tmp_path)
    before = manager.compaction_settings()["context_window_overrides"]
    overhead = engine._static_overhead_tokens()
    assert C.trigger_tokens(4_000) < C.WORK_ROOM_FACTOR * overhead
    assert C.trigger_tokens(8_192) >= C.WORK_ROOM_FACTOR * overhead
    manager._save_prefs()
    before_bytes = manager._prefs_path().read_bytes()

    refused = manager.set_compaction_context_window("deepseek:deepseek-flash", 4_000)
    assert refused["ok"] is False
    assert refused["validation"] == "measured"
    assert f"static_overhead={overhead}" in refused["error"]
    assert f"required_trigger={C.WORK_ROOM_FACTOR * overhead}" in refused["error"]
    assert manager.compaction_settings()["context_window_overrides"] == before  # 没写
    assert manager._prefs_path().read_bytes() == before_bytes

    # Another model's engine is not measured by this override.
    tiny = manager.set_compaction_context_window("ollama:qwen3.5:4b", 8_192)
    assert tiny["ok"] is True and tiny["validation"] == "unmeasured"
    # A larger measured window remains valid and persists.
    sane = manager.set_compaction_context_window("deepseek:deepseek-flash", 65_536)
    assert sane["ok"] is True
    assert sane["context_window_overrides"]["deepseek:deepseek-flash"] == 65_536
    # 清空照旧。
    assert manager.set_compaction_context_window("deepseek:deepseek-flash", None)["ok"] is True
    # The same small table can use 8192, but its unsatisfiable 4000 remains refused.
    assert manager.set_compaction_context_window("deepseek:deepseek-flash", 8_192)["ok"] is True
    after_safe = manager._prefs_path().read_bytes()
    assert manager.set_compaction_context_window("deepseek:deepseek-flash", 4_000)["ok"] is False
    assert manager._prefs_path().read_bytes() == after_safe


def test_negative_c_without_the_guard_the_unsatisfiable_window_is_accepted(tmp_path, monkeypatch):
    """**改前红**：把判据掐成"永远有工作余量" ⇒ 同一条 `tokens: 4000` 覆盖**被接受**、
    台账落盘（＝改前形状）。⇒ 拒收它的就是这条判据本身。"""

    monkeypatch.setattr(C, "trigger_leaves_work_room", lambda *a, **k: True)
    manager, _ = _manager_with_measured_engine(tmp_path)
    accepted = manager.set_compaction_context_window("deepseek:deepseek-flash", 4_000)
    assert accepted["ok"] is True
    assert accepted["validation"] == "measured"
    assert accepted["context_window_overrides"]["deepseek:deepseek-flash"] == 4_000

def test_fallback_compaction_signal_counts_the_actual_tool_schema(tmp_path):
    engine = TurnEngine(
        provider=ScriptedProvider(), registry=_registry(),
        permissions=PermissionEngine(workspace_root=tmp_path),
        model="deepseek:deepseek-flash", messages=_long_history(turns=26),
    )
    engine.compaction_settings = lambda: {
        "threshold_pct": 0.8, "cap_tokens": 250_000, "context_window": 20_000,
    }
    threshold = C.trigger_tokens(20_000)
    messages = C.estimate_tokens(engine._outbound_messages())
    tools = C.estimate_tokens(engine._outbound_tools())
    assert messages < threshold <= messages + tools
    assert engine._last_context_tokens is None
    assert engine._compaction_due() is True
    assert engine._last_context_tokens_source == "estimate"
    assert engine.compaction_state is None and engine.provider.main_calls == 0

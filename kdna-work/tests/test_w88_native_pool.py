"""**W32 · 把 native 工具接进池**（第 88 回合，2026-09-28）。

**依据（第 87 件读数）**：我们 94 件里 **`mcp__` 前缀 0 件／native 94 件** ⇒ opencode 那套
"只按需装 MCP 来源、native 无条件常驻"的做法**覆盖不到我们任何一件**。
⇒ **择乙**（自写适配层，把 native 注册表喂给同一套目录／搜索／执行）——第 86 件已经落 (a)(b)(c)，
**本件补上那条缺的接线**：

  ① `search_tools` 在第 86 件**被写进发给模型的表**，但**授权与执行两条路都只看 `registry`**
     ⇒ 模型一调就是 `unknown tool`（**"声明了但没接线"**，与第 75／76／77 件同一形状）；
  ② 装载寿命的口径（第 86 件写"本轮"，实测是"本会话、单调、不逐轮清空"——**这是按缓存契约刻意的**）。

**Owner 硬约束**：**94 件工具一件不删**（搜索是**装载机制**、不是一件能力 ⇒ **它不进池**，
`registry.schemas()` 保持 94）；**默认档 `eager` 逐字不变**。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.providers.base import StreamChunk
from coworker.server.manager import SessionManager
from coworker.tools.tool_directory import RESIDENT_TOOLS

COLD_TOOL = "spawn_subagent"  # 基准 16 份产物里 0 次调用（第 80／85 件读数）


class _ScriptedProvider(ProviderClient):
    """不跑模型：一轮就是一条 `stop`（只为驱动 `engine.run` 的回合边界）。"""

    def complete(self, *, model, messages, tools=None, **settings):
        return AssistantTurn(text="", finish_reason="stop")

    def stream(self, *, model, messages, tools=None, **settings):
        yield StreamChunk(turn=self.complete(model=model, messages=messages, tools=tools))

    def capabilities(self, model):
        return ModelCapabilities()


def _engine(tmp_path: Path, *, tool_loading: str = "eager"):
    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")
    engine = manager.get_engine("s-w88", agent="cowork", workspace=str(tmp_path))
    engine.tool_loading = tool_loading
    return engine


def _names(schemas) -> list[str]:
    return [str(s.get("function", {}).get("name") or "") for s in (schemas or [])]


def _call(name: str, arguments: dict, call_id: str = "c1"):
    from coworker.providers import ToolCall

    return ToolCall(id=call_id, name=name, arguments=arguments)


# ── 默认档逐字不变 ＋ 能力池一件不删（Owner 硬约束 (c)）─────────────────────────────


def test_eager_is_unchanged_and_the_capability_pool_is_still_94(tmp_path):
    engine = _engine(tmp_path)
    assert engine.tool_loading == "eager"
    assert engine.outbound_tools() == (engine.registry.schemas() or None)
    # **第 110 件起 W33 默认开** ⇒ 能力池 94 原生 ＋ 取回那件 ＝ 95（**一件没删**）。
    assert len(engine.registry.schemas()) == 97      # 94 原生 ＋ 取回那件 ＋ find_symbol ＋ office_document
    assert engine._extra_tool_spec("search_tools") is None   # **本档没有额外件** ⇒ 表里也不会多出它
    assert "search_tools" not in _names(engine.outbound_tools())


# ── ① 那条接线：`search_tools` 在 `codemode` 档**真的能执行** ─────────────────────────


def test_search_tools_is_executable_not_just_advertised(tmp_path):
    """第 86 件把 `search_tools` 写进了表，但**执行路只看 `registry`** ⇒ 模型一调就 `unknown tool`。"""

    engine = _engine(tmp_path, tool_loading="codemode")
    assert "search_tools" in _names(engine.outbound_tools())          # 表里有（第 86 件）
    assert engine.registry.get("search_tools") is None                # 池里**没有**（刻意的）
    assert engine._spec_for("search_tools") is not None               # 但**本档可解析**（本件那条接线）

    result = engine._execute_tool_call(_call("search_tools", {"query": COLD_TOOL}))

    assert result["ok"] is True
    assert result["count"] >= 1
    assert result["tools"][0]["name"] == COLD_TOOL
    assert set(result["tools"][0]) >= {"name", "namespace", "description", "schema"}


def test_search_tool_metadata_is_low_risk_and_never_needs_approval(tmp_path):
    """授权路要拿 metadata（风险级／是否要批）——没有它就会被当成"未知工具"或被误判成高风险。"""

    engine = _engine(tmp_path, tool_loading="codemode")
    spec = engine._spec_for("search_tools")

    assert getattr(spec.metadata, "risk_level", "") == "low"
    assert getattr(spec.metadata, "requires_approval", True) is False


# ── 硬约束 (b)：冷门工具"取得到"（机器可达那一半）＋ 拿到了就能调 ──────────────────────


def test_cold_tool_is_reachable_and_then_executable(tmp_path):
    engine = _engine(tmp_path, tool_loading="codemode")
    assert COLD_TOOL not in _names(engine.outbound_tools())            # 初始表里没有

    engine._execute_tool_call(_call("search_tools", {"query": COLD_TOOL}))

    assert COLD_TOOL in _names(engine.outbound_tools())                # **下一次请求带上它的完整签名**
    assert engine.registry.get(COLD_TOOL) is not None                  # 它在池里 ⇒ 名字一给就能调
    assert len(engine.registry.schemas()) == 97                        # **一件没删**（94 ＋ 取回那件 ＋ find_symbol ＋ office_document）


# ── ② 装载寿命：**本会话、单调，不逐轮清空**（第 88 件改正的口径）────────────────────


@pytest.mark.asyncio
async def test_loads_survive_a_turn_boundary(tmp_path):
    """工具表在 provider 那边属**前缀** ⇒ 逐轮清空会让每个回合边界变成一次全量 cache write。

    所以这条寿命是**刻意的**（第 86 件那句"本轮"是口径写错）；这里把它钉住，免得将来被"顺手"改成逐轮清空。
    """

    engine = _engine(tmp_path, tool_loading="codemode")
    engine.provider = _ScriptedProvider()
    engine._execute_tool_call(_call("search_tools", {"query": COLD_TOOL}))
    assert COLD_TOOL in engine._turn_tool_loads

    async for _event in engine.run("hello"):
        pass

    assert COLD_TOOL in engine._turn_tool_loads                        # **跨过回合边界仍在**
    assert COLD_TOOL in _names(engine.outbound_tools())


# ── 负向（必给）：把池／搜索关掉 ⇒ 冷门工具**没有任何入口**，而且调用**必须失败** ────────


def test_negative_search_off_makes_the_cold_tool_unreachable_and_uncallable(tmp_path, monkeypatch):
    engine = _engine(tmp_path, tool_loading="codemode")
    import coworker.tools.tool_directory as td

    monkeypatch.setattr(td, "directory_tools", lambda registry, loaded, **kw: ([], []))

    names = _names(engine.outbound_tools())

    assert "search_tools" not in names                     # 搜索没了
    assert COLD_TOOL not in names                          # 冷门工具也没有任何入口
    # Host spill keeps its required reader; disabling search still blocks
    # discovery and invocation of the unrelated cold tool below.
    assert set(names) == set(RESIDENT_TOOLS) | set(engine._directory_chosen) | {"read_tool_output"}
    with pytest.raises(KeyError):                          # 搜不了 ⇒ **也调不到**（不是静默成功）
        engine._execute_tool_call(_call("search_tools", {"query": COLD_TOOL}))


def test_negative_search_is_gated_to_codemode(tmp_path):
    """`eager` 档不许因为本件而多出 `search_tools`：未知工具照旧报错。

    **同批迁移（第 181 件）**：默认翻成 `codemode` 之后，这一条改成**显式 `eager`**（`_engine(...)`）；
    **断言一字未动**。
    """

    engine = _engine(tmp_path, tool_loading="eager")
    with pytest.raises(KeyError):
        engine._execute_tool_call(_call("search_tools", {"query": COLD_TOOL}))

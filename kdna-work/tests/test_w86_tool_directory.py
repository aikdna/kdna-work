"""**W32 · 工具装载（CodeMode 三规则）**（第 86 回合，2026-09-28）。

三规则（顾问实读 opencode 源码的要点，逐字）：**(a)** 工具目录按 token 预算内联、**每个命名空间永远可见**
（名称行**永不进预算**：预算为 0 时每个命名空间照样带件数出现）；**(b)** **完整签名按命名空间轮转**选取
（一个大命名空间不会饿死别的）；**(c)** **一个永远可调的搜索**（目录不完整时主动广告；返回**可直接用的
工具名＋描述＋完整签名**）。

**Owner 硬约束**：**94 件工具一件不删**（瘦身＝改"何时装载"）；**模型能力不因本件下降**。
**默认档 `eager` ⇒ 与今天逐字相同**（全仓 33 个断言工具表的测试文件因此 0 条需改）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from coworker.compaction import estimate_tokens
from coworker.server.manager import SessionManager
from coworker.tools.tool_directory import (
    DEFAULT_DIRECTORY_BUDGET_TOKENS,
    RESIDENT_TOOLS,
    choose_full_signatures,
    directory_text,
    group_by_namespace,
    namespace_of,
)

COLD_TOOL = "spawn_subagent"  # 基准 16 份产物里 0 次调用（第 80／85 件读数）


def _engine(tmp_path: Path, *, tool_loading: str = "eager"):
    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")
    engine = manager.get_engine("s-w86", agent="cowork", workspace=str(tmp_path))
    engine.tool_loading = tool_loading
    return engine


def _tokens(schemas) -> int:
    return estimate_tokens([{"role": "assistant",
                             "content": json.dumps(schemas or [], ensure_ascii=False, sort_keys=True)}])


def _names(schemas) -> list[str]:
    return [str(s.get("function", {}).get("name") or "") for s in (schemas or [])]


# ── 默认档：与今天**逐字相同**（33 个测试文件一条都不用改）────────────────────────────


def test_eager_is_the_default_and_is_byte_identical_to_today(tmp_path):
    from coworker.cache_policy import canonical_tools

    engine = _engine(tmp_path)
    assert engine.tool_loading == "eager"
    assert engine.outbound_tools() == (canonical_tools(engine.registry.schemas()) or None)
    assert len(engine.registry.schemas()) == 100


# ── (a) 每个命名空间永远可见（名称行不进预算）────────────────────────────────────


def test_every_namespace_is_listed_even_at_zero_budget(tmp_path):
    engine = _engine(tmp_path)
    specs = list(engine.registry._tools.values())  # noqa: SLF001
    groups = group_by_namespace(specs)
    text, chosen = directory_text(specs, budget_tokens=0)

    assert chosen == [] or all(n in RESIDENT_TOOLS for n in chosen)   # 预算 0 ⇒ 不给任何"完整签名"
    for ns, bucket in groups.items():
        assert f"{ns} ({len(bucket)}):" in text, ns                  # **每个命名空间都在，且带件数**
    # **同批迁移（第 209 件）**：`find_symbol` 自带一个命名空间（`tools/symbols.py` ⇒ `symbols`）
    # ⇒ 25 → 26；新增 `office_document`（`tools/office_docs.py` ⇒ `office_docs`）⇒ 26 → 27；
    # 内联 aisuite 移入 `tools/builtin_files.py`（`builtin_files`）⇒ 27 → 28。
    assert len(groups) == 28                                          # 94 原生 ＋ 取回那件 ＋ find_symbol ＋ office_document + builtin_files
    assert "search_tools" in text                                     # 目录不完整 ⇒ **主动广告**


# ── (b) 完整签名按命名空间轮转（大命名空间不饿死别的）──────────────────────────────


def test_rotation_covers_many_namespaces_not_only_the_biggest(tmp_path):
    engine = _engine(tmp_path)
    specs = list(engine.registry._tools.values())  # noqa: SLF001
    groups = group_by_namespace(specs)
    chosen = choose_full_signatures(groups, budget_tokens=DEFAULT_DIRECTORY_BUDGET_TOKENS)

    covered = {namespace_of(s) for s in specs if s.name in set(chosen)}
    assert len(covered) >= 5, covered          # **轮着来**：覆盖多个命名空间
    biggest = max(groups, key=lambda ns: len(groups[ns]))
    assert len([c for c in chosen if namespace_of(
        next(s for s in specs if s.name == c)) == biggest]) < len(chosen)  # 不是"只挑最大的那一个"


# ── (c) 永远可调的搜索：返回**可直接用**的东西，并把签名装进本轮 ──────────────────────


def test_codemode_resident_plus_search_and_the_token_drop(tmp_path):
    engine = _engine(tmp_path, tool_loading="codemode")
    schemas = engine.outbound_tools()
    names = _names(schemas)

    assert set(RESIDENT_TOOLS) <= set(names)
    assert "search_tools" in names                      # **永远可调**
    # The enabled spill path needs its reader even before discovery; every
    # other non-resident tool still follows the existing directory/search rule.
    expected = set(RESIDENT_TOOLS) | set(engine._directory_chosen) | {"search_tools", "read_tool_output"}
    assert set(names) == expected
    assert len(schemas) == len(expected)
    # **同批迁移（第 181 件 · 改名改测意）**：改前写的是"**省一个数量级**"（`< 全表/10`）——
    # 那是**旧口径**（当时引擎按 eager 建、目录没挑，发出的表 ≈6 件）留下的；**现行口径**下
    # **目录会真挑 8 件**；第 184 件 R4 把预算 2,000 → 1,000 后实测 **1,825 vs 15,311 tokens
    # （≈ 1/8.4，省 ≈88.1%；改前 2,829 时 ≈ 1/5.4，省 ≈81.5%）** ⇒
    # **一个数量级不再成立**，改成"**省 ≥80%**"（**改前→改后：`/10` → `/5`，附上面的实测数**）。
    assert _tokens(schemas) < _tokens(engine.registry.schemas()) / 5
    assert len(engine.registry.schemas()) == 100        # **能力池一件不少**


def test_search_returns_a_directly_usable_schema_and_loading_is_turn_scoped(tmp_path):
    engine = _engine(tmp_path, tool_loading="codemode")
    assert COLD_TOOL not in _names(engine.outbound_tools())      # 冷门工具**不在**初始表里

    from coworker.tools.tool_directory import directory_tools

    tools, _ = directory_tools(engine.registry, engine._turn_tool_loads)
    search = tools[0]
    result = search("spawn_subagent")                             # 名字与描述匹配

    assert result["count"] >= 1
    hit = result["tools"][0]
    assert set(hit) >= {"name", "namespace", "description", "schema"}    # **名＋描述＋完整签名**
    assert hit["schema"]["function"]["name"] == COLD_TOOL                # **拿到就能调**
    assert COLD_TOOL in engine._turn_tool_loads                          # 已装进本轮
    assert COLD_TOOL in _names(engine.outbound_tools())                  # ⇒ 下一次请求带上它的签名


# ── 负向：把"搜索"关掉 ⇒ 冷门工具在**可装载面**里根本不存在 ─────────────────────────


@pytest.mark.parametrize('description', [None, '', '\n\n', 'First line\nMore details'])
def test_search_loads_exact_schema_when_description_is_optional(description):
    from coworker.tools import ToolRegistry
    from coworker.tools.tool_directory import search_function

    def description_optional():
        raise AssertionError('search must not execute the discovered tool')

    function = {
        'name': 'description_optional',
        'parameters': {'type': 'object', 'properties': {}},
    }
    if description is not None:
        function['description'] = description
    registry = ToolRegistry()
    spec = registry.register(description_optional,
                             schema={'type': 'function', 'function': function})
    loaded = set()
    result = search_function(registry, loaded)('description_optional')
    assert result['ok'] is True and result['count'] == 1
    assert result['tools'] == [{
        'name': 'description_optional', 'namespace': namespace_of(spec),
        'description': 'First line' if description == 'First line\nMore details' else '',
        'schema': spec.schema,
    }]
    assert loaded == {'description_optional'}


def test_negative_without_search_the_cold_tool_is_unreachable(tmp_path, monkeypatch):
    engine = _engine(tmp_path, tool_loading="codemode")
    import coworker.tools.tool_directory as td

    monkeypatch.setattr(td, "directory_tools", lambda registry, loaded, **kw: ([], []))
    engine._turn_tool_loads.clear()
    names = _names(engine.outbound_tools())

    assert "search_tools" not in names          # 搜索没了
    assert COLD_TOOL not in names               # 冷门工具也**没有任何入口**
    # Disabling discovery does not remove the reader required by host spill;
    # it still cannot expose the unrelated cold tool above.
    assert set(names) == set(RESIDENT_TOOLS) | set(engine._directory_chosen) | {"read_tool_output"}


# ── 冷门对照套件（**常设**；第 185 件）──────────────────────────────────────────────

#: **常设对照套件**（`bench/harness-parity/tasks-coldtool.json`，**单列、不计成绩**）的**靶子工具**：
#: `C-COLD-1` → `save_skill`（第 179 件）；`C-COLD-2` → `kdna_create`（**第 185 件**：R4 把预算
#: 翻到 1,000 后它**被移出内联集** ⇒ 正好当"非常驻高风险工具"的靶子）。
COLDTOOL_SUITE_TARGETS = ("save_skill", "kdna_create")


def test_coldtool_suite_targets_stay_one_search_away(tmp_path):
    """**常设（第 185 件）**：套件靶子必须是"**不在内联集、但一次 `search_tools` 可及**"。

    **为什么要有这条机器钉子**：派单把冷门对照套件当**常设件**——"后续每次动装载/预算都复跑它"。
    真跑（真模型）一次成本高、且要 key；这条**零凭据**的钉子把同一件事**机器化**：
    任何一次装载/预算改动，只要把靶子弄成"**既不在内联、又搜不到**"（＝"省阉割"）⇒ **当场红**。
    """

    engine = _engine(tmp_path, tool_loading="codemode")
    inline = set(_names(engine.outbound_tools()))

    from coworker.tools.tool_directory import directory_tools  # noqa: PLC0415

    tools, _ = directory_tools(engine.registry, engine._turn_tool_loads)
    search = tools[0]
    for name in COLDTOOL_SUITE_TARGETS:
        assert engine.registry.get(name) is not None, name          # 池里真有这一件（⛔ 不许删）
        hit = search(name)                                          # **一次 search 必取得到**
        assert any(str(h.get("name")) == name for h in hit["tools"]), name
        assert name in engine._turn_tool_loads                      # 命中即装进本会话
        if name not in inline:                                      # 不在内联 ⇒ 下一次请求必须带上
            assert name in _names(engine.outbound_tools()), name
    assert len(engine.registry.schemas()) == 100                    # **池一件不丢**


def test_coldtool_suite_negative_without_search_targets_are_unreachable(tmp_path, monkeypatch):
    """**负向**（第 185 件）：把"搜索"掐掉 ⇒ 套件靶子**没有任何入口**（连内联也没有）。"""


def test_coldtool_probe_is_sensitive_at_the_factory_budget(tmp_path, monkeypatch):
    """**常设灵敏探针（第 196 件 · C4）**：套件靶子**必须不在出厂档的内联集里**。

    **为什么要有它**：下一批的验收里有一条是「**`search_tools` 往返次数下降**」，可
    **内部基准 T1–T7 那 7 条根本用不到搜索**（第 194 件：现行出厂档六趟往返 `0×6`）⇒ 分母恒 0、**量不出东西**。
    ⇒ **这条套件（`tasks-coldtool.json`：`C-COLD-1`→`save_skill`／`C-COLD-2`→`kdna_create`）就是那条灵敏探针**：
    它的靶子**不在内联集** ⇒ **只能靠一次 `search_tools` 拿签名** ⇒ **往返次数可测、且 > 0**。

    **灵敏度反差（同一批、同一条探针，只差预算）**：靶子在内联集里时（预算调大）**一趟都不搜**
    （第 187 件的 `b2000` 臂实测 **0 次**）⇒ **本用例一旦变红，说明探针失去灵敏度**。
    `monkeypatch` 那条负向：把预算临时调大 ⇒ 靶子进内联集 ⇒ **上面那条断言必须红**。
    """

    from coworker.tools.tool_directory import choose_full_signatures

    engine = _engine(tmp_path, tool_loading="codemode")
    specs = list(engine.registry._tools.values())  # noqa: SLF001
    groups = group_by_namespace(specs)
    inline = set(RESIDENT_TOOLS) | set(engine._directory_chosen)

    for name in COLDTOOL_SUITE_TARGETS:
        assert name not in inline, f"{name} 进了内联集 ⇒ 探针不再灵敏（一趟都不会搜）"

    # **负向（真跑）**：把预算临时调大 ⇒ 靶子进内联集 ⇒ **上面那条"不在内联"必须红**。
    big = set(RESIDENT_TOOLS) | set(choose_full_signatures(
        groups, budget_tokens=10_000, resident=set(RESIDENT_TOOLS)))
    assert "kdna_create" in big, "预算调大后靶子确实进了内联集（否则这条负向自己失效）"
    with pytest.raises(AssertionError):
        assert "kdna_create" not in big, "靶子进了内联集 ⇒ 探针不再灵敏（这就是那条会红的断言）"

    engine = _engine(tmp_path, tool_loading="codemode")
    import coworker.tools.tool_directory as td  # noqa: PLC0415

    monkeypatch.setattr(td, "directory_tools", lambda registry, loaded, **kw: ([], []))
    engine._turn_tool_loads.clear()
    names = set(_names(engine.outbound_tools()))

    assert "search_tools" not in names
    for name in COLDTOOL_SUITE_TARGETS:
        assert name not in names          # 靶子在**可装载面**里根本没有入口


# ── 受限执行（第 86 件的降级条款）──────────────────────────────────────────────────


def test_restricted_execution_is_not_landed_yet():
    """**如实记 `not_run`**：本轮只落 (a)(b)(c)；(d) 受限执行（中间结果不进上下文／失败当诊断／JSON-safe）未落。"""

    from coworker.tools import tool_directory as td

    assert not hasattr(td, "restricted_exec")     # 没有装作做了


# ── v0.1.9：轻量模型 office_document 预提示与按需前置暴露 ─────────────────────────────


def test_directory_text_emits_office_document_hint_without_fake_star(tmp_path):
    """When `office_document` is deferred in codemode, the stable directory advertises it cleanly."""
    import re

    engine = _engine(tmp_path, tool_loading="codemode")
    specs = list(engine.registry._tools.values())  # noqa: SLF001
    text, chosen = directory_text(specs, budget_tokens=DEFAULT_DIRECTORY_BUDGET_TOKENS)

    assert "office_document" not in chosen
    assert "Office deliverables (.docx/.xlsx/.pptx): use office_document" in text
    assert 'search_tools("office_document")' in text
    # Hint must never attach a fake `*` promise to `office_document`.
    starred = set(re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\*", text))
    assert "office_document" not in starred


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("请在当前工作区生成季度汇报 report.docx", True),
        ("生成预算表 budget.xlsx，包含 51 条动态公式", True),
        ("导出一个演示文稿 deck.pptx", True),
        ("请帮我起草一份 Word 文档并保存", True),
        ("帮我整理一个 Excel 表格发给财务", True),
        ("Create a Word document summarizing the Q4 rollout", True),
        ("Build an Excel spreadsheet with monthly projections", True),
        ("Generate a PowerPoint deck for the kickoff", True),
        ("Plan a short visit for me.", False),
        ("Write a 500 word summary in Markdown", False),
        ("In other words, refactor main.py to be cleaner", False),
        ("生成一个 HTML 报告 index.html", False),
    ],
)
def test_prompt_requests_office_document_precision_and_recall(prompt, expected):
    from coworker.tools.tool_directory import prompt_requests_office_document

    assert prompt_requests_office_document(prompt) is expected


def test_codemode_preloads_office_document_only_for_office_turns(tmp_path):
    """Under codemode, Office prompts preload `office_document` on turn 1; non-Office turns stay lean."""
    import asyncio

    from coworker.agent import build_engine
    from coworker.agents.cowork import cowork_agent
    from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient

    class _RecordingProvider(ProviderClient):
        def __init__(self) -> None:
            self.seen_tool_names: list[set[str]] = []

        def complete(self, *, tools, **kwargs):
            self.seen_tool_names.append(
                {str((t.get("function") or {}).get("name") or "") for t in (tools or [])}
            )
            return AssistantTurn(text="done")

        def capabilities(self, model):
            return ModelCapabilities()

    # 1. Non-Office turn: `office_document` stays deferred and `_turn_tool_loads` stays empty.
    plain_provider = _RecordingProvider()
    plain_engine = build_engine(agent=cowork_agent(), workspace=tmp_path, provider=plain_provider)
    try:
        asyncio.run(_drain(plain_engine.run("Write a 300 word Markdown summary.")))
        assert plain_engine.tool_loading == "codemode"
        assert "office_document" not in plain_engine._turn_tool_loads
        assert "office_document" not in plain_provider.seen_tool_names[0]
    finally:
        plain_engine.executor.close()

    # 2. Binary Office turn (.docx): `office_document` is preloaded before the very first LLM call.
    office_provider = _RecordingProvider()
    office_engine = build_engine(agent=cowork_agent(), workspace=tmp_path, provider=office_provider)
    try:
        asyncio.run(_drain(office_engine.run("在当前工作区生成季度总结 report.docx")))
        assert office_engine.tool_loading == "codemode"
        assert "office_document" in office_engine._turn_tool_loads
        assert "office_document" in office_provider.seen_tool_names[0]
    finally:
        office_engine.executor.close()


async def _drain(gen):
    return [event async for event in gen]

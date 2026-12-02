"""**第 209 件 · `find_symbol`（按需查符号）**（2026-09-29）。

**为什么是这件工具**（第 206–208 件的读数）：模型**不是"不检索"，是"不用那件 `grep` 工具"**；
而"找得到该改哪"今天基本靠**整读文件**（出厂档约 53% 的步数在定位）。本件补的是**按需查**的工具面
—— **⛔ 不是**把仓库地图**常驻**进 `<system-context>`：

* `find_symbol(name, what='definitions'|'references')` ⇒ `path:line`（定义另带签名）；
* **有界**：一次最多 `MAX_LINES=50` 行，多出来的写 `... and N more`；
* **只 Python**：别的语言**如实报"没解析"**（照 `coworker/repomap.py` 的既有一行口径），⛔ 不猜；
* **判据只判结果**：本文件只测"工具拿到的东西对不对／有没有界／关掉会不会**只少它一件**"，
  ⛔ 不奖励任何动作。

**一键关**＝把 `symbols` 这一格从能力表里去掉 ⇒ 池回到 95、**并且只少这一件**。
"""

from __future__ import annotations

import json
from pathlib import Path

from coworker.server.manager import SessionManager
from coworker.tools.symbols import MAX_LINES, symbols_tools
from coworker.tools.tool_directory import directory_text, directory_tools

SOURCE = (
    "def target(rows, limit=10):\n"
    "    return rows[:limit]\n"
)


def _engine(workspace: Path, name: str, *, agent: str = "cowork"):
    workspace.mkdir(parents=True, exist_ok=True)
    manager = SessionManager(workspace=workspace, data_dir=workspace.parent / f".state-{name}")
    return manager.get_engine(name, agent=agent, workspace=str(workspace))


def _write(workspace: Path, rel: str, text: str) -> Path:
    path = workspace / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _fixture(workspace: Path) -> None:
    _write(workspace, "pkg/__init__.py", "")
    _write(workspace, "pkg/real.py", SOURCE)                       # 真定义
    _write(workspace, "pkg/caller.py",
           "from pkg.real import target\n\n\ndef use(rows):\n    return target(rows)\n")
    _write(workspace, "pkg/doconly.py",
           '"""Mentions target() in prose only."""\n\n# target is defined elsewhere\n\n\ndef nope():\n    return 1\n')
    _write(workspace, "pkg/template.py",
           'TEMPLATE = "def target(rows):\\n    return rows\\n"\n\n\ndef render():\n    return TEMPLATE\n')


# ── 接线 ＋ 可发现性 ──────────────────────────────────────────────────────


def test_the_tool_is_wired_on_both_surfaces_and_discoverable(tmp_path):
    work = tmp_path / "ws"
    _fixture(work)
    for agent in ("code", "cowork"):
        engine = _engine(tmp_path / f"ws-{agent}", f"w209-wired-{agent}", agent=agent)
        assert "find_symbol" in engine.registry.names()

    engine = _engine(tmp_path / "ws-search", "w209-search")
    specs = list(engine.registry._tools.values())  # noqa: SLF001
    text, _chosen = directory_text(specs, budget_tokens=0)
    assert "symbols (" in text                     # 自己的命名空间那一行在目录里

    tools, _ = directory_tools(engine.registry, engine._turn_tool_loads)
    result = tools[0]("find_symbol")               # 按名字搜得到，且**拿到就能调**
    hit = [t for t in result["tools"] if t["name"] == "find_symbol"]
    assert hit, result
    assert hit[0]["schema"]["function"]["name"] == "find_symbol"


# ── 判据是 AST 的，不是字面的 ──────────────────────────────────────────────


def test_definitions_and_references_are_ast_based_not_textual(tmp_path):
    work = tmp_path / "ws"
    _fixture(work)
    call = symbols_tools(str(work))[0]

    defs = call("target")
    assert [row.split("  ")[0] for row in defs["results"]] == ["pkg/real.py:1"]
    assert "def target(rows, limit=10)" in defs["results"][0]        # 定义**带签名**
    assert defs["count"] == 1                                        # 注释/字符串里的不算

    refs = call("target", "references")
    assert [row.split(":")[0] for row in refs["results"]] == ["pkg/caller.py"]
    assert refs["count"] == 1


# ── 有界 ＋ 非 Python 诚实降级 ────────────────────────────────────────────


def test_output_is_bounded_and_says_how_many_more(tmp_path):
    work = tmp_path / "ws"
    for index in range(MAX_LINES + 7):
        _write(work, f"many/m{index:02d}.py", SOURCE)
    result = symbols_tools(str(work))[0]("target")

    assert result["count"] == MAX_LINES + 7
    assert len(result["results"]) == MAX_LINES                      # **不炸上下文**
    assert f"... and 7 more" in result["note"]


def test_non_python_files_are_reported_not_parsed(tmp_path):
    work = tmp_path / "ws"
    _fixture(work)
    _write(work, "web/app.ts", "export function target(rows) { return rows }\n")
    result = symbols_tools(str(work))[0]("target")

    assert result["results"] == ["pkg/real.py:1  def target(rows, limit=10)"]
    assert "not parsed" in result["note"] and "web/app.ts" in result["note"]


# ── 一键关：只少这一件 ───────────────────────────────────────────────────


def test_one_switch_off_removes_exactly_this_tool(tmp_path):
    import coworker.agents.cowork as cw

    on_ws, off_ws = tmp_path / "on", tmp_path / "off"
    _fixture(on_ws)
    _fixture(off_ws)
    on = set(_engine(on_ws, "w209-on").registry.names())

    monkeypatch_list = [c for c in cw.COWORK_CAPABILITIES if c != "symbols"]
    original, cw.COWORK_CAPABILITIES = cw.COWORK_CAPABILITIES, monkeypatch_list
    try:
        off = set(_engine(off_ws, "w209-off").registry.names())
    finally:
        cw.COWORK_CAPABILITIES = original

    assert "find_symbol" in on and "find_symbol" not in off
    assert on - off == {"find_symbol"}          # **只少这一件**，其余逐件不动
    assert (len(on), len(off)) == (97, 96)      # 池 97 ⇄ 96（第 110 件 94→95、第 209 件 95→96、Phase 2 office_document 96→97）


def test_the_schema_is_self_describing(tmp_path):
    work = tmp_path / "ws"
    _fixture(work)
    schema = symbols_tools(str(work))[0].__coworker_schema__
    assert schema["function"]["name"] == "find_symbol"
    params = schema["function"]["parameters"]
    assert set(params["required"]) == {"name"}
    assert params["properties"]["what"]["enum"] == ["definitions", "references"]
    assert json.dumps(schema)  # serialisable as-is (it goes straight into the request)

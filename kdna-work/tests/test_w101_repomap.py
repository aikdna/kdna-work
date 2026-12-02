"""**W38 下半 · 符号级地图 ＋ 诊断块渲染对齐**（第 101 回合，2026-09-28）。

**外部做法**（顾问实看 Aider `repomap`）：tree-sitter tags ＋ `map_tokens=1024` 起、
**预算随"对话里是否带文件"放大**、**每轮打印地图 token 数**。我们这版用**标准库 `ast`**（离线、零依赖）。
**诊断块渲染**照顾问 09:2x 给的逐字格式（`<diagnostics file="…">`／`ERROR [line:col] message`／`... and N more`）。
"""

from __future__ import annotations

from pathlib import Path

from coworker.repomap import (MAP_TOKENS_START, MAP_TOKENS_WITH_FILES_FACTOR, budget_for, build_map,
                              symbols_of)
from coworker.server.manager import SessionManager

SRC = (
    "class Calc:\n"
    "    def add(self, a, b=1) -> int:\n"
    "        return a + b\n"
    "\n"
    "def helper(x, *rest, **kw):\n"
    "    return x\n"
)


def _ws(tmp_path: Path, name: str = "ws", **cfg) -> Path:
    ws = tmp_path / name
    (ws / "pkg").mkdir(parents=True)
    (ws / "pkg" / "u.py").write_text(SRC, encoding="utf-8")
    (ws / ".coworker").mkdir(parents=True, exist_ok=True)
    if cfg:
        (ws / ".coworker" / "config.toml").write_text(
            "\n".join(f"{k} = {v}" for k, v in cfg.items()) + "\n", encoding="utf-8")
    return ws


# ── (i) 符号级：类／函数／签名可复算 ────────────────────────────────────────


def test_symbols_are_symbolic_not_the_body(tmp_path):
    ws = _ws(tmp_path)
    symbols = symbols_of(ws / "pkg" / "u.py")

    assert symbols == ["class Calc", "  def add(self, a, b) -> int", "def helper(x, *rest, **kw)"]
    text, meta = build_map(ws)
    assert "pkg/u.py:" in text
    assert "def helper(x, *rest, **kw)" in text
    assert "return x" not in text              # **只要形状、不要正文**
    assert meta["symbols"] == 3


# ── (iii) 预算：起点 ＋ 放大规则 ＋ 超预算截断 ───────────────────────────────


def test_budget_start_and_amplification():
    assert MAP_TOKENS_START == 1024
    assert budget_for() == 1024                                   # 没带文件 ⇒ 起点
    assert budget_for(files_in_chat=["a.py"]) == 1024 * MAP_TOKENS_WITH_FILES_FACTOR == 4096


def test_over_budget_is_truncated_with_a_machine_readable_note(tmp_path):
    ws = _ws(tmp_path)

    text, meta = build_map(ws, map_tokens=10)

    assert "map truncated:" in text
    assert "budget 10 tokens" in text
    assert meta["budget_tokens"] == 10 and meta["dropped_symbols"] > 0


# ── (ii) 每轮报 token ──────────────────────────────────────────────────────


def test_map_reports_its_own_tokens(tmp_path):
    ws = _ws(tmp_path)
    text, meta = build_map(ws)

    assert f"(map ≈ {meta['map_tokens']} tokens)" in text
    assert meta["map_tokens"] > 0


def test_engine_records_the_map_tokens_each_turn(tmp_path):
    ws = _ws(tmp_path, symbol_map="true")
    manager = SessionManager(workspace=ws, data_dir=tmp_path / "state")
    engine = manager.get_engine("code-map", agent="code", workspace=str(ws))

    feed = str(engine._outbound_messages())

    assert "pkg/u.py:" in feed                     # 地图进了这一轮的上下文
    assert engine.last_repomap_tokens > 0          # **每轮报的 token**
    assert engine.last_repomap_meta["budget_tokens"] == MAP_TOKENS_START


# ── 纯对话回合不带 ＋ 默认关 ────────────────────────────────────────────────


def test_default_off_and_knowledge_turns_never_carry_the_map(tmp_path):
    off = _ws(tmp_path, "off")
    manager = SessionManager(workspace=off, data_dir=tmp_path / "state-off")
    engine = manager.get_engine("code-off", agent="code", workspace=str(off))
    assert "pkg/u.py:" not in str(engine._outbound_messages())      # **默认关**
    assert engine.last_repomap_tokens == 0

    chat = _ws(tmp_path, "chat", symbol_map="true")
    chat_manager = SessionManager(workspace=chat, data_dir=tmp_path / "state-chat")
    chat_engine = chat_manager.get_engine("cowork-map", agent="cowork", workspace=str(chat))
    assert "pkg/u.py:" not in str(chat_engine._outbound_messages())  # **纯对话回合不带**


# ── (iv) 诊断块渲染 ＝ 顾问那套逐字格式 ─────────────────────────────────────


def test_diagnostics_rendering_matches_the_agreed_shape(tmp_path):
    import coworker.tools.diagnostics as diag

    ws = _ws(tmp_path, "diag")
    (ws / "bad.py").write_text("def f(:\n    pass\n", encoding="utf-8")
    report = diag.collect(ws / "bad.py", workspace=ws)
    block = diag.format_block(report)

    assert block.startswith('<diagnostics file="bad.py">')
    assert "ERROR [1:11] SyntaxError: invalid syntax" in block     # **`ERROR [line:col] message`**
    assert block.splitlines()[-2] == "</diagnostics>"
    assert block.rstrip().endswith("tokens)")                      # 我们的补充：每轮报 token


def test_over_cap_line_is_and_n_more(tmp_path, monkeypatch):
    import coworker.tools.diagnostics as diag

    ws = _ws(tmp_path, "cap")
    (ws / "many.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(diag, "_parse", lambda lines, label: [
        {"severity": "error", "file": label, "line": i + 1, "column": 0, "message": f"E{i}"}
        for i in range(25)])

    block = diag.format_block(diag.collect(ws / "many.py", workspace=ws))

    assert "... and 5 more" in block                               # **超量那行**
    assert block.count("ERROR [") == 20                            # **每文件 ≤20**

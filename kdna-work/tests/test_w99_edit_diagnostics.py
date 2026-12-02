"""**W38 第一步 · 编辑后诊断块（最小版）**（第 99 回合，2026-09-28）。

**照抄的语义**（opencode `lsp/diagnostic.ts` 那约 40 行）：**只报 ERROR／每文件 ≤20／单文件作用域／超时即放弃**；
**结果是"一条结果"进上下文**（**不动工具面** ⇒ 工具池仍是 94 件）。**默认关** ⇒ 工具结果逐字照今天。

**四条行为各一条测试**（有错／无错／超时／工具缺失）＋ **封顶** ＋ **单文件作用域** ＋ **token 读数** ＋ **两条负向**。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from coworker.providers import ToolCall
from coworker.server.manager import SessionManager
from coworker.tools import diagnostics as diag

BROKEN = "def f(:\n    pass\n"
GOOD = "x = 1\n"


def _ws(tmp_path: Path, name: str = "ws", **cfg) -> Path:
    ws = tmp_path / name
    (ws / ".coworker").mkdir(parents=True)
    (ws / ".coworker" / "config.toml").write_text(
        "\n".join(f"{k} = {v}" for k, v in cfg.items()) + "\n", encoding="utf-8"
    )
    return ws


def _engine(tmp_path: Path, ws: Path, name: str = "s"):
    manager = SessionManager(workspace=ws, data_dir=tmp_path / f"{name}-state")
    return manager.get_engine(name, agent="cowork", workspace=str(ws))


def _attach(ws: Path, rel: str, *, enabled: bool = True, tool: str = "write_file", **kw):
    return diag.attach_to_result("wrote it", tool, {"path": rel}, workspace=ws, enabled=enabled, **kw)


# ── ① 有错：块出现，且只含 ERROR、带 file:line ─────────────────────────────────


def test_behavior_error_reports_a_block(tmp_path):
    ws = _ws(tmp_path)
    (ws / "bad.py").write_text(BROKEN, encoding="utf-8")

    content, trace = _attach(ws, "bad.py")

    # **第 101 回合起**：渲染照顾问的逐字格式（`<diagnostics file="…">` ＋ `ERROR [line:col] message`）。
    assert '<diagnostics file="bad.py">' in content
    assert "ERROR [1:11] SyntaxError: invalid syntax" in content
    assert content.rstrip().endswith("tokens)")
    assert trace["errors"] == 1
    assert all(e["severity"] == "error" for e in diag.collect(ws / "bad.py", workspace=ws)["errors"])


def test_cap_is_twenty_per_file(tmp_path, monkeypatch):
    """**每文件 ≤20**：拿一个"报 30 条"的假检查器验（py_compile 只会报头一条）。"""

    ws = _ws(tmp_path)
    (ws / "many.py").write_text(GOOD, encoding="utf-8")
    monkeypatch.setattr(diag, "_parse", lambda lines, label: [
        {"severity": "error", "file": label, "line": i + 1, "message": f"E{i}"} for i in range(30)
    ])

    report = diag.collect(ws / "many.py", workspace=ws)
    block = diag.format_block(report)

    assert len(report["errors"]) == diag.MAX_PER_FILE == 20     # **封顶**
    assert report["dropped"] == 10                               # **被丢掉的条数照写**
    assert "... and 10 more" in block          # **超量那行照顾问格式**


# ── ② 无错：不加噪音 ─────────────────────────────────────────────────────────


def test_behavior_no_error_adds_nothing(tmp_path):
    ws = _ws(tmp_path)
    (ws / "ok.py").write_text(GOOD, encoding="utf-8")

    content, trace = _attach(ws, "ok.py")

    assert content == "wrote it"                # **一个字节都没加**（连"无错误"那行也不加）
    assert trace["errors"] == 0 and trace["block_chars"] == 0


# ── ③ 单文件作用域：改 A 不报 B ──────────────────────────────────────────────


def test_single_file_scope(tmp_path):
    ws = _ws(tmp_path)
    (ws / "bad.py").write_text(BROKEN, encoding="utf-8")
    (ws / "other_bad.py").write_text("class X(:\n", encoding="utf-8")

    content, trace = _attach(ws, "bad.py")

    assert trace["file"] == "bad.py"
    assert "other_bad.py" not in content        # **改 A 不报 B 的诊断**
    assert content.count("<diagnostics ") == 1


def test_outside_workspace_is_skipped(tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text(BROKEN, encoding="utf-8")
    ws = _ws(tmp_path)

    report = diag.collect(outside, workspace=ws)

    assert report["errors"] == [] and report["reason"] == "outside_workspace"


# ── ④ 超时即放弃：不阻塞、不弄挂，留痕可查 ────────────────────────────────────


def test_behavior_timeout_gives_up_and_leaves_a_trace(tmp_path, monkeypatch):
    ws = _ws(tmp_path)
    (ws / "slow.py").write_text(GOOD, encoding="utf-8")

    def _boom(*_a, **_k):
        raise subprocess.TimeoutExpired(cmd="x", timeout=0.01)

    monkeypatch.setattr(diag.subprocess, "run", _boom)

    content, trace = _attach(ws, "slow.py")

    assert content == "wrote it"                 # **一行都不报**
    assert trace["timed_out"] is True and trace["reason"] == "timeout"


# ── ⑤ 工具缺失：静默 no-op ＋ 留痕，不把回合弄挂 ──────────────────────────────


def test_behavior_checker_missing_is_a_silent_noop_with_a_trace(tmp_path, monkeypatch):
    ws = _ws(tmp_path)
    (ws / "x.py").write_text(BROKEN, encoding="utf-8")

    def _missing(*_a, **_k):
        raise FileNotFoundError("no checker")

    monkeypatch.setattr(diag.subprocess, "run", _missing)

    content, trace = _attach(ws, "x.py")          # **不抛**

    assert content == "wrote it"
    assert trace["reason"] == "checker_not_installed"


def test_unknown_checker_and_other_extensions_are_noops(tmp_path):
    ws = _ws(tmp_path)
    (ws / "x.py").write_text(BROKEN, encoding="utf-8")
    (ws / "x.ts").write_text("const a: = ;\n", encoding="utf-8")

    assert diag.collect(ws / "x.py", workspace=ws, checker="nope")["reason"] == "unknown_checker"
    assert diag.collect(ws / "x.ts", workspace=ws)["reason"] == "no_checker_for_this_extension"
    assert diag.collect(ws / "missing.py", workspace=ws)["reason"] == "not_a_file"


# ── ⑥ token 读数（工作清单 §五.8 要求"每轮报 token"）─────────────────────────


def test_block_reports_its_own_tokens(tmp_path):
    ws = _ws(tmp_path)
    (ws / "bad.py").write_text(BROKEN, encoding="utf-8")

    content, trace = _attach(ws, "bad.py")

    assert "tokens)" in content                  # 块自己带一行 `(block ≈ N tokens)`
    assert trace["block_tokens"] > 0


# ── 负向 A：关掉诊断块 ⇒ 编译错误不再进模型眼里（对照）──────────────────────


def test_negative_a_disabled_no_compile_error_reaches_the_context(tmp_path):
    ws = _ws(tmp_path)
    (ws / "bad.py").write_text(BROKEN, encoding="utf-8")

    content, trace = _attach(ws, "bad.py", enabled=False)

    assert trace is None and "diagnostics" not in content      # **对照读数：0 条**


def test_engine_explicit_off_is_byte_identical_and_pool_is_94(tmp_path):
    """**同批迁移（第 165 件）**：原来这条叫 `test_engine_default_off_is_byte_identical_and_pool_is_94`、
    靠"默认关"来跑；**第 165 件把默认翻成"开"之后**，它改成**显式 `edit_diagnostics = false`**——
    **断言一个字没动**（这正是"显式关掉＝逐字回到第 99 件之前"那条读数）。
    """

    ws = _ws(tmp_path, edit_diagnostics="false")                # **显式关**（默认已是开）
    engine = _engine(tmp_path, ws)
    (ws / "bad.py").write_text(BROKEN, encoding="utf-8")

    message = engine._tool_result_message(
        ToolCall(id="c1", name="write_file", arguments={"path": "bad.py"}), {"path": "bad.py"})

    assert "diagnostics" not in str(message["content"])
    assert "_diagnostics" not in message
    # **工具面没动**：94 原生 ＋ W33 取回那件（第 110 件起 W33 默认开）＝ 95，**没有一件被删**。
    assert len(engine.registry.schemas()) == 97      # 94 原生 ＋ 取回那件 ＋ find_symbol ＋ office_document


def test_engine_default_is_now_on(tmp_path):
    """**第 165 件的新默认**：不写 `edit_diagnostics` ⇒ **诊断块参与**（改坏的 `.py` 当轮就看得见）。"""

    ws = _ws(tmp_path)                                          # 不写 config ⇒ **默认开**
    engine = _engine(tmp_path, ws)
    (ws / "bad.py").write_text(BROKEN, encoding="utf-8")

    message = engine._tool_result_message(
        ToolCall(id="c1", name="write_file", arguments={"path": "bad.py"}), {"path": "bad.py"})

    assert "<diagnostics " in str(message["content"])
    assert message["_diagnostics"]["block_tokens"] > 0
    assert len(engine.registry.schemas()) == 97                 # **仍不是新工具**（＋ find_symbol ＋ office_document）


def test_engine_clean_edit_adds_zero_bytes_to_what_the_provider_sees(tmp_path):
    """**第 165 件 · 外发面负向**：诊断块是**唯一**会改变"发给 provider 的内容"的那一面 ——
    **无错编辑时它必须一个字节都不加**（两臂 provider 内容**逐字相同**）⇒ **干净路径成本 0**。
    """

    off = _engine(tmp_path, _ws(tmp_path, "ws-off", edit_diagnostics="false"), name="s-off")
    on = _engine(tmp_path, _ws(tmp_path, "ws-on", edit_diagnostics="true"), name="s-on")
    for ws in (tmp_path / "ws-off", tmp_path / "ws-on"):
        (ws / "ok.py").write_text("x = 1\n", encoding="utf-8")

    def content(engine, path):
        msg = engine._tool_result_message(
            ToolCall(id="c1", name="write_file", arguments={"path": path}), {"path": path})
        return str(msg["content"])

    off_bytes = content(off, "ok.py")
    on_bytes = content(on, "ok.py")
    assert off_bytes == on_bytes                                # **逐字相同**
    assert "diagnostics" not in on_bytes                        # **一个字节都没加**


# ── 引擎级：开了以后，块进结果、留痕不进 provider 那份 ────────────────────────


def test_engine_attaches_the_block_and_keeps_the_trace_out_of_the_feed(tmp_path):
    ws = _ws(tmp_path, edit_diagnostics="true")
    engine = _engine(tmp_path, ws)
    (ws / "bad.py").write_text(BROKEN, encoding="utf-8")

    message = engine._tool_result_message(
        ToolCall(id="c1", name="write_file", arguments={"path": "bad.py"}), {"path": "bad.py"})

    assert "<diagnostics " in str(message["content"])
    assert message["_diagnostics"]["block_tokens"] > 0
    feed = engine._outbound_messages()
    assert not any("_diagnostics" in m for m in feed)           # 留痕只在本会话记录里
    assert len(engine.registry.schemas()) == 97                 # 94 ＋ 取回那件 ＋ find_symbol ＋ office_document


def test_read_tools_are_not_touched(tmp_path):
    ws = _ws(tmp_path, edit_diagnostics="true")
    engine = _engine(tmp_path, ws)
    (ws / "bad.py").write_text(BROKEN, encoding="utf-8")

    message = engine._tool_result_message(
        ToolCall(id="c1", name="read_file", arguments={"path": "bad.py"}), "content")

    assert "diagnostics" not in str(message["content"])          # 只有**编辑类**工具才挂

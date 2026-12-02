"""**第 111 回合 · 小尾巴**：③ W42 多文件记账 ＋ ④ W38 非 Python 的诚实降级。

① W39②（后台事件回喂）与 ② W39③（产物送达）的结论见工作日志：**② 已有通路（`send_file` §34）**，
**① 记 `not_run` ＋写清缺口**（本文件只覆盖能测的 ③④）。
"""

from __future__ import annotations

from pathlib import Path

from coworker.providers import ToolCall
from coworker.repomap import (UNPARSED_MAX_NAMES, build_map, unparsed_note)
from coworker.server.manager import SessionManager
from coworker.tools.edit_guard import paths_in_patch


def _engine(tmp_path: Path, name: str, **cfg):
    ws = tmp_path / name / "ws"
    (ws / ".coworker").mkdir(parents=True)
    if cfg:
        (ws / ".coworker" / "config.toml").write_text(
            "\n".join(f"{k} = {v}" for k, v in cfg.items()) + "\n", encoding="utf-8")
    manager = SessionManager(workspace=ws, data_dir=tmp_path / name / "state")
    return ws, manager.get_engine(name, agent="cowork", workspace=str(ws))


def _patch_for(paths: list[str]) -> str:
    return "".join(f"--- a/{p}\n+++ b/{p}\n@@ -1 +1 @@\n-a\n+b\n" for p in paths)


# ── ③ 多文件形态：`apply_patch`／`apply_unified_diff` 逐个路径过账 ────────────


def test_paths_in_patch_reads_both_diff_shapes():
    assert paths_in_patch(_patch_for(["pkg/a.py", "pkg/b.py"])) == ["pkg/a.py", "pkg/b.py"]
    assert paths_in_patch("*** Update File: notes/x.txt\n@@\n-a\n+b\n") == ["notes/x.txt"]
    assert paths_in_patch("--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+x\n") == ["new.py"]
    assert paths_in_patch("") == []


def test_multi_file_patch_refuses_when_one_path_was_never_read(tmp_path):
    ws, engine = _engine(tmp_path, "multi", edit_guard="true")
    (ws / "a.py").write_text("x = 1\n", encoding="utf-8")
    (ws / "b.py").write_text("y = 1\n", encoding="utf-8")
    # **只读了 a.py**；补丁要改 a.py ＋ b.py ⇒ **必须被拒**（点名 b.py）。
    engine._execute_bound_sync(ToolCall(id="r", name="read_file", arguments={"path": "a.py"}))

    result, status = engine._execute_bound_sync(ToolCall(
        id="p", name="apply_patch", arguments={"patch": _patch_for(["a.py", "b.py"])}))

    assert status == "refused" and result["reason"] == "unread_before_write"
    assert result["error"].endswith(str(ws / "b.py")) or str(ws / "b.py") in result["error"]
    assert (ws / "a.py").read_text(encoding="utf-8") == "x = 1\n"      # **两个文件都没动**
    assert (ws / "b.py").read_text(encoding="utf-8") == "y = 1\n"


def test_multi_file_patch_goes_through_when_every_path_was_read(tmp_path):
    ws, engine = _engine(tmp_path, "multi-ok", edit_guard="true")
    (ws / "a.py").write_text("a\n", encoding="utf-8")
    (ws / "b.py").write_text("b\n", encoding="utf-8")
    for name in ("a.py", "b.py"):
        engine._execute_bound_sync(ToolCall(id=f"r-{name}", name="read_file",
                                            arguments={"path": name}))

    _result, status = engine._execute_bound_sync(ToolCall(
        id="p", name="apply_patch", arguments={"patch": _patch_for(["a.py", "b.py"])}))

    assert status in ("ok", "error")               # **过了账**（能不能打上补丁是工具自己的事）
    assert engine.edit_guard.read_paths() == [str(ws / "a.py"), str(ws / "b.py")]


# ── ④ 非 Python：**诚实降级**（说清"没解析"，不假装没有）────────────────────


def test_unparsed_languages_are_named_not_hidden(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.ts").write_text("export function alpha(x: number) { return x }\n", encoding="utf-8")
    (ws / "b.py").write_text("def beta(x):\n    return x\n", encoding="utf-8")

    text, meta = build_map(ws)

    assert "def beta(x)" in text                                  # Python 有符号
    assert "alpha" not in text                                    # **非 Python 不假装有符号**
    assert "not parsed (no parser wired" in text and "a.ts" in text   # **但要说清它存在**
    assert unparsed_note(ws / "nope") == ""                       # 没有就是空串


def test_unparsed_note_caps_the_name_list(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    for index in range(UNPARSED_MAX_NAMES + 3):
        (ws / f"m{index:02d}.ts").write_text("export const x = 1\n", encoding="utf-8")

    note = unparsed_note(ws)

    assert note.count(".ts") == UNPARSED_MAX_NAMES                # **最多列 12 个**
    assert f"(+3 more)" in note                                   # 其余**计数**说清

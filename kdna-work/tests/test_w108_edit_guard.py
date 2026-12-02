"""**W42 · 编辑可靠性**（第 108 回合，2026-09-28）。

对面（顾问实读）：`edit` 有九级回退＋唯一性门，**但失败只回四条固定文本、不给最相近片段**；
`write`／`apply_patch` **无锁、无 mtime／哈希读后写校验**；**文档声称"没读过就报错"，代码里没有已读检查**。
我们这边**今天同样是"没读过就能改、外部改过照改"**（`edit_guard_census.py` 有两条复现）。
本件四件事：**(a) 读后写／(b) 外部改动检测／(c) 最相近候选＋行号／(d) 同路径串行**。**默认关**。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from coworker.providers import ToolCall
from coworker.server.manager import SessionManager
from coworker.tools.edit_guard import REFUSE_CONFLICT, REFUSE_UNREAD, EditGuard, closest_candidate


def _engine(tmp_path: Path, name: str, **cfg):
    ws = tmp_path / name / "ws"
    (ws / ".coworker").mkdir(parents=True)
    if cfg:
        (ws / ".coworker" / "config.toml").write_text(
            "\n".join(f"{k} = {v}" for k, v in cfg.items()) + "\n", encoding="utf-8")
    manager = SessionManager(workspace=ws, data_dir=tmp_path / name / "state")
    return ws, manager.get_engine(name, agent="cowork", workspace=str(ws))


def _write(engine, path: str, content: str):
    return engine._execute_bound_sync(
        ToolCall(id="w", name="write_file", arguments={"path": path, "content": content}))


# ── 默认关：行为与今天逐字相同 ──────────────────────────────────────────────


def test_default_is_now_on_and_explicit_off_keeps_todays_behaviour(tmp_path):
    """**【同批迁移·第 131 件】默认值已改：`edit_guard` 关 → 开**。这一条现在测两件：
    ① **不写配置 ＝ 开着**：未读即写**被拒**（逐字文案的专测在下面的负向 A 里）；
    ② **一键关**（`.coworker/config.toml` 里 `edit_guard = false`）⇒ **行为回到第 108 件之前**（不记账、不拦）。
    """
    ws_default, engine_default = _engine(tmp_path, "default")
    (ws_default / "a.txt").write_text("x\n", encoding="utf-8")

    result, status = _write(engine_default, "a.txt", "y\n")

    assert engine_default.edit_guard is not None            # **默认开 ⇒ 有编辑账**
    assert status == "refused" and result["reason"] == "unread_before_write"
    assert (ws_default / "a.txt").read_text(encoding="utf-8") == "x\n"   # 盘上没动

    ws_off, engine_off = _engine(tmp_path, "off", edit_guard="false")    # **一键关**
    (ws_off / "a.txt").write_text("x\n", encoding="utf-8")

    result2, status2 = _write(engine_off, "a.txt", "y\n")

    assert engine_off.edit_guard is None                   # **关掉 ⇒ 不记账、不拦**（＝第 108 件之前）
    assert status2 == "ok" and (ws_off / "a.txt").read_text(encoding="utf-8") == "y\n"


# ── (a) 未读即改必须被拒（逐字文案）────────────────────────────────────────


def test_negative_a_unread_write_is_refused_with_the_verbatim_message(tmp_path):
    ws, engine = _engine(tmp_path, "on", edit_guard="true")
    (ws / "a.txt").write_text("x\n", encoding="utf-8")

    result, status = _write(engine, "a.txt", "y\n")

    assert status == "refused" and result["reason"] == "unread_before_write"
    assert result["error"] == REFUSE_UNREAD.format(path=str(ws / "a.txt"))   # **逐字**
    assert (ws / "a.txt").read_text(encoding="utf-8") == "x\n"               # **盘上没动**


def test_after_a_read_the_write_goes_through(tmp_path):
    ws, engine = _engine(tmp_path, "read-then-write", edit_guard="true")
    (ws / "a.txt").write_text("x\n", encoding="utf-8")

    engine._execute_bound_sync(ToolCall(id="r", name="read_file", arguments={"path": "a.txt"}))
    result, status = _write(engine, "a.txt", "y\n")

    assert status == "ok" and (ws / "a.txt").read_text(encoding="utf-8") == "y\n"
    assert engine.edit_guard.read_paths() == [str(ws / "a.txt")]


def test_new_path_write_is_allowed_while_the_guard_is_on(tmp_path):
    """**第 126 件（指挥裁定）· "新路径"那一格**：**文件还不存在 ⇒ 不要求"先读"**——
    **不存在的文件读不到**，对"新建"要求"先读"是**死锁**（第 125 件实测：被拒后改走新路径、同样被拒 ⇒ 只能问人）。
    **"已存在路径必须读后写"一个字没动**（对照组就在下面）。"""
    ws, engine = _engine(tmp_path, "newpath", edit_guard="true")

    result, status = _write(engine, "brand_new.txt", "hello\n")
    assert status == "ok", result          # 新路径：放行（不是"放宽保护面"——这里没有可被覆盖的既有内容）
    assert (ws / "brand_new.txt").read_text(encoding="utf-8") == "hello\n"

    # 对照组：**已存在、没读过**的路径 —— **仍然拒**（保护面没变）。
    (ws / "exists.txt").write_text("x\n", encoding="utf-8")
    result2, status2 = _write(engine, "exists.txt", "y\n")
    assert status2 == "refused" and result2["reason"] == "unread_before_write"
    assert (ws / "exists.txt").read_text(encoding="utf-8") == "x\n"


# ── (b) 两次写之间被外部改动 ⇒ 第二次必须报冲突（逐字文案）──────────────────


def test_negative_b_external_change_between_writes_is_a_conflict(tmp_path):
    ws, engine = _engine(tmp_path, "conflict", edit_guard="true")
    target = ws / "a.txt"
    target.write_text("v1\n", encoding="utf-8")

    engine._execute_bound_sync(ToolCall(id="r", name="read_file", arguments={"path": "a.txt"}))
    assert _write(engine, "a.txt", "v2\n")[1] == "ok"          # 第一次写（读过）⇒ 过
    # **第一次写之后文件快照变了** ⇒ 重新读一次才该放行；这里模拟"外部又改了"：
    time.sleep(0.01)
    target.write_text("EXTERNALLY-EDITED\n", encoding="utf-8")

    result, status = _write(engine, "a.txt", "v3\n")

    assert status == "refused" and result["reason"] == "changed_on_disk_since_read"
    assert result["error"].startswith("conflict: ")            # **逐字格式**
    assert "changed on disk since you read it" in result["error"]
    assert target.read_text(encoding="utf-8") == "EXTERNALLY-EDITED\n"   # **外部内容没被覆盖**
    with pytest.raises(AssertionError):
        assert status == "ok"                                  # **静默覆盖 ⇒ 当场红**


def test_first_write_after_read_does_not_false_conflict(tmp_path):
    """读 → 写一次：**不许**误报冲突（快照在写之前取，写本身不该把自己判成"外部改动"）。"""

    ws, engine = _engine(tmp_path, "no-false", edit_guard="true")
    (ws / "a.txt").write_text("v1\n", encoding="utf-8")
    engine._execute_bound_sync(ToolCall(id="r", name="read_file", arguments={"path": "a.txt"}))

    assert _write(engine, "a.txt", "v2\n")[1] == "ok"


# ── (c) 失败信息给最相近候选＋行号 ─────────────────────────────────────────


def test_closest_candidate_returns_line_number_and_text(tmp_path):
    ws, engine = _engine(tmp_path, "closest", edit_guard="true")
    target = ws / "a.py"
    target.write_text("def alpha():\n    return 1\n\ndef beta():\n    return 2\n", encoding="utf-8")
    engine._execute_bound_sync(ToolCall(id="r", name="read_file", arguments={"path": "a.py"}))
    time.sleep(0.01)
    target.write_text("def alpha():\n    return 7\n\ndef beta():\n    return 8\n", encoding="utf-8")

    result, status = engine._execute_bound_sync(ToolCall(
        id="w", name="replace_in_file", arguments={"path": "a.py", "old": "return 1", "new": "return 1"}))

    assert status == "refused"
    assert closest_candidate(target.read_text(encoding="utf-8"), "return 1") == (2, "    return 7")
    assert result["closest_line"] == 2 and result["closest_text"] == "    return 7"   # **逐字样例**


def test_closest_candidate_is_none_for_an_empty_file(tmp_path):
    empty = tmp_path / "empty.txt"
    empty.write_text("", encoding="utf-8")
    assert closest_candidate(empty.read_text(encoding="utf-8"), "x") is None


# ── (d) 同路径并发写 ⇒ 串行（锁是真的在挡）──────────────────────────────────


def test_same_path_writes_are_serialized(tmp_path):
    ws, engine = _engine(tmp_path, "lock", edit_guard="true")
    target = ws / "a.txt"
    target.write_text("v1\n", encoding="utf-8")
    engine._execute_bound_sync(ToolCall(id="r", name="read_file", arguments={"path": "a.txt"}))

    guard = engine.edit_guard
    lock = guard.lock_for(str(target))
    assert guard.lock_for(str(target)) is lock                 # **同路径同一把锁**
    assert guard.lock_for(str(ws / "b.txt")) is not lock       # 不同路径不互相挡

    done: list[str] = []
    lock.acquire()                                            # 先占住这把锁
    try:
        worker = threading.Thread(target=lambda: (engine._execute_bound_sync(
            ToolCall(id="w2", name="write_file", arguments={"path": "a.txt", "content": "v2\n"})),
            done.append("written")))
        worker.start()
        time.sleep(0.3)
        assert done == []                                     # **被锁挡着、还没写**
        assert target.read_text(encoding="utf-8") == "v1\n"
    finally:
        lock.release()
    worker.join(timeout=5)
    assert done == ["written"] and target.read_text(encoding="utf-8") == "v2\n"


# ── (e) 工具池不缩 ＋ 双行口径完成率 ──────────────────────────────────────


def test_tool_pool_is_untouched(tmp_path):
    _ws, engine = _engine(tmp_path, "pool", edit_guard="true")
    assert len(engine.registry.schemas()) == 97               # 94 原生 ＋ 取回那件 ＋ find_symbol ＋ office_document；**一件不缩**


def test_w41b_statement_defaults_unchanged_so_b_is_not_applicable(tmp_path):
    """**W41 的 (b) 那句**：W41 两项**默认都不显式发** ⇒ **默认未改 ⇒ (b) 不适用**（附相邻两批读数）。"""

    _ws, engine = _engine(tmp_path, "w41b")
    assert engine.model_max_tokens == 0 and engine.model_reasoning_effort == ""

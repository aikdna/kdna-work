"""930 整合 · 01 线补丁：读后写账本要认「dict 形状的**成功**读」。

`engine.py` 里那一行（`_execute_bound_sync`，约 3412）只把「结果**不是** dict」的读入账。
但 `read_file_lines` **一直**返回 dict；01 线起 >200000 字节的 `read_file` 也返回分页 dict
（`coworker/tools/files.py::multiroot_file_tools`）⇒ 「按行读 / 读大文件」之后再写，
会被编辑账的 `unread_before_write` **误判成"没读过"**。

修法（01 线只提补丁、本检出由父整合）：把「dict 但没有**失败信封**（`error`／`refused`）」的读
也算成功读——与紧邻的失败信封判读（同函数下一段）同口径。**失败读不许入账。**

判据：全部走**真实注册的工具**（`agent="cowork"` 的引擎，`_execute_bound_sync`），编辑账默认开。
"""

from __future__ import annotations

from pathlib import Path

from coworker.providers import ToolCall
from coworker.server.manager import SessionManager


def _engine(tmp_path: Path, name: str):
    ws = tmp_path / name / "ws"
    (ws / ".coworker").mkdir(parents=True)
    manager = SessionManager(workspace=ws, data_dir=tmp_path / name / "state")
    return ws, manager.get_engine(name, agent="cowork", workspace=str(ws))


def _call(engine, name: str, **arguments):
    return engine._execute_bound_sync(ToolCall(id=name, name=name, arguments=arguments))


def _write(engine, path: str, content: str):
    return _call(engine, "write_file", path=path, content=content)


# ── 反例：dict 形状的成功读 ⇒ 随后的写必须放行（修前红）──────────────────────


def test_read_file_lines_then_write_is_allowed(tmp_path):
    """`read_file_lines` 返回 dict —— 读成功 ⇒ 账本要有这本账，写放行。"""

    ws, engine = _engine(tmp_path, "lines-then-write")
    target = ws / "a.txt"
    target.write_text("line-1\nline-2\n", encoding="utf-8")

    read_result, read_status = _call(engine, "read_file_lines", path="a.txt", start_line=1, max_lines=1)
    assert read_status == "ok" and isinstance(read_result, dict), read_result
    assert read_result.get("error") is None

    result, status = _write(engine, "a.txt", "rewritten\n")

    assert status == "ok", result
    assert target.read_text(encoding="utf-8") == "rewritten\n"
    assert engine.edit_guard.read_paths() == [str(target)]


def test_big_read_file_paged_dict_then_write_is_allowed(tmp_path):
    """>200000 字节的 `read_file` 返回分页 dict —— 也是成功读，写要放行（01 线新增的那一格）。"""

    ws, engine = _engine(tmp_path, "big-then-write")
    target = ws / "big.csv"
    target.write_text("row\n" * 120000, encoding="utf-8")   # ≈600000 字节
    assert target.stat().st_size > 200000

    read_result, read_status = _call(engine, "read_file", path="big.csv")
    assert read_status == "ok" and isinstance(read_result, dict), read_result
    assert read_result.get("has_more") is True          # 确认走的是分页 dict 那一格，不是 str

    result, status = _write(engine, "big.csv", "small again\n")

    assert status == "ok", result
    assert target.read_text(encoding="utf-8") == "small again\n"
    assert engine.edit_guard.read_paths() == [str(target)]


# ── 负控：失败读不许入账；未读即写仍被拒（修前修后**都要**绿）──────────────


def test_a_failed_read_does_not_earn_a_write(tmp_path):
    """读失败也返回 dict（`{"error": ...}`）——**失败读不入账**，紧接着的写照旧被拒。"""

    ws, engine = _engine(tmp_path, "failed-read")
    target = ws / "a.txt"
    target.write_text("原始内容\n", encoding="utf-8")

    # 用不存在的中途路径制造一次真实失败读（错误信封），而不是成功读
    failed, failed_status = _call(engine, "read_file", path="missing.txt")
    assert failed_status == "error" and failed.get("error"), failed
    assert engine.edit_guard.read_paths() == [], "失败读不许在账本里留账"

    result, status = _write(engine, "a.txt", "y\n")

    assert status == "refused" and result["reason"] == "unread_before_write"
    assert target.read_text(encoding="utf-8") == "原始内容\n"


def test_small_read_file_str_shape_still_accounts(tmp_path):
    """正向控制：≤200000 字节的 `read_file`（str 形状）照旧入账、写放行——这一格一个字没动。"""

    ws, engine = _engine(tmp_path, "small-str")
    target = ws / "a.txt"
    target.write_text("x\n", encoding="utf-8")

    read_result, read_status = _call(engine, "read_file", path="a.txt")
    assert read_status == "ok" and isinstance(read_result, str)

    result, status = _write(engine, "a.txt", "y\n")

    assert status == "ok", result
    assert target.read_text(encoding="utf-8") == "y\n"
    assert engine.edit_guard.read_paths() == [str(target)]

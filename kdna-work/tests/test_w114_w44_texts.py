"""**W44 那半 · 两条"只报错不给路"的文案**（第 114 回合，2026-09-28）。

外部做法（顾问摘）：**参数级防错／跨工具"该用哪个"／失败时给下一步**。
本件**只改词**：**字段、事件、状态码、前缀一个字未变**，只**补一句"下一步"**。
"""

from __future__ import annotations

from pathlib import Path

from coworker.engine import _unknown_tool_reason
from coworker.server.manager import SessionManager


def _code_engine(tmp_path: Path, name: str = "w114"):
    ws = tmp_path / name / "ws"
    ws.mkdir(parents=True)
    manager = SessionManager(workspace=ws, data_dir=tmp_path / name / "state")
    return ws, manager.get_engine(name, agent="code", workspace=str(ws))


# ── ① `unknown tool:`（引擎级；cowork 与 code 同一条路）──────────────────────


def test_unknown_tool_reason_keeps_the_prefix_and_adds_a_next_step():
    reason = _unknown_tool_reason("apply_patch_typo")

    assert reason.startswith("unknown tool: apply_patch_typo")      # **前缀不变**（既有断言仍可读）
    assert "not in this turn's tool list" in reason                 # 说清"为什么"
    assert "search_tools" in reason                                 # **给路**：可调搜索去找
    assert "Check the exact spelling" in reason                     # **给路**：先核名字


# ── ② `path escapes the workspace`（**code 家族**的 `read_file` ＝ 我们自己那份）──


def test_escape_reason_keeps_the_prefix_and_names_two_ways_out(tmp_path):
    ws, engine = _code_engine(tmp_path)

    result = engine.registry.execute("read_file", {"path": "../outside.txt"})

    message = str((result or {}).get("error") or result)
    assert message.startswith("path escapes the workspace: ")       # **前缀不变**
    assert "../outside.txt" in message                              # **说清是哪个路径**
    assert "relative paths resolve against it" in message           # **给路①**：用工作区内的相对路径
    assert "request_directory" in message                           # **给路②**：先申请目录授权


def test_the_error_is_still_an_error_not_a_silent_pass(tmp_path):
    """**行为不变**：这两处**照旧是错误**（不是静默成功、不是 warning）。"""

    _ws, engine = _code_engine(tmp_path, "w114-err")

    result = engine.registry.execute("read_file", {"path": "../outside.txt"})

    assert isinstance(result, dict) and "error" in result           # **仍是 error 字段**
    assert "content" not in result                                  # **没有假装读到内容**

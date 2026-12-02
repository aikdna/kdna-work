"""930 交付完整性（J2 归因 §7-3）：`todo_write` 的 `status` 接受集合＝四个词。

**为什么单开一个文件**：`tests/test_todo_tool.py` 是**上游基线文件**（`scripts/upstream-divergence.json`
的 `modified` 里没有它）——改它会给 upstream-drift 门添一条"改了基线文件但没登记台账"。
新文件是**允许的追加**（该门第 3 条：新文件永远放行），所以这条新契约的测试落在新文件里，
`test_todo_tool.py` 保持原样（它原来那三条仍然管 `todos` / `items` 的线契约）。

**契约**：模型习惯写 `completed`，而枚举里只有 `done` 时会被 provider 侧校验当场拒掉
（`Tool arguments violate enum at todos.0.status`；05 那趟连拒 4 次、本轮 A/B/C 各 1 次）。
等价词在落地时显式折成 `done`；**表外的词照旧落到 `pending`**（不是"任意字符串放行"）。
"""

from __future__ import annotations

import pytest

from coworker.tools import ToolRegistry
from coworker.tools.todo import _STATUSES, _TODO_SCHEMA, TodoList, todo_tools


def _schema_status_enum():
    props = _TODO_SCHEMA["function"]["parameters"]["properties"]
    return props["todos"]["items"]["properties"]["status"]["enum"]


def _write(**kwargs):
    todo = TodoList()
    (spec,) = todo_tools(todo)
    return spec(**kwargs), todo


def _registered_write(**arguments):
    """走注册表 ⇒ 过的是**产品真正用的那条 schema 校验**（不是绕过它直接调函数）。"""
    todo = TodoList()
    registry = ToolRegistry()
    registry.register_all(todo_tools(todo))
    return registry.execute("todo_write", arguments), todo


def test_the_accepted_status_vocabulary_is_exactly_four_words():
    """**接受集合明确列出**（逐字四个词），且线上枚举与落地判据是同一份。"""
    assert set(_schema_status_enum()) == {"pending", "in_progress", "done", "completed"}
    assert _STATUSES == {"pending", "in_progress", "done", "completed"}
    assert set(_schema_status_enum()) == _STATUSES


def test_completed_is_accepted_and_folded_to_done():
    """**改前红／改后绿**的那一条：`completed` 过 schema 校验，并折成 `done`。"""
    result, todo = _registered_write(todos=[{"content": "a", "status": "completed"}])
    assert todo.items == [{"content": "a", "status": "done"}]
    assert result == {"count": 1, "todos": [{"content": "a", "status": "done"}]}


def test_the_other_three_words_still_work():
    for status in ("pending", "in_progress", "done"):
        _, todo = _registered_write(todos=[{"content": "a", "status": status}])
        assert todo.items == [{"content": "a", "status": status}]


def test_a_word_outside_the_set_is_not_silently_accepted():
    """**不放宽成任意字符串**：表外的词照旧被 schema 拒（不是悄悄当 `done`）。"""
    with pytest.raises(ValueError, match="violate enum"):
        _registered_write(todos=[{"content": "a", "status": "finished"}])
    # 绕过 schema 校验的那条路也一样：表外词落到 `pending`，不会被读成完成态。
    result, todo = _write(todos=[{"content": "a", "status": "finished"}])
    assert todo.items == [{"content": "a", "status": "pending"}]
    assert result["todos"] == [{"content": "a", "status": "pending"}]

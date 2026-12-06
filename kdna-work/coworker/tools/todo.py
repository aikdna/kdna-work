"""Todo / plan tool — a structured task list the agent maintains and the UI renders.

Most of the "organized agent" feel in interactive work. Low risk, auto-approved. The list
is held in a `TodoList` the surface can read; `todo_write` replaces it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from coworker.tools import schema as ai

#: **930 交付完整性（J2 归因 §7-3）**：模型习惯把完成态写成 `"completed"`，而枚举里只有
#: `"done"` ⇒ `Tool arguments violate enum at todos.0.status` 当场把调用拒掉（05 那趟连拒 4 次、
#: 本轮 A/B/C 各 1 次），在已丢历史的那种循环里就成了循环的起点。
#: **接受集合明确列在这一行**（四个词，逐字）：`pending`／`in_progress`／`done`／`completed`。
#: `completed` 是 `done` 的等价词（在 :78 的落地映射里显式折成 `done`）；
#: **不是"任意字符串都放行"**——表外的词照旧落到 `pending`（下面那行 `status in _STATUSES`）。
_STATUSES = {"pending", "in_progress", "done", "completed"}

#: `status` 的**线上升级枚举**（写进工具 schema，provider 侧校验用的就是它）。与 `_STATUSES`
#: **同一份集合**（`_STATUSES` 是落地判据、这里是线上声明）——两处必须一起改。
_STATUS_ENUM = ["pending", "in_progress", "done", "completed"]

# Explicit schema — the array-of-objects shape can't be auto-generated reliably, and
# providers reject a bare `list` annotation. Registered via `__coworker_schema__`.
#
# The parameter is `todos`, NOT `items`: a top-level argument key named "items" shadows
# minijinja's `.items()` map method in at least one hosted chat template (Together's
# GLM-5.2, 2026-07-21 — "object is not callable"), 400-ing every request that replays
# the call. Any key name that isn't a minijinja map method is safe; never rename back.
_TODO_SCHEMA = {
    "type": "function",
    "function": {
        "name": "todo_write",
        # 记账节流（第 61 回合）：**同一件活的清单只写一次**，打勾并进下一个真实动作/最终答复，
        # **不为打勾单独花一轮**；一句话能说清的任务不需要清单。
        "description": (
            "Replace the task list (provide the full list of todos each call). Use it when the "
            "work has three or more distinct steps; a one- or two-step task needs no list. Write "
            "it once, at the start (write again only if the plan really changes) and fold a "
            "status tick into the next real action or the final reply instead of spending a turn "
            "on the tick alone."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "todos": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {"type": "string"},
                            "status": {
                                "type": "string",
                                # 四词表（见 `_STATUSES` 的说明）：`completed` 是 `done` 的等价词。
                                "enum": _STATUS_ENUM,
                            },
                        },
                        "required": ["content", "status"],
                    },
                }
            },
            "required": ["todos"],
        },
    },
}


@dataclass
class TodoList:
    items: list[dict] = field(default_factory=list)


def todo_tools(todo: TodoList) -> list:
    def todo_write(todos: list = None, items: list = None) -> dict:
        """Replace the task list. Each todo is an object with `content` and a `status`
        of pending, in_progress, done, or completed (`completed` is folded to `done`)."""
        # `items` stays accepted (models that free-style the old name; queued replays).
        normalized = []
        for entry in (todos if todos is not None else items) or []:
            if isinstance(entry, dict):
                status = entry.get("status", "pending")
                if status == "completed":  # common model alias for our "done"
                    status = "done"
                normalized.append(
                    {
                        "content": str(entry.get("content", "")),
                        "status": status if status in _STATUSES else "pending",
                    }
                )
            else:
                normalized.append({"content": str(entry), "status": "pending"})
        todo.items = normalized
        return {"count": len(normalized), "todos": normalized}

    wrapped = ai.tool(
        todo_write,
        metadata=ai.ToolMetadata(
            category="planning",
            risk_level="low",
            capabilities=["todo"],
        ),
    )
    wrapped.__coworker_schema__ = _TODO_SCHEMA
    return [wrapped]

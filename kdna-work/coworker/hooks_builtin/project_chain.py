"""W30 · 订阅者②：**一件活收口 ⇒ 由服务端接着派下一件**（原来内联在 `run_project_task` 尾部）。

对照（改前）：`server/manager.py::run_project_task` 的尾巴
`if chain and (outcome.get("ok") or outcome.get("run_once")): await self.continue_project_chain(project_id, trigger="close-out", chain=True)`
——**核心流程里内联了"在这个时机做点什么"**。改后：那一处只
`await registry.run_async("task_closed_out", {...})`，**真正干活的代码搬到这里**。

**行为等价**（这是搬家不是改行为）：

* **同一个调用、同样的参数**：`continue_project_chain(project_id, trigger="close-out", chain=True)`
  ——**逐字**与改前那一行相同，**而且是 `await`**（不是 fire-and-forget：改前就是等它做完）；
* **同样的触发条件**：`chain=True` 且 `outcome.ok/run_once` —— 条件**留在调用方**（那是"这一趟要不要走这条链"的
  业务判断），这里只负责"到点之后做什么"；
* **同样的失败语义**：改前那一行包在 `try/except + logger.exception` 里 ⇒ 这里逐字保留（链派不出去
  只记日志，**不影响已收口的那件活**）。

**为什么事件里带 `manager`**：这一步的动作就是"让管理器去派下一件"（要 `await` 一个 async 方法），
所以事件带的是**在进程里的管理器本身**——这条事件**只在进程内跑**、**不进任何持久化载荷**
（`_audit_run` 只落 tool/state 这类字段）。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

SUBSCRIBER_NAME = "project-chain"


def register(registry: Any) -> None:
    registry.subscribe("task_closed_out", SUBSCRIBER_NAME, _on_task_closed_out)


async def _on_task_closed_out(event: dict[str, Any]) -> None:
    """收口之后接着派下一件（与改前那一行**同参数、同 await、同兜底**）。"""
    manager = event.get("manager")
    if manager is None or not event.get("chain"):
        return
    try:
        await manager.continue_project_chain(
            event["project_id"], trigger=event.get("trigger") or "close-out", chain=True
        )
    except Exception:  # noqa: BLE001 — 链只是旁挂：派不出去不许影响已收口的那件活
        logger.exception("project chain continuation failed")

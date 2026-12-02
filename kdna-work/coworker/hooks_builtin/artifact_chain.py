"""W30 · 订阅者①：**产物一登记，就把交付记录写进链**（原来内联在 `_record_artifact` 尾部）。

对照（改前）：`projects/service.py::_record_artifact` 的尾巴上直接
`from .artifact_chain import append_record, chain_path_for; append_record(...)`——
**核心流程里内联了"在什么时机做点什么"**。改后：那一处只 `registry.run("artifact_recorded", {...})`
（事件层），**真正干活的代码搬到这里**。

**行为等价**（这是搬家不是改行为）：

* **同样的字段**（`project_id`／`task_id`／`artifact_id`／`artifact_path`／`sha256`）写进**同一个链文件**
  （`<store.root>/<project_id>.artifacts.chain.jsonl`，`artifact_chain.chain_path_for`）；
* **同样的失败语义**：链只是**旁挂**——写不进去**不许**让产物登记失败（原来那处就是 `try/except + logger.exception`，
  这里逐字保留同样的兜底，所以**连审计面都没有多出东西**）。
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

SUBSCRIBER_NAME = "artifact-chain"


def register(registry: Any) -> None:
    registry.subscribe("artifact_recorded", SUBSCRIBER_NAME, _on_artifact_recorded)


def _on_artifact_recorded(event: dict[str, Any]) -> None:
    """Append under the chain's own lock, idempotently by artifact ID.

    Observer failures still cannot undo a saved artifact. Delivery callers also
    verify the durable row after dispatch, so a swallowed exception is not success.
    """
    event["_artifact_chain_status"] = "incomplete"
    try:
        from ..projects.artifact_chain import append_record, chain_path_for

        append_record(
            chain_path_for(event["store_root"], event["project_id"]),
            project_id=event["project_id"],
            task_id=event["task_id"],
            artifact_id=event["artifact_id"],
            artifact_path=event["artifact_path"],
            sha256=event["sha256"],
        )
        event["_artifact_chain_status"] = "complete"
    except Exception:  # noqa: BLE001 — 链只是**旁挂**：登记本身不许因为链写不进去而失败
        logger.exception("W16 artifact chain append failed")

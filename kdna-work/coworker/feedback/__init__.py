"""W-7 T3-A — 反馈即资产闭环（卫星无关）.

中性「批评 → 资产 diff」层。只认 docs/w7-delivery-feedback-design.md §12 的中性
schema，不 import 任何卫星仓结构、不写 per-卫星 adapter（adapter 归 T3-B）。

流水线（全部确定性、无推理引擎）：

    compose_criticism (perception.py 编排工具)
      → Criticism            (schema.py, 含 relation)
      → detect_relation       (conflict.py, 新增/修改/推翻)
      → classify              (classify.py, 保守偏置三档路由)
      → propose_diff          (diff.py, AssetDiff 提案 + question 确认选项)
      → land / park           (land.py, 落库 / park_item / DRAFT→ACTIVE)

参见 ``docs/w7-delivery-feedback-design.md`` §12。
"""

from .classify import Route, classify
from .conflict import detect_relation
from .diff import (
    CONFIRM_ABORT,
    CONFIRM_APPLY_ONLY,
    CONFIRM_APPLY_REDO,
    CONFIRM_OPTIONS,
    propose_diff,
    resolve_confirmation,
)
from .land import (
    activate_feedback_goal,
    apply_feedback,
    archive_feedback_item,
    consume_feedback_item,
    land_diff,
    park_threshold_feedback,
)
from .schema import (
    DIFF_KINDS,
    DiffKind,
    Relation,
    AssetDiff,
    Criticism,
)

__all__ = [
    "DIFF_KINDS",
    "DiffKind",
    "Relation",
    "AssetDiff",
    "Criticism",
    "Route",
    "classify",
    "detect_relation",
    "propose_diff",
    "resolve_confirmation",
    "CONFIRM_OPTIONS",
    "CONFIRM_APPLY_REDO",
    "CONFIRM_APPLY_ONLY",
    "CONFIRM_ABORT",
    "park_threshold_feedback",
    "activate_feedback_goal",
    "land_diff",
    "apply_feedback",
    "consume_feedback_item",
    "archive_feedback_item",
]

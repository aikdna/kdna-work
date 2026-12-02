"""W-7 T3-A · A1 — 中性「批评 → 资产 diff」schema 定案.

字段/枚举与 docs/w7-delivery-feedback-design.md §12 逐字一致。卫星中立：只依赖
结构与 score 槽位，具体判据当数据。kdnawork 侧只认本中性 schema，per-卫星
adapter 归 T3-B（投影优先卫星侧/协议层，本包不 import 任何卫星仓结构）。

两粒度兼容（§12）：
  * ppt — ``criterion_ref`` 是二级 id「dim.criterion」（如 ``visual-hierarchy.viewport-fit``）
  * mp4 — ``criterion_ref`` 是扁平 axiom id（判据是 axiom 内 ``criteria[]`` 字符串，无子 id）
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class Relation(str, Enum):
    """判据冲突检测（§12 批评表）：与既有判据的关系。

    - ``新增`` — 反馈引入一个全新判据（既有 rubric 无此判据）。
    - ``修改`` — 反馈对既有判据做同向修订（措辞/锚点，非矛盾）。
    - ``推翻`` — 反馈与既有判据方向相反（先后矛盾），不得静默叠加。
    """

    ADD = "新增"
    MODIFY = "修改"
    OVERTURN = "推翻"


class DiffKind(str, Enum):
    """资产 diff 类型（§12 AssetDiff 表）。T3-A 先实现四类跑通
    （add_criterion / revise_anchors / add_case / flip_threshold_status），
    其余留 schema 占位。"""

    ADD_CRITERION = "add_criterion"
    MODIFY_CRITERION = "modify_criterion"
    REMOVE_CRITERION = "remove_criterion"
    REVISE_ANCHORS = "revise_anchors"
    ADD_CASE = "add_case"
    ADJUST_THRESHOLD = "adjust_threshold"
    FLIP_THRESHOLD_STATUS = "flip_threshold_status"


# 所有合法 diff kind（schema 占位 + 已实现）。
DIFF_KINDS = tuple(k.value for k in DiffKind)


@dataclass
class Criticism:
    """compose_criticism 的产出（§12 批评表）。"""

    dimension_ref: str
    criterion_ref: str
    statement: str
    evidence_ref: str
    relation: Relation

    def as_dict(self) -> dict[str, Any]:
        return {
            "dimension_ref": self.dimension_ref,
            "criterion_ref": self.criterion_ref,
            "statement": self.statement,
            "evidence_ref": self.evidence_ref,
            "relation": self.relation.value,
        }


@dataclass
class AssetDiff:
    """资产 diff 提案（§12 AssetDiff 表）。T3-B adapter 落具体形态。"""

    asset_ref: str
    kind: DiffKind
    dimension_ref: str
    criterion_ref: str
    payload: dict[str, Any] = field(default_factory=dict)
    status_migration: Optional[str] = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "asset_ref": self.asset_ref,
            "kind": self.kind.value,
            "dimension_ref": self.dimension_ref,
            "criterion_ref": self.criterion_ref,
            "payload": self.payload,
        }
        if self.status_migration is not None:
            out["status_migration"] = self.status_migration
        return out

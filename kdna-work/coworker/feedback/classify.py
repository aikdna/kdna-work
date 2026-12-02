"""W-7 T3-A · A3 — 保守偏置分类器.

Criticism → §12 三档路由。自然语言反馈不带「新判据/调阈值」标签；分类模糊时**一律
归入阈值档（走 A2 + park_item）**——误判阈值→新判据会静默改 gate 行为，误判新判据→
阈值只是多走一次校准，代价不对称，默认 conservative（Owner #4-1，硬性）。

三档（§12 分类器路由）：
  * ``LIGHTWEIGHT_CONFIRM``         — add_criterion / revise_anchors（新增判据/措辞修订）
                                      轻量确认，rubric-only 不进 gate。
  * ``LIGHTWEIGHT_MEASURE_ADVISORY`` — add_criterion + 度量（增判据+增度量）轻量确认，
                                      度量 advisory 不进阈值。
  * ``PARK``                         — adjust_threshold / flip_threshold_status
                                      （调阈值/状态翻转）→ 不进轻量确认，走 A2 + park_item。
                                      分类模糊也归此档。

输入 ``kind`` 是主模型对反馈性质的语义判定（diff kind），可能是 ``None``（模糊）。
本函数施加保守偏置：任何非判据族 kind、或语义冲突（relation=推翻）、或缺失的 kind，
一律 PARK。
"""

from __future__ import annotations

from enum import Enum
from typing import Optional

from .schema import DiffKind, Relation, Criticism

# 判据族 kind —— rubric-only，不进 gate，可走轻量确认。
_CRITERION_KINDS = frozenset(
    {
        DiffKind.ADD_CRITERION,
        DiffKind.MODIFY_CRITERION,
        DiffKind.REVISE_ANCHORS,
        DiffKind.ADD_CASE,
    }
)

# 阈值/状态族 kind —— 改 gate 行为，必须走 A2 + park_item。
_THRESHOLD_KINDS = frozenset(
    {
        DiffKind.ADJUST_THRESHOLD,
        DiffKind.FLIP_THRESHOLD_STATUS,
    }
)


class Route(str, Enum):
    """三档路由（§12）。"""

    LIGHTWEIGHT_CONFIRM = "lightweight_confirm"
    LIGHTWEIGHT_MEASURE_ADVISORY = "lightweight_measure_advisory"
    PARK = "park"


def _as_kind(kind: object) -> Optional[DiffKind]:
    if isinstance(kind, DiffKind):
        return kind
    if isinstance(kind, str):
        try:
            return DiffKind(kind)
        except ValueError:
            return None
    return None


def classify(
    criticism: Criticism,
    *,
    kind: object = None,
    has_advisory_measure: bool = False,
) -> Route:
    """保守偏置三档路由。

    ``kind`` — 主模型对反馈性质的语义判定（``DiffKind`` 或其字符串值）。``None`` 或
    无法解析的字符串 = 分类模糊，归 PARK。``has_advisory_measure`` — 增判据同时带了
    确定性度量（度量 advisory，不进阈值）。

    语义冲突（``criticism.relation == 推翻``）永不进轻量确认——推翻是语义变更，走
    治理（T3-pre 版本规则：判据删除/语义变更=走 A2/人审）。
    """
    k = _as_kind(kind)
    if k is None:
        # 分类模糊 → 一律归调阈值档（保守偏置）。
        return Route.PARK
    if k in _THRESHOLD_KINDS:
        # 调阈值/状态翻转改 gate 行为 → 不进轻量确认。
        return Route.PARK
    if k == DiffKind.REMOVE_CRITERION:
        # 判据删除 = 语义变更，走治理。
        return Route.PARK
    if criticism.relation is Relation.OVERTURN:
        # 先后矛盾 → 推翻，不静默叠加。
        return Route.PARK
    if k in _CRITERION_KINDS:
        if has_advisory_measure:
            return Route.LIGHTWEIGHT_MEASURE_ADVISORY
        return Route.LIGHTWEIGHT_CONFIRM
    return Route.PARK

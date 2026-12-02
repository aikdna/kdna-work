"""W-7 T3-A · A4 — 判据冲突检测.

用户先后反馈矛盾（"转场太硬" → 后又"转场太柔"）时，diff 提案必须带「与既有判据
的关系」字段（新增 / 修改 / 推翻），否则资产会积累自相矛盾的判据（审计遗漏 5，硬性）。

本模块是**确定性结构守卫**，不做语义推理（主模型带 rubric 文本完成语义映射，设计稿
§4「不建新推理引擎」）。它保证：

  * 一个 ``criterion_ref`` 已存在的反馈，不可能被静默当作「新增」叠加（→ 修改或推翻）；
  * 一个不存在的 ``criterion_ref`` 不可能被「修改/推翻」（→ 新增）；
  * 主模型声明「与既有判据方向相反」时（``contradicts_ref`` 指向既有判据），关系必为「推翻」。

输入 ``existing_criteria`` 是**中性**投影（每个元素 ``{ref, statement}``），卫星仓
结构（ppt ``dimensions[].criteria[]`` / mp4 ``axioms[].criteria[]``）的投影归 T3-B
adapter——本函数不 import 卫星结构。
"""

from __future__ import annotations

from typing import Iterable, Optional

from .schema import Relation


def _criteria_refs(existing_criteria: Iterable[dict]) -> set[str]:
    refs: set[str] = set()
    for c in existing_criteria or []:
        if not isinstance(c, dict):
            continue
        ref = c.get("ref") or c.get("id") or c.get("criterion_ref")
        if ref:
            refs.add(str(ref))
    return refs


def detect_relation(
    criterion_ref: str,
    *,
    existing_criteria: Optional[Iterable[dict]] = None,
    contradicts_ref: Optional[str] = None,
) -> Relation:
    """判定一条批评与既有 rubric 判据的关系。

    - ``contradicts_ref`` 非空：主模型判定本反馈与既有判据方向相反（先后矛盾）
      → ``推翻``，不论 ``criterion_ref`` 落点如何（不静默叠加）。
    - 否则 ``criterion_ref`` 已在既有判据中 → ``修改``（同向修订）。
    - 否则 → ``新增``（全新判据）。
    """
    if contradicts_ref:
        return Relation.OVERTURN
    refs = _criteria_refs(existing_criteria or [])
    if criterion_ref in refs:
        return Relation.MODIFY
    return Relation.ADD

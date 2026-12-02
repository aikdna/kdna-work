"""W-7 T3-A · A5 — AssetDiff 提案 + question 轻量确认.

复用 ``question`` item（``ask_user``，含 ``allow_text`` 可打字），选项
``[生效并重做] [只沉淀不重做] [算了]``，零新按钮，attended/unattended 两态现成
（设计稿 §4「确认形态」）。

本模块产出两样：① 由 Criticism 固化的 ``AssetDiff`` 提案；② 供 ``ask_user`` 消费的
确认问题（问题文本 + 三个选项）。选项的 ``label`` 即解析结果（``option_label`` 口径），
``resolve_confirmation`` 把用户选择映射为三态动作。
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Optional

from .schema import AssetDiff, Criticism, DiffKind


class Confirmation(str, Enum):
    """轻量确认的三种结局。"""

    APPLY_AND_REDO = "apply_and_redo"  # 生效并重做
    APPLY_ONLY = "apply_only"          # 只沉淀不重做
    ABORT = "abort"                    # 算了


# 三个确认选项（label 即 ask_user 返回的 answer 值；rich 形态兼容 normalize_option）。
CONFIRM_APPLY_REDO = "生效并重做"
CONFIRM_APPLY_ONLY = "只沉淀不重做"
CONFIRM_ABORT = "算了"

CONFIRM_OPTIONS: list[dict[str, Any]] = [
    {"label": CONFIRM_APPLY_REDO,
     "description": "把这条判据沉淀为新版本，并据此重做一版产物给你看。"},
    {"label": CONFIRM_APPLY_ONLY,
     "description": "只把判据沉淀进库，暂不重做。"},
    {"label": CONFIRM_ABORT,
     "description": "这条反馈不沉淀，不改库。"},
]

_CONFIRM_LABELS = (CONFIRM_APPLY_REDO, CONFIRM_APPLY_ONLY, CONFIRM_ABORT)


def propose_diff(
    criticism: Criticism,
    *,
    asset_ref: str,
    kind: DiffKind,
    payload: Optional[dict[str, Any]] = None,
    status_migration: Optional[str] = None,
) -> AssetDiff:
    """由一条批评固化出一个资产 diff 提案（§12 AssetDiff 表）。

    ``kind`` 是主模型对反馈性质的语义判定（新增判据/措辞修订/调阈值…），``payload``
    是 kind 相关载荷（判据 statement+anchors / 修订 anchors / 案例 scores+reasoning /
    阈值数值或状态）。``status_migration`` 预留（阈值 status 迁移，T3-B 对接 G3 用）。
    """
    return AssetDiff(
        asset_ref=asset_ref,
        kind=kind,
        dimension_ref=criticism.dimension_ref,
        criterion_ref=criticism.criterion_ref,
        payload=dict(payload or {}),
        status_migration=status_migration,
    )


def confirm_question(
    diff: AssetDiff, statement: str
) -> dict[str, Any]:
    """构造供 ``ask_user`` / question item 消费的轻量确认问题。

    返回 ``{question, options, allow_text}``；选项 label 与 ``CONFIRM_OPTIONS`` 一致，
    ``resolve_confirmation`` 用 label 解析回三态动作。
    """
    return {
        "question": (
            f"我理解你的反馈是「{statement}」，将沉淀为 {diff.kind.value}。"
            "下一步？"
        ),
        "options": CONFIRM_OPTIONS,
        "allow_text": True,
    }


def resolve_confirmation(choice: str) -> Confirmation:
    """把用户选择映射为三态动作。未知/空选择保守归 ABORT（不落库、不 park）。"""
    if choice in (CONFIRM_APPLY_REDO, Confirmation.APPLY_AND_REDO.value):
        return Confirmation.APPLY_AND_REDO
    if choice in (CONFIRM_APPLY_ONLY, Confirmation.APPLY_ONLY.value):
        return Confirmation.APPLY_ONLY
    return Confirmation.ABORT

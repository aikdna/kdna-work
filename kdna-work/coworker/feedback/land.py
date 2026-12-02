"""W-7 T3-A · A6/A7/A8 — 落盘与激活（阈值 park_item / DRAFT→ACTIVE / diff 落库）.

三件落点，全部复用现成机制，不重复实现 diff 机制（复用 T3-pre 的
``create(derived_from=)/bump_version``）：

* A6 ``park_threshold_feedback`` — 调阈值/状态翻转 → goals 现成 ``park_item`` +
  触发条件登记，明示「已记下需校准后生效」（记住≠生效，Owner #4-2）。
* A7 ``activate_feedback_goal`` — 轻量确认 = 激活授权：新建 goal（DRAFT）→
  activate（DRAFT→ACTIVE）。不重开已 DONE 的 goal（core.py 硬收束）。
* A8 ``land_diff`` — 确认后对资产跑 ``create(version+1, derived_from=父版@旧版,
  type 保持 original)`` + ``library.install``，新版本进库；``bump_version`` 算版本号。

``apply_feedback`` 是确认后的顶层入口：按用户选择（生效并重做 / 只沉淀不重做 /
算了）把 A6–A8 串起来。
"""

from __future__ import annotations

from typing import Any, Optional

from .diff import Confirmation
from .inbox import (
    INBOX_SCHEMA,
    inbox_abs_path,
    inbox_rel_path,
    update_inbox_status,
    write_inbox,
)
from .schema import AssetDiff, DiffKind

# 版本递增规则（T3-pre §8）：新增判据/度量=minor，纯编辑（锚点措辞/错别字）=patch，
# 判据删除/语义变更=走治理（A2/人审，不进本落库路径）。
_MINOR_KINDS = frozenset({DiffKind.ADD_CRITERION, DiffKind.ADD_CASE})
_PATCH_KINDS = frozenset({DiffKind.MODIFY_CRITERION, DiffKind.REVISE_ANCHORS})

# 明确「记住≠生效」的落盘文案（Owner #4-2，硬性）。
_PARK_REASON = "涉及判定松紧，已记下，需校准后生效"


def _bump_kind(diff: AssetDiff) -> Optional[str]:
    if diff.kind in _MINOR_KINDS:
        return "minor"
    if diff.kind in _PATCH_KINDS:
        return "patch"
    return None  # 调阈值/状态翻转/删除 → 治理，不落本路径


def park_threshold_feedback(
    store: Any,
    goal_id: str,
    diff: AssetDiff,
    *,
    trigger: str = "",
    user_quote: str = "",
) -> dict[str, Any]:
    """A6 — 调阈值/状态翻转反馈落 ``park_item`` + 写 feedback-inbox 文件（T3-A.5）。

    两处落盘，事务语义（顺序定死并注释）：

    1. **先 park**（``store.park_item`` 生成 item_id——inbox 文件名的唯一来源）。
       park 失败直接返回，不写 inbox；
    2. **再写 inbox**（完整 ``AssetDiff.as_dict()`` + trigger + goal_id +
       user_quote + parked_at + status）。写失败**回滚 park**（``remove_parking_item``），
       保证「记住」与「可被 A2 消费」同生共死，不产生无人领的 park_item；
    3. **后记 destination**（park_item entry.destination = inbox 相对路径）。

    inbox 文件是 A2 校准包的唯一消费点（crossline-alignment §C 定案）；park_item
    仍是 Work 内「记住」承诺的载体。返回含 ``inbox_path``（workspace 相对路径）+
    park entry。``user_quote`` 是用户原话（compose_criticism 的 user_quote），
    记入 inbox 供消费方追溯判断来源。
    """
    item = f"{diff.kind.value}@{diff.criterion_ref or diff.dimension_ref}"
    reason = f"{_PARK_REASON}" + (f"（触发条件：{trigger}）" if trigger else "")

    # 1. park 先生成 item_id（inbox 文件名依赖它）。
    result = store.park_item(goal_id, item, reason, source="feedback")
    if not result.get("ok"):
        return result
    entry = result["entry"]
    item_id = entry["item_id"]
    inbox_rel = inbox_rel_path(item_id)
    inbox_abs = inbox_abs_path(store.workspace, item_id)

    # 2. 写 inbox（完整 diff payload）。写失败回滚 park——否则阈值反馈被记住
    # 却无消费点，A2 永远领不到。
    doc = {
        "inboxSchema": INBOX_SCHEMA,  # 跨线合同版本，消费方先校验再消费
        "item_id": item_id,
        "status": "parked",  # 与 park_item entry 同步：parked|consumed|archived
        "goal_id": goal_id,
        "trigger": trigger,
        "user_quote": user_quote or None,  # 空串 → null，消费方好判
        "parked_at": entry["parked_at"],
        "diff": diff.as_dict(),
    }
    try:
        write_inbox(inbox_abs, doc)
    except OSError as exc:
        rollback = store.remove_parking_item(
            goal_id, item_id, reason=f"inbox write failed: {exc}"
        )
        if not rollback.get("ok"):
            # 回滚自身失败（如 goal 文件被并发改动）→ 双错并报，绝不静默。
            return {
                "ok": False,
                "error": (
                    f"inbox write failed ({exc}) AND rollback failed "
                    f"({rollback.get('error')})"
                ),
                "rollback_ok": False,
            }
        return {"ok": False,
                "error": f"inbox write failed; park rolled back: {exc}"}

    # 3. 记 destination = inbox 相对路径（跨线/消费方定位用）。
    store.set_parking_destination(goal_id, item_id, inbox_rel)
    result["inbox_path"] = inbox_rel
    result["remembered_not_effective"] = _PARK_REASON
    return result


def consume_feedback_item(store: Any, goal_id: str, item_id: str,
                          destination: str) -> dict[str, Any]:
    """EXIT 1（消费，``unpark_item``）+ inbox status 同步回写 ``consumed``。

    消费点 = A2 校准包领走这条阈值反馈；park_item entry 走 goals 现成的
    unpark（记录去向），inbox 文件 status 同步，两处状态一致。"""
    result = store.unpark_item(goal_id, item_id, destination)
    if result.get("ok"):
        update_inbox_status(store.workspace, item_id, "consumed")
    return result


def archive_feedback_item(store: Any, goal_id: str, item_id: str,
                          reason: str) -> dict[str, Any]:
    """EXIT 2（归档，``archive_parking_item``）+ inbox status 同步回写 ``archived``。

    reason 必填（goals 现成硬要求）；inbox 文件 status 同步，两处状态一致。"""
    result = store.archive_parking_item(goal_id, item_id, reason)
    if result.get("ok"):
        update_inbox_status(store.workspace, item_id, "archived")
    return result


def activate_feedback_goal(
    store: Any,
    *,
    title: str,
    contract: dict[str, Any],
) -> dict[str, Any]:
    """A7 — 轻量确认 = 激活授权：新建 goal（DRAFT）并 activate（DRAFT→ACTIVE）。

    新建（不重开已 DONE 的 goal），激活由本次确认授权。返回新 goal_id 与激活结果。
    """
    created = store.create(title, contract)
    if not created.get("ok"):
        return created
    goal_id = created["goal"]["goal_id"]
    activated = store.activate(
        goal_id, note="feedback confirmation authorizes DRAFT→ACTIVE"
    )
    return {
        "ok": bool(activated.get("ok")),
        "goal_id": goal_id,
        "created": created,
        "activate": activated,
    }


def land_diff(
    *,
    core: Any,
    library: Any,
    asset_id: str,
    parent_version: str,
    title: str,
    axioms: list[dict[str, Any]],
    diff: AssetDiff,
    feedback_ref: str,
    out: str,
    highest_question: str = "",
    boundaries: Optional[list[str]] = None,
) -> dict[str, Any]:
    """A8 — 确认后落库：``create(version+1, derived_from=父版@旧版, type 保持 original)``
    + ``library.install``。新版本进库，``bump_version`` 算版本号。

    复用 T3-pre 的 diff 机制，不重复实现。「这版来自用户反馈」语义归
    ``provenance.context_ref``（本函数把 diff + 反馈坐标写进 context_ref）。
    """
    bump_kind = _bump_kind(diff)
    if bump_kind is None:
        return {
            "ok": False,
            "error": (
                f"diff kind {diff.kind.value} 不落本路径 — 判据删除/语义变更/调阈值 "
                "走治理（A2/人审）或 park_threshold_feedback"
            ),
        }
    new_version = core.bump_version(parent_version, bump_kind)
    derived_from = f"{asset_id}@{parent_version}"
    created = core.create(
        asset_id=asset_id,
        title=title,
        version=new_version,
        derived_from=derived_from,
        axioms=axioms,
        highest_question=highest_question,
        boundaries=boundaries or [],
        out=out,
    )
    if not created.get("ok"):
        return {"ok": False, "error": "create failed", "detail": created}
    installed = library.install(
        created["path"],
        source="feedback",
        provenance={
            "kind": "feedback",
            "context_ref": feedback_ref,
            "diff": diff.as_dict(),
        },
    )
    if not installed.get("ok"):
        return {"ok": False, "error": "install failed", "detail": installed}
    return {
        "ok": True,
        "version": new_version,
        "derived_from": derived_from,
        "path": created["path"],
        "validation": created["validation"],
        "entry": installed["entry"],
    }


def apply_feedback(
    confirmation: Confirmation,
    *,
    store: Any,
    goal_id: str,
    diff: AssetDiff,
    lander=None,
    redo_contract: Optional[dict[str, Any]] = None,
    redo_title: str = "",
) -> dict[str, Any]:
    """确认后的顶层入口：按用户选择串起 A6–A8。

    - ``ABORT``（算了）→ 零落库、零 park_item。
    - ``APPLY_ONLY``（只沉淀不重做）→ 仅 land_diff。
    - ``APPLY_AND_REDO``（生效并重做）→ land_diff + activate_feedback_goal。

    ``lander`` 是 ``functools.partial(land_diff, ...)`` 形式（资产参数已绑定），
    ``redo_contract``/``redo_title`` 是重做 goal 的 contract/title（仅 REDO 用）。
    """
    if confirmation is Confirmation.ABORT:
        return {"ok": True, "action": Confirmation.ABORT.value,
                "landed": False, "parked": False, "goal_activated": False}
    if confirmation is Confirmation.APPLY_ONLY:
        if lander is None:
            return {"ok": False, "error": "APPLY_ONLY needs a lander"}
        landed = lander()
        return {"ok": bool(landed.get("ok")), "action": Confirmation.APPLY_ONLY.value,
                "landed": landed, "parked": False, "goal_activated": False}
    # APPLY_AND_REDO
    if lander is None or redo_contract is None:
        return {"ok": False,
                "error": "APPLY_AND_REDO needs a lander and redo_contract"}
    landed = lander()
    if not landed.get("ok"):
        return {"ok": False, "action": Confirmation.APPLY_AND_REDO.value,
                "landed": landed, "parked": False, "goal_activated": False}
    activated = activate_feedback_goal(
        store, title=redo_title or "反馈重做", contract=redo_contract
    )
    return {"ok": bool(activated.get("ok")),
            "action": Confirmation.APPLY_AND_REDO.value,
            "landed": landed, "parked": False, "goal_activated": activated}

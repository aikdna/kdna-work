"""W-7 T3-A — 反馈即资产闭环（卫星无关）.

fixture 上端到端 + 负面对照。fixture 照卫星真实 payload 结构塑形（不 import 卫星）：

* ppt rubric — ``dimensions[].criteria[].{id,criterion,measurement}`` + ``anchors{"1".."5"}``
  （6 维），score 槽位 ``scores=[{ref,score,notes}]``，ref 二级「dim.criterion」。
* mp4 core — ``axioms[].{id,one_sentence,full_statement,criteria[],anchors{"1".."5"}}``
  （4 维），ref 扁平 axiom id（判据是 axiom 内 ``criteria[]`` 字符串，无子 id）。
* mp4 cases — ``[{id,facts,rubric_scores{dim:score},reasoning}]``，score 槽位
  ``rubric_scores`` 扁平 dim=axiom.id。

两粒度的中性投影在**测试内**完成（生产侧 projection 归 T3-B adapter，本包不写）。
"""

from __future__ import annotations

import functools
import json
from pathlib import Path

import pytest

from coworker.feedback import (
    CONFIRM_ABORT,
    CONFIRM_APPLY_ONLY,
    CONFIRM_APPLY_REDO,
    CONFIRM_OPTIONS,
    AssetDiff,
    Criticism,
    DiffKind,
    Relation,
    Route,
    activate_feedback_goal,
    apply_feedback,
    archive_feedback_item,
    classify,
    consume_feedback_item,
    detect_relation,
    land_diff,
    park_threshold_feedback,
    propose_diff,
    resolve_confirmation,
)
from coworker.goals.core import GoalStore
from coworker.perception import perception_tools
from coworker.providers import ProviderClient
from coworker.tools import kdna_core
from coworker.tools.kdna_library import KdnaLibrary


# --------------------------------------------------------------------------- #
# fixture — 卫星真实 payload 结构（照真实塑形，不 import 卫星）
# --------------------------------------------------------------------------- #

PPT_RUBRIC = {
    "asset_id": "ppt:aesthetic_judgment",
    "version": "0.1.0",
    "dimensions": [
        {
            "id": "visual-hierarchy",
            "criteria": [
                {"id": "viewport-fit",
                 "criterion": "关键信息完整落在视口内，不被裁切",
                 "measurement": "viewport overflow ratio"},
                {"id": "contrast",
                 "criterion": "文字与背景对比度达标，可清晰阅读",
                 "measurement": "WCAG contrast ratio"},
            ],
            "anchors": {"1": "严重溢出/不可读", "2": "部分越界", "3": "刚好达标",
                        "4": "留白舒适", "5": "层级极佳"},
        },
        {
            "id": "information-density",
            "criteria": [
                {"id": "text-load",
                 "criterion": "单页信息量适中，不堆砌",
                 "measurement": "text area fraction"},
            ],
            "anchors": {"1": "信息过载", "2": "偏密", "3": "适中", "4": "清爽",
                        "5": "精炼"},
        },
        {
            "id": "typography",
            "criteria": [
                {"id": "font-scale",
                 "criterion": "字号层级清晰，主次分明",
                 "measurement": "font-size hierarchy"},
            ],
            "anchors": {"1": "层级混乱", "2": "主次不清", "3": "基本清晰",
                        "4": "层级分明", "5": "排版精湛"},
        },
        {
            "id": "color-harmony",
            "criteria": [
                {"id": "palette-fit",
                 "criterion": "配色和谐，无刺眼撞色",
                 "measurement": "palette entropy"},
            ],
            "anchors": {"1": "刺眼撞色", "2": "不够和谐", "3": "协调", "4": "和谐",
                        "5": "高级质感"},
        },
        {
            "id": "narrative-flow",
            "criteria": [
                {"id": "page-transition",
                 "criterion": "页面衔接自然，逻辑连贯",
                 "measurement": "transition coherence"},
            ],
            "anchors": {"1": "生硬跳脱", "2": "略显生硬", "3": "衔接自然",
                        "4": "流畅", "5": "一气呵成"},
        },
        {
            "id": "visual-balance",
            "criteria": [
                {"id": "weight-distribution",
                 "criterion": "版面重心均衡，不头重脚轻",
                 "measurement": "visual weight balance"},
            ],
            "anchors": {"1": "重心失衡", "2": "略失衡", "3": "均衡", "4": "稳中有致",
                        "5": "布局精妙"},
        },
    ],
    "scores": [
        {"ref": "visual-hierarchy.viewport-fit", "score": 4, "notes": "视口内信息完整"},
        {"ref": "narrative-flow.page-transition", "score": 2, "notes": "转场略生硬"},
    ],
}

MP4_CORE = {
    "asset_id": "mp4:visual_judgment",
    "version": "0.1.0",
    "axioms": [
        {
            "id": "mvj_dynamic_richness",
            "one_sentence": "画面动态丰富，避免静止单调",
            "full_statement": "成片画面应保持动态丰富度，避免长时间静止或黑场……",
            "criteria": ["转场柔和", "画面有动势", "避免静止黑场"],
            "anchors": {"1": "全程静止", "2": "偏单调", "3": "动态适中",
                        "4": "丰富", "5": "极富动感"},
        },
        {
            "id": "mvj_narrative_clarity",
            "one_sentence": "叙事清晰，观众能跟上逻辑",
            "full_statement": "镜头语言应支撑叙事，观众无需回看即可跟上……",
            "criteria": ["逻辑连贯", "转场自然", "节奏恰当"],
            "anchors": {"1": "叙事混乱", "2": "略跳跃", "3": "清晰", "4": "流畅",
                        "5": "行云流水"},
        },
        {
            "id": "mvj_visual_quality",
            "one_sentence": "画面质量达标，无糊帧无噪点",
            "full_statement": "画面应清晰稳定，无模糊帧或明显噪点……",
            "criteria": ["清晰稳定", "无黑场", "曝光准确"],
            "anchors": {"1": "质量堪忧", "2": "有瑕疵", "3": "达标", "4": "精良",
                        "5": "电影级"},
        },
        {
            "id": "mvj_rhythm_pacing",
            "one_sentence": "节奏张弛有度，无拖沓",
            "full_statement": "剪辑节奏应张弛有度，避免拖沓或过速……",
            "criteria": ["节奏适中", "张弛有度", "无拖沓"],
            "anchors": {"1": "拖沓", "2": "偏慢", "3": "适中", "4": "得当",
                        "5": "精炼"},
        },
    ],
}

MP4_CASES = [
    {
        "id": "case-1",
        "facts": "开场黑场 9.7s，转场硬切……",
        "rubric_scores": {
            "mvj_dynamic_richness": 2,
            "mvj_narrative_clarity": 3,
            "mvj_visual_quality": 3,
            "mvj_rhythm_pacing": 4,
        },
        "reasoning": "黑场过长、转场硬切拖累动态丰富度与叙事清晰度。",
    },
]


# --------------------------------------------------------------------------- #
# 测试内中性投影（生产侧 projection 归 T3-B adapter）
# --------------------------------------------------------------------------- #

def ppt_neutral_criteria(rubric: dict) -> list[dict]:
    """ppt → 中性 existing_criteria：ref 二级「dim.criterion」。"""
    out = []
    for dim in rubric["dimensions"]:
        for crit in dim["criteria"]:
            out.append({"ref": f"{dim['id']}.{crit['id']}",
                        "statement": crit["criterion"]})
    return out


def mp4_neutral_criteria(core: dict) -> list[dict]:
    """mp4 → 中性 existing_criteria：ref 扁平 axiom.id。"""
    return [{"ref": ax["id"], "statement": ax["one_sentence"]}
            for ax in core["axioms"]]


PPT_CRITERIA = ppt_neutral_criteria(PPT_RUBRIC)
MP4_CRITERIA = mp4_neutral_criteria(MP4_CORE)


class FakeProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        from coworker.providers import AssistantTurn

        return AssistantTurn(text="", finish_reason="stop")

    def capabilities(self, model):
        from coworker.providers import ModelCapabilities

        return ModelCapabilities(vision=False, pdf=False)


def _criticism_tool(tmp_path):
    tools = perception_tools(
        provider=FakeProvider(), vision_model="", workspace=tmp_path
    )
    return next(t for t in tools if t.__name__ == "compose_criticism")


# --------------------------------------------------------------------------- #
# A1 — 中性 schema 字段/枚举与 §12 逐字一致
# --------------------------------------------------------------------------- #

def test_schema_enums_match_section12_verbatim():
    assert [r.value for r in Relation] == ["新增", "修改", "推翻"]
    assert [k.value for k in DiffKind] == [
        "add_criterion", "modify_criterion", "remove_criterion",
        "revise_anchors", "add_case", "adjust_threshold",
        "flip_threshold_status",
    ]


def test_criticism_as_dict_carries_all_fields():
    c = Criticism("visual-hierarchy", "visual-hierarchy.viewport-fit",
                  "关键信息不溢出视口", "e2", Relation.ADD)
    assert c.as_dict() == {
        "dimension_ref": "visual-hierarchy",
        "criterion_ref": "visual-hierarchy.viewport-fit",
        "statement": "关键信息不溢出视口",
        "evidence_ref": "e2",
        "relation": "新增",
    }


def test_asset_diff_as_dict_omits_null_status_migration():
    d = AssetDiff("ppt:aesthetic_judgment@0.1.0", DiffKind.ADD_CRITERION,
                  "narrative-flow", "narrative-flow.transition-softness",
                  {"statement": "转场应柔和"})
    # status_migration=None 时不产出该键（§12 预留，T3-B 对接 G3 用）。
    assert "status_migration" not in d.as_dict()
    assert d.as_dict()["kind"] == "add_criterion"


# --------------------------------------------------------------------------- #
# A4 — 判据冲突检测
# --------------------------------------------------------------------------- #

def test_detect_relation_new_when_ref_absent():
    r = detect_relation("narrative-flow.transition-softness",
                        existing_criteria=PPT_CRITERIA)
    assert r is Relation.ADD


def test_detect_relation_modify_when_ref_exists_same_direction():
    r = detect_relation("narrative-flow.page-transition",
                        existing_criteria=PPT_CRITERIA)
    assert r is Relation.MODIFY


def test_detect_relation_overturn_on_contradiction_regardless_of_ref():
    # 先后矛盾：先「太硬」建判据，后「太柔」contradicts 同一 ref → 推翻。
    r = detect_relation("narrative-flow.page-transition",
                        existing_criteria=PPT_CRITERIA,
                        contradicts_ref="narrative-flow.page-transition")
    assert r is Relation.OVERTURN


def test_detect_relation_overturn_even_if_ref_is_new():
    # 新 ref 但 contradicts 既有判据 → 推翻（不静默叠加成「新增」）。
    r = detect_relation("narrative-flow.transition-hardness",
                        existing_criteria=PPT_CRITERIA,
                        contradicts_ref="narrative-flow.page-transition")
    assert r is Relation.OVERTURN


def test_detect_relation_empty_criteria_is_add():
    assert detect_relation("any.ref", existing_criteria=[]) is Relation.ADD


# --------------------------------------------------------------------------- #
# A3 — 保守偏置分类器
# --------------------------------------------------------------------------- #

def _criticism(relation=Relation.ADD) -> Criticism:
    return Criticism("narrative-flow", "narrative-flow.transition-softness",
                     "转场应柔和", "scene 3→4", relation)


def test_classify_add_criterion_is_lightweight():
    assert classify(_criticism(), kind=DiffKind.ADD_CRITERION) is \
        Route.LIGHTWEIGHT_CONFIRM


def test_classify_revise_anchors_is_lightweight():
    assert classify(_criticism(Relation.MODIFY), kind=DiffKind.REVISE_ANCHORS) is \
        Route.LIGHTWEIGHT_CONFIRM


def test_classify_add_criterion_with_measure_is_advisory():
    assert classify(_criticism(), kind=DiffKind.ADD_CRITERION,
                    has_advisory_measure=True) is \
        Route.LIGHTWEIGHT_MEASURE_ADVISORY


def test_classify_adjust_threshold_is_park():
    assert classify(_criticism(), kind=DiffKind.ADJUST_THRESHOLD) is Route.PARK


def test_classify_flip_status_is_park():
    assert classify(_criticism(), kind=DiffKind.FLIP_THRESHOLD_STATUS) is Route.PARK


def test_classify_remove_criterion_is_park():
    assert classify(_criticism(Relation.MODIFY),
                    kind=DiffKind.REMOVE_CRITERION) is Route.PARK


def test_classify_overturn_is_park_never_lightweight():
    # 先后矛盾 → 推翻 → 不进轻量确认（不静默叠加）。
    assert classify(_criticism(Relation.OVERTURN),
                    kind=DiffKind.ADD_CRITERION) is Route.PARK


def test_classify_ambiguous_kind_is_park():
    # 分类模糊一律归调阈值档（保守偏置）。
    assert classify(_criticism(), kind=None) is Route.PARK
    assert classify(_criticism(), kind="totally-unrecognized") is Route.PARK
    assert classify(_criticism(), kind="") is Route.PARK


# --------------------------------------------------------------------------- #
# A5 — AssetDiff 提案 + question 确认
# --------------------------------------------------------------------------- #

def test_propose_diff_builds_asset_diff():
    diff = propose_diff(
        _criticism(),
        asset_ref="ppt:aesthetic_judgment@0.1.0",
        kind=DiffKind.ADD_CRITERION,
        payload={"statement": "转场应柔和",
                 "anchors": {"1": "生硬", "3": "自然", "5": "丝滑"}},
    )
    assert diff.asset_ref == "ppt:aesthetic_judgment@0.1.0"
    assert diff.kind is DiffKind.ADD_CRITERION
    assert diff.criterion_ref == "narrative-flow.transition-softness"
    assert diff.payload["anchors"]["5"] == "丝滑"


def test_confirm_options_are_exactly_three_verbatim():
    labels = [o["label"] for o in CONFIRM_OPTIONS]
    assert labels == [CONFIRM_APPLY_REDO, CONFIRM_APPLY_ONLY, CONFIRM_ABORT]


def test_resolve_confirmation_maps_all_three_and_defaults_abort():
    assert resolve_confirmation(CONFIRM_APPLY_REDO).value == "apply_and_redo"
    assert resolve_confirmation(CONFIRM_APPLY_ONLY).value == "apply_only"
    assert resolve_confirmation(CONFIRM_ABORT).value == "abort"
    assert resolve_confirmation("随便什么").value == "abort"


# --------------------------------------------------------------------------- #
# A2 — compose_criticism 编排工具（perception.py）
# --------------------------------------------------------------------------- #

def test_compose_criticism_produces_criticism_with_relation(tmp_path):
    tool = _criticism_tool(tmp_path)
    out = tool(
        dimension_ref="narrative-flow",
        criterion_ref="narrative-flow.transition-softness",
        statement="转场应柔和",
        evidence_ref="scene 3→4",
        user_quote="转场太生硬",
        rubric_text=json.dumps(PPT_RUBRIC, ensure_ascii=False),
        existing_criteria=PPT_CRITERIA,
    )
    assert out["ok"] is True
    assert out["criticism"]["relation"] == "新增"
    assert out["criticism"]["criterion_ref"] == "narrative-flow.transition-softness"


def test_compose_criticism_requires_mapping_fields(tmp_path):
    tool = _criticism_tool(tmp_path)
    out = tool(dimension_ref="", criterion_ref="", statement="",
               user_quote="转场太生硬")
    assert out["ok"] is False


def test_compose_criticism_two_granularity_refs(tmp_path):
    tool = _criticism_tool(tmp_path)
    # ppt 二级 ref
    ppt = tool(dimension_ref="visual-hierarchy",
               criterion_ref="visual-hierarchy.viewport-fit",
               statement="信息不溢出视口", evidence_ref="e2",
               existing_criteria=PPT_CRITERIA)
    assert ppt["criticism"]["relation"] == "修改"  # ref 已存在
    # mp4 扁平 axiom id
    mp4 = tool(dimension_ref="mvj_dynamic_richness",
               criterion_ref="mvj_dynamic_richness",
               statement="画面应有动势", evidence_ref="t=4.8s",
               existing_criteria=MP4_CRITERIA)
    assert mp4["criticism"]["relation"] == "修改"  # 扁平 ref 已存在


# --------------------------------------------------------------------------- #
# A6/A7/A8 — park_item / DRAFT→ACTIVE / diff 落库
# --------------------------------------------------------------------------- #

def _goal_store(tmp_path) -> GoalStore:
    return GoalStore(tmp_path)


def _make_parent_asset(tmp_path, asset_id="ppt:aesthetic_judgment",
                       version="0.1.0") -> str:
    out = tmp_path / f"parent-{asset_id.replace(':', '.')}.kdna"
    res = kdna_core.create(
        asset_id=asset_id,
        title="审美判断",
        version=version,
        axioms=[{"one_sentence": "关键信息不溢出视口",
                 "full_statement": "关键信息完整落在视口内。"}],
        highest_question="这页视觉质量如何?",
        boundaries=["不做内容事实判断"],
        out=str(out),
    )
    assert res.get("ok"), res
    return res["path"]


def test_park_threshold_feedback_lands_park_item(tmp_path):
    store = _goal_store(tmp_path)
    goal_id = store.create("PPT 生产", {
        "desired_end_state": "deck.pptx", "verification_evidence": "verify passed",
    })["goal"]["goal_id"]
    diff = propose_diff(
        _criticism(),
        asset_ref="ppt:aesthetic_judgment@0.1.0",
        kind=DiffKind.ADJUST_THRESHOLD,
        payload={"criterion_ref": "visual-hierarchy.contrast",
                 "threshold": 3.0},
    )
    result = park_threshold_feedback(
        store, goal_id, diff, trigger="A2 校准包", user_quote="转场太生硬")
    assert result["ok"] is True
    # 明示「记住≠生效」：已记下，需校准后生效。
    assert "已记下" in result["remembered_not_effective"]
    assert "需校准后生效" in result["remembered_not_effective"]
    parked = store.get(goal_id)["parking_lot"]
    assert len(parked) == 1
    assert parked[0]["status"] == "parked"
    assert "adjust_threshold" in parked[0]["item"]
    assert "A2 校准包" in parked[0]["reason"]

    # T3-A.5：完整 payload 落 inbox（当年只断言了 kind@ref 字符串，payload 未落盘）。
    item_id = parked[0]["item_id"]
    inbox_path = tmp_path / ".coworker" / "feedback-inbox" / f"{item_id}.json"
    assert inbox_path.is_file()
    doc = json.loads(inbox_path.read_text(encoding="utf-8"))
    assert doc["inboxSchema"] == "feedback-inbox@0.1.0"
    assert doc["status"] == "parked"
    assert doc["goal_id"] == goal_id
    assert doc["trigger"] == "A2 校准包"
    assert doc["user_quote"] == "转场太生硬"
    assert doc["item_id"] == item_id
    assert doc["parked_at"] == parked[0]["parked_at"]
    # 阈值数值终于被持久化——A2 校准包拿得到「调到多少」。
    assert doc["diff"]["kind"] == "adjust_threshold"
    assert doc["diff"]["payload"]["threshold"] == 3.0
    assert doc["diff"]["dimension_ref"] == "narrative-flow"
    assert doc["diff"]["criterion_ref"] == "narrative-flow.transition-softness"
    # park_item entry.destination 记 inbox 相对路径。
    assert parked[0]["destination"] == result["inbox_path"]
    assert result["inbox_path"] == f".coworker/feedback-inbox/{item_id}.json"


def _park_threshold(tmp_path, *, payload=None):
    store = _goal_store(tmp_path)
    goal_id = store.create("PPT 生产", {
        "desired_end_state": "deck.pptx", "verification_evidence": "verify passed",
    })["goal"]["goal_id"]
    diff = propose_diff(
        _criticism(),
        asset_ref="ppt:aesthetic_judgment@0.1.0",
        kind=DiffKind.ADJUST_THRESHOLD,
        payload=payload or {"criterion_ref": "visual-hierarchy.contrast",
                            "threshold": 3.0},
    )
    return store, goal_id, diff


def test_inbox_dir_auto_created(tmp_path):
    # 负面对照：workspace 无 .coworker/feedback-inbox（只有 goals/）→ 自动创建。
    store, goal_id, diff = _park_threshold(tmp_path)
    inbox_dir = tmp_path / ".coworker" / "feedback-inbox"
    assert not inbox_dir.exists()
    result = park_threshold_feedback(store, goal_id, diff)
    assert result["ok"] is True
    assert inbox_dir.is_dir()


def test_park_threshold_feedback_rolls_back_on_inbox_write_failure(
        tmp_path, monkeypatch):
    # 负面对照：inbox 写失败 → park 回滚，零残留（不产生无人领的 park_item）。
    import coworker.feedback.land as land

    def _boom(path, doc):
        raise OSError("disk full")

    monkeypatch.setattr(land, "write_inbox", _boom)
    store, goal_id, diff = _park_threshold(tmp_path)
    result = park_threshold_feedback(store, goal_id, diff)
    assert result["ok"] is False
    assert "rolled back" in result["error"]
    assert store.get(goal_id)["parking_lot"] == []
    assert not (tmp_path / ".coworker" / "feedback-inbox").exists()


def test_inbox_write_refuses_duplicate_item_id(tmp_path):
    # 负面对照：重复 item_id（碰撞）→ 响亮失败，不静默覆盖旧判断。
    from coworker.feedback.inbox import inbox_abs_path, write_inbox

    p = inbox_abs_path(tmp_path, "park-dup0001")
    write_inbox(p, {"item_id": "park-dup0001", "status": "parked"})
    with pytest.raises(FileExistsError):
        write_inbox(p, {"item_id": "park-dup0001", "status": "parked"})


def _read_inbox_status(tmp_path, item_id):
    p = tmp_path / ".coworker" / "feedback-inbox" / f"{item_id}.json"
    return json.loads(p.read_text(encoding="utf-8"))["status"]


def test_inbox_status_syncs_on_consume_and_archive(tmp_path):
    # status 同步：消费→consumed，归档→archived，与 park_item entry 一致。
    store = _goal_store(tmp_path)
    goal_id = store.create("PPT 生产", {
        "desired_end_state": "deck.pptx", "verification_evidence": "v",
    })["goal"]["goal_id"]
    diff = propose_diff(_criticism(), asset_ref="ppt:aesthetic_judgment@0.1.0",
                        kind=DiffKind.ADJUST_THRESHOLD,
                        payload={"threshold": 3.0})

    r1 = park_threshold_feedback(store, goal_id, diff)
    item1 = r1["entry"]["item_id"]
    assert _read_inbox_status(tmp_path, item1) == "parked"
    c = consume_feedback_item(store, goal_id, item1, "calib-batch-1")
    assert c["ok"] is True
    assert _read_inbox_status(tmp_path, item1) == "consumed"
    assert store.get(goal_id)["parking_lot"][0]["status"] == "consumed"

    r2 = park_threshold_feedback(store, goal_id, diff)
    item2 = r2["entry"]["item_id"]
    assert _read_inbox_status(tmp_path, item2) == "parked"
    a = archive_feedback_item(store, goal_id, item2, "团队不再校准此维")
    assert a["ok"] is True
    assert _read_inbox_status(tmp_path, item2) == "archived"
    assert store.get(goal_id)["parking_lot"][1]["status"] == "archived"


def test_inbox_status_sync_missing_file_is_false(tmp_path):
    from coworker.feedback.inbox import update_inbox_status

    assert update_inbox_status(tmp_path, "park-missing", "consumed") is False


def test_inbox_user_quote_empty_stored_as_null(tmp_path):
    # 消费方好判：user_quote 为空串 → inbox 存 null，非 ""。
    store, goal_id, diff = _park_threshold(tmp_path)
    result = park_threshold_feedback(store, goal_id, diff)
    item_id = result["entry"]["item_id"]
    doc = json.loads((tmp_path / ".coworker" / "feedback-inbox"
                      / f"{item_id}.json").read_text(encoding="utf-8"))
    assert doc["user_quote"] is None


def test_park_threshold_feedback_surfaces_rollback_failure(tmp_path, monkeypatch):
    # 回滚自身失败 → 双错并报，绝不静默（不假装已回滚）。
    store, goal_id, diff = _park_threshold(tmp_path)
    monkeypatch.setattr(store, "remove_parking_item",
                        lambda *a, **k: {"ok": False, "error": "goal gone"})

    def _boom(path, doc):
        raise OSError("disk full")

    import coworker.feedback.land as land
    monkeypatch.setattr(land, "write_inbox", _boom)
    result = park_threshold_feedback(store, goal_id, diff)
    assert result["ok"] is False
    assert result["rollback_ok"] is False
    assert "rollback failed" in result["error"]


def test_activate_feedback_goal_draft_to_active(tmp_path):
    store = _goal_store(tmp_path)
    result = activate_feedback_goal(
        store,
        title="反馈重做",
        contract={
            "desired_end_state": "deck.pptx 转场柔和",
            "verification_evidence": "verify-render passed",
            "steering_judgment": {
                "assets": [{"asset_id": "ppt:aesthetic_judgment",
                            "governs": "PPT 生产"}],
                "source": "feedback",
            },
        },
    )
    assert result["ok"] is True
    goal = store.get(result["goal_id"])
    # 新建 goal 已从 DRAFT 激活（state 离开 DRAFT，进入 ACTIVE 阶段）。
    assert goal["state"] != "DRAFT"
    assert goal["state"] in ("PLAN", "EXECUTE", "VERIFY", "REVIEW")
    assert goal["contract"]["steering_judgment"]["source"] == "feedback"


def test_land_diff_creates_new_version_derived_from_parent(tmp_path):
    lib = KdnaLibrary(tmp_path / "library")
    asset_id = "ppt:aesthetic_judgment"
    lib.install(_make_parent_asset(tmp_path, asset_id, "0.1.0"), source="test")

    diff = propose_diff(
        _criticism(),
        asset_ref=f"{asset_id}@0.1.0",
        kind=DiffKind.ADD_CRITERION,
        payload={"statement": "转场应柔和", "anchors": {"1": "生硬", "5": "丝滑"}},
    )
    result = land_diff(
        core=kdna_core,
        library=lib,
        asset_id=asset_id,
        parent_version="0.1.0",
        title="审美判断",
        axioms=[{"one_sentence": "转场应柔和",
                 "full_statement": "转场应柔和，避免生硬切换。"}],
        diff=diff,
        feedback_ref="转场太生硬",
        out=str(tmp_path / "v0.2.0.kdna"),
        highest_question="这页视觉质量如何?",
        boundaries=["不做内容事实判断"],
    )
    assert result["ok"] is True, result
    assert result["version"] == "0.2.0"  # 新增判据 = minor
    assert result["derived_from"] == f"{asset_id}@0.1.0"

    gates = result["validation"]["validation"]
    assert gates["overall_valid"] is True
    for gate in ("format_valid", "schema_valid", "payload_valid",
                 "checksums_valid", "load_contract_valid"):
        assert gates[gate] is True, (gate, gates)

    view = kdna_core.lineage(result["path"])
    assert view["lineage"]["type"] == "original"
    assert view["lineage"]["derived_from"] == f"{asset_id}@0.1.0"

    # 新版本 + 父版都在库中（多版本并存，index 与文件级均保留两个版本）。
    assert {e["version"] for e in lib.assets()
            if e["asset_id"] == asset_id} == {"0.1.0", "0.2.0"}
    files = {f.name for f in (lib.root / "assets").iterdir()}
    assert "ppt.aesthetic_judgment@0.1.0.kdna" in files
    assert "ppt.aesthetic_judgment@0.2.0.kdna" in files


def test_land_diff_refuses_threshold_kind(tmp_path):
    lib = KdnaLibrary(tmp_path / "library")
    diff = propose_diff(
        _criticism(),
        asset_ref="ppt:aesthetic_judgment@0.1.0",
        kind=DiffKind.ADJUST_THRESHOLD,
        payload={"threshold": 3.0},
    )
    result = land_diff(
        core=kdna_core, library=lib, asset_id="ppt:aesthetic_judgment",
        parent_version="0.1.0", title="T",
        axioms=[{"one_sentence": "x", "full_statement": "x"}],
        diff=diff, feedback_ref="r", out=str(tmp_path / "x.kdna"),
    )
    assert result["ok"] is False
    assert "治理" in result["error"]


# --------------------------------------------------------------------------- #
# 端到端 + 负面对照
# --------------------------------------------------------------------------- #

def _end_to_end(tmp_path, choice):
    """跑完整链路，返回 (criticism, route, diff, apply_result, lib, goal_store)。"""
    tool = _criticism_tool(tmp_path)
    lib = KdnaLibrary(tmp_path / "library")
    store = _goal_store(tmp_path)
    asset_id = "ppt:aesthetic_judgment"
    lib.install(_make_parent_asset(tmp_path, asset_id, "0.1.0"), source="test")

    criticism_out = tool(
        dimension_ref="narrative-flow",
        criterion_ref="narrative-flow.transition-softness",
        statement="转场应柔和",
        evidence_ref="scene 3→4",
        user_quote="转场太生硬",
        rubric_text=json.dumps(PPT_RUBRIC, ensure_ascii=False),
        existing_criteria=PPT_CRITERIA,
    )
    assert criticism_out["ok"] is True
    criticism = Criticism(**{
        "dimension_ref": criticism_out["criticism"]["dimension_ref"],
        "criterion_ref": criticism_out["criticism"]["criterion_ref"],
        "statement": criticism_out["criticism"]["statement"],
        "evidence_ref": criticism_out["criticism"]["evidence_ref"],
        "relation": Relation(criticism_out["criticism"]["relation"]),
    })
    route = classify(criticism, kind=DiffKind.ADD_CRITERION)
    diff = propose_diff(
        criticism, asset_ref=f"{asset_id}@0.1.0",
        kind=DiffKind.ADD_CRITERION,
        payload={"statement": "转场应柔和", "anchors": {"1": "生硬", "5": "丝滑"}},
    )

    lander = functools.partial(
        land_diff, core=kdna_core, library=lib, asset_id=asset_id,
        parent_version="0.1.0", title="审美判断",
        axioms=[{"one_sentence": "转场应柔和",
                 "full_statement": "转场应柔和，避免生硬切换。"}],
        diff=diff, feedback_ref="转场太生硬",
        out=str(tmp_path / f"v-next-{choice or 'none'}.kdna"),
        highest_question="这页视觉质量如何?",
        boundaries=["不做内容事实判断"],
    )
    redo_contract = {
        "desired_end_state": "deck.pptx 转场柔和",
        "verification_evidence": "verify-render passed",
        "steering_judgment": {
            "assets": [{"asset_id": asset_id, "governs": "PPT 生产"}],
            "source": "feedback",
        },
    }
    apply_result = apply_feedback(
        resolve_confirmation(choice), store=store, goal_id="goal-none",
        diff=diff, lander=lander, redo_contract=redo_contract,
        redo_title="反馈重做",
    )
    return criticism, route, diff, apply_result, lib, store


def test_end_to_end_apply_and_redo(tmp_path):
    criticism, route, diff, applied, lib, store = _end_to_end(
        tmp_path, CONFIRM_APPLY_REDO)
    # 「转场太生硬」 → Criticism(relation=新增)
    assert criticism.relation is Relation.ADD
    # 分类 = 新增判据 → 轻量确认
    assert route is Route.LIGHTWEIGHT_CONFIRM
    # AssetDiff(add_criterion)
    assert diff.kind is DiffKind.ADD_CRITERION
    # question 确认 [生效并重做] → 新版本进库
    assert applied["ok"] is True
    assert applied["action"] == "apply_and_redo"
    assert applied["landed"]["derived_from"] == "ppt:aesthetic_judgment@0.1.0"
    assert applied["goal_activated"]["goal_id"]
    versions = {e["version"] for e in lib.assets()
                if e["asset_id"] == "ppt:aesthetic_judgment"}
    assert "0.2.0" in versions


def test_end_to_end_apply_only_lands_without_goal(tmp_path):
    _, _, _, applied, lib, _ = _end_to_end(tmp_path, CONFIRM_APPLY_ONLY)
    assert applied["ok"] is True
    assert applied["action"] == "apply_only"
    assert applied["goal_activated"] is False
    versions = {e["version"] for e in lib.assets()
                if e["asset_id"] == "ppt:aesthetic_judgment"}
    assert "0.2.0" in versions


def test_negative_abort_zero_landing_zero_park(tmp_path):
    # 选 [算了] → 零落库、零 park_item
    lib = KdnaLibrary(tmp_path / "library")
    store = _goal_store(tmp_path)
    asset_id = "ppt:aesthetic_judgment"
    lib.install(_make_parent_asset(tmp_path, asset_id, "0.1.0"), source="test")
    goal_id = store.create("PPT 生产", {
        "desired_end_state": "deck.pptx", "verification_evidence": "v",
    })["goal"]["goal_id"]

    diff = propose_diff(_criticism(), asset_ref=f"{asset_id}@0.1.0",
                        kind=DiffKind.ADD_CRITERION)
    applied = apply_feedback(
        resolve_confirmation(CONFIRM_ABORT), store=store, goal_id=goal_id,
        diff=diff,
    )
    assert applied["ok"] is True
    assert applied["landed"] is False and applied["parked"] is False
    versions = {e["version"] for e in lib.assets()
                if e["asset_id"] == asset_id}
    assert versions == {"0.1.0"}  # 无 0.2.0
    assert store.get(goal_id)["parking_lot"] == []  # 零 park_item


def test_negative_not_confirmed_no_new_version(tmp_path):
    # 未确认（只 compose + classify + propose_diff，不 apply）→ 不产生新版本。
    tool = _criticism_tool(tmp_path)
    lib = KdnaLibrary(tmp_path / "library")
    asset_id = "ppt:aesthetic_judgment"
    lib.install(_make_parent_asset(tmp_path, asset_id, "0.1.0"), source="test")

    out = tool(dimension_ref="narrative-flow",
               criterion_ref="narrative-flow.transition-softness",
               statement="转场应柔和", evidence_ref="scene 3→4",
               user_quote="转场太生硬",
               existing_criteria=PPT_CRITERIA)
    criticism = Criticism(
        out["criticism"]["dimension_ref"], out["criticism"]["criterion_ref"],
        out["criticism"]["statement"], out["criticism"]["evidence_ref"],
        Relation(out["criticism"]["relation"]))
    route = classify(criticism, kind=DiffKind.ADD_CRITERION)
    diff = propose_diff(criticism, asset_ref=f"{asset_id}@0.1.0",
                        kind=DiffKind.ADD_CRITERION)
    assert route is Route.LIGHTWEIGHT_CONFIRM
    assert diff.kind is DiffKind.ADD_CRITERION

    versions = {e["version"] for e in lib.assets()
                if e["asset_id"] == asset_id}
    assert versions == {"0.1.0"}  # 未确认 = 未落库


def test_negative_conflict_overturn_not_silently_stacked(tmp_path):
    # 先「太硬」建判据 → 后「太柔」contradicts 同 ref → 推翻，不进轻量确认。
    tool = _criticism_tool(tmp_path)
    # 既有判据已含「转场应柔和」（先「太硬」落库后的状态）。
    criteria = [{"ref": "narrative-flow.transition-softness",
                 "statement": "转场应柔和"}] + PPT_CRITERIA
    out = tool(dimension_ref="narrative-flow",
               criterion_ref="narrative-flow.transition-softness",
               statement="转场应更硬朗", evidence_ref="scene 3→4",
               user_quote="转场太柔",
               existing_criteria=criteria,
               contradicts_ref="narrative-flow.transition-softness")
    assert out["criticism"]["relation"] == "推翻"
    criticism = Criticism(
        out["criticism"]["dimension_ref"], out["criticism"]["criterion_ref"],
        out["criticism"]["statement"], out["criticism"]["evidence_ref"],
        Relation(out["criticism"]["relation"]))
    # 推翻 → 不进轻量确认（不静默叠加成 add_criterion）。
    assert classify(criticism, kind=DiffKind.ADD_CRITERION) is Route.PARK


def test_negative_ambiguous_classification_parks(tmp_path):
    # 分类模糊 → 归调阈值档 → park_item，不进轻量确认。
    store = _goal_store(tmp_path)
    goal_id = store.create("PPT 生产", {
        "desired_end_state": "deck.pptx", "verification_evidence": "v",
    })["goal"]["goal_id"]
    criticism = _criticism()
    assert classify(criticism, kind=None) is Route.PARK
    diff = propose_diff(criticism, asset_ref="ppt:aesthetic_judgment@0.1.0",
                        kind=DiffKind.ADJUST_THRESHOLD,
                        payload={"threshold": 3.0})
    result = park_threshold_feedback(store, goal_id, diff)
    assert result["ok"] is True
    assert len(store.get(goal_id)["parking_lot"]) == 1

"""**W31 · 载荷演进宪法**（`scripts/check_payload_generations.py`）进测试套。

它把宪法门的三件事钉成 pytest：① **今天的载荷＝最新登记＝契约**（字段集合与枚举三方一致）；
② **只增不改**（旧代际登记过的字段/枚举值今天都还在）；③ **代际不许删**（`_decode` 每一代都还认）。
**负向**：把一个**旧字段改名**（只改喂给判据的"今天的形状"）⇒ 必红；把**一代从可读集合里删掉** ⇒ 必红；
登记里**删掉 v8**（出洞）⇒ 必红。三条都由脚本内置的负向对照再跑一遍（有牙证明）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import check_payload_generations as constitution  # noqa: E402


def test_w31_registry_registers_v8_and_v9_field_by_field():
    """① 代际登记：v8／v9 逐字段都在（并含来源与注释）。"""
    registry = constitution.load_registry()
    generations = {int(g["schema_version"]): g for g in registry["generations"]}
    assert set(generations) >= {8, 9}
    assert generations[8]["frozen_from"].endswith("@444b4c02")
    # v8 的字段集合逐字（从提交那一刻的契约抄下来）
    assert len(generations[8]["project_fields"]) == 34
    assert len(generations[8]["task_fields"]) == 17
    assert generations[8]["enums"]["project.status"] == ["active", "archived"]
    # v9 = v8 ＋ 4 个顶层字段 ＋ 1 个任务字段 ＋ 两个 enum 各 +paused
    assert set(generations[9]["project_fields"]) - set(generations[8]["project_fields"]) == {
        "revision", "paused_by", "paused_at", "paused_reason"}
    assert set(generations[9]["task_fields"]) - set(generations[8]["task_fields"]) == {"parallel_group"}
    assert set(generations[9]["enums"]["project.status"]) - set(generations[8]["enums"]["project.status"]) == {"paused"}
    assert set(generations[9]["enums"]["assignment.status"]) - set(generations[8]["enums"]["assignment.status"]) == {"paused"}
    assert registry["committed_since"] == 8


def test_w31_todays_payload_passes_and_the_two_negatives_have_teeth():
    """②③ 今天绿；三条负向必红（旧字段改名／删可读代际／登记出洞）。"""
    registry = constitution.load_registry()
    schema = constitution.schema_shape()
    live = constitution.live_shape()
    accepted = constitution.accepted_generations()
    assert constitution.check(registry, schema=schema, live=live, accepted=accepted) == []
    assert {8, 9} <= accepted, accepted                      # `_decode` 仍认 v8／v9

    # 负向 (a)：**改旧字段名** ⇒ R2 红
    renamed = json.loads(json.dumps(live))
    renamed["project_fields"] = sorted(
        "template_ref_renamed" if f == "template_ref" else f for f in renamed["project_fields"])
    problems = constitution.check(registry, schema=schema, live=renamed, accepted=accepted)
    assert any(p.startswith("R2") and "template_ref" in p for p in problems), problems

    # 负向 (b)：**删掉一代的可读性** ⇒ R3 红
    problems = constitution.check(registry, schema=schema, live=live, accepted=accepted - {8})
    assert any(p.startswith("R3") and "v8" in p for p in problems), problems

    # 负向 (c)：**登记里删掉 v8**（连带把自报起点往后挪）⇒ R3 红
    holed = json.loads(json.dumps(registry))
    holed["generations"] = [g for g in holed["generations"] if int(g["schema_version"]) != 8]
    holed["committed_since"] = 9
    problems = constitution.check(holed, schema=schema, live=live, accepted=accepted)
    assert any(p.startswith("R3") and ("空洞" in p or "起点" in p) for p in problems), problems

    # 脚本自带的负向对照三条都在（`main()` 每次都会跑）
    notes = constitution.negative_controls()
    assert len(notes) == 3 and all(note.startswith("✓ 负向对照") for note in notes), notes

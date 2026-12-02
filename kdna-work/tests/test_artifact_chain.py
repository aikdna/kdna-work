"""**W16 · 交付记录的链式封存**（顾问清单 §五 W16，2026-09-27）。

判据面＝**旁挂的链文件**（`<store.root>/<project_id>.artifacts.chain.jsonl`）：
① 真登记一件产物 ⇒ 链上多一条，且**第 n 条的 hash ＝ 第 n+1 条的 prev_hash**（本文件只有一条时，
   `prev_hash` 为空串）；
② **负向**：手工改一条记录的**正文** ⇒ 校验脚本**报红**；
③ **既有载荷形状不变**：`/v1/projects/{id}` 的 `project.artifacts[]` 字段集合**一字不差**
   （链只是旁挂文件，没给项目模型加字段）。
"""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from coworker.projects import CreatedBy
from coworker.projects.artifact_chain import chain_path_for, read_chain, verify_chain
from coworker.server import SessionManager, create_app


def _seeded(tmp_path: Path):
    manager = SessionManager(workspace=tmp_path, data_dir=tmp_path / ".coworker")
    service = manager.project_service()
    project = service.start_project("讲稿项目", goal="写好说明", workspace=str(tmp_path),
                                    created_by=CreatedBy.USER.value)
    service.plan_roles(project.id, [{"id": "script", "title": "撰写", "kind": "specialist"}])
    coordinator = service.store.get(project.id).coordinator_agent_id
    member = service.add_member(project.id, name="小王", role_id="script",
                                by=CreatedBy.USER.value)["agent"]
    task = service.dispatch(project.id, frm=coordinator, to=member.id, title="写第一章")["task"].id
    return manager, service, project, member, task


def test_w16_artifact_registration_is_chain_sealed(tmp_path):
    manager, service, project, member, task = _seeded(tmp_path)
    artifact_file = tmp_path / "out.md"
    artifact_file.write_text("hello", encoding="utf-8")
    service.report(project.id, task, agent_id=member.id, summary="done",
                   artifacts=[{"path": str(artifact_file), "kind": "text/markdown"},
                              {"path": str(artifact_file), "kind": "text/markdown"}])

    chain = chain_path_for(service.store.root, project.id)
    assert chain.exists(), "登记产物时应在**旁挂的链文件**里留一条记录"
    rows = read_chain(chain)
    assert len(rows) == 2
    assert rows[0]["prev_hash"] == ""                                  # 首行：创世
    assert rows[1]["prev_hash"] == rows[0]["hash"]                     # ① 第 n 条 hash ＝ 第 n+1 条 prev_hash
    assert verify_chain(chain) == []

    # ② **负向**：手工改一条记录的正文 ⇒ 校验必须报红
    rows[0]["path"] = str(tmp_path / "TAMPERED.md")
    chain.write_text("\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in rows) + "\n",
                     encoding="utf-8")
    problems = verify_chain(chain)
    assert problems and "被改过" in problems[0]

    # ③ **既有载荷形状不变**：artifacts 行的字段集合一字不差（链没有往项目模型里加字段）
    body = TestClient(create_app(manager)).get(f"/v1/projects/{project.id}").json()
    assert [set(a) for a in body["project"]["artifacts"]] == [
        {"id", "project_id", "path", "kind", "sha256", "task_id", "produced_by", "created_at",
         "source_session_id", "source_turn_id", "source_kind", "source_path"}] * 2


def test_w16_verify_also_proves_the_artifact_content(tmp_path):
    """**W16 的证明边界（第 32 回合，V2 独立重跑时指出）**：只验"记录之间的 hash 链"能证明**记录**被改过，
    **证明不了产物文件没被换** ⇒ `verify_chain` 现在**重算产物 sha256** 与登记值比对。
    **两条负向**：① 换掉产物内容（sha 变）⇒ 报红；② 文件不在 ⇒ 逐字报"产物文件不在：<路径>"。"""
    manager, service, project, member, task = _seeded(tmp_path)
    artifact_file = tmp_path / "out.md"
    artifact_file.write_text("hello", encoding="utf-8")
    service.report(project.id, task, agent_id=member.id, summary="done",
                   artifacts=[{"path": str(artifact_file), "kind": "text/markdown"}])
    chain = chain_path_for(service.store.root, project.id)
    assert verify_chain(chain) == []                                  # 原样：绿

    artifact_file.write_text("CHANGED", encoding="utf-8")              # ① 换内容 ⇒ sha 变
    problems = verify_chain(chain)
    assert problems and "产物内容与登记摘要不符" in problems[0]

    artifact_file.unlink()                                            # ② 文件不在 ⇒ 逐字
    assert verify_chain(chain) == [f"第 1 条：产物文件不在：{artifact_file}"]

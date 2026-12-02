"""End-to-end verification of semantic host evidence IDs (E1/E2) and deliverable review stacks.

Uses the real "读书会周六改周日" two-draft scenario (Draft 1 Saturday -> Draft 2 Sunday)
to verify:
1. Host-assigned E1/E2 short IDs + Markdown fenced JSON + structured `submit_review_report`
   tool calls link 6/6 criteria reliably (replacing opaque call_id copy failures).
2. Forged/nonexistent IDs like E99 remain strictly fail-closed (`unresolved_evidence`).
3. Five intermediate project records collapse into 1 clean pending deliverable with line diff.
4. Version-bound finalize (Draft 2) and rollback (to Draft 1) persist atomically and read
   back exact target bytes and decision metadata after cold reopen.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from coworker.assistant_project_review import (
    assessment,
    collect_review_evidence,
    contract_reminder,
)
from coworker.projects.review_evidence import (
    SUBMIT_REVIEW_REPORT_TOOL_NAME,
    submit_review_report_tool_schema,
)
from coworker.server import SessionManager
from coworker.server.project_deliverable_routes import register_project_deliverable_routes
from test_project_delivery import prepare, prepared_turn, source_check
from test_project_followups import claim, review_turn, source_case


DRAFT1_TEXT = (
    "# 社区读书会活动通知\n"
    "时间：本周六 14:00 - 16:00\n"
    "地点：社区图书馆二层阅览室\n"
    "主题：《极简沟通》共读交流\n"
    "报名方式：请于周四 18:00 前在群内接龙报名\n"
)

DRAFT2_TEXT = (
    "# 社区读书会活动通知\n"
    "时间：本周日 15:00 - 17:00\n"
    "地点：社区图书馆二层阅览室（另提供腾讯会议线上备用入口）\n"
    "主题：《极简沟通》共读交流\n"
    "报名方式：请于周四 18:00 前在群内接龙报名\n"
)

DRAFT3_TEXT = (
    "# 社区读书会活动通知\n"
    "时间：本周日 15:00 - 17:00\n"
    "地点：社区图书馆三层报告厅（另提供腾讯会议线上备用入口）\n"
    "主题：《极简沟通》共读交流\n"
    "报名方式：请于周五 12:00 前在群内接龙报名\n"
)

SIX_CRITERIA = [
    "时间已从周六更新为周日 15:00",
    "地点说明包含线下地址与线上备用入口",
    "保留读书会主题《极简沟通》",
    "写明报名方式与截止时间",
    "全文无残留的旧周六时间表述",
    "自动校验脚本确认文本不含旧日期",
]


def _reading_club_messages(draft_text: str, supplemental_text: str):
    """Simulate realistic opaque provider call IDs for reading draft, supplemental, and running script."""
    read_draft_id = "call_01_MUOyLpOAtpOTFvRVWgwe8480_read_draft"
    read_supp_id = "call_02_Xk9PqRmN7712AbCdEfGh_read_supp"
    run_check_id = "call_03_Zz7VwXy9910KlMnOpQr_run_check"
    messages = [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": read_draft_id,
                    "function": {"name": "read_file", "arguments": '{"path":"source/读书会通知.md"}'},
                },
                {
                    "id": read_supp_id,
                    "function": {"name": "read_file", "arguments": '{"path":"supplemental/改期要求.txt"}'},
                },
                {
                    "id": run_check_id,
                    "function": {
                        "name": "run_shell",
                        "arguments": '{"command":"python3 -c \\"assert \'周日 15:00\' in open(\'source/读书会通知.md\').read()\\""}',
                    },
                },
            ],
        },
        {
            "role": "tool",
            "tool_call_id": read_draft_id,
            "_display": {"tool_status": "ok"},
            "content": json.dumps({"content": draft_text}, ensure_ascii=False),
        },
        {
            "role": "tool",
            "tool_call_id": read_supp_id,
            "_display": {"tool_status": "ok"},
            "content": json.dumps({"content": supplemental_text}, ensure_ascii=False),
        },
        {
            "role": "tool",
            "tool_call_id": run_check_id,
            "_display": {"tool_status": "ok"},
            "content": json.dumps({"exit_code": 0, "output": "OK: Sunday 15:00 verified"}, ensure_ascii=False),
        },
    ]
    return messages, (read_draft_id, read_supp_id, run_check_id)


def _six_checks(evidence_map: list[list[str]]):
    return [
        {
            "criterion": SIX_CRITERIA[0],
            "method": "inspection",
            "expected": "时间写为本周日 15:00 - 17:00",
            "observed": "正文第 2 行明确写明「本周日 15:00 - 17:00」（含大括号说明 {已确认}）",
            "evidence_ids": evidence_map[0],
        },
        {
            "criterion": SIX_CRITERIA[1],
            "method": "inspection",
            "expected": "包含图书馆线下地址与线上腾讯会议入口",
            "observed": "第 3 行包含社区图书馆二层阅览室及腾讯会议线上备用入口",
            "evidence_ids": evidence_map[1],
        },
        {
            "criterion": SIX_CRITERIA[2],
            "method": "inspection",
            "expected": "保留主题《极简沟通》",
            "observed": "第 4 行保留主题《极简沟通》共读交流",
            "evidence_ids": evidence_map[2],
        },
        {
            "criterion": SIX_CRITERIA[3],
            "method": "inspection",
            "expected": "写明报名方式与截止时间",
            "observed": "第 5 行写明周四 18:00 前群内接龙报名",
            "evidence_ids": evidence_map[3],
        },
        {
            "criterion": SIX_CRITERIA[4],
            "method": "inspection",
            "expected": "不含周六旧时间",
            "observed": "对比改期要求确认无残留周六时间",
            "evidence_ids": evidence_map[4],
        },
        {
            "criterion": SIX_CRITERIA[5],
            "method": "execution",
            "expected": "校验命令退出码为 0",
            "observed": "脚本执行退出码 0，输出 OK: Sunday 15:00 verified",
            "evidence_ids": evidence_map[5],
        },
    ]


def test_short_evidence_ids_fenced_json_and_tool_call_achieve_full_six_of_six_verification(tmp_path):
    source = tmp_path / "source"
    supp = tmp_path / "supplemental"
    draft_bytes = DRAFT2_TEXT.encode("utf-8")
    supp_text = "改期要求：周六 14:00 改为周日 15:00，增加腾讯会议线上备用入口。"
    supp_bytes = supp_text.encode("utf-8")
    draft_sha = hashlib.sha256(draft_bytes).hexdigest()
    supp_sha = hashlib.sha256(supp_bytes).hexdigest()
    manifest = [{"path": "读书会通知.md", "bytes": len(draft_bytes), "sha256": draft_sha}]
    supp_manifest = [{"path": "改期要求.txt", "bytes": len(supp_bytes), "sha256": supp_sha}]
    messages, (read_draft_id, read_supp_id, run_check_id) = _reading_club_messages(DRAFT2_TEXT, supp_text)

    # Host automatically assigns E1, E2, E3 with authentic SHA-256 and bilingual summaries
    registry, reads, supp_reads, cmds, _ = collect_review_evidence(
        messages,
        source=source,
        manifest=manifest,
        supplemental_source=supp,
        supplemental_manifest=supp_manifest,
    )
    assert reads == ["读书会通知.md"]
    assert len(supp_reads) == 1
    assert len(cmds) == 1
    catalog = registry.to_catalog()
    assert [entry["short_id"] for entry in catalog] == ["E1", "E2", "E3"]
    assert catalog[0]["sha256"] == draft_sha
    assert catalog[0]["target_path"] == "读书会通知.md"
    assert catalog[1]["sha256"] == supp_sha
    assert catalog[2]["tool_name"] == "run_shell" and len(catalog[2]["sha256"]) == 64

    # 1. Markdown fenced JSON with explanatory prose + E1/E2/E3 short IDs -> 6/6 verified
    checks_short = _six_checks([["E1"], ["E1", "E2"], ["E1"], ["E1"], ["E1", "e2"], ["E3"]])
    fenced_reply = (
        "我已逐条复核新版《读书会通知.md》，同时核对了改期说明并执行校验脚本：\n\n"
        "```text\n附注：周六 14:00 已全部替换为周日 15:00\n```\n\n"
        "```json\n"
        + json.dumps({"verdict": "pass", "checks": checks_short, "findings": []}, ensure_ascii=False, indent=2)
        + "\n```\n\n以上结论供发起人定稿参考。"
    )
    fenced_result = assessment(
        fenced_reply,
        messages,
        source=source,
        manifest=manifest,
        criteria=SIX_CRITERIA,
        require_evidence=True,
        supplemental_source=supp,
        supplemental_manifest=supp_manifest,
    )
    assert fenced_result["evidence_linked"] is True, fenced_result
    assert fenced_result["verdict"] == "assessment_recorded", fenced_result
    assert fenced_result["link_reason"] is None
    assert fenced_result["submission_source"] == "fenced_json"
    assert len(fenced_result["checks"]) == 6
    assert fenced_result["evidence_short_ids"] == {
        "E1": read_draft_id,
        "E2": read_supp_id,
        "E3": run_check_id,
    }
    assert fenced_result["check_evidence_short_ids"] == [
        ["E1"], ["E1", "E2"], ["E1"], ["E1"], ["E1", "E2"], ["E3"],
    ]
    # Canonical check evidence_ids resolve to raw_call_id for lossless downstream compatibility
    assert fenced_result["checks"][0]["evidence_ids"] == [read_draft_id]
    assert fenced_result["checks"][5]["evidence_ids"] == [run_check_id]

    # 2. Structured `submit_review_report` tool call with pure natural-language final reply -> 6/6 verified
    tool_schema = submit_review_report_tool_schema()
    assert tool_schema["function"]["name"] == SUBMIT_REVIEW_REPORT_TOOL_NAME
    tool_messages = list(messages) + [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "call_submit_report_01",
                    "function": {
                        "name": SUBMIT_REVIEW_REPORT_TOOL_NAME,
                        "arguments": json.dumps(
                            {
                                "verdict": "pass",
                                "checks": checks_short,
                                "findings": ["场地座位上限建议在群公告补充"],
                            },
                            ensure_ascii=False,
                        ),
                    },
                }
            ],
        }
    ]
    tool_result = assessment(
        "已完成独立复核，6 项验收标准均已通过工具实证核验。",
        tool_messages,
        source=source,
        manifest=manifest,
        criteria=SIX_CRITERIA,
        require_evidence=True,
        supplemental_source=supp,
        supplemental_manifest=supp_manifest,
    )
    assert tool_result["evidence_linked"] is True, tool_result
    assert tool_result["verdict"] == "assessment_recorded", tool_result
    assert tool_result["submission_source"] == "tool_call"
    assert tool_result["findings"] == ["场地座位上限建议在群公告补充"]
    assert len(tool_result["checks"]) == 6

    # 3. Legacy raw call IDs and mixed short + raw IDs remain 100% lossless
    mixed_checks = _six_checks([
        [read_draft_id],
        ["E1", read_supp_id],
        [read_draft_id],
        ["E1"],
        ["E1", "E2"],
        [run_check_id],
    ])
    mixed_result = assessment(
        json.dumps({"verdict": "pass", "checks": mixed_checks, "findings": []}, ensure_ascii=False),
        messages,
        source=source,
        manifest=manifest,
        criteria=SIX_CRITERIA,
        require_evidence=True,
        supplemental_source=supp,
        supplemental_manifest=supp_manifest,
    )
    assert mixed_result["evidence_linked"] is True and mixed_result["verdict"] == "assessment_recorded"

    # 4. Contrast: prose description fails cleanly and reminder exposes E1/E2/E3 + raw call IDs
    prose_checks = _six_checks([["读取读书会通知.md"]] * 6)
    failed_old_style = assessment(
        json.dumps({"verdict": "pass", "checks": prose_checks, "findings": []}, ensure_ascii=False),
        messages,
        source=source,
        manifest=manifest,
        criteria=SIX_CRITERIA,
        require_evidence=True,
        supplemental_source=supp,
        supplemental_manifest=supp_manifest,
    )
    assert failed_old_style["evidence_linked"] is False
    assert failed_old_style["link_reason"] == "unresolved_evidence"
    reminder = contract_reminder(failed_old_style["evidence"], failed_old_style["link_reason"])
    assert "E1" in reminder and "E2" in reminder and "E3" in reminder
    assert f"- {read_draft_id}" in reminder


def test_forged_short_id_e99_remains_strictly_fail_closed(tmp_path):
    source = tmp_path / "source"
    draft_bytes = DRAFT2_TEXT.encode("utf-8")
    manifest = [{"path": "读书会通知.md", "bytes": len(draft_bytes), "sha256": hashlib.sha256(draft_bytes).hexdigest()}]
    messages, _ = _reading_club_messages(DRAFT2_TEXT, "")

    # Five real E1 citations + one forged E99 -> strictly fail-closed
    forged_checks = _six_checks([["E1"], ["E1"], ["E1"], ["E1"], ["E1"], ["E99"]])
    forged_text_result = assessment(
        "```json\n" + json.dumps({"verdict": "pass", "checks": forged_checks, "findings": []}, ensure_ascii=False) + "\n```",
        messages,
        source=source,
        manifest=manifest,
        criteria=SIX_CRITERIA,
        require_evidence=True,
    )
    assert forged_text_result["evidence_linked"] is False
    assert forged_text_result["verdict"] == "unverified"
    assert forged_text_result["link_reason"] == "unresolved_evidence"
    assert "E99" in forged_text_result["unresolved_evidence_ids"]

    # Forged E99 via structured tool call is equally fail-closed
    forged_tool_messages = list(messages) + [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "call_submit_forged",
                    "function": {
                        "name": SUBMIT_REVIEW_REPORT_TOOL_NAME,
                        "arguments": json.dumps(
                            {"verdict": "pass", "checks": forged_checks, "findings": []},
                            ensure_ascii=False,
                        ),
                    },
                }
            ],
        }
    ]
    forged_tool_result = assessment(
        "全部核验通过。",
        forged_tool_messages,
        source=source,
        manifest=manifest,
        criteria=SIX_CRITERIA,
        require_evidence=True,
    )
    assert forged_tool_result["evidence_linked"] is False
    assert forged_tool_result["verdict"] == "unverified"
    assert forged_tool_result["link_reason"] == "unresolved_evidence"
    assert "E99" in forged_tool_result["unresolved_evidence_ids"]

    # Non-positive E0 is also rejected
    zero_checks = _six_checks([["E0"], ["E1"], ["E1"], ["E1"], ["E1"], ["E3"]])
    zero_result = assessment(
        json.dumps({"verdict": "pass", "checks": zero_checks, "findings": []}, ensure_ascii=False),
        messages,
        source=source,
        manifest=manifest,
        criteria=SIX_CRITERIA,
        require_evidence=True,
    )
    assert zero_result["evidence_linked"] is False
    assert zero_result["link_reason"] == "unresolved_evidence"


def _register_named_draft(service, pid, task, filename: str, content: str, *, turn_hex: str):
    """Deliver a specific revision file onto a followup/revision task via real commit_delivery."""
    sid, current = claim(service, pid, task)
    workspace = Path(service.prepare_followup_execution(service.store.get(pid), current, sid))
    file_path = workspace / "work" / filename
    file_path.parent.mkdir(parents=True, exist_ok=True)
    raw = content.encode("utf-8")
    file_path.write_bytes(raw)
    report = workspace / "host-report.md"
    report.write_text(f"已提交 {filename}", encoding="utf-8")
    turn_id = turn_hex * 32
    turn = dict(
        project_id=pid,
        member_id=current.assignee,
        source_session_id=sid,
        source_turn_id=turn_id,
        source_kind="task_attempt",
        task_id=current.id,
        start_write_step=0,
        end_write_step=2,
        terminal_status="completed",
        state="completed",
        write_recording_failed=False,
        raw_final_text=f"[{filename}](artifact:work/{filename})",
        task_report=None,
    )
    writes = {
        "ok": True,
        "writes": [
            dict(
                session_id=sid,
                source_turn_id=turn_id,
                step=1,
                tool="write_file",
                path=f"work/{filename}",
                target=str(file_path),
                length=len(raw),
                sha256="sha256:" + hashlib.sha256(raw).hexdigest(),
            )
        ],
    }
    task_report = dict(
        summary=f"交付 {filename}",
        detail=turn["raw_final_text"],
        evidence={},
        artifact=dict(
            path=str(report),
            kind="text/markdown",
            sha256=hashlib.sha256(report.read_bytes()).hexdigest(),
        ),
    )
    prepared = prepared_turn(turn, prepare(turn, writes, workspace, task_report=task_report))
    res = service.commit_delivery(turn=prepared, source_check=source_check)
    assert res["status"] == "registered", res
    return sid


def _build_reading_club_project(tmp_path: Path):
    """Build a realistic 5-record '读书会周六改周日' project:
    1. Initial task (Draft 0 baseline from source_case) -> superseded by Draft 1 (Saturday)
    2. Revision 1: 读书会通知.md (Draft 1 - Saturday 14:00)
    3. Review 1 of Draft 1 (verified with E1)
    4. Revision 2: 读书会通知.md (Draft 2 - Sunday 15:00)
    5. Review 2 of Draft 2 (verified with E1 + submit_review_report)
    """
    service, pid, seed_task_id, args, workspace = source_case(tmp_path)
    project = service.store.get(pid)
    author = project.task(seed_task_id).report["author"]
    reviewer = args["assignee"]
    seed_artifact = next(a for a in project.artifacts if a.task_id == seed_task_id and Path(a.source_path).name == "out.md")

    # Draft 1: 读书会通知.md (Saturday 14:00)
    rev1_task = service.create_followup(
        pid,
        seed_task_id,
        kind="revision",
        request_id="reading-club-draft-1",
        source_attempt=project.task(seed_task_id).report["attempt"],
        source_report_sha256=service.source_report_digest(project.task(seed_task_id).report),
        artifact_ids=[seed_artifact.id],
        assignee=author,
        feedback="先输出周六版读书会通知",
    )["task"]
    _register_named_draft(service, pid, rev1_task, "读书会通知.md", DRAFT1_TEXT, turn_hex="1")

    project = service.store.get(pid)
    rev1 = project.task(rev1_task.id)
    draft1_art = next(a for a in project.artifacts if a.task_id == rev1.id and Path(a.source_path).name == "读书会通知.md")

    # Review 1 of Draft 1 using E1 short ID in fenced JSON
    review1_task = service.create_followup(
        pid,
        rev1.id,
        kind="review",
        request_id="reading-club-review-1",
        source_attempt=rev1.report["attempt"],
        source_report_sha256=service.source_report_digest(rev1.report),
        artifact_ids=[draft1_art.id],
        assignee=reviewer,
    )["task"]
    r1_sid, r1_cur = claim(service, pid, review1_task)
    r1_root = Path(service.prepare_followup_execution(service.store.get(pid), r1_cur, r1_sid))
    r1_rel = r1_cur.followup["source_manifest"][0]["path"]
    r1_msgs = [
        {"role": "assistant", "tool_calls": [{"id": "call_opaque_r1_read", "function": {"name": "read_file", "arguments": json.dumps({"path": f"source/{r1_rel}"})}}]},
        {"role": "tool", "tool_call_id": "call_opaque_r1_read", "_display": {"tool_status": "ok"}, "content": json.dumps({"content": DRAFT1_TEXT}, ensure_ascii=False)},
    ]
    r1_reply = "```json\n" + json.dumps({
        "verdict": "pass",
        "checks": [
            {"criterion": c, "method": "inspection", "expected": "核对周六通知", "observed": "已读取周六初稿", "evidence_ids": ["E1"]}
            for c in r1_cur.criteria
        ],
        "findings": [],
    }, ensure_ascii=False) + "\n```"
    r1_assessment = assessment(
        r1_reply,
        r1_msgs,
        source=r1_root / "source",
        manifest=r1_cur.followup["source_manifest"],
        criteria=r1_cur.criteria,
        require_evidence=True,
    )
    assert r1_assessment["evidence_linked"] is True and r1_assessment["verdict"] == "assessment_recorded"
    assert service.commit_delivery(
        turn=review_turn(service, pid, r1_cur, r1_root, r1_sid, r1_assessment),
        source_check=source_check,
    )["status"] == "registered"

    # Draft 2: 读书会通知.md (Sunday 15:00 — supersedes Draft 1!)
    rev2_task = service.create_followup(
        pid,
        rev1.id,
        kind="revision",
        request_id="reading-club-draft-2",
        source_attempt=rev1.report["attempt"],
        source_report_sha256=service.source_report_digest(rev1.report),
        artifact_ids=[draft1_art.id],
        assignee=author,
        feedback="读书会时间由周六 14:00 改为周日 15:00，并补充腾讯会议线上备用入口",
    )["task"]
    _register_named_draft(service, pid, rev2_task, "读书会通知.md", DRAFT2_TEXT, turn_hex="2")

    project = service.store.get(pid)
    rev2 = project.task(rev2_task.id)
    draft2_art = next(a for a in project.artifacts if a.task_id == rev2.id and Path(a.source_path).name == "读书会通知.md")

    # Review 2 of Draft 2 using structured `submit_review_report` tool call + E1 short ID
    review2_task = service.create_followup(
        pid,
        rev2.id,
        kind="review",
        request_id="reading-club-review-2",
        source_attempt=rev2.report["attempt"],
        source_report_sha256=service.source_report_digest(rev2.report),
        artifact_ids=[draft2_art.id],
        assignee=reviewer,
    )["task"]
    r2_sid, r2_cur = claim(service, pid, review2_task)
    r2_root = Path(service.prepare_followup_execution(service.store.get(pid), r2_cur, r2_sid))
    r2_rel = r2_cur.followup["source_manifest"][0]["path"]
    r2_msgs = [
        {"role": "assistant", "tool_calls": [{"id": "call_opaque_r2_read", "function": {"name": "read_file", "arguments": json.dumps({"path": f"source/{r2_rel}"})}}]},
        {"role": "tool", "tool_call_id": "call_opaque_r2_read", "_display": {"tool_status": "ok"}, "content": json.dumps({"content": DRAFT2_TEXT}, ensure_ascii=False)},
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "call_submit_r2",
                    "function": {
                        "name": SUBMIT_REVIEW_REPORT_TOOL_NAME,
                        "arguments": json.dumps({
                            "verdict": "pass",
                            "checks": [
                                {"criterion": c, "method": "inspection", "expected": "周日 15:00 且含线上入口", "observed": "新版已准确改为周日 15:00 并补充腾讯会议入口", "evidence_ids": ["E1"]}
                                for c in r2_cur.criteria
                            ],
                            "findings": [],
                        }, ensure_ascii=False),
                    },
                }
            ],
        },
    ]
    r2_assessment = assessment(
        "已完成新版读书会通知独立复核，周六改周日 15:00 及线上入口核验通过。",
        r2_msgs,
        source=r2_root / "source",
        manifest=r2_cur.followup["source_manifest"],
        criteria=r2_cur.criteria,
        require_evidence=True,
    )
    assert r2_assessment["evidence_linked"] is True and r2_assessment["verdict"] == "assessment_recorded"
    assert service.commit_delivery(
        turn=review_turn(service, pid, r2_cur, r2_root, r2_sid, r2_assessment),
        source_check=source_check,
    )["status"] == "registered"

    data_root = tmp_path / "desktop-data"
    shutil.copytree(service.store.root, data_root / "projects")
    return {
        "workspace": workspace,
        "data_root": data_root,
        "pid": pid,
        "author": author,
        "rev1_task_id": rev1.id,
        "rev2_task_id": rev2.id,
        "draft1_art_id": draft1_art.id,
        "draft2_art_id": draft2_art.id,
        "draft1_sha": draft1_art.sha256,
        "draft2_sha": draft2_art.sha256,
    }


def _make_deliverable_client(workspace: Path, data_root: Path) -> tuple[SessionManager, TestClient]:
    manager = SessionManager(workspace=workspace, data_dir=data_root)
    app = FastAPI()
    register_project_deliverable_routes(app, manager)
    return manager, TestClient(app)


def test_reading_club_five_records_collapse_into_one_clear_pending_deliverable_with_diff(tmp_path):
    case = _build_reading_club_project(tmp_path)
    manager, client = _make_deliverable_client(case["workspace"], case["data_root"])
    project = manager.project_service().store.get(case["pid"])
    # 5 reported tasks total (seed + draft 1 + review 1 + draft 2 + review 2)
    assert len([t for t in project.tasks if t.status == "reported"]) == 5

    resp = client.get(f"/v1/projects/{case['pid']}/deliverables")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True

    # Locate the "读书会通知.md" stack
    notice_stack = next(s for s in body["stacks"] if s["name"] == "读书会通知.md")
    assert notice_stack["revision_count"] == 2
    assert notice_stack["superseded_count"] == 1
    assert notice_stack["stack_status"] == "pending"
    assert notice_stack["needs_owner_decision"] is True

    draft1, draft2 = notice_stack["revisions"]
    assert draft1["draft_number"] == 1 and draft1["draft_label_zh"] == "第 1 稿"
    assert draft1["stack_role"] == "superseded" and draft1["collapsed_by_default"] is True
    assert draft1["is_latest_active"] is False
    assert draft2["draft_number"] == 2 and draft2["draft_label_zh"] == "第 2 稿"
    assert draft2["stack_role"] == "latest_active" and draft2["collapsed_by_default"] is False
    assert draft2["is_latest_active"] is True

    # Pending queue contains ONLY the latest active draft of 读书会通知.md (zero superseded / review noise)
    notice_pending = [item for item in body["pending_decisions"] if item["name"] == "读书会通知.md"]
    assert len(notice_pending) == 1
    assert notice_pending[0]["revision_id"] == case["draft2_art_id"]
    assert notice_pending[0]["draft_number"] == 2
    assert notice_pending[0]["evidence_linked"] is True
    assert body["collapsed_noise_count"] >= 4

    # Adjacent diff between Draft 1 (Saturday) and Draft 2 (Sunday)
    diff = draft2["diff_from_previous"]
    assert diff["available"] is True
    assert diff["added_lines"] == 2 and diff["removed_lines"] == 2
    assert "-时间：本周六 14:00 - 16:00" in diff["unified_diff"]
    assert "+时间：本周日 15:00 - 17:00" in diff["unified_diff"]
    assert "腾讯会议线上备用入口" in diff["unified_diff"]
    assert len(diff["hunks"]) == 1

    # Host-verified E1 evidence chip attached to Draft 2's review
    assert draft2["review"]["status"] == "assessment_recorded"
    assert draft2["review"]["evidence_linked"] is True
    assert draft2["review"]["evidence_catalog"][0]["short_id"] == "E1"
    assert draft2["review"]["evidence_catalog"][0]["sha256"] == case["draft2_sha"]

    # Dedicated diff endpoint returns identical structured diff
    diff_resp = client.get(
        f"/v1/projects/{case['pid']}/deliverables/{notice_stack['deliverable_id']}/diff",
        params={"from_revision_id": draft1["revision_id"], "to_revision_id": draft2["revision_id"]},
    )
    assert diff_resp.status_code == 200
    assert diff_resp.json()["diff"]["unified_diff"] == diff["unified_diff"]


def test_finalize_draft2_and_cold_reopen_preserves_exact_decision_and_bytes(tmp_path):
    case = _build_reading_club_project(tmp_path)
    _, client = _make_deliverable_client(case["workspace"], case["data_root"])
    body = client.get(f"/v1/projects/{case['pid']}/deliverables").json()
    notice_stack = next(s for s in body["stacks"] if s["name"] == "读书会通知.md")
    deliv_id = notice_stack["deliverable_id"]
    draft2 = notice_stack["active_revision"]
    decision_url = f"/v1/projects/{case['pid']}/deliverables/{deliv_id}/decision"
    project_file = case["data_root"] / "projects" / f"{case['pid']}.json"

    # Mismatched sha256 or attempt_id is strictly rejected (409) without modifying project.json
    before_bytes = project_file.read_bytes()
    bad_sha = client.post(
        decision_url,
        json={
            "action": "accept",
            "revision_id": draft2["revision_id"],
            "attempt_id": draft2["attempt_id"],
            "sha256": "0" * 64,
        },
    )
    assert bad_sha.status_code == 409 and bad_sha.json()["code"] == "project_deliverable_version_mismatch"
    assert project_file.read_bytes() == before_bytes

    # Finalize Draft 2 with exact version identity
    accept_resp = client.post(
        decision_url,
        json={
            "action": "accept",
            "revision_id": draft2["revision_id"],
            "attempt_id": draft2["attempt_id"],
            "sha256": draft2["sha256"],
            "feedback": "周日 15:00 与备用入口均确认无误，定稿发布。",
        },
    )
    assert accept_resp.status_code == 200, accept_resp.text
    accepted = accept_resp.json()
    assert accepted["ok"] is True and accepted["idempotent"] is False
    assert accepted["stack"]["stack_status"] == "accepted"
    assert accepted["stack"]["active_revision_id"] == case["draft2_art_id"]
    saved_bytes = project_file.read_bytes()

    # Exact duplicate request is idempotent and does not rewrite project.json
    dup_resp = client.post(
        decision_url,
        json={
            "action": "accept",
            "revision_id": draft2["revision_id"],
            "attempt_id": draft2["attempt_id"],
            "sha256": draft2["sha256"],
            "feedback": "周日 15:00 与备用入口均确认无误，定稿发布。",
        },
    )
    assert dup_resp.status_code == 200 and dup_resp.json()["idempotent"] is True
    assert project_file.read_bytes() == saved_bytes

    # Cold reopen with fresh SessionManager + TestClient
    cold_manager, cold_client = _make_deliverable_client(case["workspace"], case["data_root"])
    reopened = cold_client.get(f"/v1/projects/{case['pid']}/deliverables").json()
    reopened_stack = next(s for s in reopened["stacks"] if s["deliverable_id"] == deliv_id)
    assert reopened_stack["stack_status"] == "accepted"
    assert reopened_stack["needs_owner_decision"] is False
    assert reopened_stack["active_revision_id"] == case["draft2_art_id"]
    assert reopened_stack["active_sha256"] == case["draft2_sha"]
    assert reopened_stack["latest_decision"]["action"] == "accept"
    assert reopened_stack["latest_decision"]["feedback"] == "周日 15:00 与备用入口均确认无误，定稿发布。"
    assert not any(p["deliverable_id"] == deliv_id for p in reopened["pending_decisions"])

    # Cold-reopened verified bytes match Draft 2 byte-for-byte
    content = cold_manager.project_service().read_deliverable_revision(case["pid"], deliv_id, case["draft2_art_id"])
    assert content["bytes"] == DRAFT2_TEXT.encode("utf-8")
    assert content["sha256"] == case["draft2_sha"]


def test_rollback_to_draft1_and_cold_reopen_restores_exact_draft1_bytes_and_decision(tmp_path):
    case = _build_reading_club_project(tmp_path)
    _, client = _make_deliverable_client(case["workspace"], case["data_root"])
    body = client.get(f"/v1/projects/{case['pid']}/deliverables").json()
    notice_stack = next(s for s in body["stacks"] if s["name"] == "读书会通知.md")
    deliv_id = notice_stack["deliverable_id"]
    draft1, draft2 = notice_stack["revisions"]
    decision_url = f"/v1/projects/{case['pid']}/deliverables/{deliv_id}/decision"

    # Rolling back to the already-active version is refused
    same_resp = client.post(
        decision_url,
        json={
            "action": "rollback",
            "revision_id": draft2["revision_id"],
            "attempt_id": draft2["attempt_id"],
            "sha256": draft2["sha256"],
        },
    )
    assert same_resp.status_code == 409 and same_resp.json()["code"] == "project_deliverable_rollback_same_version"

    # Roll back strictly to Draft 1 (Saturday 14:00)
    rb_resp = client.post(
        decision_url,
        json={
            "action": "rollback",
            "revision_id": draft1["revision_id"],
            "attempt_id": draft1["attempt_id"],
            "sha256": draft1["sha256"],
            "feedback": "场馆周日临时闭馆，回退启用周六第 1 稿。",
        },
    )
    assert rb_resp.status_code == 200, rb_resp.text
    rb_body = rb_resp.json()
    assert rb_body["ok"] is True and rb_body["stack"]["stack_status"] == "rolled_back"
    assert rb_body["stack"]["active_revision_id"] == case["draft1_art_id"]
    assert rb_body["stack"]["active_sha256"] == case["draft1_sha"]
    assert rb_body["decision"]["from_revision_id"] == case["draft2_art_id"]

    # Cold reopen verifies rolled-back active revision, history preservation, and exact Draft 1 bytes
    cold_manager, cold_client = _make_deliverable_client(case["workspace"], case["data_root"])
    reopened = cold_client.get(f"/v1/projects/{case['pid']}/deliverables").json()
    reopened_stack = next(s for s in reopened["stacks"] if s["deliverable_id"] == deliv_id)
    assert reopened_stack["stack_status"] == "rolled_back"
    assert reopened_stack["active_revision_id"] == case["draft1_art_id"]
    assert reopened_stack["active_sha256"] == case["draft1_sha"]
    assert reopened_stack["active_draft_number"] == 1
    assert reopened_stack["active_revision"]["stack_role"] == "rolled_back_active"
    assert reopened_stack["latest_decision"]["action"] == "rollback"
    assert reopened_stack["latest_decision"]["from_revision_id"] == case["draft2_art_id"]
    assert reopened_stack["latest_decision"]["feedback"] == "场馆周日临时闭馆，回退启用周六第 1 稿。"
    # Draft 2 remains preserved in revision history (never erased)
    assert len(reopened_stack["revisions"]) == 2
    assert reopened_stack["revisions"][1]["stack_role"] == "superseded"

    content_resp = cold_client.get(
        f"/v1/projects/{case['pid']}/deliverables/{deliv_id}/revisions/{case['draft1_art_id']}/content"
    )
    assert content_resp.status_code == 200
    assert content_resp.json()["revision"]["text"] == DRAFT1_TEXT
    assert content_resp.json()["revision"]["sha256"] == case["draft1_sha"]
    raw_check = cold_manager.project_service().read_deliverable_revision(case["pid"], deliv_id, case["draft1_art_id"])
    assert raw_check["bytes"] == DRAFT1_TEXT.encode("utf-8")

    # Follow-up finalization on rolled-back Draft 1 also survives cold reopen cleanly
    final_d1 = cold_client.post(
        decision_url,
        json={
            "action": "accept",
            "revision_id": draft1["revision_id"],
            "attempt_id": draft1["attempt_id"],
            "sha256": draft1["sha256"],
            "feedback": "确认按周六第 1 稿定稿。",
        },
    )
    assert final_d1.status_code == 200 and final_d1.json()["stack"]["stack_status"] == "accepted"
    _, cold_client_2 = _make_deliverable_client(case["workspace"], case["data_root"])
    after_final = next(
        s for s in cold_client_2.get(f"/v1/projects/{case['pid']}/deliverables").json()["stacks"]
        if s["deliverable_id"] == deliv_id
    )
    assert after_final["stack_status"] == "accepted"
    assert after_final["active_revision_id"] == case["draft1_art_id"]
    assert after_final["active_sha256"] == case["draft1_sha"]


def test_return_requires_feedback_and_tampered_snapshot_is_refused(tmp_path):
    case = _build_reading_club_project(tmp_path)
    manager, client = _make_deliverable_client(case["workspace"], case["data_root"])
    body = client.get(f"/v1/projects/{case['pid']}/deliverables").json()
    notice_stack = next(s for s in body["stacks"] if s["name"] == "读书会通知.md")
    deliv_id = notice_stack["deliverable_id"]
    draft2 = notice_stack["active_revision"]
    decision_url = f"/v1/projects/{case['pid']}/deliverables/{deliv_id}/decision"

    # Returning without feedback is refused (400)
    empty_return = client.post(
        decision_url,
        json={
            "action": "return",
            "revision_id": draft2["revision_id"],
            "attempt_id": draft2["attempt_id"],
            "sha256": draft2["sha256"],
            "feedback": "   ",
        },
    )
    assert empty_return.status_code == 400 and empty_return.json()["code"] == "project_deliverable_feedback_required"

    # Tampering with frozen snapshot on disk causes strict 409 refusal before write
    project = manager.project_service().store.get(case["pid"])
    snap_path = Path(next(a.path for a in project.artifacts if a.id == case["draft2_art_id"]))
    snap_path.chmod(0o600)
    snap_path.write_text("tampered content", encoding="utf-8")
    tampered = client.post(
        decision_url,
        json={
            "action": "accept",
            "revision_id": draft2["revision_id"],
            "attempt_id": draft2["attempt_id"],
            "sha256": draft2["sha256"],
        },
    )
    assert tampered.status_code == 409 and tampered.json()["code"] == "project_deliverable_snapshot_changed"


def test_return_persists_across_reopen_and_subsequent_draft3_reopens_pending(tmp_path):
    case = _build_reading_club_project(tmp_path)
    manager, client = _make_deliverable_client(case["workspace"], case["data_root"])
    body = client.get(f"/v1/projects/{case['pid']}/deliverables").json()
    notice_stack = next(s for s in body["stacks"] if s["name"] == "读书会通知.md")
    deliv_id = notice_stack["deliverable_id"]
    draft2 = notice_stack["active_revision"]
    decision_url = f"/v1/projects/{case['pid']}/deliverables/{deliv_id}/decision"

    ret_resp = client.post(
        decision_url,
        json={
            "action": "return",
            "revision_id": draft2["revision_id"],
            "attempt_id": draft2["attempt_id"],
            "sha256": draft2["sha256"],
            "feedback": "请将地点改到三层报告厅，报名截止改至周五中午。",
        },
    )
    assert ret_resp.status_code == 200 and ret_resp.json()["stack"]["stack_status"] == "returned"

    # Cold reopen preserves returned status and feedback
    cold_manager, cold_client = _make_deliverable_client(case["workspace"], case["data_root"])
    reopened_stack = next(
        s for s in cold_client.get(f"/v1/projects/{case['pid']}/deliverables").json()["stacks"]
        if s["deliverable_id"] == deliv_id
    )
    assert reopened_stack["stack_status"] == "returned"
    assert reopened_stack["needs_owner_decision"] is False
    assert reopened_stack["latest_decision"]["feedback"] == "请将地点改到三层报告厅，报名截止改至周五中午。"

    # Deliver Draft 3 (superseding Draft 2) -> Draft 3 becomes latest_active & pending
    service = cold_manager.project_service()
    project = service.store.get(case["pid"])
    rev2 = project.task(case["rev2_task_id"])
    rev3_task = service.create_followup(
        case["pid"],
        rev2.id,
        kind="revision",
        request_id="reading-club-draft-3",
        source_attempt=rev2.report["attempt"],
        source_report_sha256=service.source_report_digest(rev2.report),
        artifact_ids=[case["draft2_art_id"]],
        assignee=case["author"],
        feedback="改到三层报告厅并延期报名至周五中午",
    )["task"]
    _register_named_draft(service, case["pid"], rev3_task, "读书会通知.md", DRAFT3_TEXT, turn_hex="3")

    after_draft3 = next(
        s for s in cold_client.get(f"/v1/projects/{case['pid']}/deliverables").json()["stacks"]
        if s["deliverable_id"] == deliv_id
    )
    assert after_draft3["revision_count"] == 3
    assert after_draft3["superseded_count"] == 2
    assert after_draft3["stack_status"] == "pending"
    assert after_draft3["needs_owner_decision"] is True
    assert after_draft3["active_draft_number"] == 3
    assert after_draft3["revisions"][2]["diff_from_previous"]["available"] is True
    assert "+地点：社区图书馆三层报告厅" in after_draft3["revisions"][2]["diff_from_previous"]["unified_diff"]


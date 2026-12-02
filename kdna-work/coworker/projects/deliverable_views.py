"""Deliverable version stacks, unified line diffs, and version-bound owner decisions.

Provides pure, side-effect-free projections over a Project snapshot that aggregate
multi-round deliveries of the same deliverable into an ordered revision stack
(Draft 1 / Draft 2 / Draft 3 ...), compute unified line-level diffs between adjacent
revisions, attach host-verified semantic review evidence (E1, E2, ...), fold
superseded/intermediate noise out of the owner's pending decision list, and persist
strictly version-bound accept / return / rollback decisions with SHA-256 verification.
"""
from __future__ import annotations

import difflib
import hashlib
import re
from collections import defaultdict
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, ContextManager, Optional

from .delivery import DeliveryError, read_checked_snapshot
from .models import MessageEvent, MessageKind, ProjectError, ProjectStatus, Visibility
from .owner_delivery import _assistant_drafts, _bound_assistant_review, owner_deliveries
from .review_evidence import ReviewEvidenceRegistry

if TYPE_CHECKING:
    from .models import Project
    from .service import ProjectService

DECISION_REF_KEY = "deliverable_revision_decision"
DECISION_ACTIONS = ("accept", "return", "rollback")
MAX_DIFF_BYTES = 1024 * 1024
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def deliverable_id_for(project_id: str, group_key: str) -> str:
    """Stable, deterministic identifier for a deliverable stack within a project."""
    digest = hashlib.sha256(f"{project_id}:{group_key}".encode("utf-8")).hexdigest()[:16]
    return f"d-{digest}"


def _group_key_for_row(row: dict[str, Any]) -> str:
    draft = row.get("draft")
    if isinstance(draft, dict) and isinstance(draft.get("path"), str) and draft["path"].strip():
        return draft["path"].strip()
    return str(row.get("name") or row.get("artifact_id") or "").strip()


def compute_text_diff(
    previous_text: str,
    current_text: str,
    *,
    from_label_zh: str,
    to_label_zh: str,
    from_label_en: str,
    to_label_en: str,
    from_revision_id: str = "",
    to_revision_id: str = "",
    from_draft_number: int = 0,
    to_draft_number: int = 0,
    from_sha256: str = "",
    to_sha256: str = "",
    context_lines: int = 3,
) -> dict[str, Any]:
    """Compute a unified line-level diff and structured hunks between two text revisions."""
    old_lines = previous_text.splitlines()
    new_lines = current_text.splitlines()
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    added = 0
    removed = 0
    unchanged = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            unchanged += i2 - i1
        elif tag == "insert":
            added += j2 - j1
        elif tag == "delete":
            removed += i2 - i1
        elif tag == "replace":
            removed += i2 - i1
            added += j2 - j1

    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=from_label_zh,
            tofile=to_label_zh,
            n=context_lines,
            lineterm="",
        )
    )
    unified_diff = "\n".join(diff_lines)
    hunks: list[dict[str, Any]] = []
    current_hunk: Optional[dict[str, Any]] = None
    old_line_no = 0
    new_line_no = 0
    for raw_line in diff_lines:
        if raw_line.startswith(("--- ", "+++ ")):
            continue
        match = _HUNK_HEADER_RE.match(raw_line)
        if match:
            old_start = int(match.group(1))
            old_count = int(match.group(2)) if match.group(2) is not None else 1
            new_start = int(match.group(3))
            new_count = int(match.group(4)) if match.group(4) is not None else 1
            old_line_no = old_start
            new_line_no = new_start
            current_hunk = {
                "header": raw_line,
                "old_start": old_start,
                "old_count": old_count,
                "new_start": new_start,
                "new_count": new_count,
                "lines": [],
            }
            hunks.append(current_hunk)
            continue
        if current_hunk is None:
            continue
        if raw_line.startswith("+"):
            current_hunk["lines"].append({
                "kind": "add",
                "old_line": None,
                "new_line": new_line_no,
                "text": raw_line[1:],
            })
            new_line_no += 1
        elif raw_line.startswith("-"):
            current_hunk["lines"].append({
                "kind": "remove",
                "old_line": old_line_no,
                "new_line": None,
                "text": raw_line[1:],
            })
            old_line_no += 1
        elif raw_line.startswith(" "):
            current_hunk["lines"].append({
                "kind": "context",
                "old_line": old_line_no,
                "new_line": new_line_no,
                "text": raw_line[1:],
            })
            old_line_no += 1
            new_line_no += 1

    if added == 0 and removed == 0:
        summary_zh = f"与{from_label_zh}正文完全一致"
        summary_en = f"Identical to {from_label_en}"
        reason = "identical"
    else:
        summary_zh = f"较{from_label_zh}新增 {added} 行、删除 {removed} 行"
        summary_en = f"+{added} / -{removed} lines vs {from_label_en}"
        reason = ""

    return {
        "available": True,
        "reason": reason,
        "from_revision_id": from_revision_id,
        "to_revision_id": to_revision_id,
        "from_draft_number": from_draft_number,
        "to_draft_number": to_draft_number,
        "from_label_zh": from_label_zh,
        "to_label_zh": to_label_zh,
        "from_label_en": from_label_en,
        "to_label_en": to_label_en,
        "from_sha256": from_sha256,
        "to_sha256": to_sha256,
        "added_lines": added,
        "removed_lines": removed,
        "unchanged_lines": unchanged,
        "unified_diff": unified_diff,
        "hunks": hunks,
        "summary_zh": summary_zh,
        "summary_en": summary_en,
    }


def _unavailable_diff(
    reason: str,
    *,
    from_revision_id: str = "",
    to_revision_id: str = "",
    from_draft_number: int = 0,
    to_draft_number: int = 0,
    from_sha256: str = "",
    to_sha256: str = "",
) -> dict[str, Any]:
    messages = {
        "initial_draft": ("首稿（无上一稿对比）", "Initial draft (no previous revision)"),
        "binary": ("二进制文件不支持文本行级对比", "Binary file; line diff unavailable"),
        "too_large": ("文件超过行级对比上限（1 MB）", "File exceeds line diff limit (1 MB)"),
        "unavailable": ("暂时无法读取校验快照进行对比", "Verified snapshot unavailable for diff"),
    }
    zh, en = messages.get(reason, ("无法生成对比", "Diff unavailable"))
    return {
        "available": False,
        "reason": reason,
        "from_revision_id": from_revision_id,
        "to_revision_id": to_revision_id,
        "from_draft_number": from_draft_number,
        "to_draft_number": to_draft_number,
        "from_label_zh": f"第 {from_draft_number} 稿" if from_draft_number > 0 else "",
        "to_label_zh": f"第 {to_draft_number} 稿" if to_draft_number > 0 else "",
        "from_label_en": f"Draft {from_draft_number}" if from_draft_number > 0 else "",
        "to_label_en": f"Draft {to_draft_number}" if to_draft_number > 0 else "",
        "from_sha256": from_sha256,
        "to_sha256": to_sha256,
        "added_lines": 0,
        "removed_lines": 0,
        "unchanged_lines": 0,
        "unified_diff": "",
        "hunks": [],
        "summary_zh": zh,
        "summary_en": en,
    }


def _read_verified_revision_bytes(
    service: "ProjectService",
    project: "Project",
    row: dict[str, Any],
    assistant_drafts_by_key: dict[tuple[str, str], Any],
) -> tuple[Optional[bytes], str]:
    """Read immutable verified bytes for a revision without falling back to live workspace."""
    key = (row["artifact_id"], row["attempt"])
    if project.assistant_origin is not None:
        draft = assistant_drafts_by_key.get(key)
        if draft is None:
            return None, "unavailable"
        try:
            raw = draft.read()
        except (DeliveryError, OSError):
            return None, "unavailable"
        if hashlib.sha256(raw).hexdigest() != row["artifact_sha256"]:
            return None, "unavailable"
        return raw, ""

    matches = [
        artifact for artifact in project.artifacts
        if artifact.id == row["artifact_id"]
        and artifact.sha256 == row["artifact_sha256"]
        and artifact.task_id == row["task_id"]
    ]
    if len(matches) != 1:
        return None, "unavailable"
    artifact = matches[0]
    snapshot_path = Path(artifact.path)
    try:
        raw = read_checked_snapshot(
            snapshot_path,
            sha256=artifact.sha256,
            readable_roots=(snapshot_path.parent,),
        )
    except (DeliveryError, OSError, ValueError):
        return None, "unavailable"
    return raw, ""


def _decode_diffable_text(raw: Optional[bytes], error_reason: str) -> tuple[Optional[str], str]:
    if raw is None:
        return None, error_reason or "unavailable"
    if len(raw) > MAX_DIFF_BYTES:
        return None, "too_large"
    if b"\x00" in raw:
        return None, "binary"
    try:
        return raw.decode("utf-8"), ""
    except UnicodeDecodeError:
        return None, "binary"


def _review_record_for_row(project: "Project", row: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Find the host-recorded independent review dict bound to this exact revision."""
    if project.assistant_origin is not None:
        task = project.task(row["task_id"])
        if task is None:
            return None
        reviewer_session = (row.get("review") or {}).get("reviewer_session")
        for run in task.runs:
            if run.get("purpose") == "review" and run.get("review_of") == row["attempt"]:
                if reviewer_session and run.get("session_id") != reviewer_session:
                    continue
                bound = _bound_assistant_review(project, task, row["attempt"], run)
                if bound is not None:
                    return bound
        return None

    review_task_id = (row.get("review") or {}).get("task_id")
    candidates = []
    for task in project.tasks:
        binding = task.followup or {}
        if binding.get("kind") != "review":
            continue
        if (binding.get("source_task_id") != row["task_id"]
                or binding.get("source_attempt") != row["attempt"]
                or binding.get("source_report_sha256") != row["report_sha256"]):
            continue
        if not any(
            entry.get("artifact_id") == row["artifact_id"] and entry.get("sha256") == row["artifact_sha256"]
            for entry in binding.get("source_manifest") or []
        ):
            continue
        if review_task_id and task.id == review_task_id:
            candidates.insert(0, task)
        else:
            candidates.append(task)
    for review_task in candidates:
        attempt_sid = (review_task.report or {}).get("attempt")
        for run in review_task.runs:
            if run.get("session_id") == attempt_sid and isinstance(run.get("review"), dict):
                return run["review"]
        if isinstance(review_task.review, dict) and review_task.review:
            return review_task.review
    return None


def _project_review_detail(project: "Project", row: dict[str, Any]) -> dict[str, Any]:
    """Attach structured review summary and E1/E2 host evidence catalog to a revision."""
    base_review = dict(row.get("review") or {"status": "not_reviewed"})
    record = _review_record_for_row(project, row)
    if not isinstance(record, dict):
        return {
            "status": base_review.get("status", "not_reviewed"),
            "evidence_linked": False,
            "reviewer_name": str(base_review.get("reviewer_name") or ""),
            "reviewer_session": str(base_review.get("reviewer_session") or ""),
            "review_task_id": str(base_review.get("task_id") or ""),
            "verdict": "",
            "link_reason": None,
            "link_reason_text": "",
            "verified_check_count": 0,
            "total_check_count": 0,
            "checks": [],
            "findings": [],
            "evidence_catalog": [],
        }

    raw_catalog = record.get("evidence_catalog")
    if isinstance(raw_catalog, list) and raw_catalog and all(isinstance(x, dict) and x.get("short_id") for x in raw_catalog):
        evidence_catalog = [dict(x) for x in raw_catalog]
    else:
        evidence_catalog = ReviewEvidenceRegistry.from_evidence_dict(record.get("evidence")).to_catalog()

    raw_to_short = {
        str(entry["raw_call_id"]): str(entry["short_id"])
        for entry in evidence_catalog
        if entry.get("raw_call_id") and entry.get("short_id")
    }
    short_set = {str(entry["short_id"]) for entry in evidence_catalog if entry.get("short_id")}

    enriched_checks: list[dict[str, Any]] = []
    verified_check_count = 0
    raw_checks = record.get("checks") if isinstance(record.get("checks"), list) else []
    for check in raw_checks:
        if not isinstance(check, dict):
            continue
        evidence_ids = [str(eid) for eid in (check.get("evidence_ids") or []) if isinstance(eid, str)]
        short_ids: list[str] = []
        all_resolved = bool(evidence_ids)
        for eid in evidence_ids:
            if eid in raw_to_short:
                short_ids.append(raw_to_short[eid])
            elif eid.upper() in short_set:
                short_ids.append(eid.upper())
            else:
                all_resolved = False
        if all_resolved and record.get("evidence_linked") is True:
            verified_check_count += 1
        enriched_checks.append({
            "criterion": str(check.get("criterion") or ""),
            "method": str(check.get("method") or "inspection"),
            "expected": str(check.get("expected") or ""),
            "observed": str(check.get("observed") or ""),
            "evidence_ids": evidence_ids,
            "evidence_short_ids": short_ids,
            "verified": bool(all_resolved and record.get("evidence_linked") is True),
        })

    return {
        "status": base_review.get("status", "not_reviewed"),
        "evidence_linked": bool(record.get("evidence_linked") is True),
        "reviewer_name": str(base_review.get("reviewer_name") or record.get("reviewer_name") or ""),
        "reviewer_session": str(base_review.get("reviewer_session") or record.get("reviewer_session") or ""),
        "review_task_id": str(base_review.get("task_id") or record.get("review_task_id") or ""),
        "verdict": str(record.get("verdict") or ""),
        "link_reason": record.get("link_reason"),
        "link_reason_text": str(record.get("link_reason_text") or ""),
        "verified_check_count": verified_check_count,
        "total_check_count": len(enriched_checks),
        "checks": enriched_checks,
        "findings": [str(f) for f in (record.get("findings") or []) if isinstance(f, str)],
        "evidence_catalog": evidence_catalog,
    }


def _deliverable_decision_events(project: "Project") -> list[dict[str, Any]]:
    """Collect both deliverable-stack decisions and legacy owner-delivery decisions in seq order."""
    events: list[dict[str, Any]] = []
    for message in sorted(project.messages, key=lambda m: (m.seq, m.at, m.id)):
        if message.kind != MessageKind.REVIEW.value or message.frm != "user":
            continue
        refs = message.refs if isinstance(message.refs, dict) else {}
        new_decision = refs.get(DECISION_REF_KEY)
        if (isinstance(new_decision, dict)
                and new_decision.get("action") in DECISION_ACTIONS
                and isinstance(new_decision.get("deliverable_id"), str)
                and isinstance(new_decision.get("revision_id"), str)
                and isinstance(new_decision.get("attempt_id"), str)
                and isinstance(new_decision.get("sha256"), str)):
            events.append({
                "id": message.id,
                "seq": message.seq,
                "at": message.at,
                "source": "deliverable_decision",
                "deliverable_id": new_decision["deliverable_id"],
                "action": new_decision["action"],
                "revision_id": new_decision["revision_id"],
                "attempt_id": new_decision["attempt_id"],
                "sha256": new_decision["sha256"],
                "task_id": str(new_decision.get("task_id") or ""),
                "draft_number": int(new_decision.get("draft_number") or 0),
                "feedback": str(new_decision.get("feedback") or ""),
                "from_revision_id": str(new_decision.get("from_revision_id") or ""),
                "from_sha256": str(new_decision.get("from_sha256") or ""),
                "stack_latest_revision_id": str(new_decision.get("stack_latest_revision_id") or ""),
                "decided_by": "user",
            })
            continue

        legacy = refs.get("owner_delivery_decision")
        if (isinstance(legacy, dict)
                and legacy.get("verdict") in {"accept", "return"}
                and isinstance(legacy.get("artifact_id"), str)
                and isinstance(legacy.get("attempt"), str)
                and isinstance(legacy.get("artifact_sha256"), str)):
            events.append({
                "id": message.id,
                "seq": message.seq,
                "at": message.at,
                "source": "owner_delivery",
                "deliverable_id": "",
                "action": legacy["verdict"],
                "revision_id": legacy["artifact_id"],
                "attempt_id": legacy["attempt"],
                "sha256": legacy["artifact_sha256"],
                "task_id": str(legacy.get("task_id") or ""),
                "draft_number": 0,
                "feedback": str(legacy.get("feedback") or ""),
                "from_revision_id": "",
                "from_sha256": "",
                "decided_by": "user",
            })
    return events


def project_deliverable_stacks(
    service: "ProjectService",
    project: "Project",
    *,
    include_diff: bool = True,
    include_assistant: Optional[bool] = None,
) -> dict[str, Any]:
    """Pure, side-effect-free projection of a project's deliverable version stacks."""
    is_assistant = project.assistant_origin is not None
    want_assistant = is_assistant if include_assistant is None else include_assistant
    assistant_drafts_by_key: dict[tuple[str, str], Any] = {}
    if is_assistant and want_assistant:
        raw_pairs = list(_assistant_drafts(service, project))
        rows = [row for row, _ in raw_pairs]
        for row, draft in raw_pairs:
            assistant_drafts_by_key[(row["artifact_id"], row["attempt"])] = draft
    else:
        rows = owner_deliveries(service, project, include_assistant=want_assistant)

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        group_key = _group_key_for_row(row)
        grouped[group_key].append(row)

    all_decisions = _deliverable_decision_events(project)
    stacks: list[dict[str, Any]] = []
    pending_decisions: list[dict[str, Any]] = []
    superseded_draft_count = 0
    total_revisions = 0

    for group_key in sorted(grouped.keys()):
        group_rows = sorted(
            grouped[group_key],
            key=lambda r: (
                float(r.get("delivered_at") or 0),
                int(r.get("revision_number") or 0),
                int(r.get("attempt_number") or 0),
                str(r.get("task_id") or ""),
                str(r.get("artifact_id") or ""),
            ),
        )
        deliv_id = deliverable_id_for(project.id, group_key)
        total_revisions += len(group_rows)

        # Read verified text snapshots for diffing if requested
        texts: list[tuple[Optional[str], str]] = []
        if include_diff:
            for row in group_rows:
                raw_bytes, err = _read_verified_revision_bytes(service, project, row, assistant_drafts_by_key)
                texts.append(_decode_diffable_text(raw_bytes, err))
        else:
            texts = [(None, "unavailable")] * len(group_rows)

        revisions: list[dict[str, Any]] = []
        revision_by_identity: dict[tuple[str, str, str], dict[str, Any]] = {}
        for idx, row in enumerate(group_rows):
            draft_number = idx + 1
            draft_label_zh = f"第 {draft_number} 稿"
            draft_label_en = f"Draft {draft_number}"
            if idx == 0:
                diff_from_previous = _unavailable_diff(
                    "initial_draft",
                    to_revision_id=row["artifact_id"],
                    to_draft_number=draft_number,
                    to_sha256=row["artifact_sha256"],
                )
            elif include_diff:
                prev_row = group_rows[idx - 1]
                prev_text, prev_err = texts[idx - 1]
                curr_text, curr_err = texts[idx]
                if prev_text is not None and curr_text is not None:
                    diff_from_previous = compute_text_diff(
                        prev_text,
                        curr_text,
                        from_label_zh=f"第 {draft_number - 1} 稿",
                        to_label_zh=draft_label_zh,
                        from_label_en=f"Draft {draft_number - 1}",
                        to_label_en=draft_label_en,
                        from_revision_id=prev_row["artifact_id"],
                        to_revision_id=row["artifact_id"],
                        from_draft_number=draft_number - 1,
                        to_draft_number=draft_number,
                        from_sha256=prev_row["artifact_sha256"],
                        to_sha256=row["artifact_sha256"],
                    )
                else:
                    diff_from_previous = _unavailable_diff(
                        curr_err or prev_err or "unavailable",
                        from_revision_id=prev_row["artifact_id"],
                        to_revision_id=row["artifact_id"],
                        from_draft_number=draft_number - 1,
                        to_draft_number=draft_number,
                        from_sha256=prev_row["artifact_sha256"],
                        to_sha256=row["artifact_sha256"],
                    )
            else:
                diff_from_previous = None

            review_detail = _project_review_detail(project, row)
            rev = {
                "deliverable_id": deliv_id,
                "revision_id": row["artifact_id"],
                "artifact_id": row["artifact_id"],
                "attempt_id": row["attempt"],
                "attempt": row["attempt"],
                "attempt_number": row["attempt_number"],
                "task_id": row["task_id"],
                "task_title": row["task_title"],
                "draft_number": draft_number,
                "draft_label_zh": draft_label_zh,
                "draft_label_en": draft_label_en,
                "revision_number": row["revision_number"],
                "name": row["name"],
                "path": group_key,
                "sha256": row["artifact_sha256"],
                "artifact_sha256": row["artifact_sha256"],
                "report_sha256": row["report_sha256"],
                "review_token": row["review_token"],
                "author_id": row["author_id"],
                "author_name": row["author_name"],
                "delivered_at": row["delivered_at"],
                "owner_delivery_status": row["status"],
                "review": review_detail,
                "diff_from_previous": diff_from_previous,
                "is_latest_active": False,
                "stack_role": "superseded",
                "collapsed_by_default": True,
                "decision": None,
                "allowed_actions": [],
            }
            if row.get("draft"):
                rev["draft"] = dict(row["draft"])
            revisions.append(rev)
            revision_by_identity[(rev["revision_id"], rev["attempt_id"], rev["sha256"])] = rev

        # Match persistent decisions belonging to this deliverable stack
        stack_decisions: list[dict[str, Any]] = []
        for event in all_decisions:
            if event["deliverable_id"] and event["deliverable_id"] != deliv_id:
                continue
            ident = (event["revision_id"], event["attempt_id"], event["sha256"])
            matched_rev = revision_by_identity.get(ident)
            if matched_rev is None:
                continue
            enriched_decision = dict(
                event,
                deliverable_id=deliv_id,
                draft_number=matched_rev["draft_number"],
                draft_label_zh=matched_rev["draft_label_zh"],
                draft_label_en=matched_rev["draft_label_en"],
            )
            stack_decisions.append(enriched_decision)
            matched_rev["decision"] = enriched_decision

        latest_revision = revisions[-1]
        latest_decision = stack_decisions[-1] if stack_decisions else None
        # A decision remains the stack's active decision unless a brand-new revision was
        # delivered after the revision head observed when the decision was made.
        if latest_decision is None:
            decision_is_current = False
        elif latest_decision["revision_id"] == latest_revision["revision_id"]:
            decision_is_current = True
        elif latest_decision.get("stack_latest_revision_id"):
            decision_is_current = latest_decision["stack_latest_revision_id"] == latest_revision["revision_id"]
        else:
            decision_is_current = float(latest_decision["at"]) >= float(latest_revision["delivered_at"] or 0)

        if decision_is_current and latest_decision is not None:
            active_revision = next(
                (r for r in revisions if r["revision_id"] == latest_decision["revision_id"]),
                latest_revision,
            )
            action = latest_decision["action"]
            if action == "accept":
                stack_status = "accepted"
                needs_owner_decision = False
            elif action == "return":
                stack_status = "returned"
                needs_owner_decision = False
            else:
                stack_status = "rolled_back"
                needs_owner_decision = False
        else:
            active_revision = latest_revision
            if latest_revision["review"]["status"] == "in_progress":
                stack_status = "awaiting_review"
                needs_owner_decision = False
            elif project.status == ProjectStatus.ACTIVE.value:
                stack_status = "pending"
                needs_owner_decision = True
            else:
                stack_status = "recorded"
                needs_owner_decision = False

        # Assign stack_role, collapsed_by_default, and exact allowed_actions per revision
        is_project_active = project.status == ProjectStatus.ACTIVE.value
        for rev in revisions:
            is_active = rev["revision_id"] == active_revision["revision_id"]
            rev["is_latest_active"] = is_active
            rev["stack_role"] = (
                "rolled_back_active" if (is_active and stack_status == "rolled_back")
                else ("latest_active" if is_active else "superseded")
            )
            rev["collapsed_by_default"] = not is_active
            if not is_active:
                superseded_draft_count += 1
            actions: list[str] = []
            if is_project_active and rev["review"]["status"] != "in_progress":
                if is_active:
                    if stack_status in {"pending", "rolled_back"}:
                        actions.extend(["accept", "return"])
                else:
                    # Older revisions can be explicitly rolled back to (or restored as active)
                    actions.append("rollback")
            rev["allowed_actions"] = actions

        superseded_revisions = [r for r in revisions if not r["is_latest_active"]]
        stack_payload = {
            "deliverable_id": deliv_id,
            "project_id": project.id,
            "name": active_revision["name"],
            "path": group_key,
            "revision_count": len(revisions),
            "superseded_count": len(superseded_revisions),
            "stack_status": stack_status,
            "needs_owner_decision": needs_owner_decision,
            "active_revision_id": active_revision["revision_id"],
            "active_attempt_id": active_revision["attempt_id"],
            "active_sha256": active_revision["sha256"],
            "active_draft_number": active_revision["draft_number"],
            "latest_revision_id": latest_revision["revision_id"],
            "latest_draft_number": latest_revision["draft_number"],
            "active_revision": active_revision,
            "revisions": revisions,
            "superseded_revisions": superseded_revisions,
            "latest_decision": latest_decision if decision_is_current else None,
            "decision_history": stack_decisions,
        }
        stacks.append(stack_payload)
        if needs_owner_decision:
            pending_decisions.append({
                "deliverable_id": deliv_id,
                "name": active_revision["name"],
                "path": group_key,
                "revision_id": active_revision["revision_id"],
                "attempt_id": active_revision["attempt_id"],
                "sha256": active_revision["sha256"],
                "task_id": active_revision["task_id"],
                "draft_number": active_revision["draft_number"],
                "draft_label_zh": active_revision["draft_label_zh"],
                "draft_label_en": active_revision["draft_label_en"],
                "author_name": active_revision["author_name"],
                "delivered_at": active_revision["delivered_at"],
                "review_status": active_revision["review"]["status"],
                "evidence_linked": active_revision["review"]["evidence_linked"],
                "superseded_count": len(superseded_revisions),
            })

    # Count intermediate records folded out of owner's decision queue:
    # superseded drafts + independent review tasks + host wrap-up non-deliverable artifacts
    deliverable_artifact_ids = {row["artifact_id"] for row in rows}
    review_task_count = sum(1 for task in project.tasks if (task.followup or {}).get("kind") == "review")
    non_deliverable_artifact_count = sum(
        1 for artifact in project.artifacts if artifact.id not in deliverable_artifact_ids
    )
    collapsed_noise_count = superseded_draft_count + review_task_count + non_deliverable_artifact_count

    return {
        "project_id": project.id,
        "stacks": stacks,
        "pending_decisions": pending_decisions,
        "pending_count": len(pending_decisions),
        "total_deliverables": len(stacks),
        "total_revisions": total_revisions,
        "superseded_draft_count": superseded_draft_count,
        "collapsed_noise_count": collapsed_noise_count,
    }


def diff_deliverable_revisions(
    service: "ProjectService",
    project_id: str,
    deliverable_id: str,
    *,
    from_revision_id: Optional[str] = None,
    to_revision_id: Optional[str] = None,
    context_lines: int = 3,
) -> dict[str, Any]:
    """Compute unified diff between any two revisions of a deliverable stack."""
    project = service.store.get(project_id)
    projection = project_deliverable_stacks(service, project, include_diff=False)
    stack = next((s for s in projection["stacks"] if s["deliverable_id"] == deliverable_id), None)
    if stack is None:
        raise ProjectError("project_deliverable_not_found")
    revisions = stack["revisions"]
    if not revisions:
        raise ProjectError("project_deliverable_not_found")

    if to_revision_id:
        to_idx = next((i for i, r in enumerate(revisions) if r["revision_id"] == to_revision_id), -1)
        if to_idx < 0:
            raise ProjectError("project_deliverable_revision_not_found")
    else:
        to_idx = next(
            (i for i, r in enumerate(revisions) if r["revision_id"] == stack["active_revision_id"]),
            len(revisions) - 1,
        )

    if from_revision_id:
        from_idx = next((i for i, r in enumerate(revisions) if r["revision_id"] == from_revision_id), -1)
        if from_idx < 0:
            raise ProjectError("project_deliverable_revision_not_found")
    else:
        if to_idx == 0:
            rev = revisions[0]
            return _unavailable_diff(
                "initial_draft",
                to_revision_id=rev["revision_id"],
                to_draft_number=rev["draft_number"],
                to_sha256=rev["sha256"],
            )
        from_idx = to_idx - 1

    from_rev = revisions[from_idx]
    to_rev = revisions[to_idx]
    assistant_drafts_by_key: dict[tuple[str, str], Any] = {}
    if project.assistant_origin is not None:
        for row, draft in _assistant_drafts(service, project):
            assistant_drafts_by_key[(row["artifact_id"], row["attempt"])] = draft

    from_raw, from_err = _read_verified_revision_bytes(service, project, from_rev, assistant_drafts_by_key)
    to_raw, to_err = _read_verified_revision_bytes(service, project, to_rev, assistant_drafts_by_key)
    from_text, from_decode_err = _decode_diffable_text(from_raw, from_err)
    to_text, to_decode_err = _decode_diffable_text(to_raw, to_err)
    if from_text is None or to_text is None:
        return _unavailable_diff(
            to_decode_err or from_decode_err or "unavailable",
            from_revision_id=from_rev["revision_id"],
            to_revision_id=to_rev["revision_id"],
            from_draft_number=from_rev["draft_number"],
            to_draft_number=to_rev["draft_number"],
            from_sha256=from_rev["sha256"],
            to_sha256=to_rev["sha256"],
        )

    return compute_text_diff(
        from_text,
        to_text,
        from_label_zh=from_rev["draft_label_zh"],
        to_label_zh=to_rev["draft_label_zh"],
        from_label_en=from_rev["draft_label_en"],
        to_label_en=to_rev["draft_label_en"],
        from_revision_id=from_rev["revision_id"],
        to_revision_id=to_rev["revision_id"],
        from_draft_number=from_rev["draft_number"],
        to_draft_number=to_rev["draft_number"],
        from_sha256=from_rev["sha256"],
        to_sha256=to_rev["sha256"],
        context_lines=context_lines,
    )


def read_deliverable_revision_content(
    service: "ProjectService",
    project_id: str,
    deliverable_id: str,
    revision_id: str,
) -> dict[str, Any]:
    """Read exact SHA-256-verified bytes and text of one deliverable revision."""
    project = service.store.get(project_id)
    projection = project_deliverable_stacks(service, project, include_diff=False)
    stack = next((s for s in projection["stacks"] if s["deliverable_id"] == deliverable_id), None)
    if stack is None:
        raise ProjectError("project_deliverable_not_found")
    rev = next((r for r in stack["revisions"] if r["revision_id"] == revision_id), None)
    if rev is None:
        raise ProjectError("project_deliverable_revision_not_found")
    assistant_drafts_by_key: dict[tuple[str, str], Any] = {}
    if project.assistant_origin is not None:
        for row, draft in _assistant_drafts(service, project):
            assistant_drafts_by_key[(row["artifact_id"], row["attempt"])] = draft
    raw, err = _read_verified_revision_bytes(service, project, rev, assistant_drafts_by_key)
    if raw is None:
        raise ProjectError("project_deliverable_snapshot_changed")
    text, decode_err = _decode_diffable_text(raw, err)
    return {
        "deliverable_id": deliverable_id,
        "revision_id": rev["revision_id"],
        "attempt_id": rev["attempt_id"],
        "draft_number": rev["draft_number"],
        "name": rev["name"],
        "sha256": rev["sha256"],
        "bytes": raw,
        "size_bytes": len(raw),
        "text": text,
        "is_text": text is not None,
        "decode_error": decode_err,
    }


def decide_deliverable_revision(
    service: "ProjectService",
    project_id: str,
    deliverable_id: str,
    *,
    action: str,
    revision_id: str,
    attempt_id: str,
    sha256: str,
    feedback: str = "",
    authorize: Optional[Callable[[], None]] = None,
    protected_commit: Optional[Callable[[MessageEvent], ContextManager]] = None,
) -> dict[str, Any]:
    """Persist a strictly version-bound owner decision (accept / return / rollback).

    Verifies exact deliverable_id + revision_id + attempt_id + sha256 against the
    locked project state AND re-reads the immutable snapshot bytes from disk before
    committing atomically. Cold reopen reconstructs the exact decision and target bytes.
    """
    if (not isinstance(action, str) or action not in DECISION_ACTIONS
            or not isinstance(deliverable_id, str) or not deliverable_id.strip()
            or not isinstance(revision_id, str) or not revision_id.strip()
            or not isinstance(attempt_id, str) or not attempt_id.strip() or len(attempt_id) > 512
            or not isinstance(sha256, str) or not _DIGEST_RE.fullmatch(sha256)
            or not isinstance(feedback, str) or len(feedback) > 12000):
        raise ProjectError("project_deliverable_decision_invalid")
    cleaned_feedback = feedback.strip()
    if action == "return" and not cleaned_feedback:
        raise ProjectError("project_deliverable_feedback_required")

    with service.store.execution_lock(project_id):
        protected = service.store.protected(project_id)
        if protected and protected_commit is None:
            raise ProjectError("project_deliverable_forbidden")
        project = service.store.get(project_id)
        if project.status != ProjectStatus.ACTIVE.value:
            raise ProjectError("project_deliverable_project_not_active")

        projection = project_deliverable_stacks(service, project, include_diff=False)
        stack = next((s for s in projection["stacks"] if s["deliverable_id"] == deliverable_id), None)
        if stack is None:
            raise ProjectError("project_deliverable_not_found")
        target = next((r for r in stack["revisions"] if r["revision_id"] == revision_id), None)
        if target is None:
            raise ProjectError("project_deliverable_version_mismatch")
        if target["attempt_id"] != attempt_id or target["sha256"] != sha256:
            raise ProjectError("project_deliverable_version_mismatch")

        # Idempotency check against latest current decision
        latest = stack.get("latest_decision")
        if (latest is not None
                and latest["action"] == action
                and latest["revision_id"] == revision_id
                and latest["attempt_id"] == attempt_id
                and latest["sha256"] == sha256
                and latest["feedback"] == cleaned_feedback):
            if authorize is not None:
                authorize()
            return {"decision": latest, "idempotent": True, "stack": stack}

        if action == "rollback" and target["revision_id"] == stack["active_revision_id"]:
            raise ProjectError("project_deliverable_rollback_same_version")

        # Re-read and verify exact snapshot bytes on disk before persisting
        assistant_drafts_by_key: dict[tuple[str, str], Any] = {}
        if project.assistant_origin is not None:
            for row, draft in _assistant_drafts(service, project):
                assistant_drafts_by_key[(row["artifact_id"], row["attempt"])] = draft
        verified_bytes, _ = _read_verified_revision_bytes(service, project, target, assistant_drafts_by_key)
        if verified_bytes is None or hashlib.sha256(verified_bytes).hexdigest() != sha256:
            raise ProjectError("project_deliverable_snapshot_changed")

        if authorize is not None:
            authorize()

        from_revision_id = stack["active_revision_id"] if action == "rollback" else ""
        from_sha256 = stack["active_sha256"] if action == "rollback" else ""
        receipt = {
            "deliverable_id": deliverable_id,
            "action": action,
            "revision_id": revision_id,
            "attempt_id": attempt_id,
            "sha256": sha256,
            "task_id": target["task_id"],
            "draft_number": target["draft_number"],
            "feedback": cleaned_feedback,
            "from_revision_id": from_revision_id,
            "from_sha256": from_sha256,
            "stack_latest_revision_id": stack["latest_revision_id"],
            "decided_by": "user",
        }
        action_body = {
            "accept": f"用户已定稿接受「{target['name']}」{target['draft_label_zh']}。",
            "return": f"用户退回「{target['name']}」{target['draft_label_zh']}要求修订。",
            "rollback": f"用户将「{target['name']}」回退至{target['draft_label_zh']}。",
        }[action]
        body = "\n\n".join(filter(None, (action_body, cleaned_feedback)))
        event = service._emit(
            project,
            kind=MessageKind.REVIEW,
            frm="user",
            to=target["author_id"],
            body=body,
            visibility=Visibility.CONCLUSION,
            refs={DECISION_REF_KEY: receipt},
        )
        with (protected_commit(event) if protected_commit is not None else nullcontext()):
            service.store.save(project, expect_revision=project.revision)

        updated_projection = project_deliverable_stacks(service, project, include_diff=False)
        updated_stack = next(
            (s for s in updated_projection["stacks"] if s["deliverable_id"] == deliverable_id),
            stack,
        )
        saved_decision = dict(
            receipt,
            id=event.id,
            seq=event.seq,
            at=event.at,
            source="deliverable_decision",
            draft_label_zh=target["draft_label_zh"],
            draft_label_en=target["draft_label_en"],
        )
        return {"decision": saved_decision, "idempotent": False, "stack": updated_stack}

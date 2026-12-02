"""Project-owner decisions on exact drafts already registered by the host."""
from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable, ContextManager

from .artifact_chain import chain_path_for, contains_record
from .delivery import DeliveryError, read_checked_snapshot
from .models import MessageKind, ProjectError, Visibility, followup_digest

if TYPE_CHECKING:
    from .models import MessageEvent, Project
    from .service import ProjectService


_DIGEST = re.compile(r"[0-9a-f]{64}")
_ARTIFACT_ID = re.compile(r"a-[0-9a-f]{64}")
_IDENTITY = ("task_id", "attempt", "report_sha256", "artifact_id", "artifact_sha256")
_ATTEMPT_SUFFIX = re.compile(r"[0-9a-f]{12}")


@dataclass(frozen=True)
class _FrozenDraft:
    root: Path
    path: str
    size: int
    sha256: str

    def read(self) -> bytes:
        return read_checked_snapshot(self.root / self.path, sha256=self.sha256,
                                     readable_roots=(self.root,), size_bytes=self.size)


def _manifest_paths(manifest, digest):
    from ..assistant_project_review import MAX_BYTES, MAX_FILES, manifest_digest

    if not isinstance(manifest, list) or len(manifest) > MAX_FILES or not isinstance(digest, str):
        return None
    entries = {}
    size = 0
    for item in manifest:
        if (not isinstance(item, dict) or set(item) != {"path", "bytes", "sha256"}
                or not isinstance(item["path"], str) or not item["path"]
                or type(item["bytes"]) is not int or item["bytes"] < 0
                or not isinstance(item["sha256"], str) or not _DIGEST.fullmatch(item["sha256"])):
            return None
        path = Path(item["path"])
        if (path.is_absolute() or path.as_posix() != item["path"] or ".." in path.parts
                or any(ord(char) < 32 for char in item["path"])
                or path == Path(".") or item["path"] in entries):
            return None
        entries[item["path"]] = item
        size += item["bytes"]
    return entries if size <= MAX_BYTES and manifest_digest(manifest) == digest else None


def _assistant_review_snapshot(project, task, author_attempt):
    from ..assistant_project_review import sensitive_input

    reviewer = project.agent(project.assistant_review_member)
    if reviewer is None or reviewer.id == task.assignee:
        return None
    matching = [run for run in task.runs if run.get("purpose") == "review"
                and run.get("review_of") == author_attempt]
    if len(matching) != 1:
        return None
    run, = matching
    sid = run.get("session_id", "")
    parts = sid.split("#") if isinstance(sid, str) else []
    if len(parts) != 4 or parts[:3] != [project.id, reviewer.id, task.id] or not _ATTEMPT_SUFFIX.fullmatch(parts[3]):
        return None
    entries = _manifest_paths(run.get("source_manifest"), run.get("source_sha256"))
    if entries is None:
        return None
    root = Path(project.workspace) / ".reviews" / parts[3] / "source"
    return run, {path: _FrozenDraft(root, path, item["bytes"], item["sha256"])
                 for path, item in entries.items() if not sensitive_input(path)}


def checked_assistant_author_artifact(project, session_id: str, path: str, session_workspace: str) -> dict | None:
    """Project-workspace links in an older author thread must never fall through to live bytes."""
    origin = project.assistant_origin
    task = project.task(origin.task_id) if origin is not None else None
    parts = session_id.split("#")
    if (task is None or len(parts) != 4 or parts[:3] != [project.id, task.assignee, task.id]
            or not _ATTEMPT_SUFFIX.fullmatch(parts[3])):
        return None
    workspace = Path(project.workspace)
    lexical = Path(os.path.abspath(workspace / Path(path).expanduser()))
    refusal = {"ok": False, "path": path, "error": "project_delivery_snapshot_unavailable"}
    if not lexical.is_relative_to(workspace):
        return refusal
    may_use_live_workspace = Path(session_workspace).expanduser() == workspace
    relative = lexical.relative_to(workspace)
    if not relative.parts or relative.parts[0] in {".project-artifacts", ".reviews"}:
        # Host-generated reports and explicit reviewer-copy paths already name a version.
        return None if may_use_live_workspace else refusal
    authors = [run for run in task.runs if run.get("purpose") != "review"]
    occurrences = [i for i, run in enumerate(authors) if run.get("session_id") == session_id]
    if len(occurrences) != 1:
        return refusal
    snapshot = _assistant_review_snapshot(project, task, session_id)
    if snapshot is None:
        had_review = any(run.get("purpose") == "review" and run.get("review_of") == session_id
                         for run in task.runs)
        return refusal if occurrences[0] < len(authors) - 1 or had_review or not may_use_live_workspace else None
    draft = snapshot[1].get(relative.as_posix())
    if draft is None:
        if (may_use_live_workspace and occurrences[0] == len(authors) - 1
                and lexical.is_dir() and lexical.resolve() == lexical
                and any(Path(entry).is_relative_to(relative) for entry in snapshot[1])):
            # Keep current directory previews for links to packages of files.
            return None
        return refusal
    try:
        raw = draft.read()
    except DeliveryError:
        return refusal
    return {"ok": True, "target": draft.root / draft.path, "bytes": raw, "sha256": draft.sha256,
            "historical": True}


def checked_assistant_review_report(project: Project, session_id: str, path: str, *, store_root: Path) -> dict | None:
    """Read the host report linked to this authenticated reviewer attempt."""
    origin = project.assistant_origin
    task = project.task(origin.task_id) if origin is not None else None
    member = project.assistant_review_member
    parts = session_id.split("#")
    if (task is None or not member or member == task.assignee or len(parts) != 4
            or parts[:3] != [project.id, member, task.id] or not _ATTEMPT_SUFFIX.fullmatch(parts[3])):
        return None
    root = Path(project.workspace) / ".project-artifacts" / project.id
    target = Path(path)
    if not target.is_absolute() or not target.is_relative_to(root):
        return None  # Ordinary reviewer files still use the review workspace's existing read guard.
    refusal = {"ok": False, "path": path, "error": "project_delivery_snapshot_unavailable"}
    if (target.parent != root or str(target) != path
            or not re.fullmatch(rf"{re.escape(task.id)}-v[1-9][0-9]*\.md", target.name)):
        return refusal
    reviews = [run for run in task.runs if run.get("session_id") == session_id and run.get("purpose") == "review"]
    if len(reviews) != 1 or reviews[0].get("artifact") != path:
        return refusal
    run, = reviews
    author_attempt = run.get("review_of")
    author_parts = author_attempt.split("#") if isinstance(author_attempt, str) else []
    if (len(author_parts) != 4 or author_parts[:3] != [project.id, task.assignee, task.id]
            or not _ATTEMPT_SUFFIX.fullmatch(author_parts[3])
            or sum(r.get("session_id") == author_attempt and r.get("status") == "reported"
                   and r.get("purpose") != "review" for r in task.runs) != 1):
        return refusal
    review = _bound_assistant_review(project, task, author_attempt, run)
    ids = review.get("artifacts") if review is not None else None
    if not isinstance(ids, list) or len(ids) != 1 or not isinstance(ids[0], str):
        return refusal
    records = [artifact for artifact in project.artifacts if artifact.id == ids[0]]
    if len(records) != 1:
        return refusal
    artifact, = records
    if (artifact.path != path or artifact.project_id != project.id or artifact.task_id != task.id
            or artifact.produced_by != member or artifact.kind != "text/markdown"
            or not isinstance(artifact.sha256, str) or not _DIGEST.fullmatch(artifact.sha256)):
        return refusal
    try:
        if not contains_record(chain_path_for(store_root, project.id), project_id=project.id, task_id=task.id,
                               artifact_id=artifact.id, artifact_path=path, sha256=artifact.sha256):
            return refusal
        raw = read_checked_snapshot(target, sha256=artifact.sha256, readable_roots=(root,))
    except (DeliveryError, OSError, ValueError):
        return refusal
    return {"ok": True, "target": target, "bytes": raw, "sha256": artifact.sha256, "historical": True}


def _identity(row):
    return tuple(row.get(field) for field in _IDENTITY)


def _source_identity(binding, entry):
    return (binding["source_task_id"], binding["source_attempt"], binding["source_report_sha256"],
            entry["artifact_id"], entry["sha256"])


def _member_acceptance(project, task, row):
    record = task.review or {}
    if (record.get("verdict") != "accept" or record.get("independent") is not True
            or record.get("review_of") != row["attempt"] or record.get("author") != row["author_id"]):
        return None
    reviewer = project.agent(record.get("reviewer"))
    author = project.agent(row["author_id"])
    if (reviewer is None or reviewer.id == author.id
            or (reviewer.resident_ref and reviewer.resident_ref == author.resident_ref)):
        return None
    return {"status": "member_accepted", "reviewer_name": record.get("reviewer_name") or reviewer.name}


def _review_state(project, task, row):
    runs = [run for run in task.runs if run.get("session_id") == task.report.get("attempt")]
    run = runs[0] if len(runs) == 1 else {}
    review = run["review"] if isinstance(run.get("review"), dict) else {}
    member = project.agent(review.get("reviewer") or task.assignee)
    author = project.agent(row["author_id"])
    state = {"status": "unverified", "task_id": task.id, "reviewer_name": member.name if member else ""}
    if task.status in {"queued", "running"}:
        return dict(state, status="in_progress")
    binding = task.followup
    if (not review or run.get("status") != "reported" or run.get("purpose") != "review"
            or member is None or author is None or member.id == author.id
            or (member.resident_ref and member.resident_ref == author.resident_ref)
            or review.get("independent") is not True or review.get("reviewer_session") != run["session_id"]
            or review.get("source_task_id") != row["task_id"] or review.get("review_task_id") != task.id
            or review.get("source_report_sha256") != row["report_sha256"]
            or review.get("assignee_session") != row["attempt"] or review.get("source_sha256") != binding["source_sha256"]
            or run["session_id"].split("#")[:3] != [project.id, member.id, task.id]):
        return state
    verdict = review.get("verdict")
    if review.get("evidence_linked") is True and verdict in {"assessment_recorded", "needs_work"}:
        return dict(state, status=verdict)
    return state


def _drafts(service: ProjectService, project: Project):
    artifacts = defaultdict(list)
    for artifact in project.artifacts:
        artifacts[artifact.id].append(artifact)
    siblings = Counter()
    revisions = {}
    for task in sorted(project.tasks, key=lambda task: (task.created_at, task.id)):
        if task.followup.get("kind") == "revision":
            base = (task.followup["source_task_id"], task.followup["source_attempt"])
            siblings[base] += 1
            revisions[task.id] = siblings[base]
    for task in project.tasks:
        if task.followup.get("kind") == "review":
            continue
        runs = defaultdict(list)
        for index, run in enumerate(task.runs, start=1):
            if run.get("session_id"):
                runs[run["session_id"]].append((index, run))
        versions = [task.report, *(task.report.get("supersedes") or [])]
        for version_number, raw in enumerate(versions):
            current = version_number == 0
            if not raw:
                continue
            try:
                report = service.report_version(raw)
            except (TypeError, ValueError):
                continue
            attempt = report["attempt"]
            exact_runs = runs.get(attempt, [])
            author = project.agent(report["author"])
            if author is None or len(exact_runs) != 1:
                continue
            attempt_number, run = exact_runs[0]
            parts = attempt.split("#")
            if (len(parts) != 4 or parts[:3] != [project.id, author.id, task.id] or not parts[3]
                    or run.get("status") != "reported" or run.get("purpose") == "review" or not run.get("artifact")
                    or run.get("project_member", author.id) != author.id
                    or run.get("employee_id", "") != author.resident_ref
                    or report["evidence"].get("session_id") != attempt
                    or report["evidence"].get("project_member") != author.id):
                continue
            if current:
                truth = service.pending_version_truth(project, task, attempt_session=attempt)
                if truth["conflict"] or truth["fallback"]:
                    continue
            binding = dict(source_task_id=task.id, source_author=author.id, source_attempt=attempt)
            report_sha = service.source_report_digest(report)
            for artifact_id, copies in Counter(report["artifacts"]).items():
                matches = artifacts.get(artifact_id, [])
                if len(matches) != 1 or copies != 1:
                    continue
                artifact = matches[0]
                if (run["artifact"] in {artifact.path, artifact.source_path}
                        or not isinstance(artifact.sha256, str) or not _DIGEST.fullmatch(artifact.sha256)
                        or artifact.source_turn_id != report["evidence"].get("source_turn_id")):
                    continue
                try:
                    service._followup_artifact_base(project, binding, artifact)
                except ProjectError:
                    continue
                yield task, current, dict(task_id=task.id, task_title=task.title, attempt=attempt,
                    attempt_number=attempt_number, revision_number=revisions.get(task.id, 0), delivered_at=report["at"],
                    author_id=author.id, author_name=author.name, artifact_id=artifact_id,
                    artifact_sha256=artifact.sha256, report_sha256=report_sha, name=Path(artifact.source_path).name)


def _bound_assistant_review(project, task, author_attempt, run) -> dict | None:
    reviewer = project.agent(project.assistant_review_member)
    review = run.get("review")
    if (reviewer is None or run.get("status") != "reported" or not isinstance(review, dict)
            or review.get("independent") is not True or review.get("reviewer") != reviewer.id
            or review.get("reviewer_session") != run["session_id"]
            or review.get("assignee") != task.assignee or review.get("assignee_session") != author_attempt
            or review.get("source_sha256") != run.get("source_sha256")):
        return None
    return review


def _assistant_review_evidence(project, task, author_attempt, run):
    """Separate sources actually read from those cited in a verified assessment."""
    review = _bound_assistant_review(project, task, author_attempt, run)
    if review is None:
        return {}, set(), set()
    checks, evidence, reads = (review.get(key) for key in ("checks", "evidence", "source_reads"))
    if not isinstance(evidence, dict) or not isinstance(reads, list):
        return review, set(), set()
    actual = {evidence_id: item["path"] for evidence_id, item in evidence.items()
              if isinstance(item, dict) and item.get("kind") == "source_read"
              and isinstance(item.get("path"), str) and item["path"] in reads}
    cited = set()
    if (review.get("evidence_linked") is True and review.get("verdict") in {"assessment_recorded", "needs_work"}
            and isinstance(checks, list)):
        for check in checks:
            if isinstance(check, dict) and isinstance(check.get("evidence_ids"), list):
                cited.update(actual[key] for key in check["evidence_ids"] if isinstance(key, str) and key in actual)
    return review, set(actual.values()), cited


def _assistant_drafts(service: ProjectService, project: Project):
    """Use authored bytes frozen for review. The host-written wrap-up is a separate artifact."""
    from ..secrets import state_dir
    from ..session_artifacts import SessionArtifactProjectionError, project_session_artifact_paths

    origin = project.assistant_origin
    task = project.task(origin.task_id) if origin is not None else None
    author = project.agent(task.assignee) if task is not None else None
    if author is None:
        return
    attempts = [run for run in task.runs if run.get("purpose") != "review"]
    occurrences = Counter(run.get("session_id") for run in attempts)
    reports = defaultdict(list)
    for raw in [task.report, *(task.report.get("supersedes") or [])]:
        try:
            report = service.report_version(raw)
        except (TypeError, ValueError):
            continue
        reports[report["attempt"]].append(report)
    receipts = _decision_events(project)
    previous_digests = {}
    for index, attempt in enumerate(attempts):
        sid = attempt.get("session_id", "")
        parts = sid.split("#") if isinstance(sid, str) else []
        started_at = attempt.get("started_at")
        if (len(parts) != 4 or parts[:3] != [project.id, author.id, task.id]
                or not _ATTEMPT_SUFFIX.fullmatch(parts[3]) or attempt.get("status") != "reported"
                or type(started_at) not in {int, float} or occurrences[sid] != 1 or len(reports[sid]) != 1):
            continue
        report, = reports[sid]
        if (report["author"] != author.id or report["evidence"].get("session_id") != sid
                or report["evidence"].get("project_member") != author.id):
            continue
        snapshot = _assistant_review_snapshot(project, task, sid)
        if snapshot is None:
            continue
        review_run, files = snapshot
        review, read_paths, cited_paths = _assistant_review_evidence(project, task, sid, review_run)
        old_digests = previous_digests
        previous_digests = {path: draft.sha256 for path, draft in files.items()}
        try:
            candidates = project_session_artifact_paths(session_id=sid, provenance_root=state_dir() / "provenance",
                                                        messages=(), written_before=report["at"])
        except SessionArtifactProjectionError:
            continue
        writes = {candidate.path: candidate.write for candidate in candidates}
        for path, draft in files.items():
            write = writes.get(str(Path(project.workspace) / path))
            if (Path(path).parts[0] == "inputs" or write is None or write.length != draft.size
                    or write.at < started_at
                    or write.sha256.lower() != f"sha256:{draft.sha256}" or old_digests.get(path) == draft.sha256):
                continue
            review_state = {"status": review.get("verdict") if path in cited_paths else "unverified",
                            "reviewer_name": review.get("reviewer_name", ""),
                            "reviewer_session": review_run["session_id"]}
            row = dict(task_id=task.id, task_title=task.title, attempt=sid, attempt_number=index + 1,
                       revision_number=index, delivered_at=report["at"], author_id=author.id, author_name=author.name,
                       artifact_id="a-" + followup_digest([project.id, task.id, sid, path, draft.sha256]),
                       artifact_sha256=draft.sha256, report_sha256=service.source_report_digest(report),
                       name=Path(path).name, draft={"path": path, "bytes": draft.size})
            events = receipts[_identity(row)]
            receipt = events[0] if len(events) == 1 else None
            allowed = []
            if not events and project.status == "active" and task.status != "running" and path in read_paths:
                allowed = ["accept", "return"] if path in cited_paths else ["return"]
            if receipt is not None:
                status = "accepted" if receipt["verdict"] == "accept" else "returned"
            elif index < len(attempts) - 1:
                status = "superseded"
            elif (allowed and task.status == "reported" and task.report.get("attempt") == sid
                  and task.runs[-1]["session_id"] == review_run["session_id"]):
                status = "pending"
            else:
                status = "awaiting_review" if review_run.get("status") == "running" else "recorded"
            row.update(status=status, allowed_decisions=allowed, review=review_state, decision=receipt,
                       review_token=followup_digest([review_run["session_id"], review_run["source_sha256"], review]))
            yield row, draft


def _decision_events(project):
    events = defaultdict(list)
    for message in project.messages:
        receipt = (message.refs or {}).get("owner_delivery_decision")
        if (message.kind == MessageKind.REVIEW.value and message.frm == "user" and isinstance(receipt, dict)
                and all(isinstance(receipt.get(field), str) for field in _IDENTITY)
                and receipt.get("verdict") in {"accept", "return"}
                and isinstance(receipt.get("feedback"), str) and isinstance(receipt.get("review_token"), str)):
            events[_identity(receipt)].append(dict(receipt, at=message.at, id=message.id))
    return events


def current_assistant_owner_decision(service: ProjectService, project: Project) -> dict | None:
    """Summarize only explicit decisions on the current, completed assistant version."""
    task = project.task(project.assistant_origin.task_id)
    if task is None or task.status != "reported" or not task.runs:
        return None
    attempt = task.report.get("attempt")
    latest = task.runs[-1]
    if (not attempt or latest.get("status") != "reported" or latest.get("purpose") != "review"
            or latest.get("review_of") != attempt
            or not any(key[:2] == (task.id, attempt) for key in _decision_events(project))):
        return None
    rows = [row for row, _ in _assistant_drafts(service, project) if row["attempt"] == attempt]
    results = Counter(row["decision"]["verdict"] for row in rows if row["decision"] is not None)
    accepted, returned = results["accept"], results["return"]
    if not accepted and not returned:
        return None
    undecided = len(rows) - accepted - returned
    status = "returned" if returned else "partial" if undecided else "accepted"
    return dict(attempt=attempt, status=status, accepted=accepted, returned=returned, undecided=undecided)


def owner_deliveries(service: ProjectService, project: Project, *, include_assistant: bool = False) -> list[dict]:
    """Project the registered versions and explicit decisions from the same project snapshot."""
    if project.assistant_origin is not None:
        return [row for row, _ in _assistant_drafts(service, project)] if include_assistant else []
    drafts = list(_drafts(service, project))
    reviews = defaultdict(list)
    superseded = set()
    for task in project.tasks:
        if task.followup.get("kind") == "review":
            for entry in task.followup["source_manifest"]:
                reviews[_source_identity(task.followup, entry)].append(task)
    for task, current, _ in drafts:
        if current and task.followup.get("kind") == "revision" and task.status in {"reported", "accepted"}:
            superseded.update(_source_identity(task.followup, entry) for entry in task.followup["source_manifest"])
    events = _decision_events(project)
    for task, current, row in drafts:
        version = _identity(row)
        members = sorted(reviews[version], key=lambda check: (check.report.get("at") or check.created_at, check.id))
        checks = [_review_state(project, check, row) for check in members]
        latest = next((check for check in reversed(checks) if check["status"] == "in_progress"), None)
        member_acceptance = _member_acceptance(project, task, row)
        review = latest or member_acceptance or (checks[-1] if checks else {"status": "not_reviewed"})
        receipt = events[version][0] if len(events[version]) == 1 else None
        if receipt:
            status = "accepted" if receipt["verdict"] == "accept" else "returned"
        elif version in superseded or not current:
            status = "superseded"
        elif project.status != "active" or task.status not in {"reported", "accepted"} or events[version]:
            status = "recorded"
        else:
            status = "awaiting_review" if latest else "pending"
        review_version = [(summary, check.status, check.report.get("attempt"), service.source_report_digest(check.report))
                          for check, summary in zip(members, checks)]
        row.update(status=status, review=review, review_token=followup_digest([member_acceptance, review_version]),
                   decision=receipt)
    return [row for _, _, row in drafts]


def attention(deliveries):
    return [{"kind": "owner-delivery", "id": row["artifact_id"], "task_id": row["task_id"],
             "text": f"「{row['name']}」 · {row['author_name']} · 等你验收"}
            for row in deliveries if row["status"] == "pending"]


def decide_owner_delivery(service: ProjectService, project_id: str, task_id: str, artifact_id: str,
                          *, payload: dict, authorize: Callable[[], None],
                          protected_commit: Callable[[MessageEvent], ContextManager] | None = None) -> dict:
    """Record one human decision, leaving employee assessment and execution records intact."""
    keys = {"attempt", "report_sha256", "artifact_sha256", "review_token", "verdict", "feedback"}
    if (set(payload) != keys or not all(isinstance(payload[key], str) for key in keys)
            or not _ARTIFACT_ID.fullmatch(artifact_id) or len(payload["attempt"]) > 512
            or not all(_DIGEST.fullmatch(payload[key]) for key in ("report_sha256", "artifact_sha256", "review_token"))
            or payload["verdict"] not in {"accept", "return"} or len(payload["feedback"]) > 12000
            or (payload["verdict"] == "return" and not payload["feedback"].strip())):
        raise ProjectError("project_owner_delivery_invalid")
    parts = payload["attempt"].split("#")
    if len(parts) != 4 or parts[0] != project_id or parts[2] != task_id or not all(parts):
        raise ProjectError("project_owner_delivery_invalid")
    expected = dict(payload, task_id=task_id, artifact_id=artifact_id, feedback=payload["feedback"].strip())
    with service.store.execution_lock(project_id):
        protected = service.store.protected(project_id)
        if protected != (protected_commit is not None):
            raise ProjectError("project_owner_delivery_forbidden")
        project = service.store.get(project_id)
        candidates = (_assistant_drafts(service, project) if protected else
                      ((row, None) for row in owner_deliveries(service, project)))
        matches = [(row, draft) for row, draft in candidates if _identity(row) == _identity(expected)]
        if len(matches) != 1:
            raise ProjectError("project_owner_delivery_changed")
        row, draft = matches[0]
        if receipt := row["decision"]:
            if any(receipt[key] != expected[key] for key in ("verdict", "feedback", "review_token")):
                raise ProjectError("project_owner_delivery_already_decided")
            authorize()
            return {"decision": receipt, "idempotent": True}
        if row["review_token"] != expected["review_token"]:
            raise ProjectError("project_owner_delivery_changed")
        allowed = row["allowed_decisions"] if protected else (["accept", "return"] if row["status"] == "pending" else [])
        if expected["verdict"] not in allowed:
            if protected and allowed == ["return"]:
                raise ProjectError("project_owner_delivery_review_required")
            raise ProjectError("project_owner_delivery_changed")
        try:
            if draft is not None:
                draft.read()
            else:
                binding = dict(source_task_id=task_id, source_attempt=row["attempt"], source_author=row["author_id"])
                service._followup_snapshot(project, binding, artifact_id)
        except (DeliveryError, ProjectError) as exc:
            raise ProjectError("project_owner_delivery_snapshot_changed") from exc
        authorize()
        receipt = dict(expected, review=row["review"], decided_by="user")
        body = "用户已接受这份稿件。" if receipt["verdict"] == "accept" else "用户退回这份稿件。"
        event = service._emit(project, kind=MessageKind.REVIEW, frm="user", to=row["author_id"],
                              body="\n\n".join(filter(None, (body, receipt["feedback"]))), visibility=Visibility.CONCLUSION,
                              refs={"owner_delivery_decision": receipt})
        with (protected_commit(event) if protected_commit is not None else nullcontext()):
            service.store.save(project, expect_revision=project.revision)
        return {"decision": dict(receipt, at=event.at, id=event.id), "idempotent": False}

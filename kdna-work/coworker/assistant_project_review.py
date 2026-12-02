"""Bounded, byte-bound evidence for an independent project reviewer.

This module never executes code or grants permissions. The reviewer gets a copy
of the implementation; its executor enforces read-only source and a separate
scratch directory. A structured report is an assessment, never Owner acceptance.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

from .projects import ProjectError
from .projects.review_evidence import (
    SUBMIT_REVIEW_REPORT_TOOL_NAME,
    ReviewEvidenceRegistry,
    normalize_checks_for_comparison,
    parse_review_report,
    submit_review_report_tool_schema,
)

EXCLUDED = {".git", ".reviews", ".project-artifacts", ".work-runtime", "node_modules", ".venv", "__pycache__", ".pytest_cache"}
MAX_FILES = 2000
MAX_BYTES = 32 * 1024 * 1024
PRIVATE_NAMES = {".codex", ".kdnawork", ".coworker", ".ssh", ".config", ".local", ".password-store",
                 "secrets.json", "credentials.json", "auth.json", "coworker.db", "assistant-workspace.sqlite3",
                 "id_rsa", "id_ed25519", "state", "conversations", ".work-runtime", ".reviews", ".project-artifacts", ".followups"}


def sensitive_input(path):
    return any(part.casefold() in PRIVATE_NAMES or part.casefold().startswith(".env")
               or part.casefold().endswith((".key", ".pem")) for part in Path(path).parts)


@contextmanager
def open_input(root, relative):
    """Walk beneath the authorized root without following substituted symlinks."""
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    leaf = None
    try:
        parts = Path(relative).parts
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        leaf = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
        if not stat.S_ISREG(os.fstat(leaf).st_mode):
            raise ProjectError("assistant_project_input_unavailable")
        with os.fdopen(leaf, "rb") as stream:
            leaf = None
            yield stream
    except OSError as exc:
        raise ProjectError("assistant_project_input_unavailable") from exc
    finally:
        if leaf is not None:
            os.close(leaf)
        os.close(directory)


@contextmanager
def open_output(destination, relative):
    """Create a new host-produced copy without traversing substituted symlinks."""
    destination = Path(destination)
    if not destination.is_absolute() or ".." in destination.parts or ".." in Path(relative).parts:
        raise ProjectError("assistant_project_copy_target_invalid")
    directory = os.open(destination.anchor, os.O_RDONLY | os.O_DIRECTORY)
    leaf = None
    try:
        parts = (destination / relative).parts[1:]
        for part in parts[:-1]:
            try:
                os.mkdir(part, 0o700, dir_fd=directory)
            except FileExistsError:
                pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        leaf = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        with os.fdopen(leaf, "wb") as stream:
            leaf = None
            yield stream
    except OSError as exc:
        raise ProjectError("assistant_project_copy_target_unavailable") from exc
    finally:
        if leaf is not None:
            os.close(leaf)
        os.close(directory)


def source_manifest(root):
    root = Path(root).resolve()
    entries = []
    total = 0
    for base, directories, files in os.walk(root, followlinks=False):
        directories[:] = sorted(d for d in directories if d not in EXCLUDED)
        for name in directories + sorted(files):
            path = Path(base) / name
            if path.is_symlink():
                raise ProjectError("assistant_project_review_symlink_unsupported")
        for name in sorted(files):
            path = Path(base) / name
            if not path.is_file():
                raise ProjectError("assistant_project_review_file_unsupported")
            size = path.stat().st_size
            total += size
            if len(entries) >= MAX_FILES or total > MAX_BYTES:
                raise ProjectError("assistant_project_review_snapshot_limit")
            digest = hashlib.sha256()
            count = 0
            with open_input(root, str(path.relative_to(root))) as stream:
                for chunk in iter(lambda: stream.read(65536), b""):
                    count += len(chunk)
                    if count > size:
                        raise ProjectError("assistant_project_review_source_changed")
                    digest.update(chunk)
            if count != size:
                raise ProjectError("assistant_project_review_source_changed")
            entries.append({"path": str(path.relative_to(root)), "bytes": size, "sha256": digest.hexdigest()})
    return entries


def manifest_digest(entries):
    return hashlib.sha256(json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def input_manifest(root, paths, *, max_files=20):
    """Only explicitly selected files from the originating chat become inputs."""
    if not isinstance(paths, (list, tuple)) or len(paths) > max_files:
        raise ProjectError("assistant_project_inputs_invalid")
    root = Path(root).resolve()
    result, total, seen = [], 0, set()
    for raw in paths:
        if not isinstance(raw, str) or not raw or Path(raw).is_absolute() or ".." in Path(raw).parts:
            raise ProjectError("assistant_project_input_outside_source")
        relative = str(Path(raw))
        if sensitive_input(relative):
            raise ProjectError("assistant_project_input_sensitive_path")
        path = root / relative
        if relative in seen:
            continue
        seen.add(relative)
        if path.resolve() != path or not path.is_file():
            raise ProjectError("assistant_project_input_unavailable")
        size = path.stat().st_size
        total += size
        if total > MAX_BYTES:
            raise ProjectError("assistant_project_input_limit")
        digest = hashlib.sha256()
        read_bytes = 0
        with open_input(root, relative) as stream:
            for chunk in iter(lambda: stream.read(65536), b""):
                read_bytes += len(chunk)
                if read_bytes > size or read_bytes > MAX_BYTES:
                    raise ProjectError("assistant_project_input_changed")
                digest.update(chunk)
        if read_bytes != size:
            raise ProjectError("assistant_project_input_changed")
        result.append({"path": relative, "bytes": size, "sha256": digest.hexdigest()})
    return result


def copy_inputs(root, destination, manifest):
    if input_manifest(root, [item["path"] for item in manifest]) != manifest:
        raise ProjectError("assistant_project_input_changed")
    destination = Path(destination)
    if destination.resolve() != destination:
        raise ProjectError("assistant_project_input_outside_project")
    for item in manifest:
        target = destination / item["path"]
        if target.exists():
            if input_manifest(destination, [item["path"]]) != [item]:
                raise ProjectError("assistant_project_input_target_conflict")
            continue
        with open_output(destination, item["path"]) as stream, open_input(root, item["path"]) as source:
            copied = 0
            for chunk in iter(lambda: source.read(65536), b""):
                copied += len(chunk)
                if copied > item["bytes"]:
                    raise ProjectError("assistant_project_input_changed")
                stream.write(chunk)
    if input_manifest(destination, [item["path"] for item in manifest]) != manifest:
        raise ProjectError("assistant_project_input_changed")


def prepare_review(root, attempt_suffix):
    root = Path(root).resolve()
    entries = source_manifest(root)
    destination = root / ".reviews" / attempt_suffix
    if destination.resolve() != destination:
        raise ProjectError("assistant_project_review_workspace_changed")
    destination.mkdir(parents=True, exist_ok=False)
    source = destination / "source"
    source.mkdir()
    (destination / "scratch").mkdir()
    for entry in entries:
        with open_output(source, entry["path"]) as destination_file, open_input(root, entry["path"]) as input_file:
            count = 0
            for chunk in iter(lambda: input_file.read(65536), b""):
                count += len(chunk)
                if count > entry["bytes"]:
                    raise ProjectError("assistant_project_review_source_changed")
                destination_file.write(chunk)
    if source_manifest(root) != entries or source_manifest(source) != entries:
        raise ProjectError("assistant_project_review_source_changed")
    return str(destination), entries, manifest_digest(entries)


LINK_REASON_TEXT = {
    "no_criteria": "本次任务没有验收条件，无法逐条核对。",
    "no_checks": "复核没有按契约逐条给出核对项（checks），无法与证据链接。",
    "incomplete_check": "复核的核对项缺少 criterion / expected / observed。",
    "unresolved_evidence": "复核引用的证据编号（evidence_ids）在本次记录里找不到。",
    "missing_source_read": "核对项没有引用源文件读取（source_read），不足以支撑结论。",
    "missing_execution_evidence": "核对项声称执行过，但没有命令或预览类证据。",
    # WF-36 (V's run `20260925T100011Z-31c5cf71`): this reason used to fire on extra checks too, so
    # "多做几条" read as a gap. Now it fires only when a task criterion was never checked; the
    # sentence says that direction, and says outright that extra checks are not the problem — the
    # reviewer's cheapest way out of a refusal must not be deleting its own diligence.
    "uncovered_criteria": "核对项没有覆盖全部验收条件：有的判据一条都没被核对。多写的额外核对项不算问题。",
    "declared_unverified": "复核自己声明未确认（declared_verdict 不是 pass）。",
}


"""Reasons that mean "the conclusion may be right but it was not packaged as the contract"."""
# WF-21 (V's run `20260925T090449Z-c342308c`, 2026-09-25): the reviewer gave complete `checks[]`
# but cited `evidence_ids` as *human descriptions* of what it ran, so the gate — which requires the
# evidence table's own keys (provider call ids) — refused with `unresolved_evidence` and the
# one-shot repackaging turn never fired, because that reason was not in this set. It is the same
# class of mistake as prose checks: the conclusion may be right and only its packaging was wrong.
LINK_RETRY_REASONS = frozenset({"no_checks", "incomplete_check", "uncovered_criteria",
                                "unresolved_evidence", "missing_source_read"})

CONTRACT_REMINDER = """你上一轮的结论没有按契约逐条给出核对项（checks），系统无法把它与证据链接，所以只能记成「验证不足」。
请**只回复一个 JSON 对象**，不要再解释、不要写别的段落：
{"verdict":"pass|fail|unverified","checks":[{"criterion":"逐字判据","method":"execution|inspection","expected":"预期","observed":"实测观察","evidence_ids":["你本轮真实读取或运行过的 call ID"]}],"findings":["问题、复现或未验"]}
规则不变：checks 必须覆盖全部判据，每条都要引用你**已经做过**的读取或运行；没有实际做过的核对项写 unverified，不要补造证据，也不要为了通过而改结论。"""


def contract_reminder(evidence: Optional[dict] = None, reason: Optional[str] = None) -> str:
    """The one-shot repackaging ask, with host-assigned short IDs (E1/E2) and raw call ids.

    The ids are **data from this review's own record**, never a judgment: the reminder lists the
    keys the gate will accept so a reviewer that described its evidence in words can point at the
    same evidence by short semantic ID (E1, E2, ...) or raw call ID instead of inventing one.
    An empty table adds nothing — the reminder then stays exactly as it was, so a review with no
    evidence at all is not coached.
    """
    text = CONTRACT_REMINDER
    named = LINK_REASON_TEXT.get(str(reason or ""))
    if named:
        # WF-21 second half (V's run `20260925T093144Z-5364b4a9`): the one-shot ask has to name what
        # the gate actually refused, or the reviewer cannot know which reference to add.
        text += f"\n\n本次未通过的原因是：{named}"
    registry = ReviewEvidenceRegistry.from_evidence_dict(evidence)
    catalog_prompt = registry.format_catalog_prompt(lang="zh", include_raw_ids=True)
    if catalog_prompt:
        text += "\n\n" + catalog_prompt
    return text


def needs_contract_correction(result, *, already_corrected=False):
    """Whether this review deserves exactly one "please answer in the contract" turn.

    WF-21 first half (Owner 2026-09-25): in the live delivery chain the reviewer read the frozen
    sources and ran the tool, then wrote its conclusion as prose — so the gate could not link it
    and the person saw only 独立验证不足. The conclusion may be perfectly good; only its shape was
    wrong. So the host asks *once*, in the same reviewer session, for the same conclusion in the
    contract — and only when there is something real to repackage: a retryable link reason and at
    least one source read in this review. It never relaxes what the contract must contain, it never
    asks twice, and a reviewer that produced no evidence at all is not nagged (its refusal stands
    with its named reason).
    """
    if already_corrected or not result:
        return False
    if result.get("evidence_linked"):
        return False
    if result.get("link_reason") not in LINK_RETRY_REASONS:
        return False
    return bool(result.get("source_reads"))


def declared_contract(reply, messages=None):
    """The reviewer's declared JSON, harvested safely from JSON, Markdown fences, prose, or tool calls.

    Only packaging shape is relaxed via `review_evidence.parse_review_report`. What the object must
    contain is unchanged: `checks` still has to be contract-shaped and evidence-linked against host
    observations, or the gate refuses fail-closed with its named reason.
    """
    parsed, _ = parse_review_report(reply, messages)
    return parsed


def review_correction_scope(initial: str, corrected: dict, criteria: list[str]) -> dict | None:
    """Account for the original checks without inferring intent from rewritten wording."""
    def names(rows):
        if not isinstance(rows, list):
            return []
        return [row["criterion"] for row in rows if isinstance(row, dict)
                and isinstance(row.get("criterion"), str) and row["criterion"].strip()]

    declared = declared_contract(corrected["detail"])
    normalized_declared_checks = normalize_checks_for_comparison(
        declared.get("checks"), corrected.get("evidence_short_ids"),
    )
    if normalized_declared_checks != corrected["checks"]:
        return None
    original = names(declared_contract(initial).get("checks"))
    original_counts = Counter(original)
    linked_counts = Counter(names(corrected["checks"]))
    withdrawals = declared.get("withdrawn_checks")
    if not isinstance(withdrawals, list):
        withdrawals = []
    withdrawal_counts = Counter(names(withdrawals))
    reasons = {row["criterion"]: row["reason"].strip() for row in withdrawals
               if isinstance(row, dict) and isinstance(row.get("criterion"), str)
               and isinstance(row.get("reason"), str) and row["reason"].strip()}
    pending, withdrawn = [], []
    for criterion in original:
        if original_counts[criterion] == linked_counts[criterion] == 1:
            continue
        if (original_counts[criterion] == withdrawal_counts[criterion] == 1
                and criterion not in criteria and criterion not in linked_counts and criterion in reasons):
            withdrawn.append({"criterion": criterion, "reason": reasons[criterion]})
        else:
            pending.append(criterion)
    return {"initial_detail": initial, "pending_checks": pending, "withdrawn_checks": withdrawn}


MAX_REVIEW_SPILL_BYTES = 1024 * 1024
MAX_REVIEW_SPILL_TOTAL_BYTES = 4 * MAX_REVIEW_SPILL_BYTES


def _verified_spill_body(message, call_id, *, root, remaining):
    """Read a host-produced result under this exact session root, never a model path.

    The short locator is only a filename. A new producer's complete digest,
    byte/character counts and original call binding are all required; legacy
    metadata cannot be retrospectively upgraded into trusted evidence.
    """
    metas = [message.get(key) for key in ("_spill", "_truncated") if message.get(key) is not None]
    if len(metas) != 1 or not isinstance(metas[0], dict):
        return None, 0, "spill_metadata_invalid"
    meta = metas[0]
    locator = meta.get("locator")
    digest = meta.get("sha256")
    size, chars = meta.get("bytes"), meta.get("total_chars")
    if (meta.get("tool_call_id") != call_id
            or (meta.get("spilled") is not True and meta.get("truncated") is not True)
            or not isinstance(locator, str) or not re.fullmatch(r"spill:[0-9a-f]{16}", locator)
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or digest[:16] != locator[6:]
            or type(size) is not int or size < 0 or size > MAX_REVIEW_SPILL_BYTES or size > remaining
            or type(chars) is not int or chars < 0 or chars > size):
        return None, 0, "spill_binding_invalid"
    if root is None:
        return None, 0, "spill_session_root_unavailable"
    base = Path(root)
    if not base.is_absolute() or ".." in base.parts:
        return None, 0, "spill_session_root_invalid"
    filename = locator[6:] + ".txt"
    if meta.get("path") != str(base / filename):
        return None, 0, "spill_session_mismatch"
    directory = leaf = None
    count = 0
    try:
        directory = os.open(base.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for part in base.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        leaf = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        before = os.fstat(leaf)
        if not stat.S_ISREG(before.st_mode) or before.st_size != size:
            return None, 0, "spill_file_invalid"
        chunks = []
        while count < size:
            chunk = os.read(leaf, min(65536, size - count))
            if not chunk:
                break
            count += len(chunk)
            chunks.append(chunk)
        after = os.fstat(leaf)
        data = b"".join(chunks)
        if (count != size or after.st_size != size or before.st_ino != after.st_ino
                or hashlib.sha256(data).hexdigest() != digest):
            return None, count, "spill_digest_mismatch"
        body = data.decode("utf-8")
        if len(body) != chars:
            return None, count, "spill_character_count_mismatch"
        return body, count, ""
    except (OSError, ValueError, UnicodeError, AttributeError):
        return None, count, "spill_unavailable"
    finally:
        if leaf is not None:
            os.close(leaf)
        if directory is not None:
            os.close(directory)


def _spill_readback_complete(messages, calls, counts, signatures, *, locator, body, after_index):
    """Only actual successful readback pages prove the spilled source reached context."""
    intervals = []
    for index, message in enumerate(messages):
        call_id = message.get("tool_call_id")
        if not isinstance(call_id, str) or not call_id:
            continue
        display = message.get("_display")
        if (index <= after_index or message.get("role") != "tool"
                or not isinstance(display, dict) or display.get("tool_status") != "ok" or counts.get(call_id) != 1
                or len(signatures.get(call_id, ())) != 1
                or message.get("_spill") is not None or message.get("_truncated") is not None):
            continue
        name, arguments, call_index = calls.get(call_id, (None, {}, -1))
        if (name != "read_tool_output" or not after_index < call_index < index
                or arguments.get("locator") != locator):
            continue
        try:
            page = json.loads(message.get("content", ""))
        except (ValueError, TypeError):
            continue
        if not isinstance(page, dict) or page.get("error") or page.get("locator") != locator:
            continue
        start, end = page.get("start"), page.get("end")
        if (type(start) is not int or type(end) is not int or not 0 <= start <= end <= len(body)
                or end - start > 20000 or type(page.get("total_chars")) is not int
                or page.get("total_chars") != len(body) or page.get("text") != body[start:end]
                or arguments.get("start", 0) != start):
            continue
        intervals.append((start, end))
    covered = 0
    for start, end in sorted(intervals):
        if start > covered:
            break
        covered = max(covered, end)
    return covered == len(body)


def _spill_matches_source(body, content, item):
    # The real reader returns raw text for a whole small file and a dictionary
    # for byte pages. Accept only the complete manifest-bound content in either
    # representation; a fetched first page is not the whole source version.
    for candidate in (body, content):
        if not isinstance(candidate, str):
            continue
        try:
            data = candidate.encode("utf-8")
        except UnicodeError:
            continue
        if len(data) == item["bytes"] and hashlib.sha256(data).hexdigest() == item["sha256"]:
            return True
    return False


def collect_review_evidence(
    messages,
    *,
    source,
    manifest,
    supplemental_source=None,
    supplemental_manifest=(),
    spill_root=None,
):
    """Build the host-managed semantic evidence registry (E1, E2, ...) from real tool results."""
    calls = {}
    reads = []
    commands = []
    registry = ReviewEvidenceRegistry()
    source = Path(source).resolve()
    expected_by_path = {item["path"]: item for item in manifest}
    expected = set(expected_by_path)
    supplemental_root = Path(supplemental_source).resolve() if supplemental_source is not None else None
    supplemental_expected = {item["path"]: item for item in supplemental_manifest}
    supplemental_reads = []
    # Only host message sidecars participate in recovery. A result dictionary
    # containing an untrusted field named _spill cannot supply this metadata.
    call_counts, canonical_calls, result_signatures = {}, {}, {}
    for index, message in enumerate(messages):
        for call in (message.get("tool_calls", []) or []) if message.get("role") == "assistant" else []:
            if not isinstance(call, dict):
                continue
            call_id = call.get("id")
            if not isinstance(call_id, str) or not call_id:
                continue
            call_counts[call_id] = call_counts.get(call_id, 0) + 1
            function = call.get("function")
            if not isinstance(function, dict):
                continue
            try:
                arguments = function.get("arguments", {})
                if isinstance(arguments, str):
                    arguments = json.loads(arguments)
                if not isinstance(arguments, dict):
                    continue
                canonical_calls[call_id] = (function.get("name"), arguments, index)
            except (ValueError, TypeError, KeyError):
                continue
        if message.get("role") == "tool" and isinstance(message.get("tool_call_id"), str) and message["tool_call_id"]:
            signature = json.dumps({key: message.get(key) for key in ("content", "_display", "_spill", "_truncated")}, sort_keys=True)
            result_signatures.setdefault(message.get("tool_call_id"), set()).add(signature)
    seen_results, spill_failures = set(), {}
    recovered_bytes = 0
    for index, message in enumerate(messages):
        for call in (message.get("tool_calls", []) or []) if message.get("role") == "assistant" else []:
            if not isinstance(call, dict) or not isinstance(call.get("function"), dict):
                continue
            if not isinstance(call.get("id"), str) or not call["id"]:
                continue
            function = call["function"]
            try:
                arguments = function.get("arguments", {})
                if isinstance(arguments, str):
                    arguments = json.loads(arguments)
                if isinstance(arguments, dict):
                    calls[call["id"]] = (function.get("name"), arguments)
            except (ValueError, TypeError, KeyError):
                continue
        display = message.get("_display")
        if message.get("role") != "tool" or not isinstance(display, dict) or display.get("tool_status") != "ok":
            continue
        call_id = message.get("tool_call_id")
        if not isinstance(call_id, str) or not call_id:
            continue
        if call_id in seen_results:
            continue
        seen_results.add(call_id)
        name, arguments = calls.get(call_id, (None, {}))
        spilled = message.get("_spill") is not None or message.get("_truncated") is not None
        body = None
        # Explicit session root opts this ordinary followup into recovery. The
        # existing managed-review callers retain their prior inline behavior.
        if spilled and spill_root is not None and name in {"run_shell", "read_file"}:
            if call_counts.get(call_id) != 1 or len(result_signatures.get(call_id, ())) != 1:
                spill_failures[call_id] = "spill_call_ambiguous"
                continue
            body, used, reason = _verified_spill_body(message, call_id, root=spill_root,
                                                      remaining=MAX_REVIEW_SPILL_TOTAL_BYTES - recovered_bytes)
            recovered_bytes += used
            if body is None:
                spill_failures[call_id] = reason
                continue
            if name == "read_file":
                meta = message.get("_spill") or message.get("_truncated")
                if not _spill_readback_complete(messages, canonical_calls, call_counts, result_signatures,
                                                locator=meta["locator"], body=body, after_index=index):
                    spill_failures[call_id] = "spill_source_not_fully_retrieved"
                    continue
        try:
            value = json.loads(body if body is not None else message.get("content", "{}"))
        except (ValueError, TypeError):
            value = {"content": body if body is not None else message.get("content", "")} if name == "read_file" else {}
        if body is not None and name == "read_file":
            # A source can itself be JSON; its error/content fields are data.
            # Manifest matching below distinguishes it from a reader envelope.
            value = {"content": value.get("content", body) if isinstance(value, dict) else body}
        if name == "read_file" and isinstance(value, str):
            value = {"content": value}
        if not isinstance(value, dict) or value.get("error"):
            continue
        if name == "read_file":
            target = (source.parent / str(arguments.get("path", ""))).resolve()
            try:
                relative = str(target.relative_to(source))
            except ValueError:
                if supplemental_root is not None and (value.get("content") or body):
                    try:
                        relative = str(target.relative_to(supplemental_root))
                    except ValueError:
                        continue
                    if relative in supplemental_expected:
                        item = supplemental_expected[relative]
                        if body is not None and not _spill_matches_source(body, value.get("content"), item):
                            spill_failures[call_id] = "spill_source_not_complete_version"
                            continue
                        observed = {k: item[k] for k in ("path", "bytes", "sha256")}
                        observed["tool_call_id"] = message["tool_call_id"]
                        supplemental_reads.append(observed)
                        registry.register(
                            message["tool_call_id"],
                            tool_name="read_file",
                            kind="supplemental_read",
                            target_path=relative,
                            sha256=str(item.get("sha256") or ""),
                            size_bytes=int(item.get("bytes") or 0),
                            extra=dict(observed, kind="supplemental_read"),
                        )
                continue
            if relative in expected and (value.get("content") or body):
                item = expected_by_path[relative]
                if body is not None and not _spill_matches_source(body, value.get("content"), item):
                    spill_failures[call_id] = "spill_source_not_complete_version"
                    continue
                reads.append(relative)
                registry.register(
                    message["tool_call_id"],
                    tool_name="read_file",
                    kind="source_read",
                    target_path=relative,
                    sha256=str(item.get("sha256") or ""),
                    size_bytes=int(item.get("bytes") or 0),
                    extra={"kind": "source_read", "path": relative},
                )
        if name == "run_shell" and value.get("exit_code", value.get("returncode")) == 0:
            if body is not None and (type(value.get("exit_code", value.get("returncode"))) is not int
                    or value.get("timed_out", False) is not False
                    or value.get("refused") or not isinstance(arguments.get("command"), str)
                    or not arguments["command"].strip() or value.get("command") != arguments["command"]):
                spill_failures[call_id] = "spill_execution_result_mismatch"
                continue
            commands.append(str(arguments.get("command", ""))[:1000])
            registry.register(
                message["tool_call_id"],
                tool_name="run_shell",
                kind="command",
                target_path=commands[-1],
                extra={"kind": "command", "command": commands[-1],
                       "exit_code": 0, "output": str(value.get("output", ""))[:2000]},
            )
        if (name == "project_preview" and value.get("ok") is True
                and arguments.get("action", "inspect") in {"inspect", "click", "fill", "upload"}
                and isinstance(value.get("url"), str) and value["url"].startswith("http://127.0.0.1:")
                and isinstance(value.get("text"), str) and isinstance(value.get("controls"), list)):
            action = arguments.get("action", "inspect")
            target_label = str(arguments.get("target", ""))[:200]
            registry.register(
                message["tool_call_id"],
                tool_name="project_preview",
                kind="project_preview",
                target_path=target_label or value["url"],
                extra={
                    "kind": "project_preview", "action": action,
                    "target": target_label, "url": value["url"],
                    "observed_text": value["text"][:2000], "screenshot": str(value.get("screenshot", "")),
                },
            )
    return registry, reads, supplemental_reads, commands, spill_failures


def assessment(reply, messages, *, source, manifest, criteria=(), require_evidence=False,
               supplemental_source=None, supplemental_manifest=(), spill_root=None):
    """Link an assessment to actual observations; never certify its semantics.

    Tool results are the engine's completed messages, not model-provided evidence
    counts. Supports host-assigned short semantic IDs (E1, E2, ...), raw provider
    call IDs, fenced JSON blocks, and structured `submit_review_report` tool calls,
    while remaining strictly fail-closed for any unknown or unverified citation.
    """
    registry, reads, supplemental_reads, commands, spill_failures = collect_review_evidence(
        messages,
        source=source,
        manifest=manifest,
        supplemental_source=supplemental_source,
        supplemental_manifest=supplemental_manifest,
        spill_root=spill_root,
    )
    evidence = registry.to_evidence_map()
    declared, submission_source = parse_review_report(reply, messages)
    checks = declared.get("checks", [])
    # WF-21: when this gate refuses to link a conclusion the user was told only 独立验证不足, which
    # cannot be acted on. Every refusal now carries a machine-readable reason plus one sentence
    # naming the evidence class that is missing.
    link_reason = None
    if not criteria:
        link_reason = "no_criteria"
    elif not isinstance(checks, list) or len(checks) < len(criteria):
        link_reason = "no_checks"
    linked = link_reason is None
    covered = set()
    normalized_checks = []
    check_evidence_short_ids = []
    unresolved_ids = []
    if linked:
        for check in checks:
            if (not isinstance(check, dict) or not all(isinstance(check.get(key), str) and check[key].strip()
                    for key in ("criterion", "expected", "observed"))):
                link_reason, linked = "incomplete_check", False
                break
            raw_refs = check.get("evidence_ids")
            if (not isinstance(raw_refs, list)
                    or (require_evidence and not raw_refs)):
                link_reason, linked = "unresolved_evidence", False
                break
            resolved_raw, resolved_short, bad_refs = registry.resolve_ids(raw_refs)
            if bad_refs:
                unresolved_ids.extend(bad_refs)
                link_reason, linked = "unresolved_evidence", False
                break
            kinds = {evidence[key]["kind"] for key in resolved_raw}
            method = check.get("method")
            if method not in {"inspection", "execution"}:
                link_reason, linked = "incomplete_check", False
                break
            if method == "execution" and not kinds.intersection({"command", "project_preview"}):
                link_reason, linked = "missing_execution_evidence", False
                break
            covered.add(check["criterion"])
            normalized_checks.append(dict(check, evidence_ids=resolved_raw))
            check_evidence_short_ids.append(resolved_short)
        if linked and not reads:
            # WF-21 (V's run `20260925T094318Z-06e1827f`): requiring a `source_read` on **every**
            # check is stricter than the contract's own wording and refused a conclusion whose
            # execution checks cited only the command they ran. What the evidence must establish is
            # that this review read the source somewhere and that every cited key exists — a review
            # that read nothing still cannot link, and an invented key is still refused above.
            link_reason, linked = "missing_source_read", False
        if linked and set(criteria) - covered:
            # WF-21 third gate (V's run `20260925T100011Z-31c5cf71`): the membership test used to
            # refuse any check whose `criterion` was not one of the task's own, so a reviewer that
            # covered all six criteria verbatim **and** added two checks it had labelled as extras
            # was answered `uncovered_criteria` — diligence recorded as a gap. Coverage is a
            # superset question: every task criterion has to appear, extras are allowed, and every
            # check (extras included) still has to clear the key/method/execution gates above. The
            # extras are carried in the record as `extra_checks` so nobody has to infer them.
            link_reason, linked = "uncovered_criteria", False
    final_checks = normalized_checks if linked else (checks if isinstance(checks, list) else [])
    claim = declared.get("verdict", "unverified")
    known = set(criteria)
    extras = [check["criterion"] for check in final_checks if isinstance(check, dict)
              and isinstance(check.get("criterion"), str) and check["criterion"] not in known]
    verdict = "unverified"
    if claim == "fail":
        verdict = "needs_work"
    elif claim == "pass" and linked:
        verdict = "assessment_recorded"
    elif linked and claim != "pass":
        link_reason = "declared_unverified"
    result = {"verdict": verdict, "declared_verdict": claim, "evidence_linked": bool(linked),
            "link_reason": link_reason, "link_reason_text": LINK_REASON_TEXT.get(link_reason, ""),
            "source_reads": sorted(set(reads)), "supplemental_reads": supplemental_reads,
            "validation_commands": commands,
            "evidence": evidence,
            "evidence_catalog": registry.to_catalog(),
            "evidence_short_ids": registry.to_short_id_map(),
            "check_evidence_short_ids": check_evidence_short_ids if linked else [],
            "submission_source": submission_source,
            "checks": final_checks,
            "extra_checks": extras,
            "findings": declared.get("findings", []) if isinstance(declared.get("findings"), list) else [],
            "detail": reply, "accepted": False, "machine_verified": False}
    if unresolved_ids:
        result["unresolved_evidence_ids"] = unresolved_ids
    if spill_failures:
        result["evidence_failures"] = spill_failures
    return result

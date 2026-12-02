"""Turn-level file checkpoints, line-level diffs, and safe one-click rewind over ``coworker.recovery``.

``RecoveryStore`` captures one pre-modification snapshot per file per turn
(``begin_turn()`` + ``snapshot()``), records newly created files (``record_created_file()``),
and stores post-turn workspace change summaries (``record_turn_changes()``). This module
aggregates those per-turn events into turn checkpoints and provides:

1. **Line-level Diffs (``checkpoint_diff`` / ``session_changes``)** — reuses
   ``coworker.projects.deliverable_views.compute_text_diff`` to emit ``TextDiffView``-compatible
   unified diffs and structured hunks for a single turn or cumulatively across a session, while
   honestly marking binary, oversized, truncated, or baseline-unavailable files.
2. **Preview (``dry_run=True``)** — inspects every modified and created file in that turn,
   computes exact byte sizes, byte deltas, and SHA-256 digests against the live workspace
   without touching disk or the manifest.
3. **Atomic Dual-Mode Rewind (``dry_run=False``)** — fails closed on missing/corrupted
   snapshots, unsafe destinations, or running sessions (for ``files_and_conversation``):
   - Modified/deleted files: saves a reverse protective backup snapshot (``rewind-backup-*``),
     stages copies inside each target's parent directory, verifies SHA-256 before and after
     ``os.replace``, and rolls back all targets if any single step fails mid-flight.
   - Newly created files: moves them into ``RecoveryStore.trash()`` (never permanently
     unlinks them), with full rollback if any step fails mid-flight.
   - Optional ``restore_mode="files_and_conversation"``: after all file restorations succeed,
     backs up and truncates ``SessionStore`` messages to ``pre_turn_message_count`` and resets
     in-memory ``engine.messages``.

Honesty boundary (不假装): turn checkpoints ONLY cover changes tracked within KDNA Work's
recovery/snapshot boundary. Changes made in an external terminal, external editor, uncaptured
large-repo shell mutations, or a sub-agent's independent executor are explicitly disclosed.
"""

from __future__ import annotations

from contextlib import nullcontext
import logging
import os
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .projects.deliverable_views import compute_text_diff
from .recovery import (
    RECOVERY_COVERAGE,
    RecoveryError,
    RecoveryStore,
    TrashEntry,
    _copy_snapshot_entry,
    _entry_version,
    _file_sha256,
    make_recovery_store,
    tree_bytes,
)
from .workspace_snapshot import (
    MAX_FILE_BYTES,
    _normalize_os_root_alias,
    bytes_sha256,
    file_sha256,
    has_any_symlink_ancestor,
    has_symlink_component,
    is_binary_bytes,
    is_binary_file,
    read_git_head_bytes,
    safe_read_bytes,
)

logger = logging.getLogger(__name__)

CHECKPOINT_ID_PREFIX = "chk-"
MAX_TURN_CHECKPOINTS = 50

VALID_RESTORE_MODES: tuple[str, ...] = ("files_only", "files_and_conversation")
VALID_CHANGE_SCOPES: tuple[str, ...] = ("last_turn", "session")

_PROTECTIVE_REASONS = frozenset({"pre-restore", "pre-rewind"})
_PROTECTIVE_SOURCES = frozenset({"restore_snapshot", "rewind_turn_files"})
_PROTECTIVE_RUN_PREFIXES = ("restore-", "rewind-backup-", "rewind-conv-")

HONEST_SCOPE_NOTICE = (
    "仅覆盖本轮中经 KDNA Work 文件工具（写入、替换、补丁）执行前自动留存快照的改动；"
    "不覆盖你在外部终端、编辑器或非工具 shell 命令中做的修改。"
    "执行回退前会自动为当前文件保存一份反向保护快照，误点时可再撤销。"
)

TURN_CHECKPOINT_COVERAGE: dict[str, Any] = {
    "covered": [
        "本轮经 KDNA Work 文件工具（write_file / replace_in_file / apply_patch / apply_unified_diff）"
        "修改前自动保存的整文件快照",
        "回退执行前为当前文件自动保存的反向保护快照（可用于撤销本次回退）",
    ],
    "not_covered": [
        "外部终端、其他编辑器或外部进程对工作区文件所做的修改",
        "非文件工具执行的任意 shell 命令改写（如脚本自行写盘、构建产物清理、mv 覆盖等）",
        "子代理独立执行器绕过本恢复存储所做的文件改动",
        "本轮中未留存改前快照的新建文件或超出快照保留策略已被自动清理的早期轮次",
    ],
    "recovery_layer": RECOVERY_COVERAGE,
}

EXTENDED_TURN_CHECKPOINT_COVERAGE: dict[str, Any] = {
    "covered": [
        *TURN_CHECKPOINT_COVERAGE["covered"],
        "本轮经 office_document 与受控工作区变化追踪记录的新建文件（回退时移入恢复回收站，永不直接永久删除）",
        "经受控壳层基线缓存（小工作区 <=2,000 文件且 <=32 MiB）或安全 git cat-file 记录的 run_shell 文件变更",
        "可选连同对话历史回退（files_and_conversation）：先完整回退文件并备份原对话，再截断至轮次前消息边界",
    ],
    "not_covered": [
        "外部终端、其他编辑器或外部进程在受控轮次之外所做的修改",
        "超大工作区触发扫描上限（>10,000 文件或 >350ms）被截断的部分文件或无改前基线的非 Git 大仓脚本改写",
        "子代理独立执行器绕过本恢复存储所做的文件改动",
        "超过 2 MiB 或二进制文件（如 .docx/.xlsx/.pptx/.pdf/.png/.zip/.kdna）仅追踪增删改与 SHA-256，不生成文本行级 Diff",
    ],
    "restore_modes": list(VALID_RESTORE_MODES),
    "recovery_layer": RECOVERY_COVERAGE,
}

REWIND_REASON_TEXT: dict[str, str] = {
    "unknown_checkpoint": "找不到这个轮次检查点——它可能不存在，或关联的快照已被清理。",
    "empty_checkpoint": "这个轮次检查点没有可回退的文件快照。",
    "payload_missing": "部分文件的快照内容已不在本地恢复存储中（可能已被保留策略清理），已中止回退。",
    "snapshot_corrupted": "快照内容 SHA-256 校验未通过，为保护当前文件已中止回退。",
    "unsafe_destination": "目标路径位置已变化或指向受保护目录，已拒绝覆盖。",
    "store_disabled": "恢复保护功能当前已关闭，无法在回退前保存反向保护快照，已中止回退。",
    "destination_changed": "保存反向保护快照期间目标文件发生了并发改动，已中止回退。",
    "rewind_failed": "回退执行失败，已尽力保持原文件状态。",
    "invalid_restore_mode": "不支持的回退模式，请选用 files_only 或 files_and_conversation。",
    "invalid_scope": "不支持的变更范围，请选用 last_turn 或 session。",
    "session_running": "当前会话仍在运行中，无法连同对话历史回退；请等待本轮结束或先停止后再试。",
    "conversation_boundary_unavailable": "该检查点未记录轮次前对话消息数，无法安全截断对话；请改用「仅回退文件」。",
    "conversation_rewind_failed": "对话历史保护备份或截断失败，已尽力回滚文件改动；若需手动恢复请使用返回中的保护备份标识。",
}


class _SessionRunningError(RuntimeError):
    """Raised when the target session enters running state before conversation truncation."""


class _ConversationRewindError(RuntimeError):
    """Raised when Phase 5 conversation backup/truncation fails cleanly."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason


def _strict_nonneg_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def checkpoint_id_for_run(run: str) -> str:
    clean = str(run or "").strip()
    if clean.startswith(CHECKPOINT_ID_PREFIX):
        return clean
    return f"{CHECKPOINT_ID_PREFIX}{clean}"


def _run_from_checkpoint_id(checkpoint_id: str) -> str:
    raw = str(checkpoint_id or "").strip()
    if raw.startswith(CHECKPOINT_ID_PREFIX):
        return raw[len(CHECKPOINT_ID_PREFIX):]
    return raw


def _is_protective_backup(event: dict[str, Any]) -> bool:
    reason = str(event.get("reason") or "")
    source = str(event.get("source") or "")
    run = str(event.get("run") or "")
    return (
        reason in _PROTECTIVE_REASONS
        or source in _PROTECTIVE_SOURCES
        or run.startswith(_PROTECTIVE_RUN_PREFIXES)
    )


def _is_safe_destination(
    store: RecoveryStore,
    original: Path,
    *,
    workspace: str = "",
) -> bool:
    raw_text = str(original or "")
    if not raw_text or "\x00" in raw_text:
        return False
    if not original.is_absolute() or ".." in original.parts:
        return False
    norm = _normalize_os_root_alias(original)
    if norm == store.root or store.root in norm.parents or norm in store.root.parents:
        return False
    if norm.is_symlink() or has_any_symlink_ancestor(norm, check_final=True):
        return False
    try:
        if norm.parent.exists() and norm.parent.resolve() != norm.parent:
            return False
    except OSError:
        return False
    if workspace and str(workspace).strip():
        if has_symlink_component(workspace, norm, check_final=True):
            return False
        try:
            ws_root = Path(workspace).expanduser().resolve()
            rel = norm.resolve(strict=False).relative_to(ws_root)
            if rel == Path("."):
                return False
        except (OSError, ValueError):
            return False
    return True


def _parent_dir_identity(parent: Path) -> Optional[tuple[int, int]]:
    """Open ``parent`` with ``O_DIRECTORY | O_NOFOLLOW`` and return ``(st_dev, st_ino)``."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(parent, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        return (st.st_dev, st.st_ino)
    except OSError:
        return None
    finally:
        os.close(fd)


def _refusal(checkpoint_id: str, reason: str, *, extra: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": False,
        "turn_checkpoint_id": str(checkpoint_id or ""),
        "reason": reason,
        "code": reason,
        "text": REWIND_REASON_TEXT.get(reason, REWIND_REASON_TEXT["rewind_failed"]),
        "error": REWIND_REASON_TEXT.get(reason, REWIND_REASON_TEXT["rewind_failed"]),
        "scope_notice": HONEST_SCOPE_NOTICE,
        "coverage": TURN_CHECKPOINT_COVERAGE,
        "extended_coverage": EXTENDED_TURN_CHECKPOINT_COVERAGE,
    }
    if extra:
        payload.update(extra)
    return payload


def _is_session_running(manager: Any, session_id: str) -> bool:
    if manager is None or not session_id:
        return False
    is_running = getattr(manager, "is_running", None)
    if callable(is_running):
        try:
            if is_running(session_id):
                return True
        except Exception:  # noqa: BLE001
            pass
    resolving = getattr(manager, "_resolving_sessions", None)
    if isinstance(resolving, dict) and resolving.get(session_id):
        return True
    return False


@dataclass
class _RawCheckpoint:
    run: str
    turn_checkpoint_id: str
    session_id: str
    turn_index: int
    created_at: float
    reverted_at: Optional[float]
    backup_checkpoint_id: Optional[str]
    is_backup_run: bool
    snapshots: list[dict[str, Any]]
    created_files: list[dict[str, Any]] = field(default_factory=list)
    summary_event: Optional[dict[str, Any]] = None
    pre_turn_message_count: Optional[int] = None
    workspace: str = ""
    scan_truncated: bool = False
    truncation_reason: str = ""
    shell_baseline_mode: str = ""


def _collect_raw_checkpoints(
    store: RecoveryStore,
    *,
    include_backups: bool = False,
) -> list[_RawCheckpoint]:
    events = store._events()

    reverted_by_run: dict[str, dict[str, Any]] = {}
    for ev in events:
        if ev.get("kind") == "turn_checkpoint_reverted":
            run = str(ev.get("run") or "")
            if run:
                reverted_by_run[run] = ev

    grouped_snapshots: dict[str, list[dict[str, Any]]] = {}
    grouped_created: dict[str, list[dict[str, Any]]] = {}
    summary_by_run: dict[str, dict[str, Any]] = {}
    run_order: list[str] = []
    run_earliest_at: dict[str, float] = {}
    backup_runs: set[str] = set()

    def _register_run(run_key: str, at_val: float) -> None:
        if run_key not in run_earliest_at:
            run_order.append(run_key)
            run_earliest_at[run_key] = at_val
        elif at_val < run_earliest_at[run_key]:
            run_earliest_at[run_key] = at_val

    for ev in events:
        kind = ev.get("kind")
        if kind not in {"snapshot", "turn_file_created", "turn_checkpoint_summary"}:
            continue
        run = str(ev.get("run") or "").strip()
        if not run:
            continue
        is_backup = _is_protective_backup(ev)
        if is_backup:
            backup_runs.add(run)
            if not include_backups:
                continue
        at_val = float(ev.get("at") or 0.0)
        if kind == "snapshot":
            _register_run(run, at_val)
            grouped_snapshots.setdefault(run, []).append(ev)
        elif kind == "turn_file_created":
            _register_run(run, at_val)
            grouped_created.setdefault(run, []).append(ev)
        elif kind == "turn_checkpoint_summary":
            has_any_change = bool(
                ev.get("added") or ev.get("modified") or ev.get("deleted")
            )
            if has_any_change or run in grouped_snapshots or run in grouped_created:
                _register_run(run, at_val)
            summary_by_run[run] = ev

    chronological_runs = sorted(
        run_order,
        key=lambda r: (run_earliest_at.get(r, 0.0), run_order.index(r)),
    )

    next_turn_by_session: dict[str, int] = {}
    raw_list: list[_RawCheckpoint] = []

    for run in chronological_runs:
        snap_rows = sorted(
            grouped_snapshots.get(run, []),
            key=lambda item: (int(item.get("seq") or 0), float(item.get("at") or 0.0)),
        )
        created_rows = sorted(
            grouped_created.get(run, []),
            key=lambda item: float(item.get("at") or 0.0),
        )
        summary_ev = summary_by_run.get(run)

        deduped_snaps: list[dict[str, Any]] = []
        seen_snap_paths: set[str] = set()
        session_id = ""
        recorded_turn_index: Optional[int] = None
        pre_turn_message_count: Optional[int] = None

        def _extract_meta(row: dict[str, Any]) -> None:
            nonlocal session_id, recorded_turn_index, pre_turn_message_count
            if not session_id and row.get("session_id"):
                session_id = str(row["session_id"])
            if recorded_turn_index is None and row.get("turn_index") is not None:
                try:
                    parsed = int(row["turn_index"])
                    if parsed > 0:
                        recorded_turn_index = parsed
                except (TypeError, ValueError):
                    pass
            if pre_turn_message_count is None and row.get("pre_turn_message_count") is not None:
                parsed_count = _strict_nonneg_int(row.get("pre_turn_message_count"))
                if parsed_count is not None:
                    pre_turn_message_count = parsed_count

        for row in snap_rows:
            _extract_meta(row)
            src = str(row.get("src") or "")
            if not src or src in seen_snap_paths:
                continue
            seen_snap_paths.add(src)
            deduped_snaps.append(row)

        deduped_created: list[dict[str, Any]] = []
        seen_created_paths: set[str] = set()
        for row in created_rows:
            _extract_meta(row)
            src = str(row.get("src") or "")
            if not src or src in seen_snap_paths or src in seen_created_paths:
                continue
            seen_created_paths.add(src)
            deduped_created.append(row)

        workspace = ""
        scan_truncated = False
        truncation_reason = ""
        shell_baseline_mode = ""
        has_summary_changes = False
        if summary_ev is not None:
            _extract_meta(summary_ev)
            workspace = str(summary_ev.get("workspace") or "")
            scan_truncated = bool(summary_ev.get("truncated", False))
            truncation_reason = str(summary_ev.get("truncation_reason") or "")
            shell_baseline_mode = str(summary_ev.get("shell_baseline_mode") or "")
            has_summary_changes = bool(
                summary_ev.get("added") or summary_ev.get("modified") or summary_ev.get("deleted")
            )
            # Also promote summary `added` entries not already in snapshots/created_files.
            for added_item in summary_ev.get("added") or ():
                if not isinstance(added_item, dict):
                    continue
                src = str(added_item.get("path") or "")
                if not src or src in seen_snap_paths or src in seen_created_paths:
                    continue
                seen_created_paths.add(src)
                deduped_created.append(
                    {
                        "kind": "turn_file_created",
                        "id": str(summary_ev.get("id") or ""),
                        "run": run,
                        "src": src,
                        "source": "workspace_snapshot",
                        "reason": "created-in-turn",
                        "at": float(summary_ev.get("at") or 0.0),
                    }
                )

        if not deduped_snaps and not deduped_created and not has_summary_changes:
            continue

        is_backup = run in backup_runs
        if is_backup:
            turn_index = 0
        elif recorded_turn_index is not None:
            turn_index = recorded_turn_index
            next_turn_by_session[session_id] = max(
                next_turn_by_session.get(session_id, 0), turn_index
            )
        else:
            turn_index = next_turn_by_session.get(session_id, 0) + 1
            next_turn_by_session[session_id] = turn_index

        reverted = reverted_by_run.get(run)
        timestamps = [float(item.get("at") or 0.0) for item in deduped_snaps]
        timestamps.extend(float(item.get("at") or 0.0) for item in deduped_created)
        if summary_ev is not None and summary_ev.get("at"):
            timestamps.append(float(summary_ev.get("at") or 0.0))
        created_at = min(timestamps) if timestamps else run_earliest_at.get(run, 0.0)

        raw_list.append(
            _RawCheckpoint(
                run=run,
                turn_checkpoint_id=checkpoint_id_for_run(run),
                session_id=session_id,
                turn_index=turn_index,
                created_at=created_at,
                reverted_at=float(reverted["reverted_at"]) if reverted and reverted.get("reverted_at") else None,
                backup_checkpoint_id=(
                    str(reverted["backup_checkpoint_id"])
                    if reverted and reverted.get("backup_checkpoint_id")
                    else None
                ),
                is_backup_run=is_backup,
                snapshots=deduped_snaps,
                created_files=deduped_created,
                summary_event=summary_ev,
                pre_turn_message_count=pre_turn_message_count,
                workspace=workspace,
                scan_truncated=scan_truncated,
                truncation_reason=truncation_reason,
                shell_baseline_mode=shell_baseline_mode,
            )
        )

    return raw_list


def _inspect_snapshot_entry(
    store: RecoveryStore, row: dict[str, Any], *, workspace: str = ""
) -> dict[str, Any]:
    """Inspect one snapshot record vs live disk state. Never exposes ``dst``."""
    snapshot_id = str(row.get("id") or "")
    src_str = str(row.get("src") or "")
    dst_str = str(row.get("dst") or "")
    source_path = Path(dst_str) if dst_str else Path("")
    target_path = Path(src_str) if src_str else Path("")

    payload_safe = bool(dst_str) and not has_symlink_component(store.root, source_path, check_final=True)
    payload_exists = payload_safe and (_entry_version(source_path) is not None)
    is_dir = bool(payload_exists and source_path.is_dir() and not source_path.is_symlink())
    recorded_sha256 = str(row.get("sha256") or "")
    actual_snapshot_sha256 = _file_sha256(source_path) if (payload_exists and not is_dir) else ""

    corrupted = bool(
        payload_exists
        and not is_dir
        and recorded_sha256
        and actual_snapshot_sha256
        and actual_snapshot_sha256 != recorded_sha256
    )
    snapshot_sha256 = actual_snapshot_sha256 or recorded_sha256
    snapshot_bytes = tree_bytes(source_path) if payload_exists else int(row.get("bytes") or 0)

    safe_dest = _is_safe_destination(store, target_path, workspace=workspace)
    if safe_dest:
        current_exists = bool(src_str) and (_entry_version(target_path) is not None)
        current_is_dir = bool(current_exists and target_path.is_dir() and not target_path.is_symlink())
        current_bytes = tree_bytes(target_path) if current_exists else 0
        current_sha256 = _file_sha256(target_path) if (current_exists and not current_is_dir) else ""
    else:
        current_exists = False
        current_is_dir = False
        current_bytes = 0
        current_sha256 = ""

    if not payload_exists:
        issue = "payload_missing"
    elif corrupted:
        issue = "snapshot_corrupted"
    elif not safe_dest:
        issue = "unsafe_destination"
    else:
        issue = ""

    already_matching = bool(
        not issue
        and current_exists
        and not is_dir
        and not current_is_dir
        and snapshot_sha256
        and current_sha256 == snapshot_sha256
    )
    action = "blocked" if issue else ("unchanged" if already_matching else "restore")

    return {
        "snapshot_id": snapshot_id,
        "path": src_str,
        "change_type": "deleted" if not current_exists else "modified",
        "source": str(row.get("source") or ""),
        "reason": str(row.get("reason") or ""),
        "at": float(row.get("at") or 0.0),
        "is_dir": is_dir,
        "bytes": snapshot_bytes,
        "snapshot_bytes": snapshot_bytes,
        "snapshot_sha256": snapshot_sha256,
        "current_exists": current_exists,
        "current_bytes": current_bytes,
        "current_sha256": current_sha256,
        "bytes_delta": snapshot_bytes - current_bytes,
        "payload_available": payload_exists and not corrupted,
        "will_change": action == "restore",
        "action": action,
        "issue": issue,
    }


def _inspect_created_entry(
    store: RecoveryStore, row: dict[str, Any], *, workspace: str = ""
) -> dict[str, Any]:
    """Inspect one newly-created-in-turn record vs live disk state. Never exposes store paths."""
    src_str = str(row.get("src") or row.get("path") or "")
    target_path = Path(src_str) if src_str else Path("")

    safe_dest = _is_safe_destination(store, target_path, workspace=workspace)
    if safe_dest:
        current_exists = bool(src_str) and (_entry_version(target_path) is not None)
        current_is_dir = bool(current_exists and target_path.is_dir() and not target_path.is_symlink())
        current_bytes = tree_bytes(target_path) if current_exists else 0
        current_sha256 = _file_sha256(target_path) if (current_exists and not current_is_dir) else ""
    else:
        current_exists = False
        current_is_dir = False
        current_bytes = 0
        current_sha256 = ""

    issue = "unsafe_destination" if not safe_dest else ""
    action = "blocked" if issue else ("trash" if current_exists else "unchanged")

    return {
        "snapshot_id": "",
        "created_event_id": str(row.get("id") or ""),
        "path": src_str,
        "change_type": "created",
        "source": str(row.get("source") or ""),
        "reason": str(row.get("reason") or "created-in-turn"),
        "at": float(row.get("at") or 0.0),
        "is_dir": current_is_dir,
        "bytes": current_bytes,
        "snapshot_bytes": 0,
        "snapshot_sha256": "",
        "current_exists": current_exists,
        "current_bytes": current_bytes,
        "current_sha256": current_sha256,
        "bytes_delta": -current_bytes,
        "payload_available": True,
        "will_change": action == "trash",
        "action": action,
        "issue": issue,
    }


def _is_raw_checkpoint_restorable(store: RecoveryStore, raw: _RawCheckpoint) -> bool:
    snap_files = [_inspect_snapshot_entry(store, row, workspace=raw.workspace) for row in raw.snapshots]
    created_files = [_inspect_created_entry(store, row, workspace=raw.workspace) for row in raw.created_files]
    return (
        bool(snap_files or created_files)
        and all(not f["issue"] for f in snap_files)
        and all(not f["issue"] for f in created_files)
    )


def _serialize_checkpoint(store: RecoveryStore, raw: _RawCheckpoint) -> dict[str, Any]:
    snap_files = [_inspect_snapshot_entry(store, row, workspace=raw.workspace) for row in raw.snapshots]
    created_files = [_inspect_created_entry(store, row, workspace=raw.workspace) for row in raw.created_files]
    covered_paths = {f["path"] for f in snap_files} | {f["path"] for f in created_files}

    extra_summary_paths: set[str] = set()
    if raw.summary_event is not None:
        for bucket in ("modified", "deleted"):
            for entry in raw.summary_event.get(bucket) or ():
                if isinstance(entry, dict) and entry.get("path"):
                    path_str = str(entry["path"])
                    if path_str not in covered_paths:
                        extra_summary_paths.add(path_str)

    has_restorable_entries = bool(snap_files or created_files)
    restorable = has_restorable_entries and all(not f["issue"] for f in snap_files) and all(
        not f["issue"] for f in created_files
    )
    return {
        "turn_checkpoint_id": raw.turn_checkpoint_id,
        "run": raw.run,
        "session_id": raw.session_id,
        "turn_index": raw.turn_index,
        "created_at": raw.created_at,
        "reverted_at": raw.reverted_at,
        "backup_checkpoint_id": raw.backup_checkpoint_id,
        "file_count": len(snap_files) + len(created_files) + len(extra_summary_paths),
        "restorable": restorable,
        "can_restore": restorable,
        "pre_turn_message_count": raw.pre_turn_message_count,
        "can_restore_conversation": bool(restorable and raw.pre_turn_message_count is not None and raw.session_id),
        "truncated": raw.scan_truncated,
        "truncation_reason": raw.truncation_reason,
        "truncated_reason": raw.truncation_reason,
        "shell_baseline_mode": raw.shell_baseline_mode,
        "modified_files": [
            {
                "snapshot_id": f["snapshot_id"],
                "path": f["path"],
                "bytes": f["bytes"],
                "sha256": f["snapshot_sha256"],
                "current_exists": f["current_exists"],
                "current_bytes": f["current_bytes"],
                "current_sha256": f["current_sha256"],
                "will_change": f["will_change"],
                "is_dir": f["is_dir"],
                "source": f["source"],
                "at": f["at"],
                "payload_available": f["payload_available"],
            }
            for f in snap_files
        ],
        "created_files": [
            {
                "path": f["path"],
                "bytes": f["current_bytes"],
                "sha256": f["current_sha256"],
                "current_exists": f["current_exists"],
                "will_change": f["will_change"],
                "is_dir": f["is_dir"],
                "source": f["source"],
                "at": f["at"],
            }
            for f in created_files
        ],
    }


def list_turn_checkpoints(
    store: Optional[RecoveryStore] = None,
    *,
    session_id: Optional[str] = None,
    limit: int = MAX_TURN_CHECKPOINTS,
    session_allowed: Optional[Callable[[str], bool]] = None,
) -> dict[str, Any]:
    """List turn-level checkpoints (newest first), optionally scoped to one session."""
    active_store = store or make_recovery_store()
    bound_limit = max(1, int(limit))
    raw = _collect_raw_checkpoints(active_store, include_backups=False)
    filter_sid = str(session_id or "").strip()
    if filter_sid:
        raw = [cp for cp in raw if cp.session_id == filter_sid]
    if session_allowed is not None:
        raw = [cp for cp in raw if not cp.session_id or session_allowed(cp.session_id)]
    raw.sort(key=lambda cp: (cp.created_at, cp.turn_index), reverse=True)
    total = len(raw)
    selected = raw[:bound_limit]
    checkpoints = [_serialize_checkpoint(active_store, cp) for cp in selected]
    return {
        "ok": True,
        "session_id": filter_sid,
        "checkpoints": checkpoints,
        "total": total,
        "truncated": max(0, total - len(checkpoints)),
        "scope_notice": HONEST_SCOPE_NOTICE,
        "coverage": TURN_CHECKPOINT_COVERAGE,
        "extended_coverage": EXTENDED_TURN_CHECKPOINT_COVERAGE,
    }


def get_turn_checkpoint(
    checkpoint_id: str,
    *,
    store: Optional[RecoveryStore] = None,
) -> Optional[dict[str, Any]]:
    active_store = store or make_recovery_store()
    target_run = _run_from_checkpoint_id(checkpoint_id)
    if not target_run:
        return None
    for cp in _collect_raw_checkpoints(active_store, include_backups=True):
        if cp.run == target_run or cp.turn_checkpoint_id == checkpoint_id:
            return _serialize_checkpoint(active_store, cp)
    return None


# --------------------------------------------------------------------------- #
# Line-level diff helpers (TextDiffView compatible)
# --------------------------------------------------------------------------- #


def _unavailable_turn_diff(
    reason: str,
    *,
    from_label_zh: str,
    to_label_zh: str,
    from_label_en: str,
    to_label_en: str,
    from_sha256: str = "",
    to_sha256: str = "",
) -> dict[str, Any]:
    messages = {
        "binary": ("二进制文件不支持文本行级对比", "Binary file; line diff unavailable"),
        "too_large": ("文件超过行级对比上限（2 MB）", "File exceeds line diff limit (2 MB)"),
        "baseline_unavailable": ("无改前基线，暂无法生成行级对比", "Baseline unavailable for line diff"),
        "directory": ("目录不支持文本行级对比", "Directory; line diff unavailable"),
        "unavailable": ("暂时无法读取文件内容进行对比", "File content unavailable for diff"),
    }
    zh, en = messages.get(reason, ("无法生成对比", "Diff unavailable"))
    return {
        "available": False,
        "reason": reason,
        "from_revision_id": "",
        "to_revision_id": "",
        "from_draft_number": 0,
        "to_draft_number": 0,
        "from_label_zh": from_label_zh,
        "to_label_zh": to_label_zh,
        "from_label_en": from_label_en,
        "to_label_en": to_label_en,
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


def _display_rel_path(abs_path: str, workspace: str = "", recorded_rel: str = "") -> str:
    if recorded_rel:
        return recorded_rel
    if workspace:
        try:
            return Path(abs_path).resolve(strict=False).relative_to(Path(workspace).resolve(strict=False)).as_posix()
        except (OSError, ValueError):
            pass
    return Path(abs_path).name or abs_path


def _decode_utf8_text(raw: Optional[bytes]) -> Optional[str]:
    if raw is None:
        return None
    if len(raw) > MAX_FILE_BYTES or is_binary_bytes(raw):
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _is_safe_diff_target(
    target_path: Path,
    *,
    workspace: str = "",
    store: Optional[RecoveryStore] = None,
) -> bool:
    raw_text = str(target_path or "")
    if not raw_text or "\x00" in raw_text or not target_path.is_absolute() or ".." in target_path.parts:
        return False
    norm = _normalize_os_root_alias(target_path)
    if store is not None:
        if norm == store.root or store.root in norm.parents or norm in store.root.parents:
            return False
    if norm.is_symlink() or has_any_symlink_ancestor(norm, check_final=True):
        return False
    if workspace and str(workspace).strip():
        if has_symlink_component(workspace, norm, check_final=True):
            return False
        try:
            ws_root = Path(workspace).expanduser().resolve()
            rel = norm.resolve(strict=False).relative_to(ws_root)
            if rel == Path("."):
                return False
        except (OSError, ValueError):
            return False
    return True


def _build_file_diff_entry(
    *,
    abs_path: str,
    rel_path: str,
    source: str,
    snapshot_row: Optional[dict[str, Any]],
    is_created: bool,
    summary_entry: Optional[dict[str, Any]],
    workspace: str,
    context_lines: int,
    store: Optional[RecoveryStore] = None,
    from_label_zh: str = "修改前",
    to_label_zh: str = "当前版本",
    from_label_en: str = "Before",
    to_label_en: str = "Current",
) -> dict[str, Any]:
    target_path = Path(abs_path)
    target_safe = _is_safe_diff_target(target_path, workspace=workspace, store=store)
    after_exists = (_entry_version(target_path) is not None) if target_safe else False
    after_is_dir = bool(target_safe and after_exists and target_path.is_dir() and not target_path.is_symlink())

    before_exists = not is_created
    before_is_dir = False
    before_bytes_data: Optional[bytes] = None
    before_size = 0
    before_sha = ""
    baseline_available = False
    baseline_source = "baseline_unavailable"
    before_too_large = False
    before_binary = False

    if is_created:
        before_exists = False
        before_bytes_data = b""
        before_size = 0
        before_sha = ""
        baseline_available = True
        baseline_source = "created_empty"
    elif snapshot_row is not None:
        dst_str = str(snapshot_row.get("dst") or "")
        snap_path = Path(dst_str) if dst_str else Path("")
        recorded_sha = str(snapshot_row.get("sha256") or "")
        snap_safe = bool(dst_str) and (
            not has_symlink_component(store.root, snap_path, check_final=True)
            if store is not None
            else not has_any_symlink_ancestor(snap_path, check_final=True)
        )
        if snap_safe and _entry_version(snap_path) is not None:
            before_is_dir = snap_path.is_dir() and not snap_path.is_symlink()
            before_size = tree_bytes(snap_path)
            if not before_is_dir:
                actual_sha = _file_sha256(snap_path)
                corrupted = bool(recorded_sha and actual_sha and actual_sha != recorded_sha)
                if not corrupted:
                    before_sha = actual_sha or recorded_sha
                    before_binary, before_too_large = is_binary_file(
                        snap_path, size=before_size, root=store.root if store is not None else None
                    )
                    if not before_too_large and not before_binary:
                        before_bytes_data, _err = safe_read_bytes(
                            snap_path,
                            max_file_bytes=MAX_FILE_BYTES,
                            root=store.root if store is not None else None,
                        )
                    baseline_available = True
                    baseline_source = "recovery_snapshot"
    else:
        if summary_entry is not None:
            before_size = int(summary_entry.get("before_bytes") or 0)
            before_sha = str(summary_entry.get("before_sha256") or "")
            before_binary = bool(summary_entry.get("is_binary", False))
            before_too_large = bool(summary_entry.get("too_large", False))
        # Try filter-safe git HEAD fallback only when target stays safely inside workspace.
        if target_safe and workspace and rel_path:
            git_bytes, git_reason = read_git_head_bytes(workspace, rel_path, max_file_bytes=MAX_FILE_BYTES)
            if git_bytes is not None:
                before_bytes_data = git_bytes
                before_size = len(git_bytes)
                before_sha = bytes_sha256(git_bytes)
                baseline_available = True
                baseline_source = "git_head"
                if is_binary_bytes(git_bytes) or is_binary_file(
                    target_path, size=before_size, sample=git_bytes, root=workspace or None
                )[0]:
                    before_binary = True
            elif git_reason == "too_large":
                before_too_large = True
                before_binary = True

    after_bytes_data: Optional[bytes] = None
    after_size = 0
    after_sha = ""
    after_binary = False
    after_too_large = False
    if target_safe and after_exists:
        after_size = tree_bytes(target_path)
        if not after_is_dir:
            after_sha = file_sha256(target_path, root=workspace or None)
            after_binary, after_too_large = is_binary_file(
                target_path, size=after_size, root=workspace or None
            )
            if not after_too_large and not after_binary:
                after_bytes_data, _err = safe_read_bytes(
                    target_path, max_file_bytes=MAX_FILE_BYTES, root=workspace or None
                )
    elif target_safe:
        after_bytes_data = b""

    if is_created:
        status = "added"
    elif not target_safe:
        status = "modified"
    elif not after_exists:
        status = "deleted"
    else:
        status = "modified"

    is_dir = bool(before_is_dir or after_is_dir)
    too_large = bool(before_too_large or after_too_large)
    is_binary = bool(before_binary or after_binary or too_large)

    if not target_safe:
        diff_obj = _unavailable_turn_diff(
            "unavailable",
            from_label_zh=from_label_zh,
            to_label_zh=to_label_zh,
            from_label_en=from_label_en,
            to_label_en=to_label_en,
            from_sha256=before_sha,
            to_sha256="",
        )
    elif is_dir:
        diff_obj = _unavailable_turn_diff(
            "directory",
            from_label_zh=from_label_zh,
            to_label_zh=to_label_zh,
            from_label_en=from_label_en,
            to_label_en=to_label_en,
            from_sha256=before_sha,
            to_sha256=after_sha,
        )
    elif too_large:
        diff_obj = _unavailable_turn_diff(
            "too_large",
            from_label_zh=from_label_zh,
            to_label_zh=to_label_zh,
            from_label_en=from_label_en,
            to_label_en=to_label_en,
            from_sha256=before_sha,
            to_sha256=after_sha,
        )
    elif is_binary:
        diff_obj = _unavailable_turn_diff(
            "binary",
            from_label_zh=from_label_zh,
            to_label_zh=to_label_zh,
            from_label_en=from_label_en,
            to_label_en=to_label_en,
            from_sha256=before_sha,
            to_sha256=after_sha,
        )
    elif not baseline_available:
        diff_obj = _unavailable_turn_diff(
            "baseline_unavailable",
            from_label_zh=from_label_zh,
            to_label_zh=to_label_zh,
            from_label_en=from_label_en,
            to_label_en=to_label_en,
            from_sha256=before_sha,
            to_sha256=after_sha,
        )
    else:
        before_text = _decode_utf8_text(before_bytes_data)
        after_text = _decode_utf8_text(after_bytes_data)
        if before_text is None or after_text is None:
            is_binary = True
            diff_obj = _unavailable_turn_diff(
                "binary",
                from_label_zh=from_label_zh,
                to_label_zh=to_label_zh,
                from_label_en=from_label_en,
                to_label_en=to_label_en,
                from_sha256=before_sha,
                to_sha256=after_sha,
            )
        else:
            diff_obj = compute_text_diff(
                before_text,
                after_text,
                from_label_zh=from_label_zh,
                to_label_zh=to_label_zh,
                from_label_en=from_label_en,
                to_label_en=to_label_en,
                from_sha256=before_sha,
                to_sha256=after_sha,
                context_lines=context_lines,
            )

    return {
        "path": abs_path,
        "rel_path": rel_path,
        "status": status,
        "change_kind": status,
        "source": source,
        "is_dir": is_dir,
        "is_binary": is_binary,
        "too_large": too_large,
        "baseline_available": baseline_available,
        "baseline_unavailable": not baseline_available,
        "baseline_source": baseline_source,
        "before_exists": before_exists,
        "after_exists": after_exists,
        "before_bytes": before_size,
        "after_bytes": after_size,
        "bytes_before": before_size,
        "bytes_after": after_size,
        "bytes_delta": after_size - before_size,
        "before_sha256": before_sha,
        "after_sha256": after_sha,
        "added_lines": int(diff_obj.get("added_lines") or 0),
        "removed_lines": int(diff_obj.get("removed_lines") or 0),
        "diff": diff_obj,
    }


def _summarize_diff_files(files: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "total_files": len(files),
        "added": sum(1 for f in files if f["status"] == "added"),
        "modified": sum(1 for f in files if f["status"] == "modified"),
        "deleted": sum(1 for f in files if f["status"] == "deleted"),
        "binary": sum(1 for f in files if f["is_binary"]),
        "baseline_unavailable": sum(1 for f in files if not f["baseline_available"]),
        "added_lines": sum(int(f["added_lines"]) for f in files),
        "removed_lines": sum(int(f["removed_lines"]) for f in files),
    }


def _summary_map_for_raw(raw: _RawCheckpoint) -> dict[str, dict[str, Any]]:
    by_path: dict[str, dict[str, Any]] = {}
    if raw.summary_event is None:
        return by_path
    for bucket in ("added", "modified", "deleted"):
        for item in raw.summary_event.get(bucket) or ():
            if isinstance(item, dict) and item.get("path"):
                by_path[str(item["path"])] = item
    return by_path


def checkpoint_diff(
    checkpoint_id: str,
    *,
    store: Optional[RecoveryStore] = None,
    context_lines: int = 3,
) -> dict[str, Any]:
    """Compute ``TextDiffView``-compatible line-level diffs for every file in a turn checkpoint."""
    active_store = store or make_recovery_store()
    target_run = _run_from_checkpoint_id(checkpoint_id)
    if not target_run:
        return _refusal(checkpoint_id, "unknown_checkpoint")

    raw_checkpoints = _collect_raw_checkpoints(active_store, include_backups=True)
    raw = next(
        (cp for cp in raw_checkpoints if cp.run == target_run or cp.turn_checkpoint_id == checkpoint_id),
        None,
    )
    if raw is None:
        return _refusal(checkpoint_id, "unknown_checkpoint")

    bounded_context = max(0, min(int(context_lines), 20))
    summary_by_path = _summary_map_for_raw(raw)
    snap_by_path = {str(r["src"]): r for r in raw.snapshots if r.get("src")}
    created_by_path = {str(r["src"]): r for r in raw.created_files if r.get("src")}

    all_paths: list[str] = []
    seen_order: set[str] = set()
    for p in list(snap_by_path.keys()) + list(created_by_path.keys()) + list(summary_by_path.keys()):
        if p and p not in seen_order:
            seen_order.add(p)
            all_paths.append(p)

    diff_files: list[dict[str, Any]] = []
    for path_str in all_paths:
        snap_row = snap_by_path.get(path_str)
        created_row = created_by_path.get(path_str)
        summary_entry = summary_by_path.get(path_str)
        is_created = snap_row is None and (
            created_row is not None or (summary_entry is not None and summary_entry.get("status") == "added")
        )
        source = (
            str(snap_row.get("source") or "")
            if snap_row is not None
            else str(created_row.get("source") or "workspace_snapshot")
            if created_row is not None
            else "workspace_snapshot"
        )
        rel_path = _display_rel_path(
            path_str,
            workspace=raw.workspace,
            recorded_rel=str((summary_entry or {}).get("rel_path") or ""),
        )
        diff_files.append(
            _build_file_diff_entry(
                abs_path=path_str,
                rel_path=rel_path,
                source=source,
                snapshot_row=snap_row,
                is_created=is_created,
                summary_entry=summary_entry,
                workspace=raw.workspace,
                context_lines=bounded_context,
                store=active_store,
                from_label_zh="本轮前",
                to_label_zh="当前版本",
                from_label_en="Before turn",
                to_label_en="Current",
            )
        )

    diff_files.sort(key=lambda item: (item["rel_path"], item["path"]))
    can_restore = _is_raw_checkpoint_restorable(active_store, raw)
    return {
        "ok": True,
        "turn_checkpoint_id": raw.turn_checkpoint_id,
        "run": raw.run,
        "session_id": raw.session_id,
        "turn_index": raw.turn_index,
        "created_at": raw.created_at,
        "reverted_at": raw.reverted_at,
        "pre_turn_message_count": raw.pre_turn_message_count,
        "can_restore": can_restore,
        "restorable": can_restore,
        "can_restore_conversation": bool(
            can_restore and raw.pre_turn_message_count is not None and raw.session_id
        ),
        "truncated": raw.scan_truncated,
        "truncation_reason": raw.truncation_reason,
        "truncated_reason": raw.truncation_reason,
        "shell_baseline_mode": raw.shell_baseline_mode,
        "files": diff_files,
        "summary": _summarize_diff_files(diff_files),
        "scope_notice": HONEST_SCOPE_NOTICE,
        "coverage": TURN_CHECKPOINT_COVERAGE,
        "extended_coverage": EXTENDED_TURN_CHECKPOINT_COVERAGE,
    }


def session_changes(
    session_id: str,
    *,
    scope: str = "last_turn",
    store: Optional[RecoveryStore] = None,
    context_lines: int = 3,
) -> dict[str, Any]:
    """Return ``TextDiffView``-compatible file diffs for ``last_turn`` or cumulative ``session``."""
    clean_scope = str(scope or "last_turn").strip()
    if clean_scope not in VALID_CHANGE_SCOPES:
        return _refusal("", "invalid_scope", extra={"session_id": str(session_id or ""), "scope": clean_scope})

    active_store = store or make_recovery_store()
    filter_sid = str(session_id or "").strip()
    bounded_context = max(0, min(int(context_lines), 20))

    session_cps = [
        cp
        for cp in _collect_raw_checkpoints(active_store, include_backups=False)
        if cp.session_id == filter_sid
    ]
    session_cps.sort(key=lambda cp: (cp.created_at, cp.turn_index))

    if not session_cps:
        return {
            "ok": True,
            "session_id": filter_sid,
            "scope": clean_scope,
            "turn_checkpoint_id": None,
            "latest_checkpoint_id": None,
            "first_checkpoint_id": None,
            "checkpoints_included": [],
            "turn_count": 0,
            "can_restore": False,
            "restorable": False,
            "can_restore_conversation": False,
            "truncated": False,
            "truncation_reason": "",
            "files": [],
            "summary": _summarize_diff_files([]),
            "scope_notice": HONEST_SCOPE_NOTICE,
            "coverage": TURN_CHECKPOINT_COVERAGE,
            "extended_coverage": EXTENDED_TURN_CHECKPOINT_COVERAGE,
        }

    latest = session_cps[-1]
    earliest = session_cps[0]

    if clean_scope == "last_turn":
        last_diff = checkpoint_diff(
            latest.turn_checkpoint_id,
            store=active_store,
            context_lines=bounded_context,
        )
        if not last_diff.get("ok"):
            return last_diff
        return {
            **last_diff,
            "scope": "last_turn",
            "latest_checkpoint_id": latest.turn_checkpoint_id,
            "first_checkpoint_id": earliest.turn_checkpoint_id,
            "checkpoints_included": [latest.turn_checkpoint_id],
            "turn_count": len(session_cps),
        }

    # Cumulative session scope: take the earliest baseline recorded for each path in the session.
    earliest_baseline: dict[str, dict[str, Any]] = {}
    session_workspace = ""
    any_truncated = False
    first_truncation_reason = ""

    for cp in session_cps:
        if cp.workspace and not session_workspace:
            session_workspace = cp.workspace
        if cp.scan_truncated:
            any_truncated = True
            if not first_truncation_reason and cp.truncation_reason:
                first_truncation_reason = cp.truncation_reason

        summary_by_path = _summary_map_for_raw(cp)
        for snap_row in cp.snapshots:
            path_str = str(snap_row.get("src") or "")
            if not path_str or path_str in earliest_baseline:
                continue
            earliest_baseline[path_str] = {
                "snapshot_row": snap_row,
                "is_created": False,
                "summary_entry": summary_by_path.get(path_str),
                "source": str(snap_row.get("source") or ""),
                "workspace": cp.workspace or session_workspace,
            }
        for created_row in cp.created_files:
            path_str = str(created_row.get("src") or "")
            if not path_str or path_str in earliest_baseline:
                continue
            earliest_baseline[path_str] = {
                "snapshot_row": None,
                "is_created": True,
                "summary_entry": summary_by_path.get(path_str),
                "source": str(created_row.get("source") or "workspace_snapshot"),
                "workspace": cp.workspace or session_workspace,
            }
        for path_str, entry in summary_by_path.items():
            if not path_str or path_str in earliest_baseline:
                continue
            earliest_baseline[path_str] = {
                "snapshot_row": None,
                "is_created": entry.get("status") == "added",
                "summary_entry": entry,
                "source": "workspace_snapshot",
                "workspace": cp.workspace or session_workspace,
            }

    diff_files: list[dict[str, Any]] = []
    for path_str, info in earliest_baseline.items():
        # If created during the session and deleted before now, net session change is empty.
        candidate_path = Path(path_str)
        if (
            info["is_created"]
            and _is_safe_diff_target(candidate_path, workspace=info["workspace"], store=active_store)
            and _entry_version(candidate_path) is None
        ):
            continue
        summary_entry = info["summary_entry"]
        rel_path = _display_rel_path(
            path_str,
            workspace=info["workspace"],
            recorded_rel=str((summary_entry or {}).get("rel_path") or ""),
        )
        diff_files.append(
            _build_file_diff_entry(
                abs_path=path_str,
                rel_path=rel_path,
                source=info["source"],
                snapshot_row=info["snapshot_row"],
                is_created=info["is_created"],
                summary_entry=summary_entry,
                workspace=info["workspace"],
                context_lines=bounded_context,
                store=active_store,
                from_label_zh="会话开始前",
                to_label_zh="当前版本",
                from_label_en="Before session",
                to_label_en="Current",
            )
        )

    diff_files.sort(key=lambda item: (item["rel_path"], item["path"]))
    can_restore = _is_raw_checkpoint_restorable(active_store, latest)
    return {
        "ok": True,
        "session_id": filter_sid,
        "scope": "session",
        "turn_checkpoint_id": latest.turn_checkpoint_id,
        "latest_checkpoint_id": latest.turn_checkpoint_id,
        "first_checkpoint_id": earliest.turn_checkpoint_id,
        "checkpoints_included": [cp.turn_checkpoint_id for cp in session_cps],
        "turn_count": len(session_cps),
        "pre_turn_message_count": latest.pre_turn_message_count,
        "can_restore": can_restore,
        "restorable": can_restore,
        "restore_target_scope": "last_turn",
        "can_restore_conversation": bool(
            can_restore and latest.pre_turn_message_count is not None and filter_sid
        ),
        "truncated": any_truncated,
        "truncation_reason": first_truncation_reason,
        "files": diff_files,
        "summary": _summarize_diff_files(diff_files),
        "scope_notice": HONEST_SCOPE_NOTICE,
        "coverage": TURN_CHECKPOINT_COVERAGE,
        "extended_coverage": EXTENDED_TURN_CHECKPOINT_COVERAGE,
    }


# --------------------------------------------------------------------------- #
# Conversation truncation helper (for files_and_conversation restore mode)
# --------------------------------------------------------------------------- #


def _rewind_conversation_messages(
    active_store: RecoveryStore,
    manager: Any,
    session_id: str,
    target_count: int,
) -> dict[str, Any]:
    """Backup (fail-closed) and truncate ``SessionStore`` messages to ``target_count`` and reset engine memory."""
    clean_target = _strict_nonneg_int(target_count)
    if clean_target is None:
        raise ValueError("pre_turn_message_count must be a non-negative integer")
    result: dict[str, Any] = {
        "rewound": False,
        "truncated": False,
        "already_at_or_below_target": False,
        "session_id": session_id,
        "target_message_count": clean_target,
        "messages_before": 0,
        "messages_after": 0,
        "backup_snapshot_id": None,
        "shrink_backup_created": False,
    }
    if manager is None or not session_id:
        return result

    session_store = getattr(manager, "session_store", None)
    bounded_target = clean_target

    if session_store is not None:
        record = session_store.load(session_id)
        if record is not None:
            before_count = len(record.messages)
            result["messages_before"] = before_count
            if before_count > bounded_target:
                if not active_store.enabled:
                    raise RecoveryError("snapshot store disabled")
                # 1) Save a protective backup of the full conversation log before shrinking (fail-closed).
                conv_file_fn = getattr(session_store, "_file", None)
                if callable(conv_file_fn):
                    conv_file = conv_file_fn(session_id)
                    if not isinstance(conv_file, Path) or not conv_file.is_file():
                        raise RecoveryError(f"conversation log unavailable for backup: {session_id}")
                    backup_rec = active_store.create_protective_backup(
                        conv_file,
                        run=f"rewind-conv-{uuid.uuid4().hex[:12]}",
                        seq=1,
                        reason="pre-rewind",
                        source="rewind_turn_files",
                        session_id=session_id,
                    )
                    result["backup_snapshot_id"] = backup_rec.id
                    result["shrink_backup_created"] = True
                # 2) Persist truncated messages through ConversationStore.save().
                record.messages = list(record.messages[:bounded_target])
                record.message_count = len(record.messages)
                session_store.save(record)
                result["truncated"] = True
                result["rewound"] = True
                # 3) Reset live in-memory engine messages and invalidate manager caches.
                engines = getattr(manager, "_engines", None)
                if isinstance(engines, dict):
                    engine = engines.get(session_id)
                    if engine is not None:
                        engine.messages = list(record.messages)
                for cache_name in ("_response_revision_cache", "_session_list_user_cache"):
                    cache = getattr(manager, cache_name, None)
                    if isinstance(cache, dict):
                        cache.pop(session_id, None)
            else:
                result["already_at_or_below_target"] = True
            result["messages_after"] = len(record.messages)
            return result

    # Fallback when only an in-memory engine exists without a persisted record.
    engines = getattr(manager, "_engines", None)
    if isinstance(engines, dict):
        engine = engines.get(session_id)
        if engine is not None and hasattr(engine, "messages"):
            before_count = len(engine.messages)
            result["messages_before"] = before_count
            if before_count > bounded_target:
                if not active_store.enabled:
                    raise RecoveryError("snapshot store disabled")
                engine.messages = list(engine.messages[:bounded_target])
                result["truncated"] = True
                result["rewound"] = True
            else:
                result["already_at_or_below_target"] = True
            result["messages_after"] = len(engine.messages)
    return result


# --------------------------------------------------------------------------- #
# Atomic rewind (files_only | files_and_conversation)
# --------------------------------------------------------------------------- #


def rewind_turn_files(
    checkpoint_id: str,
    dry_run: bool = False,
    *,
    restore_mode: str = "files_only",
    store: Optional[RecoveryStore] = None,
    manager: Optional[Any] = None,
) -> dict[str, Any]:
    """Preview (``dry_run=True``) or atomically rewind every tracked file of a turn.

    - Modified/deleted files: saves reverse protective backup snapshots under
      ``rewind-backup-*``, stages replacements, and verifies SHA-256 before and after
      atomic ``os.replace``.
    - Newly created files: moves them into ``RecoveryStore.trash()`` (never permanently
      unlinks them), with full rollback on mid-flight error.
    - ``restore_mode="files_and_conversation"``: refuses with ``session_running`` if the
      session is currently active; verifies session non-running state under
      ``manager._running_sessions_lock``, saves a fail-closed protective conversation
      backup, truncates ``SessionStore`` to ``pre_turn_message_count``, and rolls back
      file changes if conversation truncation fails.
    """
    clean_mode = str(restore_mode or "files_only").strip()
    if clean_mode not in VALID_RESTORE_MODES:
        return _refusal(checkpoint_id, "invalid_restore_mode")

    active_store = store or make_recovery_store()
    target_run = _run_from_checkpoint_id(checkpoint_id)
    if not target_run:
        return _refusal(checkpoint_id, "unknown_checkpoint")

    def _find_raw() -> Optional[_RawCheckpoint]:
        raw_checkpoints = _collect_raw_checkpoints(active_store, include_backups=True)
        return next(
            (cp for cp in raw_checkpoints if cp.run == target_run or cp.turn_checkpoint_id == checkpoint_id),
            None,
        )

    if dry_run:
        raw = _find_raw()
        if raw is None:
            return _refusal(checkpoint_id, "unknown_checkpoint")
        if not raw.snapshots and not raw.created_files:
            return _refusal(raw.turn_checkpoint_id, "empty_checkpoint")

        session_running = _is_session_running(manager, raw.session_id)
        inspected_snaps = [
            _inspect_snapshot_entry(active_store, row, workspace=raw.workspace) for row in raw.snapshots
        ]
        inspected_created = [
            _inspect_created_entry(active_store, row, workspace=raw.workspace) for row in raw.created_files
        ]
        inspected = [*inspected_snaps, *inspected_created]
        unrestorable = [
            {"path": f["path"], "snapshot_id": f["snapshot_id"], "issue": f["issue"]}
            for f in inspected
            if f["issue"]
        ]
        will_restore = sum(1 for f in inspected_snaps if f["action"] == "restore")
        will_trash = sum(1 for f in inspected_created if f["action"] == "trash")
        already_matching = sum(1 for f in inspected if f["action"] == "unchanged")
        summary = {
            "total_files": len(inspected),
            "will_restore": will_restore,
            "will_trash": will_trash,
            "already_matching": already_matching,
            "blocked": len(unrestorable),
            "total_snapshot_bytes": sum(int(f["snapshot_bytes"]) for f in inspected_snaps),
            "total_current_bytes": sum(int(f["current_bytes"]) for f in inspected),
        }
        can_rewind_conversation = bool(
            raw.pre_turn_message_count is not None and raw.session_id and not session_running
        )
        can_rewind = len(unrestorable) == 0 and (
            can_rewind_conversation if clean_mode == "files_and_conversation" else True
        )
        return {
            "ok": True,
            "dry_run": True,
            "restore_mode": clean_mode,
            "turn_checkpoint_id": raw.turn_checkpoint_id,
            "run": raw.run,
            "session_id": raw.session_id,
            "turn_index": raw.turn_index,
            "created_at": raw.created_at,
            "reverted_at": raw.reverted_at,
            "pre_turn_message_count": raw.pre_turn_message_count,
            "can_rewind": can_rewind,
            "can_rewind_conversation": can_rewind_conversation,
            "session_running": session_running,
            "will_truncate_conversation": clean_mode == "files_and_conversation" and can_rewind_conversation,
            "files": inspected,
            "unrestorable_files": unrestorable,
            "summary": summary,
            "scope_notice": HONEST_SCOPE_NOTICE,
            "coverage": TURN_CHECKPOINT_COVERAGE,
            "extended_coverage": EXTENDED_TURN_CHECKPOINT_COVERAGE,
        }

    with active_store._lock:
        # Reload checkpoint inside active_store._lock to avoid stale pre-lock view & concurrent races.
        raw = _find_raw()
        if raw is None:
            return _refusal(checkpoint_id, "unknown_checkpoint")
        if not raw.snapshots and not raw.created_files:
            return _refusal(raw.turn_checkpoint_id, "empty_checkpoint")

        if clean_mode == "files_and_conversation":
            if _is_session_running(manager, raw.session_id):
                return _refusal(raw.turn_checkpoint_id, "session_running")
            if raw.pre_turn_message_count is None or not raw.session_id:
                return _refusal(raw.turn_checkpoint_id, "conversation_boundary_unavailable")
            if not active_store.enabled:
                return _refusal(raw.turn_checkpoint_id, "store_disabled")

        rows = raw.snapshots
        created_rows = raw.created_files
        inspected_snaps = [
            _inspect_snapshot_entry(active_store, row, workspace=raw.workspace) for row in rows
        ]
        inspected_created = [
            _inspect_created_entry(active_store, row, workspace=raw.workspace) for row in created_rows
        ]
        inspected = [*inspected_snaps, *inspected_created]
        unrestorable = [
            {"path": f["path"], "snapshot_id": f["snapshot_id"], "issue": f["issue"]}
            for f in inspected
            if f["issue"]
        ]
        if unrestorable:
            return _refusal(
                raw.turn_checkpoint_id,
                unrestorable[0]["issue"],
                extra={"unrestorable_files": unrestorable, "files": inspected},
            )

        actionable_snaps = [
            (row, meta) for row, meta in zip(rows, inspected_snaps) if meta["action"] == "restore"
        ]
        actionable_created = [meta for meta in inspected_created if meta["action"] == "trash"]

        running_lock = getattr(manager, "_running_sessions_lock", None)

        # Idempotent fast-path: if every file already matches the checkpoint target state,
        # never create a redundant protective backup or overwrite backup_checkpoint_id.
        if not actionable_snaps and not actionable_created:
            conversation_rewound: Optional[dict[str, Any]] = None
            if clean_mode == "files_and_conversation" and raw.pre_turn_message_count is not None:
                lock_ctx = running_lock if running_lock is not None else nullcontext()
                try:
                    with lock_ctx:
                        if _is_session_running(manager, raw.session_id):
                            return _refusal(raw.turn_checkpoint_id, "session_running")
                        conversation_rewound = _rewind_conversation_messages(
                            active_store,
                            manager,
                            raw.session_id,
                            raw.pre_turn_message_count,
                        )
                except Exception as exc:  # noqa: BLE001
                    conv_reason = (
                        "store_disabled"
                        if "disabled" in str(exc).lower()
                        else "conversation_rewind_failed"
                    )
                    return _refusal(
                        raw.turn_checkpoint_id,
                        conv_reason,
                        extra={
                            "files_rewound": False,
                            "backup_checkpoint_id": raw.backup_checkpoint_id,
                            "trashed_files": [],
                        },
                    )
                if conversation_rewound and conversation_rewound.get("truncated"):
                    reverted_at = time.time()
                    try:
                        active_store._append(
                            {
                                "kind": "turn_checkpoint_reverted",
                                "turn_checkpoint_id": raw.turn_checkpoint_id,
                                "run": raw.run,
                                "session_id": raw.session_id,
                                "turn_index": raw.turn_index,
                                "reverted_at": reverted_at,
                                "restore_mode": clean_mode,
                                "restored_paths": [],
                                "trashed_paths": [],
                                "trashed_ids": [],
                                "backup_run": _run_from_checkpoint_id(raw.backup_checkpoint_id or ""),
                                "backup_checkpoint_id": raw.backup_checkpoint_id or "",
                                "backup_ids": [],
                                "conversation_rewound": True,
                            },
                            durable=True,
                        )
                    except OSError:
                        logger.warning("Conversation rewound, but manifest bookkeeping did not finish")
                    return {
                        "ok": True,
                        "dry_run": False,
                        "idempotent": False,
                        "restore_mode": clean_mode,
                        "turn_checkpoint_id": raw.turn_checkpoint_id,
                        "run": raw.run,
                        "session_id": raw.session_id,
                        "turn_index": raw.turn_index,
                        "reverted_at": reverted_at,
                        "restored_files": [],
                        "trashed_files": [],
                        "trashed_created_files": [],
                        "backup_checkpoint_id": raw.backup_checkpoint_id,
                        "backup_snapshots": [],
                        "conversation_rewound": conversation_rewound,
                        "conversation_truncated": True,
                        "summary": {
                            "restored_count": 0,
                            "trashed_count": 0,
                            "backup_count": 0,
                            "already_matching": len(inspected),
                            "total_restored_bytes": 0,
                            "total_trashed_bytes": 0,
                        },
                        "scope_notice": HONEST_SCOPE_NOTICE,
                        "coverage": TURN_CHECKPOINT_COVERAGE,
                        "extended_coverage": EXTENDED_TURN_CHECKPOINT_COVERAGE,
                    }

            return {
                "ok": True,
                "dry_run": False,
                "idempotent": True,
                "already_rewound": True,
                "restore_mode": clean_mode,
                "turn_checkpoint_id": raw.turn_checkpoint_id,
                "run": raw.run,
                "session_id": raw.session_id,
                "turn_index": raw.turn_index,
                "reverted_at": raw.reverted_at or time.time(),
                "restored_files": [],
                "trashed_files": [],
                "trashed_created_files": [],
                "backup_checkpoint_id": raw.backup_checkpoint_id,
                "backup_snapshots": [],
                "conversation_rewound": conversation_rewound,
                "conversation_truncated": False,
                "summary": {
                    "restored_count": 0,
                    "trashed_count": 0,
                    "backup_count": 0,
                    "already_matching": len(inspected),
                    "total_restored_bytes": 0,
                    "total_trashed_bytes": 0,
                },
                "scope_notice": HONEST_SCOPE_NOTICE,
                "coverage": TURN_CHECKPOINT_COVERAGE,
                "extended_coverage": EXTENDED_TURN_CHECKPOINT_COVERAGE,
            }

        needs_backup = any(meta["current_exists"] for _row, meta in actionable_snaps)
        needs_trash = bool(actionable_created)
        if (needs_backup or needs_trash or clean_mode == "files_and_conversation") and not active_store.enabled:
            return _refusal(raw.turn_checkpoint_id, "store_disabled")

        backup_run = f"rewind-backup-{uuid.uuid4().hex[:12]}"
        backup_checkpoint_id = checkpoint_id_for_run(backup_run)
        backup_records: list[dict[str, Any]] = []
        pre_versions: dict[str, tuple[int, ...] | None] = {}

        # Phase 1: create reverse protective backup snapshots only for actionable existing targets.
        seq = 0
        for row, _meta in actionable_snaps:
            original = Path(str(row["src"]))
            if not _is_safe_destination(active_store, original, workspace=raw.workspace) or original.is_symlink():
                return _refusal(raw.turn_checkpoint_id, "unsafe_destination")
            ver_before = _entry_version(original)
            pre_versions[str(original)] = ver_before
            if ver_before is None:
                continue
            seq += 1
            try:
                rec = active_store.create_protective_backup(
                    original,
                    run=backup_run,
                    seq=seq,
                    reason="pre-rewind",
                    source="rewind_turn_files",
                    session_id=raw.session_id,
                    workspace=raw.workspace or None,
                )
            except RecoveryError as exc:
                msg = str(exc).lower()
                if "disabled" in msg:
                    err_reason = "store_disabled"
                elif "symlink" in msg or "unsafe" in msg:
                    err_reason = "unsafe_destination"
                else:
                    err_reason = "rewind_failed"
                return _refusal(raw.turn_checkpoint_id, err_reason)
            if _entry_version(original) != ver_before:
                return _refusal(raw.turn_checkpoint_id, "destination_changed")
            backup_records.append(
                {
                    "id": rec.id,
                    "path": rec.src,
                    "bytes": rec.bytes,
                    "sha256": _file_sha256(Path(rec.dst)),
                    "at": rec.at,
                    "reason": rec.reason,
                }
            )

        # Phase 2-5: stage replacements, atomically install, trash created files, then truncate
        # conversation BEFORE cleaning staging_dir so a Phase 5 error rolls back file changes too.
        staged_items: list[dict[str, Any]] = []
        trashed_entries: list[TrashEntry] = []
        conversation_rewound = None
        try:
            for row, meta in actionable_snaps:
                source = Path(str(row["dst"]))
                original = Path(str(row["src"]))
                if not _is_safe_destination(active_store, original, workspace=raw.workspace):
                    raise RecoveryError("unsafe destination before staging")
                original.parent.mkdir(parents=True, exist_ok=True)
                if not _is_safe_destination(active_store, original, workspace=raw.workspace):
                    raise RecoveryError("unsafe destination after mkdir")
                parent_id = _parent_dir_identity(original.parent)
                if parent_id is None:
                    raise RecoveryError("unsafe destination parent directory")
                staging_dir = Path(tempfile.mkdtemp(prefix=".kdna-rewind-", dir=original.parent))
                replacement = staging_dir / "replacement"
                displaced = staging_dir / "previous"
                item = {
                    "row": row,
                    "meta": meta,
                    "original": original,
                    "parent_id": parent_id,
                    "staging_dir": staging_dir,
                    "replacement": replacement,
                    "displaced": displaced,
                    "installed": False,
                    "moved_previous": False,
                }
                staged_items.append(item)
                _copy_snapshot_entry(source, replacement)
                expected_sha = str(meta["snapshot_sha256"] or "")
                if not meta["is_dir"] and expected_sha:
                    staged_sha = _file_sha256(replacement)
                    if staged_sha != expected_sha:
                        raise RecoveryError(f"staged sha256 mismatch for {original}")
                if _entry_version(original) != pre_versions[str(original)]:
                    raise RecoveryError("destination changed before install")

            # Phase 3: atomically install every replacement and verify post-install SHA-256.
            for item in staged_items:
                original = item["original"]
                replacement = item["replacement"]
                displaced = item["displaced"]
                meta = item["meta"]

                if (
                    not _is_safe_destination(active_store, original, workspace=raw.workspace)
                    or original.is_symlink()
                    or _parent_dir_identity(original.parent) != item["parent_id"]
                ):
                    raise RecoveryError("unsafe destination before install")

                current = _entry_version(original)
                if current != pre_versions[str(original)]:
                    raise RecoveryError("destination changed before install")
                if current is not None:
                    os.replace(original, displaced)
                    item["moved_previous"] = True
                os.replace(replacement, original)
                item["installed"] = True

                expected_sha = str(meta["snapshot_sha256"] or "")
                if not meta["is_dir"] and expected_sha:
                    post_sha = _file_sha256(original)
                    if post_sha != expected_sha:
                        raise RecoveryError(f"post-restore sha256 mismatch for {original}")

            # Phase 4: move newly created files into RecoveryStore.trash() (never permanent unlink!).
            for meta in actionable_created:
                created_target = Path(str(meta["path"]))
                if not _is_safe_destination(active_store, created_target, workspace=raw.workspace):
                    raise RecoveryError("unsafe destination before trash")
                if _entry_version(created_target) is None:
                    continue
                entry = active_store.trash(
                    created_target,
                    reason=f"rewind-created:{raw.turn_checkpoint_id}",
                    workspace=raw.workspace or None,
                    reject_final_symlink=True,
                )
                trashed_entries.append(entry)

            # Phase 5: under _running_sessions_lock, re-verify session is idle and truncate conversation.
            if clean_mode == "files_and_conversation" and raw.pre_turn_message_count is not None:
                lock_ctx = running_lock if running_lock is not None else nullcontext()
                with lock_ctx:
                    if _is_session_running(manager, raw.session_id):
                        raise _SessionRunningError("session_running")
                    try:
                        conversation_rewound = _rewind_conversation_messages(
                            active_store,
                            manager,
                            raw.session_id,
                            raw.pre_turn_message_count,
                        )
                    except Exception as conv_exc:  # noqa: BLE001
                        conv_reason = (
                            "store_disabled"
                            if "disabled" in str(conv_exc).lower()
                            else "conversation_rewind_failed"
                        )
                        raise _ConversationRewindError(conv_reason, str(conv_exc)) from conv_exc

        except Exception as exc:  # noqa: BLE001 — fail closed and roll back everything
            logger.warning("Turn checkpoint rewind failed; rolling back: %s", exc)
            rollback_ok = True
            remaining_trashed: list[dict[str, Any]] = []
            for entry in reversed(trashed_entries):
                try:
                    active_store.restore(
                        entry.id, overwrite=True, workspace=raw.workspace or None
                    )
                except Exception:  # noqa: BLE001
                    rollback_ok = False
                    remaining_trashed.append(
                        {
                            "trash_id": entry.id,
                            "path": entry.src,
                            "bytes": entry.bytes,
                            "is_dir": entry.is_dir,
                            "at": entry.at,
                        }
                    )
                    logger.warning("Rollback trash restore failed for %s", entry.src)
            for item in reversed(staged_items):
                original = item["original"]
                displaced = item["displaced"]
                try:
                    if item["moved_previous"] and _entry_version(displaced) is not None:
                        if item["installed"]:
                            if original.is_dir() and not original.is_symlink():
                                shutil.rmtree(original, ignore_errors=True)
                            elif _entry_version(original) is not None:
                                original.unlink(missing_ok=True)
                        os.replace(displaced, original)
                    elif item["installed"] and not item["moved_previous"]:
                        if original.is_dir() and not original.is_symlink():
                            shutil.rmtree(original, ignore_errors=True)
                        elif _entry_version(original) is not None:
                            original.unlink(missing_ok=True)
                except OSError:
                    rollback_ok = False
                    logger.warning("Rollback step failed for %s", original)
            for item in staged_items:
                shutil.rmtree(item["staging_dir"], ignore_errors=True)

            if isinstance(exc, _SessionRunningError):
                reason = "session_running"
            elif isinstance(exc, _ConversationRewindError):
                reason = exc.reason
            else:
                msg = str(exc).lower()
                if "unsafe destination" in msg or "symlink" in msg:
                    reason = "unsafe_destination"
                elif "destination changed" in msg:
                    reason = "destination_changed"
                elif "sha256 mismatch" in msg:
                    reason = "snapshot_corrupted"
                elif "disabled" in msg:
                    reason = "store_disabled"
                else:
                    reason = "rewind_failed"

            extra_receipt: dict[str, Any] = {
                "files_rewound": not rollback_ok,
                "files_rolled_back": rollback_ok,
                "backup_checkpoint_id": backup_checkpoint_id if backup_records else raw.backup_checkpoint_id,
                "trashed_files": remaining_trashed,
            }
            return _refusal(raw.turn_checkpoint_id, reason, extra=extra_receipt)
        finally:
            for item in staged_items:
                shutil.rmtree(item["staging_dir"], ignore_errors=True)

        reverted_at = time.time()
        restored_files = [
            {
                "snapshot_id": item["meta"]["snapshot_id"],
                "path": item["meta"]["path"],
                "bytes": tree_bytes(item["original"]),
                "sha256": _file_sha256(item["original"]) if not item["meta"]["is_dir"] else "",
                "verified_sha256": bool(
                    not item["meta"]["is_dir"]
                    and item["meta"]["snapshot_sha256"]
                    and _file_sha256(item["original"]) == item["meta"]["snapshot_sha256"]
                ),
                "is_dir": item["meta"]["is_dir"],
            }
            for item in staged_items
        ]
        trashed_files = [
            {
                "trash_id": entry.id,
                "path": entry.src,
                "bytes": entry.bytes,
                "is_dir": entry.is_dir,
                "at": entry.at,
            }
            for entry in trashed_entries
        ]

        effective_backup_cp_id = backup_checkpoint_id if backup_records else raw.backup_checkpoint_id
        effective_backup_run = (
            backup_run
            if backup_records
            else (_run_from_checkpoint_id(raw.backup_checkpoint_id) if raw.backup_checkpoint_id else "")
        )
        conv_truncated = bool(conversation_rewound and conversation_rewound.get("truncated"))

        try:
            active_store._append(
                {
                    "kind": "turn_checkpoint_reverted",
                    "turn_checkpoint_id": raw.turn_checkpoint_id,
                    "run": raw.run,
                    "session_id": raw.session_id,
                    "turn_index": raw.turn_index,
                    "reverted_at": reverted_at,
                    "restore_mode": clean_mode,
                    "restored_paths": [f["path"] for f in restored_files],
                    "trashed_paths": [f["path"] for f in trashed_files],
                    "trashed_ids": [f["trash_id"] for f in trashed_files],
                    "backup_run": effective_backup_run,
                    "backup_checkpoint_id": effective_backup_cp_id or "",
                    "backup_ids": [b["id"] for b in backup_records],
                    "conversation_rewound": conv_truncated,
                },
                durable=True,
            )
            protected_runs = [raw.run]
            if effective_backup_run:
                protected_runs.append(effective_backup_run)
            active_store._prune(protected_runs=tuple(protected_runs))
        except OSError:
            logger.warning("Turn rewind restored files, but recovery manifest bookkeeping did not finish")

    return {
        "ok": True,
        "dry_run": False,
        "restore_mode": clean_mode,
        "turn_checkpoint_id": raw.turn_checkpoint_id,
        "run": raw.run,
        "session_id": raw.session_id,
        "turn_index": raw.turn_index,
        "reverted_at": reverted_at,
        "restored_files": restored_files,
        "trashed_files": trashed_files,
        "trashed_created_files": [f["path"] for f in trashed_files],
        "backup_checkpoint_id": effective_backup_cp_id,
        "backup_snapshots": backup_records,
        "conversation_rewound": conversation_rewound,
        "conversation_truncated": conv_truncated,
        "summary": {
            "restored_count": len(restored_files),
            "trashed_count": len(trashed_files),
            "backup_count": len(backup_records),
            "total_restored_bytes": sum(int(f["bytes"]) for f in restored_files),
            "total_trashed_bytes": sum(int(f["bytes"]) for f in trashed_files),
        },
        "scope_notice": HONEST_SCOPE_NOTICE,
        "coverage": TURN_CHECKPOINT_COVERAGE,
        "extended_coverage": EXTENDED_TURN_CHECKPOINT_COVERAGE,
    }


class TurnCheckpointService:
    """Object wrapper bound to a specific ``RecoveryStore`` instance."""

    def __init__(self, store: RecoveryStore, *, manager: Optional[Any] = None) -> None:
        self.store = store
        self.manager = manager

    def list_checkpoints(
        self, *, session_id: Optional[str] = None, limit: int = MAX_TURN_CHECKPOINTS
    ) -> dict[str, Any]:
        return list_turn_checkpoints(self.store, session_id=session_id, limit=limit)

    def get_checkpoint(self, checkpoint_id: str) -> Optional[dict[str, Any]]:
        return get_turn_checkpoint(checkpoint_id, store=self.store)

    def checkpoint_diff(self, checkpoint_id: str, *, context_lines: int = 3) -> dict[str, Any]:
        return checkpoint_diff(checkpoint_id, store=self.store, context_lines=context_lines)

    def session_changes(
        self, session_id: str, *, scope: str = "last_turn", context_lines: int = 3
    ) -> dict[str, Any]:
        return session_changes(
            session_id, scope=scope, store=self.store, context_lines=context_lines
        )

    def rewind_turn_files(
        self,
        checkpoint_id: str,
        dry_run: bool = False,
        *,
        restore_mode: str = "files_only",
        manager: Optional[Any] = None,
    ) -> dict[str, Any]:
        return rewind_turn_files(
            checkpoint_id,
            dry_run=dry_run,
            restore_mode=restore_mode,
            store=self.store,
            manager=manager if manager is not None else self.manager,
        )

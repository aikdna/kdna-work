"""Bounded delivery preparation; declarations never grant filesystem access.

The host supplies the completed turn, durable write facts and actual readable roots.
All inputs are checked before publishing immutable, exclusively named snapshots. This
module neither saves projects nor changes task state, and never invokes an engine.

**What counts as evidence (930)**: a declared file must be backed by a recorded action of
*this* turn — either one of the four file-writing tools, or a ``run_shell`` record that carries
the engine's own byte-change observation (``observed_change``; naming a path is not writing it).
Published snapshots land read-only (belt) on top of the tool-layer refusal (braces).
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import stat
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence
from urllib.parse import unquote

from ..provenance import MAX_HASH_BYTES
from ..recovery import SHELL_WRITE_TOOL, SNAPSHOT_WRITE_TOOLS
from .models import AGENT_ID_RE, PROJECT_ID_RE


#: 已登记快照落盘时的权限位（930 交付完整性）。只读、不可执行：**读**（产品自己的
#: `read_checked_snapshot`、文件视图、成果入口）全都不受影响，**就地把文件打开来写**会失败。
_SNAPSHOT_MODE = 0o400


#: 交付证据的种类：哪种已记录的动作让这个文件可以交付。两者都要求"这一轮的账 + 盘上摘要相符"，
#: 差别只在**这份账本身**是什么：
#: * ``engine_write`` —— 四个文件写工具报成功后的回读（工具就是写的执行者）；
#: * ``shell_write`` —— `run_shell` 的账，**必须**带上引擎自己核到的字节变化
#:   （``observed_change``），见 `_evidence_kind`。
ENGINE_WRITE = "engine_write"
SHELL_WRITE = "shell_write"
REVISION_OUTPUT_REQUIRED = "delivery_revision_output_required"


#: 930 F3：交付失败时给**人**和**模型**同一句可操作的"下一步"。与上面的判定同处一个模块——
#: 新增一个失败码就要在这里给出"下一步"，否则读到的仍然是一句看不出原因的通用文案
#: （2026-09-30 的真实旅程里，用户连续两轮只看到"成果尚未完成登记"，模型也读不到原因，
#: 只能靠用户第三次把做法说穿）。
_FAILURE_GUIDANCE: dict[str, str] = {
    REVISION_OUTPUT_REQUIRED: "这次只引用了原稿。保存修改后的文件后，再作为成果交付。",
    "delivery_write_evidence_missing": (
        "本轮没有这些文件的写入记录：{files}（例如它们是用命令行或别的程序落盘的）。"
        "请把这一版重新用「写入文件」写进项目工作目录，然后只交付这一份。"
    ),
    "delivery_source_changed": (
        "交付登记之前这些文件又被改动了：{files}。请重新写一版，再交付一次。"
    ),
    "delivery_write_evidence_unavailable": "本轮的写入记录读不到；请重新交付一次。",
    "delivery_write_recording_failed": "本轮的写入没有完成落盘记账；请重新交付一次。",
    "delivery_snapshot_conflict": "同名文件已经登记过别的字节；请换一个新文件名再交付。",
    "delivery_file_too_large": "交付文件超过大小上限；请拆小或换一个更小的文件。",
    "delivery_path_outside_roots": "交付文件不在这个项目的工作目录里；请在工作目录里写这一版再交付。",
}

#: 一句'下一步'里最多点几个文件名（给人看的那行要短）。
_GUIDANCE_MAX_FILES = 3


def failure_guidance(code: str, files: Sequence[str] = ()) -> str:
    """``{code, 声明的路径}`` ⇒ 一句可操作的中文下一步。只由码与文件**名**组成，不含内容。"""
    template = _FAILURE_GUIDANCE.get(str(code or ""))
    names = [Path(str(item)).name for item in files if str(item or "")]
    shown = "、".join(names[:_GUIDANCE_MAX_FILES]) or "（未点名文件）"
    if len(names) > _GUIDANCE_MAX_FILES:
        shown += f" 等 {len(names)} 个"
    if template is None:
        return f"请重新交付一次；仍然失败就把这一句连同文件名反馈给负责人（{code or '未知原因'}）。"
    return template.format(files=shown)


def _evidence_kind(fact: dict) -> str:
    """这份账算不算证据；不算就给 ``""``（调用方按"缺证据"处理）。

    **为什么不认"工具叫 run_shell"**：一条账说"这个会话在这一轮用 run_shell 点了这个路径"，
    并不等于"这个路径的字节是这一轮写出来的"——`chmod` / `touch` / 一次没生效的 `cp` 都会点名
    路径。所以 shell 的账必须自带 `observed_change`（引擎在执行前后各核一次摘要，只有**变了**
    才写这条账）。四个文件写工具的账不需要它：工具自己就是写的执行者。
    """
    tool = fact.get("tool")
    if tool in SNAPSHOT_WRITE_TOOLS:
        return ENGINE_WRITE
    if tool == SHELL_WRITE_TOOL and fact.get("observed_change") is True:
        return SHELL_WRITE
    return ""


class DeliveryError(ValueError):
    """Stable diagnostic code, without file contents or provider responses."""

    def __init__(self, code: str, *, files: tuple[str, ...] = ()):
        self.code = code
        #: The declared paths this refusal is about (for the visible next-step text only —
        #: never file contents, never provider responses).
        self.files = tuple(files)
        super().__init__(code)


def _integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def checked_digest(value: Any, *, ledger: bool = False) -> str:
    pattern = r"sha256:([0-9a-fA-F]{64})" if ledger else r"([0-9a-fA-F]{64})"
    match = re.fullmatch(pattern, value) if isinstance(value, str) else None
    if not match:
        raise DeliveryError("delivery_digest_invalid")
    return match.group(1).lower()


def validate_turn(turn: dict) -> None:
    if not isinstance(turn, dict):
        raise DeliveryError("delivery_turn_invalid")
    project, member, sid, turn_id = (turn.get(k) for k in
        ("project_id", "member_id", "source_session_id", "source_turn_id"))
    if (not isinstance(project, str) or not PROJECT_ID_RE.fullmatch(project)
            or not isinstance(member, str) or not AGENT_ID_RE.fullmatch(member)
            or not isinstance(turn_id, str) or not re.fullmatch(r"[0-9a-f]{32}", turn_id)
            or not isinstance(sid, str)):
        raise DeliveryError("delivery_identity_invalid")
    kind, task = turn.get("source_kind"), turn.get("task_id")
    parts = sid.split("#")
    if kind == "member_conversation":
        valid = task == "" and parts == [project, member, "conversation"]
    elif kind == "task_attempt":
        valid = (isinstance(task, str) and bool(task) and len(parts) == 4
                 and parts[:3] == [project, member, task] and bool(parts[3]))
    else:
        valid = False
    if not valid:
        raise DeliveryError("delivery_identity_invalid")
    start, end = turn.get("start_write_step"), turn.get("end_write_step")
    if (turn.get("terminal_status") != "completed" or not _integer(start)
            or not _integer(end) or end < start or not isinstance(turn.get("raw_final_text"), str)):
        raise DeliveryError("delivery_turn_incomplete")
    if turn.get("write_recording_failed") is not False:
        raise DeliveryError("delivery_write_recording_failed")


def artifact_id_for(turn: dict, source_path: str, sha256: str) -> str:
    identity = [turn[k] for k in ("project_id", "member_id", "source_session_id", "source_turn_id")]
    payload = json.dumps(identity + [source_path, sha256], ensure_ascii=False, separators=(",", ":"))
    return "a-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _declarations(text: str) -> list[str]:
    # Exclude fenced/indented code, then matching inline code spans. No heuristic
    # path search: only explicit inline artifact: destinations are accepted.
    lines, fence, fence_quotes, fence_indent = [], None, 0, 3
    for line in text.splitlines():
        # Container syntax does not turn its code examples into declarations.
        # Preserve indentation after the mandatory quote/list separator, so
        # `>     [example]` and `-     [example]` remain indented code.
        content = line
        if fence:
            # Strip only the fence's quote container, not arbitrary Markdown-looking
            # code. A literal `- ``` ` inside a plain code block cannot close it.
            same_container = True
            for _ in range(fence_quotes):
                quote = re.match(r"^ {0,3}>[ \t]?", content)
                if quote is None:
                    same_container = False
                    break
                content = content[len(quote[0]):]
            closing = (re.fullmatch(r" {0," + str(fence_indent) + r"}(`{3,}|~{3,})[ \t]*", content)
                       if same_container else None)
            if closing and closing[1][0] == fence[0] and len(closing[1]) >= len(fence):
                fence = None
            continue
        quotes, list_indent = 0, 0
        while True:
            quote = re.match(r"^ {0,3}>[ \t]?", content)
            item = re.match(r"^ {0,3}(?:[-+*]|\d{1,9}[.)])[ \t]", content)
            prefix = quote or item
            if prefix is None:
                break
            quotes += bool(quote)
            list_indent += len(prefix[0]) if item and not quote else 0
            content = content[len(prefix[0]):]
        if content.startswith(("    ", "\t")):
            continue
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", content)
        if marker:
            fence = marker[1]
            fence_quotes, fence_indent = quotes, list_indent + 3
            continue
        lines.append(content)
    prose = "\n".join(lines)
    prose = re.sub(r"(`+)(?!`)(.*?)\1(?!`)", "", prose, flags=re.S)
    pattern = re.compile(r"(?<![!\\])\[[^\]\n]+\]\(\s*(?:<artifact:([^>\n]+)>|artifact:([^\s)\n]+))\s*\)")
    paths = []
    for match in pattern.finditer(prose):
        encoded = match[1] if match[1] is not None else match[2]
        try:
            path = unquote(encoded, encoding="utf-8", errors="strict")
        except UnicodeError as exc:
            raise DeliveryError("delivery_declaration_ambiguous") from exc
        if (not path or path.startswith("//") or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", path)
                or any(ord(c) < 32 for c in path) or "\\" in path or "#" in path or "?" in path):
            raise DeliveryError("delivery_declaration_ambiguous")
        if path not in paths:
            paths.append(path)
    remaining = pattern.sub("", prose)
    if re.search(r"\]\(\s*<?artifact:", remaining):
        raise DeliveryError("delivery_declaration_ambiguous")
    return paths


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


@contextmanager
def _directory(path: Path) -> Iterator[int]:
    """Open canonical directory components without following replacement symlinks."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _file_bytes(directory: int, name: str) -> tuple[bytes, os.stat_result]:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise DeliveryError("delivery_not_regular_file")
        if before.st_size > MAX_HASH_BYTES:
            raise DeliveryError("delivery_file_too_large")
        chunks, total = [], 0
        while True:
            chunk = os.read(fd, min(64 * 1024, MAX_HASH_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_HASH_BYTES:
                raise DeliveryError("delivery_file_too_large")
        after = os.fstat(fd)
        named = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if (_identity(before) != _identity(named) or not stat.S_ISREG(named.st_mode)
                or (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                or total != after.st_size):
            raise DeliveryError("delivery_source_changed")
        return b"".join(chunks), after
    finally:
        os.close(fd)


def _available_roots(roots: tuple[Path, ...]) -> list[tuple[Path, Path]]:
    # Session roots can include unused scratch locations. Their absence grants
    # nothing, but must not invalidate a different, existing authorized root.
    pairs = []
    for value in roots:
        raw = Path(value).absolute()
        try:
            resolved = raw.resolve(strict=True)
            if resolved.is_dir():
                pairs.append((raw, resolved))
        except (OSError, RuntimeError):
            continue
    return pairs


def _read_checked(path: Path, roots: tuple[Path, ...]) -> tuple[Path, bytes]:
    original = path.absolute()
    resolved = original.resolve(strict=True)
    pairs = _available_roots(roots)
    eligible = [(raw, root) for raw, root in pairs if resolved.is_relative_to(root)]
    if not eligible:
        raise DeliveryError("delivery_path_outside_roots")
    raw_root, root = max(eligible, key=lambda pair: len(pair[1].parts))
    with _directory(root) as root_fd, _directory(resolved.parent) as parent_fd:
        root_identity, parent_identity = _identity(os.fstat(root_fd)), _identity(os.fstat(parent_fd))
        data, info = _file_bytes(parent_fd, resolved.name)
        if original.resolve(strict=True) != resolved or raw_root.resolve(strict=True) != root:
            raise DeliveryError("delivery_source_changed")
        with _directory(root) as current_root, _directory(resolved.parent) as current_parent:
            named = os.stat(resolved.name, dir_fd=current_parent, follow_symlinks=False)
            if (root_identity != _identity(os.fstat(current_root))
                    or parent_identity != _identity(os.fstat(current_parent)) or _identity(info) != _identity(named)):
                raise DeliveryError("delivery_source_changed")
    return resolved, data


def read_checked_snapshot(path: str | Path, *, sha256: str,
                          readable_roots: tuple[Path, ...], size_bytes: int | None = None) -> bytes:
    """Return the exact checked bytes; callers must not reopen the path for streaming."""
    digest = checked_digest(sha256)
    try:
        resolved, data = _read_checked(Path(path), readable_roots)
        if str(resolved) != str(Path(path).absolute()):
            raise DeliveryError("delivery_snapshot_retargeted")
        if size_bytes is not None and (not _integer(size_bytes) or len(data) != size_bytes):
            raise DeliveryError("delivery_snapshot_changed")
        if hashlib.sha256(data).hexdigest() != digest:
            raise DeliveryError("delivery_snapshot_changed")
        return data
    except (OSError, RuntimeError) as exc:
        raise DeliveryError("delivery_snapshot_unreadable") from exc


def _publish(workspace: Path, target: Path, data: bytes) -> None:
    """Publish complete bytes by exclusive hard link; never replace an existing result."""
    with _directory(workspace) as root_fd:
        original_root = _identity(os.fstat(root_fd))
        fd = os.dup(root_fd)
        try:
            for part in target.parent.relative_to(workspace).parts:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            temporary = ".delivery-" + uuid.uuid4().hex
            temp_fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            own = os.fstat(temp_fd)
            try:
                with os.fdopen(temp_fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                    # 930 交付完整性 · 第二道防线（与工具层的终局拒绝相互独立）：登记快照
                    # 一落盘就是**只读文件**。`write_file` / `> file` 这类"就地把文件截断改写"
                    # 的形状会在开文件那一步拿到 EACCES，连 PermissionEngine 都没走到——那些
                    # **不点名路径**的写形态（`python -c`、MCP 工具、直接调用执行器）也因此
                    # 多了一道。**残余边界照实写**：同 uid 可以 `chmod` 回去（那一步由读取侧的
                    # 摘要核对兜底，见 `read_checked_snapshot`）；本层不是权限边界，只是让
                    # "原地覆盖"不再是顺手就能发生的事。
                    os.fchmod(handle.fileno(), _SNAPSHOT_MODE)
                try:
                    os.link(temporary, target.name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                    os.fsync(fd)
                except FileExistsError:
                    existing, _ = _file_bytes(fd, target.name)
                    if existing != data:
                        raise DeliveryError("delivery_snapshot_conflict")
            finally:
                named = os.stat(temporary, dir_fd=fd, follow_symlinks=False)
                if _identity(named) == _identity(own):
                    os.unlink(temporary, dir_fd=fd)
            with _directory(workspace) as current:
                if _identity(os.fstat(current)) != original_root:
                    raise DeliveryError("delivery_source_changed")
        finally:
            os.close(fd)


def _previous_reference_facts(turn: dict, previous_turn_writes: Sequence[dict]) -> dict:
    """Only host-bound, earlier durable facts can describe an unchanged reference.

    Bad last facts are retained: they must never fall back to earlier good bytes.
    The manager supplies these proofs only for automatic member-chat discovery;
    ordinary declaration preparation has no previous-reference exemption.
    """
    selected = {}
    for proof in previous_turn_writes:
        if not isinstance(proof, dict):
            continue
        previous, writes = proof.get("turn"), proof.get("writes")
        if (not isinstance(previous, dict) or not isinstance(writes, dict)
                or writes.get("ok") is not True or not isinstance(writes.get("writes"), list)
                or turn["source_kind"] != "member_conversation"
                or any(previous.get(key) != turn[key] for key in
                       ("project_id", "member_id", "source_session_id", "source_kind", "task_id"))
                or previous.get("source_turn_id") == turn["source_turn_id"]
                or not isinstance(previous.get("source_turn_id"), str)
                or not re.fullmatch(r"[0-9a-f]{32}", previous["source_turn_id"])
                or not _integer(previous.get("start_write_step"))
                or previous["start_write_step"] >= turn["start_write_step"]):
            continue
        end = previous.get("end_write_step")
        end = turn["start_write_step"] if end is None else end
        if not _integer(end) or not previous["start_write_step"] <= end <= turn["start_write_step"]:
            continue
        for fact in writes["writes"]:
            if (not isinstance(fact, dict) or not isinstance(fact.get("target"), str)
                    or fact.get("session_id") != turn["source_session_id"]
                    or fact.get("source_turn_id") != previous["source_turn_id"]
                    or not _integer(fact.get("step"))
                    or not previous["start_write_step"] < fact["step"] <= end):
                continue
            old = selected.get(fact["target"])
            if old is None or fact["step"] >= old["step"]:
                selected[fact["target"]] = fact
    return selected


def _unchanged_previous_reference(fact: dict | None, data: bytes) -> bool:
    if not fact or not _evidence_kind(fact) or type(fact.get("length")) is not int:
        return False
    try:
        digest = checked_digest(fact.get("sha256"), ledger=True)
    except DeliveryError:
        return False
    return fact["length"] == len(data) and hashlib.sha256(data).hexdigest() == digest


def prepare_delivery(*, turn: dict, writes: dict, workspace: Path,
                     readable_roots: tuple[Path, ...], task_report: dict | None = None,
                     previous_turn_writes: Sequence[dict] = (),
                     revision_input_manifest: Sequence[dict] = ()) -> dict:
    result = {"status": "failed", "failure_code": "", "prepared_files": [], "task_report": None,
              "failure_files": []}
    try:
        validate_turn(turn)
        declarations = _declarations(turn["raw_final_text"])
        if not declarations and task_report is None:
            if turn["source_kind"] == "task_attempt":
                raise DeliveryError("delivery_task_report_missing")
            return dict(result, status="no_delivery", failure_code="no_delivery")
        if not isinstance(writes, dict) or writes.get("ok") is not True or not isinstance(writes.get("writes"), list):
            raise DeliveryError("delivery_write_evidence_unavailable")
        base = Path(workspace).resolve(strict=True)
        # The destination is the source workspace, not an extra write authority.
        if not any(base.is_relative_to(root) for _, root in _available_roots(readable_roots)):
            raise DeliveryError("delivery_path_outside_roots")
        facts = {}
        for fact in writes["writes"]:
            if not isinstance(fact, dict):
                raise DeliveryError("delivery_write_evidence_invalid")
            facts[fact.get("target")] = fact  # never fall back from a bad last fact
        previous_facts = _previous_reference_facts(turn, previous_turn_writes) if task_report is None else {}
        # Only the manager's verified revision manifest describes the copies
        # seeded by the host. An unchanged copy can appear as a reference.
        revision_inputs = {
            base / directory / entry["path"]: (entry["bytes"], entry["sha256"])
            for entry in revision_input_manifest for directory in ("source", "work")
        } if turn["source_kind"] == "task_attempt" and task_report is not None else {}
        referenced_inputs = set()
        candidates = []
        seen = set()
        for path in declarations:
            declared = base / path
            source, data = _read_checked(declared, readable_roots)
            if str(source) in seen:
                continue
            fact = facts.get(str(source))
            # A current fact always takes precedence, including an invalid one.
            # Only a proven, byte-identical prior working file is merely a link.
            if fact is None and _unchanged_previous_reference(previous_facts.get(str(source)), data):
                continue
            original = revision_inputs.get(source)
            if (fact is None and original is not None and declared == source
                    and original == (len(data), hashlib.sha256(data).hexdigest())):
                referenced_inputs.add(str(source))
                continue
            if (not fact or fact.get("session_id") != turn["source_session_id"]
                    or fact.get("source_turn_id") != turn["source_turn_id"]
                    or not _integer(fact.get("step"))
                    or not turn["start_write_step"] < fact["step"] <= turn["end_write_step"]):
                raise DeliveryError("delivery_write_evidence_missing", files=(str(source),))
            evidence_kind = _evidence_kind(fact)
            if not evidence_kind:
                raise DeliveryError("delivery_write_evidence_missing", files=(str(source),))
            digest = checked_digest(fact.get("sha256"), ledger=True)
            if hashlib.sha256(data).hexdigest() != digest or (fact.get("length") is not None and fact["length"] != len(data)):
                raise DeliveryError("delivery_source_changed")
            seen.add(str(source))
            candidates.append((source, data, digest, fact["step"], evidence_kind,
                               mimetypes.guess_type(source.name)[0] or "application/octet-stream"))
        if referenced_inputs and not candidates:
            code = "delivery_write_evidence_missing" if facts else REVISION_OUTPUT_REQUIRED
            raise DeliveryError(code, files=tuple(sorted(referenced_inputs)))
        if task_report is not None:
            if (turn["source_kind"] != "task_attempt" or not isinstance(task_report, dict)
                    or not isinstance(task_report.get("summary"), str) or not isinstance(task_report.get("detail"), str)
                    or not isinstance(task_report.get("evidence"), dict) or not isinstance(task_report.get("artifact"), dict)):
                raise DeliveryError("delivery_task_report_invalid")
            spec = task_report["artifact"]
            if spec.get("kind") != "text/markdown" or not isinstance(spec.get("path"), str):
                raise DeliveryError("delivery_task_report_invalid")
            source, data = _read_checked(Path(spec["path"]), readable_roots)
            digest = checked_digest(spec.get("sha256"))
            if hashlib.sha256(data).hexdigest() != digest or str(source) in seen or str(source) in referenced_inputs:
                raise DeliveryError("delivery_task_report_invalid")
            candidates.append((source, data, digest, None, "execution_report", "text/markdown"))
            task_report = dict(task_report, artifact=dict(spec, path=str(source), sha256=digest))
        elif turn["source_kind"] == "task_attempt":
            raise DeliveryError("delivery_task_report_missing")
        if not candidates:
            return dict(result, status="no_delivery", failure_code="no_delivery")
        prepared = []
        for source, data, digest, step, evidence_kind, kind in candidates:
            target = (base / ".project-artifacts" / turn["project_id"] / "deliveries" / turn["source_turn_id"]
                      / hashlib.sha256(str(source).encode("utf-8")).hexdigest() / source.name)
            _publish(base, target, data)
            read_checked_snapshot(target, sha256=digest, readable_roots=(base,), size_bytes=len(data))
            prepared.append({"artifact_id": artifact_id_for(turn, str(source), digest), "source_path": str(source),
                             "path": str(target), "kind": kind, "sha256": digest, "size_bytes": len(data),
                             "write_step": step, "evidence_kind": evidence_kind})
        return dict(result, status="prepared", prepared_files=prepared, task_report=task_report)
    except DeliveryError as exc:
        return dict(result, failure_code=exc.code, failure_files=list(exc.files))
    except (OSError, RuntimeError, TypeError, ValueError):
        return dict(result, failure_code="delivery_prepare_failed")

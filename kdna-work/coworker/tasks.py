"""Headless tasks — work the owner dispatches from a phone, executed by this home.

Phase 9's second half is "the app is the main surface": a phone writes one sentence, the home
runs it, and the result comes back to the phone. The pieces already exist and are deliberately
reused rather than duplicated:

* the **authorization** is the device gate plus the Inbox state machine. A dispatched task is
  addressed to a namespaced item id (:data:`TASK_ITEM_PREFIX`), and the phone's answer is
  accepted through ``SessionManager.accept_mobile_frame`` -- the same four gates an ordinary
  answer passes. There is no second door;
* the **execution** is an ordinary :class:`coworker.engine.TurnEngine` turn, so approvals park in
  the same Inbox, over the same transports, and the phone sees the same cards;
* the **result** is an ordinary Inbox item, so it reaches the phone over the transport that is
  already wired (``inbox_transport`` R7) instead of a new channel.

What this module owns is only the *lifecycle*: one task record per dispatched sentence, with an
honest state (``queued`` → ``running`` → ``answered`` / ``failed``), a single-use dispatch nonce
(so a retried frame cannot run the same sentence twice), and a bounded, append-only note list so
"what happened" is answerable after the fact.

Stage 10 (2026-09-19) adds the two things that make a dispatched task a **first-class object on
the desktop** without inventing a second chain: the desktop is a second *entry* into the same
store (``TASK_SOURCE_DESKTOP``), and a task can end on the desktop's own say-so
(``taken_over`` / ``cancelled``) when the owner takes it over or drops it. Neither new state is a
new authorization path -- ``accept`` is still the only way in and the runner is still the only
thing that executes -- they are two more terminal outcomes of the one lifecycle.

Nothing here reads a credential, opens a socket, or decides whether a device may act.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
import uuid
import copy
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .secrets import write_private_text

#: The item-id namespace a dispatched task lives in. Both ends spell it the same way; the phone
#: builds ``task:<task_id>`` for its own item, the home strips the prefix and looks the record up.
#: A task id is 12 hex characters and never contains the separator, so removing the prefix is a
#: lookup, not a parse.
TASK_ITEM_PREFIX = "task:"

#: What the phone is allowed to send as a task id. Lowercase hex only, so the same string is safe
#: in a JSON route block, in a log line, and as a filename fragment.
TASK_ID_PATTERN = re.compile(r"^t[0-9a-f]{12}$")

#: The longest sentence a dispatched task may carry. One sentence is the contract; a longer string
#: is refused by name rather than truncated silently (a truncated instruction is a different one).
MAX_TASK_TEXT_CHARS = 120

#: A dispatch nonce is the replay defence: one nonce, one accepted task.
MAX_TASK_NONCE_CHARS = 64

#: Task states. ``queued`` is the honest name for "the home has it and has not started yet" --
#: never "accepted by the agent".
STATE_QUEUED = "queued"
STATE_RUNNING = "running"
STATE_ANSWERED = "answered"
STATE_FAILED = "failed"
#: Stage 10: the owner took this thread over on the desktop. The unattended run stops (if it is
#: still going) and the human drives the session from there -- so the phone must say "handled on
#: the desktop", never "finished".
STATE_TAKEN_OVER = "taken_over"
#: Stage 10: the owner dropped the task before it reached an outcome. Nothing was produced.
STATE_CANCELLED = "cancelled"

FAILURE_APPROVAL_DENIED = "approval_denied"
FILE_OPERATION_DENIED_NOTE = "有一项文件操作未获批准，未执行该操作。"

#: States a task never leaves. A later report can not walk one of these backwards.
TERMINAL_STATES = frozenset({STATE_ANSWERED, STATE_FAILED, STATE_TAKEN_OVER, STATE_CANCELLED})

#: Where a task came from. A device id is what makes a dispatch a *mobile* one; the desktop's own
#: entry records ``TASK_SOURCE_DESKTOP`` explicitly instead of leaving the field empty and letting a
#: reader infer it (the source is a stored fact, not a guess about a blank string).
TASK_SOURCE_MOBILE = "mobile"
TASK_SOURCE_DESKTOP = "desktop"

#: The thread a dispatched task runs in, spelled the same way everywhere. It is an internal
#: session id (``__``-prefixed) *and* a real session: the desktop can open it, read it and
#: continue it exactly like a session the user started, which is what "one chain" means.
TASK_SESSION_PREFIX = "__task__"

#: How a task's outcome is spelled on the one prose field a phone can read (``title_short``, the
#: only content-bearing field the frozen summary has). The phone mirrors this map key for key
#: (``src/task/dispatch.ts::TASK_OUTCOME_PREFIXES``): the marker says *which* outcome it was, and
#: the item's own ``state`` still says that the item is resolved. Nothing else is smuggled -- the
#: field set is unchanged, both ends declare the same four words, and a task whose title carries
#: no marker keeps the pre-stage-10 reading ("resolved means answered").
OUTCOME_TITLES = {
    STATE_ANSWERED: "已完成",
    STATE_FAILED: "失败",
    STATE_TAKEN_OVER: "已在桌面处理",
    STATE_CANCELLED: "已取消",
}

#: Refusals this module raises. Both are *frame* refusals in the existing vocabulary: a task frame
#: that is not a task shape is a malformed frame, and one the home already has is a duplicate. No
#: new word is invented for "the relay did not like it".
CODE_MALFORMED_TASK = "malformed_frame"
CODE_DUPLICATE_TASK = "duplicate_answer"

#: Detail-projection mode for a mobile-dispatched task that ran without a task-level selection
#: but actually executed under the workspace's active judgment asset at run time.
MODE_WORKSPACE_ACTIVE = "workspace_active"

_WORKSPACE_JUDGMENT_KEYS = frozenset({
    "asset_id",
    "title",
    "version",
    "digest",
    "file_sha256",
    "path",
    "adopted",
    "captured_at",
    "session_id",
})
_ADOPTED_ITEM_KEYS = frozenset({"section", "index", "digest", "judgment_id"})
_WJ_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_WJ_FILE_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_WJ_SCALAR_LIMITS: dict[str, int] = {
    "asset_id": 256,
    "title": 256,
    "version": 64,
    "digest": 128,
    "path": 1024,
    "captured_at": 64,
    "session_id": 128,
}
_WJ_ADOPTED_LIMITS: dict[str, int] = {
    "section": 64,
    "digest": 128,
    "judgment_id": 256,
}
_WJ_MAX_ADOPTED_ITEMS = 256
_WJ_MAX_ADOPTED_INDEX = 10_000


def _clean_wj_str(value: Any, *, max_len: int) -> Optional[str]:
    """Accept ONLY ``str`` scalars, strip control/BiDi chars, and enforce ``max_len``.

    Never calls ``str()`` on non-string values (dicts, lists, objects), preventing
    structured payload bodies from being flattened into metadata fields.
    """
    if not isinstance(value, str):
        return None
    cleaned = _WJ_CONTROL_CHAR_RE.sub("", value).strip()
    if not cleaned:
        return None
    return cleaned[:max_len]


def _valid_wj_str(value: Any, *, max_len: int, allow_empty: bool = False) -> bool:
    if not isinstance(value, str):
        return False
    if not allow_empty and not value:
        return False
    if len(value) > max_len:
        return False
    if _WJ_CONTROL_CHAR_RE.search(value):
        return False
    return True


def validate_workspace_judgment(value: Any) -> None:
    """Validate private workspace-judgment metadata on a TaskRecord (never body/content)."""
    if not isinstance(value, dict):
        raise ValueError("invalid_workspace_judgment")
    if not set(value).issubset(_WORKSPACE_JUDGMENT_KEYS):
        raise ValueError("invalid_workspace_judgment")
    for key, max_len in _WJ_SCALAR_LIMITS.items():
        if key in value and value[key] is not None:
            if not _valid_wj_str(value[key], max_len=max_len, allow_empty=True):
                raise ValueError("invalid_workspace_judgment")
    if not (value.get("asset_id") or value.get("title")):
        raise ValueError("invalid_workspace_judgment")
    if "file_sha256" in value and (
        not isinstance(value["file_sha256"], str) or not _WJ_FILE_SHA256_RE.fullmatch(value["file_sha256"])
    ):
        raise ValueError("invalid_workspace_judgment")
    adopted = value.get("adopted")
    if adopted is not None:
        if not isinstance(adopted, list) or len(adopted) > _WJ_MAX_ADOPTED_ITEMS:
            raise ValueError("invalid_workspace_judgment")
        for item in adopted:
            if not isinstance(item, dict) or not set(item).issubset(_ADOPTED_ITEM_KEYS):
                raise ValueError("invalid_workspace_judgment")
            if (
                not _valid_wj_str(item.get("section"), max_len=_WJ_ADOPTED_LIMITS["section"])
                or type(item.get("index")) is not int
                or item["index"] < 1
                or item["index"] > _WJ_MAX_ADOPTED_INDEX
                or not _valid_wj_str(item.get("digest"), max_len=_WJ_ADOPTED_LIMITS["digest"])
            ):
                raise ValueError("invalid_workspace_judgment")
            if "judgment_id" in item and not _valid_wj_str(
                item["judgment_id"], max_len=_WJ_ADOPTED_LIMITS["judgment_id"]
            ):
                raise ValueError("invalid_workspace_judgment")


def sanitize_workspace_judgment(
    meta: Any,
    *,
    session_id: str = "",
    captured_at: str = "",
) -> Optional[dict[str, Any]]:
    """Extract only sanitized execution-time workspace judgment metadata (zero body text)."""
    if not isinstance(meta, dict):
        return None
    asset_id = _clean_wj_str(meta.get("asset_id"), max_len=_WJ_SCALAR_LIMITS["asset_id"])
    title = _clean_wj_str(meta.get("title"), max_len=_WJ_SCALAR_LIMITS["title"])
    if asset_id is None and title is None:
        return None
    out: dict[str, Any] = {
        "asset_id": asset_id,
        "title": title,
        "version": _clean_wj_str(meta.get("version"), max_len=_WJ_SCALAR_LIMITS["version"]),
    }
    digest = _clean_wj_str(meta.get("digest"), max_len=_WJ_SCALAR_LIMITS["digest"])
    if digest:
        out["digest"] = digest
    file_sha256 = meta.get("file_sha256")
    if isinstance(file_sha256, str) and _WJ_FILE_SHA256_RE.fullmatch(file_sha256):
        out["file_sha256"] = file_sha256
    path = _clean_wj_str(meta.get("path"), max_len=_WJ_SCALAR_LIMITS["path"])
    if path:
        out["path"] = path
    raw_adopted = meta.get("adopted")
    if isinstance(raw_adopted, list):
        adopted: list[dict[str, Any]] = []
        for item in raw_adopted:
            if len(adopted) >= _WJ_MAX_ADOPTED_ITEMS:
                break
            if not isinstance(item, dict):
                continue
            section = _clean_wj_str(item.get("section"), max_len=_WJ_ADOPTED_LIMITS["section"])
            index = item.get("index")
            item_digest = _clean_wj_str(item.get("digest"), max_len=_WJ_ADOPTED_LIMITS["digest"])
            if (
                section
                and type(index) is int
                and 1 <= index <= _WJ_MAX_ADOPTED_INDEX
                and item_digest
            ):
                coord: dict[str, Any] = {
                    "section": section,
                    "index": index,
                    "digest": item_digest,
                }
                jid = _clean_wj_str(
                    item.get("judgment_id"), max_len=_WJ_ADOPTED_LIMITS["judgment_id"]
                )
                if jid:
                    coord["judgment_id"] = jid
                adopted.append(coord)
        if adopted:
            out["adopted"] = adopted
    clean_captured = (
        _clean_wj_str(captured_at, max_len=_WJ_SCALAR_LIMITS["captured_at"])
        or _clean_wj_str(meta.get("captured_at"), max_len=_WJ_SCALAR_LIMITS["captured_at"])
        or _now_iso()
    )
    out["captured_at"] = clean_captured
    clean_sid = (
        _clean_wj_str(session_id, max_len=_WJ_SCALAR_LIMITS["session_id"])
        or _clean_wj_str(meta.get("session_id"), max_len=_WJ_SCALAR_LIMITS["session_id"])
    )
    if clean_sid:
        out["session_id"] = clean_sid
    validate_workspace_judgment(out)
    return out


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_task_id() -> str:
    """A fresh task id: ``t`` + 12 hex characters (matches :data:`TASK_ID_PATTERN`)."""
    return "t" + secrets.token_hex(6)


def task_item_id(task_id: str) -> str:
    """The inbox-item id a task projects to, on both ends."""
    return f"{TASK_ITEM_PREFIX}{task_id}"


def task_id_from_item_id(item_id: str) -> str:
    """The task id an item id names, or ``""`` when it names none of ours."""
    text = str(item_id or "")
    if not text.startswith(TASK_ITEM_PREFIX):
        return ""
    candidate = text[len(TASK_ITEM_PREFIX) :]
    return candidate if TASK_ID_PATTERN.match(candidate) else ""


def task_session_id(task_id: str) -> str:
    """The internal session id a task runs in (``__task__t…``)."""
    return f"{TASK_SESSION_PREFIX}{task_id}"


def task_item_title(state: str, sentence: str, *, failure_kind: str = "",
                    file_operation_denied: bool = False, limit: int = 60) -> str:
    """The title of a task's result item: the outcome word, then the sentence.

    One field, two facts, both of them the home's own -- and the sentence is bounded before the
    label is prepended, so the label can never be truncated away by a long instruction.
    """
    text = " ".join(str(sentence or "").split())
    if state == STATE_FAILED and failure_kind == FAILURE_APPROVAL_DENIED:
        text = f"文件操作未获批准 · {text}"
    elif state == STATE_ANSWERED and file_operation_denied:
        return f"已回复，文件操作未获批准：{text[:limit]}"
    text = text[:limit]
    label = OUTCOME_TITLES.get(str(state or ""), "")
    return f"{label}：{text}" if label else text


@dataclass
class TaskNote:
    """One append-only lifecycle note. ``kind`` is a wire word, never prose."""

    at: str
    kind: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AssistantTaskBinding:
    """Server-created private attribution; never a mobile payload or permission."""
    subject: str
    assistant_id: str
    device_id: str
    grant_id: str
    pairing_fingerprint: str
    session_id: str

    def __post_init__(self):
        if any(not isinstance(value, str) or not value for value in asdict(self).values()):
            raise ValueError("invalid_assistant_task_binding")


@dataclass
class TaskRecord:
    """One dispatched task and everything known about it."""

    task_id: str
    text: str
    device_id: str = ""
    device_name: str = ""
    session_id: str = ""
    #: ``mobile`` (a paired device dispatched it) or ``desktop`` (the owner dispatched it here).
    #: Recorded at accept time so the read surface never has to infer it from a blank device id.
    source: str = ""
    state: str = STATE_QUEUED
    created_at: str = field(default_factory=_now_iso)
    started_at: str = ""
    finished_at: str = ""
    answered_by: str = ""
    answered_via: str = ""
    #: Who ended the task outside of an answer -- "desktop" for a takeover or a cancel.
    handled_by: str = ""
    handled_at: str = ""
    result_text: str = ""
    failure_kind: str = ""
    error: str = ""
    file_operation_denied: bool = False
    attempts: int = 0
    nonce: str = ""
    notes: list[dict[str, Any]] = field(default_factory=list)
    assistant_binding: Optional[AssistantTaskBinding] = None
    assistant_prepared: bool = False
    #: F3-1: task-level judgment selection + read evidence. Private metadata only —
    #: never the read body (see coworker.task_judgment). Missing on legacy records.
    judgment_binding: Optional[dict[str, Any]] = None
    #: E4: execution-time workspace active judgment metadata observed by TaskRunner when
    #: ``judgment_binding is None`` (e.g. mobile dispatch). Private sanitized metadata only —
    #: never the capsule/judgment body. Omitted from ``to_dict()`` when absent and stripped
    #: from ``view()``; projected only through ``task_detail_view()``.
    workspace_judgment: Optional[dict[str, Any]] = None

    def __post_init__(self):
        if isinstance(self.assistant_binding, dict):
            self.assistant_binding = AssistantTaskBinding(**self.assistant_binding)
        if self.assistant_binding is not None:
            if (not isinstance(self.assistant_binding, AssistantTaskBinding)
                    or self.assistant_binding.device_id != self.device_id
                    or self.assistant_binding.session_id != task_session_id(self.task_id)
                    or self.session_id != self.assistant_binding.session_id
                    or type(self.assistant_prepared) is not bool):
                raise ValueError("invalid_assistant_task_binding")
            if self.judgment_binding is not None:
                raise ValueError("invalid_task_judgment_binding")
            if self.workspace_judgment is not None:
                raise ValueError("invalid_workspace_judgment")
        if self.judgment_binding is not None:
            from .task_judgment import validate_binding

            validate_binding(self.judgment_binding)
        if self.workspace_judgment is not None:
            validate_workspace_judgment(self.workspace_judgment)

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        if self.assistant_binding is None:
            value.pop("assistant_binding")
            value.pop("assistant_prepared")
        if self.judgment_binding is None:
            value.pop("judgment_binding", None)
        if self.workspace_judgment is None:
            value.pop("workspace_judgment", None)
        if not self.file_operation_denied:
            value.pop("file_operation_denied", None)
        return value

    def view(self) -> dict[str, Any]:
        """The local read projection; private assistant attribution never rides it.

        ``result`` is an alias for ``result_text`` on purpose: the *wire* field the phone reads is
        ``result_text``'s value under the name ``result`` (``task_result_view``), and one record
        that answers to both names keeps a reader from having to know which side of the wire it is
        looking at.
        """
        public = self.to_dict()
        public.pop("assistant_binding", None)
        public.pop("assistant_prepared", None)
        # Private task-level judgment evidence rides only the dedicated detail projection.
        public.pop("judgment_binding", None)
        public.pop("workspace_judgment", None)
        return {
            **public,
            "result": self.result_text,
            # Stage 10: the desktop view names the source in words, so a row never has to guess
            # what an empty device id meant. ``source_label`` is the device's own display name
            # (the human's words) and stays "" for the desktop, whose label the GUI localizes.
            "source": self.source or (TASK_SOURCE_MOBILE if self.device_id else TASK_SOURCE_DESKTOP),
            "source_label": self.device_name or "",
        }


class TaskRefused(RuntimeError):
    """A task frame or task action was refused. ``code`` is a machine-readable reason."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = str(code)
        self.reason = str(reason)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": False, "code": self.code, "error": self.reason}


def check_task_payload(payload: Any) -> tuple[bool, str, str]:
    """Is this a well-formed task dispatch? ``(ok, code, reason)``, never raising.

    Four mechanical rules, all payload-local: it is an object; it declares the task protocol
    version this home understands; it carries a task id of the declared shape; and its sentence is
    a non-empty string inside the declared ceiling. The nonce is checked as a string when present
    -- whether it has been *used* is a question about stored state, and it is answered by
    :meth:`DispatchedTaskStore.accept`, not here.
    """
    if not isinstance(payload, dict):
        return False, CODE_MALFORMED_TASK, "任务载荷不是对象（JSON object）"
    version = payload.get("v")
    if version != 1:
        return False, CODE_MALFORMED_TASK, f"未知的任务载荷版本：{version!r}（本机只认 1）"
    task_id = payload.get("task_id")
    if not isinstance(task_id, str) or not TASK_ID_PATTERN.match(task_id):
        return False, CODE_MALFORMED_TASK, "任务载荷的 task_id 形状不对（t + 12 位十六进制）"
    text = payload.get("text")
    if not isinstance(text, str):
        return False, CODE_MALFORMED_TASK, "任务载荷的 text 必须是字符串"
    if not text.strip():
        return False, CODE_MALFORMED_TASK, "任务载荷的 text 为空（一句话任务是空的就不成立）"
    if len(text) > MAX_TASK_TEXT_CHARS:
        return (
            False,
            CODE_MALFORMED_TASK,
            f"任务载荷的 text 有 {len(text)} 字符，超过上限 {MAX_TASK_TEXT_CHARS}",
        )
    nonce = payload.get("nonce", "")
    if not isinstance(nonce, str) or len(nonce) > MAX_TASK_NONCE_CHARS:
        return False, CODE_MALFORMED_TASK, "任务载荷的 nonce 必须是短字符串"
    outside = sorted(key for key in payload if key not in {"v", "task_id", "text", "nonce"})
    if outside:
        return (
            False,
            CODE_MALFORMED_TASK,
            f"任务载荷出现白名单外字段：{outside}（允许：nonce, task_id, text, v）",
        )
    return True, "", ""


class DispatchedTaskStore:
    """The task records, on disk next to the Inbox they project into.

    One process owns the state directory (``state_owner``), so this store uses the same in-process
    lock discipline as ``InboxStore``: an integer-keyed JSON document, written whole, with the
    owner's file permissions. New assistant tasks also hold server-created private
    attribution (not a credential); public projections explicitly exclude that group.
    """

    def __init__(self, path: Optional[str | Path] = None, *, clock=None) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.RLock()
        self._persistence_failed = False
        self.assistant_visible = lambda record: False  # public projections fail closed
        self.assistant_session_reserved = lambda session_id: False
        self._tasks: dict[str, TaskRecord] = {}
        self._assistant_originals: dict[str, tuple] = {}
        self._clock = clock or time.time
        self._load()

    # -- persistence -------------------------------------------------------------
    def _load(self) -> None:
        if self.path and self.path.is_file():
            raw = json.loads(self.path.read_text(encoding="utf-8") or "{}")
            for entry in raw.get("tasks", []):
                if (("assistant_binding" in entry and not entry["assistant_binding"])
                        or ("assistant_prepared" in entry and "assistant_binding" not in entry)):
                    raise ValueError("invalid_assistant_task_binding")
                record = TaskRecord(**entry)
                self._tasks[record.task_id] = record
                if record.assistant_binding:
                    self._assistant_originals[record.task_id] = self._assistant_signature(record)

    @staticmethod
    def _assistant_signature(record):
        return (record.task_id, record.assistant_binding, record.session_id, record.device_id,
                record.source, record.text, record.nonce)

    def is_assistant(self, task_id):
        record = self.get(task_id)
        return (task_id in self._assistant_originals or bool(record and record.assistant_binding)
                or self.assistant_session_reserved(task_session_id(task_id)))

    def _guard_assistant_save(self):
        if not self._assistant_originals and not any(t.assistant_binding for t in self._tasks.values()):
            return
        try:
            if self._persistence_failed or not self.path:
                raise ValueError("unavailable persistence")
            previous = {}
            if self.path.exists():
                for raw in json.loads(self.path.read_text(encoding="utf-8"))["tasks"]:
                    row = TaskRecord(**raw)
                    if row.task_id in previous:
                        raise ValueError("duplicate task")
                    previous[row.task_id] = row
            for tid, original in self._assistant_originals.items():
                if tid not in previous or self._assistant_signature(previous[tid]) != original:
                    raise ValueError("persisted binding changed")
            for tid, before in previous.items():
                after = self.get(tid)
                if before.assistant_binding:
                    if after is None or self._assistant_signature(before) != self._assistant_signature(after):
                        raise ValueError("immutable binding changed")
                    if (after.attempts < before.attempts
                            or (before.state in TERMINAL_STATES and after.state != before.state)
                            or (before.assistant_prepared and not after.assistant_prepared)):
                        raise ValueError("assistant task lifecycle cannot rewind")
                elif after and after.assistant_binding:
                    raise ValueError("ordinary task cannot be upgraded")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise TaskRefused("assistant_task_binding_immutable", "任务归属不可替换") from exc

    def _save(self) -> None:
        self._guard_assistant_save()
        if not self.path:
            return
        payload = json.dumps(
            {"tasks": [t.to_dict() for t in self._tasks.values()]}, indent=2, ensure_ascii=False
        )
        try:
            write_private_text(self.path, payload)
        except OSError:
            self._persistence_failed = True
            raise
        self._assistant_originals = {tid: self._assistant_signature(record) for tid, record in self._tasks.items()
                                    if record.assistant_binding}

    # -- lifecycle ---------------------------------------------------------------
    def accept(
        self,
        *,
        task_id: str,
        text: str,
        device_id: str,
        device_name: str = "",
        nonce: str = "",
        source: str = "",
        judgment_binding: Optional[dict[str, Any]] = None,
    ) -> tuple[TaskRecord, bool]:
        """Accept one immutable dispatch, or return its exact retry under the same lock.

        An id/nonce collision is not permission to read the existing record. Missing legacy
        source and nonce fields keep their original effective values; no row is migrated.
        """
        return self._accept(
            task_id=task_id, text=text, device_id=device_id, device_name=device_name,
            nonce=nonce, source=source, judgment_binding=judgment_binding,
        )

    def accept_failed(
        self, *, task_id: str, text: str, device_id: str, device_name: str = "",
        nonce: str = "", source: str = "", failure_kind: str, error: str,
    ) -> TaskRecord:
        """Atomically create a NEW failed dispatch. Never mutate or return an existing one."""
        record, _created = self._accept(
            task_id=task_id, text=text, device_id=device_id, device_name=device_name,
            nonce=nonce, source=source, failure=(str(failure_kind), str(error)),
        )
        return record

    def _accept(
        self, *, task_id: str, text: str, device_id: str, device_name: str,
        nonce: str, source: str, failure: Optional[tuple[str, str]] = None,
        assistant_binding: Optional[AssistantTaskBinding] = None, preflight=None,
        judgment_binding: Optional[dict[str, Any]] = None,
    ) -> tuple[TaskRecord, bool]:
        device_id = str(device_id)
        source = str(source) or (TASK_SOURCE_MOBILE if device_id else TASK_SOURCE_DESKTOP)
        text = str(text).strip()
        nonce = str(nonce or "")  # opaque: unlike prose, nonce whitespace is significant
        refused = "任务标识或重试参数与已登记派发不一致"
        if assistant_binding is not None and judgment_binding is not None:
            raise TaskRefused("invalid_task_judgment_binding", "助手任务不支持判断选择")
        with self._lock:
            if assistant_binding is None and self.is_assistant(task_id):
                raise TaskRefused(CODE_DUPLICATE_TASK, refused)
            if assistant_binding is not None and self._persistence_failed:
                raise TaskRefused("assistant_task_store_unavailable", "任务持久化不可用")
            existing = self._tasks.get(task_id)
            if existing is not None:
                existing_source = existing.source or (
                    TASK_SOURCE_MOBILE if existing.device_id else TASK_SOURCE_DESKTOP
                )
                if (failure is not None or (self.is_assistant(task_id) and assistant_binding is None)
                        or existing.assistant_binding != assistant_binding
                        or existing.judgment_binding != judgment_binding) or (
                    existing.device_id, existing_source, existing.text.strip(), existing.nonce or ""
                ) != (device_id, source, text, nonce):
                    raise TaskRefused(CODE_DUPLICATE_TASK, refused)
                return existing, False
            if nonce and any(
                record.device_id == device_id and record.nonce == nonce
                for record in self._tasks.values()
            ):
                raise TaskRefused(CODE_DUPLICATE_TASK, refused)
            if preflight is not None:
                preflight()
            record = TaskRecord(
                task_id=task_id, text=text, device_id=device_id,
                device_name=str(device_name), source=source, nonce=nonce,
                assistant_binding=assistant_binding,
                session_id=assistant_binding.session_id if assistant_binding else "",
                judgment_binding=judgment_binding,
            )
            record.notes.append(
                TaskNote(at=_now_iso(), kind="dispatched", detail=str(device_name or device_id)).to_dict()
            )
            if failure is not None:
                record.state = STATE_FAILED
                record.failure_kind, record.error = failure
                record.finished_at = _now_iso()
                record.notes.append(
                    TaskNote(at=_now_iso(), kind="failed", detail=record.failure_kind).to_dict()
                )
            self._tasks[task_id] = record
            try:
                self._save()
            except (OSError, TaskRefused):
                self._tasks.pop(task_id, None)
                raise
            return record, True

    def _accept_assistant(self, *, binding, preflight, **dispatch):
        return self._accept(assistant_binding=binding, preflight=preflight, **dispatch)

    def durable_assistant(self, task_id: str) -> TaskRecord:
        """Exact disk/cache agreement before any assistant claim or side effect."""
        with self._lock:
            try:
                record = self.get(task_id)
                if self._persistence_failed or not self.path or not record or not record.assistant_binding:
                    raise ValueError("missing durable binding")
                if self._assistant_originals.get(task_id) != self._assistant_signature(record):
                    raise ValueError("immutable binding changed")
                entries = json.loads(self.path.read_text(encoding="utf-8"))["tasks"]
                rows = [row for row in entries if row["task_id"] == task_id]
                if len(rows) != 1 or TaskRecord(**rows[0]).to_dict() != record.to_dict():
                    raise ValueError("durable mismatch")
                return copy.deepcopy(record)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                raise TaskRefused("assistant_task_store_unavailable", "任务持久化不可用") from exc

    def _prepare_assistant(self, task_id: str):
        with self._lock:
            self.durable_assistant(task_id)
            record = self._tasks[task_id]
            if not record.assistant_prepared:
                record.assistant_prepared = True
                self._save()

    def peek_by_nonce(self, device_id: str, nonce: str) -> Optional[TaskRecord]:
        """The task a given device already dispatched with this nonce, if any."""
        if not nonce:
            return None
        for record in self.list():
            if record.device_id == device_id and record.nonce == nonce:
                return record
        return None

    def mark_running(
        self,
        task_id: str,
        *,
        session_id: str = "",
        attempt: Optional[dict[str, Any]] = None,
    ) -> Optional[TaskRecord]:
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None:
                return None
            if record.state in TERMINAL_STATES:
                return record
            if record.assistant_binding and session_id != record.assistant_binding.session_id:
                raise TaskRefused("assistant_task_binding_mismatch", "任务归属不匹配")
            record.state = STATE_RUNNING
            record.attempts += 1
            record.started_at = _now_iso()
            if session_id:
                record.session_id = str(session_id)
            record.notes.append(TaskNote(at=_now_iso(), kind="running").to_dict())
            if record.judgment_binding is not None and attempt is not None:
                entry: dict[str, Any] = {
                    "n": record.attempts,
                    "at": _now_iso(),
                }
                if session_id:
                    entry["session_id"] = str(session_id)
                entry.update(attempt)
                attempts = record.judgment_binding.setdefault("attempts", [])
                if isinstance(attempts, list):
                    attempts.append(entry)
            self._save()
            return record

    def mark_answered(
        self, task_id: str, *, result_text: str = "", answered_by: str = "", answered_via: str = "",
        file_operation_denied: bool = False,
    ) -> Optional[TaskRecord]:
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None:
                return None
            # Stage 10: a task the owner already took over or dropped keeps that outcome. Letting
            # a late turn report "answered" would silently undo the owner's own decision.
            if record.state in TERMINAL_STATES:
                return record
            record.state = STATE_ANSWERED
            record.result_text = str(result_text or "")
            record.file_operation_denied = file_operation_denied
            record.answered_by = str(answered_by or "")
            record.answered_via = str(answered_via or "")
            record.finished_at = _now_iso()
            record.notes.append(TaskNote(at=_now_iso(), kind="answered").to_dict())
            self._save()
            return record

    def mark_failed(self, task_id: str, *, failure_kind: str, error: str) -> Optional[TaskRecord]:
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None:
                return None
            if record.state in TERMINAL_STATES:
                return record
            record.state = STATE_FAILED
            record.failure_kind = str(failure_kind or "")
            record.error = str(error or "")
            record.finished_at = _now_iso()
            record.notes.append(
                TaskNote(at=_now_iso(), kind="failed", detail=str(failure_kind or "")).to_dict()
            )
            self._save()
            return record

    def mark_taken_over(self, task_id: str, *, by: str = "desktop") -> Optional[TaskRecord]:
        """Record that the owner took this thread over on the desktop.

        A task that already has an outcome keeps it: taking over a finished task is not a way to
        rewrite what the home produced. Only a live task (``queued`` / ``running``) can become
        ``taken_over``, which is exactly when "who is doing this" is still an open question.
        """
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None:
                return None
            if record.state in TERMINAL_STATES:
                return record
            record.state = STATE_TAKEN_OVER
            record.handled_by = str(by or "")
            record.handled_at = _now_iso()
            record.finished_at = record.handled_at
            record.notes.append(
                TaskNote(at=record.handled_at, kind=STATE_TAKEN_OVER, detail=str(by or "")).to_dict()
            )
            self._save()
            return record

    def mark_cancelled(self, task_id: str, *, by: str = "desktop", reason: str = "") -> Optional[TaskRecord]:
        """Record that the owner dropped this task. Same rule: a finished task keeps its outcome."""
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None:
                return None
            if record.state in TERMINAL_STATES:
                return record
            record.state = STATE_CANCELLED
            record.handled_by = str(by or "")
            record.handled_at = _now_iso()
            record.finished_at = record.handled_at
            record.error = str(reason or "")
            record.notes.append(
                TaskNote(
                    at=record.handled_at, kind=STATE_CANCELLED, detail=str(reason or by or "")
                ).to_dict()
            )
            self._save()
            return record

    def note(self, task_id: str, kind: str, detail: str = "") -> Optional[TaskRecord]:
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None:
                return None
            record.notes.append(TaskNote(at=_now_iso(), kind=str(kind), detail=str(detail)).to_dict())
            self._save()
            return record

    def record_workspace_judgment(
        self,
        task_id: str,
        meta: Any,
        *,
        session_id: str = "",
    ) -> Optional[TaskRecord]:
        """Persist the sanitized workspace judgment actually active when this task ran.

        Only applies to tasks without an explicit ``judgment_binding`` (such as mobile-dispatched
        tasks that ran under the workspace's active judgment asset). Never stores body text and
        never modifies assistant tasks or bound tasks.
        """
        with self._lock:
            record = self._tasks.get(task_id)
            if record is None:
                return None
            if record.assistant_binding is not None or record.judgment_binding is not None:
                return record
            sanitized = sanitize_workspace_judgment(
                meta, session_id=session_id or record.session_id
            )
            if sanitized is None:
                return record
            existing = record.workspace_judgment
            if existing is not None:
                comparable_old = {k: v for k, v in existing.items() if k != "captured_at"}
                comparable_new = {k: v for k, v in sanitized.items() if k != "captured_at"}
                if comparable_old == comparable_new:
                    return record
            record.workspace_judgment = sanitized
            self._save()
            return record

    # -- queries -----------------------------------------------------------------
    def get(self, task_id: str) -> Optional[TaskRecord]:
        return self._tasks.get(str(task_id or ""))

    def get_by_item_id(self, item_id: str) -> Optional[TaskRecord]:
        return self.get(task_id_from_item_id(item_id))

    def list(self, *, state: Optional[str] = None) -> list[TaskRecord]:
        out = list(self._tasks.values())
        if state is not None:
            out = [t for t in out if t.state == state]
        return sorted(out, key=lambda t: t.created_at)

    def pending(self) -> list[TaskRecord]:
        return [t for t in self.list() if t.state not in TERMINAL_STATES]

    def counts(self) -> dict[str, int]:
        """How many tasks stand in each state (the read surface's per-state tally)."""
        out: dict[str, int] = {}
        for record in self._tasks.values():
            if self.is_assistant(record.task_id) and not self.assistant_visible(record):
                continue
            out[record.state] = out.get(record.state, 0) + 1
        return out

    def views(self, *, newest_first: bool = True) -> list[dict[str, Any]]:
        """Every task, as the read surface sees it. Newest first -- a list of work reads that way."""
        rows = self.list()
        if newest_first:
            rows = list(reversed(rows))
        return [t.view() for t in rows if not self.is_assistant(t.task_id) or self.assistant_visible(t)]

    def snapshot(self) -> dict[str, Any]:
        """The manager's read surface: counts + the newest rows, never the whole history."""
        rows = [t for t in self.list() if not self.is_assistant(t.task_id) or self.assistant_visible(t)]
        return {
            "count": len(rows),
            "by_state": self.counts(),
            "recent": [t.view() for t in rows[-20:]],
        }


def task_result_view(record: TaskRecord, *, _local_assistant=False) -> dict[str, Any]:
    """The projection a phone reads: state words and short text only, never internals.

    Stage 10 adds the two facts a task that ends on the desktop needs to carry -- *who* handled it
    and *where it came from* -- as plain strings. They are additive keys on a response the phone
    already reads leniently, so an older client sees exactly the frame it saw before.
    """
    if record.assistant_binding and not _local_assistant:
        raise TaskRefused("assistant_task_runtime_not_enabled", "助手手机运行尚未启用")
    return {
        "task_id": record.task_id,
        "item_id": task_item_id(record.task_id),
        "state": record.state,
        "text": record.text,
        "result": record.result_text,
        "error": record.error,
        "failure_kind": record.failure_kind,
        **({"file_operation_denied": True} if record.file_operation_denied else {}),
        "answered_by": record.answered_by,
        "answered_via": record.answered_via,
        "handled_by": record.handled_by,
        "handled_at": record.handled_at,
        "source": record.source or (TASK_SOURCE_MOBILE if record.device_id else TASK_SOURCE_DESKTOP),
        "attempts": record.attempts,
        "created_at": record.created_at,
        "started_at": record.started_at,
        "finished_at": record.finished_at,
    }


def task_detail_view(record: TaskRecord, *, _local_assistant=False) -> dict[str, Any]:
    """The desktop task-detail projection: identity/state plus sanitized judgment evidence.

    The binding's private body is never part of this projection — only selection
    coordinates, read metadata and content hashes. Legacy records without observed
    workspace judgment metadata say so instead of borrowing the current workspace
    activation; mobile tasks that ran under an active workspace asset report
    ``mode="workspace_active"`` using the exact execution-time metadata recorded on
    the task record.
    """
    if record.assistant_binding and not _local_assistant:
        raise TaskRefused("assistant_task_runtime_not_enabled", "助手手机运行尚未启用")
    from .task_judgment import binding_detail

    judgment = binding_detail(record.judgment_binding)
    if record.judgment_binding is None and record.workspace_judgment is not None:
        ws = copy.deepcopy(record.workspace_judgment)
        adopted = list(ws.get("adopted") or [])
        ws_asset: dict[str, Any] = {
            "asset_id": ws.get("asset_id"),
            "title": ws.get("title"),
            "version": ws.get("version"),
        }
        if ws.get("digest"):
            ws_asset["digest"] = ws["digest"]
        if ws.get("path"):
            ws_asset["path"] = ws["path"]
        effective_source = record.source or (
            TASK_SOURCE_MOBILE if record.device_id else TASK_SOURCE_DESKTOP
        )
        if effective_source == TASK_SOURCE_MOBILE:
            judgment = {
                "mode": MODE_WORKSPACE_ACTIVE,
                "legacy": False,
                "explicit": False,
                "selection": None,
                "asset": ws_asset,
                "adopted": adopted,
                "workspace_active": ws,
                "read": None,
                "hashes": None,
                "attempts": [],
                "note": "executed with the workspace's active judgment asset at run time",
            }
        else:
            judgment["workspace_active"] = ws
            judgment["adopted"] = adopted

    return {
        **record.view(),
        "judgment": judgment,
    }


__all__ = [
    "CODE_DUPLICATE_TASK",
    "CODE_MALFORMED_TASK",
    "MAX_TASK_NONCE_CHARS",
    "MAX_TASK_TEXT_CHARS",
    "MODE_WORKSPACE_ACTIVE",
    "OUTCOME_TITLES",
    "TASK_SOURCE_DESKTOP",
    "TASK_SOURCE_MOBILE",
    "STATE_ANSWERED",
    "STATE_CANCELLED",
    "STATE_FAILED",
    "STATE_QUEUED",
    "STATE_RUNNING",
    "STATE_TAKEN_OVER",
    "TASK_ID_PATTERN",
    "TASK_ITEM_PREFIX",
    "TASK_SESSION_PREFIX",
    "TERMINAL_STATES",
    "TaskNote",
    "TaskRecord",
    "TaskRefused",
    "DispatchedTaskStore",
    "check_task_payload",
    "new_task_id",
    "sanitize_workspace_judgment",
    "task_detail_view",
    "task_id_from_item_id",
    "task_item_id",
    "task_item_title",
    "task_result_view",
    "task_session_id",
    "validate_workspace_judgment",
]

"""The desktop to cloud outbound path, and the frame boundary that keeps content on this machine.

Until now the relay client was **inbound-only**: ``RelayTransport`` had ``open`` / ``recv`` /
``close`` and the module said so in its own docstring. Phase 2 needs the other direction --
"this item is waiting for you", "this pairing was approved", "this device is revoked" -- pushed
from the desktop (the only state owner) to the cloud. This module owns that direction:

* :class:`OutboundRelay` -- send a frame, record what happened, keep the ones that failed so they
  can be re-delivered, and never send the same ``(kind, item, revision, device)`` twice by itself.
  The status vocabulary is stage 1's (``delivered | failed | unwired | suppressed``) so one word
  means one thing across the product (``coworker/transports/base.py``);
* :class:`MobileTransport` -- the channel adapter the Inbox transport layer calls. It renders the
  item into a **summary projection** and hands it to :class:`OutboundRelay`; it decides nothing;
* :func:`assert_frame_allowed` -- the code half of the "what the cloud may store, what it may
  never store" checklist (design section 3.2). Every outbound frame passes through it before it
  can leave: key-whitelisted per frame kind, with the "never leaves" names (N1-N8) refused
  outright and an over-long string treated as a leak rather than as data;
* :func:`check_inbound_frame` -- the same boundary in the other direction. A cloud → desktop
  frame must be a *frame* before it can be an answer: an object, of an inbound kind (never one of
  our own outbound kinds echoed back), with an id and a resolution where those are required.
  It answers only "is this a frame at all" — whether a device may act is
  ``devices.DeviceRegistry.authorize_frame``, and what an answer means is
  ``InboxStore.resolve``. Three questions, three places, no overlap.

What is deliberately **not** here: the cloud service itself (a separate Phase-2 work item), push
credentials (APNs / FCM -- Owner decision Q19), and any decision about who may answer (that stays
in ``SessionManager`` + ``InboxStore.resolve``).
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from .secrets import write_private_text
from .edge.sealed import check_sealed_frame
from .edge.wire import is_sealed
from .transports import (
    ATTEMPT_STATUSES,
    STATUS_DELIVERED,
    STATUS_FAILED,
    STATUS_SUPPRESSED,
    STATUS_UNWIRED,
    ChannelAdapter,
    DeliveryOutcome,
)

# The relay provider tag for everything mobile (design section 5.2 C2: "add a mobile provider").
PROVIDER = "mobile"


def relay_http_base(ws_url: str) -> str:
    """The control-plane base URL for a relay WebSocket URL.

    ``ws://host:port/relay`` → ``http://host:port``; the ``wss`` spelling maps to ``https``. The
    desktop fetches the relay's signing public key (``GET /signing-key``) from here when it
    establishes the connection, which is how the trust anchor for relay-issued device credentials
    arrives without a credential ever riding a frame.
    """
    try:
        address = urlsplit(str(ws_url or "").strip())
        port = address.port
    except ValueError:
        return ""
    scheme = {"ws": "http", "wss": "https", "http": "http", "https": "https"}.get(address.scheme)
    if (
        not scheme
        or not address.hostname
        or address.username is not None
        or address.password is not None
        or port == 0
        or any(character.isspace() for character in address.netloc)
    ):
        return ""
    return f"{scheme}://{address.netloc}"

# Outbound kinds (desktop -> cloud).
KIND_INBOX_ITEM = "inbox_item"  # 待决定项投递（摘要投影 + id）
KIND_DELIVERY_RESULT = "delivery_result"  # 投递结果
KIND_PAIR_APPROVED = "pair_approved"  # 配对批准
KIND_PAIR_DENIED = "pair_denied"  # 配对拒绝
KIND_DEVICE_REVOKED = "device_revoked"  # 撤销通知（删本地注册表 + 通知云撤销）

# Inbound kinds (cloud -> desktop) this desktop understands. Unknown kinds are ignored, never
# guessed at (design 三方版本漂移: unknown frames have written-down semantics).
KIND_PAIR_REQUEST = "pair_request"
KIND_ANSWER = "answer"

INBOUND_KINDS = frozenset({KIND_PAIR_REQUEST, KIND_ANSWER})

# Every kind this desktop *sends*. A frame carrying one of these is a direction error, not an
# unknown kind — refused by name so the audit says which side of the wire got it wrong.
OUTBOUND_KINDS = frozenset(
    {
        KIND_INBOX_ITEM,
        KIND_DELIVERY_RESULT,
        KIND_PAIR_APPROVED,
        KIND_PAIR_DENIED,
        KIND_DEVICE_REVOKED,
    }
)

# Inbound refusal codes. Deliberately specific: "the frame was refused" is not a usable audit
# answer, and the desktop's refusal is the only thing the cloud and the phone ever see. The
# device authority has its own codes in ``devices.py`` (``missing_device`` / ``invalid_token`` /
# ``device_revoked``); these are the *frame* refusals that happen after the device is admitted.
CODE_MALFORMED_FRAME = "malformed_frame"
CODE_FRAME_NOT_ALLOWED = "frame_not_allowed"
CODE_UNKNOWN_KIND = "unknown_kind"
CODE_MISSING_ITEM = "missing_item"
CODE_MISSING_RESOLUTION = "missing_resolution"
CODE_INVALID_RESOLUTION = "invalid_resolution"
CODE_INVALID_REVISION = "invalid_revision"
CODE_STALE_REVISION = "stale_revision"
CODE_CONTENT_NOT_ALLOWED = "content_not_allowed"
# R2 (2026-09-19): the pre-authority pairing channel has its own two refusals. A pairing hint
# without a challenge to point at is `missing_pairing`; a hint arriving faster than a human could
# possibly be asked is `rate_limited`. Neither is a device-authority verdict.
CODE_MISSING_PAIRING = "missing_pairing"
CODE_RATE_LIMITED = "rate_limited"

# -- the data boundary -----------------------------------------------------------------
#
# Design section 1.3 最小出境集, field for field. Anything not listed here cannot be sent.
SUMMARY_FIELDS = frozenset(
    {
        "item_id",
        "revision",
        "kind",
        "state",
        "inbox",
        "created_at",
        "title_short",
        "session_id",
        "session_title_short",
        "options_label",
        "allow_text",
        "multi",
        "collapse_key",
    }
)
RESULT_FIELDS = frozenset({"item_id", "revision", "status", "reason"})
DEVICE_FIELDS = frozenset(
    {"device_id", "display_name", "platform", "state", "created_at", "last_seen_at"}
)
PAIRING_FIELDS = frozenset({"pairing_id", "state", "device_name", "platform", "reason"})

ALLOWED_TOP: dict[str, frozenset[str]] = {
    KIND_INBOX_ITEM: frozenset({"provider", "kind", "device_id", "item"}),
    KIND_DELIVERY_RESULT: frozenset({"provider", "kind", "device_id", "result"}),
    KIND_PAIR_APPROVED: frozenset({"provider", "kind", "pairing", "device"}),
    KIND_PAIR_DENIED: frozenset({"provider", "kind", "pairing"}),
    KIND_DEVICE_REVOKED: frozenset({"provider", "kind", "pairing", "device"}),
}
NESTED_ALLOWED: dict[str, frozenset[str]] = {
    "item": SUMMARY_FIELDS,
    "result": RESULT_FIELDS,
    "device": DEVICE_FIELDS,
    "pairing": PAIRING_FIELDS,
}

# N1-N8 as names: none of these may appear at any depth of an outbound frame, whatever the kind.
FORBIDDEN_KEYS = frozenset(
    {
        "body",
        "arguments",
        "args",
        "args_preview",
        "data",
        "questions",
        "question",
        "options",  # the rich option objects; only `options_label` (labels) may leave
        "content",
        "text",
        "message",
        "messages",
        "history",
        "conversation",
        "transcript",
        "preview",
        "prompt",
        "output",
        "outputs",
        "artifact",
        "artifacts",
        "bytes",
        "blob",
        "file",
        "files",
        "path",
        "paths",
        "argv",
        "env",
        "environment",
        "workspace",
        "cwd",
        "result_preview",
        "tool_call_id",
        "token",
        "secret",
        "credential",
        "private_key",
    }
)

# A single string longer than this in an outbound frame is a leak, not a field: every allowed
# field is an id, a short label, a status word or a timestamp. 200 chars is far above any of them.
MAX_FRAME_STRING = 200
TITLE_LIMIT = 80


class FrameBoundaryViolation(RuntimeError):
    """An outbound frame carried a field the data boundary (design 1.3 / 3.2) does not allow."""


def short_text(value: Any, *, limit: int = TITLE_LIMIT) -> str:
    """Collapse whitespace and truncate -- the projection rule for every readable field."""
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _option_label(option: Any) -> str:
    if isinstance(option, dict):
        return str(option.get("label") or "")
    return str(option or "")


def item_summary(item: Any, *, session_title: str = "") -> dict[str, Any]:
    """The summary projection of one Inbox item -- the only item shape that may leave.

    Note what is absent: ``body`` (reason + args preview), ``data.arguments`` (the *full* tool
    arguments), ``questions`` (plan text), the delivery/wait records, and every file path. The
    phone gets an id, a shape, a short title and the labels of the choices -- enough to decide
    *that* something needs attention, and to send a discrete answer back.
    """
    return {
        "item_id": str(getattr(item, "id", "") or ""),
        "revision": int(getattr(item, "revision", 1) or 1),
        "kind": str(getattr(item, "kind", "") or ""),
        "state": str(getattr(item, "state", "") or ""),
        "inbox": str(getattr(item, "inbox", "") or ""),
        "created_at": str(getattr(item, "created_at", "") or ""),
        "title_short": short_text(getattr(item, "title", "")),
        "session_id": str(getattr(item, "session_id", "") or ""),
        "session_title_short": short_text(session_title),
        "options_label": [
            short_text(_option_label(o)) for o in list(getattr(item, "options", None) or [])[:8]
        ],
        "allow_text": bool(getattr(item, "allow_text", True)),
        "multi": bool(getattr(item, "multi", False)),
        "collapse_key": collapse_key_for(str(getattr(item, "id", "") or "")),
    }


def collapse_key_for(item_id: str) -> str:
    """The platform-layer collapse key (design 3.4): one pending notification per item."""
    return f"item:{item_id}"


def item_dedup_key(item: Any, device_id: str) -> str:
    """One delivery identity per item *revision* per device (design 3.4 云侧去重键)."""
    revision = int(getattr(item, "revision", 1) or 1)
    return f"{KIND_INBOX_ITEM}|{getattr(item, 'id', '')}|{revision}|{device_id}"


def inbox_item_frame(item: Any, *, device_id: str, session_title: str = "") -> dict[str, Any]:
    """待决定项投递 frame: summary projection + the device it is addressed to."""
    frame = {
        "provider": PROVIDER,
        "kind": KIND_INBOX_ITEM,
        "device_id": str(device_id or ""),
        "item": item_summary(item, session_title=session_title),
    }
    assert_frame_allowed(frame)
    return frame


def delivery_result_frame(
    *, device_id: str, item_id: str, revision: int, status: str, reason: str = ""
) -> dict[str, Any]:
    """投递结果 frame: what happened to one attempt -- ids and a status, no content."""
    frame = {
        "provider": PROVIDER,
        "kind": KIND_DELIVERY_RESULT,
        "device_id": str(device_id or ""),
        "result": {
            "item_id": str(item_id or ""),
            "revision": int(revision or 1),
            "status": str(status or ""),
            "reason": short_text(reason),
        },
    }
    assert_frame_allowed(frame)
    return frame


def pair_approved_frame(device: dict[str, Any], *, pairing_id: str = "") -> dict[str, Any]:
    """配对批准 frame: the device identity the cloud may now issue for (never the tokens)."""
    device_view = {
        "device_id": str(device.get("device_id") or ""),
        "display_name": short_text(device.get("display_name")),
        "platform": str(device.get("platform") or ""),
        "state": str(device.get("state") or ""),
        "created_at": str(device.get("created_at") or ""),
    }
    frame = {
        "provider": PROVIDER,
        "kind": KIND_PAIR_APPROVED,
        "pairing": {
            "pairing_id": str(pairing_id or ""),
            "state": "approved",
            "device_name": device_view["display_name"],
            "platform": device_view["platform"],
        },
        "device": device_view,
    }
    assert_frame_allowed(frame)
    return frame


def pair_denied_frame(pairing_id: str, *, reason: str = "") -> dict[str, Any]:
    """配对拒绝 frame: the challenge dies; the same challenge can never be reused."""
    frame = {
        "provider": PROVIDER,
        "kind": KIND_PAIR_DENIED,
        "pairing": {
            "pairing_id": str(pairing_id or ""),
            "state": "denied",
            "reason": short_text(reason),
        },
    }
    assert_frame_allowed(frame)
    return frame


def device_revoked_frame(device_id: str, *, reason: str = "") -> dict[str, Any]:
    """The revoke notice the cloud must act on (drop push credentials + that device's queue)."""
    frame: dict[str, Any] = {
        "provider": PROVIDER,
        "kind": KIND_DEVICE_REVOKED,
        "device": {
            "device_id": str(device_id or ""),
            "state": "revoked",
        },
    }
    if reason:
        # An operator-facing sentence with no session content; it rides the pairing slot, which
        # is whitelisted for exactly this kind (id + state + short reason).
        frame["pairing"] = {
            "pairing_id": "",
            "state": "revoked",
            "reason": short_text(reason),
        }
    assert_frame_allowed(frame)
    return frame


# -- dispatched tasks (阶段 9) -----------------------------------------------------------
#
# A phone dispatches a task as an **answer** whose item id is in the task namespace
# (``coworker.tasks.TASK_ITEM_PREFIX``) and whose ``resolution`` carries a JSON sentence. That is
# not a convenience: the relay's two content-bearing kinds are frozen at ``inbox_item`` /
# ``answer`` (phase 7/8 contract), and a dispatched sentence must travel the *same* authenticated
# path an answer does -- one device gate, one frame boundary, one state machine. So the task
# rides an answer rather than inventing a kind the relay would have to learn to carry.
#
# The encoding is spelled once, here, and the phone mirrors it (``src/task/dispatch.ts``). It is
# version-tagged so a future shape can refuse an old peer by name instead of guessing.
TASK_PAYLOAD_VERSION = 1


def encode_task_payload(*, task_id: str, text: str, nonce: str = "") -> str:
    """The ``resolution`` string that carries one dispatched task."""
    payload: dict[str, Any] = {"v": TASK_PAYLOAD_VERSION, "task_id": str(task_id), "text": str(text)}
    if nonce:
        payload["nonce"] = str(nonce)
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def decode_task_payload(resolution: str) -> Optional[dict[str, Any]]:
    """The payload a task-shaped resolution carries, or ``None`` when it is not one.

    Never raises: a resolution that is not JSON, or is JSON but not an object, is simply not a
    task payload -- the caller then treats it as an ordinary answer, which is what it is.
    """
    text = str(resolution or "")
    if not text.lstrip().startswith("{"):
        return None
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _walk_keys(value: Any) -> list[str]:
    keys: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            keys.append(str(key))
            keys.extend(_walk_keys(item))
    elif isinstance(value, list):
        for item in value:
            keys.extend(_walk_keys(item))
    return keys


def _walk_strings(value: Any) -> list[str]:
    out: list[str] = []
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for key, item in value.items():
            out.append(str(key))
            out.extend(_walk_strings(item))
    elif isinstance(value, list):
        for item in value:
            out.extend(_walk_strings(item))
    return out


def assert_frame_allowed(frame: dict[str, Any]) -> None:
    """Refuse an outbound frame that is not on the whitelist (design 3.2 可验收方式 第 2 条).

    Four independent refusals, all mechanical: an unknown frame kind, a key outside that kind's
    whitelist, a forbidden name at any depth (N1-N8), or a string long enough that it can only be
    content smuggled into an id field.

    **Phase 8 (sealed edge).** A frame that declares the sealed envelope is not a plaintext frame
    with extra fields -- it is the other shape, and it is judged by the other shape's reader
    (:func:`coworker.edge.check_sealed_frame`): every key field must be the right length, the
    routing block must be the declared set, and the ciphertext must be inside its size ceiling.
    The plaintext path below is byte-for-byte unchanged: with no ``enc`` field, nothing here
    behaves any differently than it did before phase 8.
    """
    if is_sealed(frame):
        ok, code, reason = check_sealed_frame(frame, require_identity=True)
        if not ok:
            raise FrameBoundaryViolation(f"{code}: {reason}")
        return
    kind = str((frame or {}).get("kind") or "")
    allowed_top = ALLOWED_TOP.get(kind)
    if allowed_top is None:
        raise FrameBoundaryViolation(f"未知的出站帧类型：{kind or '(空)'}")
    for key in frame:
        if key not in allowed_top:
            raise FrameBoundaryViolation(
                f"{kind} 帧出现白名单外字段：{key}（允许：{sorted(allowed_top)}）"
            )
    for slot, allowed in NESTED_ALLOWED.items():
        nested = frame.get(slot)
        if nested is None:
            continue
        if not isinstance(nested, dict):
            raise FrameBoundaryViolation(f"{kind} 帧的 {slot} 必须是对象")
        for key in nested:
            if key not in allowed:
                raise FrameBoundaryViolation(
                    f"{kind}.{slot} 出现白名单外字段：{key}（允许：{sorted(allowed)}）"
                )
    for key in _walk_keys(frame):
        if key.lower() in FORBIDDEN_KEYS:
            raise FrameBoundaryViolation(
                f"出站帧出现禁止字段 {key}：会话正文/工具参数/路径/凭据一律不出境"
            )
    for text in _walk_strings(frame):
        if len(text) > MAX_FRAME_STRING:
            raise FrameBoundaryViolation(
                f"出站帧出现 {len(text)} 字符的长字符串：疑似正文混入（上限 {MAX_FRAME_STRING}）"
            )


def frame_text(frame: Any, key: str) -> Optional[str]:
    """The value of ``key`` when it really is a string, else ``None``.

    Never ``str(...)``-coerces: a JSON object where an id belongs is a malformed frame, not an
    id with punctuation in it. Coercion here is how a structured payload would quietly become an
    answer.
    """
    if not isinstance(frame, dict):
        return None
    value = frame.get(key)
    return value if isinstance(value, str) else None


def check_inbound_frame(frame: Any) -> "tuple[bool, str, str]":
    """Is this cloud → desktop frame a well-formed frame *of an admitted direction*?

    ``(ok, code, reason)`` — a refusal is a fact the caller records, never an exception the
    socket loop has to survive. Seven mechanical rules, all frame-local:

    1. the frame must be an object;
    2. it must carry no content-bearing field name at any depth — the N1–N8 names
       (``body`` / ``arguments`` / ``path`` / ``token`` / ``content`` …) are refused in this
       direction too, so "the cloud never carries content" is a wire fact and not a convention
       (:data:`CODE_CONTENT_NOT_ALLOWED`);
    3. it must carry a ``kind``;
    4. that kind must be an **inbound** kind — one of our own outbound kinds arriving back is a
       direction error (:data:`CODE_FRAME_NOT_ALLOWED`), anything else is unknown
       (:data:`CODE_UNKNOWN_KIND`);
    5. an answer must carry a non-empty string ``item_id``;
    6. an answer must carry a non-empty **string** ``resolution`` — an answer with no answer is
       refused rather than allowed to resolve the item with an empty string, and a structured
       value is refused rather than stringified;
    7. when an answer claims a ``revision``, that claim must be a positive integer. Comparing the
       claim against the item's *current* revision needs the item, so it happens in
       ``SessionManager`` (:data:`CODE_STALE_REVISION`).

    What this deliberately does not do: decide whether the device may act (that is
    ``DeviceRegistry.authorize_frame``, which re-reads the registry on every frame) or what an
    answer means (that is ``InboxStore.resolve``, the one first-responder-wins state machine).
    """
    if not isinstance(frame, dict):
        return False, CODE_MALFORMED_FRAME, "帧不是对象（JSON object）"
    leaked = sorted({key for key in _walk_keys(frame) if key.lower() in FORBIDDEN_KEYS})
    if leaked:
        return (
            False,
            CODE_CONTENT_NOT_ALLOWED,
            f"入站帧出现禁止字段 {leaked}：会话正文/工具参数/路径/凭据不随帧传输",
        )
    kind = frame_text(frame, "kind")
    if not kind:
        return False, CODE_UNKNOWN_KIND, "帧未带 kind"
    if kind not in INBOUND_KINDS:
        if kind in OUTBOUND_KINDS:
            return (
                False,
                CODE_FRAME_NOT_ALLOWED,
                f"{kind} 是本机发往云端的出站帧类型，不得作为入站帧（方向错误）",
            )
        return False, CODE_UNKNOWN_KIND, f"未知的移动帧类型：{kind}"
    if kind != KIND_ANSWER:
        return True, "", ""

    item_id = frame_text(frame, "item_id")
    if not item_id:
        return False, CODE_MISSING_ITEM, "回答帧未带 item_id"
    if "resolution" not in frame:
        return False, CODE_MISSING_RESOLUTION, "回答帧未带 resolution（空的回答不是回答）"
    resolution = frame_text(frame, "resolution")
    if resolution is None:
        return False, CODE_INVALID_RESOLUTION, "resolution 必须是字符串"
    if not resolution.strip():
        return False, CODE_MISSING_RESOLUTION, "回答帧的 resolution 为空"
    claimed = frame.get("revision")
    if claimed is not None:
        if isinstance(claimed, bool) or not isinstance(claimed, int) or claimed < 1:
            return False, CODE_INVALID_REVISION, "revision 必须是正整数"
    return True, "", ""


# -- the pairing pre-channel (R2) --------------------------------------------------------
#
# The device-authority gate cannot admit a first ``pair_request``: the phone is not paired yet, so
# it has no ``device_id`` and no ``device_token``, and any frame that reaches
# ``DeviceRegistry.authorize_frame`` without them is refused by name (``missing_device``). That is
# correct -- but it left the very first step of pairing unreachable.
#
# R2's answer is a **separate, narrower** channel in front of the authority, and these two
# functions are it. It is deliberately not a general door:
#
# * it only ever looks at ``pair_request``; every other kind goes down the ordinary gate;
# * it refuses a hint that carries ``device_id`` / ``device_token`` at all, so a hint can never
#   borrow the device-authority vocabulary;
# * it grants nothing -- no device is registered, no credential exists, nothing is resolved; the
#   outcome is a recorded request the owner still has to decide;
# * every outcome, accepted or refused, is audited by the caller, and the arrival rate is capped.

#: A hint the desktop will act on is one the relay could have produced: an object of the declared
#: inbound kind carrying the challenge it refers to. The bounds are "a human is being asked", not
#: "a machine is talking".
PAIRING_HINT_FIELDS = frozenset(
    {
        # The relay tags every desktop-bound frame with its provider (the desktop's relay socket
        # is shared by provider). One list, checked on both sides -- see
        # ``tests/fixtures/mobile_relay_contract.json``.
        "provider",
        "kind",
        "pairing_id",
        "device_name",
        "platform",
        "public_key",
        "account_id",
    }
)
#: The two device-authority fields a hint must never carry (it has no device yet).
PAIRING_HINT_FORBIDDEN_FIELDS = frozenset({"device_id", "device_token"})


def check_pairing_hint(frame: Any) -> "tuple[bool, str, str]":
    """Is this a pairing *hint* -- and only a hint? ``(ok, code, reason)``, never raising.

    Four mechanical rules, all frame-local: it is an object; it is a ``pair_request``; it carries a
    non-empty string ``pairing_id`` (a hint that names no challenge cannot be acted on); and it
    carries no device-authority field. The content boundary (N1-N8 names, over-long strings) is
    applied by :func:`check_inbound_frame`, which the caller runs as well.
    """
    if not isinstance(frame, dict):
        return False, CODE_MALFORMED_FRAME, "帧不是对象（JSON object）"
    kind = frame_text(frame, "kind")
    if kind != KIND_PAIR_REQUEST:
        return False, CODE_FRAME_NOT_ALLOWED, f"配对前置通道只接受 {KIND_PAIR_REQUEST}，收到 {kind or '(空)'}"
    carried = sorted(key for key in frame if key in PAIRING_HINT_FORBIDDEN_FIELDS)
    if carried:
        return (
            False,
            CODE_FRAME_NOT_ALLOWED,
            f"配对提示帧不得携带设备权威字段 {carried}：前置通道不是绕过设备权的通用入口",
        )
    outside = sorted(key for key in frame if key not in PAIRING_HINT_FIELDS)
    if outside:
        return (
            False,
            CODE_FRAME_NOT_ALLOWED,
            f"配对提示帧出现白名单外字段 {outside}（允许：{sorted(PAIRING_HINT_FIELDS)}）",
        )
    pairing_id = frame_text(frame, "pairing_id")
    if not pairing_id or not pairing_id.strip():
        return False, CODE_MISSING_PAIRING, "配对提示帧未带 pairing_id"
    return True, "", ""


class PairingHintLimiter:
    """A sliding-window cap on the pre-authority channel: a hint is a prompt to a human.

    Two independent caps, because they stop two different things: ``per_pairing`` stops one
    challenge from being used as a notification amplifier, and ``global`` stops a hostile or
    broken relay from filling the owner's screen with *different* challenges. Both are per
    process and in memory -- a cap that survived a restart would be a slower cap, not a safer one.
    """

    def __init__(
        self,
        *,
        per_pairing: int = 3,
        global_limit: int = 12,
        window: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.per_pairing = max(1, int(per_pairing))
        self.global_limit = max(1, int(global_limit))
        self.window = float(window)
        self._clock = clock
        self._hits: dict[str, list[float]] = {}
        self._all: list[float] = []

    def _prune(self, now: float) -> None:
        cutoff = now - self.window
        self._all = [at for at in self._all if at > cutoff]
        for key in list(self._hits):
            kept = [at for at in self._hits[key] if at > cutoff]
            if kept:
                self._hits[key] = kept
            else:
                self._hits.pop(key, None)

    def allow(self, pairing_id: str) -> "tuple[bool, str]":
        """Record one arrival. ``(False, code)`` means "refused, and why" -- never an exception."""
        now = self._clock()
        self._prune(now)
        key = str(pairing_id or "")
        if len(self._all) >= self.global_limit:
            return False, CODE_RATE_LIMITED
        if len(self._hits.get(key, [])) >= self.per_pairing:
            return False, CODE_RATE_LIMITED
        self._all.append(now)
        self._hits.setdefault(key, []).append(now)
        return True, ""

    def snapshot(self) -> dict[str, Any]:
        """Read surface for the device panel / evidence: counts, never identifiers of content."""
        return {
            "per_pairing": self.per_pairing,
            "global_limit": self.global_limit,
            "window_seconds": self.window,
            "in_window": len(self._all),
        }


# -- the outbound queue -----------------------------------------------------------------


@dataclass
class OutboundRecord:
    """One outbound attempt -- the same shape/word set as a stage-1 delivery record."""

    kind: str
    dedup_key: str
    status: str
    reason: str = ""
    at: str = field(default_factory=_now)
    attempt: int = 1
    device_id: str = ""
    item_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "dedup_key": self.dedup_key,
            "status": self.status,
            "reason": self.reason,
            "at": self.at,
            "attempt": self.attempt,
            "device_id": self.device_id,
            "item_id": self.item_id,
        }


class OutboundRelay:
    """Send frames to the cloud relay; record every attempt; keep failures for re-delivery.

    The relay socket itself is owned by ``RelayHub`` (one socket shared by every provider). This
    class never opens a connection -- it asks the hub to write, and treats "no hub" / "not
    connected" as recorded, explainable facts instead of pretending the frame got out.
    """

    def __init__(
        self,
        path: Optional[str | Path] = None,
        *,
        hub_provider: Optional[Callable[[], Any]] = None,
        provider: str = PROVIDER,
        max_records: int = 200,
    ) -> None:
        self.path = Path(path).expanduser() if path else None
        self._hub_provider = hub_provider
        self._provider = str(provider or PROVIDER)
        self._max_records = max(10, int(max_records))
        self._records: list[dict[str, Any]] = []
        self._pending: dict[str, dict[str, Any]] = {}
        self.last_error = ""
        self._private_inflight = {}
        self.resolve_private = lambda key, device: None
        self.visible_private = lambda scope: False
        self.authorize_private = None
        self._private_write_failed = False
        self._load()

    # -- persistence -------------------------------------------------------------
    def _load(self) -> None:
        if not (self.path and self.path.is_file()):
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        self._records = [r for r in data.get("records", []) if isinstance(r, dict)]
        self._pending = {
            str(k): v for k, v in (data.get("pending") or {}).items() if isinstance(v, dict)
        }

    def _save(self) -> None:
        if not self.path:
            return
        payload = {"records": self._records, "pending": self._pending}
        try:
            write_private_text(self.path, json.dumps(payload, indent=2, ensure_ascii=False))
        except Exception:
            if any(row.get("private_scope") for row in self._records + list(self._pending.values())):
                self._private_write_failed = True
            raise

    # -- sending -----------------------------------------------------------------
    async def send(
        self, frame: dict[str, Any], *, dedup_key: str = "", force: bool = False, private_scope=None
    ) -> OutboundRecord:
        """Send one frame. Never raises: a failure is a recorded, retryable fact."""
        assert_frame_allowed(frame)
        kind = str(frame.get("kind") or "")
        key = str(dedup_key or f"{kind}|{frame.get('device_id', '')}")
        device_id = str(frame.get("device_id") or "")
        item_id = str((frame.get("item") or {}).get("item_id") or "")

        expected_scope = self.resolve_private(key, device_id)
        if private_scope is not None or expected_scope is not None:
            try:
                if expected_scope != private_scope:
                    raise ValueError("private binding missing or changed")
                if self._private_write_failed or self.authorize_private is None:
                    raise ValueError("private authorization unavailable")
                self.authorize_private(private_scope)
            except Exception:
                self._pending.pop(key, None)
                record = OutboundRecord(kind=kind, dedup_key=key, status=STATUS_SUPPRESSED,
                                        reason="assistant_task_delivery_refused", device_id=device_id, item_id=item_id)
                self._append(record, private_scope or expected_scope)
                return record

        if not force:
            prior = self._prior_attempt(key)
            if prior is not None:
                record = OutboundRecord(
                    kind=kind,
                    dedup_key=key,
                    status=STATUS_SUPPRESSED,
                    reason=(
                        f"同一投递身份已尝试过（{prior.get('status')} @ {prior.get('at')}）；"
                        "不重复发送（要重投需显式 retry）"
                    ),
                    attempt=int(prior.get("attempt", 1) or 1),
                    device_id=device_id,
                    item_id=item_id,
                )
                self._append(record, private_scope)
                return record

        attempt = self._attempts(key) + 1
        if private_scope is None:
            status, reason = await self._attempt_send(frame)
        else:
            # Persist the protected route BEFORE touching the network. A failed
            # local write is not permission to send an unrecorded private frame.
            self._pending[key] = {"frame": frame, "private_scope": private_scope,
                                  "dedup_key": key, "attempts": attempt,
                                  "last_status": STATUS_FAILED, "last_reason": "send pending"}
            self._save()
            import asyncio
            async def guarded_send():
                self.authorize_private(private_scope)
                return await self._attempt_send(frame)
            sending = asyncio.create_task(guarded_send())
            self._private_inflight[sending] = private_scope
            try:
                status, reason = await sending
            except asyncio.CancelledError:
                status, reason = STATUS_SUPPRESSED, "assistant_task_delivery_refused"
            except Exception:
                status, reason = STATUS_SUPPRESSED, "assistant_task_delivery_refused"
            finally:
                self._private_inflight.pop(sending, None)
        record = OutboundRecord(
            kind=kind,
            dedup_key=key,
            status=status,
            reason=reason,
            attempt=attempt,
            device_id=device_id,
            item_id=item_id,
        )
        if status in {STATUS_DELIVERED, STATUS_SUPPRESSED}:
            self._pending.pop(key, None)
        else:
            self._pending[key] = {
                "frame": frame,
                **({"private_scope": private_scope} if private_scope is not None else {}),
                "dedup_key": key,
                "attempts": attempt,
                "last_status": status,
                "last_reason": reason,
                "at": record.at,
            }
        self._append(record, private_scope)
        return record

    async def retry(self, *, dedup_key: str = "") -> list[OutboundRecord]:
        """Explicitly re-send queued failures (the deliberate way back past the dedup lock)."""
        keys = [dedup_key] if dedup_key else list(self._pending)
        out: list[OutboundRecord] = []
        for key in keys:
            entry = self._pending.get(key)
            if entry is None:
                continue
            frame = entry.get("frame") if isinstance(entry.get("frame"), dict) else None
            if frame is None:
                self._pending.pop(key, None)
                self._save()
                continue
            out.append(await self.send(frame, dedup_key=key, force=True, private_scope=entry.get("private_scope")))
        if not out:
            self._save()
        return out

    def has_private_pending(self, task_id):
        if any(scope.get("task_id") == task_id for scope in self._private_inflight.values()):
            return True
        for key, entry in self._pending.items():
            frame = entry.get("frame") or {}
            scope = entry.get("private_scope") or self.resolve_private(key, frame.get("device_id", ""))
            if scope and scope.get("task_id") == task_id:
                return True
        return False

    def retire_private(self, task_id):
        for job, scope in tuple(self._private_inflight.items()):
            if scope.get("task_id") == task_id:
                job.get_loop().call_soon_threadsafe(job.cancel)
        keys = [key for key, item in self._pending.items()
                if (item.get("private_scope") or {}).get("task_id") == task_id]
        for key in keys:
            self._pending.pop(key, None)
        if keys:
            try:
                self._save()
            except Exception:
                self._private_write_failed = True
                raise

    async def _attempt_send(self, frame: dict[str, Any]) -> tuple[str, str]:
        hub = self._hub_provider() if self._hub_provider is not None else None
        if hub is None:
            self.last_error = "云中继未配置（cloud_relay_ws_url 为空）"
            return STATUS_UNWIRED, self.last_error
        send = getattr(hub, "send", None)
        if not callable(send):
            self.last_error = "中继 hub 不支持出站发送"
            return STATUS_UNWIRED, self.last_error
        try:
            ok = await send(frame)
        except Exception as exc:  # noqa: BLE001 -- a transport crash is a record
            self.last_error = f"出站发送异常：{exc}"
            return STATUS_FAILED, self.last_error
        if not ok:
            state = "unknown"
            try:
                state = str(hub.state())
            except Exception:  # noqa: BLE001
                pass
            self.last_error = f"中继 socket 当前为 {state}；帧已入队待重投"
            return STATUS_FAILED, self.last_error
        self.last_error = ""
        return STATUS_DELIVERED, ""

    # -- reads -------------------------------------------------------------------
    def _prior_attempt(self, dedup_key: str) -> Optional[dict[str, Any]]:
        for record in reversed(self._records):
            if (
                str(record.get("dedup_key", "")) == dedup_key
                and str(record.get("status", "")) in ATTEMPT_STATUSES
            ):
                return record
        return None

    def _attempts(self, dedup_key: str) -> int:
        """How many real attempts this identity has had — suppressed re-calls do not count."""
        return sum(
            1
            for r in self._records
            if str(r.get("dedup_key", "")) == dedup_key
            and str(r.get("status", "")) in ATTEMPT_STATUSES
        )

    def _append(self, record: OutboundRecord, private_scope=None) -> None:
        self._records.append({**record.to_dict(), **({"private_scope": private_scope} if private_scope else {})})
        if len(self._records) > self._max_records:
            self._records = self._records[-self._max_records :]
        self._save()

    def records(self, *, limit: int = 50) -> list[dict[str, Any]]:
        return [self._public_record(row) for row in self._records[-max(1, int(limit)) :] if self._public_visible(row)]

    def _public_visible(self, row):
        scope = row.get("private_scope")
        return scope is None or self.visible_private(scope)

    @staticmethod
    def _public_record(row):
        return {k: v for k, v in row.items() if k != "private_scope"}

    def queued(self) -> list[dict[str, Any]]:
        """Frames that were not delivered and can be re-sent (frames are already whitelisted)."""
        return [self._public_record(entry) for entry in self._pending.values() if self._public_visible(entry)]

    def status(self) -> dict[str, Any]:
        hub = self._hub_provider() if self._hub_provider is not None else None
        state = "offline"
        if hub is not None:
            try:
                state = str(hub.state())
            except Exception:  # noqa: BLE001
                state = "unknown"
        return {
            "configured": hub is not None,
            "relay_state": state,
            "queued": len(self.queued()),
            "last_error": self.last_error,
            "records": sum(self._public_visible(row) for row in self._records),
        }


# -- the channel adapter -----------------------------------------------------------------


class MobileTransport(ChannelAdapter):
    """The Inbox transport that reaches the phone: render the summary, send, report.

    Like every adapter it only renders, sends and reports (``transports/base.py``): which devices
    exist, whether a device may answer, and what an answer means are all decided elsewhere.
    """

    channel = "mobile"

    def __init__(
        self,
        relay_provider: Optional[Callable[[], Optional[OutboundRelay]]] = None,
        *,
        session_title: Optional[Callable[[str], str]] = None,
        edge_sealer: Optional[Callable[[dict[str, Any], str], Optional[dict[str, Any]]]] = None,
        delivery_scope=None,
    ) -> None:
        # Providers, not the objects: the relay hub is rebuilt with the gateway, and the session
        # store belongs to the manager -- resolving lazily keeps this a transport, not a client.
        self._relay_provider = relay_provider
        self._session_title = session_title
        # Phase 8: sealing is a *transport* concern (which envelope this frame travels in), so the
        # adapter asks for it rather than knowing how it is done. ``None`` means "plain mode, or a
        # caller that never wired the edge" -- both leave the frame exactly as it was.
        self._delivery_scope = delivery_scope
        self._edge_sealer = edge_sealer
        self.finalize()

    def _relay(self) -> Optional[OutboundRelay]:
        if self._relay_provider is None:
            return None
        return self._relay_provider()

    def _session_title_for(self, session_id: str) -> str:
        if self._session_title is None:
            return ""
        try:
            return str(self._session_title(session_id) or "")
        except Exception:  # noqa: BLE001 -- a title is decoration, never a delivery failure
            return ""

    async def deliver(self, item: Any, target: str, *, buttons=()) -> DeliveryOutcome:
        relay = self._relay()
        if relay is None:
            return DeliveryOutcome.unwired("移动中继未接线（云中继未配置）")
        frame = inbox_item_frame(
            item,
            device_id=target,
            session_title=self._session_title_for(str(getattr(item, "session_id", "") or "")),
        )
        if self._edge_sealer is not None:
            sealed = self._edge_sealer(frame, str(target or ""))
            if sealed is None:
                return DeliveryOutcome.unwired(
                    "sealed 模式：该设备尚未公布边缘密钥，这一帧不按明文投递"
                )
            frame = sealed
        scope = self._delivery_scope(item, target) if self._delivery_scope else None
        record = await relay.send(frame, dedup_key=item_dedup_key(item, target), private_scope=scope)
        return DeliveryOutcome(record.status, record.reason, str(record.dedup_key or ""))

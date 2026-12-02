"""Bounded request structure evidence, never request content or HTTP proof.

The engine captures its actual assembled view after the budget gate. The router
binds its existing logical meter ID only during provider work; the compat adapter
observes each application-level SDK create attempt. No observer enters settings.
"""

from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import math
import re
from typing import Any, Callable, Optional


MESSAGE_LIMIT = 120
WATCH_LIMIT = 20
CHUNK_SIZE = 10  # AuditStore preserves only ten list entries.
_ROLES = frozenset({"system", "developer", "user", "assistant", "tool", "function"})
_STATUSES = frozenset({"ok", "error", "denied", "refused", "interrupted", "pending"})


def _fingerprint(value: Any) -> tuple[Optional[str], str]:
    # Never stringify arbitrary objects or persist their exception text.
    try:
        if isinstance(value, str):
            encoded, kind = value.encode("utf-8"), "text"
        else:
            encoded = json.dumps(value, sort_keys=True, ensure_ascii=False,
                                 separators=(",", ":"), allow_nan=False).encode("utf-8")
            kind = "json"
        return hashlib.sha256(encoded).hexdigest(), kind
    except (TypeError, ValueError, UnicodeError, RecursionError):
        return None, "invalid"


def _identity(value: Any) -> dict[str, Any]:
    digest, _ = _fingerprint(value)
    valid = isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) is not None
    return {"tool_call_id": value if valid else None, "identity_sha256": digest,
            "identity_valid": valid}


def _pairs(messages):
    """Pair only one assistant batch; duplicate proposals/receipts stay ambiguous.

    No tool names, targets or argument interpretation is involved.
    """
    batch, pending = [], {}
    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role in ("assistant", "user"):
            yield from batch
            batch, pending = [], {}
        if role == "assistant":
            calls = message.get("tool_calls")
            for call in calls if isinstance(calls, list) else []:
                call_id = call.get("id") if isinstance(call, dict) else None
                if not isinstance(call_id, str):
                    continue
                pair = {"identity": _identity(call_id), "batch_index": index,
                        "receipt": None, "ambiguous": False}
                if call_id in pending:
                    pending[call_id]["ambiguous"] = pair["ambiguous"] = True
                batch.append(pair)
                pending[call_id] = pair
        elif role == "tool":
            call_id = message.get("tool_call_id")
            pair = pending.get(call_id) if isinstance(call_id, str) else None
            if pair is not None:
                if pair["receipt"] is not None:
                    pair["ambiguous"] = True
                pair["receipt"] = message
    yield from batch


def _watches(canonical):
    recent = deque(maxlen=WATCH_LIMIT)
    identities = {}
    count = 0
    for pair in _pairs(canonical):
        key = pair["identity"]["identity_sha256"]
        identities[key] = identities.get(key, 0) + 1
        receipt = pair["receipt"]
        if receipt is None:
            continue
        count += 1
        payload, kind = _fingerprint(receipt.get("content"))
        display = receipt.get("_display")
        status = display.get("tool_status") if isinstance(display, dict) else None
        recent.append({**pair["identity"], "canonical_batch_index": pair["batch_index"],
                       "host_status": status if isinstance(status, str) and status in _STATUSES else "unknown",
                       "expected_payload_sha256": payload, "expected_payload_kind": kind,
                       "canonical_ambiguous": pair["ambiguous"]})
    # Even a duplicate outside the bounded watch window quarantines the ID.
    # Outbound indices move during compaction/stripping, so they cannot prove
    # which canonical batch a reused ID and identical receipt came from.
    for watch in recent:
        if identities[watch["identity_sha256"]] > 1:
            watch["canonical_ambiguous"] = True
    return tuple(recent), count


def _projection(messages, watches, *, override=False):
    rows, invalid = [], 0
    aggregate = hashlib.sha256()
    valid_messages = isinstance(messages, list)
    body = messages if valid_messages else []
    for index, message in enumerate(body):
        if not isinstance(message, dict):
            row = {"index": index, "role": "invalid", "payload_sha256": None,
                   "payload_kind": "invalid", "proposal_ids": [], "proposal_count": 0,
                   "proposal_overflow": 0}
            invalid += 1
        else:
            role = message.get("role")
            role_valid = isinstance(role, str) and role in _ROLES
            payload, kind = _fingerprint(message.get("content"))
            calls = message.get("tool_calls")
            identities = [_identity(call.get("id") if isinstance(call, dict) else None)
                          for call in calls] if isinstance(calls, list) else []
            row = {"index": index, "role": role if role_valid else "invalid",
                   "payload_sha256": payload, "payload_kind": kind,
                   "proposal_ids": identities[:CHUNK_SIZE], "proposal_count": len(identities),
                   "proposal_overflow": max(0, len(identities) - CHUNK_SIZE),
                   "proposal_sha256": _fingerprint(identities)[0]}
            if role == "tool":
                row.update(_identity(message.get("tool_call_id")))
            if "reasoning_content" in message:
                row["reasoning_sha256"], _ = _fingerprint(message["reasoning_content"])
            invalid += int(not role_valid or payload is None or row["proposal_overflow"] > 0
                           or any(not item["identity_valid"] for item in identities)
                           or (role == "tool" and not row["identity_valid"]))
        aggregate.update(json.dumps(row, sort_keys=True, separators=(",", ":")).encode("utf-8"))
        aggregate.update(b"\n")
        if len(rows) < MESSAGE_LIMIT:
            rows.append(row)
    wanted = {watch["identity_sha256"] for watch in watches}
    observed = {key: [] for key in wanted}
    actual_receipts = {key: [] for key in wanted}
    for message in body:
        if isinstance(message, dict) and message.get("role") == "tool":
            key = _identity(message.get("tool_call_id"))["identity_sha256"]
            if key in actual_receipts:
                actual_receipts[key].append(message)
    for pair in _pairs(body):
        key = pair["identity"]["identity_sha256"]
        if key in observed:
            observed[key].append(pair)
    receipts = []
    for watch in watches:
        matches = observed[watch["identity_sha256"]]
        presence, actual_payload = "missing", None
        if override is not False:
            presence = "unknown_override"
        elif not valid_messages or not watch["identity_valid"] or watch["expected_payload_sha256"] is None:
            presence = "unknown"
        elif (watch["canonical_ambiguous"] or len(matches) > 1 or
              len(actual_receipts[watch["identity_sha256"]]) > 1 or any(p["ambiguous"] for p in matches)):
            presence = "ambiguous"
        elif matches:
            receipt = matches[0]["receipt"]
            if receipt is None:
                presence = "receipt_missing"
            else:
                actual_payload, actual_kind = _fingerprint(receipt.get("content"))
                presence = ("unknown" if actual_payload is None else "retained"
                            if (actual_payload, actual_kind) == (
                                watch["expected_payload_sha256"], watch["expected_payload_kind"])
                            else "payload_changed")
        elif actual_receipts[watch["identity_sha256"]]:
            actual_payload, _ = _fingerprint(actual_receipts[watch["identity_sha256"]][0].get("content"))
            presence = "proposal_missing"
        if presence in {"missing", "receipt_missing", "proposal_missing"} and (invalid or len(body) > MESSAGE_LIMIT):
            presence = "unknown_incomplete"
        receipts.append({**watch, "presence": presence, "observed_payload_sha256": actual_payload})
    return {"message_count": len(body) if valid_messages else None, "rows_recorded": len(rows),
            "message_overflow": max(0, len(body) - MESSAGE_LIMIT), "invalid_count": invalid,
            "projection_complete": valid_messages and not invalid and len(body) <= MESSAGE_LIMIT,
            "projection_sha256": aggregate.hexdigest() if valid_messages else None}, tuple(rows), tuple(receipts)


def _controls(settings):
    settings = settings if isinstance(settings, dict) else {}
    parameter = "max_completion_tokens" if "max_completion_tokens" in settings else "max_tokens"
    limit = settings.get(parameter)
    return {"output_parameter": parameter if parameter in settings else None,
            "output_limit": limit if type(limit) is int else None,
            "reasoning_sha256": _fingerprint(settings.get("reasoning_effort"))[0],
            "stream": settings.get("stream") if type(settings.get("stream")) is bool else None,
            "stream_options_sha256": _fingerprint(settings.get("stream_options"))[0]}


@dataclass(frozen=True)
class PreparedObservation:
    sink: Callable[[dict[str, Any]], None]
    header: dict[str, Any]
    messages: tuple[dict[str, Any], ...]
    receipts: tuple[dict[str, Any], ...]
    watches: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class CallObservation:
    prepared: PreparedObservation
    call_id: str


_prepared: ContextVar[Optional[PreparedObservation]] = ContextVar("request_observation_prepared", default=None)
_call: ContextVar[Optional[CallObservation]] = ContextVar("request_observation_call", default=None)


def prepare_request(*, canonical, messages, configuration, settings, summary_text=None,
                    working_state=None, sink=None):
    if sink is None:
        return None
    try:
        watches, watch_count = _watches(canonical)
        header, rows, receipts = _projection(messages, watches)
        config = {}
        for key in ("strip_tool_results", "context_prune", "context_window", "threshold_pct", "summary_boundary"):
            value = configuration.get(key)
            config[key] = value if (type(value) in (bool, int) or
                                   type(value) is float and math.isfinite(value)) else None
        config.update(summary_sha256=_fingerprint(summary_text)[0],
                      working_sha256=_fingerprint(working_state)[0], controls=_controls(settings))
        header.update(watch_count=watch_count, watches_recorded=len(watches),
                      watch_overflow=max(0, watch_count - WATCH_LIMIT),
                      watch_complete=watch_count <= WATCH_LIMIT, configuration=config,
                      configuration_sha256=_fingerprint(config)[0],
                      boundary="assembled_after_budget_not_sent")
        return PreparedObservation(sink, header, rows, receipts, watches)
    except Exception:
        # A diagnostic failure never alters a provider call or discloses payloads.
        return PreparedObservation(sink, {"projection_complete": False, "observation_error": True}, (), (), ())


@contextmanager
def use_prepared(prepared):
    token = _prepared.set(prepared)
    try:
        yield
    finally:
        _prepared.reset(token)


@contextmanager
def use_call(call):
    token = _call.set(call)
    try:
        yield
    finally:
        _call.reset(token)


def _emit(call, phase, attempt, header, messages, receipts):
    # Each argument dictionary is below the existing twenty-key limit; each list
    # is chunked to ten. The complete projection digest covers omitted rows too.
    common = {"call_id": call.call_id, "phase": phase, "attempt": attempt}
    chunks = {"messages": (len(messages) + CHUNK_SIZE - 1) // CHUNK_SIZE,
              "receipts": (len(receipts) + CHUNK_SIZE - 1) // CHUNK_SIZE,
              "message_rows": len(messages), "receipt_rows": len(receipts)}
    chunks["records"] = 1 + chunks["messages"] + chunks["receipts"]
    records = [{**common, "section": "header", **header, "chunks": chunks}]
    for section, rows in (("messages", messages), ("receipts", receipts)):
        for start in range(0, len(rows), CHUNK_SIZE):
            records.append({**common, "section": section, "chunk_index": start // CHUNK_SIZE,
                            "chunk_count": (len(rows) + CHUNK_SIZE - 1) // CHUNK_SIZE,
                            "rows": list(rows[start:start + CHUNK_SIZE])})
    succeeded = failed = 0
    for record in records:
        try:
            call.prepared.sink(deepcopy(record))
            succeeded += 1
        except Exception:
            failed += 1
    # Consumers require this marker AND every indexed page. A sink can fail
    # midway; a complete view is not complete emission. This is sink delivery,
    # not an assertion about disk persistence or HTTP transmission.
    try:
        call.prepared.sink({**common, "section": "completion", "expected_count": len(records),
                            "success_count": succeeded, "failed_count": failed,
                            "emission_complete": failed == 0})
    except Exception:
        pass


def start_call(call_id):
    prepared = _prepared.get()
    if prepared is None:
        return None
    call = CallObservation(prepared, call_id)
    _emit(call, "assembled", 0, prepared.header, prepared.messages, prepared.receipts)
    return call


def observe_sdk_kwargs(kwargs, *, attempt):
    call = _call.get()
    if call is None:
        return
    try:
        extra = kwargs.get("extra_body")
        override = "messages" in extra if isinstance(extra, dict) else False if extra is None else None
        header, rows, receipts = _projection(kwargs.get("messages"), call.prepared.watches, override=override)
        header.update(sdk_messages_override=override, controls=_controls(kwargs),
                      boundary="sdk_kwargs_before_create_not_http")
        _emit(call, "sdk_kwargs", attempt, header, rows, receipts)
    except Exception:
        _emit(call, "sdk_kwargs", attempt, {"projection_complete": False, "observation_error": True}, (), ())


def observe_ollama_payload(payload, *, input_estimate, reserve):
    call = _call.get()
    if call is None:
        return
    try:
        header, rows, receipts = _projection(payload.get("messages"), call.prepared.watches)
        options = payload.get("options", {})
        header.update(controls={
            "num_ctx": options.get("num_ctx"),
            "num_predict": options.get("num_predict"),
            "truncate": payload.get("truncate"),
            "shift": payload.get("shift"),
            "input_estimate": input_estimate,
            "generation_reserve": reserve,
            "tool_count": len(payload.get("tools") or []),
        }, boundary="native_ollama_payload_before_http")
        _emit(call, "ollama_payload", 1, header, rows, receipts)
    except Exception:
        _emit(call, "ollama_payload", 1, {"projection_complete": False, "observation_error": True}, (), ())

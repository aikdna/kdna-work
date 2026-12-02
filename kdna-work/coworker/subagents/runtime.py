"""W10.3 — in-flight subagent engine registry: the cross-thread handle cancel
needs.

A running subagent's engine lives inside the runner's async loop (often on
another thread than the REST/tool surface requesting the cancel). This
process-wide registry maps ``subagent_id → live engine`` so a cancel can call
``engine.request_interrupt()`` — which the engine guarantees from ANY state
(mid-stream / mid-tool / awaiting approval / the iteration checkpoint).

Race honesty (Owner 硬要求): a cancel that lands on the "already finished,
not yet deregistered" edge may miss — that is acceptable. What is NOT
acceptable is skipping silently: ``cancel_goal_subagents`` reports EVERY child
of the goal with an explicit outcome (``cancelled`` / ``already-terminal`` /
``not-found``), and the goal's cancel records that list in its audit.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Iterable, Optional

from .core import TERMINAL_STATES, SubagentStore

_ENGINES: dict[str, Any] = {}
_META: dict[str, dict[str, Optional[str]]] = {}
_LOCK = threading.Lock()


def _norm_id(value: Optional[str]) -> Optional[str]:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def register(
    subagent_id: str,
    engine: Any,
    *,
    session_id: Optional[str] = None,
    assistant_id: Optional[str] = None,
) -> None:
    audit_ctx = getattr(engine, "audit_context", None)
    if not isinstance(audit_ctx, dict):
        audit_ctx = {}
    bound_session = _norm_id(session_id) or _norm_id(
        getattr(engine, "session_id", None) or audit_ctx.get("session_id")
    )
    bound_assistant = _norm_id(assistant_id) or _norm_id(
        getattr(engine, "assistant_id", None) or audit_ctx.get("assistant_id")
    )
    with _LOCK:
        _ENGINES[subagent_id] = engine
        _META[subagent_id] = {
            "session_id": bound_session,
            "assistant_id": bound_assistant,
        }


def deregister(subagent_id: str) -> None:
    with _LOCK:
        _ENGINES.pop(subagent_id, None)
        _META.pop(subagent_id, None)


def get_engine(subagent_id: str) -> Optional[Any]:
    with _LOCK:
        return _ENGINES.get(subagent_id)


def get_binding(subagent_id: str) -> dict[str, Optional[str]]:
    with _LOCK:
        meta = _META.get(subagent_id)
        return dict(meta) if meta else {"session_id": None, "assistant_id": None}


def active_session_ids() -> list[str]:
    """Return distinct non-empty session_ids currently bound to live subagents."""
    with _LOCK:
        seen: set[str] = set()
        out: list[str] = []
        for meta in _META.values():
            sid = meta.get("session_id")
            if sid and sid not in seen:
                seen.add(sid)
                out.append(sid)
        return out


def _interrupt_engine(engine: Any, *, hard: bool = False) -> dict[str, Any]:
    """Call ``engine.request_interrupt(hard=hard)`` with graceful fallback for simple stubs."""
    try:
        res = engine.request_interrupt(hard=hard)
    except TypeError:
        res = engine.request_interrupt()
    return res if isinstance(res, dict) else {}


def cancel_subagent(subagent_id: str, *, hard: bool = False) -> str:
    """Interrupt a live engine. Returns ``cancelled`` or ``not-found`` (the
    record may say RUNNING while the engine is already gone — the honest
    outcome is reported, never papered over)."""
    engine = get_engine(subagent_id)
    if engine is None:
        return "not-found"
    _interrupt_engine(engine, hard=hard)
    return "cancelled"


def _matches_workspace(engine: Any, workspace: Optional[Path]) -> bool:
    if workspace is None:
        return True
    eng_ws = getattr(getattr(engine, "permissions", None), "workspace_root", None)
    if eng_ws is None:
        # Fail closed: never match external/unscoped engines whose workspace_root is None.
        return False
    try:
        resolved_eng = Path(eng_ws).expanduser().resolve()
        resolved_ws = workspace.expanduser().resolve()
        return resolved_eng == resolved_ws or resolved_eng.is_relative_to(resolved_ws)
    except (OSError, ValueError):
        return False


def cancel_active_subagents(
    *,
    hard: bool = False,
    session_ids: Optional[Iterable[str]] = None,
    assistant_id: Optional[str] = None,
    workspace: Optional[str | Path] = None,
    exclude_ids: Optional[Iterable[str]] = None,
) -> list[dict[str, Any]]:
    """Interrupt currently registered live subagent engines matching an explicit scope.

    Fail-closed: at least one explicit scope (``session_ids``, ``assistant_id``, or
    ``workspace``) MUST be provided; unscoped calls cancel nothing. When ``session_ids``
    or ``assistant_id`` is provided, only subagents explicitly bound to those identities
    are cancelled. Unscoped external subagents (``workspace_root is None`` or unbound
    ``session_id``) are never matched by fallback.
    """
    if session_ids is None and assistant_id is None and workspace is None:
        return []
    allowed_sids: Optional[set[str]] = None
    if session_ids is not None:
        allowed_sids = {
            cleaned for s in session_ids if (cleaned := _norm_id(str(s) if s is not None else None))
        }
        if not allowed_sids:
            return []
    want_assistant: Optional[str] = None
    if assistant_id is not None:
        want_assistant = _norm_id(assistant_id)
        if not want_assistant:
            return []
    excluded = {str(x) for x in (exclude_ids or ())}
    ws_path = Path(workspace) if workspace else None

    with _LOCK:
        snapshot = [
            (sid, eng, dict(_META.get(sid) or {}))
            for sid, eng in _ENGINES.items()
        ]
    outcomes: list[dict[str, Any]] = []
    for subagent_id, engine, meta in snapshot:
        if subagent_id in excluded:
            continue
        if allowed_sids is not None:
            if meta.get("session_id") not in allowed_sids:
                continue
        if want_assistant is not None:
            if meta.get("assistant_id") != want_assistant:
                continue
        if ws_path is not None and not _matches_workspace(engine, ws_path):
            continue
        detail = _interrupt_engine(engine, hard=hard)
        outcomes.append(
            {
                "subagent_id": subagent_id,
                "result": "cancelled",
                "detail": detail,
            }
        )
    return outcomes


def cancel_goal_subagents(
    goal_id: str, store: SubagentStore
) -> list[dict[str, str]]:
    """Cascade: interrupt every non-terminal subagent of ``goal_id``.

    Returns one explicit outcome per child — the list rides the goal's cancel
    audit entry verbatim (级联结果逐子代理落 audit，不许静默跳过):

    * ``cancelled``        — a live engine was interrupted;
    * ``already-terminal`` — the child had already finished;
    * ``not-found``        — the record is non-terminal but no live engine was
      registered (the finish/deregister race edge) — reported, not skipped.
    """
    results: list[dict[str, str]] = []
    for summary in store.list():
        if summary.get("goal_id") != goal_id:
            continue
        record = store.get(summary["subagent_id"])
        if record is None:
            results.append({"subagent_id": summary["subagent_id"],
                            "result": "not-found"})
            continue
        if record["state"] in TERMINAL_STATES:
            results.append({"subagent_id": record["subagent_id"],
                            "result": "already-terminal"})
            continue
        outcome = cancel_subagent(record["subagent_id"])
        results.append({"subagent_id": record["subagent_id"],
                        "result": outcome})
    return results

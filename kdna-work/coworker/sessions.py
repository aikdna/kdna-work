"""Session record — the metadata + messages for one conversation.

Storage lives in `coworker.conversations.ConversationStore`: a SQLite index keyed by
project, with each conversation's messages in an append-only `.jsonl` file.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


def session_temporary_mode(messages: list[dict[str, Any]]) -> Optional[bool]:
    """Read the mode chosen by the first user message, if the session has started."""
    for message in messages:
        if message.get("role") == "user":
            return message.get("_ephemeral") is True
    return None


@dataclass
class SessionRecord:
    session_id: str
    workspace: str
    model: str
    mode: str
    messages: list[dict[str, Any]] = field(default_factory=list)
    title: Optional[str] = None
    agent: str = "code"
    # The employee object this session ran as (upgrade plan §4.1, 阶段 1 ②). "" for every
    # record written before the roster existed (and for sessions started without one) — the
    # roster resolves those to the derived default employee of `agent`, so old data needs no
    # migration and no rewrite.
    employee_id: str = ""
    # Immutable special-identity binding; empty on every legacy ordinary session.
    assistant_id: str = ""
    # A direct project-member conversation is not a task attempt. These immutable
    # host-created bindings survive every ordinary message checkpoint.
    project_id: str = ""
    project_member_id: str = ""
    message_count: int = 0
    updated_at: Optional[str] = None
    # Folders added to the session beyond its primary scratch dir, each {path, writable, label}.
    # The primary scratch is re-provisioned at engine build, so only these extras are persisted.
    extra_roots: list[dict[str, Any]] = field(default_factory=list)
    # "Always allow" approvals granted in this session ({tools: [...], commands: [...]}) —
    # session-scoped by design, but the session outlives the process, so they must too
    # (owner-hit 2026-07-22: grants forgotten on every restart).
    grants: dict[str, Any] = field(default_factory=dict)
    pinned: bool = False
    archived: bool = False
    # Where the session came from, when not user-started (§31): machine key + display label
    # (e.g. origin="slack", origin_label="#general · T0ABCD"). Set once at spawn.
    origin: Optional[str] = None
    origin_label: Optional[str] = None
    # Auto-compaction state (OPE-27): CompactionState.as_dict(), {} when never compacted.
    # Persisted so a reloaded session keeps its compacted outbound view.
    compaction: dict[str, Any] = field(default_factory=dict)
    # Execution backend this session's commands run in, with the reason it was chosen
    # (BackendDecision.to_dict(), Phase 0 plan §4.5). Persisted so "why did this session run
    # without isolation?" is answerable from the session itself, not only from memory.
    backend: dict[str, Any] = field(default_factory=dict)

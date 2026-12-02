"""Durable local audit log for connector/tool actions and Inbox decisions.

Two tables in the same ``coworker.db``:

* ``audit_events`` — tool/connector actions (arguments sanitized, result previews truncated);
* ``inbox_events`` — who answered which Inbox item, over which transport, **from which device**,
  plus device lifecycle (pair / revoke). Phase 2 added it because the item's own
  ``resolved_by`` / ``resolved_via`` / ``resolved_by_device`` fields answer "who, where" for the
  *current* state, while the audit trail keeps the attempts that lost the race and the admin
  actions (a revocation is not an item, so it has nowhere else to live).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .connectors import connector_for_tool

_SECRET_KEYS = (
    "token",
    "secret",
    "password",
    "api_key",
    "access_token",
    "bot_token",
    "app_token",
    "raw",
    # Upstream #397: these were missing — a plaintext authorization/cookie/
    # private_key/credential could land verbatim in the audit DB.
    "authorization",
    "cookie",
    "private_key",
    "credential",
)
_BODY_KEYS = ("body", "content", "html")


class AuditStore:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).expanduser()
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT DEFAULT CURRENT_TIMESTAMP,
                session_id TEXT,
                agent TEXT,
                workspace TEXT,
                connector TEXT,
                tool TEXT,
                stage TEXT,
                status TEXT,
                approval TEXT,
                args TEXT,
                result_preview TEXT,
                reason TEXT,
                resource TEXT
            )
            """)
        self._conn.execute("""
            CREATE TABLE IF NOT EXISTS inbox_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                at TEXT,
                action TEXT,
                item_id TEXT,
                pairing_id TEXT,
                session_id TEXT,
                resolution TEXT,
                device_id TEXT,
                device_name TEXT,
                via TEXT,
                result TEXT,
                reason TEXT
            )
            """)
        self._conn.commit()

    def append(self, event: dict[str, Any]) -> None:
        tool = str(event.get("tool") or event.get("tool_name") or "")
        connector = str(event.get("connector") or connector_for_tool(tool) or "")
        args = _sanitize_args(tool, event.get("arguments") or {})
        resource = _resource(
            tool, event.get("arguments") or {}, event.get("result") or {}
        )
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO audit_events
                    (session_id, agent, workspace, connector, tool, stage, status, approval, args, result_preview, reason, resource)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.get("session_id") or "",
                    event.get("agent") or "",
                    event.get("workspace") or "",
                    connector,
                    tool,
                    event.get("stage") or "",
                    event.get("status") or "",
                    event.get("approval") or "",
                    json.dumps(args, default=str),
                    _truncate(str(event.get("result_preview") or "")),
                    _truncate(str(event.get("reason") or "")),
                    _truncate(str(resource or "")),
                ),
            )
            self._conn.commit()

    def list(
        self,
        *,
        limit: int = 100,
        session_id: Optional[str] = None,
        connector: Optional[str] = None,
        tool: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        where = []
        params: list[Any] = []
        if session_id:
            where.append("session_id = ?")
            params.append(session_id)
        if connector:
            where.append("connector = ?")
            params.append(connector)
        if tool:
            where.append("tool = ?")
            params.append(tool)
        sql = "SELECT * FROM audit_events"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(int(limit or 100), 500)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            try:
                item["args"] = json.loads(item.get("args") or "{}")
            except json.JSONDecodeError:
                item["args"] = {}
            out.append(item)
        return out

    # -- Inbox decisions and device lifecycle (阶段 2) ----------------------------
    def record_inbox_event(self, event: dict[str, Any]) -> None:
        """Append one Inbox/device audit event.

        Fields: ``action`` (``answer`` | ``pair`` | ``revoke``), ``item_id``, ``resolution``,
        ``device_id``, ``device_name``, ``via``, ``result``, ``reason``, and the answer's own
        action word (``approve`` / ``deny`` / ``answer``). Only ids, short labels and statuses —
        never a message body, a tool argument or a file path.
        """
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO inbox_events
                    (at, action, item_id, pairing_id, session_id, resolution, device_id,
                     device_name, via, result, reason)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    # "何时" is part of the audit question — an un-stamped row would answer it
                    # with nothing, so the caller may pass a time and otherwise gets now.
                    str(event.get("at") or datetime.now(timezone.utc).isoformat()),
                    str(event.get("action") or ""),
                    str(event.get("item_id") or ""),
                    str(event.get("pairing_id") or ""),
                    str(event.get("session_id") or ""),
                    _truncate(str(event.get("resolution") or ""), 80),
                    str(event.get("device_id") or ""),
                    _truncate(str(event.get("device_name") or ""), 80),
                    str(event.get("via") or ""),
                    _truncate(str(event.get("result") or ""), 80),
                    _truncate(str(event.get("reason") or ""), 200),
                ),
            )
            self._conn.commit()

    def list_inbox_events(
        self,
        *,
        limit: int = 100,
        item_id: Optional[str] = None,
        pairing_id: Optional[str] = None,
        device_id: Optional[str] = None,
        action: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        where = []
        params: list[Any] = []
        if item_id:
            where.append("item_id = ?")
            params.append(item_id)
        if pairing_id:
            where.append("pairing_id = ?")
            params.append(pairing_id)
        if device_id:
            where.append("device_id = ?")
            params.append(device_id)
        if action:
            where.append("action = ?")
            params.append(action)
        sql = "SELECT * FROM inbox_events"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(int(limit or 100), 500)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def close(self) -> None:
        self._conn.close()


def _sanitize_args(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(args, dict):
        return {}
    return _sanitize_value(args, tool)  # type: ignore[return-value]


def _sanitize_value(value: Any, tool: str = "") -> Any:
    """Recursively sanitize a value so the SECRET-KEY table applies at EVERY
    depth — upstream #397: the old code only checked top-level keys, so a
    nested plaintext credential (e.g. ``{"config": {"api_key": "sk-x"}}``)
    survived verbatim into the audit DB."""
    if isinstance(value, str):
        return _truncate(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [_sanitize_value(v, tool) for v in value[:10]]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, val in list(value.items())[:20]:
            lk = str(key).lower()
            if any(s in lk for s in _SECRET_KEYS):
                out[str(key)] = "[redacted]"
            elif tool == "browser_type" and lk == "text":
                out[str(key)] = "[redacted input]"
            elif any(b == lk or lk.endswith("_" + b) for b in _BODY_KEYS):
                out[str(key)] = "[redacted body]"
            else:
                out[str(key)] = _sanitize_value(val, tool)
        return out
    return _truncate(str(value))


def _resource(tool: str, args: dict[str, Any], result: Any) -> str:
    for key in (
        "url",
        "owner",
        "repo",
        "issue_key",
        "page_id",
        "ticket_id",
        "calendar_id",
        "message_id",
    ):
        if isinstance(args, dict) and args.get(key):
            return str(args[key])
    if isinstance(args, dict) and args.get("subdomain"):
        return f"{args['subdomain']}.zendesk.com"
    if isinstance(result, dict) and result.get("url"):
        return str(result["url"])
    return ""


def _truncate(text: str, limit: int = 500) -> str:
    text = text.replace("\n", "\\n")
    return text if len(text) <= limit else text[: limit - 3] + "..."

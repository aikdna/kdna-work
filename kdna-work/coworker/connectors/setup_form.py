"""The setup FORM a connector shows — ONE derivation for the desktop wizard and the CLI.

邮件向导 2026-09-20（设计 §4.4「7 字段 → 1 步」）made a connector's form more than a flat field
list: some fields are REQUIRED (email: address + app password), some are FOLDED (display name, the
IMAP/SMTP hosts), a connector may be able to fill some of them itself (email servers from the
address domain), and a one-way connector owes the user a sentence saying so.

Both surfaces must agree on all four, so they agree by construction: this module derives each one
from `connectors/descriptors.py` (+ the descriptor's own `autofill` hook), and:

* the desktop wizard renders the same descriptor through ``GET /v1/connectors`` and asks
  ``POST /v1/connectors/{name}/autofill`` for the filled values;
* ``kdna-work-home connectors show <name>`` prints exactly this dict.

Nothing here re-declares a field, a label, a per-connector rule or a preset table — a new
connector is data, and a second copy of "which fields matter" is the bug this module exists to
make impossible (`tests/test_email_setup_form.py` asserts the two surfaces' field sets are equal).
"""

from __future__ import annotations

from typing import Any, Optional

from .descriptors import ConnectorDescriptor, get_descriptor


def _autofill_dict(d: ConnectorDescriptor, fields: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Run the descriptor's own auto-fill hook, if it has one."""
    if d.autofill is None:
        return None
    result = d.autofill(fields or {})
    return {
        "known": bool(result.known),
        "values": dict(result.values or {}),
        "note": result.note,
        "source": result.source,
    }


def connector_form(name: str, fields: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """The form for one connector: what is asked, what is folded, what can be filled, what is
    honest about it. `fields` is what the user has typed so far (drives the auto-fill only)."""
    d = get_descriptor(name)
    if d is None:
        return {"ok": False, "error": f"unknown connector: {name}"}
    required = [f for f in d.fields if f.required]
    advanced = [f for f in d.fields if not f.required and f.advanced]
    inline = [f for f in d.fields if not f.required and not f.advanced]
    return {
        "ok": True,
        "name": d.name,
        "title": d.title,
        "auth": d.auth,
        "two_way": d.two_way,
        "channels": d.channels,
        # 诚实标注 (设计 §4.4): a connector that can only send says so, in the same words on both
        # surfaces — the GUI localizes this server sentence by the fact `two_way == false`.
        "one_way_note": d.one_way_note,
        "required_fields": [f.to_dict() for f in required],
        "advanced_fields": [f.to_dict() for f in advanced],
        "inline_optional_fields": [f.to_dict() for f in inline],
        "instructions": list(d.instructions),
        "setup_url": d.setup_url,
        "docs": d.docs,
        "autofill": _autofill_dict(d, fields or {}),
    }


def autofill(name: str, fields: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Just the auto-fill half — what the desktop wizard calls while the user types."""
    d = get_descriptor(name)
    if d is None:
        return {"ok": False, "error": f"unknown connector: {name}"}
    result = _autofill_dict(d, fields or {})
    if result is None:
        return {"ok": True, "supported": False, "known": False, "values": {}, "note": ""}
    return {"ok": True, "supported": True, **result}


__all__ = ["autofill", "connector_form"]

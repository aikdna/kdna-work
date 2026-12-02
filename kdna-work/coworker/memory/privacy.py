"""Privacy red line for first-party / machine-extracted memory (Phase 2 §7/§10.4).

``kdna:me:*`` (user-curated personal memory) and ``kdna:memory-auto:*``
(machine-extracted subagent judgment) are NEVER exported, packed, or synced.
They stay on the user's machine — a namespace prefix check at the export entry,
not a post-hoc filter, so the first sync feature can't leak them.
"""

from __future__ import annotations

from typing import Any

# Namespace prefixes that must never leave the local machine.
PRIVACY_NAMESPACES = ("kdna:me:", "kdna:memory-auto:")


def is_privacy_namespace(asset_id: Any) -> bool:
    """True when ``asset_id`` falls under a privacy-protected namespace."""
    if not isinstance(asset_id, str):
        return False
    return asset_id.startswith(PRIVACY_NAMESPACES)


def privacy_blocked(asset_id: Any) -> dict[str, Any] | None:
    """Return a refusal dict when the asset is privacy-protected, else None.

    Call at the top of every export/pack/sync entry point. The returned dict is
    the shape a tool/route returns: ``{"ok": False, "error": ...}``.
    """
    if is_privacy_namespace(asset_id):
        return {
            "ok": False,
            "error": (
                f"{asset_id} is a private memory asset — it never leaves this machine "
                "(export/pack/sync refused)"
            ),
        }
    return None

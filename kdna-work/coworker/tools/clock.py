"""The `current_time` tool — the clock on demand instead of in every request.

Why a tool and not a prompt line (阶段 15-A; the same call upstream made in OPE-192 for
their `coworker/clock.py`): a clock read is a value that changes **on its own**. Whatever
carries it — a per-turn context block folded into an older message, or a session-start line
in the system prompt that a rebuilt engine re-derives — makes the provider's cached prefix
differ from the previous request, and every token after the first difference is re-written
as a fresh cache write instead of being read back. Measured on a modeled long session
(`tests/phase15a_prompt_cache_probe.py`), a volatile value in the stable prefix moves the
cache-read share backwards instead of forwards.

So the runtime injects no clock at all: the model asks for it when the task actually needs
the date/time (the system prompt says where to get it). The tool is read-only, has no side
effects and needs no approval — it returns the local and UTC readings plus the zone name.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Optional

from coworker.tools.schema import ToolMetadata, tool


def _default_now() -> datetime:
    """Local wall-clock reading (tz-aware). Split out so tests can pin the clock."""
    return datetime.now().astimezone()


def current_time_tool(*, now: Optional[Callable[[], datetime]] = None) -> Any:
    """Build the `current_time` tool. `now` is injectable for deterministic tests."""
    clock = now or _default_now

    def current_time() -> dict:
        """Report the current date and time.

        Use this whenever the task depends on "now" (stamping a document, computing a
        deadline, deciding whether something is due). The runtime deliberately does not
        inject the clock into every request — a value that changes on its own would break
        the provider's prompt cache for the whole conversation — so this is the only source
        of the current date/time.
        """
        moment = clock()
        if moment.tzinfo is None:
            moment = moment.astimezone()
        utc = moment.astimezone(timezone.utc)
        return {
            "local": moment.isoformat(timespec="seconds"),
            "utc": utc.isoformat(timespec="seconds").replace("+00:00", "Z"),
            "date": moment.strftime("%Y-%m-%d"),
            "weekday": moment.strftime("%A"),
            "timezone": moment.tzname() or "local",
            "epoch": int(moment.timestamp()),
        }

    return tool(
        current_time,
        metadata=ToolMetadata(
            category="search",
            risk_level="low",
            requires_approval=False,
            capabilities=["read"],
            description=(
                "The current date and time (local + UTC). Call it when the task depends on "
                "now; the clock is not injected into the prompt."
            ),
        ),
    )

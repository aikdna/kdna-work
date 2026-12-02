"""Read-only identity for the latest visible assistant return in canonical history."""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from typing import Any


def session_response(messages: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Project actual assistant prose, not user input, tools or processing metadata.

    Canonical history survives model-context compaction. Count only prose-bearing
    assistant messages so repeated identical replies still have distinct identities,
    including legacy messages without timestamps. This is a content revision, not a
    permanent message ID: an explicit history recovery can replace the underlying text.
    """
    ordinal = 0
    latest = None
    for message in messages:
        content = message.get("content")
        if message.get("role") != "assistant" or not isinstance(content, str) or not content.strip():
            continue
        ordinal += 1
        stamp = message.get("ts")
        if (not isinstance(stamp, (int, float)) or isinstance(stamp, bool)
                or not math.isfinite(stamp)):
            stamp = None
        latest = {"text": content, "ts": stamp}
    if latest is None:
        return {"response_revision": None, "latest_response": None}
    raw = json.dumps(latest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return {"response_revision": f"{ordinal}:{digest}", "latest_response": latest}

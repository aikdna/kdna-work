"""Display-only, durable client message identities; never a replay queue."""
from __future__ import annotations

import hashlib
import json
import re


def valid_client_message_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value))


def message_digest(*, text, attachments, model=None, skill=None, judgment_selection=None):
    body = {"text": text, "attachments": attachments, "model": model, "skill": skill}
    if judgment_selection is not None:
        body["judgment_selection"] = judgment_selection
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def message_receipts(messages):
    return {message["_client_message_id"]: message.get("_client_message_digest")
            for message in messages
            if message.get("role") == "user" and valid_client_message_id(message.get("_client_message_id"))}

"""B4-① — audit redaction must catch NESTED plaintext credentials (upstream #397).

The old ``_sanitize_args`` only checked TOP-LEVEL keys; ``_summarize`` recursed
into nested dicts/lists without re-checking the secret-key table, so a nested
credential (``{"config": {"api_key": "sk-x"}}``) survived verbatim into the audit
DB. This suite proves the recursive redaction + the expanded key list
(authorization/cookie/private_key/credential).
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path

from coworker.audit import _SECRET_KEYS, AuditStore, _sanitize_args


def test_new_secret_keys_present():
    joined = " ".join(_SECRET_KEYS)
    for key in ("authorization", "cookie", "private_key", "credential"):
        assert key in joined, f"{key} missing from _SECRET_KEYS"


def test_nested_dict_credentials_redacted():
    args = {
        "config": {
            "api_key": "sk-live-abc",
            "nested": {"private_key": "pk-secret-123"},
        },
        "headers": {"authorization": "Bearer tok-abc"},
        "session": {"cookie": "session=abc123"},
        "account": {"credential": "creds-xyz"},
    }
    out = _sanitize_args("connector_call", args)
    text = json.dumps(out)
    assert "[redacted]" in text
    # the actual secrets must NOT appear anywhere
    for secret in ("sk-live-abc", "pk-secret-123", "tok-abc", "abc123", "creds-xyz"):
        assert secret not in text, f"leaked {secret!r}: {out}"


def test_nested_list_of_dicts_redacted():
    args = {"items": [{"name": "ok", "token": "t-1"}, {"api_key": "k-2"}]}
    out = _sanitize_args("tool", args)
    text = json.dumps(out)
    assert "[redacted]" in text
    assert "t-1" not in text and "k-2" not in text


def test_non_secret_nested_values_survive():
    args = {"config": {"color": "blue", "count": 3}}
    out = _sanitize_args("tool", args)
    assert out["config"]["color"] == "blue"
    assert out["config"]["count"] == 3


def test_audit_store_persists_redacted_args(tmp_path):
    store = AuditStore(tmp_path / "audit.db")
    store.append({
        "tool": "connector_call",
        "session_id": "s1",
        "stage": "execute",
        "status": "ok",
        "arguments": {
            "config": {"api_key": "sk-abc", "nested": {"private_key": "pk-123"}},
            "headers": {"authorization": "Bearer tok"},
        },
    })
    rows = store.list(session_id="s1")
    assert len(rows) == 1
    text = json.dumps(rows[0]["args"])
    assert "[redacted]" in text
    for secret in ("sk-abc", "pk-123", "Bearer tok"):
        assert secret not in text, f"audit DB leaked {secret!r}"
    store.close()


def test_audit_store_no_plaintext_credential_in_db_bytes(tmp_path):
    # Adversarial: scan the raw DB bytes — no credential substring anywhere.
    db = tmp_path / "audit.db"
    store = AuditStore(db)
    store.append({
        "tool": "connector_call",
        "session_id": "s2",
        "arguments": {"credential": "super-secret-value", "nested": {"api_key": "nested-secret"}},
    })
    store.close()
    raw = db.read_bytes()
    assert b"super-secret-value" not in raw
    assert b"nested-secret" not in raw

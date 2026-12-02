"""A malformed body on the bounded-memory routes was silently read as a *destructive* request.

Track G · G4 (2026-09-25), read at `4dd201d1`. `POST /v1/memory/bounded/{kind}/replace`
(`coworker/server/app.py:1668-1670`) was `manager.bounded_memory_replace(kind, (body or
{}).get("entries") or [])`, and the manager coerced with `list(entries or [])`
(`server/manager.py:9684-9690`). Measured through the route, with a seeded file:

    {}                    -> {"ok": true, ...} and the file rewritten to nothing (62 -> 0 chars)
    {"entry": [...]}      -> same (a mistyped key and "delete everything" were the same request)
    {"entries": "hello"}  -> {"ok": true, "entries": 10} — ten one-letter memories

The first two are the module's own forbidden shape: its docstring promises a write is "refused
with an error, never silently truncated and never silently dropped", and the `add` route three
lines above is defensive about the same body (`entries`, else `statement`). The third is the exact
failure `BoundedFile.add_many` publishes a rule against ("A bare string is ONE entry, never a
sequence of characters") — `replace` had no such rule because `list()` decided for it. `merge` had
the same coercion: `"12"` merged lines 1-2 by accident and `"1 2"` / `["a"]` raised `int()`'s
ValueError straight out of the route as a 500.

What is NOT changed here: an explicit `{"entries": []}` still means "write nothing into the file"
(its own documented whole-file write, and the only way to clear both `replace` and the surface
agree on what it says), and `merge` still answers `merge_needs_two` for an absent or empty list.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from coworker.server import SessionManager, create_app

SEED = "likes terse answers\nwrites Chinese\nnever email without asking\n"
PROFILE = "user_profile.md"


def _profile(tmp_path):
    return tmp_path / "state" / "memory" / PROFILE


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """A real app over a temp state dir, with the profile seeded at exactly ``SEED``."""
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    path = _profile(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SEED, encoding="utf-8")
    return TestClient(create_app(SessionManager(data_dir=tmp_path / "data")))


def _untouched(tmp_path) -> bool:
    return _profile(tmp_path).read_text(encoding="utf-8") == SEED


def test_a_body_without_entries_is_refused_and_the_file_is_untouched(client, tmp_path):
    """The one that matters: an omission must not read as "empty the user's memory"."""
    body = client.post("/v1/memory/bounded/user_profile/replace", json={}).json()

    assert body["ok"] is False and body["error"] == "entries_required"
    assert "entries" in body["hint"]
    assert _untouched(tmp_path), "a refused replace must leave every byte in place"


def test_a_mistyped_key_is_not_the_same_request_as_deleting_everything(client, tmp_path):
    body = client.post(
        "/v1/memory/bounded/user_profile/replace", json={"entry": ["a", "b"]}
    ).json()

    assert body["ok"] is False and body["error"] == "entries_required"
    assert _untouched(tmp_path), "one wrong letter must not be total data loss"


def test_a_bare_string_is_refused_not_exploded_into_characters(client, tmp_path):
    body = client.post(
        "/v1/memory/bounded/user_profile/replace", json={"entries": "hello world"}
    ).json()

    assert body["ok"] is False and body["error"] == "entries_must_be_a_list_of_strings"
    assert _untouched(tmp_path)
    # The shape this unit exists to prevent (it used to land as ten single-letter memories).
    lines = [line for line in _profile(tmp_path).read_text(encoding="utf-8").splitlines() if line]
    assert not any(len(line) == 1 for line in lines)


def test_an_explicit_empty_list_still_means_write_nothing(client, tmp_path):
    """Deliberately unchanged: this is the documented whole-file write, not a caller mistake."""
    body = client.post("/v1/memory/bounded/user_profile/replace", json={"entries": []}).json()

    assert body["ok"] is True and body["replaced"] is True and body["entries"] == 0
    assert _profile(tmp_path).read_text(encoding="utf-8") == ""


def test_a_proper_list_still_replaces_the_file(client, tmp_path):
    body = client.post(
        "/v1/memory/bounded/user_profile/replace",
        json={"entries": ["a shorter profile line", "  spaces are collapsed  "]},
    ).json()

    assert body["ok"] is True and body["entries"] == 2
    assert _profile(tmp_path).read_text(encoding="utf-8") == (
        "a shorter profile line\nspaces are collapsed\n"
    )


def test_merge_refuses_indices_that_are_not_a_list_of_integers(client, tmp_path):
    """A string used to merge by accident; `"1 2"` and non-numbers used to be a 500."""
    for indices in ("12", "1 2", ["a"], [1, "2"], "1,2"):
        body = client.post(
            "/v1/memory/bounded/user_profile/merge",
            json={"indices": indices, "merged": "x"},
        ).json()
        assert body["ok"] is False, indices
        assert body["error"] == "indices_must_be_a_list_of_integers", indices

    assert _untouched(tmp_path)


def test_merge_still_works_and_still_refuses_a_short_list(client, tmp_path):
    short = client.post(
        "/v1/memory/bounded/user_profile/merge", json={"indices": [], "merged": "x"}
    ).json()
    assert short["ok"] is False and short["error"] == "merge_needs_two", "unchanged answer"

    good = client.post(
        "/v1/memory/bounded/user_profile/merge",
        json={"indices": [1, 2], "merged": "combined"},
    ).json()
    assert good["ok"] is True and good["merged"] == 2
    assert _profile(tmp_path).read_text(encoding="utf-8") == (
        "combined\nnever email without asking\n"
    )


def test_the_refusal_body_is_plain_json_not_an_html_error_page(client):
    """A refusal a client can read: what it got wrong, and what to send instead."""
    response = client.post("/v1/memory/bounded/user_profile/replace", json={})

    assert response.status_code == 200
    body = json.loads(response.text)
    assert set(body) >= {"ok", "error", "kind", "hint"}

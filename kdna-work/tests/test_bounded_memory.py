"""阶段 12 ① — the two bounded memory files: caps, refusal, freeze, and no side effects.

The load-bearing claims, each pinned here:
  * the caps are the published pair (1,375 / 2,200) and the numbers are documented;
  * a write that would exceed a cap is REFUSED with the numbers, and the file is untouched
    (nothing is silently dropped or truncated);
  * there is a guided way out (merge / replace) that is itself bounded;
  * the injected block is a frozen snapshot: a later write does not change it, and the
    disclaimer comes first;
  * memory is file I/O only — writing a command into a note executes nothing.
"""

from __future__ import annotations

import ast
from pathlib import Path

from coworker.memory.bounded import (
    NON_AUTHORITATIVE_DISCLAIMER,
    NOTES_CHAR_LIMIT,
    PROFILE_CHAR_LIMIT,
    BoundedMemoryStore,
    bounded_memory_block,
    format_bounded_block,
)

_MODULE = Path(__file__).resolve().parent.parent / "coworker" / "memory" / "bounded.py"


def test_limits_are_the_published_pair():
    # Hermes' user/memory limits (benchmark §1.2 row 4), adopted verbatim rather than invented.
    assert PROFILE_CHAR_LIMIT == 1_375
    assert NOTES_CHAR_LIMIT == 2_200
    # The notes cap sits just above the older tripwire, so the warning still precedes the wall.
    from coworker.memory.personal_asset import TRIPWIRE_CHARS

    assert NOTES_CHAR_LIMIT > TRIPWIRE_CHARS


def test_add_and_read_roundtrip(tmp_path):
    store = BoundedMemoryStore(tmp_path / "memory")
    result = store.profile.add_many(["prefers Chinese replies", "works on macOS"])
    assert result["ok"] and result["added"] == 2
    assert store.profile.entries() == ["prefers Chinese replies", "works on macOS"]
    # Duplicates are skipped, not appended a second time.
    again = store.profile.add_many(["prefers Chinese replies"])
    assert again["ok"] and again["added"] == 0 and again["skipped_duplicates"] == 1


def test_multi_line_entry_is_collapsed_to_one_line(tmp_path):
    store = BoundedMemoryStore(tmp_path / "memory")
    store.notes.append("line one\nline two\n\nline three")
    assert store.notes.entries() == ["line one line two line three"]


def test_a_bare_string_is_one_entry_not_a_character_soup(tmp_path):
    """The CLI / endpoint pass what the user typed; it must land as ONE memory."""
    store = BoundedMemoryStore(tmp_path / "memory")
    result = store.profile.add_many("The user runs macOS.")
    assert result["added"] == 1 and result["entries"] == 1
    assert store.profile.entries() == ["The user runs macOS."]
    assert store.profile.replace("Only this line.")["entries"] == 1
    assert store.profile.entries() == ["Only this line."]


def test_write_over_cap_is_refused_and_changes_nothing(tmp_path):
    store = BoundedMemoryStore(tmp_path / "memory")
    store.profile.add_many(["a" * 1_000])
    before = store.profile.read()
    result = store.profile.append("b" * 900)  # 1,000 + 1 + 900 > 1,375
    assert result["ok"] is False
    assert result["error"] == "memory_full"
    assert result["chars"] > result["char_limit"]
    assert result["hint"]  # the way out is part of the error
    assert store.profile.read() == before  # nothing dropped, nothing truncated


def test_add_many_is_all_or_nothing(tmp_path):
    store = BoundedMemoryStore(tmp_path / "memory")
    store.profile.add_many(["a" * 1_000])
    result = store.profile.add_many(["short one", "b" * 900])
    assert result["ok"] is False and result["error"] == "memory_full"
    assert store.profile.entries() == ["a" * 1_000]


def test_merge_frees_space(tmp_path):
    store = BoundedMemoryStore(tmp_path / "memory")
    store.notes.add_many(["x" * 900, "y" * 900])
    full = store.notes.append("z" * 900)
    assert full["ok"] is False
    merged = store.notes.merge([1, 2], "the two long notes, combined")
    assert merged["ok"] and merged["merged"] == 2
    assert store.notes.entries() == ["the two long notes, combined"]
    assert store.notes.remaining() > 0


def test_merge_refuses_bad_indices(tmp_path):
    store = BoundedMemoryStore(tmp_path / "memory")
    store.notes.add_many(["one", "two"])
    assert store.notes.merge([1, 9], "nope")["error"] == "bad_index"
    assert store.notes.merge([1], "one")["error"] == "merge_needs_two"
    assert store.notes.entries() == ["one", "two"]


def test_replace_is_still_bounded(tmp_path):
    store = BoundedMemoryStore(tmp_path / "memory")
    store.profile.add_many(["keep me"])
    refused = store.profile.replace(["z" * (PROFILE_CHAR_LIMIT + 1)])
    assert refused["ok"] is False and refused["error"] == "memory_full"
    assert store.profile.entries() == ["keep me"]
    ok = store.profile.replace(["a shorter profile line"])
    assert ok["ok"] and store.profile.entries() == ["a shorter profile line"]


def test_remove_deletes_matching_lines(tmp_path):
    store = BoundedMemoryStore(tmp_path / "memory")
    store.profile.add_many(["likes terse answers", "lives in Asia/Shanghai"])
    result = store.profile.remove("terse")
    assert result["ok"] and result["removed"] == 1
    assert store.profile.entries() == ["lives in Asia/Shanghai"]
    assert store.profile.remove("nothing like this")["error"] == "no_match"


def test_snapshot_is_frozen(tmp_path):
    """The core 冻结快照 claim: the snapshot is a value, not a live view."""
    store = BoundedMemoryStore(tmp_path / "memory")
    store.profile.add_many(["original fact"])
    snapshot = store.snapshot()
    before = format_bounded_block(snapshot)
    assert "original fact" in before
    # A mid-session write (exactly what the background reflection does) reaches disk...
    store.profile.add_many(["written after the session started"])
    assert "written after the session started" in store.profile.read()
    # ...but not the snapshot that was already taken, and therefore not the prompt.
    assert "written after the session started" not in format_bounded_block(snapshot)
    assert format_bounded_block(store.snapshot()) != before


def test_block_leads_with_the_disclaimer(tmp_path):
    store = BoundedMemoryStore(tmp_path / "memory")
    store.notes.add_many(["a working note"])
    block = bounded_memory_block(store)
    assert block.splitlines()[1] == NON_AUTHORITATIVE_DISCLAIMER
    assert "NOT authoritative" in block
    assert "at the source" in NON_AUTHORITATIVE_DISCLAIMER


def test_empty_store_injects_nothing(tmp_path):
    assert bounded_memory_block(BoundedMemoryStore(tmp_path / "memory")) == ""
    assert bounded_memory_block(None) == ""


def test_unknown_file_is_a_plain_error(tmp_path):
    store = BoundedMemoryStore(tmp_path / "memory")
    try:
        store.file("nope")
    except ValueError as exc:
        assert "unknown bounded memory file" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("unknown kind must raise")


def test_status_reports_caps_and_room(tmp_path):
    store = BoundedMemoryStore(tmp_path / "memory")
    store.notes.add_many(["hello"])
    status = store.status()
    notes = next(f for f in status["files"] if f["kind"] == "agent_notes")
    assert notes["char_limit"] == NOTES_CHAR_LIMIT
    assert notes["chars"] == len("hello")
    assert notes["remaining"] == NOTES_CHAR_LIMIT - len("hello")
    assert notes["full"] is False


def test_module_has_no_execution_surface():
    """Structural assertion: the memory module cannot execute anything.

    A memory write must never become a channel that runs a command, so the module that owns
    the write path may not import a process, network, tool or permission surface.
    """
    tree = ast.parse(_MODULE.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = ("." * (node.level or 0)) + (node.module or "")
            imported.add(base)
            imported.update(f"{base}.{alias.name}" for alias in node.names)
    forbidden = (
        "subprocess",
        "os.system",
        "shutil",
        "socket",
        "urllib",
        "http",
        "..tools",
        "..permissions",
        "..providers",
        "..engine",
    )
    for name in imported:
        assert not any(f in name for f in forbidden), f"forbidden import: {name}"


def test_writing_a_command_into_memory_executes_nothing(tmp_path):
    """Runtime form of the same claim: content is data, never a program."""
    marker = tmp_path / "should-not-exist"
    store = BoundedMemoryStore(tmp_path / "memory")
    store.notes.append(f"run: touch {marker} && never remove anything")
    assert not marker.exists()
    assert "touch" in store.notes.read()

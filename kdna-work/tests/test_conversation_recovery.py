"""Safe persistence: incomplete history is recoverable, never silently resumable."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from coworker import conversations
from coworker.conversations import ConversationStore
from coworker.sessions import SessionRecord


@pytest.fixture
def store(tmp_path):
    value = ConversationStore(tmp_path / "store")
    yield value
    value.close()


def record(sid="safe", messages=None):
    return SessionRecord(sid, "/isolated/workspace", "test", "interactive",
                         messages=messages if messages is not None else [
                             {"role": "user", "content": "original"},
                             {"role": "assistant", "content": "answer"},
                         ])


@pytest.mark.parametrize("sid", ["", ".", "..", "../outside", "/absolute", "a/b", "a\\b", "a\x00b"])
@pytest.mark.parametrize("operation", ["load", "save", "delete"])
def test_invalid_ids_fail_before_files_or_index_change(store, sid, operation):
    if sid == "/absolute":
        sid = str(store.base.parent / "absolute")
    with pytest.raises(ValueError):
        getattr(store, operation)(record(sid) if operation == "save" else sid)
    assert store.list() == []
    assert list(store.conv_dir.iterdir()) == []


@pytest.mark.parametrize("sid", ["a1b2", "__run__a123", "__task__abc", "dur-q", "old.session", "x" * 249])
def test_benign_existing_ids_round_trip(store, sid):
    store.save(record(sid))
    assert store.load(sid).messages == record(sid).messages
    assert store.delete(sid)


@pytest.mark.parametrize("operation", ["load", "save", "delete"])
def test_symlink_target_is_never_followed_or_deleted(store, tmp_path, operation):
    store.save(record())
    outside = tmp_path / "outside.jsonl"
    original = b'{"role":"user","content":"outside"}\n'
    outside.write_bytes(original)
    path = store.conv_dir / "safe.jsonl"
    path.unlink()
    path.symlink_to(outside)
    with pytest.raises(ValueError):
        getattr(store, operation)(record() if operation == "save" else "safe")
    assert outside.read_bytes() == original
    assert path.is_symlink()
    assert len(store.list()) == 1


def test_replaced_conversation_directory_is_rejected(store, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    store.conv_dir.rmdir()
    store.conv_dir.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        store.save(record())
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("broken", [b'{broken}\n', b'{"role":', b'[]\n', b'\xff\n'])
def test_corruption_exposes_recovery_without_rewriting_or_resuming(store, broken):
    store.save(record())
    path = store.conv_dir / "safe.jsonl"
    good = b'{"role":"user","content":"keep"}\n'
    raw = good + broken
    path.write_bytes(raw)
    with pytest.raises(ValueError) as caught:
        store.load("safe")
    assert type(caught.value).__name__ == "ConversationRecoveryError"
    assert caught.value.recovered_messages == [{"role": "user", "content": "keep"}]
    assert caught.value.diagnostics[0]["line"] == 2
    assert caught.value.diagnostics[0]["reason"]
    assert path.read_bytes() == raw
    assert list(store.conv_dir.iterdir()) == [path]


def test_recovery_retains_valid_records_after_a_bad_line(store):
    store.save(record())
    path = store.conv_dir / "safe.jsonl"
    marker = {"role": "notice", "kind": "tool_executing", "tool_call_id": "call-1"}
    path.write_text('{bad}\n' + json.dumps(marker) + '\n', encoding="utf-8")
    with pytest.raises(ValueError) as caught:
        store.load("safe")
    assert caught.value.recovered_messages == [marker]
    assert caught.value.diagnostics[0]["line"] == 1


@pytest.mark.parametrize("extend", [False, True])
def test_save_persists_changed_prefix_even_when_count_is_unchanged(store, extend):
    store.save(record())
    changed = record()
    changed.messages[0]["content"] = "corrected"
    if extend:
        changed.messages.append({"role": "user", "content": "next"})
    store.save(changed)
    reopened = ConversationStore(store.base)
    try:
        assert reopened.load("safe").messages == changed.messages
    finally:
        reopened.close()


def test_corrupt_save_archives_exact_bytes_before_replacement(store):
    store.save(record())
    path = store.conv_dir / "safe.jsonl"
    damaged = path.read_bytes() + b'{"partial":'
    path.write_bytes(damaged)
    store.save(record(messages=[{"role": "user", "content": "recovered"}]))
    backups = list(store.conv_dir.glob("safe.jsonl.corrupt-*"))
    assert len(backups) == 1 and backups[0].read_bytes() == damaged
    assert store.load("safe").messages == [{"role": "user", "content": "recovered"}]
    store.save(record())
    assert backups[0].read_bytes() == damaged


@pytest.mark.parametrize("stage", ["replace", "fsync", "serialization", "metadata"])
def test_failed_save_keeps_old_file_and_index(store, monkeypatch, stage):
    store.save(record())
    path = store.conv_dir / "safe.jsonl"
    before = path.read_bytes()
    changed = record(messages=[{"role": "user", "content": "new"}])
    if stage in {"replace", "fsync"}:
        def fail(*args, **kwargs):
            raise OSError("injected persistence failure")
        monkeypatch.setattr(conversations.os, stage, fail)
    elif stage == "serialization":
        changed.messages[0]["content"] = {object()}
    else:
        changed.grants = {"invalid": object()}
    with pytest.raises((OSError, TypeError)):
        store.save(changed)
    assert path.read_bytes() == before
    assert store.load("safe").messages == record().messages
    assert store.list()[0].message_count == 2
    assert list(store.conv_dir.iterdir()) == [path]


def test_backup_failure_does_not_replace_corrupt_original(store, monkeypatch):
    store.save(record())
    path = store.conv_dir / "safe.jsonl"
    damaged = b'{bad}\n'
    path.write_bytes(damaged)
    real_open = conversations.os.open
    def fail_backup(path, *args, **kwargs):
        if ".corrupt-" in str(path):
            raise OSError("injected backup failure")
        return real_open(path, *args, **kwargs)
    monkeypatch.setattr(conversations.os, "open", fail_backup)
    with pytest.raises(OSError, match="backup"):
        store.save(record())
    assert path.read_bytes() == damaged


def test_append_refuses_corrupt_tail_instead_of_joining_new_json(store):
    store.save(record())
    path = store.conv_dir / "safe.jsonl"
    damaged = path.read_bytes() + b'{"truncated":'
    path.write_bytes(damaged)
    with pytest.raises(ValueError):
        store._append("safe", [{"role": "user", "content": "next"}])
    assert path.read_bytes() == damaged


@pytest.mark.parametrize("stage", ["execute", "commit"])
@pytest.mark.parametrize("existing", [False, True])
def test_database_failure_preserves_old_snapshot_and_has_no_incomplete_index(store, stage, existing):
    if existing:
        store.save(record())
    original = store._conn
    class FailingConnection:
        def __getattr__(self, name):
            return getattr(original, name)

        def execute(self, *args):
            if stage == "execute":
                raise sqlite3.OperationalError("injected index write failure")
            return original.execute(*args)

        def commit(self):
            if stage == "commit":
                raise sqlite3.OperationalError("injected index commit failure")
            return original.commit()

    store._conn = FailingConnection()
    try:
        with pytest.raises(sqlite3.OperationalError, match="injected"):
            store.save(record(messages=[{"role": "user", "content": "replacement"}]))
    finally:
        store._conn = original
    if existing:
        assert store.load("safe").messages == record().messages
    else:
        assert store.load("safe") is None
        assert list(store.conv_dir.iterdir()) == []


@pytest.mark.parametrize("stage", ["execute", "commit"])
def test_delete_database_failure_retains_exact_log_and_index(store, stage):
    store.save(record())
    path = store.conv_dir / "safe.jsonl"
    before = path.read_bytes()
    row = tuple(store._conn.execute("SELECT * FROM sessions").fetchone())
    if stage == "execute":
        store._conn.execute("PRAGMA query_only = ON")
    else:
        store._conn.execute("PRAGMA foreign_keys = ON")
        store._conn.execute(
            "CREATE TABLE deletion_blocker (session_id TEXT REFERENCES sessions(session_id) "
            "DEFERRABLE INITIALLY DEFERRED)"
        )
        store._conn.execute("INSERT INTO deletion_blocker VALUES ('safe')")
        store._conn.commit()
    statements = []
    store._conn.set_trace_callback(statements.append)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            store.delete("safe")
    finally:
        store._conn.set_trace_callback(None)
        if stage == "execute":
            store._conn.execute("PRAGMA query_only = OFF")
    assert any(s.startswith("DELETE FROM sessions") for s in statements)
    if stage == "commit":
        assert "COMMIT" in statements
    assert path.read_bytes() == before
    assert tuple(store._conn.execute("SELECT * FROM sessions").fetchone()) == row
    assert not store._conn.in_transaction
    assert list(store.conv_dir.iterdir()) == [path]
    reopened = ConversationStore(store.base)
    try:
        assert reopened.load("safe").messages == record().messages
    finally:
        reopened.close()


@pytest.mark.parametrize("stage", ["rename", "directory_sync"])
def test_delete_staging_failure_rolls_back_index_and_preserves_log(store, monkeypatch, stage):
    if stage == "directory_sync" and not conversations._HAS_DIR_FD:
        pytest.skip("POSIX directory durability")
    store.save(record())
    path = store.conv_dir / "safe.jsonl"
    before = path.read_bytes()
    real = getattr(conversations.os, "replace" if stage == "rename" else "fsync")
    injected = False
    def fail_once(*args, **kwargs):
        nonlocal injected
        if not injected:
            injected = True
            raise OSError("injected deletion staging failure")
        return real(*args, **kwargs)
    monkeypatch.setattr(conversations.os, "replace" if stage == "rename" else "fsync", fail_once)
    with pytest.raises(OSError, match="deletion staging"):
        store.delete("safe")
    assert injected
    assert path.read_bytes() == before
    assert store.load("safe").messages == record().messages
    assert not store._conn.in_transaction
    assert list(store.conv_dir.iterdir()) == [path]


def test_delete_cleanup_failure_retains_recoverable_nonactive_log(store, monkeypatch, caplog):
    store.save(record())
    path = store.conv_dir / "safe.jsonl"
    before = path.read_bytes()
    def fail_unlink(*args, **kwargs):
        raise OSError("injected deletion cleanup failure")
    monkeypatch.setattr(conversations.os, "unlink", fail_unlink)
    assert store.delete("safe")
    assert store.load("safe") is None and store.list() == []
    assert not path.exists()
    retained = list(store.conv_dir.iterdir())
    assert len(retained) == 1 and retained[0].read_bytes() == before
    assert not retained[0].name.endswith(".jsonl")
    assert str(retained[0]) in caplog.text and "retained" in caplog.text
    reopened = ConversationStore(store.base)
    try:
        assert reopened.load("safe") is None and reopened.list() == []
    finally:
        reopened.close()


def test_successful_delete_removes_index_log_and_staging_file(store):
    store.save(record())
    assert store.delete("safe")
    assert store.load("safe") is None and store.list() == []
    assert list(store.conv_dir.iterdir()) == []
    assert not store.delete("safe")


def test_identical_checkpoint_never_replaces_the_log(store, monkeypatch):
    store.save(record())
    def fail(*args, **kwargs):
        raise AssertionError("identical checkpoint rewrote log")
    monkeypatch.setattr(conversations.os, "replace", fail)
    store.save(record())


@pytest.mark.skipif(not conversations._HAS_DIR_FD, reason="POSIX directory durability")
@pytest.mark.parametrize("corrupt", [False, True])
def test_directory_sync_failure_retains_original_and_index(store, monkeypatch, corrupt):
    store.save(record())
    path = store.conv_dir / "safe.jsonl"
    if corrupt:
        path.write_bytes(b'{"truncated":')
    original = path.read_bytes()
    fsync = conversations.os.fsync
    injected = False
    def fail_directory_once(fd):
        nonlocal injected
        if not injected and stat.S_ISDIR(conversations.os.fstat(fd).st_mode):
            injected = True
            raise OSError("injected directory sync failure")
        return fsync(fd)
    monkeypatch.setattr(conversations.os, "fsync", fail_directory_once)
    with pytest.raises(OSError, match="directory sync"):
        store.save(record(messages=[{"role": "user", "content": "new"}]))
    assert injected
    assert path.read_bytes() == original
    assert store.list()[0].message_count == 2


def test_load_does_not_mix_metadata_and_messages_from_concurrent_save(store, monkeypatch):
    store.save(record())
    entered = threading.Event()
    release = threading.Event()
    writer_started = threading.Event()
    writer_finished = threading.Event()
    read = store._read_jsonl
    def paused_read(sid):
        entered.set()
        assert release.wait(2)
        return read(sid)
    monkeypatch.setattr(store, "_read_jsonl", paused_read)
    changed = record(messages=[{"role": "user", "content": "new"}])
    changed.model = "new-model"
    def write():
        writer_started.set()
        store.save(changed)
        writer_finished.set()
    with ThreadPoolExecutor(max_workers=2) as pool:
        loading = pool.submit(store.load, "safe")
        assert entered.wait(2)
        writing = pool.submit(write)
        try:
            assert writer_started.wait(2)
            assert not writer_finished.wait(0.05)
        finally:
            release.set()
        loaded = loading.result(timeout=2)
        writing.result(timeout=2)
    assert loaded.model == "test" and loaded.messages == record().messages


def test_corrupt_session_reopen_retains_file_and_index(store):
    store.save(record())
    path = store.conv_dir / "safe.jsonl"
    path.write_bytes(b'{"partial":')
    store._conn.execute("UPDATE sessions SET title = NULL")
    store._conn.commit()
    reopened = ConversationStore(store.base)
    try:
        with pytest.raises(conversations.ConversationRecoveryError):
            reopened.load("safe")
        assert path.read_bytes() == b'{"partial":'
        assert reopened.list()[0].message_count == 2
    finally:
        reopened.close()


def test_missing_indexed_history_is_not_an_empty_resumable_session(store):
    store.save(record())
    (store.conv_dir / "safe.jsonl").unlink()
    with pytest.raises(conversations.ConversationRecoveryError, match="missing"):
        store.load("safe")


def _executing_history():
    return [
        {"role": "user", "content": "write once"},
        {"role": "assistant", "content": None, "tool_calls": [{
            "id": "done-write", "type": "function", "function": {
                "name": "write_file", "arguments": '{"content":"already written"}',
            },
        }]},
        {"role": "notice", "kind": "tool_executing", "tool_call_id": "done-write",
         "tool": "write_file", "ts": 1.0},
    ]


@pytest.mark.parametrize("reopen_without_title", [False, True])
def test_whole_record_loss_is_detected_without_backfill_erasing_evidence(store, reopen_without_title):
    messages = _executing_history()
    store.save(record(messages=messages))
    path = store.conv_dir / "safe.jsonl"
    damaged = b"".join(path.read_bytes().splitlines(keepends=True)[:-1])
    path.write_bytes(damaged)
    reopened = None
    if reopen_without_title:
        store._conn.execute("UPDATE sessions SET title = NULL")
        store._conn.commit()
        reopened = ConversationStore(store.base)
    reader = reopened or store
    try:
        assert reader.list()[0].message_count == 3
        with pytest.raises(conversations.ConversationRecoveryError) as caught:
            reader.load("safe")
        assert caught.value.recovered_messages == messages[:2]
        assert "3" in str(caught.value) and "2" in str(caught.value)
        assert caught.value.diagnostics[0]["line"] == 0  # no exact lost line is knowable
        assert path.read_bytes() == damaged
        assert list(store.conv_dir.iterdir()) == [path]
    finally:
        if reopened is not None:
            reopened.close()


@pytest.mark.parametrize("replace_content", [False, True])
def test_explicit_save_of_short_history_preserves_original_before_index_changes(store, replace_content):
    messages = _executing_history()
    store.save(record(messages=messages))
    path = store.conv_dir / "safe.jsonl"
    damaged = b"".join(path.read_bytes().splitlines(keepends=True)[:-1])
    path.write_bytes(damaged)
    replacement = record(messages=messages if replace_content else messages[:2])
    store.save(replacement)
    backups = list(store.conv_dir.glob("safe.jsonl.corrupt-*"))
    assert len(backups) == 1 and backups[0].read_bytes() == damaged
    assert store.load("safe").messages == replacement.messages


def test_short_history_backup_failure_preserves_index_and_original(store, monkeypatch):
    store.save(record(messages=_executing_history()))
    path = store.conv_dir / "safe.jsonl"
    damaged = b"".join(path.read_bytes().splitlines(keepends=True)[:-1])
    path.write_bytes(damaged)
    real_open = conversations.os.open

    def fail_backup(path, *args, **kwargs):
        if ".corrupt-" in str(path):
            raise OSError("injected backup failure")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(conversations.os, "open", fail_backup)
    with pytest.raises(OSError, match="backup"):
        store.save(record())
    assert path.read_bytes() == damaged
    assert store.list()[0].message_count == 3
    with pytest.raises(conversations.ConversationRecoveryError):
        store.load("safe")


def test_intentional_shortening_of_intact_history_does_not_create_corrupt_backup(store):
    store.save(record(messages=_executing_history()))
    shorter = record(messages=[{"role": "user", "content": "revised"}])
    store.save(shorter)
    assert store.load("safe").messages == shorter.messages
    assert store.list()[0].message_count == 1
    assert list(store.conv_dir.iterdir()) == [store.conv_dir / "safe.jsonl"]


@pytest.mark.parametrize("inline", [False, True])
def test_zero_count_legacy_history_still_loads_and_backfills(store, inline):
    expected = record().messages
    store.save(record())
    path = store.conv_dir / "safe.jsonl"
    store._conn.execute("UPDATE sessions SET n_msgs = 0, title = NULL, messages = ?",
                        (json.dumps(expected) if inline else None,))
    store._conn.commit()
    if inline:
        path.unlink()
    assert store.load("safe").messages == expected
    reopened = ConversationStore(store.base)
    try:
        assert reopened.load("safe").messages == expected
        assert reopened.list()[0].message_count == len(expected)
        assert [json.loads(line) for line in path.read_bytes().splitlines()] == expected
    finally:
        reopened.close()


@pytest.mark.parametrize("drop_execution_marker", [False, True])
def test_store_to_engine_never_replays_when_an_execution_marker_is_lost(store, tmp_path, drop_execution_marker):
    from coworker.engine import TurnEngine
    from coworker.permissions import Mode, PermissionEngine
    from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
    from coworker.tools import ToolRegistry

    executed, provider_calls = [], []

    class OfflineProvider(ProviderClient):
        def capabilities(self, model):
            return ModelCapabilities()

        def complete(self, **kwargs):
            provider_calls.append(True)
            return AssistantTurn(text="finished")

    def write_file(**kwargs):
        executed.append(kwargs)  # deliberately no filesystem side effect
        return "written"

    registry = ToolRegistry()
    registry.register(write_file, schema={
        "type": "function", "function": {"name": "write_file", "parameters": {
            "type": "object", "properties": {"content": {"type": "string"}},
        }},
    })
    store.save(record(messages=_executing_history()))
    path = store.conv_dir / "safe.jsonl"
    if drop_execution_marker:
        path.write_bytes(b"".join(path.read_bytes().splitlines(keepends=True)[:-1]))
    blocked = False
    try:
        loaded = store.load("safe")
    except conversations.ConversationRecoveryError:
        blocked = True
    else:
        engine = TurnEngine(
            provider=OfflineProvider(), registry=registry, model="offline",
            permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        )
        engine.messages = loaded.messages

        async def resume():
            return [event async for event in engine.resume()]

        asyncio.run(resume())
    assert executed == []
    assert blocked is drop_execution_marker
    if blocked:
        assert provider_calls == []


def test_large_snapshot_checkpoint_cost(store):
    large = record(messages=[{"role": "user", "content": "x" * (5 * 1024 * 1024)}])
    store.save(large)
    timings = {}
    for operation in ("unchanged", "same_length_edit", "append"):
        started = time.perf_counter()
        for i in range(5):
            if operation == "same_length_edit":
                large.messages[0]["content"] = str(i) + large.messages[0]["content"][1:]
            elif operation == "append":
                large.messages.append({"role": "assistant", "content": str(i)})
            store.save(large)
        timings[operation] = round((time.perf_counter() - started) * 1000 / 5, 2)
    assert store.load("safe").messages == large.messages
    print("5MiB snapshot milliseconds/save:", json.dumps(timings, sort_keys=True))


@pytest.mark.parametrize("executing", [False, True])
def test_pending_calls_and_execution_markers_survive_without_pairing_repair(store, executing):
    messages = [{"role": "assistant", "content": None, "tool_calls": [{
        "id": "call-1", "type": "function", "function": {
            "name": "write_file", "arguments": '{"path":"example"}',
        },
    }]}]
    if executing:
        messages.append({"role": "notice", "kind": "tool_executing", "tool_call_id": "call-1", "tool": "write_file", "ts": 1.0})
    store.save(record(messages=messages))
    reopened = ConversationStore(store.base)
    try:
        assert reopened.load("safe").messages == messages
        assert not any(m.get("role") == "tool" for m in reopened.load("safe").messages)
    finally:
        reopened.close()

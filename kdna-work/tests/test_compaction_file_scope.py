"""Public-API regressions for scoped compaction file facts; fully offline.

This file imports only APIs already present at c77f7fc5. Copying it alone to that
baseline must produce behavioral assertion failures, never a missing-new-API
import failure. Engine cases execute the actual registered file tool through
TurnEngine.run; deterministic providers supply history and local summaries.
"""
import asyncio
from copy import deepcopy
import io
import json
from pathlib import Path

import pytest

from coworker.compaction import CompactionState, compacted_block, extract_recent_files, merge_recent_files
from coworker.engine import TurnEngine
from coworker.permissions import Decision, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.tools import ToolRegistry
from coworker.tools.files import file_tools, multiroot_file_tools


class OfflineProvider(ProviderClient):
    def __init__(self, path=None):
        self.main = ([AssistantTurn(tool_calls=[ToolCall(id="read-1", name="read_file", arguments={"path": path})],
                                   finish_reason="tool_calls")] if path is not None else [])
        self.main.append(AssistantTurn(text="The requested local read completed.", finish_reason="stop"))
        self.fail_summary = False
        self.summary_calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        if messages and "compacting an AI coworker" in str(messages[0].get("content", "")):
            self.summary_calls += 1
            callback = getattr(self, "before_summary_result", None)
            if callback is not None:
                callback()
            if self.fail_summary:
                raise RuntimeError("offline summary failure for trim coverage")
            return AssistantTurn(text="## Summary\nRetain the user's rules.", finish_reason="stop")
        return self.main.pop(0) if self.main else AssistantTurn(text="Continue from the saved rules.", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def run(engine, text="continue"):
    async def collect():
        return [event async for event in engine.run(text)]
    return asyncio.run(collect())


def fill_history(engine, start=0):
    # Canonical historical text is a fixture, not a substituted path resolver or
    # a mocked compaction result. The real file read precedes this fixture.
    for i in range(start, start + 24):
        engine.messages.extend([
            {"role": "user", "content": f"Past instruction {i}"},
            {"role": "assistant", "content": f"Past response {i}: " + "x" * 1800},
        ])


def engine_for(root, *, path="inputs/rules.md", kind="multi", roots=None, read=True):
    roots = roots if roots is not None else [{"path": root, "writable": True}]
    registry = ToolRegistry()
    registry.register_all(multiroot_file_tools(roots) if kind == "multi" else file_tools(str(root)))
    provider = OfflineProvider(path if read else None)
    engine = TurnEngine(provider=provider, registry=registry,
                        permissions=PermissionEngine(workspace_root=root, roots=roots),
                        model="offline", max_iterations=8)
    engine.compaction_settings = lambda: {"enabled": False}
    run(engine, "Read the local source file." if read else "Continue the existing task.")
    if read:
        receipts = [m for m in engine.messages if m.get("role") == "tool"]
        assert len(receipts) == 1 and receipts[0].get("_display", {}).get("tool_status") == "ok"
    return engine, provider


def checkpoint(engine, provider, mode="summary", start=0):
    fill_history(engine, start)
    provider.fail_summary = mode == "trim"
    engine.compaction_settings = lambda: {"enabled": True, "cap_tokens": 5000,
                                          "threshold_pct": 0.8, "context_window": 100000}
    run(engine, "Save the continuing task context.")
    state = engine.compaction_state
    assert state is not None and state.trimmed is (mode == "trim")
    return state


def source_file(root, text="AUTHORIZED RULES\nsecond line\n"):
    path = root / "inputs" / "rules.md"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    return path


def call_record(path, *, status="ok", payload="source text", name="read_file", call_id="c1", include_result=True):
    out = [{"role": "assistant", "tool_calls": [{"id": call_id, "type": "function",
             "function": {"name": name, "arguments": json.dumps({"path": str(path)})}}]}]
    if include_result:
        result = {"role": "tool", "tool_call_id": call_id, "content": payload}
        if status is not None:
            result["_display"] = {"tool_status": status}
        out.append(result)
    return out


@pytest.mark.parametrize("kind", ["single", "multi"])
@pytest.mark.parametrize("mode", ["summary", "trim"])
def test_engine_uses_actual_file_root_not_process_or_shell_cwd(tmp_path, monkeypatch, kind, mode):
    root, decoy = tmp_path / "session", tmp_path / "process"
    actual = source_file(root)
    source_file(decoy, "WRONG PROCESS FILE\n")
    monkeypatch.chdir(decoy)
    engine, provider = engine_for(root, kind=kind)
    engine.executor = type("DifferentShell", (), {"cwd": str(decoy)})()
    state = checkpoint(engine, provider, mode)
    entry = next(f for f in state.recent_files if f["path"] == "inputs/rules.md")
    assert entry["exists"] is True and entry["head"].startswith("AUTHORIZED RULES")
    assert entry.get("resolved_path") == str(actual.resolve())
    assert "WRONG PROCESS FILE" not in compacted_block(state)


def test_two_sessions_with_same_relative_name_keep_their_own_file(tmp_path, monkeypatch):
    decoy = tmp_path / "process"
    decoy.mkdir()
    monkeypatch.chdir(decoy)
    first, second = tmp_path / "first", tmp_path / "second"
    source_file(first, "FIRST SESSION\n")
    source_file(second, "SECOND SESSION\n")
    a, ap = engine_for(first)
    b, bp = engine_for(second)
    sa, sb = checkpoint(a, ap), checkpoint(b, bp)
    assert sa.recent_files[0]["head"] == "FIRST SESSION"
    assert sb.recent_files[0]["head"] == "SECOND SESSION"
    assert sa.recent_files[0].get("resolved_path") != sb.recent_files[0].get("resolved_path")


@pytest.mark.parametrize("mode", ["summary", "trim"])
@pytest.mark.parametrize("change", ["changed", "empty", "deleted"])
def test_reloaded_second_compaction_refreshes_the_carried_file(tmp_path, monkeypatch, mode, change):
    root = tmp_path / "session"
    target = source_file(root)
    monkeypatch.chdir(tmp_path)
    engine, provider = engine_for(root)
    first = checkpoint(engine, provider, mode)
    original = deepcopy(engine.messages)
    engine.compaction_state = CompactionState.from_dict(first.as_dict())
    if change == "deleted":
        target.unlink()
    else:
        target.write_text("NEW CURRENT CONTENT\n" if change == "changed" else "", encoding="utf-8")
    second = checkpoint(engine, provider, mode, start=30)
    entry = next(f for f in second.recent_files if f["path"] == "inputs/rules.md")
    assert second.boundary_index > first.boundary_index
    assert engine.messages[:len(original)] == original
    assert entry["exists"] is (change != "deleted")
    assert entry["head"] == ("NEW CURRENT CONTENT" if change == "changed" else "")
    block = compacted_block(second)
    if change == "empty":
        assert "(present; no text excerpt)" in block and "no longer present" not in block


def test_old_bad_relative_snapshot_recovers_only_from_its_host_ok_history(tmp_path, monkeypatch):
    root = tmp_path / "session"
    source_file(root)
    monkeypatch.chdir(tmp_path)
    engine, provider = engine_for(root)
    first = checkpoint(engine, provider)
    old = first.as_dict()
    old["recent_files"] = [{"path": "inputs/rules.md", "exists": False, "head": ""}]
    engine.compaction_state = CompactionState.from_dict(old)
    second = checkpoint(engine, provider, start=30)
    assert second.recent_files[0]["exists"] is True
    assert second.recent_files[0]["head"].startswith("AUTHORIZED RULES")


@pytest.mark.parametrize("failure", ["denied", "refused", "interrupted", "pending", "error", "proposed"])
def test_failed_or_unexecuted_path_never_opens_the_named_file(tmp_path, monkeypatch, failure):
    target = source_file(tmp_path / "session", "MUST NOT BE READ\n")
    opened = []
    original_open = open
    def watch(path, *args, **kwargs):
        if Path(path) == target:
            opened.append(str(path))
        return original_open(path, *args, **kwargs)
    monkeypatch.setattr("builtins.open", watch)
    span = call_record(target, status=failure, include_result=failure != "proposed")
    assert extract_recent_files(span) == []
    assert opened == []


def test_legacy_receipt_without_host_status_does_not_authorize_reread(tmp_path):
    target = source_file(tmp_path / "session", "LEGACY PRIVATE BYTES\n")
    entries = extract_recent_files(call_record(target, status=None))
    assert entries[0]["exists"] is None and entries[0]["head"] == ""


def test_host_ok_document_json_with_error_key_is_still_success(tmp_path):
    target = source_file(tmp_path / "session", '{"error": "this is document content"}\n')
    entries = extract_recent_files(call_record(target, payload=target.read_text()))
    assert entries[0]["exists"] is True
    assert "document content" in entries[0]["head"]


def test_legacy_api_relative_path_without_context_is_unknown(tmp_path, monkeypatch):
    source_file(tmp_path, "CWD IS NOT A SESSION GRANT\n")
    monkeypatch.chdir(tmp_path)
    entry = extract_recent_files(call_record("inputs/rules.md"))[0]
    assert entry["exists"] is None and entry["head"] == ""


@pytest.mark.parametrize("kind", ["missing", "null", "empty"])
def test_persistence_and_rendering_distinguish_unknown_missing_and_empty(kind):
    entry = {"path": "inputs/rules.md", "head": ""}
    if kind == "null": entry["exists"] = None
    if kind == "empty": entry["exists"] = True
    state = CompactionState.from_dict({"boundary_index": 2, "recent_files": [entry]})
    expected = True if kind == "empty" else None
    assert state.recent_files[0]["exists"] is expected
    assert state.as_dict()["recent_files"][0]["exists"] is expected
    block = compacted_block(state)
    assert "no longer present" not in block
    assert ("present; no text excerpt" if kind == "empty" else "state unknown") in block


@pytest.mark.parametrize("change", ["revoke", "symlink_escape"])
def test_current_scope_recheck_prevents_reading_old_authorized_target(tmp_path, monkeypatch, change):
    root, extra, outside = tmp_path / "session", tmp_path / "readonly", tmp_path / "outside"
    root.mkdir()
    target = source_file(extra, "ORIGINAL EXTRA CONTENT\n")
    escaped = source_file(outside, "OUTSIDE SECRET\n")
    roots = [{"path": root, "writable": True}, {"path": extra, "writable": False}]
    engine, provider = engine_for(root, path=str(target), roots=roots)
    if change == "revoke":
        roots.pop()
    else:
        target.unlink()
        target.symlink_to(escaped)
    with pytest.raises(PermissionError):
        engine.registry.execute("read_file", {"path": str(target)})
    opened = []
    original_open = open
    def watch(path, *args, **kwargs):
        if Path(path) in (target, escaped): opened.append(str(path))
        return original_open(path, *args, **kwargs)
    monkeypatch.setattr("builtins.open", watch)
    state = checkpoint(engine, provider)
    entry = next(f for f in state.recent_files if f["path"] == str(target))
    assert entry["exists"] is None and entry["head"] == ""
    assert opened == []


def test_readonly_extra_root_and_absolute_path_use_real_reader_scope(tmp_path, monkeypatch):
    root, extra = tmp_path / "session", tmp_path / "readonly"
    root.mkdir()
    target = source_file(extra, "READONLY SOURCE\n")
    monkeypatch.chdir(tmp_path)
    roots = [{"path": root, "writable": True}, {"path": extra, "writable": False}]
    engine, provider = engine_for(root, path=str(target), roots=roots)
    state = checkpoint(engine, provider)
    assert state.recent_files[0]["head"] == "READONLY SOURCE"


def test_carried_resolved_identity_cannot_switch_to_another_session_file(tmp_path, monkeypatch):
    first, second = tmp_path / "first", tmp_path / "second"
    source_file(first, "FIRST SESSION\n")
    other = source_file(second, "SECOND SESSION PRIVATE\n")
    monkeypatch.chdir(tmp_path)
    a, ap = engine_for(first)
    sa = checkpoint(a, ap)
    b, bp = engine_for(second, read=False)
    fill_history(b)
    b.compaction_state = CompactionState.from_dict(sa.as_dict())
    opened = []
    original_open = open
    def watch(path, *args, **kwargs):
        if Path(path) == other: opened.append(str(path))
        return original_open(path, *args, **kwargs)
    monkeypatch.setattr("builtins.open", watch)
    sb = checkpoint(b, bp, start=30)
    entry = next(f for f in sb.recent_files if f["path"] == "inputs/rules.md")
    assert entry["exists"] is None and entry["head"] == ""
    assert opened == []


def test_file_head_is_read_with_a_bound_and_limit_does_not_probe_discarded_prior(tmp_path, monkeypatch):
    target, discarded = tmp_path / "large.txt", tmp_path / "discarded.txt"
    target.write_text("x" * 500000, encoding="utf-8")
    discarded.write_text("SHOULD NOT BE OPENED", encoding="utf-8")
    reads, opens = [], []
    original_open = open
    class BoundedHandle(io.StringIO):
        def read(self, size=-1):
            reads.append(size)
            assert 0 <= size <= 201, "head probe must not read an unbounded line/file"
            return super().read(size)
        def __next__(self):
            pytest.fail("head probe used unbounded line iteration")
    def watch(path, *args, **kwargs):
        opens.append(str(path))
        return BoundedHandle("x" * 500000) if Path(path) == target else original_open(path, *args, **kwargs)
    monkeypatch.setattr("builtins.open", watch)
    prior = [{"path": str(discarded), "exists": True, "head": "old", "accessed": True}]
    entries = merge_recent_files(prior, call_record(target), limit=1)
    assert len(entries) == 1 and entries[0]["exists"] is True and len(entries[0]["head"]) <= 200
    assert reads == [201] and opens == [str(target)]


@pytest.mark.parametrize("mode", ["summary", "trim"])
@pytest.mark.parametrize("gate", ["envelope", "runtime", "project_validator"])
def test_compaction_rechecks_live_authority_after_the_successful_read(tmp_path, monkeypatch, mode, gate):
    root = tmp_path / "session"
    target = source_file(root, "PREVIOUSLY AUTHORIZED CONTENT\n")
    engine, provider = engine_for(root, path=str(target))
    revoked = False

    def validate():
        if revoked:
            raise RuntimeError("task permit revoked")

    if gate == "runtime":
        engine.runtime_guard = validate
    elif gate == "envelope":
        engine.permissions.engine_envelope = lambda name, args, metadata: (
            Decision(False, "revoked read permit") if revoked and name == "read_file" else None
        )
    else:
        # Existing project-authority fixture pattern: real configure installs the
        # real production envelope, while this inert executor avoids a kernel or
        # shell dependency. This proves the validator funnel, not OS isolation.
        from coworker.project_authority import configure_project_authority

        class InertExecutor:
            def __init__(self, workspace, *, writable_roots, validator, container=None):
                self.workspace, self.validator = workspace, validator
            def check(self):
                self.validator()
            def close(self):
                pass
            def interrupt_now(self):
                pass

        monkeypatch.setattr("coworker.project_authority.ProjectExecutor", InertExecutor)
        configure_project_authority(engine, workspace=root, validator=validate)
        assert engine.runtime_guard is None  # ordinary-project authority lives in its envelope

    def revoke_before_probe():
        nonlocal revoked
        revoked = True

    # Revoke after the turn's entry guard, exactly while the summary is being
    # produced; the disk snapshot afterwards must recheck current authorization.
    provider.before_summary_result = revoke_before_probe
    opened, asked = [], []
    original_open = open
    def watch(path, *args, **kwargs):
        if Path(path) == target:
            opened.append(str(path))
        return original_open(path, *args, **kwargs)
    async def never_approve(*args, **kwargs):
        asked.append(True)
        pytest.fail("mechanical file snapshot must not ask for a new grant")
    engine.approver = never_approve
    monkeypatch.setattr("builtins.open", watch)
    state = checkpoint(engine, provider, mode)
    entry = next(f for f in state.recent_files if f["path"] == str(target))
    assert revoked and entry["exists"] is None and entry["head"] == ""
    assert opened == [] and asked == []


@pytest.mark.parametrize("kind", ["directory", "fifo"])
def test_successful_file_later_becoming_nonregular_is_unknown_without_open(tmp_path, monkeypatch, kind):
    import os
    if kind == "fifo" and not hasattr(os, "mkfifo"):
        pytest.skip("named pipes unavailable on this platform")
    root = tmp_path / "session"
    target = source_file(root)
    engine, provider = engine_for(root, path=str(target))
    target.unlink()
    if kind == "fifo":
        os.mkfifo(target)
    else:
        target.mkdir()
    opened = []
    original_open = open
    def guard(path, *args, **kwargs):
        if Path(path) == target:
            opened.append(str(path))
            pytest.fail("must reject nonregular target before open; never actually read a FIFO")
        return original_open(path, *args, **kwargs)
    monkeypatch.setattr("builtins.open", guard)
    state = checkpoint(engine, provider)
    entry = next(f for f in state.recent_files if f["path"] == str(target))
    assert entry["exists"] is None and entry["head"] == "" and opened == []

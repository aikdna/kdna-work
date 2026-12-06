"""Slice B — multi-root file toolkit + permission scoping + the context injector.

Orphan Cowork sessions own a primary writable scratch dir and may gain additional folders,
each read-only or read-write. These cover the three layers that share the roots list.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from coworker.tools import schema as ai
from coworker.engine import TurnEngine
from coworker.sessions import SessionRecord
from coworker.events import EventType
from coworker.permissions import Decision, Mode, PermissionEngine
from coworker.providers import AssistantTurn, ToolCall
from coworker.roots import RootDir, normalize_roots, render_context
from coworker.tools import ToolRegistry


def _bare_engine(**kw):
    return TurnEngine(
        provider=object(),
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root="/tmp"),
        model="x",
        **kw,
    )


async def _collect(aiter):
    return [e async for e in aiter]


def _roots(tmp_path):
    scratch = tmp_path / "scratch"
    ro = tmp_path / "ro"
    rw = tmp_path / "rw"
    for d in (scratch, ro, rw):
        d.mkdir()
    (ro / "data.txt").write_text("secret", encoding="utf-8")
    return scratch, ro, rw


# -- file toolkit ---------------------------------------------------------------


def test_toolkit_reads_any_root_writes_only_writable(tmp_path):
    scratch, ro, rw = _roots(tmp_path)
    roots = [
        {"path": str(scratch), "writable": True},
        {"path": str(ro), "writable": False},
        {"path": str(rw), "writable": True},
    ]
    tools = {f.__name__: f for f in ai.toolkits.files(roots=roots)}

    # relative path resolves against the primary (scratch)
    assert tools["write_file"]("note.txt", "hi") == "note.txt"
    assert (scratch / "note.txt").read_text() == "hi"
    # read from a read-only root via absolute path
    assert tools["read_file"](str(ro / "data.txt")) == "secret"
    # write into a writable non-primary root via absolute path
    tools["write_file"](str(rw / "added.txt"), "x")
    assert (rw / "added.txt").read_text() == "x"
    # write into a read-only root is refused
    with pytest.raises(PermissionError):
        tools["write_file"](str(ro / "nope.txt"), "x")
    # escaping every root is refused
    with pytest.raises(PermissionError):
        tools["read_file"]("/etc/hosts")


def test_toolkit_runtime_added_root_is_seen_live(tmp_path):
    scratch, ro, rw = _roots(tmp_path)
    shared = normalize_roots([RootDir(path=scratch, writable=True)])
    tools = {f.__name__: f for f in ai.toolkits.files(roots=shared)}
    # initially the ro dir is out of bounds
    with pytest.raises(PermissionError):
        tools["read_file"](str(ro / "data.txt"))
    # add it at runtime by mutating the shared list in place
    shared.append(RootDir(path=ro, writable=False))
    assert tools["read_file"](str(ro / "data.txt")) == "secret"


# -- permission engine ----------------------------------------------------------


def _meta(reg, name):
    return reg.get(name).metadata


def test_permissions_write_blocked_in_readonly_root(tmp_path):
    scratch, ro, rw = _roots(tmp_path)
    reg = ToolRegistry()
    reg.register_all(
        ai.toolkits.files(roots=[{"path": str(scratch), "writable": True}])
    )
    eng = PermissionEngine(
        workspace_root=scratch,
        roots=[
            {"path": str(scratch), "writable": True},
            {"path": str(ro), "writable": False},
        ],
    )
    # write to the read-only root -> denied outright (not even an approval prompt)
    d = eng.evaluate(
        "write_file",
        {"path": str(ro / "x.txt"), "content": "x"},
        _meta(reg, "write_file"),
    )
    assert not d.allowed and not d.needs_user
    # write to the writable scratch -> needs approval (interactive), not denied
    d = eng.evaluate(
        "write_file", {"path": "x.txt", "content": "x"}, _meta(reg, "write_file")
    )
    assert not d.allowed and d.needs_user


# -- context injector -----------------------------------------------------------


def test_render_context_marks_primary_and_access(tmp_path):
    scratch, ro, _ = _roots(tmp_path)
    text = render_context(
        normalize_roots(
            [
                RootDir(path=scratch, writable=True),
                RootDir(path=ro, writable=False),
            ]
        )
    )
    assert "read-write" in text and "read-only" in text
    assert "primary" in text.lower()
    assert str(scratch.resolve()) in text


def test_outbound_messages_puts_context_after_the_cached_prefix():
    """阶段 15-A: the ephemeral block is its OWN message and it is LAST — i.e. after the part
    of the feed the provider can already have cached. Folding it into the latest user message
    (the pre-15-A shape) re-wrote the previous turn's whole prefix on every turn."""
    from coworker.engine import split_cache_prefix

    eng = TurnEngine(
        provider=object(),
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root="/tmp"),
        model="x",
        messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
            {"role": "user", "content": "do it"},
        ],
        context_provider=lambda: "DIRS",
    )
    out = eng._outbound_messages()
    # ephemeral: the persisted history is untouched
    assert eng.messages[-1]["content"] == "do it"
    # the block is a standalone trailing message; no canonical message is modified
    assert out[-1] == {"role": "user", "content": "<system-context>\nDIRS\n</system-context>"}
    assert [m["content"] for m in out[:-1]] == ["sys", "hello", "hi", "do it"]
    # …and that trailing message is exactly the boundary `split_cache_prefix` names
    stable, tail = split_cache_prefix(out)
    assert stable == out[:-1]
    assert tail == [out[-1]]


def test_outbound_messages_noop_without_provider():
    eng = TurnEngine(
        provider=object(),
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root="/tmp"),
        model="x",
        messages=[{"role": "user", "content": "hello"}],
    )
    # No context provider → no `<system-context>` block appended (content unchanged). The list is
    # now always a fresh copy (the `source` strip is unconditional), so compare by value not identity.
    out = eng._outbound_messages()
    assert out == eng.messages
    assert out[-1]["content"] == "hello"


# -- Slice C: add/remove session folders (RO/RW) + persistence ------------------


def _cowork_manager(tmp_path):
    from coworker.providers import ModelCapabilities, ProviderClient
    from coworker.server import SessionManager

    class _Provider(ProviderClient):
        def complete(self, *, model, messages, tools=None, **s):
            return AssistantTurn(text="", finish_reason="stop")

        def capabilities(self, model):
            return ModelCapabilities()

    mgr = SessionManager(data_dir=tmp_path / "data", provider=_Provider())
    mgr._prefs["scratch_base"] = str(tmp_path / "scratchbase")
    return mgr


def test_add_and_remove_roots_live_and_persisted(tmp_path):
    mgr = _cowork_manager(tmp_path)
    workspace = tmp_path / "workspace"
    rw = tmp_path / "shared_rw"
    ro = tmp_path / "shared_ro"
    workspace.mkdir()
    rw.mkdir()
    ro.mkdir()
    sid = "sessC"
    engine = mgr.get_engine(sid, agent="cowork")
    assert engine is not None

    # base mode to start: the auto scratch is hidden from the Space section
    roots = mgr.get_roots(sid)
    assert roots == []

    # The first writable folder can be the workspace. The later folders are grants.
    mgr.add_root(sid, str(workspace), writable=True)
    mgr.add_root(sid, str(rw), writable=True)
    mgr.add_root(sid, str(ro), writable=False)
    assert {r.path for r in engine.roots} == {workspace.resolve(), rw.resolve(), ro.resolve()}
    assert engine.roots[0].path == workspace.resolve()
    by_path = {r["path"]: r for r in mgr.get_roots(sid)}
    assert by_path[str(workspace.resolve())]["writable"] is True
    assert by_path[str(workspace.resolve())]["primary"] is True
    assert by_path[str(rw.resolve())]["writable"] is True
    assert by_path[str(ro.resolve())]["writable"] is False

    # the permission engine now allows writes into the rw folder and the workspace, but
    # not the read-only extra
    assert mgr.get_engine(sid).permissions._under_writable_root(str(rw / "x.txt"))
    assert mgr.get_engine(sid).permissions._under_writable_root(str(workspace / "x.txt"))
    assert not mgr.get_engine(sid).permissions._under_writable_root(str(ro / "x.txt"))

    # removing the WORKSPACE promotes the first extra (rw) to workspace
    mgr.remove_root(sid, str(workspace))
    assert workspace.resolve() not in {r.path for r in engine.roots}
    assert engine.roots[0].path == rw.resolve()
    assert ro.resolve() in {r.path for r in engine.roots}  # still an extra

    # ...and removing the last folder returns the session to base space. All of this is
    # PRE-context (the engine's seed message is never persisted until a turn runs).
    mgr.remove_root(sid, str(rw))
    assert engine.roots[0].path == Path(mgr._provision_scratch(sid)).resolve()
    assert not mgr.get_engine(sid).permissions._under_writable_root(str(ro / "x.txt"))
    assert mgr.get_roots(sid)[0]["primary"] is False
    mgr.remove_root(sid, str(ro))
    assert mgr.get_roots(sid) == []

    # Re-specify, persist (as a turn would) and reload in a fresh manager → the folder
    # survives, and the conversation now HAS context: removal is locked.
    mgr.add_root(sid, str(rw), writable=True)
    mgr.save(sid, engine)
    mgr2 = _cowork_manager(tmp_path)
    persisted = {r["path"]: r for r in mgr2.get_roots(sid)}
    assert (
        str(rw.resolve()) in persisted
        and persisted[str(rw.resolve())]["writable"] is True
        and persisted[str(rw.resolve())]["primary"] is True
    )
    assert str(ro.resolve()) not in persisted
    rm = mgr2.remove_root(sid, str(rw))
    assert rm["ok"] is False and "context" in rm["error"]


@pytest.mark.parametrize("live", [False, True])
def test_first_read_only_folder_keeps_default_workspace(tmp_path, live):
    from coworker.server.app import create_app

    mgr = _cowork_manager(tmp_path)
    shared = tmp_path / "shared"
    shared.mkdir()
    sid = "fresh-session"
    if live:
        mgr.get_engine(sid, agent="cowork")
    assert mgr.session_store.load(sid) is None
    path = f"/v1/sessions/{sid}/roots"
    client = TestClient(create_app(mgr))
    response = client.post(path, json={"path": str(shared), "writable": False})
    assert response.status_code == 200 and response.json()["ok"] is True
    [root] = response.json()["roots"]
    assert (root["path"], root["writable"], root["primary"]) == (str(shared.resolve()), False, False)
    assert client.get(path).json()["roots"] == [root]

    # Restoring the session keeps both the grant and the writable default workspace.
    mgr2 = _cowork_manager(tmp_path)
    assert mgr2.get_roots(sid) == [root]
    record = mgr2.session_store.load(sid)
    assert record is not None and record.agent == "cowork"
    assert Path(record.workspace).resolve() == mgr2._provisioned_scratch(sid)
    assert not mgr2.get_engine(sid, agent="cowork").permissions._under_writable_root(str(shared / "new.txt"))

    # Toggling an existing grant before the first message changes its access only.
    toggled = client.post(path, json={"path": str(shared), "writable": True}).json()
    assert toggled["roots"] == [{**root, "writable": True}]
    assert Path(mgr.session_store.load(sid).workspace).resolve() == mgr._provisioned_scratch(sid)


def test_removing_persisted_workspace_keeps_read_only_extra(tmp_path):
    mgr = _cowork_manager(tmp_path)
    workspace, shared = tmp_path / "workspace", tmp_path / "shared"
    workspace.mkdir()
    shared.mkdir()
    sid = "restore-then-remove"
    assert mgr.add_root(sid, str(workspace), writable=True)["ok"]
    assert mgr.add_root(sid, str(shared), writable=False)["ok"]

    restored = _cowork_manager(tmp_path)
    result = restored.remove_root(sid, str(workspace))
    [root] = result["roots"]
    assert result["ok"] and (root["path"], root["primary"], root["writable"]) == (str(shared), False, False)
    assert Path(restored.session_store.load(sid).workspace).resolve() == restored._provisioned_scratch(sid)


def test_context_locks_removal_and_freezes_the_workspace(tmp_path):
    """Once the conversation has messages (context exists): folders can't be removed, and
    adding a folder only EXTENDS the context — it never hijacks the workspace (owner
    decision 2026-08-08: folders are the project choice at creation; mid-conversation
    they are access grants only)."""
    mgr = _cowork_manager(tmp_path)
    a = tmp_path / "proj_a"
    b = tmp_path / "proj_b"
    a.mkdir()
    b.mkdir()

    # Pre-context: the first folder becomes the workspace.
    sid = "sess-context"
    r = mgr.add_root(sid, str(a), writable=True)
    assert r["roots"][0]["path"] == str(a.resolve())

    # "A turn happened": persist a record with messages.
    mgr.session_store.save(
        SessionRecord(
            session_id=sid,
            workspace=str(a.resolve()),
            model="m",
            mode="interactive",
            messages=[{"role": "user", "content": "hi"}],
        )
    )

    # Removal is now rejected.
    rm = mgr.remove_root(sid, str(a))
    assert rm["ok"] is False
    assert "context" in rm["error"]

    # Adding another folder mid-conversation extends the context WITHOUT moving the
    # workspace: a stays primary/workspace, b joins as a peer extra.
    r = mgr.add_root(sid, str(b), writable=False)
    by_path = {x["path"]: x for x in r["roots"]}
    assert by_path[str(a.resolve())]["primary"] is True
    assert by_path[str(b.resolve())]["primary"] is False
    assert mgr.session_store.load(sid).workspace == str(a.resolve())

    # The workspace is always read-write: a toggle aimed at it is a no-op (no duplicate
    # extra row, no read-only workspace that would break artifact writes).
    r = mgr.add_root(sid, str(a), writable=False)
    assert [x["path"] for x in r["roots"]].count(str(a.resolve())) == 1
    assert {x["path"]: x for x in r["roots"]}[str(a.resolve())]["writable"] is True


def test_post_context_default_space_engine_hides_scratch_from_roots(tmp_path):
    """A running engine whose workspace is still the auto scratch (default space) must not
    surface the raw session dir in get_roots — the GUI renders the default space row for
    it. Only user-added extras come back (engine branch mirrors the record branch)."""
    mgr = _cowork_manager(tmp_path)
    extra = tmp_path / "extra"
    extra.mkdir()
    sid = "sess-engine-base"
    engine = mgr.get_engine(sid, agent="cowork")
    # Base mode: scratch is the only engine root → hidden.
    assert mgr.get_roots(sid) == []
    # A turn happened → context.
    mgr.session_store.save(
        SessionRecord(
            session_id=sid,
            workspace=str(Path(mgr._provision_scratch(sid))),
            model="m",
            mode="interactive",
            messages=[{"role": "user", "content": "hi"}],
        )
    )
    # Mid-conversation add → extra only; the scratch root stays out of the response.
    r = mgr.add_root(sid, str(extra), writable=False)
    assert [x["path"] for x in r["roots"]] == [str(extra.resolve())]
    assert not any(x["primary"] for x in r["roots"])  # workspace = default space, not shown
    assert mgr.session_store.load(sid).workspace == str(Path(mgr._provision_scratch(sid)))


# -- Slice D: request_directory (interactive grant) ----------------------------


def test_request_directory_emits_prompt_and_returns_grant():
    captured = {}

    async def requester(args, tool_call_id=None):
        captured.update(args)
        return {"granted": True, "path": "/tmp/granted", "writable": True}

    eng = _bare_engine(directory_requester=requester)
    tc = ToolCall(
        id="c1",
        name="request_directory",
        arguments={
            "reason": "need the report",
            "path": "/tmp/granted",
            "writable": True,
        },
    )
    events = asyncio.run(_collect(eng._handle_directory_request(tc)))

    kinds = [e.type for e in events]
    assert EventType.DIRECTORY_REQUESTED in kinds
    prompt = next(e for e in events if e.type == EventType.DIRECTORY_REQUESTED)
    assert (
        prompt.data["reason"] == "need the report" and prompt.data["writable"] is True
    )
    finished = next(e for e in events if e.type == EventType.TOOL_FINISHED)
    assert finished.data["status"] == "ok"
    assert captured["reason"] == "need the report"  # the requester saw the agent's args
    # the tool result the model sees reflects the grant
    assert '"granted": true' in eng.messages[-1]["content"]


def test_request_directory_denied_returns_denied_status():
    async def requester(_args, tool_call_id=None):
        return {"granted": False, "reason": "user declined"}

    eng = _bare_engine(directory_requester=requester)
    tc = ToolCall(id="c1", name="request_directory", arguments={"reason": "x"})
    events = asyncio.run(_collect(eng._handle_directory_request(tc)))
    assert (
        next(e for e in events if e.type == EventType.TOOL_FINISHED).data["status"]
        == "denied"
    )


def test_request_directory_without_requester_is_safe_noop():
    eng = _bare_engine()  # no requester (e.g. headless)
    tc = ToolCall(id="c1", name="request_directory", arguments={"reason": "x"})
    events = asyncio.run(_collect(eng._handle_directory_request(tc)))
    # no prompt is emitted, and the tool reports it isn't available
    assert EventType.DIRECTORY_REQUESTED not in [e.type for e in events]
    assert (
        next(e for e in events if e.type == EventType.TOOL_FINISHED).data["status"]
        == "denied"
    )

"""WF-22 — one folder, one decision (Owner 2026-09-25, highest priority).

Owner measured the old behaviour and it was the opposite of the product's promise: naming a folder
the session could not touch, then creating one file inside it, cost five authorisations plus one
question (folder → three-way question → `mkdir` → write → self-check → one more after the
self-check command failed). The grant the person gives on the directory card *is* the scope
decision, so these tests pin that it now answers the approval question for that folder — writes
inside it and read-only (or contained-creator) commands that name it — while nothing else moves:
outside the folder, interpreters, redirection, deletion and read-only modes all still ask/refuse.

The two `old behaviour` cases are the negative force: with the hook off, the very same calls ask
a person (so the regression is red on the pre-WF-22 engine, not just green on the new one).
"""
from pathlib import Path

import pytest

from coworker.directory_authority import configure_directory_authority
from coworker.permissions import Mode, PermissionEngine
from coworker.tools.local_sandbox import sandbox_available
from test_assistant_runtime import setup  # noqa: F401  (pytest fixture, by name)


def engine(tmp_path, *, granted=True):
    scratch = tmp_path / "scratch"
    folder = tmp_path / "experiment"
    scratch.mkdir()
    folder.mkdir()
    eng = PermissionEngine(
        workspace_root=scratch,
        mode=Mode.INTERACTIVE,
        roots=[{"path": str(scratch), "writable": True},
               {"path": str(folder), "writable": True}],
    )
    if granted:
        assert configure_directory_authority(eng, granted=[{"path": str(folder), "writable": True}])
    return eng, folder, scratch


def test_a_write_inside_the_granted_folder_stops_asking(tmp_path):
    eng, folder, _ = engine(tmp_path)
    verdict = eng.evaluate("write_file", {"path": str(folder / "note.md"), "content": "hi"})
    assert verdict.allowed and verdict.rung.startswith("directory:")
    assert str(folder) in verdict.rule


def test_the_owners_command_shape_is_one_segment_after_another(tmp_path):
    """`mkdir -p <folder>/sub && ls -la <folder>/sub` — the exact shape that used to ask twice."""
    eng, folder, _ = engine(tmp_path)
    verdict = eng.evaluate(
        "run_shell", {"command": f"mkdir -p {folder}/sub && ls -la {folder}/sub"}
    )
    assert verdict.allowed and verdict.rung.startswith("directory:")


def test_read_only_commands_that_name_the_folder_do_not_ask(tmp_path):
    eng, folder, _ = engine(tmp_path)
    for command in (f"wc -l {folder}/note.md", f"cat {folder}/note.md",
                    f"od -c {folder}/note.md", f"grep -n todo {folder}/note.md",
                    f"cat -A {folder}/note.md; wc -l {folder}/note.md"):
        verdict = eng.evaluate("run_shell", {"command": command})
        assert verdict.allowed, command


def test_old_behaviour_the_same_calls_asked_a_person(tmp_path):
    """Negative force: the pre-WF-22 engine had no folder hook, so all of these parked."""
    eng, folder, _ = engine(tmp_path, granted=False)
    assert eng.evaluate("write_file", {"path": str(folder / "note.md"), "content": "hi"}).needs_user
    assert eng.evaluate(
        "run_shell", {"command": f"mkdir -p {folder}/sub && ls -la {folder}/sub"}
    ).needs_user
    assert eng.evaluate("run_shell", {"command": f"cat {folder}/note.md"}).needs_user


def test_outside_the_grant_still_asks(tmp_path):
    eng, folder, scratch = engine(tmp_path)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    assert eng.evaluate("write_file", {"path": str(outside / "x.md"), "content": "hi"}).allowed is False
    assert eng.evaluate("run_shell", {"command": f"cat {outside}/x.md"}).needs_user
    assert eng.evaluate("run_shell", {"command": f"cat {scratch}/notes.md"}).needs_user
    assert eng.evaluate("run_shell", {"command": f"cat {folder}/a.md > {outside}/b.md"}).needs_user


def test_interpreters_deletion_and_bare_writes_still_ask(tmp_path):
    eng, folder, _ = engine(tmp_path)
    asks = (
        f"python3 -c 'open(\"{folder}/x\",\"w\")'",
        f"sh -c 'ls {folder}'",
        f"rm -rf {folder}/sub",
        f"find {folder} -delete",
        "mkdir sub",
        f"cat {folder}/a.md | tee {folder}/b.md",
        f"cp {folder}/a.md /tmp/leak.md",
    )
    for command in asks:
        verdict = eng.evaluate("run_shell", {"command": command})
        assert not verdict.allowed and verdict.needs_user, command


def test_read_only_modes_are_untouched(tmp_path):
    eng, folder, _ = engine(tmp_path)
    eng.mode = Mode.PLAN
    verdict = eng.evaluate("write_file", {"path": str(folder / "note.md"), "content": "hi"})
    assert not verdict.allowed and not verdict.needs_user


def test_the_live_engine_learns_a_folder_the_user_just_granted(setup, tmp_path):
    """The wiring, not just the rule: answering a directory card must reach the running engine.

    This is the journey that produced WF-22 — the folder card is answered, and then every write
    and every command inside that folder asked again. `add_root()` is the call the directory
    requester makes with the person's answer, so the live engine has to learn the grant there and
    then, without waiting for a rebuild.
    """
    from test_assistant_project_tools import main

    s = setup
    sid, engine = main(s)
    record = s.manager.session_store.load(sid)
    record.messages = [{"role": "user", "content": "看一下我那个实验目录"}]
    s.manager.session_store.save(record)   # the card is answered mid-conversation, not before it
    granted = tmp_path / "experiment"
    granted.mkdir()
    assert s.manager.add_root(sid, str(granted), True)["ok"]
    assert engine.permissions.directory_authority is not None
    verdict = engine.permissions.evaluate(
        "write_file", {"path": str(granted / "note.md"), "content": "one line"}
    )
    assert verdict.allowed and verdict.rung.startswith("directory:")
    still_asks = engine.permissions.evaluate(
        "run_shell", {"command": f"python3 -c 'open(\"{granted}/x\",\"w\")'"}
    )
    assert not still_asks.allowed and still_asks.needs_user


@pytest.mark.skipif(not sandbox_available(), reason="needs the macOS sandbox tool")
def test_a_folder_granted_mid_conversation_is_usable_without_a_restart(setup, tmp_path):
    """WF-32 — the live journey, at the manager's own seam: grant, then run, no restart.

    The journey's literal steps: a folder is granted while the conversation is running, then the
    very next commands inside it (`ls -la`, `cat`) must exit 0. Before the fix the grant reached
    only the permission engine's list, not the sandbox profile that was already built, so both
    commands exited 1 with `Operation not permitted` until the backend was restarted. A folder
    that was never granted must keep failing — the fix must not widen the sandbox in general.
    """
    from test_assistant_project_tools import main

    s = setup
    sid, engine = main(s)
    record = s.manager.session_store.load(sid)
    record.messages = [{"role": "user", "content": "看一下我那个实验目录"}]
    s.manager.session_store.save(record)   # the card is answered mid-conversation, not before it
    granted = tmp_path / "experiment"
    neighbour = tmp_path / "elsewhere"
    for folder in (granted, neighbour):
        folder.mkdir()
    (granted / "note.txt").write_text("one line")
    (neighbour / "private.txt").write_text("not granted")

    executor = engine.executor
    assert executor is not None
    if not getattr(executor.backend_decision, "sandboxed_local", False):
        pytest.skip("this host's session backend is not the macOS sandbox")

    before = executor.run(f"ls -la {granted}")
    assert before["exit_code"] != 0, before

    assert s.manager.add_root(sid, str(granted), True)["ok"]

    listed = executor.run(f"ls -la {granted}")          # the same command, no restart in between
    assert listed["exit_code"] == 0, listed
    read = executor.run(f"cat {granted}/note.txt")
    assert read["exit_code"] == 0, read
    assert "one line" in read["output"]
    # Not widened: a folder nobody granted is still outside the profile.
    still_denied = executor.run(f"ls -la {neighbour}")
    assert still_denied["exit_code"] != 0, still_denied

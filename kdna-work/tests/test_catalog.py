"""Phase 0 gate — the vetted tool catalog.

Asserts capabilities register, ``expand`` reproduces the Code and Cowork toolsets exactly
(the equivalence net for the build_tools refactor), context prerequisites are honored
(no shell without an executor, no files without a workspace), and the Code/Cowork file-tool
distinction (single-root numbered reader vs multi-root) is preserved."""

from __future__ import annotations

import asyncio
import importlib
import subprocess

import pytest

from coworker.agents.base import AgentContext
from coworker.agents.code import CODE_CAPABILITIES, code_agent
from coworker.agents.cowork import COWORK_CAPABILITIES, cowork_agent
from coworker.catalog import CATALOG, capability, expand, risk_summary
from coworker.events import EventType
from coworker.providers import AssistantTurn, ToolCall
from coworker.risk import RiskClass
from coworker.server.manager import SessionManager
from coworker.tools.todo import TodoList
from coworker.workspace_snapshot import build_safe_git_env
from test_engine import ScriptedProvider

# Expected toolset for each surface — the frozen equivalence contract for the refactor.
CODE_TOOLS = {
    "list_files",
    "write_file",
    "apply_unified_diff",
    "apply_patch",
    "replace_in_file",
    "read_file",  # numbered/windowed (single-root)
    "find_symbol",  # 第 209 件加的那一件（on-demand symbol lookup，只读）
    "office_document",
    "git_status",
    "git_diff",
    "git_log",
    "grep",
    "run_shell",
    "shell_task_output",
    "shell_task_kill",
    "todo_write",
}
COWORK_TOOLS = {
    "list_files",
    "read_file",  # aisuite (multi-root)
    "read_file_lines",
    "write_file",
    "apply_unified_diff",
    "apply_patch",
    "replace_in_file",
    "find_symbol",  # 第 209 件加的那一件（on-demand symbol lookup，只读）
    "office_document",
    "grep",
    "run_shell",
    "shell_task_output",
    "shell_task_kill",
    "todo_write",
}


def _names(tools) -> set:
    return {getattr(t, "__name__", "") for t in tools}


def _full_context(tmp_path) -> AgentContext:
    return AgentContext(workspace=tmp_path, executor=object(), todo=TodoList())


def test_catalog_registers_expected_ids():
    assert {"code_files", "files", "git", "search", "shell", "todo"} <= set(CATALOG)
    for cap in CATALOG.values():
        assert cap.id and cap.name and callable(cap.build)


def test_expand_code_matches_expected(tmp_path):
    tools = expand(CODE_CAPABILITIES, _full_context(tmp_path))
    assert _names(tools) == CODE_TOOLS


def test_expand_cowork_matches_expected(tmp_path):
    tools = expand(COWORK_CAPABILITIES, _full_context(tmp_path))
    assert _names(tools) == COWORK_TOOLS


def test_agents_use_catalog(tmp_path):
    # The agent factories build through the catalog now — same result as direct expand.
    ctx = _full_context(tmp_path)
    assert _names(code_agent().build_tools(ctx)) == CODE_TOOLS
    assert _names(cowork_agent().build_tools(ctx)) == COWORK_TOOLS


def _git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
         "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", *args],
        env=build_safe_git_env(), capture_output=True, text=True, check=True, timeout=5,
    )


@pytest.fixture
def dirty_git_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _git(workspace, "init", "--quiet")
    target = workspace / "brief.txt"
    target.write_text("First line\nOriginal line\nLast line\n", encoding="utf-8")
    _git(workspace, "add", "brief.txt")
    _git(workspace, "commit", "--quiet", "-m", "initial fixture")
    target.write_text("First line\nStaged line\nLast line\n", encoding="utf-8")
    _git(workspace, "add", "brief.txt")
    target.write_text("First line\nCurrent line\nLast line\n", encoding="utf-8")
    return workspace


def test_cowork_reads_real_git_lines_through_ordinary_engine(dirty_git_workspace, tmp_path, monkeypatch):
    workspace = dirty_git_workspace
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    provider = ScriptedProvider([
        AssistantTurn(tool_calls=[
            ToolCall(id="staged", name="git_diff", arguments={"path": "brief.txt", "staged": True}),
            ToolCall(id="unstaged", name="git_diff", arguments={"path": "brief.txt"}),
            ToolCall(id="status", name="git_status"),
        ]),
        AssistantTurn(text="Compared the staged and working changes."),
    ])
    manager = SessionManager(workspace=workspace, data_dir=state, provider=provider, model="local:fixture")
    engine = manager.get_engine("git-read", agent="cowork", workspace=str(workspace))
    assert {"git_diff", "git_status"} <= set(engine.registry.names())
    assert "git_log" not in engine.registry.names()
    assert "git_diff" in engine._outbound_messages()[0]["content"]

    async def run():
        return [event async for event in engine.run("Read the staged and working diff in this Git project.")]

    index_before = (workspace / ".git" / "index").read_bytes()
    events = asyncio.run(run())
    assert not any(event.type is EventType.PERMISSION_REQUIRED for event in events)
    results = {event.data["tool_call_id"]: event.data for event in events if event.type is EventType.TOOL_FINISHED}
    assert all(result["status"] == "ok" for result in results.values())
    assert "staged" in results and "unstaged" in results and "status" in results
    tool_messages = {message["tool_call_id"]: message["content"]
                     for message in engine.messages if message["role"] == "tool"}
    assert "-Original line" in tool_messages["staged"] and "+Staged line" in tool_messages["staged"]
    assert "-Staged line" in tool_messages["unstaged"] and "+Current line" in tool_messages["unstaged"]
    assert "MM brief.txt" in tool_messages["status"]
    assert (workspace / ".git" / "index").read_bytes() == index_before


def test_cowork_git_tools_remain_bound_to_the_live_primary_root(dirty_git_workspace, tmp_path):
    workspace = dirty_git_workspace
    sibling = tmp_path / "neighbor.txt"
    sibling.write_text("Outside the selected Git project", encoding="utf-8")
    (workspace / "link.txt").symlink_to(sibling)
    roots = [{"path": workspace, "writable": False}]
    context = AgentContext(workspace=workspace, roots=roots)
    tools = {tool.__name__: tool for tool in cowork_agent().build_tools(context)}
    assert {"git_diff", "git_status"} <= tools.keys()
    for path in (str(sibling), "../neighbor.txt", "link.txt"):
        assert "error" in tools["git_diff"](path=path)
    assert "Current line" in tools["git_diff"](path="brief.txt")["stdout"]
    assert tools["git_diff"](path=":(glob)*")["stdout"] == ""
    roots.clear()
    assert "error" in tools["git_diff"](path="brief.txt")
    assert "error" in tools["git_status"]()


def test_cowork_git_diff_neutralizes_repo_configuration(dirty_git_workspace, tmp_path, monkeypatch):
    workspace = dirty_git_workspace
    sibling = tmp_path / "neighbor"
    sibling.mkdir()
    (sibling / "brief.txt").write_text("Outside checkout sentinel", encoding="utf-8")
    (workspace / ".gitattributes").write_text("brief.txt diff=fixture filter=fixture\n", encoding="utf-8")
    _git(workspace, "branch", "config")
    _git(workspace, "config", "diff.fixture.textconv", "/no-such-work-fixture-driver")
    _git(workspace, "config", "diff.fixture.command", "/no-such-work-fixture-driver")
    _git(workspace, "config", "diff.external", "/no-such-work-fixture-driver")
    _git(workspace, "config", "filter.fixture.clean", "/no-such-work-fixture-driver")
    _git(workspace, "config", "filter.fixture.required", "true")
    _git(workspace, "config", "core.fsmonitor", "/no-such-work-fixture-driver")
    _git(workspace, "config", "core.worktree", str(sibling))
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", "/no-such-work-fixture-driver")
    monkeypatch.setenv("GIT_WORK_TREE", str(sibling))
    tools = {tool.__name__: tool for tool in cowork_agent().build_tools(AgentContext(workspace=workspace))}
    result = tools["git_diff"](path="brief.txt")
    assert result["exit_code"] == 0
    assert "+Current line" in result["stdout"]
    assert "Outside checkout sentinel" not in result["stdout"]


def test_cowork_git_tools_do_not_attach_to_a_parent_or_external_git_dir(dirty_git_workspace, tmp_path):
    subdirectory = dirty_git_workspace / "segment"
    subdirectory.mkdir()
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / ".git").write_text(f"gitdir: {dirty_git_workspace / '.git'}\n", encoding="utf-8")
    ungranted = AgentContext(workspace=dirty_git_workspace, roots=[{"path": subdirectory, "writable": True}])
    for context in (AgentContext(workspace=subdirectory), AgentContext(workspace=linked), ungranted):
        assert {"git_status", "git_diff"}.isdisjoint(_names(cowork_agent().build_tools(context)))


@pytest.mark.parametrize("metadata", ["include", "alternates", "symlink", "promisor"])
def test_work_git_refuses_redirected_metadata_before_opening_the_diff(
    dirty_git_workspace, tmp_path, monkeypatch, metadata,
):
    workspace = dirty_git_workspace
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "settings").write_text("[diff]\n external = fixture\n", encoding="utf-8")
    tools = {tool.__name__: tool for tool in cowork_agent().build_tools(AgentContext(workspace=workspace))}
    git_dir = workspace / ".git"
    if metadata == "include":
        _git(workspace, "config", "include.path", str(outside / "settings"))
    elif metadata == "alternates":
        (git_dir / "objects/info/alternates").write_text(str(outside), encoding="utf-8")
    elif metadata == "symlink":
        (git_dir / "info/attributes").symlink_to(outside / "settings")
    else:
        _git(workspace, "config", "remote.fixture.promisor", "true")

    git_tools_module = importlib.import_module("coworker.tools.git")
    monkeypatch.setattr(git_tools_module, "safe_git", lambda *_args, **_kwargs: pytest.fail("Git diff launched"))
    assert "error" in tools["git_diff"](path="brief.txt")
    assert "error" in tools["git_status"]()


def test_file_capability_distinction(tmp_path):
    # Code drops read_file_lines (folded into the windowed reader); Cowork keeps it (multi-root).
    code = _names(expand(["code_files"], _full_context(tmp_path)))
    cowork = _names(expand(["files"], _full_context(tmp_path)))
    assert "read_file_lines" not in code
    assert "read_file_lines" in cowork
    assert "read_file" in code and "read_file" in cowork


def test_requirements_skip_unavailable(tmp_path):
    # No executor → no shell; no todo → no todo_write; no workspace → no files/git/search.
    no_exec = AgentContext(workspace=tmp_path, executor=None, todo=TodoList())
    assert "run_shell" not in _names(expand(CODE_CAPABILITIES, no_exec))
    assert "todo_write" in _names(expand(CODE_CAPABILITIES, no_exec))

    no_todo = AgentContext(workspace=tmp_path, executor=object(), todo=None)
    assert "todo_write" not in _names(expand(CODE_CAPABILITIES, no_todo))
    assert "run_shell" in _names(expand(CODE_CAPABILITIES, no_todo))

    no_ws = AgentContext(workspace=None, executor=object(), todo=TodoList())
    names = _names(expand(CODE_CAPABILITIES, no_ws))
    assert names == {"run_shell", "shell_task_output", "shell_task_kill", "todo_write"}


def test_risk_summary():
    assert risk_summary(["shell"]) == {RiskClass.EXEC}
    assert risk_summary(["code_files"]) == {RiskClass.READ, RiskClass.WRITE_LOCAL}
    assert risk_summary(["git", "search"]) == {RiskClass.READ}


def test_unknown_capability_raises():
    with pytest.raises(KeyError):
        capability("does_not_exist")

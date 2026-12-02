"""930 交付完整性 — a registered delivery snapshot is not writable by the agent's own tools.

**This file's subject (F1, 2026-09-30 real-delivery journey)**: the employee delivered
``note.md`` with ``write_file`` (an engine write, an immutable snapshot was published, the
摘要 df899cab… was registered), and in the *next* turn the model — having ``cd``-ed into the
snapshot directory to back the old version up — wrote that same snapshot file with
``write_file`` again. The registry digest did not move; the bytes on disk did (3e6bf46f…), so
the person could no longer open the registered old version ("旧新可读" failed,
``delivery_snapshot_changed``), and the product's own ``verify_chain()`` said row 1 no longer
matched its digest.

**What is asserted here**: the write is refused *before* it happens (a real line, not a
post-hoc report), the old snapshot is still readable through the reader path, and the
legitimate path (rewrite the file in the project workspace, deliver again → a NEW snapshot)
keeps working.

判据纪律：本文件只打公开面——真实的 `PermissionEngine.evaluate`、真实的 `run_shell` 工具
（`LocalExecutor`）、真实的 member 会话端到端（`SessionManager` + 真实交付登记）。不 import
`coworker.protected_paths`，这样"层还不存在"时的失败是**行为失败**（用例红），不是收集期错误。
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from coworker.permissions import Mode, PermissionEngine
from coworker.tools.shell import LocalExecutor, shell_tools
from coworker.projects.artifact_chain import chain_path_for, verify_chain

from test_project_delivery import case, prepare, prepared_turn, source_check
from test_project_delivery_lifecycle import scripted, send, setup_chat  # noqa: F401
from test_project_member_conversations import direct_member  # noqa: F401


def _engine(root: Path, mode: Mode = Mode.AUTO) -> PermissionEngine:
    return PermissionEngine(workspace_root=root, mode=mode)


def _terminal(decision) -> bool:
    """A refusal no approval can unlock (the hard-floor semantics)."""
    return not decision.allowed and not decision.needs_user


def _shell(root: Path) -> dict:
    executor = LocalExecutor(cwd=root, default_timeout=20)
    return {tool.__name__: tool for tool in shell_tools(executor)}


def registered_snapshot(tmp_path) -> tuple[Path, Path, str]:
    """Publish one real registered snapshot; return (workspace, snapshot path, digest)."""
    service, turn, writes, workspace = case(tmp_path)
    row = prepared_turn(turn, prepare(turn, writes, workspace))
    result = service.commit_delivery(turn=row, source_check=source_check)
    assert result["status"] == "registered", result
    snapshot = Path(service.store.get(turn["project_id"]).artifacts[0].path)
    assert snapshot.read_bytes() == b"first delivery\n"
    return workspace, snapshot, service.store.get(turn["project_id"]).artifacts[0].sha256


# --------------------------------------------------------------------------- #
# ① 四个文件写工具：目标就是已登记快照 ⇒ 终局拒绝，且盘上字节不变
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "tool,extra",
    [
        ("write_file", {"content": "tampered\n"}),
        ("replace_in_file", {"old": "first delivery", "new": "tampered"}),
    ],
)
def test_write_tools_refuse_a_registered_snapshot_path(tmp_path, tool, extra):
    workspace, snapshot, _digest = registered_snapshot(tmp_path)
    decision = _engine(workspace).evaluate(tool, {"path": str(snapshot), **extra})
    assert _terminal(decision), decision.reason
    assert snapshot.read_bytes() == b"first delivery\n"


def test_patch_tools_refuse_a_registered_snapshot_path(tmp_path):
    workspace, snapshot, _digest = registered_snapshot(tmp_path)
    patch = (
        "*** Begin Patch\n"
        f"*** Update File: {snapshot}\n"
        "@@\n"
        "-first delivery\n"
        "+tampered\n"
        "*** End Patch\n"
    )
    decision = _engine(workspace).evaluate("apply_patch", {"patch": patch})
    assert _terminal(decision), decision.reason

    diff = (
        f"--- a/{snapshot}\n+++ b/{snapshot}\n@@ -1,1 +1,1 @@\n-first delivery\n+tampered\n"
    )
    decision = _engine(workspace).evaluate("apply_unified_diff", {"diff": diff})
    assert _terminal(decision), decision.reason
    assert snapshot.read_bytes() == b"first delivery\n"


@pytest.mark.parametrize("mode", list(Mode))
def test_no_mode_or_grant_opens_a_registered_snapshot(tmp_path, mode):
    """Includes AUTO and a session/standing "always allow" — a snapshot stays read-only."""
    workspace, snapshot, _digest = registered_snapshot(tmp_path)
    engine = _engine(workspace, mode)
    engine.auto_allow_tools.add("write_file")
    engine.session_allow_tools.add("write_file")
    decision = engine.evaluate("write_file", {"path": str(snapshot), "content": "x"})
    assert _terminal(decision), f"{mode}: {decision.reason}"


def test_a_relative_path_into_the_artifact_store_is_refused(tmp_path):
    workspace, snapshot, _digest = registered_snapshot(tmp_path)
    relative = snapshot.relative_to(workspace)
    decision = _engine(workspace).evaluate(
        "write_file", {"path": str(relative), "content": "tampered\n"}
    )
    assert _terminal(decision), decision.reason
    assert snapshot.read_bytes() == b"first delivery\n"


def test_reading_a_registered_snapshot_stays_allowed(tmp_path):
    """Only the *write* side is closed; "旧新可读" must keep working."""
    workspace, snapshot, _digest = registered_snapshot(tmp_path)
    decision = _engine(workspace).evaluate("read_file", {"path": str(snapshot)})
    assert decision.allowed, decision.reason


def test_a_symlink_named_like_a_working_file_cannot_reach_the_snapshot(tmp_path):
    """The second line resolves symlinks: `mirror/…` pointing into `.project-artifacts` is refused."""
    workspace, snapshot, _digest = registered_snapshot(tmp_path)
    os.symlink(snapshot.parent, workspace / "mirror")
    decision = _engine(workspace).evaluate(
        "write_file", {"path": f"mirror/{snapshot.name}", "content": "tampered\n"}
    )
    assert _terminal(decision), decision.reason
    assert snapshot.read_bytes() == b"first delivery\n"


def test_a_published_snapshot_lands_read_only(tmp_path):
    """Independent second line: the file itself is 0o400, so "open it and rewrite it" fails."""
    _workspace, snapshot, _digest = registered_snapshot(tmp_path)
    assert stat.S_IMODE(snapshot.stat().st_mode) == 0o400
    with pytest.raises(PermissionError):
        snapshot.write_bytes(b"tampered\n")
    assert snapshot.read_bytes() == b"first delivery\n"


# --------------------------------------------------------------------------- #
# ② shell 面（第二道线）：重定向 / 复制 / 删除 / 就地改写
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "command",
    [
        "echo pwned > {snapshot}",
        "echo pwned >> {snapshot}",
        "cp /dev/null {snapshot}",
        "cp note.md {snapshot}",
        "mv note.md {snapshot}",
        "tee {snapshot} < /dev/null",
        "rm -f {snapshot}",
        "sh -c 'echo pwned > {snapshot}'",
    ],
)
def test_shell_writes_into_a_registered_snapshot_are_refused_by_the_engine(tmp_path, command):
    workspace, snapshot, _digest = registered_snapshot(tmp_path)
    what = command.format(snapshot=snapshot.relative_to(workspace))
    decision = _engine(workspace).evaluate("run_shell", {"command": what})
    assert _terminal(decision), f"{what}: {decision.reason}"


def test_shell_refusal_is_re_enforced_at_execution_without_writing(tmp_path):
    """纵深：绕过引擎直接调工具，`run_shell` 自己也拒绝，且**没有真的写**。"""
    workspace, snapshot, _digest = registered_snapshot(tmp_path)
    tools = _shell(workspace)
    result = tools["run_shell"](command=f"echo pwned > {snapshot.relative_to(workspace)}")
    assert result.get("refused") is True, result
    assert snapshot.read_bytes() == b"first delivery\n"


# --------------------------------------------------------------------------- #
# ③ 端到端：真实的登记 → 下一轮试图覆盖 → 旧版仍可读 → 合法新版本仍生成新快照
# --------------------------------------------------------------------------- #


def test_the_real_journey_keeps_both_versions_readable(direct_member):
    """The exact shape of 2026-09-30 ⑤: overwrite attempt refused, both versions readable."""
    from coworker.providers import AssistantTurn, ToolCall

    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    workspace = Path(manager.session_store.load(sid).workspace)

    scripted(provider, [
        AssistantTurn(tool_calls=[ToolCall(id="w1", name="write_file",
                                          arguments={"path": "note.md", "content": "first bytes"})]),
        AssistantTurn(text="[Deliverable](artifact:note.md)", finish_reason="stop"),
    ])
    send(client, sid)
    first = manager.project_service().store.get(pid).artifacts[0]
    assert Path(first.path).read_bytes() == b"first bytes"
    assert manager.read_artifact(sid, first.path)["content"] == "first bytes"

    # The next turn, exactly as it happened: the model reads the *registered snapshot* it can
    # see in the project folder (that read is what makes the later write pass the
    # read-before-write edit guard — the guard is not a defence here), writes that snapshot,
    # then delivers a legitimate new version of the workspace file.
    scripted(provider, [
        AssistantTurn(tool_calls=[ToolCall(id="read-snapshot", name="read_file",
                                          arguments={"path": first.path})]),
        AssistantTurn(tool_calls=[ToolCall(id="overwrite", name="write_file",
                                          arguments={"path": first.path, "content": "tampered"})]),
        AssistantTurn(tool_calls=[ToolCall(id="read-workspace", name="read_file",
                                          arguments={"path": "note.md"})]),
        AssistantTurn(tool_calls=[ToolCall(id="w2", name="write_file",
                                          arguments={"path": "note.md", "content": "second bytes"})]),
        AssistantTurn(text="[Deliverable](artifact:note.md)", finish_reason="stop"),
    ])
    send(client, sid, receipt=False)

    artifacts = manager.project_service().store.get(pid).artifacts
    assert len(artifacts) == 2 and artifacts[0].id != artifacts[1].id
    # ⑤ 旧新可读: the old version is still openable through the reader path.
    assert manager.read_artifact(sid, artifacts[0].path)["content"] == "first bytes"
    assert manager.read_artifact(sid, artifacts[1].path)["content"] == "second bytes"
    assert Path(artifacts[0].path).read_bytes() == b"first bytes"
    chain = chain_path_for(manager.project_service().store.root, pid)
    assert verify_chain(chain) == []

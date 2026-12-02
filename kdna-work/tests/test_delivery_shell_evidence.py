"""930 交付完整性 — a `run_shell` write this turn can back a delivery, provably (F2).

**This file's subject (2026-09-30 real-delivery journey)**: the model put the finished version
into the project workspace with `run_shell cp` and declared it. Delivery then refused the
*whole* turn with ``delivery_write_evidence_missing`` — twice in a row — because the evidence
set was "the four file-writing tools" only. The person saw "成果尚未完成登记"; the model could
not see why; the third turn only worked because the user spelled out "don't use the command
line, write the file directly".

**What is asserted here**:

* a file whose bytes the engine **saw change** during a successful shell call in *this* turn is
  acceptable evidence (``evidence_kind == "shell_write"``), so the natural path registers;
* the promise is not weakened: a hand-built fact with ``tool="run_shell"`` and no engine
  observation is still refused, a shell command that changed nothing is not evidence, and the
  declared source must still be a file inside the session workspace;
* the old snapshot stays readable and the chain stays intact (the "旧新可读" control).

判据纪律：真实的 member 会话端到端（`SessionManager` + 真实 `run_shell` + 真实登记）＋
`prepare_delivery` 的纯函数面。不 import `coworker.protected_paths`。
"""

from __future__ import annotations

from pathlib import Path

from coworker import workspace_snapshot
from coworker.engine import TurnEngine
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.projects.artifact_chain import chain_path_for, verify_chain
from coworker.tools import ToolRegistry
from coworker.tools.registry import ToolExecutionError
from coworker.tools.shell import LocalExecutor, shell_tools

from test_project_delivery import case, prepare
from test_project_delivery_lifecycle import scripted, send, setup_chat  # noqa: F401
from test_project_member_conversations import direct_member  # noqa: F401


def _turns_of(engine) -> list[dict]:
    return [m["_project_delivery"] for m in engine.messages if "_project_delivery" in m]


def test_a_shell_written_deliverable_registers_with_observed_evidence(direct_member):
    """The journey's own shape: `cp` the finished bytes into the workspace, declare them."""
    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    workspace = Path(manager.session_store.load(sid).workspace)
    (workspace / "draft.md").write_text("second bytes\n", encoding="utf-8")

    scripted(provider, [
        AssistantTurn(tool_calls=[ToolCall(id="cp", name="run_shell",
                                          arguments={"command": "cp draft.md final.md"})]),
        AssistantTurn(text="[Deliverable](artifact:final.md)", finish_reason="stop"),
    ])
    send(client, sid)

    artifacts = manager.project_service().store.get(pid).artifacts
    assert len(artifacts) == 1, _turns_of(engine)
    artifact = artifacts[0]
    assert artifact.source_path == str(workspace / "final.md")
    assert Path(artifact.path).read_bytes() == b"second bytes\n"
    assert manager.read_artifact(sid, artifact.path)["content"] == "second bytes\n"
    manifest = _turns_of(engine)[-1]["prepared_files"][0]
    assert manifest["evidence_kind"] == "shell_write"
    assert verify_chain(chain_path_for(manager.project_service().store.root, pid)) == []


def test_the_old_version_stays_readable_after_a_shell_delivery(direct_member):
    """Positive control: engine write then shell write ⇒ two snapshots, both readable."""
    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    workspace = Path(manager.session_store.load(sid).workspace)

    scripted(provider, [
        AssistantTurn(tool_calls=[ToolCall(id="w1", name="write_file",
                                          arguments={"path": "note.md", "content": "first bytes"})]),
        AssistantTurn(text="[Deliverable](artifact:note.md)", finish_reason="stop"),
    ])
    send(client, sid)
    first = manager.project_service().store.get(pid).artifacts[0]

    scripted(provider, [
        AssistantTurn(tool_calls=[ToolCall(id="rewrite", name="run_shell",
                                          arguments={"command": "printf 'second bytes\\n' > note.md"})]),
        AssistantTurn(text="[Deliverable](artifact:note.md)", finish_reason="stop"),
    ])
    send(client, sid, receipt=False)

    artifacts = manager.project_service().store.get(pid).artifacts
    assert len(artifacts) == 2 and artifacts[0].id != artifacts[1].id
    assert manager.read_artifact(sid, artifacts[0].path)["content"] == "first bytes"
    assert manager.read_artifact(sid, artifacts[1].path)["content"] == "second bytes\n"
    assert Path(artifacts[0].path).read_bytes() == b"first bytes"
    assert Path(artifacts[1].path).read_bytes() == b"second bytes\n"
    assert verify_chain(chain_path_for(manager.project_service().store.root, pid)) == []


def test_a_shell_command_that_changed_nothing_is_not_evidence(direct_member):
    """Negative control: naming a path is not a write — the bytes have to move."""
    client, manager, provider, pid, member, sid, engine = setup_chat(direct_member)
    workspace = Path(manager.session_store.load(sid).workspace)
    (workspace / "final.md").write_text("already here\n", encoding="utf-8")

    scripted(provider, [
        AssistantTurn(tool_calls=[ToolCall(id="touch", name="run_shell",
                                          arguments={"command": "touch final.md"})]),
        AssistantTurn(text="[Deliverable](artifact:final.md)", finish_reason="stop"),
    ])
    send(client, sid)

    assert manager.project_service().store.get(pid).artifacts == []
    turn = _turns_of(engine)[-1]
    assert turn["state"] == "registration_failed"
    assert turn["failure_code"] == "delivery_write_evidence_missing"


def test_a_forged_shell_fact_without_the_engine_observation_is_refused(tmp_path):
    """Negative control: "the tool was run_shell" is not by itself evidence."""
    _, turn, writes, workspace = case(tmp_path)
    fact = writes["writes"][0]
    fact["tool"] = "run_shell"
    result = prepare(turn, writes, workspace)
    assert result["status"] == "failed"
    assert result["failure_code"] == "delivery_write_evidence_missing"
    assert not (workspace / ".project-artifacts").exists()


def test_the_engine_requires_a_known_baseline_and_successful_shell_write_inside_the_workspace(tmp_path, monkeypatch):
    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir()
    outside = (tmp_path / "elsewhere").resolve()
    outside.mkdir()
    (outside / "seed.md").write_text("seed\n", encoding="utf-8")
    (workspace / "seed.md").write_text("seed\n", encoding="utf-8")

    class _Provider(ProviderClient):
        def complete(self, *, model, messages, tools=None, **settings):
            return AssistantTurn(text="done", finish_reason="stop")

        def capabilities(self, model):
            return ModelCapabilities()

    registry = ToolRegistry()
    registry.register_all(shell_tools(LocalExecutor(cwd=str(workspace))))
    engine = TurnEngine(
        provider=_Provider(), registry=registry,
        permissions=PermissionEngine(workspace_root=workspace, mode=Mode.AUTO), model="m",
    )
    engine.executor = LocalExecutor(cwd=str(workspace))
    engine.audit_context = {"session_id": "s-shell-evidence"}

    def run(command: str, *, exit_code: int = 0, unreadable: Path | None = None) -> None:
        call = ToolCall(id=f"c-{abs(hash(command))}", name="run_shell", arguments={"command": command})
        safe_read = workspace_snapshot.safe_read_bytes
        with monkeypatch.context() as patch:
            if unreadable is not None:
                def read(path, **kwargs):
                    if path == unreadable:
                        return None, "unavailable"
                    return safe_read(path, **kwargs)

                patch.setattr(workspace_snapshot, "safe_read_bytes", read)
            engine._observe_shell_writes_before(call)
        try:
            result = registry.execute("run_shell", {"command": command})
        except ToolExecutionError as error:
            assert exit_code != 0 and error.status == "error"
            result = error.payload
        assert not (isinstance(result, dict) and result.get("refused")), result
        assert result.get("exit_code") == exit_code, result
        engine._note_shell_writes(call, result)

    run("cp seed.md inside.md")                       # cwd is the workspace
    run(f"cp seed.md {outside / 'outside.md'}")       # outside the session workspace
    (workspace / "render.py").write_text(
        "from pathlib import Path\nimport sys\n"
        "Path(sys.argv[-1]).write_text('rendered')\nraise SystemExit(int(sys.argv[1]))\n",
        encoding="utf-8",
    )
    unreadable = workspace / "no-baseline.md"
    unreadable.write_text("old", encoding="utf-8")
    run("python3 -B render.py 0 --output no-baseline.md", unreadable=unreadable)
    run("python3 -B render.py 2 --output failed.md", exit_code=2)
    already_rendered = workspace / "no-op.md"
    already_rendered.write_text("rendered", encoding="utf-8")
    run("python3 -B render.py 0 --output no-op.md")
    assert unreadable.read_text() == (workspace / "failed.md").read_text() == "rendered"
    records = {Path(r.target).name: r for r in engine._provenance_ledger().records()}
    assert list(records) == ["inside.md"] and records["inside.md"].tool == "run_shell"
    assert records["inside.md"].observed_change is True

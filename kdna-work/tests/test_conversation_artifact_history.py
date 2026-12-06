"""Ordinary Work replies retain the files delivered in that reply after reopening."""

import shlex
import subprocess

import pytest
from fastapi.testclient import TestClient

from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.server import SessionManager, create_app
from coworker.sessions import SessionRecord
from test_message_receipts import close_engines


class ExhibitProvider(ProviderClient):
    files = ("补货清单.csv", "交接说明.md")
    stages = {"SOURCE_TRIAL_ALPHA": "首稿", "SOURCE_TRIAL_BETA": "修订", "SOURCE_TRIAL_REF": "只引用此前文件"}
    deliveries = {
        "首稿": ("物料,数量\n夹灯,2\n", "首稿：周六补货。\n"),
        "修订": ("物料,数量\n夹灯,3\n", "修订：周日补货。\n"),
    }

    def __init__(self, *, shell_output=False):
        self.shell_output = shell_output
        self.initial_system_prompt = ""

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, *, messages, **kwargs):
        if not self.initial_system_prompt:
            self.initial_system_prompt = next(message["content"] for message in messages
                                              if message["role"] == "system")
        assert not any(
            key.startswith("_artifact_") or key in {"artifact_paths", "artifact_linked_writes"}
            for message in messages for key in message
        )
        user_index, stage = max((i, stage) for i, message in enumerate(messages) if message["role"] == "user"
                                for marker, stage in self.stages.items() if marker in str(message["content"]))
        step = sum(message["role"] == "tool" for message in messages[user_index + 1:])
        if stage == "修订":
            if step < len(self.files):
                return AssistantTurn(tool_calls=[ToolCall(id=f"fixture-review-{step}", name="read_file",
                                                          arguments={"path": self.files[step]})])
            step -= len(self.files)
        if stage in self.deliveries and step < len(self.files):
            path, content = self.files[step], self.deliveries[stage][step]
            if self.shell_output:
                output = ["--output", path] if step == 0 else [f"--output={path}"]
                return AssistantTurn(tool_calls=[ToolCall(
                    id=f"fixture-{stage}-{step}", name="run_shell",
                    arguments={"command": shlex.join(["python3", "-B", "render.py", content, *output])},
                )])
            return AssistantTurn(tool_calls=[ToolCall(
                id=f"fixture-{stage}-{step}", name="write_file",
                arguments={"path": path, "content": content},
            )])
        return AssistantTurn(text="[补货清单](artifact:补货清单.csv) [交接说明](artifact:交接说明.md)")


def work_session(tmp_path, workspace, *, shell_output=False):
    manager = SessionManager(workspace=workspace, data_dir=tmp_path / "state",
                             provider=ExhibitProvider(shell_output=shell_output), model="local:fixture")
    manager._maybe_autotitle = lambda *_: None
    return manager


def artifact_revision(client, session, reply, path, value):
    route = f"/v1/sessions/{session}/artifacts"
    params = {"path": path, "reply_id": reply, "history": "true"}
    inline = client.get(f"{route}/read", params=params).json()
    assert inline.get("ok") and inline.get("historical"), inline
    assert inline["content"] == value
    for method in ("HEAD", "GET"):
        stream = client.request(method, f"{route}/stream", params={**params, "download": "true"})
        assert stream.status_code == 200
        assert stream.headers["X-Kdna-Work-Artifact-History"] == "verified"
        assert int(stream.headers["Content-Length"]) == len(value.encode())
        assert stream.content == (value.encode() if method == "GET" else b"")


@pytest.mark.parametrize(("agent", "shell_output"), [
    ("cowork", False), ("cowork", True), ("code", True),
], ids=["cowork-file-tool", "cowork-script-output", "code-script-output"])
def test_normal_work_reopens_two_exact_replies_and_keeps_the_current_manual_file(tmp_path, monkeypatch, agent, shell_output):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    if agent == "code":
        subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
    if shell_output:
        (workspace / "render.py").write_text(
            "import argparse\nfrom pathlib import Path\n"
            "args = argparse.ArgumentParser()\nargs.add_argument('text')\n"
            "args.add_argument('--output', type=Path, required=True)\n"
            "options = args.parse_args()\noptions.output.write_text(options.text, encoding='utf-8')\n",
            encoding="utf-8",
        )
    write_tool = "run_shell" if shell_output else "write_file"
    names, versions = ExhibitProvider.files, ExhibitProvider.deliveries
    session = "normal-exhibit"
    route = f"/v1/sessions/{session}"
    ids = {}
    manager = work_session(tmp_path, workspace, shell_output=shell_output)
    try:
        client = TestClient(create_app(manager))
        with client.websocket_connect(f"/ws/session/{session}?agent={agent}") as ws:
            assert ws.receive_json()["type"] == "ready"
            for index, (marker, stage) in enumerate(ExhibitProvider.stages.items()):
                ws.send_json({"type": "user_message", "text": f"{marker} 保存本次的两件文件并给出链接。",
                              "client_message_id": f"exhibit-{index}"})
                tools, answer, answer_links = [], None, []
                while True:
                    event = ws.receive_json()
                    kind, data = event["type"], event["data"]
                    assert kind not in ("error", "input_rejected"), event
                    if kind == "permission_required":
                        assert data["name"] == write_tool
                        if not shell_output:
                            assert data["arguments"]["path"] in names
                        ws.send_json({"type": "approval", "decision": "once", "prompt_id": data["prompt_id"]})
                    if kind == "tool_finished" and data["name"] == write_tool:
                        assert data["status"] == "ok", data
                        if shell_output:
                            assert data["artifact_paths"] == [names[len(tools)]]
                        else:
                            assert "artifact_paths" not in data
                        tools.append(data.get("artifact_reply_id"))
                    if kind == "assistant_message" and "artifact:" in (data.get("text") or ""):
                        answer = data.get("artifact_reply_id")
                        answer_links = data.get("artifact_linked_writes", [])
                    if kind == "turn_done":
                        break
                if stage in versions:
                    for path, expected in zip(names, versions[stage]):
                        assert (workspace / path).read_text() == expected
                assert answer, "a submitted ordinary reply needs a durable history identity"
                ids[stage] = (answer, tools)
                assert answer_links == [{"path": path, "tool_path": path, "tool_reply_id": tool_id}
                                        for path, tool_id in zip(names, tools)]
                if stage in versions:
                    assert len(tools) == len(names) and all(tools)
                    for path, expected, tool_id in zip(names, versions[stage], tools):
                        artifact_revision(client, session, answer, path, expected)
                        artifact_revision(client, session, tool_id, path, expected)
    finally:
        close_engines(manager)

    output_guidance = "have it parse `--output <path>` and write the result to the supplied path"
    system_prompt = manager.provider.initial_system_prompt
    assert system_prompt
    if agent == "cowork":
        assert output_guidance in system_prompt
        assert "literal final destination inside the authorized workspace" in system_prompt
        assert "Read ordinary saved deliverables back with the matching tool" in system_prompt
    else:
        assert output_guidance not in system_prompt

    manual = versions["修订"][1] + "夜班先核对夹灯。\n"
    (workspace / names[1]).write_text(manual)
    reopened = work_session(tmp_path, workspace)
    try:
        with TestClient(create_app(reopened)) as client:
            saved = next(row for row in client.get("/v1/sessions").json()["sessions"] if row["session_id"] == session)
            assert saved["agent"] == agent and saved["workspace"] == str(workspace)
            messages = client.get(f"{route}/messages").json()["messages"]
            replayed_ids = [m.get("artifact_reply_id") for m in messages]
            replayed_paths = {m.get("artifact_reply_id"): m["artifact_paths"]
                              for m in messages if "artifact_paths" in m}
            replayed_links = {m.get("artifact_reply_id"): m["artifact_linked_writes"]
                              for m in messages if "artifact_linked_writes" in m}
            assert not any(any(key.startswith("_artifact_") for key in m) for m in messages)
            assert replayed_paths == ({
                tool_id: [path] for stage in versions for path, tool_id in zip(names, ids[stage][1])
            } if shell_output else {})
            assert replayed_links == {
                ids[stage][0]: [{"path": path, "tool_path": path, "tool_reply_id": tool_id}
                                for path, tool_id in zip(names, ids[stage][1])]
                for stage in versions
            }
            for stage, files in versions.items():
                answer, tools = ids[stage]
                assert answer in replayed_ids and all(tool in replayed_ids for tool in tools)
                for path, expected, tool_id in zip(names, files, tools):
                    artifact_revision(client, session, answer, path, expected)
                    artifact_revision(client, session, tool_id, path, expected)
            current = client.get(f"{route}/artifacts/read", params={"path": names[1]}).json()
            assert current["content"] == manual and not current.get("historical")
            other = "other-exhibit"
            reopened.session_store.save(SessionRecord(
                session_id=other, workspace=str(workspace), model="", mode="interactive", agent="cowork",
                messages=[{"role": "assistant", "content": f"[Old](artifact:{names[1]})"}],
            ))
            old = client.get(f"/v1/sessions/{other}/messages").json()["messages"][0]
            assert old.get("artifact_reply_id") is None
            for sid, reply, path in (
                (session, ids["只引用此前文件"][0], names[1]),
                (session, ids["首稿"][1][0], names[1]),
                (session, ids["首稿"][0], "subdir/" + names[1]),
                (other, ids["首稿"][0], names[1]),
                (session, "", names[1]),
            ):
                bad_route = f"/v1/sessions/{sid}/artifacts"
                params = {"path": path, "reply_id": reply, "history": "true"}
                assert client.get(f"{bad_route}/read", params=params).json()["code"] == "task_artifact_version_unknown"
                assert client.get(f"{bad_route}/stream", params=params).status_code == 404
    finally:
        close_engines(reopened)
    assert (workspace / names[1]).read_text() == manual

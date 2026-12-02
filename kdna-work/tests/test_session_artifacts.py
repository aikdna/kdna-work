"""Exact-session artifact projection; synthetic records, no engine or service."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from coworker.provenance import ProvenanceLedger
from coworker.session_artifacts import (
    SessionArtifactCandidate,
    SessionArtifactProjectionError,
    has_historical_write,
    project_session_artifact_paths,
    reply_artifact_linked_writes,
    write_for_artifact_reply,
)


def write_row(session_id="session", **changes):
    return {"session_id": session_id, "step": 1, "tool": "write_file",
            "path": "out/report.md", "target": "/synthetic/work/out/report.md",
            "existed_before": False, "length": 10, "sha256": "sha256:" + "a" * 64,
            "at": 1.0, "source_turn_id": "", "observed_change": False, **changes}


def ledger_file(root, session_id="session"):
    path = ProvenanceLedger(session_id=session_id, root=root).path
    assert path is not None
    return path


def save_rows(root, *rows, session_id="session"):
    path = ledger_file(root, session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def project(root, messages=(), session_id="session"):
    return project_session_artifact_paths(session_id=session_id, provenance_root=root,
                                          messages=messages)


def test_only_exact_session_writes_survive_colliding_ledger_filenames(tmp_path):
    sid, other = "session#one", "session_one"
    assert ledger_file(tmp_path, sid) == ledger_file(tmp_path, other)
    save_rows(tmp_path, write_row(other, target="/foreign/old.md"), write_row(sid), session_id=sid)
    assert project(tmp_path, session_id=sid) == [
        SessionArtifactCandidate("/synthetic/work/out/report.md", "write")]


def test_all_file_writers_and_observed_shell_are_included_without_target_io(tmp_path, monkeypatch):
    tools = ("write_file", "replace_in_file", "apply_patch", "apply_unified_diff", "run_shell")
    rows = [write_row(tool=tool, target=f"/absent/{tool}.md", observed_change=tool == "run_shell")
            for tool in tools]
    save_rows(tmp_path, *rows, rows[0])
    def no_target_stat(path, *args, **kwargs):
        raise AssertionError("projection must not stat target files or scan directories")
    monkeypatch.setattr(Path, "stat", no_target_stat)
    monkeypatch.setattr(os, "walk", no_target_stat)
    assert project(tmp_path) == [SessionArtifactCandidate(row["target"], "write") for row in rows]


def test_reply_cutoff_and_exact_tool_step_bound_same_turn_writes(tmp_path):
    turn_id = "a" * 32
    first = write_row(step=4, source_turn_id=turn_id)
    second = write_row(step=6, source_turn_id=turn_id, sha256="sha256:" + "b" * 64)
    unverified = write_row(step=9, source_turn_id=turn_id, sha256="", length=None)
    save_rows(tmp_path, first, second, unverified, write_row(step=8, source_turn_id="c" * 32))
    replies = {
        "1" * 32: ("assistant", 4), "2" * 32: ("tool", 4),
        "3" * 32: ("tool", 5), "4" * 32: ("assistant", 8), "5" * 32: ("assistant", 9),
    }
    messages = [{"role": role, "_artifact_reply": {"id": reply_id, "turn_id": turn_id, "step": step}}
                for reply_id, (role, step) in replies.items()]

    def for_reply(number):
        return write_for_artifact_reply(session_id="session", provenance_root=tmp_path, messages=messages,
                                        reply_id=str(number) * 32, target=Path(first["target"]))

    assert for_reply(1).sha256 == for_reply(2).sha256 == first["sha256"]
    assert for_reply(3) is None  # A different tool step cannot borrow this path.
    assert for_reply(4).sha256 == second["sha256"]
    assert for_reply(5).step == 9 and not has_historical_write(for_reply(5))


def test_reply_links_match_only_the_selected_version_and_declared_path(tmp_path):
    workspace = Path("/synthetic/work")
    first_turn, later_turn = "a" * 32, "b" * 32
    report, detail = "out/report.md", "out/detail.csv"
    first_write = write_row(step=1, source_turn_id=first_turn)
    second_write = write_row(step=3, source_turn_id=first_turn, sha256="sha256:" + "c" * 64)
    save_rows(tmp_path, first_write, write_row(path=detail, target=str(workspace / detail), step=1,
                                             source_turn_id=first_turn), second_write)

    def reply(role, number, step, content="", turn_id=first_turn):
        return {"role": role, "content": content, "_display": {"tool_status": "ok"},
                "_artifact_reply": {"id": str(number) * 32, "turn_id": turn_id, "step": step}}

    messages = [
        reply("tool", 1, 1),
        reply("assistant", 2, 2, "[报告](artifact:out/report.md) `[示例](artifact:out/detail.csv)`"),
        reply("tool", 3, 3),
        reply("assistant", 4, 3, "[更新](artifact:out/report.md)"),
        reply("assistant", 5, 4, "两份文件都写好了"),
        reply("assistant", 6, 4, "[旧名](artifact:out/report.md)", turn_id=later_turn),
    ]
    kwargs = dict(session_id="session", provenance_root=tmp_path, messages=messages,
                  workspace=workspace, roots=(workspace,))
    expected = {
        "2" * 32: [{"path": report, "tool_path": report, "tool_reply_id": "1" * 32}],
        "4" * 32: [{"path": report, "tool_path": report, "tool_reply_id": "3" * 32}],
    }
    assert reply_artifact_linked_writes(**kwargs) == expected
    assert reply_artifact_linked_writes(**kwargs, only_reply_id="2" * 32) == {"2" * 32: expected["2" * 32]}


def test_missing_legacy_ledger_retains_only_explicit_assistant_references(tmp_path):
    messages = [
        {"role": "user", "content": "[input](artifact:input.md)"},
        {"role": "tool", "content": "[tool output](artifact:tool.md)"},
        {"role": "assistant", "content": """ordinary.md is only mentioned.
```md
[example](artifact:fenced.md)
```
    [example](artifact:indented.md)
`[example](artifact:inline.md)`
[Report](artifact:out/%E6%8A%A5%E5%91%8A.md)
[Report again](artifact:out/%E6%8A%A5%E5%91%8A.md)
"""},
    ]
    assert project(tmp_path, messages) == [SessionArtifactCandidate("out/报告.md", "reference")]
    assert not tmp_path.joinpath("session.jsonl").exists()


def test_empty_session_never_discovers_existing_workspace_files(tmp_path):
    (tmp_path / "old.md").write_text("from another task")
    assert project(tmp_path) == []


def test_assistant_content_parts_preserve_code_fences(tmp_path):
    messages = [{"role": "assistant", "content": [
        {"type": "text", "text": "```md\n[example](artifact:example.md)"},
        {"type": "text", "text": "```\n[actual](artifact:actual.md)"},
        {"type": "image_url", "image_url": {"url": "artifact:image.png"}},
    ]}]
    assert project(tmp_path, messages) == [SessionArtifactCandidate("actual.md", "reference")]


def test_references_do_not_upgrade_authorship_or_expand_path_authority(tmp_path):
    save_rows(tmp_path, write_row())
    messages = [{"role": "assistant", "content": (
        "[existing] (artifact:ignored.md)\n"
        "[written](artifact:/synthetic/work/out/report.md)\n"
        "[reference](artifact:../external.md)") }]
    assert project(tmp_path, messages) == [
        SessionArtifactCandidate("/synthetic/work/out/report.md", "write"),
        SessionArtifactCandidate("../external.md", "reference"),
    ]  # The manager must reject the outside-root candidate before exposing it.


@pytest.mark.parametrize("change", [
    {"step": True}, {"target": "relative.md"}, {"target": "/bad\x00name"},
    {"tool": "read_file"}, {"tool": "run_shell", "observed_change": False},
    {"length": -1}, {"sha256": "claimed"}, {"at": float("nan")},
    {"existed_before": "false"}, {"source_turn_id": 1},
])
def test_invalid_matching_write_is_not_silently_an_empty_result(tmp_path, change):
    save_rows(tmp_path, write_row(**change))
    with pytest.raises(SessionArtifactProjectionError, match="^ledger_corrupt$"):
        project(tmp_path)


@pytest.mark.parametrize("payload", [b"not JSON\n", b"[]\n", b'{"session_id": 7}\n', b"\xff\n"])
def test_damaged_ledger_cannot_fall_back_to_declarations(tmp_path, payload):
    ledger_file(tmp_path).write_bytes(payload)
    with pytest.raises(SessionArtifactProjectionError, match="^ledger_corrupt$"):
        project(tmp_path, [{"role": "assistant", "content": "[fallback](artifact:old.md)"}])


def test_unreadable_and_symlink_ledgers_are_explicit_errors(tmp_path, monkeypatch):
    path = save_rows(tmp_path, write_row())
    real_open = os.open
    def denied(target, *args, **kwargs):
        if Path(target) == path:
            raise PermissionError("synthetic unreadable ledger")
        return real_open(target, *args, **kwargs)
    with monkeypatch.context() as scoped:
        scoped.setattr(os, "open", denied)
        with pytest.raises(SessionArtifactProjectionError, match="^ledger_unreadable$"):
            project(tmp_path)
    path.unlink()
    target = tmp_path / "unrelated.jsonl"
    target.write_text(json.dumps(write_row()) + "\n")
    path.symlink_to(target)
    if hasattr(os, "O_NOFOLLOW"):
        with pytest.raises(SessionArtifactProjectionError, match="^ledger_unreadable$"):
            project(tmp_path)


def test_invalid_declaration_is_explicit_and_old_write_rows_remain_compatible(tmp_path):
    old = write_row(sha256="", length=9_000_000)
    old.pop("source_turn_id")
    old.pop("observed_change")
    save_rows(tmp_path, old)
    assert project(tmp_path)[0].source == "write"
    with pytest.raises(SessionArtifactProjectionError, match="^declaration_invalid$"):
        project(tmp_path, [{"role": "assistant", "content": "[bad](artifact:bad?query)"}])

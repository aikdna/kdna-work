"""阶段 13 audit fix P1-4 — the independent review layer's switch has a handle.

RED before the fix: `[review] enabled` was read from the global config but nothing in the
product could write it — no CLI, no endpoint, no GUI. The layer was implemented, tested and
documented as "default off", but a user could not turn it on without hand-editing
`<state>/config.toml` (probe_review confirmed the mechanism works, and that there was no
writer). These tests drive the CLI that now exists and assert that flipping it actually
builds a reviewer on the real session path.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from coworker.config import global_config_path, review_settings, update_global_table
from coworker.home import cli
from coworker.review import ModelReviewer, make_reviewer


def _run(state: Path, *argv: str) -> int:
    return cli.main([*argv, "--state-dir", str(state)])


def test_the_writer_preserves_everything_it_does_not_own(tmp_path, monkeypatch):
    """A config file is hand-written: comments and other tables must survive byte for byte."""
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path))
    path = global_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# my hand-written config\n"
        'model = "gpt-5.5"\n'
        "\n"
        "[executor]\n"
        'backend = "container"          # keep this comment\n'
        "\n"
        "[review]\n"
        "enabled = false\n",
        encoding="utf-8",
    )
    update_global_table("review", {"enabled": True, "model": "reviewer-x"})
    text = path.read_text(encoding="utf-8")
    assert "# my hand-written config" in text
    assert 'model = "gpt-5.5"' in text
    assert "# keep this comment" in text
    assert review_settings() == {"enabled": True, "model": "reviewer-x"}
    # …and a table that does not exist yet is appended rather than clobbering the file.
    update_global_table("growth", {"enabled": True})
    text = path.read_text(encoding="utf-8")
    assert "[growth]" in text and "# keep this comment" in text
    assert 'model = "gpt-5.5"' in text


def test_cli_turns_the_layer_on_and_the_real_path_builds_a_reviewer(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path))
    assert make_reviewer(review_settings(), provider=object(), session_model="m") is None

    assert _run(tmp_path, "review", "enable", "--model-name", "reviewer-x") == 0
    table = review_settings()
    assert table["enabled"] is True and table["model"] == "reviewer-x"
    reviewer = make_reviewer(table, provider=object(), session_model="session-model")
    assert isinstance(reviewer, ModelReviewer)
    assert reviewer.model == "reviewer-x", "the reviewer must be its own model"

    # The session path reads the same table: a manager-built engine now gets the reviewer.
    from coworker.server import SessionManager

    manager = SessionManager(workspace=tmp_path)
    engine = manager.get_engine("sess-review", agent="chat")
    assert isinstance(engine.reviewer, ModelReviewer)

    assert _run(tmp_path, "review", "disable", "--state-dir", str(tmp_path)) == 0
    assert review_settings()["enabled"] is False
    assert manager.get_engine("sess-review-2", agent="chat").reviewer is None
    # Disabling keeps the model so the next enable is one flag.
    assert review_settings()["model"] == "reviewer-x"


def test_cli_refuses_configs_that_would_fail_open_or_waste_a_dead_switch(tmp_path, capsys):
    assert _run(tmp_path, "review", "enable") != 0
    assert "refused" in capsys.readouterr().out
    assert _run(
        tmp_path, "review", "enable", "--model-name", "m", "--on-unavailable", "allow"
    ) != 0
    assert "refused" in capsys.readouterr().out
    assert review_settings() == {} or review_settings().get("enabled") is not True


def test_cli_status_reports_whether_the_layer_would_run(tmp_path, capsys):
    _run(tmp_path, "review", "enable", "--model-name", "reviewer-x")
    capsys.readouterr()
    assert _run(tmp_path, "review", "status") == 0
    out = capsys.readouterr().out
    assert "enabled        : True" in out
    assert "ready          : True" in out
    assert "not covered" in out

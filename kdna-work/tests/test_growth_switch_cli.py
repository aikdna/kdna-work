"""The `[growth]` switch has a handle — and it is the user's act, not a new default.

Track G · G4 (2026-09-25). Read-code positioning found the gap: `[growth]` is global-only and its
default is **false** (`coworker/config.py:263-273`), but nothing in the product could set it —
`grep growth` over the settings surfaces found no switch, so the only way to turn background
reflection on was hand-editing `config.toml`. The switch now exists in `kdna-work-home`
(`growth status|enable|disable`), the way `executor fallback` and `review enable` already do it;
the default is untouched.

RED before this change, by observation: `main(["growth", "status"])` exited 2 (invalid choice).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from coworker.home import cli as home_cli


def run(argv: list[str], capsys) -> tuple[int, str]:
    code = home_cli.main(argv)
    return code, capsys.readouterr().out


def table(state: Path) -> dict:
    from coworker.config import growth_settings

    import os

    previous = os.environ.get("COWORKER_STATE_DIR")
    os.environ["COWORKER_STATE_DIR"] = str(state)
    try:
        return growth_settings()
    finally:
        if previous is None:
            os.environ.pop("COWORKER_STATE_DIR", None)
        else:
            os.environ["COWORKER_STATE_DIR"] = previous


def test_status_reports_the_default_and_reads_the_state_it_was_given(tmp_path, capsys, monkeypatch):
    # Reproduce the real CLI's condition: no ambient `COWORKER_STATE_DIR`. The test suite's autouse
    # fixture sets one, and that masked a real defect — `status` read the ambient config while the
    # switch wrote `--state-dir`'s (found by running the command, 2026-09-25).
    monkeypatch.delenv("COWORKER_STATE_DIR", raising=False)

    code, out = run(["growth", "status", "--state-dir", str(tmp_path)], capsys)

    assert code == 0
    assert "off (default)" in out
    assert f"config : {tmp_path / 'config.toml'}" in out, (
        "status must read exactly the state dir it was given, not the ambient one"
    )

    code, payload = run(["growth", "status", "--state-dir", str(tmp_path), "--json"], capsys)
    body = json.loads(payload)
    assert code == 0 and body["enabled"] is False and body["default"] is False
    assert body["config_path"] == str(tmp_path / "config.toml")
    assert body["every_n_turns"] == 10


def test_enable_writes_the_table_and_says_what_it_spends(tmp_path, capsys):
    code, out = run(
        ["growth", "enable", "--state-dir", str(tmp_path), "--every-n-turns", "5"], capsys
    )

    assert code == 0
    assert table(tmp_path) == {"enabled": True, "every_n_turns": 5}
    assert "one per 5 turns" in out
    # The consequence is stated in the command's own words: a background model call the user asked
    # for, paid from the session's budget, with the gates named.
    assert "background model call" in out and "budget" in out
    assert "skip a running or parked session" in out and "usage ceiling" in out
    # When it takes effect must match where the table is read: the manager reads `[growth]` once,
    # at construction (`server/manager.py:532`), unlike `review_settings()` which the engine reads
    # per build (`agent.py:303`). So a *running* home keeps the table it started with, and the
    # command must say that rather than promising the next session picks it up.
    assert "Takes effect when a home starts after this change" in out
    assert "a home that is already running keeps the table it read at start" in out
    assert "Takes effect for sessions built after this change" not in out, (
        "that promise is false for a running service — it belongs to the review switch, whose "
        "settings really are re-read per session"
    )


def test_disable_returns_to_the_default_without_losing_the_cadence(tmp_path, capsys):
    run(["growth", "enable", "--state-dir", str(tmp_path), "--every-n-turns", "5"], capsys)

    code, out = run(["growth", "disable", "--state-dir", str(tmp_path)], capsys)

    assert code == 0 and "off (the default)" in out
    assert table(tmp_path) == {"enabled": False, "every_n_turns": 5}
    assert "Takes effect when a home starts after this change" in out
    assert "Takes effect for sessions built after this change" not in out


def test_a_dead_cadence_is_refused_and_writes_nothing(tmp_path, capsys):
    code, out = run(
        ["growth", "enable", "--state-dir", str(tmp_path), "--every-n-turns", "0"], capsys
    )

    assert code == home_cli.EXIT_REFUSED
    assert "refused" in out and "must be positive" in out
    assert table(tmp_path) == {}, "a refused switch must not leave a half-written table"


def test_the_command_is_registered_under_the_home_cli(tmp_path):
    """The handle has to be reachable from the product CLI, not only from a library call."""
    parser_choices = home_cli.build_parser()._subparsers._group_actions[0].choices  # type: ignore[attr-defined]

    assert "growth" in parser_choices


def test_status_reports_the_growth_the_loop_already_has(tmp_path, capsys, monkeypatch):
    """A switch alone would still leave "is anything accumulating?" unanswered.

    The facts come from the same stores the growth commands already open: the curator's cheap
    summary and the parked proposals. The per-skill view stays in `skills curator`.
    """
    monkeypatch.delenv("COWORKER_STATE_DIR", raising=False)
    (tmp_path / "skills-proposals.json").write_text(
        json.dumps({"proposals": [{"name": "daily-report"}, {"name": "tone-check"}]}),
        encoding="utf-8",
    )

    code, payload = run(["growth", "status", "--state-dir", str(tmp_path), "--json"], capsys)
    body = json.loads(payload)

    assert code == 0
    assert body["curator"]["proposals_parked"] == 2
    assert body["curator"]["skills_tracked"] == 0
    assert body["curator"]["enabled"] is True, "the curator's own switch is reported, not assumed"
    assert body["curator"]["detail"] == "skills curator / skills proposals"

    code, out = run(["growth", "status", "--state-dir", str(tmp_path)], capsys)
    assert code == 0
    assert "proposals parked: 2" in out and "0 skill(s) tracked" in out
    assert "last pass never" in out, "an empty curation history must be said, not omitted"


def test_status_uses_the_cheap_half_of_the_curator(tmp_path, capsys, monkeypatch):
    """A status command must not pay for a per-skill scan (`curator.summary()` exists for this)."""
    from coworker.skills import curator as curator_module

    def boom(self, **kwargs):  # pragma: no cover - it must never be reached
        raise AssertionError("growth status must not scan every skill")

    monkeypatch.setattr(curator_module.SkillCurator, "status", boom)

    code, out = run(["growth", "status", "--state-dir", str(tmp_path)], capsys)

    assert code == 0 and "curator:" in out


def test_status_shows_the_gates_and_whether_the_ceiling_is_reached(
    tmp_path, capsys, monkeypatch
):
    """G4 (2026-09-26): the live surface (/v1/growth) reports `reflection_gates`; the CLI said the
    gates exist but never showed the one fact it can read offline — whether the user's own usage
    ceiling is reached. RED before this change: no `gates  :` line and no `usage ceiling …` fact."""
    code, out = run(["growth", "status", "--state-dir", str(tmp_path)], capsys)

    assert code == 0
    assert "gates  : skip a running or parked session" in out
    assert "usage ceiling not reached" in out, "the default is 'no ceiling configured'"

    from coworker import usage as usage_module

    def boom(*args, **kwargs):
        raise usage_module.UsageLimitExceeded("call limit reached (10/10)")

    monkeypatch.setattr(usage_module, "check_limits", boom)
    code, out = run(["growth", "status", "--state-dir", str(tmp_path)], capsys)

    assert code == 0
    assert "usage ceiling reached" in out


def test_the_gate_line_stays_out_of_the_json(tmp_path, capsys):
    """A fact for the reader must not become part of the machine contract (WF-52's two layers)."""
    code, out = run(["growth", "status", "--state-dir", str(tmp_path), "--json"], capsys)

    body = json.loads(out)
    assert code == 0
    assert "gates" not in body
    assert set(body) >= {"enabled", "model", "every_n_turns", "config_path", "default", "curator"}

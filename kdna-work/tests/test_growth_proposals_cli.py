"""The CLI could list parked skill ideas but not drop one.

Track G · G4 (2026-09-25), read at `66aaaff0`: the action existed twice already — the store's
`dismiss` (`coworker/skills/proposals.py:93`) and `POST /v1/skills/proposals/dismiss`
(`coworker/server/app.py:1481`) — while `kdna-work-home skills proposals` only listed
(`home/cli.py:874`, parser `:1711`). A CLI user who saw an idea they did not want had to reach for
HTTP or hand-edit the JSON file. The verb is now wired to the same store call; nothing is installed
and no default changed.

RED before this change, by observation: `main(["skills", "proposals", "dismiss", "x"])` exited 2.
"""

from __future__ import annotations

import json

from coworker.home import cli as home_cli


def seed(state, *names: str) -> None:
    (state / "skills-proposals.json").write_text(
        json.dumps({"proposals": [
            {"name": n, "description": f"{n} does something", "source": "reflection"} for n in names
        ]}),
        encoding="utf-8",
    )


def parked(state) -> list[str]:
    raw = json.loads((state / "skills-proposals.json").read_text(encoding="utf-8"))
    return [row["name"] for row in raw.get("proposals", [])]


def run(argv, capsys):
    code = home_cli.main(argv)
    return code, capsys.readouterr().out


def test_dismiss_drops_one_idea_and_reports_what_remains(tmp_path, capsys):
    seed(tmp_path, "daily-report", "tone-check")

    code, out = run(
        ["skills", "proposals", "dismiss", "daily-report", "--state-dir", str(tmp_path)], capsys
    )

    assert code == 0
    assert parked(tmp_path) == ["tone-check"]
    assert "dismissed: daily-report" in out and "proposals parked: 1" in out

    code, payload = run(
        ["skills", "proposals", "dismiss", "tone-check", "--state-dir", str(tmp_path), "--json"],
        capsys,
    )
    body = json.loads(payload)
    assert code == 0 and body["dismissed"] == "tone-check" and body["remaining"] == 0
    assert body["proposals"] == []


def test_an_unknown_name_is_refused_and_changes_nothing(tmp_path, capsys):
    seed(tmp_path, "daily-report")

    code, out = run(
        ["skills", "proposals", "dismiss", "never-parked", "--state-dir", str(tmp_path)], capsys
    )

    assert code == home_cli.EXIT_REFUSED
    assert "refused" in out and "nothing parked" in out
    assert parked(tmp_path) == ["daily-report"], "a refused dismiss must not touch the store"


def test_the_bare_form_still_lists_and_list_is_explicit(tmp_path, capsys):
    """Nothing that worked before this unit changes: the bare verb still lists."""
    seed(tmp_path, "daily-report")

    code, bare = run(["skills", "proposals", "--state-dir", str(tmp_path)], capsys)
    code_explicit, explicit = run(["skills", "proposals", "list", "--state-dir", str(tmp_path)], capsys)

    assert code == 0 and code_explicit == 0
    assert "daily-report" in bare and bare == explicit


def test_dismiss_never_installs_anything(tmp_path, capsys):
    """The store's own promise holds through the new verb: dropping an idea installs nothing."""
    seed(tmp_path, "daily-report")

    run(["skills", "proposals", "dismiss", "daily-report", "--state-dir", str(tmp_path)], capsys)

    assert not (tmp_path / "skills").exists(), "dismiss must not create a skill on disk"

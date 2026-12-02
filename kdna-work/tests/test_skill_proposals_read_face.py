"""The parked skill ideas said nowhere, on any surface a user reads, that they are not skills.

Track G · G4 (2026-09-25), read at `4dd201d1`. "A row here is inert / nothing is installed" is
written in seven code sites — `skills/proposals.py:5-9`, `growth/reflector.py:19`,
`server/manager.py:496/7491/9778`, `server/app.py:1476-1479` and this command's own docstring — and
in **zero** places the user sees: `command_skills_proposals` printed `name: description [source]`
and the route's wording is a *docstring*, so its payload is a bare `{"proposals": [...]}`
(`git grep -c "note|inert"` on that payload ≡ 0). Reading the list, a user could not learn that the
rows are not skill records, that nothing is installed, or where a row is dropped from.

指挥 ruled (2026-09-25) that the store **stays inert** — shape C, no promote/install exit. This unit
does not add one: it prints the fact on the list instead, next to the rows it is about.

RED before this change, by observation: the bare list carried no such sentence (`"(none)"` and the
rows only), so `test_the_list_says...` failed on the missing sentence.
"""

from __future__ import annotations

import json

from coworker.home import cli as home_cli

SAID = "parked ideas, not skills: nothing above is installed"


def seed(state, *names: str) -> None:
    (state / "skills-proposals.json").write_text(
        json.dumps(
            {
                "proposals": [
                    {"name": n, "description": f"{n} does something", "source": "reflection"}
                    for n in names
                ]
            }
        ),
        encoding="utf-8",
    )


def run(argv, capsys):
    code = home_cli.main(argv)
    return code, capsys.readouterr().out


def test_the_list_says_what_these_rows_are_and_are_not(tmp_path, capsys):
    seed(tmp_path, "daily-report", "tone-check")

    code, out = run(["skills", "proposals", "--state-dir", str(tmp_path)], capsys)

    assert code == 0
    assert "daily-report" in out and "tone-check" in out
    assert SAID in out, "the rows must carry the fact that they are not skills"
    assert "skills proposals dismiss <name>" in out, "and where dropping one lives"


def test_an_empty_list_still_says_none_without_the_sentence(tmp_path, capsys):
    """No rows means nothing to explain — the footer is for the rows it sits under."""
    code, out = run(["skills", "proposals", "--state-dir", str(tmp_path)], capsys)

    assert code == 0
    assert "(none)" in out
    assert SAID not in out


def test_the_json_payload_is_unchanged(tmp_path, capsys):
    """A sentence for humans must not become a contract: the payload stays `{"proposals": [...]}`."""
    seed(tmp_path, "daily-report")

    code, out = run(
        ["skills", "proposals", "--state-dir", str(tmp_path), "--json"], capsys
    )

    body = json.loads(out)
    assert code == 0
    assert set(body) == {"proposals"}, "no new field on the machine-readable surface"
    assert body["proposals"][0]["name"] == "daily-report"
    assert SAID not in out, "the sentence belongs to the human output, not the JSON"


def test_dismissing_the_last_row_takes_the_sentence_with_it(tmp_path, capsys):
    seed(tmp_path, "daily-report", "tone-check")

    code, out = run(
        ["skills", "proposals", "dismiss", "daily-report", "--state-dir", str(tmp_path)], capsys
    )
    assert code == 0

    code, out = run(["skills", "proposals", "--state-dir", str(tmp_path)], capsys)
    assert code == 0 and "tone-check" in out and SAID in out, "one row left is still a row"

    code, out = run(
        ["skills", "proposals", "dismiss", "tone-check", "--state-dir", str(tmp_path)], capsys
    )
    assert code == 0

    code, out = run(["skills", "proposals", "--state-dir", str(tmp_path)], capsys)
    assert code == 0 and "(none)" in out and SAID not in out
    assert not (tmp_path / "skills").exists(), "nothing was installed at any point"


def test_the_list_states_the_cap_and_what_happens_past_it(tmp_path, capsys):
    """G4 · 指挥裁决 2026-09-26（④ 提案上限用户面＝要写明）: the bound is part of reading the list."""
    seed(tmp_path, "daily-report")

    code, out = run(["skills", "proposals", "--state-dir", str(tmp_path)], capsys)

    assert code == 0
    assert "keeps at most 50 parked ideas" in out, "the bound is stated where the rows are read"
    assert "dropped, not hidden" in out, "and it says what really happens past the cap"


def test_a_full_list_says_it_is_full(tmp_path, capsys):
    seed(tmp_path, *[f"idea-{i:02d}" for i in range(50)])

    code, out = run(["skills", "proposals", "--state-dir", str(tmp_path)], capsys)

    assert code == 0
    assert "(50 now, is full)" in out, "a full list says so, not silently 'N of 50'"


def test_the_cap_sentence_stays_out_of_the_json(tmp_path, capsys):
    """The machine-readable payload keeps its shape: no new field, no prose."""
    seed(tmp_path, "daily-report")

    code, out = run(["skills", "proposals", "--state-dir", str(tmp_path), "--json"], capsys)

    body = json.loads(out)
    assert code == 0 and set(body) == {"proposals"}
    assert "keeps at most" not in out

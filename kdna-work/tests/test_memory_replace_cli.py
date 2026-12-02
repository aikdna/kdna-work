"""The CLI printed a way out of a full memory file and had no verb for it.

Track G · G4 (2026-09-25), read at `35a90c43`: `BoundedFile._full` hands back
`_FREE_SPACE_HINT` (`coworker/memory/bounded.py:74-79`), which ends "...or use `memory replace`
to write a shorter version of the whole file", and the comment above it says that hint is
"Shown to whoever hits the cap (the reflection job, the CLI, the endpoint)". The action existed
three times over — `BoundedFile.replace`, `manager.bounded_memory_replace`
(`server/manager.py:9684`), `POST /v1/memory/bounded/{kind}/replace` (`server/app.py:1668`) —
but `kdna-work-home memory` offered only `ls/show/add/forget/merge` (parser `home/cli.py:1662`),
so the surface that prints the hint could not act on it. Phase-12 evidence §8 gives the reason
that is not cosmetic: the GUI never got a bounded-memory surface ("渲染仍是 CLI 与 JSON 端点"),
so the CLI is the only place a person can go.

RED before this change, by observation: `main(["memory", "replace", ...])` exited 2 with
`invalid choice: 'replace'`.
"""

from __future__ import annotations

import json

from coworker.home import cli as home_cli
from coworker.memory.bounded import PROFILE_CHAR_LIMIT

FILES = {"user_profile": "user_profile.md", "agent_notes": "agent_notes.md"}


def seed(state, kind: str, lines: list[str]) -> None:
    (state / "memory").mkdir(parents=True, exist_ok=True)
    (state / "memory" / FILES[kind]).write_text("\n".join(lines) + "\n", encoding="utf-8")


def stored(state, kind: str) -> list[str]:
    text = (state / "memory" / FILES[kind]).read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip()]


def run(argv, capsys):
    code = home_cli.main(argv)
    return code, capsys.readouterr().out


def test_replace_rewrites_the_whole_file_from_a_scratch_file(tmp_path, capsys):
    seed(tmp_path, "user_profile", ["likes terse answers", "writes Chinese", "wrote an old note"])
    scratch = tmp_path / "shorter.md"
    scratch.write_text("  likes terse answers  \n\nwrites Chinese\n", encoding="utf-8")

    code, out = run(
        [
            "memory", "replace", "user_profile", "--from-file", str(scratch),
            "--state-dir", str(tmp_path),
        ],
        capsys,
    )

    assert code == 0
    assert stored(tmp_path, "user_profile") == ["likes terse answers", "writes Chinese"]
    assert "rewrote user_profile from shorter.md" in out
    assert "3 → 2 lines" in out, "the report must say what it did, before → after"


def test_the_report_is_available_as_json_with_the_before_state(tmp_path, capsys):
    seed(tmp_path, "user_profile", ["one", "two", "three"])
    scratch = tmp_path / "n.md"
    scratch.write_text("only this\n", encoding="utf-8")

    code, out = run(
        [
            "memory", "replace", "user_profile", "--from-file", str(scratch),
            "--state-dir", str(tmp_path), "--json",
        ],
        capsys,
    )

    body = json.loads(out)
    assert code == 0
    assert body["kind"] == "user_profile" and body["replaced"] is True
    assert body["entries"] == 1 and body["before"] == {"entries": 3, "chars": 13}
    assert body["char_limit"] == PROFILE_CHAR_LIMIT


def test_the_refusal_hint_now_names_a_verb_the_cli_has(tmp_path, capsys):
    """The unit's whole point: hit the cap, read the way out, take it."""
    seed(tmp_path, "user_profile", ["x" * 300] * 4)  # 1203 chars: one more line overflows
    # A *distinct* 300-char line, because `add_many` dedupes: a duplicate would be a no-op
    # success and would prove nothing about the cap.
    overflow = "y" * 300

    code, out = run(
        ["memory", "add", "user_profile", overflow, "--state-dir", str(tmp_path)], capsys
    )
    assert code == home_cli.EXIT_REFUSED
    assert "memory replace" in out, "the way out the refusal names is the verb under test"

    scratch = tmp_path / "short.md"
    scratch.write_text("a single short line\n", encoding="utf-8")
    code, out = run(
        [
            "memory", "replace", "user_profile", "--from-file", str(scratch),
            "--state-dir", str(tmp_path),
        ],
        capsys,
    )
    assert code == 0
    assert stored(tmp_path, "user_profile") == ["a single short line"]

    # Freed means usable again — the outcome the hint promised.
    code, out = run(
        ["memory", "add", "user_profile", "a brand new note", "--state-dir", str(tmp_path)],
        capsys,
    )
    assert code == 0
    assert stored(tmp_path, "user_profile") == ["a single short line", "a brand new note"]


def test_an_empty_replacement_is_refused_because_it_would_empty_the_file(tmp_path, capsys):
    seed(tmp_path, "user_profile", ["keep me"])
    scratch = tmp_path / "blank.md"
    scratch.write_text("   \n\n\t\n", encoding="utf-8")

    code, out = run(
        [
            "memory", "replace", "user_profile", "--from-file", str(scratch),
            "--state-dir", str(tmp_path),
        ],
        capsys,
    )

    assert code == home_cli.EXIT_REFUSED
    assert "refused" in out and "memory forget" in out, "deleting is a different verb"
    assert stored(tmp_path, "user_profile") == ["keep me"], "a refused replace must change nothing"


def test_an_unreadable_source_is_refused_and_changes_nothing(tmp_path, capsys):
    seed(tmp_path, "user_profile", ["keep me"])

    code, out = run(
        [
            "memory", "replace", "user_profile", "--from-file", str(tmp_path / "absent.md"),
            "--state-dir", str(tmp_path),
        ],
        capsys,
    )

    assert code == home_cli.EXIT_REFUSED
    assert "refused" in out and "nothing was written" in out
    assert stored(tmp_path, "user_profile") == ["keep me"]


def test_an_over_cap_replacement_is_refused_with_the_numbers(tmp_path, capsys):
    """The store's own rule survives the new verb: still bounded, never truncated."""
    seed(tmp_path, "user_profile", ["keep me"])
    scratch = tmp_path / "huge.md"
    scratch.write_text("z" * (PROFILE_CHAR_LIMIT + 100) + "\n", encoding="utf-8")

    code, out = run(
        [
            "memory", "replace", "user_profile", "--from-file", str(scratch),
            "--state-dir", str(tmp_path),
        ],
        capsys,
    )

    assert code == home_cli.EXIT_REFUSED
    assert f"{PROFILE_CHAR_LIMIT + 100}/{PROFILE_CHAR_LIMIT}" in out, "the numbers must be shown"
    assert stored(tmp_path, "user_profile") == ["keep me"], "nothing dropped, nothing landed"


def test_an_unknown_kind_is_refused(tmp_path, capsys):
    scratch = tmp_path / "n.md"
    scratch.write_text("something\n", encoding="utf-8")

    code, out = run(
        [
            "memory", "replace", "not_a_kind", "--from-file", str(scratch),
            "--state-dir", str(tmp_path),
        ],
        capsys,
    )

    assert code == home_cli.EXIT_INVALID
    assert "unknown bounded memory file" in out


def test_ls_names_the_way_out_when_a_file_is_full_and_stays_quiet_otherwise(tmp_path, capsys):
    seed(tmp_path, "agent_notes", ["a small note"])
    code, out = run(["memory", "ls", "--state-dir", str(tmp_path)], capsys)
    assert code == 0 and "is full (" not in out, "a file with room must not be nagged about"

    seed(tmp_path, "user_profile", ["y" * PROFILE_CHAR_LIMIT])
    code, out = run(["memory", "ls", "--state-dir", str(tmp_path)], capsys)

    assert code == 0
    assert f"user_profile is full ({PROFILE_CHAR_LIMIT}/{PROFILE_CHAR_LIMIT} chars)" in out
    assert "`memory replace user_profile --from-file <file>`" in out
    assert "`memory forget user_profile" in out

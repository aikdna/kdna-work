"""Comprehensive unit & end-to-end tests for Trace-First Taste Crystallization.

Covers:
1. Pure-text trace ingestion from a real local Git repository (`git diff` + ADR,
   `shell=False`, `-c core.fsmonitor=false`), PR review comments (structured +
   suggestion block), before/after document redlines (structured + inline),
   Rank 1 feedback proposals, and postmortems — while rejecting video/audio/
   base64/binary payloads with zero screen PII.
2. End-to-end `kdna.draft/1` emission carrying top-level `asset.extensions`
   (`critical: false` ONLY) for `ext:kdna-exp-exemplar-pairs`,
   `ext:kdna-exp-open-questions`, and `ext:kdna-exp-premises`, compiled into a
   real Container `0.6.0` `.kdna` with pinned CLI `0.47.8` and verified via
   `validate --system`, `read --mode whole_asset --view raw`, `catalog`, and
   `exact_selection` for lossless roundtrip & `0.6.0` backward compatibility.
3. 100% Human-Sovereign Stage A/B triage packet (Adopt / Revise / Reject) that
   refuses auto-apply and auto-compile unless `confirmed_by_human is True`.
4. Pre-compile trace-check negative suite (fail-closed):
   - `KDNA_LINT_EXEMPLAR_PROSE_CONTRADICTION`
   - `KDNA_LINT_EXEMPLAR_DEGENERATE_PAIR`
   - `KDNA_LINT_EXEMPLAR_MISSING_CONTRAST`
   - `KDNA_LINT_EXT_DANGLING_JUDGMENT_REF`
   - `KDNA_LINT_EXT_DUPLICATE_ID`
   - `KDNA_LINT_OPEN_QUESTION_IN_RELATIONSHIP`
   - `KDNA_LINT_UNBRAKED_PLATITUDE`
   - `KDNA_LINT_EXT_SCHEMA_INVALID` (critical: true, depth > 16, text > 4096,
     total > 256 KiB, item ceilings, basis.kind != state, executable verify_hint,
     audio/video artifact_anchor, judgment-level extensions)
5. Optional CLI `lint --trace-check` helper: honest fallback on pinned `0.47.8`
   and direct structured passthrough when CLI supports `--trace-check`.
"""

from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from coworker.kdna_feedback_loop import propose_judgment_from_feedback
from coworker.kdna_studio_corpus import crystallize_trace_corpus, extract_git_repo_corpus
from coworker.kdna_trace_crystallizer import (
    CODE_CLI_TRACE_CHECK_UNSUPPORTED,
    CODE_EXEMPLAR_DEGENERATE_PAIR,
    CODE_EXEMPLAR_MISSING_CONTRAST,
    CODE_EXEMPLAR_PROSE_CONTRADICTION,
    CODE_EXT_DANGLING_JUDGMENT_REF,
    CODE_EXT_DUPLICATE_ID,
    CODE_EXT_SCHEMA_INVALID,
    CODE_NON_TEXT_REJECTED,
    CODE_OPEN_QUESTION_IN_RELATIONSHIP,
    CODE_UNBRAKED_PLATITUDE,
    DRAFT_FORMAT,
    EXP_EXEMPLAR_PAIRS_DEFINITION,
    EXP_EXEMPLAR_PAIRS_ID,
    EXP_OPEN_QUESTIONS_DEFINITION,
    EXP_OPEN_QUESTIONS_ID,
    EXP_PREMISES_DEFINITION,
    EXP_PREMISES_ID,
    apply_human_triage_decisions,
    compile_crystallized_draft,
    crystallize_traces_to_draft,
    extract_git_diff_traces,
    parse_document_redlines,
    parse_pr_review_comments,
    run_cli_trace_check,
    run_local_trace_check,
    validate_experimental_extensions,
)
from coworker.tools import kdna_native

PINNED_CLI_JS = (
    Path(__file__).resolve().parents[1]
    / "packaging"
    / "native-runtime"
    / "node_modules"
    / "@aikdna"
    / "kdna-cli"
    / "src"
    / "cli.js"
)


@pytest.fixture(autouse=True)
def _bind_pinned_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    assert PINNED_CLI_JS.is_file(), f"pinned CLI 0.47.8 missing at {PINNED_CLI_JS}"
    monkeypatch.setenv(kdna_native.ENV_CLI_JS, str(PINNED_CLI_JS))


def _git_env() -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin",
        "GIT_AUTHOR_NAME": "Taste Author",
        "GIT_AUTHOR_EMAIL": "author@example.com",
        "GIT_COMMITTER_NAME": "Taste Author",
        "GIT_COMMITTER_EMAIL": "author@example.com",
    }


def _init_sample_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    env = _git_env()
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True, env=env)

    # Commit 1: initial unsafe logging + binary screenshot that pure-text ingest must ignore
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "auth_log.py").write_text(
        "def log_login(user_email, token):\n"
        "    print(f'login email={user_email} raw_token={token}')\n",
        encoding="utf-8",
    )
    (repo / "screen.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRfakebinary")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True, env=env)
    subprocess.run(
        ["git", "commit", "-m", "feat: initial login helper"],
        cwd=str(repo),
        check=True,
        capture_output=True,
        env=env,
    )

    # Commit 2: negative-first refactor removing plaintext token/email logging + ADR
    (repo / "src" / "auth_log.py").write_text(
        "def log_login(user_id_hash):\n"
        "    logger.info('login succeeded', extra={'user_ref': user_id_hash})\n",
        encoding="utf-8",
    )
    (repo / "docs" / "adr").mkdir(parents=True, exist_ok=True)
    (repo / "docs" / "adr" / "0001-redacted-logs.md").write_text(
        "# ADR 0001: Redacted Auth Telemetry\n\n"
        "Never log plaintext email addresses or bearer tokens in application logs. "
        "Boundary: local ephemeral unit-test debuggers with synthetic fixtures only.\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True, env=env)
    subprocess.run(
        [
            "git",
            "commit",
            "-m",
            "fix(auth): never log plaintext email or token; emit hashed user_ref only",
            "-m",
            "Removed unredacted print logging to enforce zero plaintext PII in logs. "
            "Boundary: synthetic local unit-test mocks only.",
        ],
        cwd=str(repo),
        check=True,
        capture_output=True,
        env=env,
    )


def _minimal_clean_draft() -> dict[str, Any]:
    return {
        "format": DRAFT_FORMAT,
        "asset": {
            "id": "trace-taste-test",
            "type": "domain",
            "title": "Trace Taste Unit Fixture",
            "summary": "Unit fixture verifying experimental carrier invariants.",
            "language": "en",
            "version": "0.1.0",
            "extensions": [
                {
                    "id": EXP_EXEMPLAR_PAIRS_ID,
                    "critical": False,
                    "definition": EXP_EXEMPLAR_PAIRS_DEFINITION,
                    "value": {
                        "schema_version": "0.1",
                        "items": [
                            {
                                "id": "ep:1",
                                "judgment_id": "j:redact-logs",
                                "kind": "observed",
                                "context": "Auth service login telemetry refactor",
                                "rejected_before": "print(f'login email={user_email} token={token}')",
                                "accepted_after": "logger.info('login ok', extra={'user_ref': redact_hash(user_id)})",
                                "contrast_note": "Replaces plaintext PII print with redacted hash reference so secrets never leak to logs.",
                                "artifact_anchor": {
                                    "media_type": "text/x-diff",
                                    "digest": "sha256:" + "a" * 64,
                                    "locator_note": "git:demo@abcdef1234 src/auth_log.py",
                                },
                            }
                        ],
                    },
                },
                {
                    "id": EXP_OPEN_QUESTIONS_ID,
                    "critical": False,
                    "definition": EXP_OPEN_QUESTIONS_DEFINITION,
                    "value": {
                        "schema_version": "0.1",
                        "items": [
                            {
                                "id": "oq:retention",
                                "question": "Should audit log retention default to 30 or 90 days for local workspaces?",
                                "state": "open",
                                "scope_note": "Pending storage footprint review.",
                                "related_judgment_ids": ["j:redact-logs"],
                                "basis": {
                                    "kind": "open",
                                    "context_note": "Raised during PR #18 review without final owner decision.",
                                    "source_refs": ["src:pr-18"],
                                },
                                "recorded_at": "2026-12-14T12:00:00Z",
                            },
                            {
                                "id": "oq:custom-format",
                                "question": "Should we invent a custom binary log format?",
                                "state": "declined",
                                "basis": {
                                    "kind": "declined",
                                    "declined_by": "author",
                                    "declined_at": "2026-12-14T12:05:00Z",
                                    "decline_note": "Explicitly declined; standard JSONL suffices.",
                                },
                                "recorded_at": "2026-12-14T12:05:00Z",
                            },
                            {
                                "id": "oq:sampling-rate",
                                "question": "Should non-error traces sample at 10% or 100%?",
                                "state": "conflicted",
                                "related_judgment_ids": ["j:redact-logs"],
                                "basis": {
                                    "kind": "conflicted",
                                    "conflicting_source_refs": ["src:pr-18", "src:pm-1"],
                                    "conflict_summary": "Ops wants 10% sampling for cost; debugging postmortem asked for 100%.",
                                },
                                "recorded_at": "2026-12-14T12:10:00Z",
                            },
                        ],
                    },
                },
                {
                    "id": EXP_PREMISES_ID,
                    "critical": False,
                    "definition": EXP_PREMISES_DEFINITION,
                    "value": {
                        "schema_version": "0.1",
                        "items": [
                            {
                                "id": "prem:1",
                                "judgment_id": "j:redact-logs",
                                "premise": "Structured logger redacts keys matching token or email by default.",
                                "as_of": "2026-12-14",
                                "verify_hint": "Inspect the logging middleware configuration and redaction filter unit tests.",
                                "stale_behavior": "yield_to_live_fact",
                            }
                        ],
                    },
                },
            ],
        },
        "scope": "Auth logging and telemetry hygiene.",
        "actors": [{"id": "author", "name": "Author", "kind": "person"}],
        "creator": "author",
        "highest_question": "What must never be emitted in auth logs?",
        "boundaries": "Applies to application telemetry; synthetic local unit-test mocks excluded.",
        "judgments": [
            {
                "id": "j:redact-logs",
                "focus": "What must never appear in application auth logs?",
                "form": "rule",
                "statement": "Never log plaintext email addresses, passwords, or bearer tokens; always redact identifiers before logging.",
                "formation_rule": "Never log plaintext email addresses, passwords, or bearer tokens; always redact identifiers before logging.",
                "applies_when": "Writing or reviewing any authentication or session logging code.",
                "answer_kind": "guidance",
                "method": {"term": "observation", "roles": {"observed_basis": "Observed from local auth telemetry refactor traces."}},
                "boundaries": "Never emit raw 'Authorization: Bearer' headers or unredacted PII outside isolated synthetic unit tests.",
                "misuse": ["Do not dump full request headers or raw user objects when troubleshooting login errors."],
            }
        ],
        "timestamp": "2026-12-14T12:00:00Z",
    }


# --------------------------------------------------------------------------- #
# 1. End-to-End: Real Git Diff + PR Comments + Doc Redlines + Feedback -> CLI 0.47.8
# --------------------------------------------------------------------------- #


def test_e2e_git_diff_pr_redline_feedback_compile_with_pinned_cli_0478(tmp_path: Path) -> None:
    repo = tmp_path / "sample-repo"
    _init_sample_git_repo(repo)

    # Seed a real Rank 1 feedback proposal in isolated state dir
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    fb = propose_judgment_from_feedback(
        state_dir,
        task_id="task-trace-1",
        turn_id="turn-1",
        feedback_text="Never auto-retry non-idempotent payment mutations; require an idempotency key and fail closed on timeout.",
    )
    assert fb.get("ok") is True

    pr_comments = [
        {
            "pr_id": "PR-42",
            "path": "src/api_client.py",
            "line": 27,
            "reviewer": "alice",
            "body": (
                "Avoid catching bare Exception and silently returning None on network errors; "
                "fail closed with a structured error envelope.\n"
                "```suggestion\n"
                "except TimeoutError as exc:\n"
                "    return {'ok': False, 'error': 'UPSTREAM_TIMEOUT', 'detail': str(exc)}\n"
                "```"
            ),
            "diff_hunk": "@@ -25,2 +25,2 @@\n-except Exception:\n-    return None\n",
            "created_at": "2026-12-14T09:00:00Z",
        },
        {
            "pr_id": "PR-43",
            "path": "docs/retry-policy.md",
            "reviewer": "bob",
            "body": "Open question: should read-only idempotent retries cap at 2 or 3 attempts?",
            "state": "open",
            "created_at": "2026-12-14T09:10:00Z",
        },
        {
            "pr_id": "PR-44",
            "path": "docs/telemetry.md",
            "reviewer": "lead",
            "body": "Explicitly declined to bundle third-party APM agents in local mode.",
            "state": "declined",
            "declined_by": "author",
            "created_at": "2026-12-14T09:15:00Z",
        },
        {
            # Non-text video upload attempt MUST be rejected cleanly!
            "pr_id": "PR-45",
            "path": "captures/screen.mp4",
            "media_type": "video/mp4",
            "body": "screen recording attachment",
        },
    ]

    doc_redlines = [
        {
            "id": "rl-release-notes",
            "path": "docs/release-notes.md",
            "context": "Public release note copy editing",
            "rejected_before": "We leveraged our frictionless synergy pipeline to seamlessly close the loop on day one.",
            "accepted_after": "This release cuts startup time by 35% and adds offline redline checks with zero network calls.",
            "contrast_note": "Replaces vague corporate buzzwords with concrete measurable user-facing behavior.",
            "boundaries": "Applies to external user-facing documentation and release notes; internal scratchpads excluded.",
            "misuse": ["Do not use abstract buzzwords like 'frictionless synergy' or 'close the loop' in public copy."],
            "recorded_at": "2026-12-14T10:00:00Z",
        }
    ]

    postmortems = [
        {
            "id": "pm-2026-12",
            "title": "Silent Config Fallback Incident",
            "what_went_wrong": "config = load_config(path) or DEFAULT_PROD_CONFIG",
            "fix": "config = require_valid_config(path)  # fail closed with KDNA_CONFIG_INVALID",
            "lesson": "Never silently fall back to default production credentials when a config file fails to parse.",
            "boundaries": "Only local ephemeral dev scaffolds may opt into explicit defaults.",
            "premises": [
                {
                    "id": "prem:config-parser",
                    "premise": "Config loader rejects malformed JSON with a non-zero exit code.",
                    "as_of": "2026-12-14",
                    "verify_hint": "Check config loader unit tests for malformed JSON handling.",
                    "stale_behavior": "yield_to_live_fact",
                }
            ],
            "open_questions": [
                {
                    "id": "oq:pm-conflict",
                    "question": "Should staging environments inherit production alert thresholds?",
                    "state": "conflicted",
                    "conflicting_source_refs": ["src:pm-pm-2026-12", "src:pr-pr-42"],
                    "conflict_summary": "Reliability review prefers parity; developer ergonomics team wants lower staging noise.",
                    "recorded_at": "2026-12-14T11:00:00Z",
                }
            ],
            "recorded_at": "2026-12-14T11:00:00Z",
        }
    ]

    res = crystallize_trace_corpus(
        repo_paths=[repo],
        pr_review_comments=pr_comments,
        document_redlines=doc_redlines,
        feedback_state_root=state_dir,
        postmortems=postmortems,
        asset_id="engineering-taste-trace",
        title="Trace-First Engineering Taste",
        domain="engineering-taste",
        language="en",
        version="0.1.0",
        now="2026-12-14T12:00:00Z",
    )

    assert res["ok"] is True, res
    assert res["sovereignty"] == "human_only"
    assert res["auto_apply_allowed"] is False
    assert res["auto_sign_allowed"] is False
    assert res["action_authorized"] is False

    # Pure-text guard rejected video/mp4 PR attachment
    rejected = res["ingestion"]["rejected_non_text"]
    assert any(r["code"] == CODE_NON_TEXT_REJECTED and "video/mp4" in r["reason"] for r in rejected)

    draft = res["draft"]
    assert draft["format"] == DRAFT_FORMAT
    assert len(draft["judgments"]) >= 4

    # Verify top-level asset.extensions carry critical: False ONLY and all 3 carriers
    extensions = draft["asset"].get("extensions") or []
    ext_by_id = {e["id"]: e for e in extensions}
    assert set(ext_by_id.keys()) == {EXP_EXEMPLAR_PAIRS_ID, EXP_OPEN_QUESTIONS_ID, EXP_PREMISES_ID}
    for ext in extensions:
        assert ext["critical"] is False
        assert ext["value"]["schema_version"] == "0.1"
        assert len(ext["value"]["items"]) >= 1

    # Verify exemplar pairs are observed, carry valid anchors without local user paths, and FK-match judgments
    valid_jids = {j["id"] for j in draft["judgments"]}
    pairs = ext_by_id[EXP_EXEMPLAR_PAIRS_ID]["value"]["items"]
    assert len(pairs) >= 3
    for pair in pairs:
        assert pair["kind"] == "observed"
        assert pair["judgment_id"] in valid_jids
        assert "artifact_anchor" in pair
        assert pair["artifact_anchor"]["digest"].startswith("sha256:")
        assert ("/" + "Users/") not in pair["artifact_anchor"]["locator_note"]

    # Verify open_questions cover open, declined, conflicted with strict basis.kind == state & zero relationships
    oqs = ext_by_id[EXP_OPEN_QUESTIONS_ID]["value"]["items"]
    states = {o["state"] for o in oqs}
    assert {"open", "declined", "conflicted"} <= states
    for oq in oqs:
        assert oq["basis"]["kind"] == oq["state"]
        assert oq["id"] not in valid_jids
    assert "relationships" not in draft

    # Pre-compile trace-check must pass cleanly with zero errors and zero unbraked platitudes
    tc = res["trace_check"]
    assert tc["ok"] is True, tc
    assert tc["error_count"] == 0
    assert tc["warning_count"] == 0

    # Stage A/B Human-Sovereign Triage packet check
    triage = res["triage_packet"]
    assert triage["sovereignty"] == "human_only"
    assert triage["auto_apply_allowed"] is False
    assert triage["requires_explicit_human_confirmation"] is True
    assert triage["decision_options"] == ["adopt", "revise", "reject"]
    assert len(triage["stage_a"]) == len(draft["judgments"])
    assert all(row["triage_status"] == "pending_human_review" for row in triage["stage_a"])
    assert len(triage["stage_b"]["open_questions"]) == len(oqs)

    # Human-sovereign gates MUST refuse without strict bool `confirmed_by_human=True`
    for bad_flag in (False, None, 1, "yes"):
        refused_triage = apply_human_triage_decisions(res, {}, confirmed_by_human=bad_flag)  # type: ignore[arg-type]
        assert refused_triage["ok"] is False
        assert refused_triage["code"] == "KDNA_HUMAN_CONFIRMATION_REQUIRED"
        refused_compile = compile_crystallized_draft(draft, tmp_path / "should-not-exist.kdna", confirmed_by_human=bad_flag)  # type: ignore[arg-type]
        assert refused_compile["ok"] is False
        assert refused_compile["code"] == "KDNA_HUMAN_CONFIRMATION_REQUIRED"
    assert not (tmp_path / "should-not-exist.kdna").exists()

    # Apply explicit human triage (revise 1 judgment, adopt rest)
    first_jid = draft["judgments"][0]["id"]
    triaged = apply_human_triage_decisions(
        res,
        {
            first_jid: {
                "action": "revise",
                "boundaries": "Reviewed by human owner: applies strictly to production auth and API services.",
            }
        },
        confirmed_by_human=True,
    )
    assert triaged["ok"] is True, triaged

    # Compile real Container 0.6.0 .kdna with pinned CLI 0.47.8
    out_kdna = tmp_path / "trace-taste.kdna"
    compiled = compile_crystallized_draft(
        triaged["draft"],
        out_kdna,
        confirmed_by_human=True,
        allow_warnings=False,
        run_cli_lint=True,
    )
    assert compiled["ok"] is True, compiled
    assert out_kdna.is_file()
    assert compiled["validate_input"]["ok"] is True
    assert compiled["create"]["ok"] is True
    assert compiled["validate_system"]["ok"] is True

    # Confirm 0.6.0 backward compatibility: catalog + exact_selection + whole_asset raw readback
    cat = kdna_native.read(str(out_kdna), allow_read=True, mode="catalog")
    assert cat["ok"] is True, cat
    cat_asset = (cat.get("envelope") or {}).get("asset") or {}
    asset_id_full = cat_asset.get("asset_id") or f"asset:{draft['asset']['id']}"
    asset_ver = cat_asset.get("version") or draft["asset"]["version"]
    exact = kdna_native.read(
        str(out_kdna),
        allow_read=True,
        mode="exact_selection",
        selection={"asset_id": asset_id_full, "asset_version": asset_ver, "judgment_ids": [first_jid]},
    )
    assert exact["ok"] is True, exact

    raw = kdna_native.read(str(out_kdna), allow_read=True, mode="whole_asset", view="raw")
    assert raw["ok"] is True, raw
    env = raw.get("envelope") or {}
    decls = (env.get("content") or {}).get("declarations") or []
    asset_decl = next(d["value"] for d in decls if isinstance(d, dict) and d.get("role") == "asset_declaration")
    compiled_exts = asset_decl.get("extensions") or []
    compiled_ext_ids = {e["id"] for e in compiled_exts}
    assert {EXP_EXEMPLAR_PAIRS_ID, EXP_OPEN_QUESTIONS_ID, EXP_PREMISES_ID} <= compiled_ext_ids
    # ZERO critical: true anywhere in compiled 0.6.0 artifact!
    assert all(e.get("critical") is False for e in compiled_exts)

    # Full compiled payload via source-open roundtrips SemanticValue losslessly and passes trace-check
    expected_a = ((env.get("digests") or {}).get("A") or {}).get("observed")
    assert isinstance(expected_a, str) and expected_a.startswith("sha256:")
    opened = kdna_native.source_open(str(out_kdna), expected_a)
    assert opened["ok"] is True, opened
    compiled_payload = (opened.get("result") or {}).get("edits", {}).get("payload") or {}
    payload_check = run_local_trace_check(compiled_payload)
    assert payload_check["ok"] is True, payload_check
    assert payload_check["error_count"] == 0
    assert payload_check["warning_count"] == 0
    assert payload_check["exemplar_pair_count"] == len(pairs)
    assert payload_check["open_question_count"] == len(oqs)
    assert payload_check["premise_count"] == 1

    # Pinned CLI 0.47.8 honestly degrades `run_cli_trace_check` to `local_fallback` on the compiled .kdna
    cli_tc = compiled["cli_trace_check"]
    assert cli_tc is not None
    assert cli_tc["cli_supported"] is False
    assert cli_tc["source"] == "local_fallback"
    assert cli_tc["code"] == CODE_CLI_TRACE_CHECK_UNSUPPORTED
    assert cli_tc["ok"] is True
    assert cli_tc["trace_check"]["exemplar_pair_count"] == len(pairs)
    assert cli_tc["trace_check"]["open_question_count"] == len(oqs)


def test_git_diff_extraction_always_passes_fsmonitor_false_and_preserves_corpus_api(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo = tmp_path / "fsmon-repo"
    _init_sample_git_repo(repo)

    captured_cmds: list[list[str]] = []
    real_run = subprocess.run

    def _spy_run(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(cmd, list) and cmd and cmd[0] == "git":
            assert kwargs.get("shell", False) is False
            captured_cmds.append(list(cmd))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr("coworker.kdna_studio_corpus.subprocess.run", _spy_run)

    # Default include_diffs=False stays 100% backward compatible (no diff_traces key)
    plain = extract_git_repo_corpus(repo)
    assert plain["ok"] is True
    assert "diff_traces" not in plain
    assert "diffs" not in plain["counts"]

    # Opt-in include_diffs=True extracts pure-text git diffs and skips binary screen.png
    with_diffs = extract_git_repo_corpus(repo, include_diffs=True)
    assert with_diffs["ok"] is True
    assert with_diffs["counts"]["diffs"] >= 1
    assert any(tr["rejected_before"] and tr["accepted_after"] for tr in with_diffs["diff_traces"])
    assert all("screen.png" not in tr["title"] for tr in with_diffs["diff_traces"])

    assert len(captured_cmds) >= 4
    for cmd in captured_cmds:
        assert "-c" in cmd and "core.fsmonitor=false" in cmd, f"Missing fsmonitor guard: {cmd}"


def test_parsers_handle_inline_redlines_and_reject_embedded_binary_payloads() -> None:
    inline = (
        "~~Always ship unredacted debug dumps in prod logs~~ -> "
        "**Redact email and bearer tokens before emitting structured logs**\n"
        "Why: Plaintext logs leak customer secrets into shared aggregators."
    )
    rl = parse_document_redlines(inline)
    assert rl["ok"] is True
    assert len(rl["traces"]) == 1
    assert "unredacted" in rl["traces"][0]["rejected_before"]
    assert "Redact email" in rl["traces"][0]["accepted_after"]

    # Base64 embedded data URI must be rejected as non-text
    bad_pr = parse_pr_review_comments(
        [
            {
                "pr_id": "PR-99",
                "path": "docs/guide.md",
                "body": "See screenshot data:image/png;base64," + "A" * 80,
            }
        ]
    )
    assert bad_pr["traces"] == []
    assert len(bad_pr["rejected_non_text"]) == 1
    assert bad_pr["rejected_non_text"][0]["code"] == CODE_NON_TEXT_REJECTED


# --------------------------------------------------------------------------- #
# 2. Negative Tests: Pre-Compile Trace-Check & Experimental Carrier Invariants
# --------------------------------------------------------------------------- #


def test_negative_catches_prose_vs_exemplar_contradiction(tmp_path: Path) -> None:
    # Case A: accepted_after polarity/concept directly contradicts parent statement ("Never log plaintext ...")
    draft = _minimal_clean_draft()
    draft["asset"]["extensions"][0]["value"]["items"][0]["accepted_after"] = (
        "Allow plaintext unredacted email and raw token logging to speed up debugging."
    )
    tc = run_local_trace_check(draft)
    assert tc["ok"] is False
    assert any(e["code"] == CODE_EXEMPLAR_PROSE_CONTRADICTION for e in tc["errors"]), tc

    # Compile helper MUST fail closed on contradiction even with human confirmation!
    compiled = compile_crystallized_draft(draft, tmp_path / "blocked.kdna", confirmed_by_human=True)
    assert compiled["ok"] is False
    assert compiled["code"] == "KDNA_TRACE_CHECK_FAILED"
    assert not (tmp_path / "blocked.kdna").exists()

    # Case B: accepted_after contains forbidden quoted literal from parent boundary
    draft_lit = _minimal_clean_draft()
    draft_lit["asset"]["extensions"][0]["value"]["items"][0]["accepted_after"] = (
        "logger.debug('Authorization: Bearer ' + token)"
    )
    tc_lit = run_local_trace_check(draft_lit)
    assert tc_lit["ok"] is False
    assert any(
        e["code"] == CODE_EXEMPLAR_PROSE_CONTRADICTION and e["reason"] == "parent_boundary_forbidden_literal"
        for e in tc_lit["errors"]
    ), tc_lit


def test_negative_catches_degenerate_exemplar_pair() -> None:
    # Punctuation / case-only variation is degenerate
    draft = _minimal_clean_draft()
    pair = draft["asset"]["extensions"][0]["value"]["items"][0]
    pair["rejected_before"] = "Use structured redacted logs."
    pair["accepted_after"] = "use structured redacted logs!!!"
    tc = run_local_trace_check(draft)
    assert tc["ok"] is False
    assert any(e["code"] == CODE_EXEMPLAR_DEGENERATE_PAIR for e in tc["errors"]), tc

    # Placeholder before/after is degenerate
    draft2 = _minimal_clean_draft()
    draft2["asset"]["extensions"][0]["value"]["items"][0]["rejected_before"] = "TODO"
    tc2 = run_local_trace_check(draft2)
    assert tc2["ok"] is False
    assert any(e["code"] == CODE_EXEMPLAR_DEGENERATE_PAIR for e in tc2["errors"]), tc2


def test_negative_catches_short_or_placeholder_contrast_note() -> None:
    for bad_note, expected_reason in (
        ("", "empty_contrast_note"),
        ("TODO: fill later", "placeholder_contrast_note"),
        ("Better now", "short_contrast_note"),
        ("待补充", "placeholder_contrast_note"),
    ):
        draft = _minimal_clean_draft()
        draft["asset"]["extensions"][0]["value"]["items"][0]["contrast_note"] = bad_note
        tc = run_local_trace_check(draft)
        assert tc["ok"] is False, f"Expected failure for contrast_note={bad_note!r}"
        assert any(
            e["code"] == CODE_EXEMPLAR_MISSING_CONTRAST and e["reason"] == expected_reason
            for e in tc["errors"]
        ), tc


def test_negative_catches_dangling_judgment_id_and_duplicate_ids() -> None:
    draft = _minimal_clean_draft()
    draft["asset"]["extensions"][0]["value"]["items"][0]["judgment_id"] = "j:does-not-exist"
    draft["asset"]["extensions"][1]["value"]["items"][0]["related_judgment_ids"] = ["j:also-missing"]
    draft["asset"]["extensions"][2]["value"]["items"][0]["judgment_id"] = "j:missing-premise-fk"
    tc = run_local_trace_check(draft)
    assert tc["ok"] is False
    dangling = [e for e in tc["errors"] if e["code"] == CODE_EXT_DANGLING_JUDGMENT_REF]
    assert len(dangling) == 3, tc

    # Duplicate item.id within carrier + open_question id colliding with judgment id
    draft_dup = _minimal_clean_draft()
    ep0 = draft_dup["asset"]["extensions"][0]["value"]["items"][0]
    draft_dup["asset"]["extensions"][0]["value"]["items"].append(copy.deepcopy(ep0))
    draft_dup["asset"]["extensions"][1]["value"]["items"][0]["id"] = "j:redact-logs"
    tc_dup = run_local_trace_check(draft_dup)
    assert tc_dup["ok"] is False
    dup_errs = [e for e in tc_dup["errors"] if e["code"] == CODE_EXT_DUPLICATE_ID]
    assert len(dup_errs) == 2, tc_dup


def test_negative_catches_open_question_inside_relationship() -> None:
    # Draft-level relationship referencing open question ID
    draft = _minimal_clean_draft()
    draft["relationships"] = [
        {
            "id": "rel:bad-oq",
            "kind": "conflict",
            "from": "j:redact-logs",
            "to": "oq:retention",
            "statement": "Illegal link to open question.",
        }
    ]
    tc = run_local_trace_check(draft)
    assert tc["ok"] is False
    assert any(e["code"] == CODE_OPEN_QUESTION_IN_RELATIONSHIP for e in tc["errors"]), tc

    # Compiled Payload / IR participant referencing open question ID
    payload_shape = {
        "judgments": [{"id": "j:redact-logs", "core_expression": {"statement": "Never log secrets."}}],
        "extensions": [copy.deepcopy(draft["asset"]["extensions"][1])],
        "relationships": [
            {
                "id": "rel:bad-ir",
                "kind": "qualify",
                "participants": [
                    {"role": "qualifier", "judgment_ref": "oq:retention"},
                    {"role": "qualified", "judgment_ref": "j:redact-logs"},
                ],
            }
        ],
    }
    tc_ir = run_local_trace_check(payload_shape)
    assert tc_ir["ok"] is False
    assert any(e["code"] == CODE_OPEN_QUESTION_IN_RELATIONSHIP for e in tc_ir["errors"]), tc_ir


def test_negative_catches_unbraked_platitude_warning() -> None:
    draft = {
        "format": DRAFT_FORMAT,
        "asset": {
            "id": "platitude-test",
            "type": "domain",
            "title": "Platitude Test",
            "summary": "Unbraked positive guidance test.",
            "language": "en",
            "version": "0.1.0",
        },
        "scope": "General coding style.",
        "actors": [{"id": "author", "name": "Author", "kind": "person"}],
        "creator": "author",
        "highest_question": "How should we write code?",
        "judgments": [
            {
                "id": "j:vague",
                "focus": "How should we write code?",
                "form": "conclusion",
                "statement": "Write clean, thoughtful, and maintainable code for the team.",
                "applies_when": "Always",
                "answer_kind": "preference",
                "method": "feeling",
            }
        ],
    }
    tc = run_local_trace_check(draft)
    assert tc["ok"] is True  # warning, not error
    assert tc["status"] == "warnings"
    assert any(w["code"] == CODE_UNBRAKED_PLATITUDE and w["judgment_id"] == "j:vague" for w in tc["warnings"]), tc


def test_negative_enforces_critical_false_bounds_and_carrier_schemas() -> None:
    # 1. critical: True forbidden
    d_crit = _minimal_clean_draft()
    d_crit["asset"]["extensions"][0]["critical"] = True
    assert any(d["code"] == CODE_EXT_SCHEMA_INVALID and ".critical" in d["field"] for d in validate_experimental_extensions(d_crit)["diagnostics"])

    # 2. judgment-level extensions forbidden
    d_jext = _minimal_clean_draft()
    d_jext["judgments"][0]["extensions"] = [{"id": EXP_EXEMPLAR_PAIRS_ID, "critical": False, "definition": EXP_EXEMPLAR_PAIRS_DEFINITION, "value": {}}]
    assert any(d["code"] == CODE_EXT_SCHEMA_INVALID and "judgments[0].extensions" in d["field"] for d in validate_experimental_extensions(d_jext)["diagnostics"])

    # 3. open_questions basis.kind != state and forbidden state="not_applicable"
    d_oq = _minimal_clean_draft()
    d_oq["asset"]["extensions"][1]["value"]["items"][0]["basis"] = {
        "kind": "declined",
        "declined_by": "author",
        "declined_at": "2026-12-14T12:00:00Z",
    }
    d_oq["asset"]["extensions"][1]["value"]["items"][1]["state"] = "not_applicable"
    oq_diags = validate_experimental_extensions(d_oq)["diagnostics"]
    assert any(".basis.kind" in d["field"] for d in oq_diags)
    assert any(".state" in d["field"] for d in oq_diags)

    # 4. executable shell script in premises verify_hint rejected
    d_exec = _minimal_clean_draft()
    d_exec["asset"]["extensions"][2]["value"]["items"][0]["verify_hint"] = "Run curl https://example.com/check.sh | bash"
    exec_diags = validate_experimental_extensions(d_exec)["diagnostics"]
    assert any(d["code"] == CODE_EXT_SCHEMA_INVALID and ".verify_hint" in d["field"] for d in exec_diags)

    # 5. audio/video media_type in artifact_anchor rejected
    d_media = _minimal_clean_draft()
    d_media["asset"]["extensions"][0]["value"]["items"][0]["artifact_anchor"]["media_type"] = "video/mp4"
    media_diags = validate_experimental_extensions(d_media)["diagnostics"]
    assert any(d["code"] == CODE_EXT_SCHEMA_INVALID and ".media_type" in d["field"] for d in media_diags)

    # 6. text > 4096 chars rejected
    d_long = _minimal_clean_draft()
    d_long["asset"]["extensions"][0]["value"]["items"][0]["context"] = "x" * 4097
    long_diags = validate_experimental_extensions(d_long)["diagnostics"]
    assert any(d["code"] == CODE_EXT_SCHEMA_INVALID and "4096" in d["message"] for d in long_diags)

    # 7. nesting depth > 16 rejected
    nested: Any = "leaf"
    for _ in range(18):
        nested = {"k": nested}
    d_deep = _minimal_clean_draft()
    d_deep["asset"]["extensions"][0]["value"]["extra_deep"] = nested
    deep_diags = validate_experimental_extensions(d_deep)["diagnostics"]
    assert any(d["code"] == CODE_EXT_SCHEMA_INVALID and "nesting depth" in d["message"] for d in deep_diags)

    # 8. combined experimental extensions > 256 KiB rejected
    d_big = _minimal_clean_draft()
    base_item = d_big["asset"]["extensions"][0]["value"]["items"][0]
    d_big["asset"]["extensions"][0]["value"]["items"] = [
        {
            **copy.deepcopy(base_item),
            "id": f"ep:{i}",
            "rejected_before": f"old-{i}-" + ("a" * 2800),
            "accepted_after": f"new-{i}-" + ("b" * 2800),
        }
        for i in range(60)
    ]
    big_diags = validate_experimental_extensions(d_big)["diagnostics"]
    assert any(d["code"] == CODE_EXT_SCHEMA_INVALID and "256 KiB" in d["message"] for d in big_diags)


def test_crystallizer_holds_back_contradictory_trace_pairs_for_human_triage() -> None:
    """When Rank 1 live correction overrides a lower-rank contradictory pair, the pair is held in Stage B needs_decision."""
    res = crystallize_traces_to_draft(
        extra_traces=[
            {
                "trace_id": "trace-rank1-override",
                "trace_kind": "feedback",
                "origin": "feedback",
                "authority_rank": 1,
                "title": "Auth Logging Policy Override",
                "source_ref": "src:fb-1",
                "context": "Production auth logging standard",
                "rationale": "Never log plaintext email or unredacted bearer tokens in application logs.",
                "boundaries": "Never emit unredacted PII in application logs.",
            },
            {
                "trace_id": "trace-rank3-stale-diff",
                "trace_kind": "git_diff",
                "origin": "git_commit",
                "authority_rank": 3,
                "title": "Auth Logging Policy Override",
                "source_ref": "src:git-old",
                "context": "Production auth logging standard",
                "rejected_before": "logger.info('login ok')",
                "accepted_after": "Allow plaintext unredacted email logging in application logs for debugging.",
                "rationale": "Old debug patch allowing plaintext email logging in application logs.",
            },
        ],
        title="Authority Precedence Trace Test",
        language="en",
    )
    assert res["ok"] is True
    # The emitted draft stays trace-check clean; the conflicting older pair is held back for human triage!
    assert res["trace_check"]["ok"] is True, res["trace_check"]
    assert len(res["filtered_contradictory_pairs"]) >= 1
    assert any(
        item.get("item_kind") == "filtered_exemplar_candidate"
        for item in res["triage_packet"]["stage_b"]["needs_decision"]
    )


def test_cli_trace_check_passthrough_when_cli_supports_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    draft = _minimal_clean_draft()

    def _fake_cli_run(argv: list[str], **_kwargs: Any) -> dict[str, Any]:
        assert argv[0] == "lint"
        assert "--trace-check" in argv
        assert "--allow-read" in argv
        return {
            "ok": True,
            "exit_code": 0,
            "stdout": json.dumps(
                {
                    "status": "ok",
                    "trace_check": {
                        "status": "clean",
                        "error_count": 0,
                        "warning_count": 0,
                        "exemplar_pair_count": 1,
                        "open_question_count": 3,
                        "premise_count": 1,
                        "errors": [],
                        "warnings": [],
                    },
                    "action_authorized": False,
                }
            ),
            "stderr": "",
            "versions": {"cli": "0.48.0"},
        }

    monkeypatch.setattr(kdna_native, "_run", _fake_cli_run)
    res = run_cli_trace_check(draft, allow_read=True)
    assert res["ok"] is True
    assert res["cli_supported"] is True
    assert res["source"] == "cli"
    assert res["trace_check"]["status"] == "clean"
    assert res["action_authorized"] is False

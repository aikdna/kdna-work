# Changelog

All notable changes to KDNA Work will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.9] Preview

### Added

- Added full sidebar project lifecycle management behind the unified `⋮` row menu (hover, keyboard focus, touch, and right-click): open Project Home, pin/unpin (pinned projects sort first), inline rename, archive/unarchive with a collapsible **Archived projects** section, and a safe-delete confirmation dialog that removes only internal project records while preserving 100% of files inside `project.workspace` (with an **Open folder** action and an **Archive instead** fallback).
- Extended owner-initiated project organization (pin, rename, archive/unarchive, workspace reveal, and safe project-record delete) to both ordinary projects and Super Assistant-created projects (`assistant_origin`) while preserving cross-account isolation, running-task refusal, and dirty/unmerged git worktree guards (`schema_version: 15`).
- Added the current app version row and an optional red update badge/dot in the bottom-left account/local-mode menu, clicking straight through to the Update Center.

### Fixed

- Fixed native HTML `title` tooltips leaking onto or beside open sidebar session `⋮` menus by portaling `RowMenuPanel` to `document.body` and scoping session title tooltips strictly to the truncated title span while closed.
- Aligned bundled Whitepaper `2.1.0` card metadata (`40` judgments) and preloaded `office_document` guidance/tooling for lightweight models handling Office file turns.

## [0.1.8] Preview

### Added

- Upgraded the bundled KDNA native toolchain to `@aikdna/kdna-cli@0.47.5` (`@aikdna/kdna-core@0.37.15`, `@aikdna/kdna-read@0.13.9`) on Node 22 LTS (`v22.23.5`) with refreshed `kdna-reader-browser` bundles and Container 0.6.0 Whitepaper `2.1.0` support.
- Wired `0.47.5` native consumption primitives: bounded `--mode overview`, safety-first `--budget-strategy degrade` (`compact/1.2.0` + `truncation_diagnostic`), targeted `--expand-target`, persistent `--session` pooling, `artifact_digest` bilingual disambiguation, and POSIX `--password-fd` pipe transport for protected `.kdna` assets.
- Added the reproducible 4-arm real-deliverable KDNA consumption benchmark harness (`kdna-work/bench/kdna_consumption_benchmark/`).

### Changed

- Implemented the Cross-Client KDNA Consumption Contract: 100% encrypted-vs-plaintext projection and boundary-check parity, 4-tier memory-vs-`.kdna` arbitration with explicit tension surfacing, `[A1]/[A2]` multi-asset isolation, full-closure citation verification (`selected ∪ related_judgments`), bounded concurrent `web/research` fetching, scoped `_NAMED_TITLE` claim filtering, standardized `TURN_END.timing_ms`, and intermediate-step low-thinking provider budgets (keeping main reply defaults untouched).
- Retired and removed the legacy `vendor/kdna-python-sdk/` tree; all Container `0.6.0` operations route natively through the bundled `@aikdna/kdna-cli@0.47.5`.
- Completed brand unification to `AIKDNA ID` across code, docs, UI, and `TRADEMARK.md`, refreshed `NOTICE`, `docs/CONFIGURATION.md`, `README.md`, and `README.zh-CN.md` (with MCP `0.8.9` and `dl.aikdna.com` mirror configuration).

### Security

- Disabled `withGlobalTauri` (`false`) in `tauri.conf.json` and migrated desktop IPC calls to `@tauri-apps/api`.
- Enforced a strict shell allowlist (`validate_allowed_shell`) in `terminal_spawn` (`src-tauri/src/terminal.rs`).
- Pinned all third-party GitHub Actions in `ci.yml` and `release.yml` to immutable 40-character commit SHAs and sanitized E2E test fixture emails to `@example.com`.

## [0.1.7] Preview

### Security

- Hardened `execute_goal` verification execution to run through the sandboxed/sanitized session `Executor` instead of raw `subprocess.run(..., shell=True)`, stripping `COWORKER_*` and API/credential environment variables, classifying verification-bearing `execute_goal` calls as `RiskClass.EXEC`, and covering `verify_command`, `verification_command`, and persisted `goal.contract.verification_command` in `proposed_command()` and Hard-Floor enforcement.
- Hardened the attach-client proxy (`coworker/server/attach.py`) with shared `enforce_host_and_origin` DNS-rebinding/Origin guards on HTTP and WebSocket connections, strict restriction of `?token=` query auth to `GET/HEAD /v1/sessions/*/artifacts/stream`, zero `upstream.token` injection on unauthenticated requests (including `/v1/health`), and streaming chunked request-body size limiting.

## [0.1.6] Preview

### Fixed

- Reduced the macOS arm64 installer size by ~54 MB (~155 MB uncompressed app) by excluding dev/browser test packages (`playwright`, `pytest`, `_pytest`) from the bundled sidecar and enforcing single-Node packaging gates (`_internal/kdna-native/bin/node` only).
- Removed private host commit provenance from `surfaces/gui/vendor/kdna-reader-browser/source.json` and added automated public-surface anti-regression checks.
- Backfilled the `[0.1.3]` changelog entry and unified public documentation and UI copy on `AIKDNA ID`.

## [0.1.5] Preview

- Start when the request is complete and collect necessary clarification in one submission.
- Show key progress below the user message and keep a single stop control in the composer.
- Continue authorized public searches in full-access mode. Check consequential claims against primary sources and put practical alternatives next to the choices they affect.
- Show file contents first when opening a result from a reply.
- Keep judgment reads relevant to the current task and preserve the source on explicit follow-up.
- Simplify the update notice and show download status from received data.

## [0.1.4]

### Fixed

- Work asks for access to the Soul KDNA key only when you choose to create or
  unlock Soul KDNA. The Judgment Asset Library and everyday Work remain
  available while Soul KDNA is locked.

## [0.1.3]

### Added

- In-app update checks under **Settings → Appearance → Check for updates** so
  users can review future versions and confirm before installing.

### Changed

- Completed tasks automatically fold away their execution steps while keeping
  every step expandable on demand.

## [0.1.2]

The **KDNA Work** desktop source became public under Apache-2.0 on December 2,
2026. The repository provides [source setup](README.md#run-from-source). Check
[GitHub Releases](https://github.com/aikdna/kdna-work/releases) for the signed
manual installer for Apple Silicon on macOS 13.5 or later.

### Added
- **Local use without an account**. Use your own model provider or local Ollama.
  The open-source distribution disables cloud identity.
- **Judgment-driven execution**. The desktop runtime includes KDNA Core
  `0.37.13`, Read `0.13.7`, and CLI `0.47.2`. File-bound KDNA MCP `0.8.7` is
  [available separately](docs/CONFIGURATION.md#4-mcp-servers-mcpjson).
- **Judgment Library and project conversations**. The Library opens by default
  and provides optional exploration and local preview. Project conversations
  keep messages, assignments, and expandable execution details in order.
- **Workspace Production & Safety**: Native Office document creation/editing
  (Word, Excel, PowerPoint, PDF), per-turn workspace diff & rewind checkpoints,
  git worktree isolation, approval ladder, POSIX hard kill switch, and local
  BrowserPane (CDP).
- **Local assistant**. Track plans, memory, and recent work. Review judgment
  candidates in KDNA Insights.
- **Global EN/ZH Parity**: Automatic OS locale detection with top-level EN/ZH
  toggle and bilingual macOS tray menu.
- **Public Security & CI Hardening**: Strict Tauri CSP, unconditional artifact
  sandbox CSP, Host/Origin DNS-rebinding guards, narrow `?token=` scope,
  automated public-surface hygiene gate (`scripts/check_public_surface.py`),
  and GitHub-hosted multi-platform CI (`backend`, `gui`, `rust`, `public-hygiene`).

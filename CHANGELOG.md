# Changelog

All notable changes to KDNA Work will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.1] Preview

### Changed

- **Early `0.x` Preview Boundary Convergence & Transparent Removal of `Soul KDNA` Cultivation**:
  - Removed the dedicated local `Soul KDNA` personal cultivation/creation/management module (`coworker/soul_kdna.py`, `soul_corpus.py`, `soul_import.py`, `server/soul_routes.py`, `SoulKdnaScreen`, `SoulImportMergeModal`, `src-tauri/src/os_auth.rs`, channel `soul_policy`/`allow_soul_extraction` controls, and Soul-exclusive tests) and updated `OPEN_CORE.md`, `README.md`, `README.zh-CN.md`, `ARCHITECTURE.md`, `CONTRIBUTING.md`, `SECURITY.md`, and `docs/channels/telegram.md` in the same PR so code and documentation stay 100% consistent.
  - Long-term personal `Soul KDNA` cultivation and cross-device E2EE personal sovereignty return upstream to **AIKDNA**. `KDNA Work` focuses on being a rock-solid general open-source Agent workstation even without mounting a `.kdna` file, while continuing permanently under Apache-2.0 to support **read-only mounting and consumption of arbitrary user-imported `.kdna` files** (including personal `.kdna` files exported from AIKDNA), `.kdna` Creation Studio, Embedded 3D Reader, Bi-Temporal Memory, Fragmented Notes, and Chat Channels (with zero `Views` opinion cards).
- **Consolidated `F-01/F-02` Selective Consumption & Locked Native Runtime (`@aikdna/kdna-cli@0.49.1` / `Core 0.39.1` / `Read 0.15.1` / MCP `0.10.3`)**:
  - Ships deterministic `F-01` safety circuit-breaker routing, `F-02` tri-state zero-entry routing (`asset_metadata_only` <= 512 B vs `out_of_domain`), `quality-contract.json` (`0.5` CJK weight), and refreshed embedded Reader browser bundles while preserving `kdna-envelope-aead.mjs` byte-for-byte and zero desktop cloud heartbeat.

### Added

- **Two Stranger-Runnable Multi-Step Autonomous E2E Examples (`examples/`)**:
  - `examples/01-general-agent-workspace-audit/`: Multi-step autonomous local workspace audit (no `.kdna` mounted) generating a structured audit checklist and code revision patch gated by KDNA Work's approval ladder and turn checkpoints.
  - `examples/02-kdna-guided-review-and-brakes/`: Read-only mounting of public `kdna-code-review-system` (`1.0.2`) proving `kdna@0.49.1` `F-02` tri-state routing, `F-01` safety circuit-breaker interception, and multi-step `.kdna`-guided PR review with verified `read_trace` provenance.

## [0.3.0] Preview

### Added

- **Phase 1A Ollama / Forge Fusion & Private Zero-Plaintext Staging**:
  - Added bounded-lookback `_ThinkStreamFilter` state machine (arbitrary chunk splits, nested/unclosed `<think>`, orphan `</think>` handling, prose preservation), cross-chunk `tool_calls` ID deduplication, and HTTP 200 error checking in `ollama_provider.py`.
  - Added hardware-tiered Ollama `num_ctx` (`16K`/`24K`/`32K`) and Forge output reserves (`2048`/`3072`/`4096`), decoupled `model_param_profile` (`<=4B` compact vs `9B` Forge full two-step KDNA rendering without overriding Modelfile anti-loop params), `/v2/` namespace resolution, and global-only `[forge]` privacy lock (`403 KDNA_FORGE_PRIVACY_LOCAL_MODEL_REQUIRED`, zero-plaintext staging).
  - Enforced an Ollama `num_predict >= 4096` floor whenever `kdna_create` is in the active tool surface (across both `OllamaProvider._payload` and outbound context budgeting in `engine.py`) so multi-judgment `kdna_create` JSON payloads never truncate on 16 GiB hardware.
- **Synced `quality-contract.json` `1.1.0` & Locked KDNA Native Runtime (`@aikdna/kdna-cli@0.49.0` / `Core 0.39.0` / `Read 0.15.0`) & MCP `0.10.2`**:
  - Synchronized `coworker/data/quality-contract.json` `1.1.0` byte-for-byte with `aikdna/kdna` and `aikdna/kdna-cli` with full Studio parity checks.
  - Upgraded the pinned native toolchain (`@aikdna/kdna-cli@0.49.0`, `@aikdna/kdna-core@0.39.0`, `@aikdna/kdna-read@0.15.0`, Option C+ default RFC-0024 Tier-1 plaintext framing, verified local index cache, Phase 1A R4 offline authoring tools, and U1-1..U1-4 fixes), rebuilt the embedded Reader browser bundles (`public-read.mjs`, `public-read-protected.mjs`, `public-unlock.mjs`), and updated the MCP template and readiness pin to `@aikdna/kdna-mcp-server@0.10.2`.

## [0.2.2] Preview

### Changed

- **Bundled Bilingual AIKDNA Whitepaper `2.2.2`**: Upgraded the offline bundled bilingual AIKDNA Whitepaper (`zh-CN` and `en`) from `2.2.1` to `2.2.2` (Container `0.6.0`, 44 judgments, 7 conflict brakes, 10 revisions).

- **Locked KDNA Native Runtime (`@aikdna/kdna-cli@0.48.0` / `Core 0.38.0` / `Read 0.14.0`) & MCP `0.10.0`**:
  - Upgraded the pinned native toolchain and rebuilt the embedded Reader browser bundles (`public-read.mjs`, `public-read-protected.mjs`, `public-unlock.mjs`) against live published `@aikdna/kdna-core@0.38.0` / `@aikdna/kdna-read@0.14.0`.
  - Aligned KDNA Studio authoring to single-source `kdna.quality-contract/1`, removed mechanical Chinese truncation, fabricated offline edges, and silent `auto_ready_clear` adoption, and wired `CRAFT_CHECKED` diagnostics into Stage B triage.
  - Upgraded native selective injection to preserve Tier-0 brake closures (`related_judgments`, `relationships`, `catalog_routing_summary`) and surface lightweight routing cues for large unmatched queries.
  - Updated the MCP template and readiness pin to `@aikdna/kdna-mcp-server@0.10.0`.
- **Locked KDNA Native Runtime (`@aikdna/kdna-cli@0.47.12` / `Core 0.37.18` / `Read 0.13.12`) & MCP `0.9.4`**:
  - Upgraded the pinned native toolchain to `@aikdna/kdna-cli@0.47.12` (unified `16 MiB` / `24 MiB` encrypted and decode ceilings, JSON `Reality > File` handling, `kdna read --all` byte guards, and native `extract-trace` raw-material adapters) while keeping explicit companion compatibility for `0.47.8`–`0.47.11`.
  - Updated the MCP template and readiness pin to `@aikdna/kdna-mcp-server@0.9.4` (still the slimmed 4-tool `kdna.catalog` / `kdna.read` / `kdna.diff` / `kdna.propose` surface).
  - Rebuilt the embedded Reader browser bundles against Core `0.37.18` / Read `0.13.12`.

## [0.2.1] Preview

### Added

- **Locked KDNA Native Runtime (`@aikdna/kdna-cli@0.47.11` / `Core 0.37.17` / `Read 0.13.11`) & Compact MCP `0.9.3`**:
  - Upgraded the pinned native KDNA toolchain to `@aikdna/kdna-cli@0.47.11` (including single-step `kdna read --all` for small assets, `kdna extract-trace`, `kdna lint --trace-check`, `kdna resolve --lock`, and OS keychain/command password sources) while keeping companion compatibility for `0.47.8`–`0.47.10`.
  - Updated the built-in MCP client allowlist and template to support the compact 4-tool `@aikdna/kdna-mcp-server@0.9.3` surface (`kdna.catalog`, `kdna.read`, `kdna.diff`, `kdna.propose`) alongside existing tool aliases.
  - Delegated trace-first taste crystallization directly to native `kdna extract-trace`, removing duplicated Python extraction logic and keeping pure Container `0.6.0` output aligned with the CLI.
- **Bundled Bilingual AIKDNA Whitepaper `2.2.1` & Unified `16 MiB` `.kdna` Limit**:
  - Updated the offline bundled bilingual AIKDNA Whitepaper samples (`zh-CN` and `en`) to `2.2.1` (Container `0.6.0`, 44 judgments, 7 conflict brakes).
  - Raised the desktop `.kdna` file-open ceiling from `8 MiB` to `16 MiB` to match the unified cross-client Container `0.6.0` limit.

### Fixed

- **Selective Read, Onboarding & Benchmark Integrity**:
  - Wired Container `0.6.0` selective catalog-to-exact-selection reading with clean abstention on zero catalog overlap and neutralized blind-judge rubrics.
  - Resolved zero-key / zero-Ollama welcome onboarding skip flow so local-first browsing and setup work smoothly without an account or cloud heartbeat.
  - Removed retired LAN companion references from public documentation and synchronized published tool versions across docs and templates.

## [0.2.0] Preview

### Added

- **KDNA Creation Studio — KDNA Creation Assistant & Offline Whisper Voice Interview**:
  - Unified the co-creation persona to **KDNA Creation Assistant** (`KDNA 创建助手`) with a 6-dimension judgment probe coverage matrix (`core_tradeoff`, `anchor_case`, `rationale`, `stage_preconditions`, `boundaries_exceptions`, `misuse_warning`) and strict reply discipline (Chinese `<= 60` characters, at most 1 open question per turn, zero forced A/B/Neither dilemma cards).
  - Added first-class on-device offline Whisper voice interviews (`kdna-work/stt`) encoding local `.m4a`/`.wav` recordings with zero cloud audio upload, playable in-thread voice bubbles (authenticated via scoped `GET/HEAD` query token), silent same-turn ASR auto-polishing with a `0.65–1.45` anti-truncation guard, and 1-click raw transcript restoration.
  - Upgraded Creation Studio to a 2-step combinable entry card (4 composable channels: Voice/Text Interview, Ideas & Completed Tasks, Local Files/Folders/Git Repos, and Revise/Derive), zero ghost draft creation before start, true async SSE streaming (`POST /turn`), persist-before-broadcast candidate safety, and idempotent failed-turn retry.
- **Native Container `0.6.0` Hybrid Graph Compiler, Persistent Master Vault & Stage A/B Triage** (built on locked `@aikdna/kdna-cli@0.47.5` / `Core 0.37.15` / `Read 0.13.9`):
  - Added native Container `0.6.0` compilation for Tier 1/2/3 assets (`worldview`, `value_order`, typed `relationships` edges, `kdna.reading-sections/1`, `highest_question`, global `boundaries`, and worked `example`), enforcing Tier 1 anti-bloat restraint and actively clearing stale relationships/sections when downgrading or emptying during same-work revision.
  - Added the persistent local Master Vault (`~/.kdnawork/kdna-workspaces/<asset_uid>/`) retaining raw recordings, source documents, claims, and release snapshots for zero-reupload next-version iteration.
  - Added read-only Git/PR/ADR corpus ingestion (with `-c core.fsmonitor=false`), Rank 1 live-feedback correction ingestion, Authority Rank `1 > 2 > 3 > 4` concurrent local Map-Reduce, Stage A Blueprint Lock (edit/delete/merge/re-interview before expansion), and Stage B Exception-First Triage with 100% verbatim quote verification and real `CLI 0.47.5` `validate-input` / `validate --system`.
- **Desktop 3-Pane Co-Creation Workbench, Full Field-Level Diff, Brake Health Meter & Pre-Publish Sandbox A/B**:
  - Added the Desktop 3-Pane Co-Creation Workbench toggle: Left pane (Dialogue + Source/Voice Evidence Inspector with exact `<mark>` quote highlighting and inline `.m4a`/`.wav` voice playback on 1-click quote jump), Center pane (Stage A/B exception triage + complete side-by-side field-level `kdna diff` with zero 6-item cap and `affected_by_change` downstream impact), and Right pane (embedded `kdna-reader-core` live preview + 4 deterministic brake health metrics including live `CLI 0.47.5` `floor_bytes` degradation safety floor + pre-publish 1-click Bare Model vs New `.kdna` Sandbox A/B with strict `step2 == parse(step1)` zero-oracle-leak verification and 1-click counterexample write-back into `boundaries`/`exceptions`/`misuse`).
  - Added lightweight accessible Reading Sections move up/down and judgment reassignment controls inside the hybrid-graph editor.
  - Added the 3-layer anti-cheat creation benchmark suite (`kdna-work/bench/kdna_creation_benchmark/`).

### Fixed

- **Session Delete Confirmation, Direct Question Submission & Full-Access Public Web Boundary**:
  - Replaced silent two-click sidebar session deletion with an explicit safe confirmation modal matching project deletion UX.
  - Simplified multi-question clarification cards so single-select options advance cleanly and custom/multi-select answers submit directly without redundant summary double-confirmation loops.
  - Refined full-access (`完全放权`) permission boundaries so read-only public web search and fetching no longer prompt per domain while preserving hard approval floors for destructive/high-impact local and external actions.
- Fixed lossless same-work revision (`1.0.N`) preserving untouched judgments byte-identically, fixed studio audio playback auth under sidecar `COWORKER_API_TOKEN`, and retired 10 dead legacy Studio files.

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

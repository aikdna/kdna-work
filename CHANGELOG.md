# Changelog

All notable changes to KDNA Work will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.1] - 2027-01-01

### Added

- **Two Runnable Multi-Step Agent Examples (`examples/`)**:
  - `examples/01-general-agent-workspace-audit/`: Local workspace audit that inspects project files, writes a structured audit checklist, applies targeted code fixes through the approval ladder, and records a reversible turn checkpoint.
  - `examples/02-kdna-guided-review-and-brakes/`: Read-only mounting of the bundled public Code Review System (`1.0.2`) via `@aikdna/kdna-cli@0.49.2`, demonstrating metadata-only identity responses, out-of-domain passthrough, automatic safety-boundary routing, and verifiable citation provenance (`read_trace`).

### Changed

- **Upgraded Bundled KDNA Runtime (`@aikdna/kdna-cli@0.49.2`, `Core 0.39.2`, `Read 0.15.2`) & MCP `0.11.0`**:
  - Upgraded the pinned native toolchain across all target manifests, rebuilt the embedded Reader browser bundles while keeping `kdna-envelope-aead.mjs` unchanged, and updated the optional file-bound MCP template to `@aikdna/kdna-mcp-server@0.11.0`.
  - Refined selective `.kdna` loading with bounded metadata-only identity responses (`<= 512 B`), zero-byte out-of-domain passthrough, automatic safety-boundary routing before abstention, and updated Chinese keyword weighting in `quality-contract.json`.
- **Focused Scope (Experimental `Soul KDNA` Module Removed)**:
  - Removed the early experimental local `Soul KDNA` module so KDNA Work stays focused on desktop agent workflows and `.kdna` authoring and reading; personal `.kdna` files exported from AIKDNA remain directly mountable locally as read-only task context.

## [0.3.0] Preview

### Added

- **Local Ollama Streaming, Context Adaptation & Privacy Controls**:
  - Added bounded-lookback `<think>` stream filtering (handling arbitrary chunk splits, nested or unclosed tags, and prose preservation), cross-chunk `tool_calls` ID deduplication, and HTTP 200 error checking in `ollama_provider.py`.
  - Added hardware-tiered Ollama context sizing (`16K`/`24K`/`32K`) and output reserves (`2048`/`3072`/`4096`), parameter-aware rendering profiles for compact (`<=4B`) and mid-sized local models, `/v2/` namespace resolution, and a global local-model privacy lock for staging private drafts.
  - Enforced an Ollama `num_predict >= 4096` floor whenever `kdna_create` is in the active tool surface so multi-judgment JSON payloads do not truncate on 16 GiB hardware.
- **Synced `quality-contract.json` `1.1.0` & Bundled KDNA Native Runtime (`@aikdna/kdna-cli@0.49.0` / `Core 0.39.0` / `Read 0.15.0`) & MCP `0.10.2`**:
  - Synchronized `coworker/data/quality-contract.json` `1.1.0` with `aikdna/kdna` and `aikdna/kdna-cli` alongside Creation Studio parity checks.
  - Upgraded the pinned native toolchain (`@aikdna/kdna-cli@0.49.0`, `@aikdna/kdna-core@0.39.0`, `@aikdna/kdna-read@0.15.0`, default RFC-0024 Tier-1 plaintext framing, verified local index cache, and offline authoring tools), rebuilt the embedded Reader browser bundles (`public-read.mjs`, `public-read-protected.mjs`, `public-unlock.mjs`), and updated the MCP template pin to `@aikdna/kdna-mcp-server@0.10.2`.

## [0.2.2] Preview

### Changed

- **Bundled Bilingual AIKDNA Whitepaper `2.2.2`**: Upgraded the offline bundled bilingual AIKDNA Whitepaper (`zh-CN` and `en`) from `2.2.1` to `2.2.2` (Container `0.6.0`, 44 judgments, 7 conflict brakes, 10 revisions).
- **Bundled KDNA Native Runtime (`@aikdna/kdna-cli@0.48.0` / `Core 0.38.0` / `Read 0.14.0`) & MCP `0.10.0`**:
  - Upgraded the pinned native toolchain and rebuilt the embedded Reader browser bundles (`public-read.mjs`, `public-read-protected.mjs`, `public-unlock.mjs`) against `@aikdna/kdna-core@0.38.0` and `@aikdna/kdna-read@0.14.0`.
  - Aligned Creation Studio authoring to single-source `kdna.quality-contract/1`, improved Chinese text handling and offline graph validation, and surfaced `CRAFT_CHECKED` diagnostics during review triage.
  - Upgraded native selective loading to preserve Tier-0 brake closures (`related_judgments`, `relationships`, `catalog_routing_summary`) and lightweight routing cues for large unmatched queries.
  - Updated the MCP template pin to `@aikdna/kdna-mcp-server@0.10.0`.
- **Bundled KDNA Native Runtime (`@aikdna/kdna-cli@0.47.12` / `Core 0.37.18` / `Read 0.13.12`) & MCP `0.9.4`**:
  - Upgraded the pinned native toolchain to `@aikdna/kdna-cli@0.47.12` (unified `16 MiB` / `24 MiB` encrypted and decode ceilings, JSON `Reality > File` handling, `kdna read --all` byte guards, and native `extract-trace` raw-material adapters) while keeping explicit companion compatibility for `0.47.8`–`0.47.11`.
  - Updated the MCP template pin to `@aikdna/kdna-mcp-server@0.9.4` (compact 4-tool `kdna.catalog` / `kdna.read` / `kdna.diff` / `kdna.propose` surface) and rebuilt the embedded Reader browser bundles.

## [0.2.1] Preview

### Added

- **Bundled KDNA Native Runtime (`@aikdna/kdna-cli@0.47.11` / `Core 0.37.17` / `Read 0.13.11`) & Compact MCP `0.9.3`**:
  - Upgraded the pinned native KDNA toolchain to `@aikdna/kdna-cli@0.47.11` (including single-step `kdna read --all` for small assets, `kdna extract-trace`, `kdna lint --trace-check`, `kdna resolve --lock`, and OS keychain/command password sources) while keeping companion compatibility for `0.47.8`–`0.47.10`.
  - Updated the built-in MCP client allowlist and template to support the compact 4-tool `@aikdna/kdna-mcp-server@0.9.3` surface (`kdna.catalog`, `kdna.read`, `kdna.diff`, `kdna.propose`) alongside existing tool aliases.
  - Delegated trace-first crystallization directly to native `kdna extract-trace`, removing duplicated Python extraction logic and keeping pure Container `0.6.0` output aligned with the CLI.
- **Bundled Bilingual AIKDNA Whitepaper `2.2.1` & Unified `16 MiB` `.kdna` Limit**:
  - Updated the offline bundled bilingual AIKDNA Whitepaper samples (`zh-CN` and `en`) to `2.2.1` (Container `0.6.0`, 44 judgments, 7 conflict brakes).
  - Raised the desktop `.kdna` file-open ceiling from `8 MiB` to `16 MiB` to match the unified cross-client Container `0.6.0` limit.

### Fixed

- **Selective Read, Onboarding & Benchmark Integrity**:
  - Wired Container `0.6.0` selective catalog-to-exact-selection reading with clean abstention on zero catalog overlap and neutralized blind-judge rubrics.
  - Resolved zero-key / zero-Ollama welcome onboarding skip flow so local-first browsing and setup work smoothly without an account or periodic background network check-ins.
  - Removed retired LAN companion references from public documentation and synchronized published tool versions across docs and templates.

## [0.2.0] Preview

### Added

- **KDNA Creation Studio — KDNA Creation Assistant & Offline Whisper Voice Interview**:
  - Unified the co-creation persona to **KDNA Creation Assistant** (`KDNA 创建助手`) with a 6-dimension judgment probe coverage matrix (`core_tradeoff`, `anchor_case`, `rationale`, `stage_preconditions`, `boundaries_exceptions`, `misuse_warning`) and concise reply discipline.
  - Added first-class on-device offline Whisper voice interviews (`kdna-work/stt`) encoding local `.m4a`/`.wav` recordings with zero cloud audio upload, playable in-thread voice bubbles, same-turn ASR auto-polishing, and 1-click raw transcript restoration.
  - Upgraded Creation Studio to a 2-step combinable entry card (Voice/Text Interview, Ideas & Completed Tasks, Local Files/Folders/Git Repos, and Revise/Derive), async SSE streaming (`POST /turn`), and idempotent failed-turn retry.
- **Native Container `0.6.0` Hybrid Graph Compiler, Persistent Master Vault & Review Triage** (built on `@aikdna/kdna-cli@0.47.5` / `Core 0.37.15` / `Read 0.13.9`):
  - Added native Container `0.6.0` compilation for Tier 1/2/3 assets (`worldview`, `value_order`, typed `relationships` edges, `kdna.reading-sections/1`, `highest_question`, global `boundaries`, and worked `example`), clearing stale relationships and sections on revision.
  - Added the persistent local Master Vault (`~/.kdnawork/kdna-workspaces/<asset_uid>/`) retaining raw recordings, source documents, claims, and release snapshots for iterative revisions.
  - Added read-only Git/PR/ADR corpus ingestion, blueprint editing before expansion, and exception-first review triage with verbatim quote verification and real `CLI 0.47.5` validation.
- **Desktop 3-Pane Co-Creation Workbench, Field-Level Diff, Brake Health Meter & Pre-Publish Sandbox A/B**:
  - Added the 3-pane workbench (Dialogue + Source/Voice Evidence Inspector, Triage + field-level `kdna diff`, and embedded `kdna-reader-core` live preview + brake health metrics + side-by-side Bare Model vs. New `.kdna` sandbox comparison with counterexample write-back).
  - Added accessible Reading Sections reorder and judgment reassignment controls inside the editor.
  - Added the 3-layer verifiable creation benchmark suite (`kdna-work/bench/kdna_creation_benchmark/`).

### Fixed

- **Session Delete Confirmation, Direct Question Submission & Full-Access Public Web Boundary**:
  - Replaced two-click sidebar session deletion with an explicit safe confirmation modal matching project deletion UX.
  - Simplified multi-question clarification cards so single-select options advance cleanly and custom/multi-select answers submit directly.
  - Refined full-access (`完全放权`) permission boundaries so read-only public web search and fetching no longer prompt per domain while preserving hard approval floors for destructive or high-impact actions.
- Fixed lossless same-work revision (`1.0.N`) preserving untouched judgments byte-identically, fixed studio audio playback auth under sidecar `COWORKER_API_TOKEN`, and retired legacy Studio files.

## [0.1.9] Preview

### Added

- Added full sidebar project lifecycle management behind the unified `⋮` row menu: open Project Home, pin/unpin, inline rename, archive/unarchive with a collapsible **Archived projects** section, and a safe-delete confirmation dialog that removes only internal project records while preserving 100% of files inside `project.workspace`.
- Extended owner-initiated project organization to both ordinary projects and Super Assistant-created projects while preserving isolation, running-task refusal, and dirty/unmerged git worktree guards (`schema_version: 15`).
- Added the current app version row and an optional update indicator in the bottom-left menu linking straight to the Update Center.

### Fixed

- Fixed native HTML `title` tooltips overlapping open sidebar session `⋮` menus by portaling `RowMenuPanel` to `document.body`.
- Aligned bundled Whitepaper `2.1.0` card metadata (`40` judgments) and preloaded `office_document` guidance/tooling for lightweight models handling Office file turns.

## [0.1.8] Preview

### Added

- Upgraded the bundled KDNA native toolchain to `@aikdna/kdna-cli@0.47.5` (`@aikdna/kdna-core@0.37.15`, `@aikdna/kdna-read@0.13.9`) on Node 22 LTS (`v22.23.5`) with refreshed `kdna-reader-browser` bundles and Container 0.6.0 Whitepaper `2.1.0` support.
- Wired `0.47.5` native consumption primitives: bounded `--mode overview`, safety-first `--budget-strategy degrade`, targeted `--expand-target`, persistent `--session` pooling, `artifact_digest` bilingual disambiguation, and POSIX `--password-fd` pipe transport for protected `.kdna` assets.
- Added the reproducible real-deliverable KDNA consumption benchmark harness (`kdna-work/bench/kdna_consumption_benchmark/`).

### Changed

- Implemented the Cross-Client KDNA Consumption Contract: encrypted-vs-plaintext projection parity, multi-asset isolation, full-closure citation verification, bounded concurrent `web/research` fetching, and standardized `TURN_END.timing_ms`.
- Retired and removed the legacy `vendor/kdna-python-sdk/` tree; all Container `0.6.0` operations route natively through `@aikdna/kdna-cli`.
- Unified public branding on `AIKDNA ID` across code, docs, UI, and `TRADEMARK.md`.

### Security

- Disabled `withGlobalTauri` (`false`) in `tauri.conf.json` and migrated desktop IPC calls to `@tauri-apps/api`.
- Enforced a strict shell allowlist (`validate_allowed_shell`) in `terminal_spawn` (`src-tauri/src/terminal.rs`).
- Pinned all third-party GitHub Actions in `ci.yml` and `release.yml` to immutable 40-character commit SHAs and sanitized E2E test fixture emails to `@example.com`.

## [0.1.7] Preview

### Security

- Hardened `execute_goal` verification execution to run through the sandboxed/sanitized session `Executor` instead of raw `subprocess.run(..., shell=True)`, stripping credential environment variables and enforcing Hard-Floor rules.
- Hardened the attach-client proxy (`coworker/server/attach.py`) with shared `enforce_host_and_origin` DNS-rebinding/Origin guards on HTTP and WebSocket connections, narrow `?token=` query auth on artifact streams, and chunked request-body size limiting.

## [0.1.6] Preview

### Fixed

- Reduced the macOS arm64 installer size by ~54 MB by excluding test packages (`playwright`, `pytest`, `_pytest`) from the bundled sidecar and enforcing single-Node packaging checks.
- Removed private host commit provenance from `surfaces/gui/vendor/kdna-reader-browser/source.json` and added automated public-surface hygiene checks.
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

- Adjusted local key access timing so the Judgment Asset Library and everyday Work remain immediately available.

## [0.1.3]

### Added

- In-app update checks under **Settings → Appearance → Check for updates** so users can review future versions and confirm before installing.

### Changed

- Completed tasks automatically fold away their execution steps while keeping every step expandable on demand.

## [0.1.2]

The **KDNA Work** desktop source became public under Apache-2.0 on December 2, 2026. The repository provides [source setup](README.md#run-from-source). Check [GitHub Releases](https://github.com/aikdna/kdna-work/releases) for the signed installer for Apple Silicon on macOS 13.5 or later.

### Added
- **Local use without an account**. Use your chosen model provider or local Ollama.
- **Judgment-driven execution**. The desktop runtime includes KDNA Core `0.37.13`, Read `0.13.7`, and CLI `0.47.2`. File-bound KDNA MCP `0.8.7` is [available separately](docs/CONFIGURATION.md#4-mcp-servers-mcpjson).
- **Judgment Library and project conversations**. The Library opens by default and provides local exploration and preview. Project conversations keep messages, assignments, and expandable execution details in order.
- **Workspace Production & Safety**: Native Office document creation/editing (Word, Excel, PowerPoint, PDF), per-turn workspace diff & rewind checkpoints, git worktree isolation, approval ladder, POSIX hard kill switch, and local BrowserPane (CDP).
- **Local assistant**. Track plans, memory, and recent work. Review judgment candidates in KDNA Insights.
- **Global EN/ZH Parity**: Automatic OS locale detection with top-level EN/ZH toggle and bilingual macOS tray menu.
- **Public Security & CI Hardening**: Strict Tauri CSP, unconditional artifact sandbox CSP, Host/Origin DNS-rebinding guards, narrow `?token=` scope, automated public-surface hygiene gate (`scripts/check_public_surface.py`), and GitHub-hosted multi-platform CI (`backend`, `gui`, `rust`, `public-hygiene`).

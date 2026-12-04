# Changelog

All notable changes to KDNA Work will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.2] - 2026-12-02

The **KDNA Work** desktop source became public under Apache-2.0. The public
repository provides [source setup](README.md#run-from-source). Signed binary
downloads will appear on [GitHub Releases](https://github.com/aikdna/kdna-work/releases).

### Added
- **Local-First Optional Login**: Skip sign-in directly from the Welcome screen
  to use full local workstation features with BYO-LLM API keys or local Ollama;
  optional `KDNA ID` sign-in enables cross-device permissions, mobile pairing
  (`aikdna` Beta), and remote work dispatch.
- **Judgment-Driven Execution (`.kdna`)**: Bundled `@aikdna/kdna-cli@0.46.0` +
  Python Core `[argon2]` + embedded pure-ESM `kdna-reader-core` viewer + 95
  starter Apache-2.0 library assets.
- **Workspace Production & Safety**: Native Office document creation/editing
  (Word, Excel, PowerPoint, PDF), per-turn workspace diff & rewind checkpoints,
  git worktree isolation, approval ladder, POSIX hard kill switch, and local
  BrowserPane (CDP).
- **Wave E Workstation Capabilities**: Sleep-time memory consolidation with
  confirmation cards, dual-model routing, turn cost meter, capability gateway,
  and LAN/relay mobile pairing panel.
- **Global EN/ZH Parity**: Automatic OS locale detection with top-level EN/ZH
  toggle and bilingual macOS tray menu.
- **Public Security & CI Hardening**: Strict Tauri CSP, unconditional artifact
  sandbox CSP, Host/Origin DNS-rebinding guards, narrow `?token=` scope,
  automated public-surface hygiene gate (`scripts/check_public_surface.py`),
  and GitHub-hosted multi-platform CI (`backend`, `gui`, `rust`, `public-hygiene`).

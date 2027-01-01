# KDNA Work Documentation Index

This index lists the repository documentation by topic. Language availability is noted per document.

## Getting Started

- [README](../README.md) · [简体中文](../README.zh-CN.md) — product overview, installation, source setup, and ecosystem
- [CONFIGURATION.md](CONFIGURATION.md) (EN) — `config.toml`, environment variables, model provider / Ollama setup, and MCP
- [local-model-configuration.md](local-model-configuration.md) (EN) — local Ollama and custom OpenAI-compatible endpoints
- [channels/](channels/) (EN) — setup and troubleshooting for [Feishu / Lark](channels/feishu.md), [Telegram](channels/telegram.md), [Slack](channels/slack.md), and [Email](channels/email.md)
- [examples/README.md](../examples/README.md) (EN / ZH) — two stranger-runnable multi-step autonomous E2E examples (without `.kdna`, and with mounted `.kdna` + `F-01/F-02` brakes)
- [examples/code-review/README.md](examples/code-review/README.md) (EN / ZH) — interactive desktop walkthrough for judgment-guided code review

## Architecture & Runtime Contracts

- [ARCHITECTURE.md](../ARCHITECTURE.md) (EN) — Tauri + Python sidecar architecture, module map, storage layout, and security boundaries
- [approval-ladder-1.md](approval-ladder-1.md) (ZH) — approval ladder contract
- [task-worktree-isolation-1.md](task-worktree-isolation-1.md) (ZH) — per-task git worktree isolation
- [shared-browser-session-1.md](shared-browser-session-1.md) (ZH) — shared browser session contract
- [general-tool-runtime.md](general-tool-runtime.md) (ZH) — general tool runtime
- [role-pack-1.md](role-pack-1.md) (ZH) — role pack contract
- [session-contract-1.md](session-contract-1.md) (ZH) — `session-contract@1`
- [session-relay-boundary.md](session-relay-boundary.md) (ZH) — authority vs. transport boundary for external mobile relays
- [protocols/companion-edge.md](protocols/companion-edge.md) (EN, legacy developer-only) — `sealed/1` protocol reference; direct LAN pairing is retired

## Compatibility, Release & History

- [compatibility.md](compatibility.md) (ZH) — KDNA loader compatibility statement and reproduction commands
- [source-history.md](source-history.md) (EN / ZH) — fork provenance and source comparison method
- [updates.md](updates.md) (EN) — update channels and signature verification
- [updater-pubkey.txt](updater-pubkey.txt) — pinned updater public key

## Project & Community

- [OPEN_CORE.md](../OPEN_CORE.md) — open-core boundary and `product.json` overlay
- [SUPPORT.md](../SUPPORT.md) — platform support tiers and scope boundaries
- [CONTRIBUTING.md](../CONTRIBUTING.md) — development setup, toolchain matrix, and PR gates
- [SECURITY.md](../SECURITY.md) — vulnerability reporting and security architecture
- [TRADEMARK.md](../TRADEMARK.md) — trademark policy
- [UPSTREAM.md](../UPSTREAM.md) — OpenWorker provenance
- [CHANGELOG.md](../CHANGELOG.md) — release history
- [LICENSE](../LICENSE) · [NOTICE](../NOTICE)

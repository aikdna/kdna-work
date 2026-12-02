# `kdna-work/` — Desktop Runtime & GUI Package

This directory contains the core runtime and desktop application sources for **KDNA Work** ([`aikdna/kdna-work`](https://github.com/aikdna/kdna-work)).

For product overview, quick start, ecosystem comparison, and licensing, see the repository root **[`README.md`](../README.md)** ([简体中文](../README.zh-CN.md)).

## Directory Layout

| Path | Responsibility |
| :--- | :--- |
| `coworker/` | Local Python FastAPI agent sidecar (`TurnEngine`, tools, Office I/O, `.kdna` integration, connectors, MCP client, permissions, memory, projects, routines) |
| `surfaces/gui/` | React + Vite frontend (`src/`), embedded `src/kdna-reader-core/`, and **Tauri v2** Rust desktop shell (`src-tauri/`) |
| `stt/` | Optional Rust speech-to-text sidecar for local voice input |
| `packaging/` | PyInstaller sidecar spec, macOS DMG / Windows installer scripts, updater manifest generator, and dev bootstrap |
| `tests/` | Backend unit & integration test suite (`pytest`) |

## Running Locally

From the **repository root**:

```bash
make setup                                         # Bootstrap Python venv & check Node/Rust/CLI
make server                                        # Start local sidecar on http://127.0.0.1:8765
cd kdna-work/surfaces/gui && npm run tauri dev     # Launch Tauri v2 desktop app
```

Or run the browser-only Vite dev UI without compiling Rust:

```bash
cd kdna-work/surfaces/gui && npm install && npm run dev
```

> **Stale frozen sidecar note (macOS desktop dev):** After running `packaging/build_dmg.sh`, a frozen PyInstaller bundle staged under `surfaces/gui/src-tauri/binaries/sidecar/` takes precedence over `.venv` in debug builds. To return to live Python sources, remove `surfaces/gui/src-tauri/binaries/sidecar` and `surfaces/gui/src-tauri/target/debug`, or set `COWORKER_SERVER_BIN` to `.venv/bin/kdna-work-server`.

## Running Tests

```bash
# Backend suite
cd kdna-work && ../.venv/bin/pytest tests/ -q

# Frontend unit tests & typecheck
cd kdna-work/surfaces/gui && npx tsc --noEmit && npm test
```

## Related Docs

- [`../ARCHITECTURE.md`](../ARCHITECTURE.md) — System diagram, security model & local/cloud boundaries
- [`../docs/CONFIGURATION.md`](../docs/CONFIGURATION.md) — `config.toml` and environment variables
- [`../UPSTREAM.md`](../UPSTREAM.md) — Upstream attribution (OpenWorker / `aisuite`, MIT)
- [`../LICENSE`](../LICENSE) & [`../NOTICE`](../NOTICE) — Apache-2.0 license and third-party notices

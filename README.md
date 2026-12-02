<div align="center">
  <img src="brand/svg-sources/kdnawork-logo-full.svg" width="84" height="84" alt="KDNA Work" />
  <h1>KDNA Work</h1>
  <p><strong>Open-source, local-first desktop AI workstation powered by <code>.kdna</code> judgment files — bring your own LLM, zero login required.</strong></p>
  <p>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-blue.svg" alt="License: Apache-2.0" /></a>
    <a href="https://github.com/aikdna/kdna"><img src="https://img.shields.io/badge/.kdna%20Container-0.6.0-1f6feb.svg" alt=".kdna Container 0.6.0" /></a>
    <a href="https://github.com/aikdna/kdna-work/releases"><img src="https://img.shields.io/badge/macOS-Apple%20Silicon-black.svg" alt="macOS Apple Silicon" /></a>
    <a href="https://github.com/aikdna/kdna-work/actions/workflows/ci.yml"><img src="https://github.com/aikdna/kdna-work/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  </p>
  <p>
    <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> · <a href="https://aikdna.com">Website</a> · <a href="ARCHITECTURE.md">Architecture</a> · <a href="OPEN_CORE.md">Open Core</a> · <a href="docs/CONFIGURATION.md">Configuration</a>
  </p>
</div>

---

<!--
  Launch Hero Media Slot (60-second muted autoplay MP4 / high-FPS GIF, 16:9):
  Act 1 (0:00-0:15): Cold launch -> "Start Locally" (no login) -> drop folder with real Excel + brief.
  Act 2 (0:15-0:35): Attach `.kdna` judgment file -> inspect exact line/value provenance changed by judgment.
  Act 3 (0:35-0:50): Open real Word & Excel deliverables (preserved formulas/styles) -> pointed revision -> cold reopen.
  Act 4 (0:50-1:00): Same `.kdna` opens cleanly in KDNA Reader / CLI / upcoming `aikdna` iOS companion.
-->
> **60-Second Demo** *(Launch recording asset slot — coming with the first notarized public release on [GitHub Releases](https://github.com/aikdna/kdna-work/releases))*

---

## Why KDNA Work Exists

Most AI desktop apps are thin chat wrappers that forget your standards on the next turn and leave you copy-pasting markdown back into real files. **KDNA Work** is built around three different premises:

1. **Judgment-Driven Execution with Provenance**: Attach portable [`.kdna`](https://github.com/aikdna/kdna) judgment files to steer how work gets done — and inspect *which* domain judgment changed a specific paragraph, recommendation, or calculation. No `.kdna` is required to start; start from a single prompt and a folder, and layer `.kdna` standards in whenever consistency matters.
2. **Local-First, Optional Login, Bring Your Own Model**: Built with a lightweight **Tauri v2 (Rust)** shell and a local **Python FastAPI** runtime. Skip login on the Welcome screen and work entirely on your own machine with zero cloud heartbeat. Connect your own API key (**OpenAI, Anthropic, Google Gemini, DeepSeek, Kimi, Qwen, MiniMax, Mistral, xAI, Together, Fireworks, OpenRouter**) or run offline with **Ollama**. *(KDNA Work does not bundle free LLM credits today.)*
3. **Real Deliverables & Safe Execution**: Produces and edits real **Word (`.docx`)**, **Excel (`.xlsx` with preserved formulas & formatting)**, code, and project folders — backed by an explicit approval ladder, action-bound command checks, hard-floor safety rules, git worktree task isolation, and cold-reopen session & draft history.

---

## 30-Second Quick Start

### Option A — Download macOS App (Apple Silicon, Zero Login Required)

1. Download the signed macOS `.dmg` from **[GitHub Releases](https://github.com/aikdna/kdna-work/releases/latest)**.
2. Drag **KDNA Work** into `Applications` and open it.
3. Click **Start Locally** on the Welcome screen (no account required).
4. Add your LLM provider API key (or point it at local **Ollama**) in **Settings**, drop a folder, and give it a real task.

### Option B — Run From Source

Prerequisites: **Python 3.10–3.13**, **Node.js 20+**, and **Rust** (via [rustup](https://rustup.rs/) if launching the native Tauri v2 desktop window).

```bash
git clone https://github.com/aikdna/kdna-work.git
cd kdna-work

# 1. Bootstrap Python venv, dependencies, and toolchain checks
make setup

# 2. Start the local FastAPI sidecar server (default http://127.0.0.1:8765)
make server

# 3. In a second terminal, launch the Tauri v2 desktop app (or browser UI)
cd kdna-work/surfaces/gui
npm install
npm run tauri dev      # Native Tauri v2 desktop shell
# npm run dev          # Or browser-only Vite UI without Rust
```

See [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) for `config.toml`, local Ollama setup, and environment variables (`KDNWORK_AUTH_MODE`, `COWORKER_STATE_DIR`, etc.).

---

## What's Inside

- **General Desktop Executor**: Local file & terminal tools, in-place Word & Excel editing, web research, shared human-in-the-loop browser sessions (`docs/shared-browser-session-1.md`), scheduled routines, and 25+ local-credential connectors + arbitrary [MCP](https://modelcontextprotocol.io/) servers.
- **Native `.kdna` Authoring Studio & Embedded Reader**: Create, extract, interview, validate, and pack `.kdna` judgment files directly in the workspace, and inspect any `.kdna` file (including 3D helix topology and local AEAD passphrase unlock) via the bundled open-source `kdna-reader-core`.
- **Defense-in-Depth Safety**: Loopback-only API with per-launch token, strict Host/Origin enforcement, sandboxed artifact streaming, unbypassable hard-floor rules (`coworker/risk.py`), optional Docker/Podman container execution, and git worktree isolation (`docs/task-worktree-isolation-1.md`).

---

## The AIKDNA Ecosystem

| Product | Repository / Channel | License | Account / Model | Best For |
| :--- | :--- | :--- | :--- | :--- |
| **Protocol, CLI, Skills & MCP** | [`aikdna/kdna`](https://github.com/aikdna/kdna) · [`kdna-cli`](https://github.com/aikdna/kdna-cli) · [`kdna-skills`](https://github.com/aikdna/kdna-skills) · [`kdna-assets`](https://github.com/aikdna/kdna-assets) | Apache-2.0 | Never required (`100%` local) | Developers, CI pipelines, and coding agents (Claude Code, Cursor, Codex) authoring or loading `.kdna` |
| **KDNA Reader** | [`aikdna/kdna-reader-releases`](https://github.com/aikdna/kdna-reader-releases) | Free macOS binary | Zero login for local reading; optional `KDNA ID` for multi-tab | Instant `6.5 MB` zero-setup `.kdna` viewer & 3D helix inspector |
| **KDNA Work** *(this repo)* | [`aikdna/kdna-work`](https://github.com/aikdna/kdna-work) | **Apache-2.0** | **BYO-LLM** · Skip-login local use; optional `KDNA ID` for cross-device / permissions | Full open-source desktop AI workstation: real file execution, `.kdna` Studio & embedded Reader |
| **`aikdna` Mobile (iOS)** | *Private Beta (TestFlight)* | Commercial | Free local reading; `KDNA ID` for cross-device pairing | Pocket voice/text capture, on-the-go `.kdna` authoring, and remote task dispatch to desktop KDNA Work |

---

## Open-Core & Sustainability

- **Forever Open Local Core (`Apache-2.0`)**: The `.kdna` open format and KDNA Work's local desktop workstation stay open source with zero vendor lock-in. Local standalone usage works without an account and emits **zero background cloud heartbeat**.
- **Bring Your Own Model**: Today, KDNA Work does not bundle free LLM credits or sell tokens — bring your own provider API key or local Ollama model.
- **Optional `KDNA ID` & Ecosystem Services**: `KDNA ID` is optional for single-machine work and powers **permissions/entitlements and cross-device information sharing** (mobile pairing with `aikdna` iOS, remote cross-device task dispatch, and future cross-device features). Optional cloud/ecosystem services evolve independently alongside our flagship mobile app without closing off local usage.

Read the full details in [`OPEN_CORE.md`](OPEN_CORE.md).

---

## Documentation & Governance

- [`ARCHITECTURE.md`](ARCHITECTURE.md) — Tauri v2 + Python sidecar architecture, storage layout & local-vs-cloud boundary
- [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) — `config.toml`, BYO-LLM / Ollama setup & environment variables
- [`docs/local-model-configuration.md`](docs/local-model-configuration.md) — Local Ollama & OpenAI-compatible provider quick guide
- [`OPEN_CORE.md`](OPEN_CORE.md) — Transparent open-core boundary & sustainability model
- [`SUPPORT.md`](SUPPORT.md) — Platform support tiers (Tier-1 macOS Apple Silicon, Tier-2 community builds) & scope boundaries
- [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`SECURITY.md`](SECURITY.md) · [`TRADEMARK.md`](TRADEMARK.md) · [`UPSTREAM.md`](UPSTREAM.md) · [`LICENSE`](LICENSE) · [`NOTICE`](NOTICE)

---

## License & Attribution

KDNA Work is licensed under the **[Apache License 2.0](LICENSE)** (see [`NOTICE`](NOTICE) and [`UPSTREAM.md`](UPSTREAM.md) for upstream MIT OpenWorker / `aisuite` attribution and third-party notices). Trademarks and brand marks are governed by [`TRADEMARK.md`](TRADEMARK.md).

<div align="center">
  <img src="brand/svg-sources/kdnawork-logo-full.svg" width="64" height="64" alt="KDNA Work" />
  <h1>KDNA Work</h1>
  <p><strong>An open-source (Apache-2.0), local-first desktop AI agent workstation for local folders, Office documents, code, and Git repositories — with native support for portable <a href="https://github.com/aikdna/kdna"><code>.kdna</code></a> judgment files across mainstream AI models and local Ollama.</strong></p>
  <p>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-blue.svg" alt="License: Apache-2.0" /></a>
    <a href="https://github.com/aikdna/kdna"><img src="https://img.shields.io/badge/Protocol-aikdna%2Fkdna%20(0.6.0)-1f6feb.svg" alt="Protocol: aikdna/kdna (Container 0.6.0)" /></a>
    <a href="https://github.com/aikdna/kdna-work/releases/tag/v0.3.1"><img src="https://img.shields.io/badge/macOS%20Apple%20Silicon-v0.3.1%20Public%20Preview-black.svg" alt="v0.3.1 Public Preview" /></a>
    <a href="https://github.com/aikdna/kdna-work/actions/workflows/ci.yml"><img src="https://github.com/aikdna/kdna-work/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI on main" /></a>
  </p>
  <p>
    <a href="https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg"><strong>Direct DMG (v0.3.1)</strong></a> · <a href="https://github.com/aikdna/kdna-work/releases/tag/v0.3.1">GitHub Releases</a> · <a href="examples/README.md"><strong>Runnable Examples</strong></a> · <a href="https://kdnahub.com"><strong>KDNA Hub (Open <code>.kdna</code> Library)</strong></a> · <a href="https://github.com/aikdna/kdna"><strong>Protocol &amp; Spec (<code>aikdna/kdna</code>)</strong></a> · <a href="https://kdnawork.com">kdnawork.com</a> · <a href="README.zh-CN.md">简体中文</a>
  </p>
</div>

```bash
brew tap aikdna/tap && brew install --cask kdna-work
```

> **macOS Apple Silicon (`v0.3.1` Public Preview, Apple-notarized):** install via Homebrew above, download the [direct DMG](https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg) ([SHA-256](https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg.sha256)), try the [runnable multi-step examples](examples/README.md), browse ready-to-mount `.kdna` judgment assets on [KDNA Hub](https://kdnahub.com), or inspect the open Container `0.6.0` protocol in [`aikdna/kdna`](https://github.com/aikdna/kdna). Linux / source builds: [Run from source](#run-from-source).

<p align="center">
  <img src="docs/assets/kdnawork-workbench-preview.png" width="960" alt="KDNA Work desktop workspace interface preview — three-pane local workspace reviewing files alongside a mounted .kdna judgment file and traceable deliverable" />
  <br />
  <sub>Interface preview: KDNA Work three-pane desktop workspace reviewing local files with a mounted <code>.kdna</code> judgment file and traceable deliverable output.</sub>
</p>

Open a local project folder and work directly with your files, spreadsheets, slide decks, and code using your chosen model provider or local **Ollama**. When shared engineering standards or your own **choices, taste, and judgment** matter, attach a portable [`.kdna`](https://github.com/aikdna/kdna) file from your disk or [KDNA Hub](https://kdnahub.com). KDNA Work brings in the relevant principles, conditions, and stop-boundaries on demand and keeps every recommendation traceable to its source.

---

KDNA Work began as an independent fork of Andrew Ng’s MIT-licensed OpenWorker, from its `0.1.7` desktop codebase. In the 120 days after the fork, 2,153 commits reached the private development mainline. In the public source snapshot dated December 2, 2026, **82.1%** of measured core source lines were added or changed relative to the pinned upstream snapshot, and **17.9%** carried over unchanged when whitespace differences are ignored. This work integrated `.kdna` judgment selection and provenance, project collaboration, and artifact history into a desktop workflow. We credit OpenWorker and aisuite for the foundation. [Source history and reproducible comparison](docs/source-history.md) · [Upstream](UPSTREAM.md) · [Notices](NOTICE)

## Install on macOS

KDNA Work `0.3.1` (and all releases before `1.0`) is a **Public preview**. The DMG is notarized by Apple and signed with the Developer ID Application certificate for **Gaoqing Shang Goutong (Shenzhen) Technology Co., Ltd.**

**Option 1 — Homebrew Cask (recommended):**

```bash
brew tap aikdna/tap && brew install --cask kdna-work
```

**Option 2 — Direct DMG + SHA-256 verification:**

Download the Apple Silicon DMG ([direct download](https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg) · [GitHub Releases](https://github.com/aikdna/kdna-work/releases/tag/v0.3.1)) and its matching [`.dmg.sha256`](https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg.sha256) file into an empty folder, then verify in Terminal:

```sh
shasum -a 256 -c ./*.dmg.sha256
```

Once verified, open the DMG and drag KDNA Work to Applications. If you have 0.1.2, quit KDNA Work first and choose **Replace** when Finder asks. Reopen KDNA Work from Applications. This upgrade keeps your workspace, model settings, and installed judgment assets.

Starting with 0.1.3, you can check for future releases in **Settings → Appearance → Check for updates**. Checking for updates requires no account.

For licenses and notices, Control-click the installed app in Finder, choose **Show Package Contents**, and open `Contents/Resources`.

## Run from source

These commands use a shell on macOS or Linux. Install Git, Make, Python 3.12, and Node.js 22 with npm. The setup script also accepts Python 3.11 and 3.13. The native desktop shell additionally requires stable Rust and the Tauri tools for your platform. [Platform prerequisites](CONTRIBUTING.md#prerequisites)

```bash
git clone https://github.com/aikdna/kdna-work.git
cd kdna-work
make setup

mkdir -p .build/workspace
export COWORKER_STATE_DIR="$PWD/.build/local-state"
export COWORKER_LIBRARY_DIR="$PWD/.build/library"
export COWORKER_KDNA_CLI_JS="$PWD/kdna-work/packaging/native-runtime/node_modules/@aikdna/kdna-cli/src/cli.js"
.venv/bin/kdna-work-server --host 127.0.0.1 --port 8765 --cwd "$PWD/.build/workspace"
```

Open a second terminal in the repository and start the UI.

```bash
COWORKER_STATE_DIR="$PWD/.build/local-state" npm --prefix kdna-work/surfaces/gui run dev
```

Open the local address Vite prints. Run the first-use setup and connect an Ollama model or your chosen provider. [Model configuration](docs/CONFIGURATION.md)

### Runnable End-to-End Examples

Run two self-contained multi-step agent workflows locally (both support deterministic local replay out of the box and optional `--mode live` against your chosen model or local Ollama):

1. **[Example 1 — Local Workspace Audit & Revision](examples/01-general-agent-workspace-audit/README.md)**: Opens a local project folder, inspects code and documentation across multiple steps, writes a structured audit checklist and minimal code patches, confirms every file write through the approval ladder, and records a reversible turn checkpoint.
2. **[Example 2 — `.kdna`-Guided PR Review & Safety Brakes](examples/02-kdna-guided-review-and-brakes/README.md)**: Mounts the bundled public Code Review System (`1.0.2`) read-only via `@aikdna/kdna-cli@0.49.2`, demonstrates metadata-only identity replies, out-of-domain passthrough, automatic safety-boundary routing, and a multi-step pull-request review with verified citation provenance (`read_trace`).

See [`examples/README.md`](examples/README.md) for commands and options, or explore the browser walkthrough: [Reopen a judgment-guided code review](docs/examples/code-review/README.md#english).

## Why KDNA Work Exists

KDNA Work brings AI-assisted execution, local files, and traceable human judgment together in one desktop workspace.

1. **Your Choices, Taste, and Judgment — With Source Traceability**: Capture recurring trade-offs, aesthetic preferences, and stop-boundaries from real work into an open, portable [`.kdna`](https://github.com/aikdna/kdna) judgment file (Container `0.6.0`), or attach shared standards from [KDNA Hub](https://kdnahub.com). Inspect *which* principle, condition, or boundary shaped a recommendation, review, or deliverable.
2. **Local-First & Model-Flexible**: Sessions, notes, memory, and workspace files live on your machine. Connect mainstream cloud models or run local **Ollama** without locking your work to a single vendor. (This open-source preview does not include bundled model credits; connected providers use the network only when called.)
3. **Real Deliverables & Defense-in-Depth Safety**: Create and edit real **Word (`.docx`)**, **Excel (`.xlsx` with preserved formulas and formatting)**, PowerPoint (`.pptx`), code, and project folders — backed by turn checkpoints and undo, an explicit approval ladder, hard-floor command guards, optional container execution, and git worktree task isolation.

---

## Capabilities at a Glance

- **Judgment Library and Creation Studio**. Open, author, review, and revise Container `0.6.0` `.kdna` judgment files — starting from local offline Whisper voice interviews, local folders/documents/Git history, past work sessions, or an existing `.kdna` file. Compare revisions with field-level `kdna diff`, preview the live structure in the embedded 3D Reader, and compare bare-model vs. `.kdna`-guided outputs side by side before publishing.
- **Read-only `.kdna` mounting & human-reviewed proposals**. Import and mount local `.kdna` files — public standards from KDNA Hub, Creation Studio builds, or personal `.kdna` files exported from AIKDNA — as strictly read-only runtime context (`16 MiB` unified client file limit; `24 MiB` encrypted archive limit; `64 MiB` internal decode safety bound). Selective loading handles bounded metadata replies, out-of-domain passthrough, automatic safety-boundary routing, and citation provenance (`read_trace`), while keeping original files untouched on disk unless you approve a `kdna diff`.
- **Project collaboration**. The Super Assistant launches a project with its lead, who delegates work to specialists and reviewers. Member conversations display incoming messages, replies, and expandable execution steps alongside a project board of deliverables.
- **Local tools, chat channels, and checkpoints**. Work with local files, run approved commands, schedule routines, connect zero-public-IP two-way chat channels (Feishu/Lark, Telegram, Slack, Email), and inspect or undo workspace edits at turn checkpoints. [Action risk rules](kdna-work/coworker/risk.py) · [Task worktree isolation](docs/task-worktree-isolation-1.md)
- **Desktop runtime and MCP**. Bundles `@aikdna/kdna-core@0.39.2`, `@aikdna/kdna-read@0.15.2`, and `@aikdna/kdna-cli@0.49.2` on Node.js 22 LTS (Container `0.6.0`). The optional file-bound KDNA MCP server (`@aikdna/kdna-mcp-server@0.11.0`, compact 4-tool surface: `kdna.catalog`, `kdna.read`, `kdna.diff`, `kdna.propose`) installs separately and reads only assets explicitly bound by the operator. [MCP setup](docs/CONFIGURATION.md#4-mcp-servers-mcpjson)
- **Local-first workspaces & distribution overlays**. This preview focuses on local workspaces without background telemetry; optional account sign-in and cross-device sharing will open in a future release. Your `.kdna` files remain standard Container `0.6.0` files on disk (portable across devices via standard folder sync such as `iCloud Drive/AIKDNA/`), and custom distributions can supply a `product.json` overlay cleanly.

---

## The AIKDNA Ecosystem

| Component | Repository / Channel | License | Account / Model | Role |
| :--- | :--- | :--- | :--- | :--- |
| **Protocol, CLI, Skills & MCP** | [`aikdna/kdna`](https://github.com/aikdna/kdna) · [`kdna-cli`](https://github.com/aikdna/kdna-cli) · [`kdna-skills`](https://github.com/aikdna/kdna-skills) · [`kdna-assets`](https://github.com/aikdna/kdna-assets) | Apache-2.0 | Local, no account required | Open Container `0.6.0` protocol, CLI (`0.49.2`), Skills, MCP (`0.11.0`), Whitepaper `2.2.2`, and official exemplars |
| **KDNA Hub & Homebrew Tap** | [`kdnahub.com`](https://kdnahub.com) ([`aikdna/kdna-hub`](https://github.com/aikdna/kdna-hub)) · [`aikdna/homebrew-tap`](https://github.com/aikdna/homebrew-tap) | Open directory / Apache-2.0 | No account required | Public `.kdna` judgment asset directory and official macOS Homebrew Cask distribution |
| **KDNA Reader** | [`aikdna/kdna-reader`](https://github.com/aikdna/kdna-reader) · [`kdna-reader-releases`](https://github.com/aikdna/kdna-reader-releases) | **Apache-2.0** (`v0.4.1`) | Offline local reading | Lightweight open-source `.kdna` viewer and 3D helix inspector |
| **KDNA Work** *(this repo)* | [`aikdna/kdna-work`](https://github.com/aikdna/kdna-work) | **Apache-2.0** | Your chosen model provider or local Ollama · Local workspaces; optional `AIKDNA ID` in future releases | Open-source desktop AI agent workstation: local files & Office deliverables, `.kdna` library & Creation Studio, Chat Channels, and embedded 3D Reader |

---

## Open-Core & Sustainability

- **Apache-2.0 Local Core**: The `.kdna` open format and KDNA Work's local desktop workstation — multi-step agent execution, real Office and code deliverables, read-only `.kdna` mounting, bi-temporal memory, fragmented notes, Feishu/Telegram/Slack/Email channels, Super Assistant, `.kdna` Creation Studio, and embedded 3D Reader — are open source with zero vendor lock-in and no background telemetry.
- **Model Connection**: KDNA Work connects directly to your chosen model provider or local **Ollama** and does not include bundled model credits; API keys remain in local `0600` storage or your OS Keyring.
- **Clean Distribution Overlays (`product.json`)**: Official open-source builds focus on local workspaces; optional organizational overlays or future `AIKDNA ID` sharing plug in cleanly through `product.json` / `KDNWORK_PRODUCT_JSON` without restricting the local core.

Read the full open-core commitment in [`OPEN_CORE.md`](OPEN_CORE.md).

---

## Documentation & Governance

- [`docs/README.md`](docs/README.md) — Full documentation index (getting started, architecture, protocols, compatibility, governance)
- [`ARCHITECTURE.md`](ARCHITECTURE.md) — Tauri + Python sidecar architecture, module map, storage layout & local/cloud security controls
- [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) — `config.toml`, `fallback_model`, model provider / Ollama setup & environment variables
- [`docs/local-model-configuration.md`](docs/local-model-configuration.md) — Quick guide for local Ollama and custom OpenAI-compatible models
- [`docs/channels/`](docs/channels/) — Zero-public-IP setup guides for [Feishu / Lark](docs/channels/feishu.md), [Telegram](docs/channels/telegram.md), [Slack](docs/channels/slack.md), and [Email](docs/channels/email.md)
- [`OPEN_CORE.md`](OPEN_CORE.md) — Open-core boundary, `product.json` overlay & sustainability model
- [`SUPPORT.md`](SUPPORT.md) — Platform support tiers (Tier 1: macOS Apple Silicon; Tier 2: community source builds) & boundaries
- [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`SECURITY.md`](SECURITY.md) · [`TRADEMARK.md`](TRADEMARK.md) · [`UPSTREAM.md`](UPSTREAM.md) · [`LICENSE`](LICENSE) · [`NOTICE`](NOTICE)

---

## License & Attribution

KDNA Work is licensed under the **[Apache License 2.0](LICENSE)** (see [`NOTICE`](NOTICE) and [`UPSTREAM.md`](UPSTREAM.md) for upstream MIT OpenWorker / `aisuite` attribution and third-party notices). Trademarks and brand marks are governed by [`TRADEMARK.md`](TRADEMARK.md).

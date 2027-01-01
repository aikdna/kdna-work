<div align="center">
  <img src="brand/svg-sources/kdnawork-logo-full.svg" width="64" height="64" alt="KDNA Work" />
  <h1>KDNA Work</h1>
  <p><strong>Apache-2.0, local-first, zero-login general open-source AI desktop workstation—rock-solid even without a <code>.kdna</code> file, and permanently free to mount, inspect, author, and consume any <a href="https://github.com/aikdna/kdna"><code>.kdna</code></a> judgment file across your chosen model provider or local Ollama.</strong></p>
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

> **macOS Apple Silicon (`v0.3.1` Public Preview, Apple-notarized):** install in one line via Homebrew above, grab the [direct DMG](https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg) ([SHA-256](https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg.sha256)), try the [2 runnable multi-step examples](examples/README.md), browse ready-to-mount `.kdna` judgment assets on [KDNA Hub](https://kdnahub.com), or inspect the open Container `0.6.0` protocol in [`aikdna/kdna`](https://github.com/aikdna/kdna). Linux / source builds: [Run from source](#run-from-source).

<p align="center">
  <img src="docs/assets/kdnawork-v020-preview.gif" width="960" alt="KDNA Work v0.2.0 — mounting a local .kdna judgment file in Work Mode, browsing the Judgment Library, and co-creating in Creation Studio (Local Mode, zero login)" />
  <br />
  <sub>Real <code>KDNA Work v0.2.0</code> capture (12s loop, Local Mode, zero login): mounting <code>code-review-system v1.0.2</code> locally → Judgment Library → Creation Studio.</sub>
</p>

Open any local folder and start multi-step autonomous work with your chosen model provider or local **Ollama** (zero cloud heartbeat, no account required, **no `.kdna` file required**). When you want explicit domain standards or personal judgment boundaries to govern a task, mount any user-imported [`.kdna`](https://github.com/aikdna/kdna) file read-only—from [KDNA Hub](https://kdnahub.com), your own Creation Studio drafts, or personal `.kdna` files exported from AIKDNA. KDNA Work selectively loads only the relevant judgments, safety brakes (`F-01`), and bounded metadata (`F-02`) into each turn and lets you trace every decision back to its source.

---

KDNA Work began as an independent fork of Andrew Ng’s MIT-licensed OpenWorker, from its `0.1.7` desktop codebase. In the 120 days after the fork, 2,153 commits reached the private development mainline. In the public source snapshot dated December 2, 2026, **82.1%** of measured core source lines were added or changed relative to the pinned upstream snapshot, and **17.9%** carried over unchanged when whitespace differences are ignored. This work integrated `.kdna` judgment selection and provenance, project collaboration, and artifact history into a desktop workflow. We credit OpenWorker and aisuite for the foundation. [Source history and reproducible comparison](docs/source-history.md) · [Upstream](UPSTREAM.md) · [Notices](NOTICE)

## Install on macOS

KDNA Work `0.3.1` (and all releases before `1.0`) is a **Public preview**. The DMG is notarized by Apple and signed with the Developer ID Application certificate for **Gaoqing Shang Goutong (Shenzhen) Technology Co., Ltd.**

**Option 1 — Homebrew Cask (recommended):**

```bash
brew tap aikdna/tap && brew install --cask kdna-work
```

**Option 2 — Direct DMG + SHA-256 verification:**

Download the Apple Silicon DMG ([direct R2 mirror](https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg) · [GitHub Releases](https://github.com/aikdna/kdna-work/releases/tag/v0.3.1)) and its matching [`.dmg.sha256`](https://dl.aikdna.com/work/0.3.1/kdna-work-macos-arm64.dmg.sha256) file into an empty folder, then verify in Terminal:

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

Open the local address Vite prints. Run the first-use setup and connect an Ollama model or your own provider. [Model configuration](docs/CONFIGURATION.md)

### Runnable End-to-End Examples

Run two self-contained multi-step autonomous agent workflows locally (both support zero-API-key deterministic replay out of the box and optional `--mode live` against your own model or Ollama):

1. **[Example 1 — General Agent Workspace Audit (No `.kdna` Required)](examples/01-general-agent-workspace-audit/README.md)**: Opens a real local project folder with **zero `.kdna` mounted**, audits code and docs across multiple tool steps, drafts a structured audit checklist and code patch, gates every write through the explicit approval ladder, and records a reversible turn checkpoint.
2. **[Example 2 — `.kdna`-Guided Multi-Step Review & `F-01/F-02` Safety Brakes](examples/02-kdna-guided-review-and-brakes/README.md)**: Mounts the bundled public `kdna-code-review-system` (`1.0.2`) read-only via `kdna@0.49.1`, verifies `F-02` tri-state zero-entry routing (`asset_metadata_only` vs `out_of_domain`) and `F-01` safety circuit-breaker interception on an unsafe bypass attempt, and produces a `.kdna`-guided PR review with verified `read_trace` provenance.

See [`examples/README.md`](examples/README.md) for the index, or try the interactive GUI walkthrough: [Reopen a judgment-guided code review](docs/examples/code-review/README.md#english).

[![A Markdown review reopened in KDNA Work, with the judgment recorded in the task](docs/examples/code-review/reopened-work-file.png)](docs/examples/code-review/README.md#english)

## Why KDNA Work Exists

KDNA Work keeps model-assisted tasks, local files, and project conversations in one workspace.

1. **Your Own Choices, Taste & Boundaries—With Provenance**: Forge and evolve your own choices, taste, and stop-boundaries from real work into a portable [`.kdna`](https://github.com/aikdna/kdna) judgment work (Container `0.6.0`), and optionally attach others' `.kdna` standards when shared rules help. Inspect *which* judgment, condition, or limit shaped a specific paragraph, recommendation, or calculation. No `.kdna` is required to begin—open a local folder, start a task, and let your standards take shape through real work.
2. **Local-First, Account-Free, User-Configured Models**. KDNA Work stores sessions, settings, and work on your computer. Connect a supported cloud model or use **Ollama** for on-device inference (no free LLM credits bundled). Connected services use the network when called.
3. **Real Deliverables & Defense-in-Depth Safety**: Produces and edits real **Word (`.docx`)**, **Excel (`.xlsx` with preserved formulas & formatting)**, PowerPoint (`.pptx`), code, and project folders — backed by turn checkpoints & undo, an explicit approval ladder, hard-floor command guards, optional container execution, and git worktree task isolation.

---

## Capabilities at a Glance

- **Judgment Library and Creation Studio**. Open, create, review, and revise Container `0.6.0` `.kdna` judgment works—starting from offline local Whisper voice interviews, local folders/documents/Git history, past work sessions, or an existing `.kdna` file. Compare revisions with field-level `kdna diff`, preview the live structure in the embedded 3D Reader, and test-drive bare-model vs. `.kdna`-guided outputs side by side before publishing.
- **Read-only mounting & consumption of arbitrary `.kdna` files**. Import and mount any user-supplied `.kdna` file—public standards from KDNA Hub, Creation Studio builds, or personal `.kdna` files exported from AIKDNA—as strictly read-only runtime context (`16 MiB` unified client single-file limit; `24 MiB` encrypted archive ceiling; `64 MiB` internal decompressed safety bound). Selective loading enforces deterministic `F-01` safety circuit-breaker routing, `F-02` tri-state zero-entry routing (`asset_metadata_only` vs `out_of_domain`), and full provenance verification (`read_trace`). Every mounted `.kdna` stays read-only on disk; non-destructive revision proposals require an explicit human-reviewed `kdna diff`.
- **Project collaboration**. The Super Assistant starts a project with its lead. The lead assigns work to specialists and reviewers. Member conversations show incoming messages, replies, and expandable work steps. The project panel shows assignments, progress, and deliverables.
- **Local tools, channels, and checkpoints**. Work with files, run approved commands, schedule tasks, connect zero-public-IP chat channels (Feishu/Lark, Telegram, Slack, Email), and inspect or undo workspace changes at turn checkpoints. [Action risk rules](kdna-work/coworker/risk.py) · [Task worktree isolation](docs/task-worktree-isolation-1.md)
- **Desktop runtime and MCP**. Bundles KDNA Core `0.39.1`, Read `0.15.1`, and CLI `0.49.1` on Node.js 22 LTS (Container `0.6.0`). The optional file-bound KDNA MCP server (`@aikdna/kdna-mcp-server@0.10.3`, slimmed 4-tool surface: `kdna.catalog`, `kdna.read`, `kdna.diff`, `kdna.propose`; backward-compatible with `0.8.11`–`0.9.3`) is installed separately and reads only assets explicitly bound by the operator. [MCP setup](docs/CONFIGURATION.md#4-mcp-servers-mcpjson)
- **Open-source distribution and local-first portability**. The bundled `product.json` keeps cloud sign-in disabled by default (`cloudIdentity.enabled: false`) with zero background cloud heartbeat. Your `.kdna` files stay standard Container `0.6.0` archives on local disk—portable across devices via standard folder sync such as `iCloud Drive/AIKDNA/`—and optional distribution overlays plug in cleanly via `product.json`.

---

## The AIKDNA Ecosystem

| Component | Repository / Channel | License | Account / Model | Role |
| :--- | :--- | :--- | :--- | :--- |
| **Protocol, CLI, Skills & MCP** | [`aikdna/kdna`](https://github.com/aikdna/kdna) · [`kdna-cli`](https://github.com/aikdna/kdna-cli) · [`kdna-skills`](https://github.com/aikdna/kdna-skills) · [`kdna-assets`](https://github.com/aikdna/kdna-assets) | Apache-2.0 | Never required (`100%` local) | Open Container `0.6.0` protocol, CLI (`0.49.1`), Skills, MCP (`0.10.3`), Whitepaper `2.2.2`, and official exemplars |
| **KDNA Hub & Homebrew Tap** | [`kdnahub.com`](https://kdnahub.com) ([`aikdna/kdna-hub`](https://github.com/aikdna/kdna-hub)) · [`aikdna/homebrew-tap`](https://github.com/aikdna/homebrew-tap) | Open directory / Apache-2.0 | Never required | Public `.kdna` judgment asset directory + official macOS Homebrew Cask distribution |
| **KDNA Reader** | [`aikdna/kdna-reader-releases`](https://github.com/aikdna/kdna-reader-releases) | Free macOS binary (`v0.4.0`) | Zero login for local reading | Lightweight native `.kdna` viewer & 3D helix inspector |
| **KDNA Work** *(this repo)* | [`aikdna/kdna-work`](https://github.com/aikdna/kdna-work) | **Apache-2.0** | Connect your own model provider or local Ollama · Account-free local core; optional `AIKDNA ID` for permissions & cross-device sharing | General open-source desktop AI agent workstation (works without `.kdna`), permanent free read-only mounting & consumption of arbitrary `.kdna` files, Chat Channels, `.kdna` Creation Studio & embedded 3D Reader |

---

## Open-Core & Sustainability

- **Forever Open Local Core (`Apache-2.0`)**: The `.kdna` format and KDNA Work's complete local workstation — general multi-step agent execution without `.kdna`, real deliverables, permanent free read-only mounting & consumption of arbitrary user-imported `.kdna` files, Bi-Temporal Memory, Fragmented Notes, Feishu/Telegram/Slack/Email channels, Super Assistant, `.kdna` Creation Studio, and embedded 3D Reader — stay open source with zero vendor lock-in, no account required for single-machine work, and **zero background cloud heartbeat**.
- **Transparent `0.3.1` Preview Boundary Convergence**: Dedicated local `Soul KDNA` personal cultivation and cross-device E2EE sovereignty have returned upstream to **AIKDNA**. `KDNA Work` focuses on being a rock-solid general open-source Agent workstation and permanently keeps Apache-2.0 read-only mounting & consumption of arbitrary `.kdna` files (including personal `.kdna` files exported from AIKDNA).
- **Model Connection**: KDNA Work connects directly to your chosen model provider or local **Ollama** and does not bundle free LLM credits; provider keys stay in local `0600` storage / OS Keyring.
- **Clean Distribution Overlays (`product.json`) & Optional `AIKDNA ID`**: Official OSS builds ship with `cloudIdentity.enabled: false` (cloud sign-in gated by default) and run 100% locally. Optional organizational or cross-device overlays plug in cleanly via `product.json` / `KDNWORK_PRODUCT_JSON` — with `AIKDNA ID` governing permissions and cross-device sharing — without gating or modifying the open-source local core.

Read the full transparency commitment in [`OPEN_CORE.md`](OPEN_CORE.md).

---

## Documentation & Governance

- [`docs/README.md`](docs/README.md) — Full documentation index (getting started, architecture, protocols, compatibility, governance)
- [`ARCHITECTURE.md`](ARCHITECTURE.md) — Tauri + Python sidecar architecture, module map, storage layout & local/cloud security controls
- [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) — `config.toml`, `fallback_model`, model provider / Ollama setup & environment variables
- [`docs/local-model-configuration.md`](docs/local-model-configuration.md) — Quick guide for local Ollama and custom OpenAI-compatible models
- [`docs/channels/`](docs/channels/) — Zero-public-IP setup guides for [Feishu / Lark](docs/channels/feishu.md), [Telegram](docs/channels/telegram.md), [Slack](docs/channels/slack.md), and [Email](docs/channels/email.md)
- [`OPEN_CORE.md`](OPEN_CORE.md) — Transparent open-core boundary, `product.json` overlay & sustainability model
- [`SUPPORT.md`](SUPPORT.md) — Platform support tiers (Tier 1: macOS Apple Silicon; Tier 2: community source builds) & boundaries
- [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`SECURITY.md`](SECURITY.md) · [`TRADEMARK.md`](TRADEMARK.md) · [`UPSTREAM.md`](UPSTREAM.md) · [`LICENSE`](LICENSE) · [`NOTICE`](NOTICE)

---

## License & Attribution

KDNA Work is licensed under the **[Apache License 2.0](LICENSE)** (see [`NOTICE`](NOTICE) and [`UPSTREAM.md`](UPSTREAM.md) for upstream MIT OpenWorker / `aisuite` attribution and third-party notices). Trademarks and brand marks are governed by [`TRADEMARK.md`](TRADEMARK.md).

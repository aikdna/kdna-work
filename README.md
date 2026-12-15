<div align="center">
  <img src="brand/svg-sources/kdnawork-logo-full.svg" width="64" height="64" alt="KDNA Work" />
  <h1>KDNA Work</h1>
  <p><strong>Apache-2.0, local-first, zero-login AI desktop workstation (BYO-LLM &amp; Ollama) for distilling, mounting, and reusing portable <a href="https://github.com/aikdna/kdna"><code>.kdna</code></a> judgment files across models.</strong></p>
  <p>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-blue.svg" alt="License: Apache-2.0" /></a>
    <a href="https://github.com/aikdna/kdna"><img src="https://img.shields.io/badge/Protocol-aikdna%2Fkdna%20(0.6.0)-1f6feb.svg" alt="Protocol: aikdna/kdna (Container 0.6.0)" /></a>
    <a href="https://github.com/aikdna/kdna-work/releases/tag/v0.2.0"><img src="https://img.shields.io/badge/macOS%20Apple%20Silicon-v0.2.0%20Public%20Preview-black.svg" alt="v0.2.0 Public Preview" /></a>
    <a href="https://github.com/aikdna/kdna-work/actions/workflows/ci.yml"><img src="https://github.com/aikdna/kdna-work/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI on main" /></a>
  </p>
  <p>
    <a href="https://dl.aikdna.com/work/0.2.0/kdna-work-macos-arm64.dmg"><strong>Direct DMG (v0.2.0)</strong></a> · <a href="https://github.com/aikdna/kdna-work/releases/tag/v0.2.0">GitHub Releases</a> · <a href="https://kdnahub.com"><strong>KDNA Hub (Open <code>.kdna</code> Library)</strong></a> · <a href="https://github.com/aikdna/kdna"><strong>Protocol &amp; Spec (<code>aikdna/kdna</code>)</strong></a> · <a href="https://kdnawork.com">kdnawork.com</a> · <a href="README.zh-CN.md">简体中文</a>
  </p>
</div>

```bash
brew tap aikdna/tap && brew install --cask kdna-work
```

> **macOS Apple Silicon (`v0.2.0` Public Preview, Apple-notarized):** install in one line via Homebrew above, grab the [direct DMG](https://dl.aikdna.com/work/0.2.0/kdna-work-macos-arm64.dmg) ([SHA-256](https://dl.aikdna.com/work/0.2.0/kdna-work-macos-arm64.dmg.sha256)), browse ready-to-mount `.kdna` judgment assets on [KDNA Hub](https://kdnahub.com), or inspect the open Container `0.6.0` protocol in [`aikdna/kdna`](https://github.com/aikdna/kdna). Linux / source builds: [Run from source](#run-from-source).

<p align="center">
  <img src="docs/assets/kdnawork-v020-preview.gif" width="960" alt="KDNA Work v0.2.0 — mounting a local .kdna judgment file in Work Mode, browsing the Judgment Library, and co-creating in Creation Studio (Local Mode, zero login)" />
  <br />
  <sub>Real <code>KDNA Work v0.2.0</code> capture (12s loop, Local Mode, zero login): mounting <code>code-review-system v1.0.2</code> locally → Judgment Library → Creation Studio.</sub>
</p>

Open a local folder and start a task with your own API key or local **Ollama** (zero cloud heartbeat, no account required). As you work, distill and evolve your own choices, taste, and stop-boundaries into a portable [`.kdna`](https://github.com/aikdna/kdna) judgment file—or attach public `.kdna` standards from [KDNA Hub](https://kdnahub.com). KDNA Work selectively loads the relevant judgments, conditions, and limits into each task and lets you trace every decision back to its source.

---

KDNA Work began as an independent fork of Andrew Ng’s MIT-licensed OpenWorker, from its `0.1.7` desktop codebase. In the 120 days after the fork, 2,153 commits reached the private development mainline. In the public source snapshot dated December 2, 2026, **82.1%** of measured core source lines were added or changed relative to the pinned upstream snapshot, and **17.9%** carried over unchanged when whitespace differences are ignored. This work integrated `.kdna` judgment selection and provenance, project collaboration, and artifact history into a desktop workflow. We credit OpenWorker and aisuite for the foundation. [Source history and reproducible comparison](docs/source-history.md) · [Upstream](UPSTREAM.md) · [Notices](NOTICE)

## Install on macOS

KDNA Work `0.2.0` (and all releases before `1.0`) is a **Public preview**. The DMG is notarized by Apple and signed with the Developer ID Application certificate for **Gaoqing Shang Goutong (Shenzhen) Technology Co., Ltd.**

**Option 1 — Homebrew Cask (recommended):**

```bash
brew tap aikdna/tap && brew install --cask kdna-work
```

**Option 2 — Direct DMG + SHA-256 verification:**

Download the Apple Silicon DMG ([direct R2 mirror](https://dl.aikdna.com/work/0.2.0/kdna-work-macos-arm64.dmg) · [GitHub Releases](https://github.com/aikdna/kdna-work/releases/tag/v0.2.0)) and its matching [`.dmg.sha256`](https://dl.aikdna.com/work/0.2.0/kdna-work-macos-arm64.dmg.sha256) file into an empty folder, then verify in Terminal:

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

### Try a code review

Pick two judgments from the public Code Review System and trace their sources. The example shows how missing test records can change the decision for the same proposed fix. It includes a local replay without an API key. [Follow the example](docs/examples/code-review/README.md#english)

[![A Markdown review reopened in KDNA Work, with the judgment recorded in the task](docs/examples/code-review/reopened-work-file.png)](docs/examples/code-review/README.md#english)

## Why KDNA Work Exists

KDNA Work keeps model-assisted tasks, local files, and project conversations in one workspace.

1. **Your Own Choices, Taste & Boundaries—With Provenance**: Distill and evolve your own choices, taste, and stop-boundaries from real work into a portable [`.kdna`](https://github.com/aikdna/kdna) judgment work (Container `0.6.0`), and optionally attach others' `.kdna` standards when shared rules help. Inspect *which* judgment, condition, or limit shaped a specific paragraph, recommendation, or calculation. No `.kdna` is required to begin—open a local folder, start a task, and let your standards take shape through real work.
2. **Local-First, Account-Free, Bring Your Own Model**. KDNA Work stores sessions, settings, and work on your computer. Connect a supported cloud model or use **Ollama** for on-device inference. Connected services use the network when called.
3. **Real Deliverables & Defense-in-Depth Safety**: Produces and edits real **Word (`.docx`)**, **Excel (`.xlsx` with preserved formulas & formatting)**, PowerPoint (`.pptx`), code, and project folders — backed by turn checkpoints & undo, an explicit approval ladder, hard-floor command guards, optional container execution, and git worktree task isolation.

---

## Capabilities at a Glance

- **Judgment Library and Creation Studio**. Open, create, review, and revise Container `0.6.0` `.kdna` judgment works—starting from offline local Whisper voice interviews, local folders/documents/Git history, past work sessions, or an existing `.kdna` file. Compare revisions with field-level `kdna diff`, preview the live structure in the embedded 3D Reader, and test-drive bare-model vs. `.kdna`-guided outputs side by side before publishing.
- **Soul KDNA & Judgment Insights (closed loop)**. As you correct AI drafts, push back on generic tone, or revise real deliverables, KDNA Work harvests the choices, taste shifts, and boundaries revealed by that everyday friction into candidate insights rather than silently rewriting your profile. Your judgment works stay read-only at runtime until you review each proposal through a human-reviewed `kdna diff` and decide what to keep, refine, or discard.
- **Project collaboration**. The Super Assistant starts a project with its lead. The lead assigns work to specialists and reviewers. Member conversations show incoming messages, replies, and expandable work steps. The project panel shows assignments, progress, and deliverables.
- **Local tools, channels, and checkpoints**. Work with files, run approved commands, schedule tasks, connect zero-public-IP chat channels (Feishu/Lark, Telegram, Slack, Email), and inspect or undo workspace changes at turn checkpoints. [Action risk rules](kdna-work/coworker/risk.py) · [Task worktree isolation](docs/task-worktree-isolation-1.md)
- **Desktop runtime and MCP**. The `v0.2.0` desktop build bundles KDNA Core `0.37.15`, Read `0.13.9`, and CLI `0.47.5` on Node.js 22 LTS (fully Container `0.6.0` compatible with current CLI `0.47.9`, Core `0.37.17`, Read `0.13.11`). The optional KDNA MCP `0.9.1` server (compatible with `0.8.11+`) is installed separately and reads assets explicitly bound by the operator. [MCP setup](docs/CONFIGURATION.md#4-mcp-servers-mcpjson)
- **Open-source distribution**. The bundled `product.json` keeps cloud sign-in disabled by default (`cloudIdentity.enabled: false`). Optional product overlays and the open Companion Edge protocol support separately configured deployments. [Companion Edge protocol](docs/protocols/companion-edge.md)

---

## The AIKDNA Ecosystem

| Component | Repository / Channel | License | Account / Model | Role |
| :--- | :--- | :--- | :--- | :--- |
| **Protocol, CLI, Skills & MCP** | [`aikdna/kdna`](https://github.com/aikdna/kdna) · [`kdna-cli`](https://github.com/aikdna/kdna-cli) · [`kdna-skills`](https://github.com/aikdna/kdna-skills) · [`kdna-assets`](https://github.com/aikdna/kdna-assets) | Apache-2.0 | Never required (`100%` local) | Open Container `0.6.0` protocol, CLI (`0.47.9`), Skills, MCP (`0.9.1`), Whitepaper `2.2.0`, and official exemplars |
| **KDNA Hub & Homebrew Tap** | [`kdnahub.com`](https://kdnahub.com) ([`aikdna/kdna-hub`](https://github.com/aikdna/kdna-hub)) · [`aikdna/homebrew-tap`](https://github.com/aikdna/homebrew-tap) | Open directory / Apache-2.0 | Never required | Public `.kdna` judgment asset directory + official macOS Homebrew Cask distribution |
| **KDNA Reader** | [`aikdna/kdna-reader-releases`](https://github.com/aikdna/kdna-reader-releases) | Free macOS binary | Zero login for local reading | Lightweight native `.kdna` viewer & 3D helix inspector |
| **KDNA Work** *(this repo)* | [`aikdna/kdna-work`](https://github.com/aikdna/kdna-work) | **Apache-2.0** | **BYO-LLM** · Account-free local core; optional `AIKDNA ID` for permissions & cross-device sharing | Open-source desktop AI workstation: real deliverables, Soul KDNA & Judgment Insights, Chat Channels, `.kdna` Creation Studio & embedded 3D Reader |
| **Companion Edge (`sealed/1`)** | [`docs/protocols/companion-edge.md`](docs/protocols/companion-edge.md) | **Apache-2.0** (spec & desktop edge) | Self-hosted LAN/relay or optional overlay | End-to-end encrypted (RFC 9180 HPKE) protocol for external companion clients & mobile apps |

---

## Open-Core & Sustainability

- **Forever Open Local Core (`Apache-2.0`)**: The `.kdna` format and KDNA Work's complete local workstation — including deliverables, Soul KDNA & Judgment Insights, Feishu/Telegram/Slack/Email channels, Super Assistant, `.kdna` Creation Studio, and embedded 3D Reader — stay open source with zero vendor lock-in, no account required for single-machine work, and **zero background cloud heartbeat**.
- **Bring Your Own Model**: KDNA Work does not bundle free LLM credits, sell tokens, or proxy prompts through hidden servers; provider keys stay in local `0600` storage / OS Keyring and requests go straight to your chosen provider or local **Ollama**.
- **Clean Distribution Overlays (`product.json`) & Optional `AIKDNA ID`**: Official OSS builds ship with `cloudIdentity.enabled: false` (cloud sign-in gated by default) and `companionEdge.mode: "developer_only"`. Optional organizational or cross-device overlays plug in cleanly via `product.json` / `KDNWORK_PRODUCT_JSON` — with `AIKDNA ID` governing permissions and cross-device sharing — without gating or modifying the open-source local core.

Read the full transparency commitment in [`OPEN_CORE.md`](OPEN_CORE.md).

---

## Documentation & Governance

- [`ARCHITECTURE.md`](ARCHITECTURE.md) — Tauri + Python sidecar architecture, module map, storage layout & local/cloud security controls
- [`docs/protocols/companion-edge.md`](docs/protocols/companion-edge.md) — Open RFC 9180 HPKE `sealed/1` Companion Edge Protocol & self-hosted relay guide
- [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) — `config.toml`, `fallback_model`, BYO-LLM / Ollama setup & environment variables
- [`docs/local-model-configuration.md`](docs/local-model-configuration.md) — Quick guide for local Ollama and custom OpenAI-compatible models
- [`docs/channels/`](docs/channels/) — Zero-public-IP setup guides for [Feishu / Lark](docs/channels/feishu.md), [Telegram](docs/channels/telegram.md), [Slack](docs/channels/slack.md), and [Email](docs/channels/email.md)
- [`OPEN_CORE.md`](OPEN_CORE.md) — Transparent open-core boundary, `product.json` overlay & sustainability model
- [`SUPPORT.md`](SUPPORT.md) — Platform support tiers (Tier 1: macOS Apple Silicon; Tier 2: community source builds) & boundaries
- [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`SECURITY.md`](SECURITY.md) · [`TRADEMARK.md`](TRADEMARK.md) · [`UPSTREAM.md`](UPSTREAM.md) · [`LICENSE`](LICENSE) · [`NOTICE`](NOTICE)

---

## License & Attribution

KDNA Work is licensed under the **[Apache License 2.0](LICENSE)** (see [`NOTICE`](NOTICE) and [`UPSTREAM.md`](UPSTREAM.md) for upstream MIT OpenWorker / `aisuite` attribution and third-party notices). Trademarks and brand marks are governed by [`TRADEMARK.md`](TRADEMARK.md).

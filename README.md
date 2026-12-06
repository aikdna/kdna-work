<div align="center">
  <img src="brand/svg-sources/kdnawork-logo-full.svg" width="84" height="84" alt="KDNA Work" />
  <h1>KDNA Work</h1>
  <p><strong>A local-first AI desktop app for working with files and coordinating projects.</strong></p>
  <p><strong><a href="https://github.com/aikdna/kdna-work/releases/latest">Download KDNA Work Preview for Mac</a></strong><br />Apple Silicon · macOS 13.5 or later</p>
  <p>Open a local folder and start a task with your own model. To reuse an author's standards, authorize a portable <code>.kdna</code> file. Work brings the relevant judgments, conditions, and limits into the task and lets you trace them back to the source.</p>
  <p>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache--2.0-blue.svg" alt="License: Apache-2.0" /></a>
    <a href="https://github.com/aikdna/kdna"><img src="https://img.shields.io/badge/.kdna%20Container-0.6.0-1f6feb.svg" alt=".kdna Container 0.6.0" /></a>
    <a href="#install-on-macos"><img src="https://img.shields.io/badge/macOS-Apple%20Silicon-black.svg" alt="macOS Apple Silicon installer" /></a>
    <a href="https://github.com/aikdna/kdna-work/actions/workflows/ci.yml"><img src="https://github.com/aikdna/kdna-work/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI on main" /></a>
  </p>
  <p>
    <a href="#run-from-source">Run from source</a> · <a href="README.zh-CN.md">简体中文</a> · <a href="https://aikdna.com">Website</a> · <a href="ARCHITECTURE.md">Architecture</a> · <a href="CONTRIBUTING.md">Contributing</a>
  </p>
</div>

KDNA Work began as an independent fork of Andrew Ng’s MIT-licensed OpenWorker, from its `0.1.7` desktop codebase. In the 120 days after the fork, 2,153 commits reached the private development mainline. In the public source snapshot dated December 2, 2026, **82.1%** of measured core source lines were added or changed relative to the pinned upstream snapshot, and **17.9%** carried over unchanged when whitespace differences are ignored. This work integrated `.kdna` judgment selection and provenance, project collaboration, and artifact history into a desktop workflow. We credit OpenWorker and aisuite for the foundation. [Source history and reproducible comparison](docs/source-history.md) · [Upstream](UPSTREAM.md) · [Notices](NOTICE)

## Install on macOS

KDNA Work versions before 1.0 are public previews. The DMG is notarized by Apple. The app is signed with the Developer ID Application certificate for **Gaoqing Shang Goutong (Shenzhen) Technology Co., Ltd.**

Download the Apple Silicon DMG and its matching `.dmg.sha256` file into an empty folder. Open Terminal in that folder and run the following command. [Latest preview](https://github.com/aikdna/kdna-work/releases/latest)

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

1. **Judgment-Driven Execution with Provenance**: Attach portable [`.kdna`](https://github.com/aikdna/kdna) judgment files (Container `0.6.0`) to govern how real work gets executed — and inspect *which* judgment rule influenced a specific paragraph, recommendation, or calculation. No `.kdna` is required to begin; drop a folder, start a task, and layer judgment assets in whenever repeatability matters.
2. **Local-First, Account-Free, Bring Your Own Model**. KDNA Work stores sessions, settings, and work on your computer. Connect a supported cloud model or use **Ollama** for on-device inference. Connected services use the network when called.
3. **Real Deliverables & Defense-in-Depth Safety**: Produces and edits real **Word (`.docx`)**, **Excel (`.xlsx` with preserved formulas & formatting)**, PowerPoint (`.pptx`), code, and project folders — backed by turn checkpoints & undo, an explicit approval ladder, hard-floor command guards, optional container execution, and git worktree task isolation.

---

## Capabilities at a Glance

- **Judgment Library and Creation Studio**. Open, create, review, and revise Container `0.6.0` `.kdna` files. Read the selected judgment with its conditions and source, or open the optional exploration and local preview from the Library. Review candidate personal judgments under KDNA Insights.
- **Project collaboration**. The Super Assistant starts a project with its lead. The lead assigns work to specialists and reviewers. Member conversations show incoming messages, replies, and expandable work steps. The project panel shows assignments, progress, and deliverables.
- **Local tools and checkpoints**. Work with files, run approved commands, schedule tasks, and inspect or undo workspace changes at turn checkpoints. [Action risk rules](kdna-work/coworker/risk.py) · [Task worktree isolation](docs/task-worktree-isolation-1.md)
- **Desktop runtime and MCP**. The desktop build includes KDNA Core `0.37.15`, Read `0.13.9`, and CLI `0.47.5` on Node.js 22 LTS. The optional KDNA MCP `0.8.9` server is installed separately and reads assets explicitly bound by the operator. [MCP setup](docs/CONFIGURATION.md#4-mcp-servers-mcpjson)
- **Open-source distribution**. The bundled `product.json` disables cloud identity. Optional product overlays and the open Companion Edge protocol support separately configured deployments. [Companion Edge protocol](docs/protocols/companion-edge.md)

---

## The AIKDNA Ecosystem

| Component | Repository / Channel | License | Account / Model | Role |
| :--- | :--- | :--- | :--- | :--- |
| **Protocol, CLI, Skills & MCP** | [`aikdna/kdna`](https://github.com/aikdna/kdna) · [`kdna-cli`](https://github.com/aikdna/kdna-cli) · [`kdna-skills`](https://github.com/aikdna/kdna-skills) · [`kdna-assets`](https://github.com/aikdna/kdna-assets) | Apache-2.0 | Never required (`100%` local) | Developers, CI pipelines, and coding agents authoring or loading `.kdna` containers |
| **KDNA Reader** | [`aikdna/kdna-reader-releases`](https://github.com/aikdna/kdna-reader-releases) | Free macOS binary | Zero login for local reading | Lightweight native `.kdna` viewer & 3D helix inspector |
| **KDNA Work** *(this repo)* | [`aikdna/kdna-work`](https://github.com/aikdna/kdna-work) | **Apache-2.0** | **BYO-LLM** · Account-free local core | Open-source desktop AI workstation: real deliverables, Soul KDNA, Chat Channels, `.kdna` Studio & 3D Reader |
| **Companion Edge (`sealed/1`)** | [`docs/protocols/companion-edge.md`](docs/protocols/companion-edge.md) | **Apache-2.0** (spec & desktop edge) | Self-hosted LAN/relay or optional overlay | End-to-end encrypted (RFC 9180 HPKE) protocol for external companion clients & mobile apps |

---

## Open-Core & Sustainability

- **Forever Open Local Core (`Apache-2.0`)**: The `.kdna` format and KDNA Work's complete local workstation — including deliverables, Soul KDNA, Feishu/Telegram/Slack channels, Super Assistant, Studio, and 3D Reader — stay open source with zero vendor lock-in and **zero background cloud heartbeat**.
- **Bring Your Own Model**: KDNA Work does not sell tokens or bundle hidden proxies; provider keys stay in local `0600` storage / OS Keyring and requests go straight to the provider you choose.
- **Clean Distribution Overlays (`product.json`)**: Official OSS builds ship with `cloudIdentity.enabled: false` and `companionEdge.mode: "developer_only"`. Optional commercial or organizational overlays plug in cleanly via `product.json` / `KDNWORK_PRODUCT_JSON` without gating or modifying the open-source core.

Read the full transparency commitment in [`OPEN_CORE.md`](OPEN_CORE.md).

---

## Documentation & Governance

- [`ARCHITECTURE.md`](ARCHITECTURE.md) — Tauri + Python sidecar architecture, module map, storage layout & security controls
- [`docs/protocols/companion-edge.md`](docs/protocols/companion-edge.md) — Open RFC 9180 HPKE `sealed/1` Companion Edge Protocol & self-hosted relay guide
- [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) — `config.toml`, `fallback_model`, BYO-LLM / Ollama setup & environment variables
- [`docs/channels/`](docs/channels/) — Zero-public-IP setup guides for [Feishu / Lark](docs/channels/feishu.md), [Telegram](docs/channels/telegram.md), [Slack](docs/channels/slack.md), and [Email](docs/channels/email.md)
- [`OPEN_CORE.md`](OPEN_CORE.md) — Transparent open-core boundary, `product.json` overlay & sustainability model
- [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`SUPPORT.md`](SUPPORT.md) · [`SECURITY.md`](SECURITY.md) · [`TRADEMARK.md`](TRADEMARK.md) · [`UPSTREAM.md`](UPSTREAM.md) · [`LICENSE`](LICENSE) · [`NOTICE`](NOTICE)

---

## License & Attribution

KDNA Work is licensed under the **[Apache License 2.0](LICENSE)** (see [`NOTICE`](NOTICE) and [`UPSTREAM.md`](UPSTREAM.md) for upstream MIT OpenWorker / `aisuite` attribution and third-party notices). Trademarks and brand marks are governed by [`TRADEMARK.md`](TRADEMARK.md).

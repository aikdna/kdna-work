# Contributing to KDNA Work

Thank you for your interest in contributing to **KDNA Work**!

## License & Attribution

KDNA Work is licensed under the **Apache License, Version 2.0** (see
[LICENSE](LICENSE)). By submitting a pull request, you agree that your
contribution will be licensed under Apache-2.0 and that you have the right to
submit it.

Third-party components retain their original licenses (see [NOTICE](NOTICE)):
- `kdna-work/LICENSE` — OpenWorker upstream MIT License (do not remove or relicense).
- `kdna-work/surfaces/gui/src/fonts/OFL.txt` — Manrope font (SIL OFL-1.1).

Please also review [TRADEMARK.md](TRADEMARK.md), [SECURITY.md](SECURITY.md),
[OPEN_CORE.md](OPEN_CORE.md), and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## Repository & Module Map

```text
.
├── kdna-work/
│   ├── product.json                # Default OSS distribution overlay (cloudIdentity.enabled: false)
│   ├── coworker/                   # Python FastAPI sidecar
│   │   ├── product_config.py       # Pure-local product.json overlay & /v1/capabilities resolver
│   │   ├── config.py               # Layered TOML config (incl. optional fallback_model)
│   │   ├── engine.py               # TurnEngine, edit-guard, checkpoints, budgets
│   │   ├── kdna_injection.py       # Selective .kdna consumption (F-01 safety brake, F-02 tri-state)
│   │   ├── server/                 # FastAPI app, SessionManager, modular *_routes.py
│   │   ├── providers/              # ProviderRouter (single-hop transient failover) & model clients
│   │   ├── connectors/             # Feishu WS, pure-httpx Telegram poll, Slack Socket Mode, 8-char pairing
│   │   ├── edge/                   # Open RFC 9180 HPKE Companion Edge (sealed/1) implementation
│   │   ├── tools/                  # Container 0.6.0 KDNA wrappers, Office, files, shell, browser
│   │   └── data/samples/           # Single authoritative copy of bundled KDNA Whitepaper 2.2.2
│   ├── tests/                      # Backend pytest suite
│   ├── surfaces/gui/
│   │   ├── src/                    # React + Vite + TypeScript frontend & locales/{zh,en}.ts
│   │   ├── src/kdna-reader-core/   # Pure-ESM Apache-2.0 3D .kdna reader modules
│   │   └── src-tauri/              # Tauri Rust shell (lib.rs, kdna_file_io.rs, tauri.conf.json)
│   ├── stt/                        # Offline local speech-to-text Rust crate (kdnawork-stt)
│   └── packaging/                  # PyInstaller spec (pure-httpx Telegram, zero LGPL) & DMG scripts
├── docs/                           # Architecture, configuration, channels, & protocols/companion-edge.md
├── e2e-workspace/                  # Offline end-to-end verification scripts
├── scripts/                        # Neutrality, public-surface, i18n, contract, and reader-sync gates
└── contracts/                      # Machine-readable project & session schemas
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for system invariants and data flow.

## Development Setup

### Prerequisites
- **Python 3.12** (the development setup accepts 3.11–3.13)
- **Node.js 22** & npm (see `.nvmrc`)
- **Native desktop only**: stable Rust (at least 1.94) and the platform prerequisites below.
- **macOS desktop**: Xcode command-line tools (`xcode-select --install`).
- **Linux desktop**: Tauri system libraries (`libwebkit2gtk-4.1-dev`,
  `libayatana-appindicator3-dev`, `librsvg2-dev`, `libssl-dev`,
  `libasound2-dev`, `pkg-config`, `clang`, `libclang-dev`, `cmake`).
- **Windows desktop**: Visual Studio Build Tools with MSVC C++ (`link.exe`) and WebView2.

### Toolchain and Version Matrix

These are the pinned versions used by local development and CI:

| Tool / artifact | Version | Defined in |
| :--- | :--- | :--- |
| Python | 3.11–3.13 (CI baseline 3.12) | `kdna-work/pyproject.toml`, `.python-version` |
| Node.js / npm | Node 22 LTS (`>=22`) | `.nvmrc`, `kdna-work/surfaces/gui/package.json` (`engines`) |
| Rust (desktop shell) | 1.94+ | `kdna-work/surfaces/gui/src-tauri/Cargo.toml` |
| Bundled Node runtime | 22.23.5 | `kdna-work/packaging/kdna-native-pins.json` |
| `@aikdna/kdna-cli` | 0.49.1 | `kdna-work/packaging/native-runtime/package.json` |
| `@aikdna/kdna-core` / `kdna-read` | 0.39.1 / 0.15.1 | `kdna-work/surfaces/gui/package.json`, `kdna-work/packaging/kdna-native-pins.json` |
| `@aikdna/kdna-mcp-server` | 0.10.3 | `kdna-mcp.template.json`, `docs/CONFIGURATION.md` |
| Bundled KDNA Whitepaper | 2.2.2 | `kdna-work/coworker/data/samples/`, `kdna-work/coworker/server/library_routes.py` |

Run `python3 scripts/check_native_pins.py` after changing any native pin.

### One-Command Setup (macOS / Linux)

```bash
bash scripts/setup_dev.sh
```

This creates a single `.venv/` at the repository root, installs
`kdna-work[dev,messaging,bedrock]` and the locked native `@aikdna/kdna-cli` runtime, and
installs GUI dependencies in `kdna-work/surfaces/gui/`.

### Running Locally

For the browser UI, follow the two-terminal [source setup](README.md#run-from-source).
The source commands keep the state, library, and initial workspace under `.build/`.

If port 8765 is in use, select a free loopback port with the server’s `--port` argument.
In the UI terminal, set the same port and read the generated token from the source setup’s state directory.

```bash
work_port=18765
export COWORKER_STATE_DIR="$PWD/.build/local-state"
export VITE_COWORKER_HTTP="http://127.0.0.1:$work_port"
export VITE_COWORKER_WS="ws://127.0.0.1:$work_port"
VITE_COWORKER_API_TOKEN="$(cat "$COWORKER_STATE_DIR/sidecar-$work_port.token")" \
  npm --prefix kdna-work/surfaces/gui run dev
```

For the native desktop shell, run `make dev-gui` after setup. Tauri starts its own
sidecar. Use the browser UI or native desktop development window one at a time on
Vite’s default port 1420.

## Verification Checklist Before Opening a PR

Run the gates relevant to your change:

```bash
# 1. Public surface hygiene & protocol neutrality (required for all PRs)
python3 scripts/check_public_surface.py
python3 scripts/check_neutrality.py

# 2. Backend lint, contracts, and tests
make lint
cd kdna-work && ../.venv/bin/pytest tests/<targeted_test>.py -q
make e2e

# 3. GUI typecheck, i18n parity, contracts, structure, reader sync, and unit tests
python3 scripts/check_i18n.py
node scripts/check_reader_core_sync.mjs
cd kdna-work/surfaces/gui
npx tsc --noEmit
npm run contract:check
npm run ui:check:structure
npm test

# 4. Rust tests (when touching src-tauri/ or stt/)
cargo test --manifest-path kdna-work/stt/Cargo.toml
cargo test --manifest-path kdna-work/surfaces/gui/src-tauri/Cargo.toml
```

### Modifying Upstream-Derived Files

If your change edits an OpenWorker-derived file tracked in
`scripts/upstream-divergence.json`, `make lint` (`check_upstream_drift.py`)
will remind you to refresh the ledger:

```bash
python3 scripts/check_upstream_drift.py --update
```

## Open-Source Hygiene & Review Guidelines

- **Account-free local core**: Keep general single-machine execution, read-only `.kdna` mounting & consumption, Chat Channels, `.kdna` Studio/Reader, and user-configured model providers 100% usable without sign-in.
- **Zero telemetry / zero periodic heartbeat**: Never add background network polling or startup cloud probes to default OSS paths; capability resolution must remain pure-local.
- **Clean distribution boundary**: Distribution-specific identity or companion toggles belong in `product.json` (`KDNWORK_PRODUCT_JSON`), never as hardcoded commercial copy or regional strings in OSS code.
- **Zero LGPL dependencies in binaries**: Keep Telegram on the pure-`httpx` `coworker/connectors/telegram_poll.py` transport; never re-introduce LGPL packages into PyInstaller bundles.
- **Keep PRs focused**: One logical fix or feature per PR with tests proving the behavior. Never commit secrets, API keys, tokens, personal local paths, or duplicate binary fixtures.
- **Platform tiers**: Tier-1 official support is **macOS (Apple Silicon)**; macOS Intel, Linux, and Windows source builds are community-supported (see [SUPPORT.md](SUPPORT.md)).

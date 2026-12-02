# Contributing to KDNA Work

Thank you for your interest in contributing to **KDNA Work**!

## License & Attribution

KDNA Work is licensed under the **Apache License, Version 2.0** (see
[LICENSE](LICENSE)). By submitting a pull request, you agree that your
contribution will be licensed under Apache-2.0 and that you have the right to
submit it.

Third-party components retain their original licenses (see [NOTICE](NOTICE)):
- `kdna-work/LICENSE` — OpenWorker upstream MIT License (do not remove or relicense).
- `vendor/kdna-python-sdk/LICENSE` — KDNA Python Core (Apache-2.0).
- `kdna-work/surfaces/gui/src/fonts/OFL.txt` — Manrope font (SIL OFL-1.1).

Please also review [TRADEMARK.md](TRADEMARK.md), [SECURITY.md](SECURITY.md),
and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## Repository Layout

```text
.
├── kdna-work/
│   ├── coworker/          # Python FastAPI sidecar, TurnEngine, tools, projects, edge crypto
│   ├── tests/             # Backend pytest suite
│   ├── surfaces/gui/      # React + Vite + TypeScript frontend & Tauri v2 Rust shell (src-tauri/)
│   ├── stt/               # Offline local speech-to-text Rust crate (kdnawork-stt)
│   └── packaging/         # Desktop packaging scripts & pinned native runtime manifest
├── vendor/kdna-python-sdk # In-process KDNA Python Core (Apache-2.0)
├── e2e-workspace/         # Offline end-to-end verification scripts
├── scripts/               # Contract, i18n, reader-core sync, and public-surface gates
└── contracts/             # Machine-readable project & session schemas
```

## Development Setup

### Prerequisites
- **Python 3.12** (3.11–3.13 supported; see `.python-version`)
- **Node.js 22** & npm (see `.nvmrc`)
- **Rust 1.77+** (`rustup`, needed for Tauri desktop shell & `kdnawork-stt`)
- **Linux only**: Tauri v2 system libraries (`libwebkit2gtk-4.1-dev`,
  `libayatana-appindicator3-dev`, `librsvg2-dev`, `libssl-dev`,
  `libasound2-dev`, `pkg-config`, `clang`, `libclang-dev`, `cmake`).
- **Windows only**: Visual Studio Build Tools with MSVC C++ (`link.exe`).

### One-Command Setup (macOS / Linux)

```bash
bash scripts/setup_dev.sh
```

This creates a single `.venv/` at the repository root, installs
`kdna-work[dev,messaging,bedrock]` and `vendor/kdna-python-sdk[argon2]`, and
installs GUI dependencies in `kdna-work/surfaces/gui/`.

### Running Locally (No Login Required)

```bash
# Terminal 1 — Python sidecar (defaults to optional-login local mode)
make dev-server

# Terminal 2 — Tauri desktop app (or `cd kdna-work/surfaces/gui && npm run dev` for browser)
make dev-gui
```

## Verification Checklist Before Opening a PR

Run the gates relevant to your change:

```bash
# 1. Public surface hygiene (required for all PRs)
python3 scripts/check_public_surface.py

# 2. Backend lint, contracts, and tests
make lint
cd kdna-work && ../.venv/bin/pytest tests/<targeted_test>.py -q
make e2e

# 3. GUI typecheck, contracts, structure, reader sync, and unit tests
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

## Scope & Review Guidelines

- Keep PRs focused (one logical fix or feature per PR) with tests proving the
  behavior.
- Never commit secrets, API keys, tokens, personal local paths, or unlicensed
  third-party brand assets.
- Tier-1 official support is **macOS (Apple Silicon)**; macOS Intel, Linux, and
  Windows source builds are community-supported (see [SUPPORT.md](SUPPORT.md)).
- Keep the local-first, zero-login-required core intact — never gate ordinary
  local workspace or BYO-LLM usage behind mandatory sign-in.

# KDNA Work GUI (React + Tauri)

A thin client of the local KDNA Work sidecar (OpenAI-compatible API + WS event/approval stream).
The same codebase runs in a browser (development) and inside the Tauri desktop shell.

## First time: bootstrap the Python backend

From the repository root, create the shared virtual environment:

```bash
bash scripts/setup_dev.sh
```

This creates `.venv/` at the repository root and installs the sidecar, the locked KDNA native
runtime, and the GUI dependencies.

## Run it (browser, two terminals)

1. **Start the sidecar** from the repository root (needs a model key in the environment, or add
   one later in the app's Settings):
   ```bash
   export COWORKER_STATE_DIR="$PWD/.build/local-state"
   mkdir -p .build/workspace
   .venv/bin/kdna-work-server --cwd "$PWD/.build/workspace" --port 8765
   ```
   See the root [`README.md`](../../../README.md#run-from-source) for the full source-run
   environment, including `COWORKER_LIBRARY_DIR` and `COWORKER_KDNA_CLI_JS`.
2. **Start the UI** from another terminal at the repository root:
   ```bash
   COWORKER_STATE_DIR="$PWD/.build/local-state" \
     npm --prefix kdna-work/surfaces/gui run dev
   ```

Open the Vite URL. The UI talks to `http://127.0.0.1:8765` (override with `VITE_COWORKER_HTTP` /
`VITE_COWORKER_WS`). Start the sidecar before Vite so the UI can read its per-launch token from
`<state-dir>/sidecar-8765.token`; restart Vite if the sidecar is restarted.

## Run the desktop app from source

The Tauri shell wraps the same UI and supervises the Python sidecar itself, so no separate
server terminal is needed. It needs the Rust toolchain (`rustup`) plus the root `.venv` from the
bootstrap step; in development it finds `.venv/bin/kdna-work-server` automatically (a packaged
sidecar binary is only produced by the release scripts in `kdna-work/packaging/`).

```bash
cd kdna-work/surfaces/gui
npm run tauri dev  # builds the shell, launches the window, starts the sidecar
```

## Tests

```bash
npx tsc --noEmit && npm test   # typecheck + unit
npm run e2e                    # hermetic e2e (mocked /v1 + WS, no Python needed)
```

For the full local gate list, see the root [`CONTRIBUTING.md`](../../../CONTRIBUTING.md).

# Configuration Reference

KDNA Work uses a **layered local configuration** system:

1. **Built-in defaults** (`coworker/config.py`)
2. **Global user config**: `<state-dir>/config.toml`
3. **Workspace override** *(trusted workspaces only)*: `<workspace>/.coworker/config.toml`

> **Trust Boundary**: Workspace `.coworker/config.toml` and `.coworker/mcp.json` are ignored until you explicitly trust that canonical workspace path. High-impact safety knobs (`allowed_commands`, `attempt_round_limit`, `subagent_max_concurrency`, `sandbox_auto_run`, `same_class_exec`, `workspace_safe_profile`) remain **global-user-only** and cannot be widened by a repository.

---

## 1. State Directory & Storage Layout

| Platform | Default Base Space | State Directory (`state_dir`) | Session Working Dirs |
| :--- | :--- | :--- | :--- |
| **macOS / Linux** | `~/.kdnawork` | `~/.kdnawork/state` | `~/.kdnawork/sessions` |
| **Windows** | `%APPDATA%\kdnawork` | `%APPDATA%\kdnawork` | `%APPDATA%\kdnawork\sessions` |
| **Isolated Instance** | `$COWORKER_STATE_DIR` | `$COWORKER_STATE_DIR` | `$COWORKER_STATE_DIR/sessions` |

Key files inside `<state-dir>` (directory mode `0700`, secret files mode `0600`):
- `config.toml` — TOML runtime & executor settings
- `prefs.json` — UI & default model preferences
- `secrets.json` — Local `0600` provider API keys and connector tokens (supports `${ENV_VAR}` references; never sent to model prompts or leaked into shell subprocesses)
- `mcp.json` — Global MCP server registrations
- `owner.lock` — Single-owner process lock preventing concurrent SQLite/JSONL corruption

---

## 2. BYO-LLM & Local Model Setup

Today, KDNA Work does **not** bundle free LLM credits or sell tokens. Configure any supported provider in **Settings → Models** (stored locally in `secrets.json` / OS Keyring) or set defaults in `config.toml`:

- **Cloud API Providers**: OpenAI, Anthropic, Google Gemini, DeepSeek, Kimi (Moonshot), Qwen, MiniMax, Mistral, Grok (xAI), Together, Fireworks, OpenRouter, or custom OpenAI-compatible endpoints.
- **Local Models (100% Offline)**: **Ollama** (`ollama:<model>`, e.g. `ollama:qwen3.5:4b` or `ollama:llama3.3`). See [`local-model-configuration.md`](local-model-configuration.md) for local Ollama & custom-endpoint instructions.

Example `<state-dir>/config.toml`:

```toml
# Default model using `<provider>:<model_id>` routing
model = "anthropic:claude-sonnet-4-5"

# Optional single-hop failover model on transient network/timeout/429/5xx errors
# (auth 401/403 and invalid-request 400 errors never trigger failover; global-only)
fallback_model = ""

# Optional auxiliary models
vision_model = ""                  # Fallback vision model if primary model has no vision
small_model = ""                   # Optional lightweight model for non-judgment helpers (e.g. session titles)

# Optional Lead/Worker dual-model routing (off by default)
dual_model_routing = false
lead_model = ""
worker_model = ""

# Execution & safety guardrails
mode = "interactive"               # interactive | plan | discuss | auto
tool_loading = "codemode"          # codemode (default, compact) | eager (full tool table)
edit_guard = true                  # Require read-before-write & detect external file modifications
edit_diagnostics = true            # Attach concise post-edit Python syntax diagnostics
context_prune = true               # Prune old large tool outputs while preserving protected .kdna tools

# Per-turn & per-session safety budgets
turn_limits_enabled = true
turn_step_limit = 100
turn_wall_time_limit_seconds = 3600.0
turn_token_limit = 400000
turn_cost_limit_usd = 3.0
session_cost_limit_usd = 10.0
attempt_round_limit = 40
subagent_max_concurrency = 6

# Web search ("auto" uses keyless fallback; "tavily" / "brave" require API keys)
web_search_provider = "auto"

# Loopback HTTP server binding
host = "127.0.0.1"
port = 8765

# Optional container isolation settings
[executor]
preferred = "container"            # container (Docker/Podman if present) | local
network = "none"                   # none | restricted | open
cpus = 2
memory_mb = 2048
pids = 256
```

---

## 3. Environment Variables Reference

### Product Overlay & Companion Edge (`sealed/1`) Controls

| Variable | Values | Default | Behavior |
| :--- | :--- | :--- | :--- |
| **`KDNWORK_PRODUCT_JSON`** | Path to JSON file | `kdna-work/product.json` | Overrides the VS Code-style distribution overlay (`cloudIdentity`, `companionEdge`, `distribution`) without modifying source code. Zero network calls. |
| **`KDNWORK_COMPANION_EDGE`** | `enabled` \| *(unset)* | *(unset)* | Explicitly activates the Companion Edge UI (`GET /v1/capabilities` → `companion_edge.state = "ready"`) for self-hosted LAN or relay setups. |
| **`KDNWORK_EDGE_MODE`** | `sealed` \| `plain` | `sealed` *(via `product.json`)* | Explicit runtime override for Companion Edge transport encryption (RFC 9180 HPKE `sealed/1` vs plaintext development frames). See [`protocols/companion-edge.md`](protocols/companion-edge.md). |

### Authentication & Optional `AIKDNA ID` Controls

| Variable | Values | Default | Behavior |
| :--- | :--- | :--- | :--- |
| **`KDNWORK_AUTH_MODE`** | `optional` \| `required` \| `disabled` | **`optional`** | `optional`: users can skip login on the Welcome screen and run 100% locally (local subject `local:default`), while optional `AIKDNA ID` remains available for cross-device / permission features. `required`: enforces sign-in before entering the workspace. `disabled`: disables account endpoints entirely. *(Legacy `KDNWORK_WALL_ENABLED=1` maps to `required`; `0` maps to `optional`.)* |
| **`KDNWORK_CLOUD_SIGNIN_ENABLED`** | `0` \| `1` | **`0`** *(in `optional` mode)* | Gates live cloud `AIKDNA ID` sign-in/registration buttons in public `optional` builds (protecting shared gateway quotas until anti-abuse rate limits are active). Set to `1` to enable cloud sign-in (always `1` when `KDNWORK_AUTH_MODE=required`). |
| **`KDNWORK_ACCOUNT_BASE_URL`** | HTTPS URL | *(region default)* | Overrides the `AIKDNA ID` account gateway endpoint for local testing or custom deployments. |
| **`KDNA_ACCOUNT_CONTRACT`** | `pure_kdna` \| `standard` | `pure_kdna` | Selects the account gateway contract (`app_id="kdna-work"`, callback `/account/callback`). |

### Runtime, State & Development Overrides

| Variable | Default | Behavior |
| :--- | :--- | :--- |
| **`COWORKER_STATE_DIR`** | `~/.kdnawork/state` *(macOS/Linux)* | Relocates the entire base space (`state`, `sessions/`, `owner.lock`, DBs, logs) for isolated testing or multiple profiles. |
| **`COWORKER_SERVER_BIN`** | *(auto-detected)* | Forces the Tauri desktop shell to spawn a specific sidecar executable (useful in desktop dev to bypass a cached frozen PyInstaller sidecar). |
| **`COWORKER_SUBAGENT_MAX_CONCURRENCY`** | `6` | Overrides `subagent_max_concurrency` in `config.toml`. |
| **`KDNWORK_EXECUTOR_*`** | *(from `[executor]`)* | Environment overrides for container isolation limits (`preferred`, `cpus`, `memory_mb`, `pids`, `disk_mb`, `network`). |

### Self-Updater Controls (Packaged Builds)

| Variable | Scope | Behavior |
| :--- | :--- | :--- |
| **`KDNAWORK_UPDATE_FEED_BASE_URL`** | Build-time (`tauri build`) | HTTPS directory URL hosting `latest.json` (e.g. `https://dl.aikdna.com/work` or `https://github.com/aikdna/kdna-work/releases/latest/download`). Empty in source/preview builds (disables automatic update checks). |
| **`KDNAWORK_UPDATE_TEST_FEED_BASE_URL`** | Build-time (`tauri build`) | HTTPS directory URL hosting `latest-test.json` for `-test` prerelease channels (e.g. `https://dl.aikdna.com/work`). |
| **`KDNAWORK_UPDATE_CHANNEL`** | Build-time & runtime | Update channel selector: `stable` reads `latest.json`; other channels (e.g. `test`) read `latest-<channel>.json`. See [`updates.md`](updates.md). |

---

## 4. MCP Servers (`mcp.json`)

Register external [MCP](https://modelcontextprotocol.io/) servers in `<state-dir>/mcp.json` (or `.coworker/mcp.json` inside a trusted workspace). The [KDNA MCP template](../kdna-mcp.template.json) starts the separately installed `@aikdna/kdna-mcp-server@0.8.11` with Node.js 22 or later.

Copy the `kdna` entry to the local Host configuration at `<state-dir>/mcp.json`. The operator controls this file and keeps it outside the agent's writable workspace. Replace the value after `--asset` with the absolute path to your selected file. Include `--allow-read` only when you authorize that file. Workspace trust does not grant file access. With the read flag omitted, the server starts without a readable binding. Tool calls refer to the resulting binding. To change the selected file, update the Host startup arguments and reconnect. The template keeps Work's tool approval enabled.

The older workspace bridge uses a separately configured local workspace server and a processing-consent document. Its three workspace tools have a different contract. Use the file-bound template for MCP 0.8.11. [MCP permissions and trust](general-tool-runtime.md)

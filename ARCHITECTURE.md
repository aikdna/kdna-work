# KDNA Work Architecture

KDNA Work is a **local-first desktop AI workstation** built on a **Tauri v2 (Rust)** native shell, a **React + Vite** UI with embedded `.kdna` Reader capabilities, and a **local Python FastAPI** sidecar that owns all agent execution, tool orchestration, permissions, and state.

---

## System Overview

```mermaid
flowchart TB
    subgraph Desktop["Desktop Application (Local Machine)"]
        Tauri["Tauri v2 Native Shell (Rust)<br/>Window · Tray · Updater (minisign) · Process Supervisor"]
        GUI["React + Vite GUI<br/>Workspace · Projects · Studio · Embedded kdna-reader-core"]
        Sidecar["Local Python FastAPI Sidecar (127.0.0.1)<br/>Per-Launch Token · Host/Origin Guard · Sandboxed Artifacts"]
        Engine["TurnEngine &amp; PermissionEngine<br/>Approval Ladder · Hard-Floor Rules · Git Worktree Isolation"]
        KDNA["KDNA Layer<br/>Pinned @aikdna/kdna-cli · Local Python Core · MCP Client"]
        Tools["Execution Backends<br/>Office (Word/Excel) · Files · Container/Local Shell · Browser CDP · 25+ Connectors"]
        Storage["Local State (~/.kdnawork/state)<br/>SQLite · JSONL Event Logs · 0600 Secrets · OS Keyring"]
    end

    subgraph UserChosen["User-Chosen Model &amp; Optional Services"]
        LLM["BYO-LLM / Local Ollama<br/>(User API Keys or Local Inference)"]
        KDNAID["Optional KDNA ID Gateway<br/>(Permissions &amp; Cross-Device Identity)"]
        Relay["Optional E2EE Mobile Relay<br/>(Sealed Transport Only — Zero State)"]
        Mobile["aikdna Mobile App (iOS)<br/>(Commercial Companion — Private Beta)"]
    end

    Tauri <-->|"IPC &amp; Supervises"| GUI
    Tauri <-->|"Spawns &amp; In-Memory Token"| Sidecar
    GUI <-->|"HTTP / WebSocket (Loopback Only)"| Sidecar
    Sidecar --> Engine
    Engine --> KDNA
    Engine --> Tools
    Engine <--> Storage
    Engine -->|"User-Configured Provider"| LLM
    Sidecar -.->|"Optional Sign-In Only"| KDNAID
    Sidecar -.->|"Optional Signed-In Pairing"| Relay
    Relay -.->|"Sealed Frames"| Mobile
```

---

## Core Components

### 1. Native Shell — Tauri v2 (`kdna-work/surfaces/gui/src-tauri/`)
- Supervises the local Python sidecar lifecycle, injects an ephemeral in-memory launch token (`X-Kdna-Work-Token`), and cleans up child processes on exit.
- Handles OS integration (menu bar tray, native file dialogs, deep links, and minisign-verified self-updates configured via `KDNAWORK_UPDATE_FEED_BASE_URL`).
- Never embeds user LLM keys or cloud secrets in the frontend bundle.

### 2. Frontend & Embedded Reader (`kdna-work/surfaces/gui/src/`)
- **React + TypeScript + Vite** workspace UI covering conversations, projects, `.kdna` authoring Studio, artifact previews, approval prompts, and settings.
- **`src/kdna-reader-core/`**: 22 pure-ESM modules + vendored browser bundles (Apache-2.0) providing offline `.kdna` inspection, 3D double-helix visualization, and local AEAD passphrase unlock without leaving KDNA Work.

### 3. Local Agent Sidecar (`kdna-work/coworker/`)
- **Single-Owner State Discipline**: Acquires `<state-dir>/owner.lock` (`coworker/state_owner.py`) so concurrent launches attach cleanly to the running owner instead of corrupting SQLite or JSONL stores.
- **`TurnEngine` & `PermissionEngine`**: Orchestrates multi-step tool calls with turn/session cost and step budgets, edit-guard staleness protection (`read` before `write`), post-edit syntax diagnostics, and a three-rung approval ladder (`once` → `standing` → `allowlist`, see [`docs/approval-ladder-1.md`](docs/approval-ladder-1.md)).
- **Hard-Floor Safety**: Unbypassable command guards (`coworker/risk.py:HARD_FLOOR_RULES`) enforced at both policy evaluation and process execution boundaries, plus optional Docker/Podman container isolation (`coworker/tools/executor_container.py`) and per-task git worktree isolation ([`docs/task-worktree-isolation-1.md`](docs/task-worktree-isolation-1.md)).
- **KDNA Integration**: Invokes official `@aikdna/kdna-cli` and the vendored Python conformance core (`vendor/kdna-python-sdk`) following the `inspect → validate → plan-load → load` contract, alongside optional operator-bound MCP (`kdna-mcp.template.json`).

### 4. Local Storage & Secret Hygiene (`~/.kdnawork/`)
- Default macOS/Linux base space is `~/.kdnawork/` (`state/` for config, SQLite DBs, JSONL ledgers, and `0600` `secrets.json`; `sessions/` for per-conversation working files). Windows defaults to `%APPDATA%\kdnawork`. Override via `COWORKER_STATE_DIR`.
- **Credential Isolation**: Secrets live in `0600` local storage or OS Keyring and are **never injected into model prompts, tool transcripts, or shell subprocess environments** (allowlisted environment passthrough drops API keys/tokens before spawning commands).

---

## Local-First vs Optional Cloud Boundary

KDNA Work is engineered so that **100% of single-machine functionality operates locally with zero mandatory account and zero background cloud heartbeat**.

| Capability | Local Standalone (No Login) | Signed-In `KDNA ID` (Optional) | Network Traffic |
| :--- | :--- | :--- | :--- |
| **Chat, File, Office (Word/Excel) & Code Execution** | Full | Full | Only to your configured LLM provider (or `127.0.0.1` for Ollama) |
| **`.kdna` Authoring Studio & Embedded 3D Reader** | Full (including local AEAD passphrase lock/unlock) | Full | None (100% offline) |
| **Projects, Memory, Drafts, Local Super Assistant** | Full (scoped to local subject `local:default`) | Full (account-scoped) | None |
| **MCP Servers & Manual Connectors (Slack/Telegram/Email/etc.)** | Full (local credentials) | Full | Direct to services you configure |
| **Background Cloud `heartbeat` / Telemetry** | **None (permanently disabled)** | **None (permanently disabled)** | Zero periodic heartbeat traffic |
| **Mobile Pairing (`aikdna` iOS) & Remote Cross-Device Dispatch** | Local LAN only (no cloud relay) | **Required** for cross-network relay & device identity | Sealed E2EE frames via optional mobile relay transport |
| **Account Permissions / Future Cross-Device Info Sharing** | Not active | **Required** (`KDNA ID` infrastructure) | Authenticated calls to `KDNA ID` gateway only when invoked |

### Authority Boundary for Multi-Host / Mobile Sessions
When connected to external hosts (such as mobile `aikdna` or third-party SDK clients using `sdk/python/kdna_session_client.py`), the **local KDNA Work server remains the sole source of truth** for project event streams, visibility rules, and approval state. Any external relay acts purely as an opaque sealed-frame transport (see [`docs/session-contract-1.md`](docs/session-contract-1.md) and [`docs/session-relay-boundary.md`](docs/session-relay-boundary.md)).

---

## Security Controls (Loopback Sidecar)

1. **Per-Launch Auth Token**: Every HTTP/WebSocket request requires `X-Kdna-Work-Token` (the `?token=` query parameter is restricted strictly to artifact streaming endpoints).
2. **DNS-Rebinding & CSRF Protection**: Enforces a loopback `Host` header allowlist (`127.0.0.1`, `localhost`, `[::1]`) and rejects untrusted `Origin` headers on state-changing HTTP methods (`POST`, `PUT`, `PATCH`, `DELETE`).
3. **Sandboxed Artifact Streaming**: Serves session artifacts with strict `Content-Security-Policy: sandbox` unconditionally so user-generated HTML/SVG outputs cannot execute scripts inside the app origin.
4. **Workspace Trust Gate**: Per-workspace `.coworker/config.toml` and `.coworker/mcp.json` overrides are ignored until the user explicitly trusts that canonical directory path, and safety caps (`allowed_commands`, `attempt_round_limit`, `subagent_max_concurrency`) remain global-user-only.

# KDNA Work Architecture

KDNA Work is a **local-first general desktop AI agent workstation** built on a **Tauri (Rust)** native shell, a **React + Vite** UI with embedded `.kdna` 3D Reader capabilities, and a **local Python FastAPI** sidecar that owns all agent execution, tool orchestration, permissions, read-only `.kdna` selective consumption, and state.

---

## System Overview

```mermaid
flowchart TB
    subgraph Desktop["Desktop Application (Local Machine)"]
        Tauri["Tauri Native Shell (Rust)<br/>Window · Tray · File I/O · Updater (minisign) · Sidecar Supervisor"]
        GUI["React + Vite GUI<br/>Workspace · Projects · Judgment Library · Studio · Embedded kdna-reader-core"]
        Sidecar["Local Python FastAPI Sidecar (127.0.0.1)<br/>Per-Launch Token · Host/Origin Guard · /v1/capabilities (product.json)"]
        Engine["TurnEngine &amp; PermissionEngine<br/>Approval Ladder · Hard-Floor Rules · Checkpoints/Undo · Worktree Isolation"]
        Router["ProviderRouter<br/>Multi-Provider Dispatch · Optional Single-Hop fallback_model Failover"]
        KDNA["KDNA Layer<br/>Pinned @aikdna/kdna-cli · Selective Safety Routing · Studio · MCP"]
        Channels["Zero-Public-IP Chat Channels<br/>Feishu WS · Telegram Pure-httpx Poll · Slack Socket Mode · 8-Char Pairing"]
        Edge["Companion Edge (sealed/1, legacy developer-only)<br/>RFC 9180 HPKE · DeviceRegistry · Opt-In Relay"]
        Storage["Local State (~/.kdnawork/state)<br/>SQLite · JSONL Event Logs · 0600 Secrets · OS Keyring"]
    end

    subgraph External["User-Chosen Models &amp; Optional Transports"]
        LLM["Model Providers / Local Ollama<br/>(Direct from Local Machine)"]
        IM["Feishu / Telegram / Slack APIs<br/>(Outbound Long Connection / Polling)"]
        Relay["Optional Self-Hosted or Overlay Relay<br/>(Opaque sealed/1 Ciphertext Only)"]
        Companion["External Companion Clients<br/>(Companion Edge sealed/1 Protocol)"]
    end

    Tauri <-->|"IPC &amp; Supervises"| GUI
    Tauri <-->|"Spawns &amp; In-Memory Token"| Sidecar
    GUI <-->|"HTTP / WebSocket (Loopback Only)"| Sidecar
    Sidecar --> Engine
    Engine --> Router
    Engine --> KDNA
    Engine <--> Storage
    Sidecar --> Channels
    Sidecar --> Edge
    Router -->|"User-Configured Provider"| LLM
    Channels <-->|"User Bot Credentials"| IM
    Edge -.->|"Opt-In Relay"| Relay
    Relay -.->|"sealed/1 Frames"| Companion
```

---

## Contributor Module Map

### Backend Sidecar (`kdna-work/coworker/`)
| Path | Responsibility |
| :--- | :--- |
| `kdna-work/product.json` | VS Code-style OSS distribution defaults (`cloudIdentity.enabled: false`, `companionEdge.mode: "developer_only"`) |
| `coworker/product_config.py` | Pure-local `product.json` / `KDNWORK_PRODUCT_JSON` loader & `resolve_capabilities()` (0 network calls) |
| `coworker/config.py` | Layered TOML configuration (`config.toml`), global-only trust boundaries, `fallback_model`, budgets |
| `coworker/server/app.py` | Loopback FastAPI app, `X-Kdna-Work-Token` auth, Host/Origin guards, `/v1/capabilities`, `/v1/channels`, `/v1/auth/status`, `/v1/wall/status` |
| `coworker/server/manager.py` | `SessionManager`: single state owner coordinating engines, sessions, channels, devices, `.kdna` library, and capabilities |
| `coworker/server/*_routes.py` | Modular route groups: `kdna_routes.py`, `library_routes.py`, `notes_routes.py`, `unified_memory_routes.py`, `turn_checkpoint_routes.py`, `wall_auth_routes.py`, `capability_routes.py`, `project_*_routes.py` |
| `coworker/engine.py` | `TurnEngine`: multi-step tool loop, streaming, compaction, edit-guard, diagnostics, turn checkpoints |
| `coworker/providers/` | `ProviderRouter` (with single-hop transient `fallback_model` failover), OpenAI/Anthropic/Gemini/Ollama/Bedrock/Vertex clients, hygiene |
| `coworker/connectors/` | Zero-public-IP two-way chat channels (`feishu_ws.py`, pure-`httpx` `telegram_poll.py`, `adapters.py`, `channels.py`, `descriptors.py`), 8-char pairing |
| `coworker/edge/` | Apache-2.0 Companion Edge `sealed/1` protocol (legacy developer-only; direct LAN pairing retired): RFC 9180 HPKE (`crypto.py`), wire AAD (`wire.py`), sealing (`sealed.py`), key rings (`keys.py`), `service.py` |
| `coworker/kdna_injection.py` | Selective `.kdna` consumption: safety-boundary circuit-breaker routing, tri-state zero-entry routing, and provenance verification |
| `coworker/tools/` | Native Container `0.6.0` wrappers (`kdna_native.py`, `kdna_authoring.py`, `kdna_library.py`), Office (`.docx`/`.xlsx`/`.pptx`), browser, container/local shell |
| `coworker/account_wall.py` | Optional local-first identity layer reading `product.json` overlay flags/endpoints with no periodic background check-ins |
| `coworker/data/samples/` | Single authoritative source for bundled bilingual *KDNA Whitepaper* `.kdna` samples (`2.2.2` currently bundled; reused by backend, tests, and Tauri bundle) |

### Frontend & Desktop Shell (`kdna-work/surfaces/gui/`)
| Path | Responsibility |
| :--- | :--- |
| `src/api.ts` | Loopback HTTP/WS client (including boot-time `GET /v1/capabilities`, zero polling) |
| `src/App.tsx` | Top-level desktop layout, capability-aware chrome, workspace & session routing |
| `src/components/` | Workspace views, `KdnaRealLibrary`, `ChannelsSection`, `SettingsView`, `SuperAssistantView`, `MobilePairingPanel` (Companion Edge `sealed/1`), artifact previews |
| `src/kdna-reader-core/` | 22 pure-ESM Apache-2.0 modules + vendored bundles providing offline `.kdna` reading, 3D helix view, and AEAD passphrase unlock |
| `src/locales/` | `zh.ts` and `en.ts` locale dictionaries enforced at 100% key parity by `scripts/check_i18n.py` |
| `src-tauri/` | Tauri Rust shell: `src/lib.rs` (process supervision, tray, menus), `src/kdna_file_io.rs` (verified file & bundled sample access), `tauri.conf.json` |

---

## Core Architectural Invariants

### 1. Single-Owner Local State (`~/.kdnawork/`)
- Acquires `<state-dir>/owner.lock` (`coworker/state_owner.py`) so concurrent launches attach cleanly to the running owner instead of corrupting SQLite or JSONL stores.
- Default macOS/Linux base space is `~/.kdnawork/` (`state/` for `config.toml`, SQLite DBs, JSONL ledgers, and `0600` `secrets.json`; `sessions/` for working files). Windows defaults to `%APPDATA%\kdnawork`. Override via `COWORKER_STATE_DIR`.
- **Credential Isolation**: API keys and connector tokens live in `0600` local storage or OS Keyring and are never injected into model prompts, transcripts, or shell subprocess environments.

### 2. Local-First vs Optional Overlay Boundary
KDNA Work runs locally without requiring an account and makes no periodic background network check-ins:

| Capability | Default OSS (`product.json`) | Self-Hosted / Distribution Overlay | Network Traffic |
| :--- | :--- | :--- | :--- |
| **Chat, Office (`.docx`/`.xlsx`/`.pptx`) & Code Execution** | Full | Full | Only to your configured LLM provider (or `127.0.0.1` Ollama) |
| **`.kdna` Library, Creation Studio & Embedded 3D Reader** | Full (100% local, read-only mount, zero auto-sync) | Full | None (100% offline) |
| **Feishu / Telegram / Slack Two-Way Chat Channels** | Full (8-char pairing, pure-`httpx` Telegram) | Full | Direct to user-configured bot APIs (zero public IP) |
| **Super Assistant, Projects, Checkpoints & Undo** | Full (`local:default`) | Full | None |
| **`GET /v1/capabilities` & Background Telemetry** | Pure local (0 periodic calls) | Pure local (0 periodic calls) | **None** |
| **Companion Edge (`sealed/1`)** | `developer_only` (collapsed disclosure; `edge_mode: "sealed"`) | `ready` via `mobile_relay_ws_url` / `KDNWORK_COMPANION_EDGE=enabled` / overlay | Opt-in `sealed/1` WebSocket relay only (direct LAN pairing retired) |
| **Optional Cloud Identity** | Disabled (`cloudIdentity.enabled: false`) | Opt-in via `KDNWORK_PRODUCT_JSON` or `KDNWORK_CLOUD_SIGNIN_ENABLED=1` | Authenticated calls only when explicitly invoked by the user |

### 3. Defense-in-Depth Loopback Security
1. **Per-Launch Auth Token**: Every HTTP/WebSocket request requires `X-Kdna-Work-Token` (`?token=` is restricted strictly to artifact streaming endpoints).
2. **DNS-Rebinding & CSRF Protection**: Enforces a loopback `Host` allowlist (`127.0.0.1`, `localhost`, `[::1]`) and rejects untrusted `Origin` headers on state-changing HTTP methods.
3. **Sandboxed Artifact Streaming**: Serves session artifacts with unconditional `Content-Security-Policy: sandbox` and `X-Content-Type-Options: nosniff`.
4. **Workspace Trust Gate**: Per-workspace `.coworker/config.toml` and `.coworker/mcp.json` are ignored until trusted, and safety/routing controls (`allowed_commands`, `fallback_model`, `attempt_round_limit`, `subagent_max_concurrency`, `permission_tier`) remain global-user-only.
5. **Hard-Floor Execution Safety**: Unbypassable command rules (`coworker/risk.py:HARD_FLOOR_RULES`), explicit three-rung approval ladder ([`docs/approval-ladder-1.md`](docs/approval-ladder-1.md)), optional Docker/Podman container isolation, and per-task git worktree isolation ([`docs/task-worktree-isolation-1.md`](docs/task-worktree-isolation-1.md)).

### 4. Multi-Host Authority Boundary
When external companion clients or SDK clients (`sdk/python/kdna_session_client.py`) connect over an opt-in `sealed/1` relay (legacy developer-only), the **local KDNA Work server remains the sole source of truth** for devices, approvals, project event streams, and `.kdna` provenance (see [`docs/session-contract-1.md`](docs/session-contract-1.md), [`docs/session-relay-boundary.md`](docs/session-relay-boundary.md), and [`docs/protocols/companion-edge.md`](docs/protocols/companion-edge.md)).

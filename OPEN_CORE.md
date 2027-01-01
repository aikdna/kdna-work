# Open-Core Boundary & Sustainability

Great open-source software earns lasting trust through **clarity up front**—and through **honest, transparent updates** when an early `0.x` preview sharpens its product boundary. Like VS Code, Obsidian, and Zed, AIKDNA cleanly separates an **open, self-sufficient Apache-2.0 local core** from **optional distribution overlays and separate upstream/companion products**.

---

## 1. What Is Forever Open (`Apache-2.0`)

Everything required to run a general local desktop AI agent workstation—and to mount, consume, inspect, author, encrypt, and share portable `.kdna` judgment files on your own machine—is open source with **zero vendor lock-in**:

- **The `.kdna` Open Standard & Toolchain**: [`aikdna/kdna`](https://github.com/aikdna/kdna) (Container `0.6.0`, `@aikdna/kdna-core`, `@aikdna/kdna-read`), [`aikdna/kdna-cli`](https://github.com/aikdna/kdna-cli), [`aikdna/kdna-skills`](https://github.com/aikdna/kdna-skills) (`@aikdna/kdna-mcp-server`), and [`aikdna/kdna-assets`](https://github.com/aikdna/kdna-assets) — permanently **100% account-free**.
- **KDNA Work Desktop Workstation (`aikdna/kdna-work`, `Apache-2.0`)**:
  - Full **Tauri (Rust)** desktop shell + **Python FastAPI** agent sidecar + **React/Vite** frontend;
  - **General Local Agent Capabilities (No `.kdna` Required)**: open any local folder and execute multi-step autonomous tasks with Word/Excel/PowerPoint/code deliverables, file & terminal tools, turn checkpoints & undo, three-rung approval ladder, hard-floor command guards, container/worktree isolation, bi-temporal local memory, fragmented notes, MCP client, local connectors, scheduled routines, and optional `fallback_model` failover;
  - **Permanent Free Read-Only Mounting & Consumption of Arbitrary `.kdna` Files**: import, mount, and consume any user-supplied `.kdna` judgment file—whether a public engineering/writing standard from KDNA Hub or a personal `.kdna` file exported from upstream AIKDNA—with deterministic `F-01` safety circuit-breaker routing, `F-02` tri-state zero-entry consumption, `kdna@0.49.1` craft validation, and clickable turn attribution (`read_trace`);
  - **Zero-Public-IP Two-Way Chat Channels**: Feishu/Lark WebSocket long connection, Slack Socket Mode, and **pure-`httpx` Apache-2.0 Telegram long-polling** (`coworker/connectors/telegram_poll.py`) — bundled directly into official macOS DMGs with **zero LGPL dependencies** (`python-telegram-bot` is permanently excluded from PyInstaller specs);
  - **Super Assistant** (`local:default`), **`.kdna` Creation Studio** (`kdna.draft/1`, including offline local Whisper voice interviews and field-level `kdna diff`), the single-source bilingual *KDNA Whitepaper* (`2.2.2`), and embedded pure-ESM `kdna-reader-core` 3D Reader modules;
  - **Companion Edge Protocol (`sealed/1`, legacy developer-only)**: the Apache-2.0 RFC 9180 HPKE implementation, device registry, and pairing code remain in `coworker/edge/`; direct LAN pairing is retired and the default OSS build keeps companion features behind the collapsed developer disclosure ([`docs/protocols/companion-edge.md`](docs/protocols/companion-edge.md)).

You can clone, audit, self-build, fork, and run KDNA Work locally under [`LICENSE`](LICENSE) without ever creating an account.

### 0.3.1 Preview Boundary Convergence: Personal `Soul KDNA` Cultivation

In **`0.3.1` Public Preview**, we transparently converged an early `0.x` product boundary and removed the dedicated local `Soul KDNA` personal cultivation/creation/management module (`soul_kdna.py`, `soul_routes.py`, `SoulKdnaScreen`, and channel `soul_policy` controls) from `KDNA Work` in the same PR as this document update—never silently, and with zero contradiction between code and `OPEN_CORE.md`:

- **What moved upstream**: Long-term personal `Soul KDNA` cultivation and cross-device end-to-end encrypted personal sovereignty return upstream to **AIKDNA**, where personal longitudinal state has a single authoritative lifecycle instead of splitting across diverging local engines.
- **What `KDNA Work` focuses on**: Being a **rock-solid general open-source Agent workstation even without mounting any `.kdna` file**, while continuing **forever under Apache-2.0 and free of charge** to support **read-only mounting and consumption of arbitrary user-imported `.kdna` files** (including personal `.kdna` files exported from AIKDNA and synced locally via standard folders such as `iCloud Drive/AIKDNA/`), plus `.kdna` Creation Studio, Embedded 3D Reader, Bi-Temporal Memory, and Fragmented Notes.
- **No `Views` opinion cards**: `KDNA Work` remains focused on task execution, structured judgment files, and verifiable deliverables—it does not ship personal `Views` opinion cards.

---

## 2. Zero Telemetry, Zero Cloud Heartbeat & Local-First Boundary

- **No periodic network calls (Zero Cloud Heartbeat)**: Default OSS installs never phone home, never run background telemetry beacons, and never poll cloud endpoints on boot or timers.
- **Account-free local core (Local-First)**: Skipping sign-in unlocks 100% of single-machine capabilities—general agent execution, local Super Assistant, read-only mounting & consumption of arbitrary `.kdna` files, Bi-Temporal Memory, Fragmented Notes, Chat Channels, `.kdna` Studio, and 3D Reader.
- **Pure-local capability resolution (`GET /v1/capabilities`)**: UI feature visibility is computed strictly from local `product.json`, local `config.toml`, environment variables, and local device state — making **0 outbound network calls**.
- **Model Connection**: KDNA Work connects directly to your chosen model provider or local **Ollama** (including local `AIKDNA-Forge` endpoints) and does not bundle free LLM credits. Keys live in local `0600` storage / OS Keyring.

---

## 3. VS Code-Style `product.json` Distribution Overlay

Rather than scattering conditional commercial branding or dead buttons across open-source code, KDNA Work follows a **VS Code-style `product.json` overlay** pattern:

- The repository ships a clean, neutral OSS default at [`kdna-work/product.json`](kdna-work/product.json):
  ```json
  {
    "name": "KDNA Work",
    "distribution": "oss",
    "cloudIdentity": {
      "enabled": false,
      "providers": {}
    },
    "companionEdge": {
      "mode": "developer_only",
      "defaultEdgeMode": "sealed",
      "managedRelayUrl": null,
      "protocolDoc": "docs/protocols/companion-edge.md"
    }
  }
  ```
- Self-hosters, enterprises, or optional managed distributions override behavior cleanly by providing a `product.json` overlay via `KDNWORK_PRODUCT_JSON=/path/to/product.json` (or packaging their own `product.json` next to the binary).
- In default OSS (`companionEdge.mode: "developer_only"`), companion pairing controls stay tucked inside a clean collapsed developer disclosure in **Settings → Channels** until a user explicitly configures `mobile_relay_ws_url`, sets `KDNWORK_COMPANION_EDGE=enabled`, or pairs a device.

---

## 4. External Companion Ecosystem & Optional Services

To fund sustained full-time engineering on the open protocol and desktop workstation without locking down local features, AIKDNA develops separate upstream personal apps and optional hosted services in private repositories:

| Layer | License / Availability | Role |
| :--- | :--- | :--- |
| **KDNA Work Desktop (`aikdna/kdna-work`)** | **Apache-2.0** (Open Source) | General local desktop AI agent workstation (works without `.kdna`), permanent free read-only mounting & consumption of arbitrary user-imported `.kdna` files, Chat Channels (incl. pure-`httpx` Telegram in DMGs), `.kdna` Studio, 3D Reader, and legacy developer-only Companion Edge code |
| **Companion Edge Protocol (`sealed/1`)** | **Apache-2.0** (Open Spec & Implementation; legacy developer-only) | RFC 9180 HPKE end-to-end encrypted wire format and reference code retained for opt-in relay/developer use; direct LAN pairing is retired |
| **`KDNA Reader` Native macOS Shell** | Free notarized binary (`aikdna/kdna-reader-releases`) | Lightweight standalone `.kdna` viewer (core pure-ESM reader modules are Apache-2.0 inside KDNA Work) |
| **Upstream `AIKDNA` & Optional Hosted Identity / Services** | Separate Commercial Products / Services | Long-term personal `Soul KDNA` cultivation, cross-device E2EE personal sovereignty, and optional `AIKDNA ID` overlays — never required to run KDNA Work locally or to mount `.kdna` files |

---

## 5. No Surprises Commitment

1. **No bait-and-switch on local features**: General agent execution, deliverables, read-only mounting & consumption of arbitrary user-imported `.kdna` files, Bi-Temporal Memory, Fragmented Notes, Feishu/Telegram/Slack channels, `.kdna` Studio/Reader, and user-configured model providers / local Ollama in `aikdna/kdna-work` remain account-free and Apache-2.0. Whenever early `0.x` scope converges (as in `0.3.1` for personal `Soul KDNA` cultivation), we document the boundary transparently in the same PR and release notes.
2. **Protocol openness**: The Container `0.6.0` `.kdna` standard and the legacy `sealed/1` protocol and reference implementation remain Apache-2.0, so any developer can inspect, build, or consume `.kdna` assets without proprietary lock-in.
3. **Trademark clarity**: Source code is Apache-2.0; official names, logos, and notarized binaries are governed by [`TRADEMARK.md`](TRADEMARK.md).

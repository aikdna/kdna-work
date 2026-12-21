# Open-Core Boundary & Sustainability

Great open-source software earns lasting trust through **clarity up front**, not surprise paywalls later. Like VS Code, Obsidian, and Zed, AIKDNA cleanly separates an **open, self-sufficient Apache-2.0 local core** from **optional distribution overlays and external companion products**.

---

## 1. What Is Forever Open (`Apache-2.0`)

Everything required to author, inspect, encrypt, share, and execute `.kdna` judgment systems on your own machine is open source with **zero vendor lock-in**:

- **The `.kdna` Open Standard & Toolchain**: [`aikdna/kdna`](https://github.com/aikdna/kdna) (Container `0.6.0`, `@aikdna/kdna-core`, `@aikdna/kdna-read`), [`aikdna/kdna-cli`](https://github.com/aikdna/kdna-cli), [`aikdna/kdna-skills`](https://github.com/aikdna/kdna-skills) (`@aikdna/kdna-mcp-server`), and [`aikdna/kdna-assets`](https://github.com/aikdna/kdna-assets) — permanently **100% account-free**.
- **KDNA Work Desktop Workstation (`aikdna/kdna-work`, `Apache-2.0`)**:
  - Full **Tauri (Rust)** desktop shell + **Python FastAPI** agent sidecar + **React/Vite** frontend;
  - All local agent capabilities: Word/Excel/PowerPoint/code deliverables, file & terminal tools, turn checkpoints & undo, approval ladder, container/worktree isolation, MCP client, local connectors, scheduled routines, and optional `fallback_model` failover;
  - **Terminal-Sovereign Soul KDNA**: local personal judgment authoring, explicit diff-merge review, clickable turn attribution, and zero background auto-sync;
  - **Zero-Public-IP Two-Way Chat Channels**: Feishu/Lark WebSocket long connection, Slack Socket Mode, and **pure-`httpx` Apache-2.0 Telegram long-polling** (`coworker/connectors/telegram_poll.py`) — bundled directly into official macOS DMGs with **zero LGPL dependencies** (`python-telegram-bot` is permanently excluded from PyInstaller specs);
  - **Super Assistant** (`local:default`), `.kdna` Authoring Studio (`kdna.draft/1`), the single-source bilingual *KDNA Whitepaper* (`2.2.1`), and embedded pure-ESM `kdna-reader-core` 3D Reader modules;
  - **Companion Edge Protocol (`sealed/1`, legacy developer-only)**: the Apache-2.0 RFC 9180 HPKE implementation, device registry, and pairing code remain in `coworker/edge/`; direct LAN pairing is retired and the default OSS build keeps companion features behind the collapsed developer disclosure ([`docs/protocols/companion-edge.md`](docs/protocols/companion-edge.md)).

You can clone, audit, self-build, fork, and run KDNA Work locally under [`LICENSE`](LICENSE) without ever creating an account.

---

## 2. Zero Telemetry, Zero Cloud Heartbeat & Local-First Boundary

- **No periodic network calls (Zero Cloud Heartbeat)**: Default OSS installs never phone home, never run background telemetry beacons, and never poll cloud endpoints on boot or timers.
- **Account-free local core (Local-First)**: Skipping sign-in unlocks 100% of single-machine capabilities, local Super Assistant, Soul KDNA, Chat Channels, `.kdna` Studio, and 3D Reader.
- **Pure-local capability resolution (`GET /v1/capabilities`)**: UI feature visibility is computed strictly from local `product.json`, local `config.toml`, environment variables, and local device state — making **0 outbound network calls**.
- **Bring Your Own Model**: KDNA Work does not sell LLM tokens or proxy prompts through an AIKDNA server. Keys live in local `0600` storage / OS Keyring and requests go directly to your chosen provider or local **Ollama**.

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

To fund sustained full-time engineering on the open protocol and desktop workstation without locking down local features, AIKDNA develops optional companion apps and hosted services in separate private repositories:

| Layer | License / Availability | Role |
| :--- | :--- | :--- |
| **KDNA Work Desktop (`aikdna/kdna-work`)** | **Apache-2.0** (Open Source) | Full local desktop AI workstation, Soul KDNA, Chat Channels (incl. pure-`httpx` Telegram in DMGs), `.kdna` Studio, 3D Reader, and legacy developer-only Companion Edge code |
| **Companion Edge Protocol (`sealed/1`)** | **Apache-2.0** (Open Spec & Implementation; legacy developer-only) | RFC 9180 HPKE end-to-end encrypted wire format and reference code retained for opt-in relay/developer use; direct LAN pairing is retired |
| **`KDNA Reader` Native macOS Shell** | Free notarized binary (`aikdna/kdna-reader-releases`) | Lightweight standalone `.kdna` viewer (core pure-ESM reader modules are Apache-2.0 inside KDNA Work) |
| **Optional Managed Companion Apps & Hosted Relay / Identity** | Separate Commercial Products / Services | Optional managed mobile companion, hosted zero-knowledge `sealed/1` relay, and `AIKDNA ID` cross-device identity overlays — never required to run KDNA Work locally |

---

## 5. No Surprises Commitment

1. **No bait-and-switch on local features**: Local agent execution, deliverables, Soul KDNA, Feishu/Telegram/Slack channels, `.kdna` Studio/Reader, and BYO-LLM support in `aikdna/kdna-work` remain account-free and Apache-2.0.
2. **Protocol openness**: The legacy `sealed/1` protocol and its reference implementation remain Apache-2.0, so any developer can build a compatible client or relay using [`docs/protocols/companion-edge.md`](docs/protocols/companion-edge.md) without proprietary lock-in.
3. **Trademark clarity**: Source code is Apache-2.0; official names, logos, and notarized binaries are governed by [`TRADEMARK.md`](TRADEMARK.md).

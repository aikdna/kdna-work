# Open-Core Boundary & Sustainability

Open-source software earns lasting trust through clarity up front. Like VS Code, Obsidian, and Zed, AIKDNA cleanly separates an **open, self-sufficient Apache-2.0 local core** from **optional distribution overlays and separate commercial apps**.

---

## 1. What Is Open Source (`Apache-2.0`)

Everything required to run a local desktop AI agent workstation—and to mount, read, author, encrypt, and share portable `.kdna` judgment files on your own machine—is open source under Apache-2.0 with zero vendor lock-in:

- **The `.kdna` Open Standard & Toolchain**: [`aikdna/kdna`](https://github.com/aikdna/kdna) (Container `0.6.0`, `@aikdna/kdna-core`, `@aikdna/kdna-read`), [`aikdna/kdna-cli`](https://github.com/aikdna/kdna-cli), [`aikdna/kdna-skills`](https://github.com/aikdna/kdna-skills) (`@aikdna/kdna-mcp-server`), [`aikdna/kdna-assets`](https://github.com/aikdna/kdna-assets), and [`aikdna/kdna-reader`](https://github.com/aikdna/kdna-reader) — local tools requiring no account.
- **KDNA Work Desktop Workstation (`aikdna/kdna-work`, `Apache-2.0`)**:
  - Full **Tauri (Rust)** desktop shell + **Python FastAPI** agent sidecar + **React/Vite** frontend;
  - **Local Desktop Agent Execution**: work directly on local folders, Word/Excel/PowerPoint/code deliverables, file & terminal tools, turn checkpoints & undo, three-rung approval ladder, hard-floor command guards, container/worktree isolation, bi-temporal local memory, fragmented notes, MCP client, local connectors, scheduled routines, and optional `fallback_model` failover;
  - **Read-Only `.kdna` Mounting & Authoring**: mount local `.kdna` judgment files (public standards from KDNA Hub or personal `.kdna` files exported from AIKDNA) as read-only task context with selective loading, safety-boundary routing, `@aikdna/kdna-cli@0.49.2` validation, clickable turn attribution (`read_trace`), and **`.kdna` Creation Studio** (including offline local Whisper voice interviews and field-level `kdna diff`);
  - **Zero-Public-IP Two-Way Chat Channels**: Feishu/Lark WebSocket long connection, Slack Socket Mode, and native `httpx` Apache-2.0 Telegram long-polling (`coworker/connectors/telegram_poll.py`) with zero LGPL dependencies;
  - **Super Assistant** (`local:default`), the bundled bilingual *KDNA Whitepaper* (`2.2.2`), embedded pure-ESM `kdna-reader-core` 3D Reader modules, and the legacy developer-only **Companion Edge Protocol (`sealed/1`)** implementation ([`docs/protocols/companion-edge.md`](docs/protocols/companion-edge.md)).

You can clone, audit, self-build, fork, and run KDNA Work locally under [`LICENSE`](LICENSE) without creating an account.

### 0.3.1 Scope Note

In `0.3.1` Preview, we removed the early experimental local `Soul KDNA` module so KDNA Work stays focused on desktop agent workflows and `.kdna` authoring and reading. Personal `.kdna` files exported from AIKDNA continue to mount locally as read-only task context (for example via standard synced folders such as `iCloud Drive/AIKDNA/`).

---

## 2. Privacy, Local Operation & Model Connection

- **No background telemetry**: Default open-source installs do not phone home, do not run analytics beacons, and do not make periodic background network check-ins on boot or timers.
- **Local-first workspaces**: This preview focuses on local workspaces without requiring sign-in; optional account sign-in and cross-device sharing will open in a future release.
- **Pure-local capability resolution (`GET /v1/capabilities`)**: UI feature visibility is computed strictly from local `product.json`, local `config.toml`, environment variables, and local device state, making zero outbound network calls.
- **Model Connection**: KDNA Work connects directly to your chosen model provider or local **Ollama** and does not include bundled model credits. Provider credentials stay in local `0600` storage or your OS Keyring.

---

## 3. VS Code-Style `product.json` Distribution Overlay

Rather than scattering conditional commercial branding across open-source code, KDNA Work follows a **VS Code-style `product.json` overlay** pattern:

- The repository ships a neutral open-source default at [`kdna-work/product.json`](kdna-work/product.json):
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
- Self-hosters, enterprises, or optional managed distributions override behavior cleanly by supplying a `product.json` overlay via `KDNWORK_PRODUCT_JSON=/path/to/product.json` (or packaging their own `product.json` next to the binary).
- In default open-source builds (`companionEdge.mode: "developer_only"`), companion pairing controls stay collapsed under developer settings in **Settings → Channels** until a user explicitly configures `mobile_relay_ws_url`, sets `KDNWORK_COMPANION_EDGE=enabled`, or pairs a device.

---

## 4. Ecosystem & Optional Commercial Products

To fund sustained full-time engineering on the open protocol and desktop workstation without locking down local features, AIKDNA develops separate commercial apps and optional services in private repositories:

| Layer | License / Availability | Role |
| :--- | :--- | :--- |
| **KDNA Work Desktop (`aikdna/kdna-work`)** | **Apache-2.0** (Open Source) | Local desktop AI agent workstation, read-only `.kdna` mounting, `.kdna` Creation Studio, Chat Channels, embedded 3D Reader, and legacy developer-only Companion Edge code |
| **Companion Edge Protocol (`sealed/1`)** | **Apache-2.0** (Open Spec & Implementation; legacy developer-only) | RFC 9180 HPKE end-to-end encrypted wire format and reference code retained for opt-in relay/developer use; direct LAN pairing is retired |
| **`KDNA Reader` Desktop (`aikdna/kdna-reader`)** | **Apache-2.0** (Open Source · notarized macOS binary at `aikdna/kdna-reader-releases`) | Lightweight standalone `.kdna` viewer, 3D helix inspector, visual diff, and Agent setup helper |
| **`AIKDNA` Apps & Optional Hosted Services** | Separate Commercial Products / Services | Dedicated personal `.kdna` apps, end-to-end encrypted cross-device sync, and optional `AIKDNA ID` sharing — never required to run KDNA Work locally |

---

## 5. Long-Term Commitments

1. **Open local core**: Local agent execution, real deliverables, read-only `.kdna` mounting, Bi-Temporal Memory, Fragmented Notes, Feishu/Telegram/Slack channels, `.kdna` Studio/Reader, and user-configured model providers / local Ollama in `aikdna/kdna-work` remain Apache-2.0 and usable locally.
2. **Protocol openness**: The Container `0.6.0` `.kdna` standard and the legacy `sealed/1` protocol and reference implementation remain Apache-2.0, so any developer can inspect, build, or consume `.kdna` files without proprietary lock-in.
3. **Trademark clarity**: Source code is Apache-2.0; official names, logos, and notarized binaries are governed by [`TRADEMARK.md`](TRADEMARK.md).

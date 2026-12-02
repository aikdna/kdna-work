# Open-Core Boundary & Sustainability

We believe great open-source software earns lasting trust through **clarity up front**, not surprise paywalls later. Like projects such as OpenCode, Obsidian, and Zed, AIKDNA separates an **open, self-sufficient local core** from **commercial companion products and optional ecosystem services**.

---

## 1. What Is Forever Open (`Apache-2.0`)

Everything required to author, inspect, encrypt, share, and execute `.kdna` judgment systems on your own computer is open source with **zero vendor lock-in**:

- **The `.kdna` Open Standard & Toolchain**: [`aikdna/kdna`](https://github.com/aikdna/kdna) (container spec `0.6.0`, `@aikdna/kdna-core`, `@aikdna/kdna-read`), [`aikdna/kdna-cli`](https://github.com/aikdna/kdna-cli), [`aikdna/kdna-skills`](https://github.com/aikdna/kdna-skills) (`@aikdna/kdna-mcp-server`), and [`aikdna/kdna-assets`](https://github.com/aikdna/kdna-assets) — permanently **100% account-free**.
- **KDNA Work Desktop Workstation (`aikdna/kdna-work`, `Apache-2.0`)**:
  - Full **Tauri v2 (Rust)** desktop shell + **Python FastAPI** agent sidecar + **React/Vite** frontend;
  - All local agent capabilities: Word/Excel/code deliverables, file & terminal tools, approval ladder, container/worktree isolation, MCP client, local connectors, and scheduled routines;
  - `.kdna` authoring Studio (`kdna.draft/1` & Container `0.6.0`), the built-in bilingual *KDNA Whitepaper* (`1.0.2`), and the embedded pure-ESM `kdna-reader-core` modules (full reading & 3D inspection parity with KDNA Reader `v0.3.7`);
  - **Skip-login local standalone mode** and **zero background cloud heartbeat**.

You can clone, audit, self-build, fork, and run KDNA Work locally under the terms of [`LICENSE`](LICENSE) without ever creating an AIKDNA account.

---

## 2. Bring Your Own Model (Factual Posture Today)

- **Today**, KDNA Work does **not** bundle free LLM credits or sell tokens. You bring your own API keys (OpenAI, Anthropic, Google Gemini, DeepSeek, Kimi, Qwen, MiniMax, Mistral, xAI, Together, Fireworks, OpenRouter, etc.) or run local models via **Ollama**.
- Your model keys are stored locally (`0600` secret store / OS Keyring) and traffic goes directly from your machine to the provider you select.
- Regardless of how optional cloud or ecosystem services evolve in the future, **BYO-LLM and local offline execution in KDNA Work's Apache-2.0 core remain first-class and open with zero lock-in**.

---

## 3. What `KDNA ID` & Commercial Ecosystem Products Cover

To sustain full-time engineering on both the open protocol and end-user apps without compromising the local desktop codebase, AIKDNA develops commercial companion software and optional account-backed services in separate private repositories:

| Layer | Status | Open / Commercial | Purpose |
| :--- | :--- | :--- | :--- |
| **`aikdna` Mobile App (iOS)** | Private Beta (TestFlight) | Closed Commercial | Flagship mobile companion for pocket voice/text capture, native 3D `.kdna` reading, on-the-go `.kdna` creation, and remote control of desktop KDNA Work |
| **`KDNA ID` Account Infrastructure** | Optional | Private Service | Identity infrastructure for **permissions/entitlements and cross-device information sharing** (mobile pairing, remote cross-device task dispatch, and future cross-device sharing) |
| **Encrypted Mobile Relay** | Private Service (In Development) | Private Service | Zero-knowledge sealed-frame transport bridging `aikdna` Mobile and desktop KDNA Work across networks (never stores plaintext or session state) |
| **`KDNA Reader` Native macOS Shell** | Live (`v0.3.7`) | Free notarized binary (shell source private; core reader modules Apache-2.0 inside KDNA Work) | Ultra-lightweight instant `.kdna` viewer distributed free via [`aikdna/kdna-reader-releases`](https://github.com/aikdna/kdna-reader-releases) |

### What Requires `KDNA ID` Inside KDNA Work?
- **Not required**: Opening KDNA Work, running local agent tasks, producing Word/Excel/code deliverables, authoring or unlocking `.kdna` files, running MCP/local connectors, or using local models.
- **Required**: Account-linked and cross-device operations — specifically pairing with `aikdna` Mobile over the cloud relay, dispatching work across devices, and future permission-controlled / cross-device information sharing features.

---

## 4. No Surprises Commitment

1. **No bait-and-switch on local features**: Local agent execution, local `.kdna` authoring/reading, and BYO-LLM support in `aikdna/kdna-work` will not be moved behind a mandatory login wall.
2. **Honest status labeling**: Features that depend on upcoming services (such as public App Store release of `aikdna` iOS or public cloud sign-in activation while anti-abuse rate limits finalize) are clearly labeled in the UI and docs rather than silently failing.
3. **Trademark clarity**: Source code is Apache-2.0; official names, logos, and notarized binaries are protected under [`TRADEMARK.md`](TRADEMARK.md).

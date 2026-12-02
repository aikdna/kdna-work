# Local & Custom Model Configuration

KDNA Work is **local-first and BYO-LLM**: you can run completely offline with **Ollama** or connect your own API key from any supported cloud or OpenAI-compatible provider. Today, KDNA Work does not bundle free LLM credits.

For the full configuration schema and environment variables, see [`CONFIGURATION.md`](CONFIGURATION.md).

---

## 1. Running 100% Locally with Ollama

1. Install and start [Ollama](https://ollama.com/) on your machine (default endpoint `http://127.0.0.1:11434`).
2. Pull a tool-calling-capable model that fits your available RAM, for example:
   ```bash
   ollama pull qwen3.5:4b      # Compact local model (~3.2 GB Q4_K_M, good for 16 GB RAM)
   # or a larger local model if you have 32 GB+ unified memory
   ```
3. In KDNA Work, open **Settings → Models → Ollama**, verify the local endpoint, and pick your pulled model (routed as `ollama:<model_name>`).
4. Optionally set it as your default or helper model in `<state-dir>/config.toml`:
   ```toml
   model = "ollama:qwen3.5:4b"
   # Or keep a frontier API model as `model` and offload lightweight tasks locally:
   # small_model = "ollama:qwen3.5:4b"
   # vision_model = "ollama:qwen2.5vl:7b"
   ```

---

## 2. Connecting Cloud & OpenAI-Compatible API Providers

1. Open **Settings → Models** in the GUI.
2. Select a built-in provider (**OpenAI, Anthropic, Google Gemini, DeepSeek, Kimi, Qwen, MiniMax, Mistral, xAI, Together, Fireworks, OpenRouter**) or add a custom OpenAI-compatible base URL.
3. Paste your API key and click **Verify** — KDNA Work runs a read-only `/models` check (zero generation cost) to confirm connectivity.

### Where Model Credentials Live
- Stored locally under `<state-dir>/secrets.json` (mode `0600`, inside `<state-dir>` mode `0700`) or OS Keyring — never committed to your project folder, never injected into prompts, and stripped from shell subprocess environments.
- You can also reference environment variables using `${ENV_VAR}` syntax inside `secrets.json` (for example `${OPENAI_API_KEY}` or `${DEEPSEEK_API_KEY}`).

---

## 3. Isolated Profiles & Upgrading Safely

- Default state lives at `~/.kdnawork/state` (macOS/Linux) or `%APPDATA%\kdnawork` (Windows), separate from any repository checkout or worktree.
- Upgrading KDNA Work binaries preserves your `~/.kdnawork/state` preferences, model keys, and sessions automatically.
- To run a completely clean test profile without touching your personal configuration, launch with an isolated state directory:
  ```bash
  COWORKER_STATE_DIR=$(mktemp -d) make server
  ```

# Security Policy

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for suspected security
vulnerabilities.

Instead, report vulnerabilities privately through one of the following channels:

1. **GitHub Private Vulnerability Reporting** (preferred):
   `https://github.com/aikdna/kdna-work/security/advisories/new`
2. **Email**: `security@aikdna.com` (fallback: `hello@aikdna.com`)

Please include:
- A clear description of the vulnerability and its impact
- Reproduction steps or a minimal proof of concept
- Affected KDNA Work version / commit SHA and OS

We aim to acknowledge reports within **72 hours** and coordinate responsible
disclosure once a fix is verified.

## Supported Versions

Security fixes are maintained on the latest release on `main` (currently `0.1.x`).

## Security Architecture & Scope

KDNA Work is a **local-first desktop workstation** composed of a Tauri v2 Rust
shell, a local loopback Python FastAPI sidecar, a React/Vite webview, and
bundled `.kdna` protocol tooling. Key security boundaries in scope:

- **Localhost Sidecar Boundary**:
  - Per-launch random bearer token (`Authorization: Bearer ...`) enforced on
    sidecar HTTP/WebSocket routes; `?token=` query authentication is restricted
    strictly to read-only artifact streaming (`GET /v1/sessions/*/artifacts/stream`).
  - `Host` allowlist (`127.0.0.1`, `localhost`, `[::1]`) against DNS rebinding
    and strict `Origin` checks on state-changing requests (`POST`/`PUT`/`PATCH`/`DELETE`).
- **Desktop Webview & Artifact Sandboxing**:
  - Non-null Tauri Content Security Policy (CSP) restricting script and network
    origins to the local desktop bundle and loopback sidecar.
  - Unconditional `Content-Security-Policy: sandbox` on streamed session
    artifacts and sandboxed preview iframes (never combining `allow-scripts`
    with `allow-same-origin`).
- **Workspace Sandbox, Protected Paths & Hard Kill Switch**:
  - File mutations and shell commands are confined to user-authorized workspace
    roots with protected-path denials, approval ladders, and POSIX process-group
    termination.
- **Cryptography & Cross-Device Pairing**:
  - Password-protected `.kdna` assets use authenticated encryption (RFC-0018
    AEAD + Argon2id/scrypt KDFs via `kdna-core` / Python Core `[argon2]`).
  - Optional mobile pairing uses HPKE (RFC 9180) end-to-end sealed frames and
    Ed25519 offline session verification.
- **BYO-LLM & Local-First Outbound Scope**:
  - When you configure your own API key (Anthropic, OpenAI, Gemini, DeepSeek,
    Kimi, Bedrock, Vertex, etc.) or external MCP connectors, prompts and attached
    context are sent directly from your machine to the provider you chose.
  - When running with local Ollama and without web search/connectors, inference
    stays on your machine.
  - Local credentials are stored in the OS keychain (`keyring`) and never
    committed to workspace repositories.

## Out of Scope

- Third-party LLM provider security or model hallucinations
- Social engineering, physical access to an already unlocked host, or
  vulnerabilities requiring the user to explicitly execute untrusted shell
  commands after an approval prompt

# Security Policy

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for suspected security
vulnerabilities.

Instead, report vulnerabilities privately through one of the following channels:

1. **GitHub Private Vulnerability Reporting** (preferred).
   [Open a private report](https://github.com/aikdna/kdna-work/security/advisories/new)
2. **Email**: `security@aikdna.com` (fallback: `hello@aikdna.com`)

Please include:
- A clear description of the vulnerability and its impact
- Reproduction steps or a minimal proof of concept
- Affected KDNA Work version / commit SHA and OS

We aim to acknowledge reports within **72 hours** and coordinate responsible
disclosure once a fix is verified.

## Supported Versions

Security fixes are developed on `main`. Published builds are listed under
[GitHub Releases](https://github.com/aikdna/kdna-work/releases).

## Security Architecture & Scope

KDNA Work is a **local-first desktop workstation** composed of a Tauri v2 Rust
shell, a local loopback Python FastAPI sidecar, a React/Vite webview, and
bundled `.kdna` protocol tooling. Key security boundaries in scope:

- **Localhost Sidecar Boundary**:
  - The per-launch sidecar token is carried in `X-Kdna-Work-Token` for protected
    HTTP routes and in the WebSocket subprotocol offer. Query-token
    authentication is limited to `GET` and `HEAD` on
    `/v1/sessions/*/artifacts/stream`. Device routes use their own credentials.
  - `Host` allowlist (`127.0.0.1`, `localhost`, `[::1]`) against DNS rebinding
    and strict `Origin` checks on state-changing requests (`POST`/`PUT`/`PATCH`/`DELETE`).
- **Desktop Webview & Artifact Sandboxing**:
  - Non-null Tauri Content Security Policy (CSP) restricting script and network
    origins to the local desktop bundle and loopback sidecar.
  - Unconditional `Content-Security-Policy: sandbox` on streamed session
    artifacts and sandboxed preview iframes (never combining `allow-scripts`
    with `allow-same-origin`).
- **Workspace Sandbox, Protected Paths & Hard Kill Switch**:
  - Built-in file tools check paths against workspace roots and protected
    paths. Shell tools check command permissions and support process-group
    termination on POSIX. Container execution, when configured, provides
    operating-system isolation for the commands run in that container.
- **Cryptography & Cross-Device Pairing**:
  - Password-protected `.kdna` assets use authenticated encryption (RFC-0018
    AEAD + Argon2id/scrypt KDFs via `kdna-core` / Python Core `[argon2]`).
  - Optional mobile pairing uses HPKE (RFC 9180) end-to-end sealed frames and
    Ed25519 offline session verification.
- **Model Provider & Local-First Outbound Scope**:
  - Model requests send prompts and attached context to the selected provider.
    A configured fallback model can receive a foreground request after a transient
    provider error. Connected tools send data to their configured services.
  - Automatic titles, post-turn memory, and Soul candidate extraction use the
    session's provider without failover. Titles can use the smaller configured
    model when it uses the same endpoint.
  - For on-device inference, select a local endpoint such as Ollama and keep
    external fallbacks, growth models, and connected tools disabled.
  - Local credentials are stored in the OS keychain (`keyring`) and never
    committed to workspace repositories.

## Out of Scope

- Third-party LLM provider security or model hallucinations
- Social engineering, physical access to an already unlocked host, or
  vulnerabilities requiring the user to explicitly execute untrusted shell
  commands after an approval prompt

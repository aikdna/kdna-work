# Companion Edge Protocol (`sealed/1`)

> **Status: Legacy developer-only reference.** Direct LAN companion pairing is retired in favor of local-first storage and standard Container `0.6.0` folder sync (such as `iCloud Drive/AIKDNA/`). This specification is retained solely as an archive reference for legacy/developer-only code paths (`companionEdge.mode: "developer_only"`).

The **Companion Edge Protocol** is an open, Apache-2.0 end-to-end encrypted protocol for pairing external companion devices (mobile apps, tablets, CLI clients, or custom self-hosted clients) with a local **KDNA Work** desktop instance over either a **local LAN connection** or an **untrusted WebSocket relay**.

Reference implementation: [`kdna-work/coworker/edge/`](../../kdna-work/coworker/edge/).

---

## 1. Architecture & Trust Model

KDNA Work enforces a strict split between **authority** and **transport**:

- **Sole Authority — Local KDNA Work Desktop (`127.0.0.1`)**:
  - Owns the device registry (`devices.json`), pairing approval/revocation, permission engine, session state, project event streams, and `.kdna` judgment provenance.
  - Revoking a device invalidates its access and refresh tokens immediately; every inbound frame re-checks device authority on disk (no connection-lifetime trust cache).
- **Untrusted Opaque Transport — Relay or LAN Link**:
  - An optional WebSocket relay only routes frames, holds bounded offline queues (72 h TTL), and collapses duplicate push notifications.
  - In `sealed/1` mode, the relay **never** sees plaintext message bodies, tool arguments, deliverables, or decryption keys, and **never** owns session state or event cursors (see [`docs/session-relay-boundary.md`](../session-relay-boundary.md)).

```text
Desktop KDNA Work (Authority + EdgeKeyRing)
   ├── LAN Direct Mode ───────────────▶ Companion Client (same network, no relay)
   └── Self-Hosted / Optional Relay ──▶ Opaque Relay (routes `sealed/1` ciphertext only)
                                           └──▶ Companion Client (RFC 9180 HPKE)
```

---

## 2. Cryptographic Suite (RFC 9180 HPKE)

Companion Edge avoids custom crypto primitives and binds directly to **RFC 9180 Hybrid Public Key Encryption (HPKE)**:

| Parameter | Value | Identifier |
| :--- | :--- | :--- |
| **KEM** | `DHKEM(X25519, HKDF-SHA256)` | `0x0020` |
| **KDF** | `HKDF-SHA256` | `0x0001` |
| **AEAD** | `ChaCha20-Poly1305` | `0x0003` |
| **HPKE Mode** | `mode_auth` (sender static key authenticated) | — |
| **Identity Signing** | Ed25519 (distinct from X25519 encryption keys) | — |
| **Wire Envelope** | `enc: "sealed/1"` | — |

### Why Per-Frame Encapsulation?
Relays may queue frames while a companion is offline, reorder frames, or reconnect without preserving transport state. Performing a fresh HPKE `Encap` per frame eliminates shared ratchet state: any queued frame decrypts independently whenever it arrives, as long as its key epoch is still inside its validity window (key window must cover the 72 h queue TTL; shorter windows fail closed at startup).

### Cross-Implementation Interoperability
- **Desktop (Python)**: `pyhpke` (`coworker/edge/crypto.py`)
- **Companion (TypeScript/JS)**: `@hpke/core` + `@hpke/chacha20poly1305`
- Both implementations are pinned byte-for-byte against frozen RFC 9180 test vectors in [`kdna-work/tests/fixtures/edge_hpke_vectors.json`](../../kdna-work/tests/fixtures/edge_hpke_vectors.json).

---

## 3. Wire Format (`sealed/1`)

A sealed frame is a flat JSON object whose top-level keys are restricted to an explicit allowlist (`coworker/edge/wire.py`):

| Group | Fields | Purpose |
| :--- | :--- | :--- |
| **Envelope** | `enc` | Literal `"sealed/1"` |
| **Routing Block** | `provider`, `kind`, `device_id`, `device_token`, `item_id`, `revision`, `collapse_key`, `client_nonce` | Minimal routing/queue/dedup metadata readable by an untrusted relay |
| **Key Binding** | `epoch`, `epoch_until`, `kdh`, `ksig`, `kds` | Sender's active X25519 epoch public key, expiry, Ed25519 identity (`kds`), and Ed25519 binding signature (`ksig`) |
| **Ciphertext** | `eph`, `ct` | Base64url-encoded (unpadded) per-frame HPKE encapsulated key and AEAD ciphertext |

### Authenticated Associated Data (AAD)
- `AAD = canonical_json(frame without "eph" and "ct")` — sorted keys, compact separators `("," , ":")`, printable-ASCII values only so Python `json.dumps` and JS `JSON.stringify` produce byte-identical bytes.
- Tampering with any routing field (`device_id`, `item_id`, `revision`, `epoch`, `device_token`, or key binding) causes AEAD open to fail closed with `edge_unauthenticated`.
- Inner payload consistency: after decryption, desktop verifies that `inner.device_id` and any routing fields (`item_id`, `revision`, `client_nonce`, `device_token`) match the outer routing block verbatim.

### Pairing Key Bundle & Handshake
1. During pairing, the companion publishes its static Ed25519 identity public key and current X25519 public key in the pairing slot using the prefix format:
   ```text
   edge1:<base64url_no_pad(ed25519_pub_32B)>:<base64url_no_pad(x25519_pub_32B)>
   ```
2. On approval, desktop signs and seals a proactive **welcome identity frame** containing its Ed25519 identity (`kds`), desktop fingerprint, active X25519 epoch (`kdh`/`epoch`/`epoch_until`), and `ksig` so the companion pins the desktop's identity immediately.
3. Content-bearing frames (`kind ∈ {"inbox_item", "answer"}`) travel exclusively inside `ct`. Desktop never silently downgrades a `sealed/1` frame to plaintext or falls back to plaintext for a device lacking a published edge bundle.
4. For dispatched tasks, desktop freezes `.kdna` judgment provenance at dispatch time (`TaskJudgmentIsolationRegistry`) and signs `ask_user` consumption receipts with its Ed25519 identity.

### Single-file approval

For a live task started from a paired companion, desktop can include `item.write_approval` inside a sealed `inbox_item` of kind `approval`. It contains `binding_id`, `relative_path`, `operation: "create_file"`, `file_count: 1`, `reversible: true`, and the UTC `expires_at`. This approval creates one new Markdown file of up to 64 KiB directly in the task workspace. The only change is the new file, which the owner can remove. File content and absolute paths stay on desktop.

The same device sends a sealed `answer` with the exact `item_id` and `revision`. The `resolution` string contains a JSON object with exactly these fields.

```json
{"schema":"kdna.write-approval/1","binding_id":"<binding_id>","decision":"once"}
```

Use `deny` in place of `once` to refuse the write. The offer expires after five minutes or when the original turn stops waiting. A repeated decision cannot execute the action twice. Desktop verifies the file path and bytes again before creating the file and preserves any file that appeared at the same path while approval was pending.

---

## 4. Operating Modes & Self-Hosted Setup

### Default Open-Source Posture (`developer_only`)
In the default Apache-2.0 distribution ([`kdna-work/product.json`](../../kdna-work/product.json)):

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

- No background telemetry or periodic network check-ins.
- `GET /v1/capabilities` resolves 100% locally and reports `companion_edge.state = "developer_only"` with `edge_mode = "sealed"`.
- Desktop keeps the sidebar and Super Assistant chrome uncluttered and places self-hosted pairing controls under a collapsed developer disclosure in **Settings → Channels**.

### Self-Hosted WebSocket Relay
To run your own companion relay with KDNA Work:

1. Add your WebSocket relay endpoint to `<state-dir>/config.toml`:
   ```toml
   mobile_relay_ws_url = "wss://relay.example.com/ws"
   ```
2. Supply your operator-provisioned relay token via SecretStore (`mobile-relay` profile) or environment variable `KDNWORK_MOBILE_RELAY_TOKEN`.
3. Launch KDNA Work with sealed edge enabled:
   ```bash
   export KDNWORK_COMPANION_EDGE=enabled
   export KDNWORK_EDGE_MODE=sealed
   ```
4. Once `mobile_relay_ws_url` is configured (or `KDNWORK_COMPANION_EDGE=enabled` is set, or a device is paired), `GET /v1/capabilities` resolves `companion_edge.state = "ready"`, surfacing companion pairing controls directly in the desktop UI.

### Direct result readback

Pairing, dispatch, and responses to approvals use the configured relay. Result content travels directly between an authenticated companion and the desktop. `KDNWORK_MOBILE_DIRECT_BIND=lan` enables the separate listener for `GET /mobile/inbox/items/{item_id}/body` on a trusted local network. The iOS app requires an HTTPS address for the desktop in release builds.

Product phone pairing requires the relay to verify both devices belong to the same account, including when the desktop body address is on the same Wi-Fi. Work requests `require_verified_account: true` and identifies its current `desktop_session_id` when creating the challenge. A compatible relay returns `account_verification: "required"`, the desktop account ID, and the one-time pairing QR image URL and expiration. Work accepts only a small PNG served on the configured HTTPS relay host. The authenticated relay route `GET /pairing/requests/{pairing_id}/account` attests the verified account, desktop session, pairing ID, and submitted phone public key using `account_verified: true`. Work checks the attestation at admission and again before approval. The desktop still confirms the device and decides each operation that needs permission.

Work checks the account authority and the relay’s `GET /devices/{device_id}/authorization` before accepting new managed companion operations or returning task contents. For a protected file, Work also checks that route with `file_sha256` before using the grant. Authorization reads identify the account, desktop session, device, scope (`pairing` or `asset`), optional file SHA-256, and state (`active` or `revoked`). Relay events `companion_access_changed` and `desktop_session_changed` ask Work to recheck current authority. A pairing change affects that link and its unfinished work. An asset change affects only the file grant. An account session ends only after the account authority confirms the revocation of that session. Loss of connectivity leaves the local session and workspace available while authority checks are unavailable.

With `include_delivery=1`, the dispatching device may receive a `delivery` object for a completed result that links to a single Markdown file. Work checks the write record for that dispatch and verifies the saved bytes. `delivery` contains `name`, `sha256`, `markdown`, and `citations`. When a paragraph contains an explicit `[judgment:…]` citation to a judgment recorded for the run, its entry includes `start_line`, `end_line`, and `judgment_ids`. Line numbers start at 1. The `judgment` object provides the asset version and judgment coordinates when recorded. The body response remains `Cache-Control: no-store`.

### A protected judgment for one phone task

Import a protected `.kdna` into the desktop Library. Preserve the original encrypted file to link the receipt back to that file on the phone. In Tasks, select one judgment, the paired phone, a Work folder, and the exact task text. Confirm the target model and unlock the file on the desktop with its password, recovery code, or device key. The first matching sealed dispatch uses the authorization within five minutes. The desktop can cancel it while it is pending. Work holds the verified judgment in memory for that task and sends it to the selected model and provider.

On direct readback, an executed selection has `judgment.authorization_scope` set to `"task"`. Existing companion readers recognize `judgment.mode: "workspace_active"` as a desktop-origin judgment. The receipt ties the selected asset version and judgment ID to the SHA-256 of the exact encrypted file. An item's `digest` covers that one judgment. Its `selection` index refers to the single-item read and its `judgment_id` identifies the judgment in the source file. Work serves result Markdown on the authenticated direct channel.

---

## 5. Capability Resolution (`GET /v1/capabilities`)

`GET /v1/capabilities` is a pure-local endpoint (also included additively on `GET /v1/channels`, `GET /v1/auth/status`, and `GET /v1/wall/status`) that performs **zero network calls**:

```json
{
  "distribution": "oss",
  "cloud_identity": {
    "enabled": false
  },
  "companion_edge": {
    "state": "developer_only",
    "show_sidebar_entry": false,
    "show_assistant_phone_tab": false,
    "edge_mode": "sealed",
    "protocol_doc": "docs/protocols/companion-edge.md",
    "notice": null
  }
}
```

Resolution precedence (`coworker/product_config.py:resolve_capabilities`):

1. `KDNWORK_COMPANION_EDGE=enabled` (or `KDNWORK_MOBILE_PAIRING_MODE=enabled`), OR `mobile_relay_ws_url` configured in `config.toml`, OR active `paired_device_count > 0` → **`ready`** (`show_sidebar_entry: true`, `show_assistant_phone_tab: true`).
2. `product.json` `companionEdge.mode == "enabled"` → **`ready`**.
3. `product.json` `companionEdge.mode == "account_gated"`:
   - Not signed in → **`sign_in_required`**.
   - Signed in with `"companion_edge"` in session capabilities → **`ready`**.
   - Signed in without `"companion_edge"` → **`unavailable`** (with optional `notice`).
4. Default (`"developer_only"`) → **`developer_only`**.

Custom distributions can supply an overlay via `KDNWORK_PRODUCT_JSON=/path/to/product.json` without patching KDNA Work's source tree.

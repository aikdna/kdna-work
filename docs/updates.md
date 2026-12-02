# KDNA Work Update Channel & Signature Verification

## 1. Build-Time Feed Configuration

Source builds and engineering previews ship with **no default update endpoint** — startup skips automatic update checks, and manual checks clearly report that no update feed is configured.

For official packaged releases, set `KDNAWORK_UPDATE_FEED_BASE_URL` at **build time** to the HTTPS directory hosting `latest.json` (with no embedded credentials, query strings, or fragments). For public releases on GitHub:

```text
https://github.com/aikdna/kdna-work/releases/latest/download
```

`KDNAWORK_UPDATE_CHANNEL` may be set at build time (default `stable`) and overridden at runtime to switch channels within the baked feed base URL:

| Channel | Manifest File | Trigger Tag Pattern |
| :--- | :--- | :--- |
| `stable` | `latest.json` | `vX.Y.Z` |
| `test` | `latest-test.json` | `vX.Y.Z-test` |

Because Tauri v2 provides only `current_version`, `target`, and `arch` built-in placeholders, channel routing is resolved in Rust (`kdna-work/surfaces/gui/src-tauri/src/updater.rs::feed_url()`).

---

## 2. End-to-End Release & Verification Flow

KDNA Work uses **GitHub Releases (`aikdna/kdna-work/releases`)** + a **minisign-signed update manifest** verified against the pinned public key in `tauri.conf.json` (`plugins.updater.pubkey` / [`docs/updater-pubkey.txt`](updater-pubkey.txt), key ID `87914A6E3F02B403`). No update endpoints ever point to upstream repositories, and unsigned or tampered archives are rejected before installation.

```text
  Build (`tauri build`, createUpdaterArtifacts)
      │  TAURI_SIGNING_PRIVATE_KEY / TAURI_SIGNING_PRIVATE_KEY_PASSWORD (operator secret)
      ▼
  <productName>.app.tar.gz (+ .sig) / installer (+ .sha256 checksum sidecar)
      │  make_update_manifest.py --channel <ch> → latest[-<ch>].json
      ▼
  GitHub Release on https://github.com/aikdna/kdna-work/releases
      │  feed: https://github.com/aikdna/kdna-work/releases/latest/download/latest[-<ch>].json
      ▼
  Installed app polls its channel feed → semver check → minisign verify → user confirmation → install
```

### Signing Key Discipline
- **Public key (committed)**: [`docs/updater-pubkey.txt`](updater-pubkey.txt) and `kdna-work/surfaces/gui/src-tauri/tauri.conf.json` (`plugins.updater.pubkey`), minisign key ID `87914A6E3F02B403`.
- **Private signing key**: Never committed to this repository. Release builders inject `TAURI_SIGNING_PRIVATE_KEY` and `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` strictly from operator secret storage at release-build time.
- **Test fixture key**: `e2e-workspace/fixtures/updater/test.key` is strictly a **disposable test key** used only by `e2e-workspace/verify_updater.py` and Rust signature unit tests — never used for real releases.

---

## 3. Security Properties

- **Verify before install**: `tauri-plugin-updater` validates the minisign signature (`minisign-verify`) during download and aborts immediately on mismatch or tampering.
- **Channel isolation**: `test` builds read only `latest-test.json`; `stable` builds read only `latest.json`.
- **Strict semver ordering**: Manifest version must be strictly greater than the installed version (`updater.rs` + negative e2e controls).
- **Tag-version lock**: `.github/workflows/release.yml` verifies that the git tag matches `tauri.conf.json` `version` before publishing a draft release.

---

## 4. Local Verification Commands

```bash
# 11-check Python updater & signature harness (includes tamper & wrong-key rejection)
python3 e2e-workspace/verify_updater.py

# Native Rust minisign signature verification tests
cd kdna-work/surfaces/gui/src-tauri && cargo test --test updater_signature
```

---

## 5. Troubleshooting

- **App does not prompt for an update**: Confirm the installed build was compiled with `KDNAWORK_UPDATE_FEED_BASE_URL`, check reachability of the channel manifest (`curl -I <feed-url>`), and verify the manifest version is newer than the installed build.
- **Update downloads but refuses to install**: Inspect sidecar logs under `<state-dir>/logs/` and `updater:error` events — most commonly caused by a signature mismatch against the pinned minisign public key.

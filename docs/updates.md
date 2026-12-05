# KDNA Work Update Channel & Signature Verification

## 1. Build-Time Feed Configuration

Source builds and engineering previews ship with **no default update endpoint** — startup skips automatic update checks, and manual checks clearly report that no update feed is configured.

The first macOS distribution (`0.1.2`) uses a signed, notarized DMG. Upgrade from that version by downloading a newer installer. [GitHub Releases](https://github.com/aikdna/kdna-work/releases)

When building a release with automatic updates, set `KDNAWORK_UPDATE_FEED_BASE_URL` at build time to the HTTPS directory hosting `latest.json`. The URL must omit credentials, a query string, and a fragment. For public releases on GitHub, the base URL is:

```text
https://github.com/aikdna/kdna-work/releases/latest/download
```

`KDNAWORK_UPDATE_CHANNEL` sets the build's channel and defaults to `stable`. The same environment variable can select a channel at runtime if its feed was compiled into that build. Each release build includes only its own feed.

| Channel | Build-time HTTPS directory | Manifest | Release tag |
| :--- | :--- | :--- | :--- |
| `stable` | `KDNAWORK_UPDATE_FEED_BASE_URL` | `latest.json` | `vX.Y.Z` |
| `test` | `KDNAWORK_UPDATE_TEST_FEED_BASE_URL` | `latest-test.json` | `vX.Y.Z-test` |

A test build with no test directory reports its update channel as unavailable. The release workflow uses the repository variable for the selected directory. Set `KDNAWORK_ALLOW_NO_UPDATE_FEED=1` to build a tagged release with updates disabled.

---

## 2. End-to-End Release & Verification Flow

GitHub Releases holds the signed installer archives and the manifest for each draft. A `-test` tag creates a draft prerelease. After its signed assets are available, serve its unchanged `latest-test.json` from the configured test HTTPS directory. Older test builds use that directory to discover each newer test version. GitHub's Latest endpoint serves ordinary releases and excludes prereleases.

The manifest references each archive by its release tag and carries the archive's minisign signature. The app checks the feed at startup or on request. When the user chooses to install a newer version, the updater downloads the archive and verifies it against the public key pinned in `tauri.conf.json` before installing. [Pinned public key](updater-pubkey.txt)

### Signing Key Discipline
- **Public key**. The app configuration and [the documented key](updater-pubkey.txt) must match byte-for-byte.
- **Private signing key**: Never committed to this repository. Release builders inject `TAURI_SIGNING_PRIVATE_KEY` and `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` strictly from operator secret storage at release-build time.
- **Test fixture key**: `e2e-workspace/fixtures/updater/test.key` is strictly a **disposable test key** used only by `e2e-workspace/verify_updater.py` and Rust signature unit tests — never used for real releases.

---

## 3. Security Properties

- **Verify before install**: `tauri-plugin-updater` validates the minisign signature (`minisign-verify`) during download and aborts immediately on mismatch or tampering.
- **Channel isolation**. Each channel uses its own configured directory and manifest name. A release contains only its own manifest.
- **Strict semver ordering**: Manifest version must be strictly greater than the installed version (`updater.rs` + negative e2e controls).
- **Tag-version lock**. The automated release workflow verifies that the tag matches the app version before creating a draft. The first macOS release uses a manually verified DMG and is excluded from the workflow's tag trigger.

---

## 4. Local Verification Commands

```bash
# Loopback manifest and signature harness, including tampering and interrupted downloads
python3 e2e-workspace/verify_updater.py

# Native Rust minisign signature verification tests
cd kdna-work/surfaces/gui/src-tauri && cargo test --test updater_signature
```

To rehearse installation on macOS, use two test builds with increasing app versions, the same opt-in test directory, and a matching disposable signing key and public key in the isolated candidates. Run from a disposable app location and workspace. Verify the signed upgrade and reopen the workspace. Repeat with a wrong signature and an interrupted download to check that the old app can still start and reopen the workspace.

---

## 5. Troubleshooting

- **App does not prompt for an update**. Confirm the installed build's channel has a compiled feed directory, check reachability of its manifest (`curl -I <feed-url>`), and verify the manifest version is newer than the installed build.
- **Update downloads but refuses to install**: Inspect sidecar logs under `<state-dir>/logs/` and `updater:error` events — most commonly caused by a signature mismatch against the pinned minisign public key.

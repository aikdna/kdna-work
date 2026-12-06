#!/usr/bin/env bash
# Build the macOS desktop app + a drag-to-install .dmg.
#
#   1. PyInstaller-bundle the server into a standalone onedir folder (no venv at runtime).
#   2. Stage it at binaries/sidecar/ for Tauri's `resources` slot (+ sign its Mach-Os).
#   3. `tauri build --bundles app` → kdna work.app (resources are copied in).
#   4. Build the compressed .dmg and its Finder layout with dmgbuild.
#
# Prerequisites (mirrors build_windows.ps1's header):
#   - Rust (rustup) + Node/npm, and the GUI deps installed (npm ci in surfaces/gui).
#   - Xcode command-line tools for deployment metadata verification. The app requires macOS 13.5.
#   - --native-bundle PATH or COWORKER_KDNA_NATIVE_BUNDLE pointing to the pinned
#     runtime created by packaging/prepare_kdna_native.py.
#   - --profile invitation excludes the Telegram listener SDK. The default is full.
#   - A Python venv at kdna-work/.venv with this package installed editable, plus the
#     build dependencies, from kdna-work:
#       python3 -m venv .venv
#       .venv/bin/pip install -e '.[bedrock]' pyinstaller tzdata typer
#       .venv/bin/pip install -e '../vendor/kdna-python-sdk[argon2]'
#     `typer` is needed only at BUILD time: PyInstaller walks the `mcp` package and
#     `mcp.cli` calls sys.exit() at import if typer is absent, which aborts the freeze.
#     (All runtime tool schemas are inlined under coworker.tools; zero git dependencies.)
#
# SIGNING: set APPLE_SIGNING_IDENTITY to a "Developer ID Application: … (TEAMID)" identity and
# `tauri build` signs the app and bundled sidecar with it. Builds without a
# Developer ID identity are for local development.
#
# NOTARIZATION (step 5, runs only when the identity is set): signs the .dmg CONTAINER, submits
# to Apple's notary service, staples the ticket, and verifies with spctl. Signing alone is NOT
# enough for public downloads — un-notarized apps get macOS's "Apple could not verify… Move to
# Trash?" dialog. Auth is an App Store Connect API key via NOTARYTOOL_API_KEY_PATH /
# NOTARYTOOL_API_KEY_ID / NOTARYTOOL_API_ISSUER_ID — exported by the release environment
# or supplied in an explicitly selected $OCW_NOTARY_ENV file.
# Vars missing → the DMG is still produced, with a loud warning.
#
# THAT ENV FILE IS A CONVENIENCE, NOT A CREDENTIAL STORE: it is gitignored (repo-root
# `.gitignore`) and must never be committed. Store release signing credentials in a
# dedicated secret manager or GitHub Protected Environment (`release-signing`).
#
# NO SECRET IN argv: the Apple-ID form feeds the app-specific password to notarytool's own
# secure prompt on STDIN (`printf '%s\n' "$NOTARYTOOL_APP_PASSWORD" | xcrun notarytool submit …`,
# no `--password` flag), because argv is world-readable via `ps`. notarytool 1.1.1 (Xcode 26.0)
# has no `@env:`/`@keychain:` prefix support for `--password` — measured 2026-09-16: the prefix
# is sent verbatim → "401 Invalid credentials", while an empty stdin fails closed with
# "Must provide an app-specific password". The ASC API-key form passes a FILE PATH (`--key`),
# never the secret itself.
#
# LOCAL ITERATION: leave APPLE_SIGNING_IDENTITY unset for a fully unsigned dev build, or set
# OCW_SKIP_NOTARIZE=1 to sign but skip the slow notary round-trip. Neither is distributable.
#
# Experimental (use-at-your-own-risk) connectors are EXCLUDED from this build by default —
# the spec strips coworker.connectors.experimental. Self-builders can opt in with:
#   COWORKER_EXPERIMENTAL=1 ./build_dmg.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
PLATFORM="$(cd "$HERE/.." && pwd)"
GUI="$PLATFORM/surfaces/gui"
usage() {
  printf 'Usage: %s [--native-bundle PATH] [--profile full|invitation]\n' "$0" >&2
  exit 2
}
COWORKER_MACOS_PACKAGE_PROFILE="${COWORKER_MACOS_PACKAGE_PROFILE:-full}"
while [ "$#" -gt 0 ]; do
  [ "$#" -ge 2 ] && [ -n "$2" ] || usage
  case "$1" in
    --native-bundle) COWORKER_KDNA_NATIVE_BUNDLE="$2" ;;
    --profile) COWORKER_MACOS_PACKAGE_PROFILE="$2" ;;
    *) usage ;;
  esac
  shift 2
done
case "$COWORKER_MACOS_PACKAGE_PROFILE" in full|invitation) ;; *) usage ;; esac
export COWORKER_MACOS_PACKAGE_PROFILE
: "${COWORKER_KDNA_NATIVE_BUNDLE:?KDNA_NATIVE_BUNDLE_REQUIRED: prepare the pinned native runtime first}"
export COWORKER_KDNA_NATIVE_REQUIRED=1 COWORKER_KDNA_NATIVE_BUNDLE
COWORKER_KDNA_NATIVE_BUNDLE="$("$PLATFORM/.venv/bin/python" "$HERE/stage_kdna_native.py" \
  --verify-bundle "$COWORKER_KDNA_NATIVE_BUNDLE")"
if ! "$PLATFORM/.venv/bin/python" -c 'from argon2.low_level import hash_secret_raw; from kdna.core import load_file'; then
  echo "Protected KDNA files need the KDNA Python SDK and Argon2. From kdna-work, run: .venv/bin/pip install -e '../vendor/kdna-python-sdk[argon2]'" >&2
  exit 1
fi
if ! "$PLATFORM/.venv/bin/python" -c 'import dmgbuild'; then
  echo "Install the pinned DMG tools with kdna-work/.venv/bin/pip install --require-hashes -r kdna-work/packaging/macos-dmg-requirements.txt" >&2
  exit 1
fi
APP="$(node -p "require('$GUI/src-tauri/tauri.conf.json').productName")"
APP_SLUG="kdna-work"
VERSION="$(node -p "require('$GUI/src-tauri/tauri.conf.json').version")"
TRIPLE="$(rustc -vV | sed -n 's/host: //p')"
ARCH="${TRIPLE%%-*}"

# CI keychain bootstrap: on a fresh runner the Developer ID cert exists only as the
# APPLE_CERTIFICATE secret (base64 .p12) — import it into a throwaway keychain so the
# sidecar codesign calls below can find the identity ("no identity found", v0.1.3 run
# 29773913622). tauri build does its OWN import later; this covers our signing, which
# runs first. Local builds never set APPLE_CERTIFICATE — the identity already lives in
# the login keychain, and this block is skipped.
if [ -n "${APPLE_CERTIFICATE:-}" ] && [ -n "${APPLE_SIGNING_IDENTITY:-}" ]; then
  echo "==> importing signing certificate into a temporary keychain"
  KC_DIR="$(mktemp -d)"
  KC="$KC_DIR/ocw-signing.keychain-db"
  KC_PASS="$(openssl rand -hex 16)"
  security create-keychain -p "$KC_PASS" "$KC"
  security set-keychain-settings -lut 21600 "$KC"
  security unlock-keychain -p "$KC_PASS" "$KC"
  echo "$APPLE_CERTIFICATE" | base64 -d > "$KC_DIR/cert.p12"
  security import "$KC_DIR/cert.p12" -P "${APPLE_CERTIFICATE_PASSWORD:-}" \
    -A -t cert -f pkcs12 -k "$KC"
  rm -f "$KC_DIR/cert.p12"
  # Allow codesign to use the key headlessly (no UI prompt exists on a runner).
  security set-key-partition-list -S "apple-tool:,apple:" -s -k "$KC_PASS" "$KC" >/dev/null
  security list-keychains -d user -s "$KC" login.keychain-db
fi

echo "==> [1/5] PyInstaller: bundling kdna-work-server ($TRIPLE, $COWORKER_MACOS_PACKAGE_PROFILE)"
"$PLATFORM/.venv/bin/pyinstaller" --noconfirm --clean \
  --distpath "$HERE/dist" --workpath "$HERE/build" "$HERE/kdna-work-server.spec"

echo "==> [2/5] staging sidecar resources"
# Onedir bundle (exe + _internal/) ships via Tauri `resources` as Contents/Resources/sidecar/
# — onefile's per-launch self-extraction cost 6-7s of boot splash. rm -rf first: cp WRITES
# THROUGH a symlink at the destination (a dev-convenience symlink in the old externalBin slot
# once clobbered another worktree's venv console script, caught 2026-07-11); also clears any
# stale onefile binary from pre-onedir builds.
mkdir -p "$GUI/src-tauri/binaries"
rm -rf "$GUI/src-tauri/binaries/sidecar" "$GUI/src-tauri/binaries/kdna-work-server-$TRIPLE"
# -L (dereference): Tauri's resource bundler flattens symlinks into duplicate REAL files.
# Python.framework's symlinks (Python -> Versions/Current/Python, …) therefore arrive in
# the .app as standalone copies whose framework-context signatures don't validate outside
# the bundle — notarization rejected them twice (submissions f73463f3, ca30027a,
# 2026-07-16). Dereferencing at staging makes what we SIGN byte-identical to what tauri
# COPIES, and every Mach-O below gets a plain file signature that stands alone.
cp -RL "$HERE/dist/kdna-work-server" "$GUI/src-tauri/binaries/sidecar"
if [ -n "$(find "$GUI/src-tauri/binaries/sidecar" -type l | head -1)" ]; then
  echo "ERROR: symlinks survived sidecar staging — tauri would flatten them into unsigned copies" >&2
  exit 1
fi
# Drop the pseudo-framework: after dereferencing, Python.framework is just a duplicate of
# _internal/Python (which the PyInstaller bootloader actually loads — verified by running
# the sidecar without it) plus an Info.plist. Any file living under a *.framework/ path
# triggers codesign/notary bundle inference, which can NEVER validate this flattened
# layout — three Invalid notarization verdicts (f73463f3, ca30027a, + one more) before
# this removal. No .framework may ever ship inside the sidecar resources.
rm -rf "$GUI/src-tauri/binaries/sidecar/_internal/Python.framework"
if [ -n "$(find "$GUI/src-tauri/binaries/sidecar" -type d -name "*.framework" | head -1)" ]; then
  echo "ERROR: a .framework appeared in the sidecar — it cannot pass notarization in this layout" >&2
  exit 1
fi
for forbidden in playwright pytest _pytest; do
  if [ -e "$GUI/src-tauri/binaries/sidecar/_internal/$forbidden" ]; then
    echo "ERROR: forbidden dev/browser directory appeared in sidecar: _internal/$forbidden" >&2
    exit 1
  fi
done
NODE_BINS="$(find "$GUI/src-tauri/binaries/sidecar" -type f -name "node" | sort)"
NODE_COUNT="$(printf '%s\n' "$NODE_BINS" | sed '/^$/d' | wc -l | tr -d ' ')"
if [ "$NODE_COUNT" -ne 1 ] || [ "$NODE_BINS" != "$GUI/src-tauri/binaries/sidecar/_internal/kdna-native/bin/node" ]; then
  echo "ERROR: expected exactly 1 Node.js binary (_internal/kdna-native/bin/node), found ${NODE_COUNT}:" >&2
  printf '%s\n' "$NODE_BINS" >&2
  exit 1
fi
chmod +x "$GUI/src-tauri/binaries/sidecar/kdna-work-server"

# Sign the sidecar's Mach-O files BEFORE tauri build: `tauri build` signs the .app (sealing
# resources into its signature) but does NOT sign nested binaries inside resources — unsigned
# Mach-Os there fail notarization. Hardened runtime + timestamp on every one, same identity,
# entitlements on the executable (disable-library-validation: the bundled python dylibs carry
# other Team IDs). externalBin used to get this from tauri itself.
if [ -n "${APPLE_SIGNING_IDENTITY:-}" ]; then
  echo "    signing sidecar binaries"
  SIDECAR="$GUI/src-tauri/binaries/sidecar"
  # Every Mach-O gets a plain FILE signature (no framework-bundle signing: the staged
  # tree is fully dereferenced, so each file must validate standalone — that is exactly
  # what the notary service checks). Entitlements only on the entrypoint
  # (disable-library-validation: the bundled python.org dylibs carry another Team ID).
  find "$SIDECAR" -type f ! -name "kdna-work-server" \
    ! -name "*.py" ! -name "*.pyc" ! -name "*.txt" ! -name "*.pem" ! -name "*.json" \
    -print0 | while IFS= read -r -d '' f; do
    case "$f" in
      */kdna-native/bin/node)
        # V8 needs a JIT entitlement under hardened runtime (otherwise it dies
        # with "Failed to reserve virtual memory for CodeRange" and every KDNA
        # native call fails in the signed app). Prove the signed binary starts.
        codesign --force --sign "$APPLE_SIGNING_IDENTITY" --timestamp --options runtime \
          --entitlements "$GUI/src-tauri/node-entitlements.plist" "$f"
        "$f" -e 'process.exit(0)' || {
          echo "ERROR: signed kdna-native node cannot start (JIT entitlement missing?)" >&2
          exit 1
        }
        continue
        ;;
    esac
    file -b "$f" | grep -q "Mach-O" || continue
    codesign --force --sign "$APPLE_SIGNING_IDENTITY" --timestamp --options runtime "$f"
  done
  codesign --force --sign "$APPLE_SIGNING_IDENTITY" --timestamp --options runtime \
    --entitlements "$GUI/src-tauri/entitlements.plist" "$SIDECAR/kdna-work-server"
fi

echo "==> [3/5] tauri build (.app)"
# The step-0 keychain bootstrap already installed the Developer ID identity; tauri's
# OWN p12 re-import (when APPLE_CERTIFICATE is set) fails with "MAC verification
# failed during PKCS12 import" against a fresh keychain even though the pair is valid
# (verified via `security import`). Unset the p12 so tauri signs with the installed
# keychain identity instead of re-importing. Keyless runs never set either.
if [ -n "${APPLE_CERTIFICATE:-}" ]; then
  unset APPLE_CERTIFICATE APPLE_CERTIFICATE_PASSWORD
fi
# Supply the updater signing key through the release environment or an explicit
# environment file. Fresh checkouts can build local installers without that key.
if [ -z "${TAURI_SIGNING_PRIVATE_KEY:-}" ] && [ -n "${OCW_UPDATER_ENV:-}" ]; then
  # shellcheck disable=SC1090
  source "$OCW_UPDATER_ENV"
fi
UPDATER_OVERLAY=()
if [ -n "${TAURI_SIGNING_PRIVATE_KEY:-}" ]; then
  UPDATER_OVERLAY=(--config '{"bundle":{"createUpdaterArtifacts":true}}')
else
  echo "    WARNING: no updater signing key — building WITHOUT auto-update artifacts (not releasable)."
  # The committed tauri.conf.json sets createUpdaterArtifacts:true, so a keyless
  # build MUST turn it back off explicitly: without this overlay tauri stops with
  # "A public key has been found, but no private key" AFTER bundling the .app
  # (measured 2026-09-16, tauri-cli 2.11.2, exit 1), which broke unsigned local dev
  # builds. Official release builds provide TAURI_SIGNING_PRIVATE_KEY via the
  # `release-signing` environment in `.github/workflows/release.yml`, so only
  # local keyless builds need this overlay.
  UPDATER_OVERLAY=(--config '{"bundle":{"createUpdaterArtifacts":false}}')
fi
# ${arr[@]+…} guard: plain "${arr[@]}" on an EMPTY array is an "unbound variable"
# under set -u on macOS's stock bash 3.2 — hit by keyless (fresh-clone) builds.
( cd "$GUI" && npm run tauri build -- --bundles app ${UPDATER_OVERLAY[@]+"${UPDATER_OVERLAY[@]}"} )

echo "==> [4/5] building the disk image and Finder layout"
BUNDLE="$GUI/src-tauri/target/release/bundle"
APP_BUNDLE="$BUNDLE/macos/$APP.app"
DMG="$BUNDLE/dmg/${APP_SLUG}_${VERSION}_${ARCH}.dmg"
"$PLATFORM/.venv/bin/python" "$HERE/smoke_kdna_native.py" \
  --app "$APP_BUNDLE" --reference "$COWORKER_KDNA_NATIVE_BUNDLE"
"$PLATFORM/.venv/bin/python" "$HERE/check_macos_invitation.py" \
  --profile "$COWORKER_MACOS_PACKAGE_PROFILE" "$APP_BUNDLE"
"$PLATFORM/.venv/bin/python" "$HERE/make_macos_dmg.py" "$APP_BUNDLE" "$DMG"

if [ "${OCW_SKIP_NOTARIZE:-}" = "1" ] && [ -n "${APPLE_SIGNING_IDENTITY:-}" ]; then
  # Local-iteration escape hatch: sign (seconds) but skip the notary round-trip
  # (minutes). Locally built DMGs carry no quarantine flag, so Gatekeeper never
  # prompts on this machine anyway. NEVER distribute a build made this way.
  echo "==> [5/5] OCW_SKIP_NOTARIZE=1 — signing container, SKIPPING notarize/staple (do not distribute)"
  codesign --sign "$APPLE_SIGNING_IDENTITY" --timestamp "$DMG"
elif [ -n "${APPLE_SIGNING_IDENTITY:-}" ]; then
  echo "==> [5/5] release finishing: sign container → notarize → staple"
  codesign --sign "$APPLE_SIGNING_IDENTITY" --timestamp "$DMG"

  # CI provides the App Store Connect key under tauri's APPLE_API_* names (release.yml)
  # — reuse the same key for the DMG-container notarization below.
  NOTARYTOOL_API_KEY_PATH="${NOTARYTOOL_API_KEY_PATH:-${APPLE_API_KEY_PATH:-}}"
  NOTARYTOOL_API_KEY_ID="${NOTARYTOOL_API_KEY_ID:-${APPLE_API_KEY:-}}"
  NOTARYTOOL_API_ISSUER_ID="${NOTARYTOOL_API_ISSUER_ID:-${APPLE_API_ISSUER:-}}"
  # Apple-ID + app-specific-password mode (notarytool --apple-id/--password/--team-id),
  # supported when no App Store Connect API key is configured.
  NOTARYTOOL_APPLE_ID="${NOTARYTOOL_APPLE_ID:-}"
  NOTARYTOOL_APP_PASSWORD="${NOTARYTOOL_APP_PASSWORD:-}"
  NOTARYTOOL_TEAM_ID="${NOTARYTOOL_TEAM_ID:-${APPLE_TEAM_ID:-}}"

  if [ -z "${NOTARYTOOL_API_KEY_PATH:-}" ] && [ -n "${OCW_NOTARY_ENV:-}" ]; then
    set -a; # shellcheck disable=SC1090
    source "$OCW_NOTARY_ENV"; set +a
  fi
  if [ -n "${NOTARYTOOL_API_KEY_PATH:-}" ] && [ -n "${NOTARYTOOL_API_KEY_ID:-}" ] \
     && [ -n "${NOTARYTOOL_API_ISSUER_ID:-}" ]; then
    xcrun notarytool submit "$DMG" \
      --key "$NOTARYTOOL_API_KEY_PATH" \
      --key-id "$NOTARYTOOL_API_KEY_ID" \
      --issuer "$NOTARYTOOL_API_ISSUER_ID" \
      --wait
  elif [ -n "${NOTARYTOOL_APPLE_ID:-}" ] && [ -n "${NOTARYTOOL_APP_PASSWORD:-}" ] \
       && [ -n "${NOTARYTOOL_TEAM_ID:-}" ]; then
    # Apple-ID + app-specific-password auth via environment / CI secrets.
    # The password goes in on STDIN to notarytool's own secure prompt — never as
    # `--password <value>`, which would leave it in argv where any local process
    # can read it out of `ps`. `printf` is a shell builtin and the value crosses
    # a PIPE (no temp file, no argv), and an empty stdin still fails closed
    # ("Must provide an app-specific password") instead of authenticating blank.
    printf '%s\n' "$NOTARYTOOL_APP_PASSWORD" | xcrun notarytool submit "$DMG" \
      --apple-id "$NOTARYTOOL_APPLE_ID" \
      --team-id "$NOTARYTOOL_TEAM_ID" \
      --wait
  else
    echo "    WARNING: DMG is signed but NOT notarized — public downloads will see the"
    echo "    'Move to Trash' dialog. Provide either NOTARYTOOL_API_KEY_PATH/_KEY_ID/"
    echo "    _ISSUER_ID (App Store Connect key) or NOTARYTOOL_APPLE_ID/_APP_PASSWORD/"
    echo "    _TEAM_ID (Apple-ID + app-specific password)."
  fi
  xcrun stapler staple "$DMG"
  # The same check Gatekeeper runs on download — fail the build rather than ship a
  # DMG that greets users with the "Move to Trash" malware dialog.
  spctl -a -t open --context context:primary-signature "$DMG"
  echo "    Gatekeeper: accepted (notarized + stapled)"
else
  echo "    (unsigned dev build — set APPLE_SIGNING_IDENTITY for a distributable DMG)"
fi

echo ""
echo "==> [5/5] verifying the finished disk image"
"$PLATFORM/.venv/bin/python" "$HERE/make_macos_dmg.py" "$APP_BUNDLE" "$DMG" --verify

echo ""
echo "Done → $DMG"

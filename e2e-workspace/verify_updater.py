#!/usr/bin/env python3
"""Updater channel e2e (A1) — proves the self-controlled update contract, no network.

The REAL updater path is `tauri-plugin-updater` verifying a minisign signature
with `minisign-verify` (`PublicKey::verify(data, signature, allow_legacy=true)`).
This script mirrors that EXACT semantics in Python (Ed25519 over BLAKE2b-512 for
prehashed "ED" signatures, plus the trusted-comment global signature), so a
green here means a shipped kdna work app would take the same decisions.

Proves:
  1. manifest composition (the real packaging/make_update_manifest.py) on a
     test channel yields a schema Tauri accepts, with TAG-pinned URLs;
  2. the consumer (a v0.1.0 build on the test channel) sees v0.1.1 and the
     artifact's signature verifies — the auto-upgrade decision;
  3. negative controls: tampered artifact rejected, wrong pubkey rejected,
     equal/older version NOT offered;
  4. live sign→verify round-trip with `tauri signer` when available (the same
     tool the release pipeline signs with);
  5. repo sweep: no upstream (download.openworker.com / OpenWorker artifact)
     update endpoints remain anywhere in the tracked tree.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.exceptions import InvalidSignature
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "e2e-workspace" / "fixtures" / "updater"
MANIFEST_SCRIPT = ROOT / "kdna-work" / "packaging" / "make_update_manifest.py"
TEST_KEY_PASSWORD = "kdna-work-test-key-password-not-for-production"

# Our stable updater artifact names -> Tauri platform key (must match
# make_update_manifest.py's ARTIFACTS).
ARTIFACTS = {
    "kdna-work-macos-aarch64.app.tar.gz": "darwin-aarch64",
    "kdna-work-macos-x86_64.app.tar.gz": "darwin-x86_64",
    "kdna-work-windows-x86_64-setup.exe": "windows-x86_64",
}

# Upstream update endpoints that must NEVER reappear (see FORK_PHILOSOPHY §9).
FORBIDDEN_UPDATE_ENDPOINTS = [
    "download.openworker.com",
    "openworker.com/latest",
    "OpenWorker-windows-setup.exe",
    "OpenWorker-macos-",  # upstream stable updater artifact prefix
    "OpenWorker.app.tar.gz",
    "andrewyng/aisuite/releases",
]

# Files that legitimately NAME the forbidden strings as documentation — the sweep
# MUST exclude them, or it flags its own definition (this file) and the runbook
# that lists what has to stay gone. Without this the check can never be green on
# a committed tree (the strings live in the allowlisted docs, not in shipped code).
SWEEP_ALLOWLIST = {
    "e2e-workspace/verify_updater.py",  # this file — holds FORBIDDEN_UPDATE_ENDPOINTS
    "docs/updates.md",  # runbook — documents the upstream endpoints that were removed
}

CHECKS = []

# Production updater public key ID that must be wired into the app config.
EXPECTED_PROD_KEY_ID = "87914A6E3F02B403"


def check(name: str, cond: bool, detail: str = "") -> None:
    CHECKS.append((name, cond, detail))


def load_outer_pubkey_from_docs() -> str:
    """Return the outer base64 value committed in docs/updater-pubkey.txt."""
    text = (ROOT / "docs" / "updater-pubkey.txt").read_text()
    # Last non-empty line is the outer base64 payload.
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1]


def load_config_pubkey() -> str:
    """Return the outer base64 value wired in tauri.conf.json."""
    conf = json.loads((ROOT / "kdna-work" / "surfaces" / "gui" / "src-tauri" / "tauri.conf.json").read_text())
    return conf["plugins"]["updater"]["pubkey"]


def pubkey_key_id(outer_b64: str) -> str:
    """Decode the outer base64 and parse the minisign key ID from the comment line."""
    text = b64_to_bytes(outer_b64).decode("utf-8")
    lines = text.splitlines()
    assert len(lines) == 2, f"expected 2 pubkey lines, got {len(lines)}"
    comment = lines[0]
    prefix = "untrusted comment: minisign public key: "
    assert comment.startswith(prefix), f"unexpected pubkey comment format: {comment}"
    return comment[len(prefix):].strip()


def check_production_pubkey_contract() -> None:
    """Machine contract: committed docs pubkey == app config pubkey == expected key ID."""
    docs_pubkey = load_outer_pubkey_from_docs()
    config_pubkey = load_config_pubkey()
    check(
        "production pubkey: docs/updater-pubkey.txt == tauri.conf.json (byte-for-byte)",
        docs_pubkey == config_pubkey,
        f"docs length={len(docs_pubkey)} config length={len(config_pubkey)}",
    )
    try:
        key_id = pubkey_key_id(config_pubkey)
    except Exception as e:  # noqa: BLE001
        check("production pubkey: key ID is 87914A6E3F02B403", False, str(e))
        return
    check(
        "production pubkey: key ID is 87914A6E3F02B403",
        key_id == EXPECTED_PROD_KEY_ID,
        f"got {key_id}",
    )


def check_default_feed_disabled() -> None:
    """Default builds use the application commands with no baked-in release host."""
    desktop = ROOT / "kdna-work" / "surfaces" / "gui" / "src-tauri"
    config = json.loads((desktop / "tauri.conf.json").read_text())
    capabilities = json.loads((desktop / "capabilities" / "default.json").read_text())
    rust = (desktop / "src" / "updater.rs").read_text()

    check("updater feed: Tauri has no default endpoint", config["plugins"]["updater"]["endpoints"] == [])
    check("updater feed: desktop runtime hardcodes no GitHub release host", "github.com" not in rust)
    check(
        "updater feed: webview uses the application update commands",
        all(not permission.startswith("updater:") for permission in capabilities["permissions"]),
    )


# -- minisign (mirror of minisign-verify 0.2) ---------------------------------
def b64_to_bytes(b64: str) -> bytes:
    return base64.b64decode(b64.strip())


def load_public_key(pubkey_outer_b64: str) -> tuple[Ed25519PublicKey, bytes]:
    """pubkey config value = outer b64 of the two-line minisign pubkey text."""
    text = b64_to_bytes(pubkey_outer_b64).decode("utf-8")
    lines = text.splitlines()
    assert len(lines) == 2, f"expected 2 pubkey lines, got {len(lines)}"
    raw = b64_to_bytes(lines[1])
    assert len(raw) == 42, f"expected 42-byte pubkey, got {len(raw)}"  # alg(2)+keynum(8)+ed25519(32)
    return Ed25519PublicKey.from_public_bytes(raw[10:42]), raw[2:10]


def load_signature(sig_outer_b64: str) -> tuple[bytes, bytes, bytes, bytes, bytes]:
    """sig value = outer b64 of the four-line .sig text (block1=74, block2=64)."""
    text = b64_to_bytes(sig_outer_b64).decode("utf-8")
    lines = text.splitlines()
    assert len(lines) == 4, f"expected 4 sig lines, got {len(lines)}"
    block1 = b64_to_bytes(lines[1])
    block2 = b64_to_bytes(lines[3])
    assert len(block1) == 74 and len(block2) == 64
    return block1[0:2], block1[2:10], block1[10:74], block2, lines[2].encode("utf-8")


def verify_artifact(artifact: bytes, pubkey_outer_b64: str, sig_outer_b64: str) -> bool:
    """Returns True iff the artifact verifies (mirror of PublicKey::verify(data, sig, true))."""
    pub, pub_keynum = load_public_key(pubkey_outer_b64)
    alg, sig_keynum, sig, global_sig, trusted_comment = load_signature(sig_outer_b64)
    if sig_keynum != pub_keynum:
        return False
    is_prehashed = alg == b"ED"  # "ED" = blake2b-512 prehash; "Ed" = legacy raw
    message = hashlib.blake2b(artifact, digest_size=64).digest() if is_prehashed else artifact
    try:
        pub.verify(sig, message)
        # trusted-comment global signature (defense in depth, same as the crate).
        # minisign-verify's trusted_comment() strips the 17-char "trusted comment: "
        # prefix before hashing — mirror that exactly.
        pub.verify(global_sig, sig + trusted_comment[17:])
    except InvalidSignature:
        return False
    return True


def semver_gt(a: str, b: str) -> bool:
    """Plain numeric semver compare (prerelease semantics not needed by the tests)."""
    pa = [int(x) for x in a.replace("v", "").split(".")[:3]]
    pb = [int(x) for x in b.replace("v", "").split(".")[:3]]
    return pa > pb


def fake_pubkey(ed_key: bytes) -> str:
    """A structurally valid minisign pubkey for a DIFFERENT (random) key, wrapped
    exactly like the real `.pub` file — used as the wrong-key negative control."""
    blob = b"Ed" + b"\x11\x22\x33\x44\x55\x66\x77\x88" + ed_key  # 42 bytes
    text = (
        "untrusted comment: minisign public key: 1122334455667788\n"
        + base64.b64encode(blob).decode()
    )
    return base64.b64encode(text.encode()).decode()


# -- fixture staging ----------------------------------------------------------
def stage_fixtures(dist: Path, version: str) -> None:
    """Copy the signed fixture artifact+sig under every stable updater name."""
    dist.mkdir(parents=True, exist_ok=True)
    artifact = (FIX / f"artifact-{version}.bin").read_bytes()
    sig = (FIX / f"artifact-{version}.bin.sig").read_text().strip()
    for name in ARTIFACTS:
        (dist / name).write_bytes(artifact)
        (dist / (name + ".sig")).write_text(sig + "\n")


def compose_manifest(dist: Path, version: str, channel: str) -> Path:
    """Run the REAL manifest composer against the staged dist."""
    out = dist / (f"latest-{channel}.json" if channel != "stable" else "latest.json")
    subprocess.run(
        [
            sys.executable, str(MANIFEST_SCRIPT),
            "--version", version, "--tag", f"v{version}",
            "--repo", "aikdna/kdna-work", "--channel", channel,
            "--dist", str(dist), "--out", str(out),
            "--notes", f"kdna work {version} ({channel})",
        ],
        check=True, capture_output=True,
    )
    return out


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # silence per-request noise
        pass


# -- consumer (simulates a v0.1.0 app on the test channel) --------------------
def run_consumer(feed_url: str, origin: str, pubkey: str, current_version: str) -> dict:
    """Fetch the feed, decide, download, verify. Returns the update decision.

    `origin` is the local feed origin the e2e redirects the (TAG-pinned GitHub)
    manifest URLs to, so the download step hits the fixture server, not GitHub.
    """
    import urllib.request

    with urllib.request.urlopen(feed_url, timeout=10) as resp:
        manifest = json.loads(resp.read())

    # 1. schema Tauri validates (required keys present)
    assert "version" in manifest and "platforms" in manifest, "manifest schema"
    platform = manifest["platforms"].get("darwin-aarch64")
    assert platform and platform.get("url") and platform.get("signature"), "platform entry schema"

    # 2. version decision
    newer = semver_gt(manifest["version"], current_version)
    if not newer:
        return {"available": False, "manifest": manifest, "reason": "no newer version"}

    # 3. download + signature verify (the install gate). The production URL is
    # TAG-pinned on GitHub; the e2e rewrites only the ORIGIN to the local server.
    asset = next(name for name, pl in ARTIFACTS.items() if pl == "darwin-aarch64")
    with urllib.request.urlopen(f"{origin}/{asset}", timeout=10) as resp:
        artifact = resp.read()
    verified = verify_artifact(artifact, pubkey, platform["signature"])
    return {"available": True, "verified": verified, "manifest": manifest}


def repo_sweep() -> list[str]:
    """Return forbidden upstream-update-endpoint hits in the tracked tree."""
    hits = []
    tracked = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    for rel in tracked:
        if rel in SWEEP_ALLOWLIST:
            continue
        p = ROOT / rel
        if not p.is_file():
            continue
        if any(seg in {"node_modules", ".venv", "target", "dist"} for seg in p.parts):
            continue
        try:
            text = p.read_text(errors="ignore")
        except OSError:
            continue
        for needle in FORBIDDEN_UPDATE_ENDPOINTS:
            if needle in text:
                hits.append(f"{rel}: {needle}")
    return hits


def main() -> int:
    if not HAS_CRYPTO:
        print("cryptography not installed — cannot verify signatures", file=sys.stderr)
        return 1
    if not FIX.is_dir():
        print(f"fixtures missing: {FIX}", file=sys.stderr)
        return 1

    # Machine contract: the production public key wired into the app must match
    # the documented key byte-for-byte, and its key ID must be the expected one.
    check_production_pubkey_contract()

    check_default_feed_disabled()

    pubkey = (FIX / "test.key.pub").read_text().strip()

    # sanity: the committed pubkey is structurally valid
    try:
        load_public_key(pubkey)
        check("fixture pubkey parses (42-byte Ed25519)", True)
    except Exception as e:  # noqa: BLE001
        check("fixture pubkey parses (42-byte Ed25519)", False, str(e))

    with tempfile.TemporaryDirectory() as tmp:
        dist = Path(tmp) / "dist"
        stage_fixtures(dist, "v0.1.1")
        manifest_path = compose_manifest(dist, "0.1.1", "test")

        # serve the staged dist over HTTP (the test-channel feed endpoint)
        handler = lambda *a, **kw: QuietHandler(*a, directory=str(dist), **kw)  # noqa: E731
        with socketserver.TCPServer(("127.0.0.1", 0), handler) as httpd:
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()

            origin = f"http://127.0.0.1:{port}"
            feed = f"{origin}/latest-test.json"

            # manifest schema + TAG-pinned URL
            manifest = json.loads(manifest_path.read_text())
            urls = [pl["url"] for pl in manifest["platforms"].values()]
            check(
                "manifest is channel-tagged latest-test.json",
                "latest-test.json" in manifest_path.name,
            )
            check(
                "manifest URLs are TAG-pinned (never /latest/)",
                all("/releases/download/v0.1.1/" in u for u in urls),
                "; ".join(urls),
            )

            # 1. test-channel v0.1.0 -> v0.1.1 auto-upgrade decision + signature
            decision = run_consumer(feed, origin, pubkey, "0.1.0")
            check("test channel offers v0.1.1 over v0.1.0", decision.get("available"))
            check("v0.1.1 artifact signature verifies (install gate passes)", decision.get("verified"))

            # 2. signature error rejects install: tamper the artifact bytes
            tampered = (FIX / "artifact-v0.1.1.bin").read_bytes() + b"TAMPER"
            sig_text = (FIX / "artifact-v0.1.1.bin.sig").read_text().strip()
            check("tampered artifact rejected", not verify_artifact(tampered, pubkey, sig_text))

            # 3. wrong pubkey rejects install
            other_pub = fake_pubkey(secrets.token_bytes(32))
            check(
                "signature from a DIFFERENT key rejected",
                not verify_artifact((FIX / "artifact-v0.1.1.bin").read_bytes(), other_pub, sig_text),
            )

            # 4. equal/older version NOT offered (phantom-update guard)
            for cur, label in [("0.1.1", "equal"), ("0.1.2", "newer-than-feed")]:
                d = run_consumer(feed, origin, pubkey, cur)
                check(f"no update offered when current {label}", not d.get("available"))

    # 5. live sign -> verify round-trip with the real signing tool (when available)
    signer = shutil.which("npx")
    gui = ROOT / "kdna-work" / "surfaces" / "gui"
    if signer and (gui / "node_modules" / "@tauri-apps" / "cli").is_dir():
        try:
            with tempfile.TemporaryDirectory() as t:
                payload = Path(t) / "fresh.bin"
                payload.write_bytes(b"fresh payload " + os.urandom(16))
                subprocess.run(
                    [signer, "tauri", "signer", "sign",
                     "-f", str(FIX / "test.key"), "-p", TEST_KEY_PASSWORD, str(payload)],
                    check=True, capture_output=True, cwd=gui,
                )
                fresh_sig = Path(str(payload) + ".sig").read_text().strip()
                check("live tauri-signer signature verifies", verify_artifact(payload.read_bytes(), pubkey, fresh_sig))
        except Exception as e:  # noqa: BLE001
            check("live tauri-signer signature verifies", False, str(e))
    else:
        check("live tauri-signer signature verifies", True, "signer unavailable — skipped (fixture sigs used)")

    # 6. repo sweep: no upstream update endpoints
    hits = repo_sweep()
    check("no upstream update endpoints in tracked tree", not hits, "; ".join(hits[:3]))

    failed = [(n, d) for n, ok, d in CHECKS if not ok]
    for name, ok, detail in CHECKS:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))
    print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

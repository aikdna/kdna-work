#!/usr/bin/env python3
"""Open-source repository hygiene gate for kdna-work.

Scans tracked and non-ignored files (including members inside `.zip`, `.tar`,
`.tgz`, and `.tar.gz` archives) for common accidental leaks:

- Non-placeholder local user filesystem paths (`/Users/<user>`, `C:\\Users\\<user>`,
  and hosted CI runner workspace paths).
- PEM private key headers.
- Common live secret token prefixes (`ghp`, `gho`, `github_pat`, `AIza`, `AKIA`).
- GitHub Actions workflows targeting `runs-on: self-hosted`.
- Local agent/coordination scratch filenames (`AGENTS.md`, `CLAUDE.md`,
  `worklog.md`, `handoff.md`).
"""

from __future__ import annotations

import argparse
import io
import os
import re
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

BANNED_EXACT_FILENAMES = {
    "agents.md",
    "claude.md",
    "worklog.md",
    "handoff.md",
}

SKIP_WALK_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    "target",
    "dist",
    "build",
    "test-results",
    ".worktrees",
}

BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".icns", ".tiff",
    ".pdf", ".woff", ".woff2", ".ttf", ".otf", ".mp4", ".mov", ".wav",
    ".mp3", ".sqlite", ".db", ".pyc", ".so", ".dylib", ".dll", ".exe",
    ".docx", ".xlsx", ".pptx",
}

# Synthetic/placeholder usernames explicitly permitted in sample/test paths.
SAFE_USERS = (
    "example", "alice", "bob", "me", "someone", "test", "mock",
    "x", "you", "runner", "user", "<user>", "username",
)
_SAFE_USER_RE = "|".join(re.escape(u) for u in SAFE_USERS)

# Build patterns piecewise so this script stays clean when scanning itself.
# Case-sensitive `/Users/` avoids false-positiving on lowercase REST API routes (`/users/...`).
LOCAL_USER_PATH_RE = re.compile(
    r"(?:"
    + "/" + "Users/(?!(?:" + _SAFE_USER_RE + r")(?:[/\"'\s,`)]|$))[A-Za-z0-9_][A-Za-z0-9._-]*"
    + r"|"
    + r"[A-Za-z]:\\Users\\(?!(?:" + _SAFE_USER_RE + r")(?:[\\\"'\s,`)]|$))[A-Za-z0-9_][A-Za-z0-9._-]*"
    + r"|"
    + "/home/" + "runner/work/"
    + r")"
)

HAS_USERS_RE = re.compile(r"Users[/\\]|/home/" + r"runner/")

PRIVATE_KEY_RE = re.compile(
    "-----BEGIN " + r"(?:RSA |EC |ED25519 |OPENSSH |PGP )?" + "PRIVATE KEY-----"
)

LIVE_SECRET_RE = re.compile(
    r"(?:"
    + "(?:ghp" + "_|gho" + "_|github_pat" + "_)[A-Za-z0-9_]{20,}"
    + r"|"
    + "AI" + "za[0-9A-Za-z_-]{35}"
    + r"|"
    + "AK" + "IA[0-9A-Z]{16}"
    + r")"
)

# Unit tests that explicitly verify secret-masking regexes with synthetic dummy keys.
SECRET_MASK_TEST_ALLOWLIST = {
    "kdna-work/tests/test_growth_gating.py",
    "kdna-work/tests/test_sleep_consolidation.py",
}

SELF_HOSTED_WORKFLOW_RE = re.compile(r"^\s*runs-on\s*:.*self-hosted", re.IGNORECASE | re.MULTILINE)

DATA_URI_MEDIA_BYTES_RE = re.compile(
    rb"data:(?:image|font|audio|video)/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=]{64,}"
)


def check_filename(rel_path: str) -> list[str]:
    findings: list[str] = []
    name_low = Path(rel_path.rsplit("!/", 1)[-1]).name.lower()
    if name_low in BANNED_EXACT_FILENAMES:
        findings.append(f"{rel_path}:0: [banned_filename] forbidden local coordination draft filename")
    return findings


def scan_text(rel_path: str, text: str) -> list[str]:
    is_workflow = (
        rel_path.startswith(".github/workflows/") or "!/.github/workflows/" in rel_path
    ) and rel_path.endswith((".yml", ".yaml"))
    allow_dummy_secret = rel_path in SECRET_MASK_TEST_ALLOWLIST

    has_local_path = bool(HAS_USERS_RE.search(text)) and bool(LOCAL_USER_PATH_RE.search(text))
    has_priv_key = (not allow_dummy_secret) and ("PRIVATE" + " KEY-----" in text) and bool(PRIVATE_KEY_RE.search(text))
    has_secret = (
        (not allow_dummy_secret)
        and any(p in text for p in ("ghp" + "_", "gho" + "_", "github_pat" + "_", "AI" + "za", "AK" + "IA"))
        and bool(LIVE_SECRET_RE.search(text))
    )
    has_self_hosted = is_workflow and bool(SELF_HOSTED_WORKFLOW_RE.search(text))

    if not (has_local_path or has_priv_key or has_secret or has_self_hosted):
        return []

    findings: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if has_local_path:
            m = LOCAL_USER_PATH_RE.search(line)
            if m:
                findings.append(f"{rel_path}:{lineno}: [local_user_path] matched `{m.group(0)}`")

        if has_priv_key and PRIVATE_KEY_RE.search(line):
            findings.append(f"{rel_path}:{lineno}: [private_key] private key header detected")

        if has_secret and LIVE_SECRET_RE.search(line):
            findings.append(f"{rel_path}:{lineno}: [secret_token] secret-shaped token detected")

        if has_self_hosted and SELF_HOSTED_WORKFLOW_RE.search(line):
            findings.append(f"{rel_path}:{lineno}: [self_hosted_runner] workflow targets self-hosted runner")

    return findings


def scan_blob(rel_path: str, raw: bytes) -> list[str]:
    findings = check_filename(rel_path)
    low = rel_path.lower()

    # Recursively inspect archive contents (.zip, .tar, .tgz, .tar.gz)
    if low.endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    member_path = f"{rel_path}!/{info.filename}"
                    findings.extend(scan_blob(member_path, zf.read(info.filename)))
        except zipfile.BadZipFile:
            findings.append(f"{rel_path}:0: [corrupt_archive] unreadable zip archive")
        return findings

    if low.endswith((".tar", ".tgz", ".tar.gz")):
        try:
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tf:
                for member in tf.getmembers():
                    if not member.isfile():
                        continue
                    extracted = tf.extractfile(member)
                    if extracted is None:
                        continue
                    member_path = f"{rel_path}!/{member.name}"
                    findings.extend(scan_blob(member_path, extracted.read()))
        except tarfile.TarError:
            findings.append(f"{rel_path}:0: [corrupt_archive] unreadable tar archive")
        return findings

    if Path(low).suffix in BINARY_EXTENSIONS:
        return findings

    if b"\x00" in raw[:8192]:
        return findings

    scan_raw = DATA_URI_MEDIA_BYTES_RE.sub(b"data:media;base64,...", raw) if b";base64," in raw else raw
    text = scan_raw.decode("utf-8", errors="replace")
    findings.extend(scan_text(rel_path, text))
    return findings


def run_self_test() -> int:
    cases = [
        (
            "non-placeholder local user paths",
            "docs/sample.md",
            "\n".join([
                "mac=" + "/" + "Users" + "/devbox/project",
                "win=" + "C:\\" + "Users" + "\\devbox\\project",
                "ci=" + "/home/" + "runner" + "/work/repo",
            ]),
            True,
        ),
        (
            "PEM private key header",
            "config/key.txt",
            "-----BEGIN " + "OPENSSH " + "PRIVATE KEY-----",
            True,
        ),
        (
            "live secret token prefixes",
            "config/env.txt",
            "\n".join([
                "GH=" + "ghp" + "_" + "A" * 36,
                "AWS=" + "AK" + "IA" + "0" * 16,
                "GCP=" + "AI" + "za" + "B" * 35,
            ]),
            True,
        ),
        (
            "self-hosted GitHub Actions workflow",
            ".github/workflows/test.yml",
            "jobs:\n  build:\n    runs-on: [self-hosted, macOS]\n",
            True,
        ),
        (
            "local coordination draft filename",
            "notes/WORKLOG.md",
            "clean body text\n",
            True,
        ),
        (
            "clean open-source baseline with placeholder paths",
            "README.md",
            "Run from " + "/" + "Users" + "/alice/project or /users/profile API.\n",
            False,
        ),
    ]
    failed = 0
    for name, path_label, sample, expect_fail in cases:
        hits = check_filename(path_label) + scan_text(path_label, sample)
        got_fail = len(hits) > 0
        if got_fail != expect_fail:
            print(f"SELF-TEST FAIL: {name}: expected fail={expect_fail}, got fail={got_fail} ({hits})", file=sys.stderr)
            failed += 1
        else:
            print(f"SELF-TEST PASS: {name} ({'caught ' + str(len(hits)) + ' hits' if expect_fail else 'clean'})")
    return 1 if failed else 0


def collect_files(root: Path) -> list[Path]:
    git_dir = root / ".git"
    if git_dir.exists():
        try:
            out = subprocess.check_output(
                ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
                cwd=root,
            )
            paths: list[Path] = []
            for entry in out.split(b"\x00"):
                if not entry:
                    continue
                p = root / entry.decode("utf-8", errors="surrogateescape")
                if p.is_file() and not p.is_symlink():
                    paths.append(p)
            return sorted(paths)
        except subprocess.CalledProcessError:
            pass

    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_WALK_DIRS)
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            if p.is_file() and not p.is_symlink():
                files.append(p)
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check open-source repository hygiene gates.")
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root to scan")
    parser.add_argument("--max-findings", type=int, default=0, help="Truncate output after N findings (0 = all)")
    parser.add_argument("--self-test", action="store_true", help="Run negative fault-injection self-test and exit")
    args = parser.parse_args(argv)

    if args.self_test:
        return run_self_test()

    t0 = time.monotonic()
    root = args.root.resolve()
    files = collect_files(root)
    findings: list[str] = []

    for p in files:
        rel = p.relative_to(root).as_posix()
        findings.extend(scan_blob(rel, p.read_bytes()))

    elapsed = time.monotonic() - t0
    if findings:
        shown = findings[: args.max_findings] if args.max_findings > 0 else findings
        for line in shown:
            print(line)
        if args.max_findings > 0 and len(findings) > args.max_findings:
            print(f"... ({len(findings) - args.max_findings} more findings suppressed)")
        print(
            f"\nPUBLIC SURFACE GATE: FAIL ({len(findings)} findings across {len(files)} files in {elapsed:.2f}s)",
            file=sys.stderr,
        )
        return 1

    print(f"PUBLIC SURFACE GATE: PASS (0 findings across {len(files)} files in {elapsed:.2f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

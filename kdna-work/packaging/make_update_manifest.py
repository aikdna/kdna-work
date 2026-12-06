#!/usr/bin/env python3
"""Compose the kdna work updater manifest (latest.json) from staged release artifacts.

Run by the release CI job after all platform builds are staged in one directory
(the stable names below — same names release.yml uploads):

    python3 make_update_manifest.py --version 0.1.2 --tag v0.1.2 \
        --repo aikdna/kdna-work --dist dist/ --out dist/latest.json

Stable updater-artifact names (kdna work brand — the names WE publish, kept
independent of whatever Tauri names the bundles internally):

    kdna-work-macos-aarch64.app.tar.gz(.sig)   -> platforms["darwin-aarch64"]
    kdna-work-macos-x86_64.app.tar.gz(.sig)    -> platforms["darwin-x86_64"]
    kdna-work-windows-x86_64-setup.exe(.sig)   -> platforms["windows-x86_64"]
    kdna-work-linux-x86_64.AppImage(.sig)      -> platforms["linux-x86_64"]

URLs point at the TAG-pinned GitHub download path (releases/download/<tag>/<asset>),
never at `latest/` — a manifest must reference exactly the artifacts it shipped
with, or a half-published release would mix versions. Platforms whose artifact
or .sig is missing are SKIPPED with a warning (e.g. a mac-only hotfix release),
so shipped apps on other platforms simply see no update rather than a broken one.

Channels: `--channel` (default `stable`) chooses the manifest FILE name —
`latest.json` for stable, `latest-<channel>.json` otherwise. Installed apps poll
only their own channel's file, so a test-channel build never sees stable updates
(the channel is baked into each build; see src-tauri/src/updater.rs).

The desktop app finds this file through the public GitHub Releases endpoint:
https://github.com/aikdna/kdna-work/releases/latest/download/latest[-<channel>].json
"""

from __future__ import annotations

import argparse
import datetime
import json
import pathlib
import sys

# stable asset name -> Tauri platform key
ARTIFACTS = {
    "kdna-work-macos-aarch64.app.tar.gz": "darwin-aarch64",
    "kdna-work-macos-x86_64.app.tar.gz": "darwin-x86_64",
    "kdna-work-windows-x86_64-setup.exe": "windows-x86_64",
    "kdna-work-linux-x86_64.AppImage": "linux-x86_64",
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--version", required=True, help="bare version, e.g. 0.1.1")
    ap.add_argument(
        "--tag", required=True, help="git tag the assets live under, e.g. v0.1.1"
    )
    ap.add_argument(
        "--repo", default="aikdna/kdna-work", help="owner/name (default: aikdna/kdna-work)"
    )
    ap.add_argument(
        "--asset-base-url",
        default="",
        help=(
            "Optional HTTPS base URL directory for version-pinned assets "
            "(e.g. https://dl.aikdna.com/work/0.1.7). Defaults to "
            "https://github.com/<repo>/releases/download/<tag>."
        ),
    )
    ap.add_argument(
        "--dist", required=True, type=pathlib.Path, help="staged artifacts dir"
    )
    ap.add_argument(
        "--channel",
        default="stable",
        help="update channel; default 'stable' → latest.json, else latest-<channel>.json",
    )
    ap.add_argument("--out", type=pathlib.Path, help="output path (default derived from channel)")
    ap.add_argument(
        "--notes", default="", help="release notes line shown in the update prompt"
    )
    args = ap.parse_args()

    base_url = (args.asset_base_url or "").strip().rstrip("/")
    if base_url:
        if not base_url.startswith("https://") or "?" in base_url or "#" in base_url or ".." in base_url:
            print(
                f"error: --asset-base-url must be a clean https:// directory URL: {base_url!r}",
                file=sys.stderr,
            )
            return 1
    else:
        base_url = f"https://github.com/{args.repo}/releases/download/{args.tag}"

    platforms: dict[str, dict[str, str]] = {}
    for asset, platform in ARTIFACTS.items():
        artifact = args.dist / asset
        sig = args.dist / (asset + ".sig")
        if not artifact.exists():
            print(
                f"warning: {asset} not in {args.dist} — skipping {platform}",
                file=sys.stderr,
            )
            continue
        if not sig.exists():
            print(
                f"warning: {asset} has no .sig — skipping {platform} (unsigned updates never install)",
                file=sys.stderr,
            )
            continue
        platforms[platform] = {
            "signature": sig.read_text().strip(),
            "url": f"{base_url}/{asset}",
        }

    if not platforms:
        print(
            "error: no signed updater artifacts found — refusing to write an empty manifest",
            file=sys.stderr,
        )
        return 1

    manifest = {
        "version": args.version,
        "notes": args.notes,
        "pub_date": datetime.datetime.now(datetime.timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        "platforms": platforms,
    }

    out = args.out or (
        args.dist / ("latest.json" if args.channel in ("", "stable") else f"latest-{args.channel}.json")
    )
    out.write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"wrote {out} [{args.channel}] ({', '.join(sorted(platforms))})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

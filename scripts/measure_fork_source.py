#!/usr/bin/env python3
"""Reproduce the published Work source comparison from two public Git snapshots."""

import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


UPSTREAM = "01b6f83b3927e02912dda84bb392942c13ca70d1"
WORK = "998aaa0caefe23a73516eacfb46de84f5e18fd1f"
WORK_TREE = f"{WORK}:kdna-work"
PUBLIC_SNAPSHOTS = (
    ("https://github.com/andrewyng/openworker.git", UPSTREAM),
    ("https://github.com/aikdna/kdna-work.git", WORK),
)
FRONTEND_EXTENSIONS = ("ts", "tsx", "mts", "js", "jsx", "mjs", "css", "scss")
EXCLUDED_DIRECTORIES = (
    "__tests__", "__mocks__", "fixtures", "testing", "test", "tests", "generated", "vendor",
)
SOURCE_PATHS = (
    ":(glob)coworker/**/*.py",
    *(f":(glob)surfaces/gui/src/**/*.{extension}" for extension in FRONTEND_EXTENSIONS),
    ":(glob)surfaces/gui/src-tauri/src/**/*.rs",
    ":(glob)stt/src/**/*.rs",
    *(f":(exclude,glob)**/{directory}/**" for directory in EXCLUDED_DIRECTORIES),
    ":(exclude,glob)surfaces/gui/src/kdna-reader-core/**",
    ":(exclude,glob,icase)**/*.test.*",
    ":(exclude,glob,icase)**/*.spec.*",
    ":(exclude,glob)**/*.d.ts",
    ":(exclude,glob)**/*.d.mts",
)


def count_lines(git, object_ids: list[bytes]) -> int:
    payload = git("cat-file", "--batch", data=b"\n".join(object_ids) + b"\n")
    offset = total = 0
    for expected in object_ids:
        end_header = payload.index(b"\n", offset)
        oid, kind, size = payload[offset:end_header].split()
        end_blob = end_header + 1 + int(size)
        blob = payload[end_header + 1:end_blob]
        if oid != expected or kind != b"blob" or b"\0" in blob:
            raise ValueError("The source selection must contain only text blobs in index order")
        total += blob.count(b"\n") + int(bool(blob) and not blob.endswith(b"\n"))
        if payload[end_blob:end_blob + 1] != b"\n":
            raise ValueError("Unexpected Git batch response")
        offset = end_blob + 1
    if offset != len(payload):
        raise ValueError("Unexpected extra Git objects")
    return total


def measure() -> dict[str, int | float]:
    with TemporaryDirectory(prefix="kdna-work-source-audit-") as directory:
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_INDEX_FILE"] = str(Path(directory) / "audit.index")

        def git(*args: str, data: bytes | None = None) -> bytes:
            return subprocess.check_output(("git", "-C", directory, *args), env=env, input=data)

        git("init", "--bare", "-q")
        for url, sha in PUBLIC_SNAPSHOTS:
            git("-c", "credential.helper=", "-c", "http.extraHeader=", "fetch",
                "--quiet", "--no-tags", "--depth=1", url, sha)

        git("read-tree", WORK_TREE)
        entries = git("ls-files", "--stage", "-z", "--", *SOURCE_PATHS).split(b"\0")
        object_ids = []
        for entry in filter(None, entries):
            mode, oid, stage = entry.split(b"\t", 1)[0].split()
            if mode not in (b"100644", b"100755") or stage != b"0":
                raise ValueError("The source selection must contain only regular files")
            object_ids.append(oid)
        total = count_lines(git, object_ids)

        diff = git("diff", "--ignore-all-space", "--find-renames=50%", "--no-ext-diff",
                   "--no-textconv", "--numstat", "-z", UPSTREAM, WORK_TREE, "--", *SOURCE_PATHS)
        added = removed = 0
        rows = iter(diff.rstrip(b"\0").split(b"\0"))
        for row in rows:
            plus, minus, path = row.split(b"\t", 2)
            if not path:
                next(rows)
                next(rows)
            added += int(plus)
            removed += int(minus)

    retained = total - added
    return {
        "work_core_source_files": len(object_ids),
        "work_core_source_lines": total,
        "added_or_reworked_lines": added,
        "retained_lines": retained,
        "removed_upstream_lines": removed,
        "net_added_lines": added - removed,
        "added_or_reworked_percent": round(100 * added / total, 1),
        "retained_percent": round(100 * retained / total, 1),
    }


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))

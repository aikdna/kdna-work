"""Session environment context — injected into the system prompt at engine build.

Saves the agent 3-4 discovery tool calls every session (pwd, uname, git status, git log)
by telling it up front where it is and what state the workspace is in. The git snapshot is
point-in-time; the prompt labels it as such so the agent re-checks before relying on it.

阶段 15-A: this block sits in the **stable prefix** (the system message), so it may only
carry values that are frozen for the life of the engine. The wall clock is therefore NOT
here — it is not frozen (a session outlives midnight, and a rebuilt engine re-derives this
block), and a value that changes on its own invalidates the provider's prefix cache for the
whole conversation. The block points at the `current_time` tool instead, and the model calls
it when the task actually depends on "now".
"""

from __future__ import annotations

import platform as _platform
import subprocess
import sys
from pathlib import Path
from typing import Optional


def _git(workspace: Path, *args: str) -> Optional[str]:
    try:
        out = subprocess.run(
            ["git", "-C", str(workspace), *args],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip()


def _git_snapshot(workspace: Path) -> list[str]:
    if _git(workspace, "rev-parse", "--is-inside-work-tree") != "true":
        return ["Git: not a git repository"]

    lines = []
    branch = _git(workspace, "rev-parse", "--abbrev-ref", "HEAD") or "(unknown)"
    lines.append(f"Git branch: {branch}")

    status = _git(workspace, "status", "--porcelain")
    if status is not None:
        changed = status.splitlines()
        if not changed:
            lines.append("Git status: clean")
        else:
            shown = "\n".join(changed[:20])
            more = f"\n… and {len(changed) - 20} more" if len(changed) > 20 else ""
            lines.append(f"Git status ({len(changed)} changed):\n{shown}{more}")

    log = _git(workspace, "log", "-n5", "--pretty=format:%h %s")
    if log:
        lines.append(f"Recent commits:\n{log}")
    return lines


def git_snapshot(workspace: str | Path) -> dict:
    """Structured, read-only git state for one workspace.

    阶段 17m: the right rail's HUD states 环境 (workspace / branch / changes) as ONE line per
    fact, which means it needs **numbers**, not the prose `_git_snapshot` writes into the
    prompt. This is the same commands against the same workspace, so the prompt block and the
    surface can never disagree about the branch — the two just render it differently.

    Deliberately honest about its limits: `insertions` / `deletions` come from
    `git diff --numstat HEAD`, which counts **tracked** changes only (an untracked file
    contributes no line counts, and is reported separately as `untracked`). `ahead` / `behind`
    stay None when the branch has no upstream — an absent comparison is not "0/0 in sync".
    """
    ws = Path(workspace).expanduser()
    out: dict = {
        "path": str(ws),
        "is_repo": False,
        "branch": None,
        "detached": False,
        "changed": 0,
        "insertions": 0,
        "deletions": 0,
        "untracked": 0,
        "upstream": None,
        "ahead": None,
        "behind": None,
    }
    if _git(ws, "rev-parse", "--is-inside-work-tree") != "true":
        return out
    out["is_repo"] = True

    branch = _git(ws, "rev-parse", "--abbrev-ref", "HEAD")
    # A detached HEAD answers "HEAD" — say so instead of reporting a branch named HEAD.
    out["detached"] = branch == "HEAD"
    out["branch"] = None if out["detached"] else (branch or None)

    status = _git(ws, "status", "--porcelain")
    if status is not None:
        entries = [line for line in status.splitlines() if line.strip()]
        out["changed"] = len(entries)
        out["untracked"] = sum(1 for line in entries if line.startswith("??"))

    numstat = _git(ws, "diff", "--numstat", "HEAD")
    if numstat:
        for line in numstat.splitlines():
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            # "-" marks a binary file: counted as a changed file, but it has no line counts.
            if parts[0].isdigit():
                out["insertions"] += int(parts[0])
            if parts[1].isdigit():
                out["deletions"] += int(parts[1])

    upstream = _git(ws, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}")
    if upstream:
        out["upstream"] = upstream
        counts = _git(ws, "rev-list", "--left-right", "--count", "@{upstream}...HEAD")
        if counts:
            parts = counts.split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                out["behind"], out["ahead"] = int(parts[0]), int(parts[1])
    return out


def environment_context(workspace: str | Path) -> str:
    """A system-prompt block describing the session's environment and git state."""
    ws = Path(workspace).expanduser().resolve()
    mac = _platform.mac_ver()[0]
    os_name = f"macOS {mac}" if mac else f"{_platform.system()} {_platform.release()}"
    lines = [
        f"Workspace: {ws}",
        f"Platform: {sys.platform} ({os_name})",
        "Date & time: not embedded here — call the current_time tool when you need it "
        "(a clock value in the prompt would go stale and would invalidate the prompt cache).",
        *_git_snapshot(ws),
    ]
    body = "\n".join(lines)
    return (
        "Environment (snapshot from session start — verify before relying on git "
        f"state):\n<environment>\n{body}\n</environment>\n"
        "Folder scope: work inside the workspace and any folders the user has granted. Do not "
        "read or list other locations (home directory sweeps, ~/Desktop, ~/Downloads, photo "
        "libraries, etc.) — not even via shell commands like find/ls/grep. On macOS every such "
        "touch fires an OS permission prompt the user can't connect to any action they took. "
        "If a task needs files elsewhere, ask first with request_directory."
    )

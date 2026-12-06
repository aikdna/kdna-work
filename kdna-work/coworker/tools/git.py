"""Read-only Git inspection for Code history and bound Work projects.

aisuite's git toolkit gives `git_status`/`git_diff`; this adds history so the agent can see how
a file came to be the way it is before changing it. Read-only; no commit/push here (the prompt
forbids those without explicit ask, and they'd go through run_shell anyway).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, Optional

from coworker.tools import schema as ai

from ..workspace_snapshot import build_safe_git_env, safe_git
from .files import _root_pairs

_SEP = "\x1f"
_WORK_GIT_TIMEOUT = 5
_WORK_GIT_OUTPUT_CHARS = 20_000

_SCHEMA = {
    "type": "function",
    "function": {
        "name": "git_log",
        "description": (
            "Recent git commit history (hash, author, date, subject). Optionally scope to a path. "
            "Use it to understand how code evolved before editing. Read-only."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Optional file/dir to scope history to.",
                },
                "max_count": {
                    "type": "integer",
                    "description": "How many commits (default 20, max 200).",
                },
            },
        },
    },
}


def git_tools(workspace: str) -> list:
    root = str(Path(workspace).resolve())

    def git_log(path: Optional[str] = None, max_count: int = 20) -> dict[str, Any]:
        n = max_count if isinstance(max_count, int) and max_count > 0 else 20
        n = min(n, 200)
        cmd = [
            "git",
            "-C",
            root,
            "log",
            f"-n{n}",
            f"--pretty=format:%h{_SEP}%an{_SEP}%ad{_SEP}%s",
            "--date=short",
        ]
        if path:
            cmd += ["--", path]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        except Exception as exc:
            return {"error": f"git log failed: {exc}"}
        if out.returncode != 0:
            return {"error": (out.stderr or "git log failed").strip()[:300]}
        commits = []
        for line in out.stdout.splitlines():
            parts = line.split(_SEP)
            if len(parts) == 4:
                commits.append(
                    {
                        "hash": parts[0],
                        "author": parts[1],
                        "date": parts[2],
                        "subject": parts[3],
                    }
                )
        return {"count": len(commits), "commits": commits}

    git_log.__name__ = "git_log"
    git_log.__doc__ = _SCHEMA["function"]["description"]
    git_log.__aisuite_tool_metadata__ = ai.ToolMetadata(
        name="git_log",
        category="git",
        risk_level="low",
        capabilities=["git"],
        requires_approval=False,
    )
    git_log.__coworker_schema__ = _SCHEMA
    return [git_log]


def _local_git_metadata(git_dir: Path) -> bool:
    """Refuse metadata that can redirect Git's reads outside its bound root."""
    redirects = {
        git_dir / "commondir", git_dir / "objects/info/alternates", git_dir / "objects/info/http-alternates",
    }
    config_paths = {git_dir / "config", git_dir / "config.worktree"}
    pending = [git_dir]
    configs = []
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                path = Path(entry.path)
                if entry.is_symlink() or path in redirects:
                    return False
                if entry.is_dir(follow_symlinks=False):
                    pending.append(path)
                elif not entry.is_file(follow_symlinks=False):
                    return False
                elif path in config_paths:
                    configs.append(path)
    for path in configs:
        result = subprocess.run(
            ["git", "--no-pager", "-C", str(git_dir.parent), "config", "--no-includes",
             "--file", str(path), "--null", "--name-only", "--list"],
            stdin=subprocess.DEVNULL, capture_output=True,
            env=build_safe_git_env(), timeout=_WORK_GIT_TIMEOUT,
        )
        keys = (key.lower() for key in result.stdout.split(b"\0"))
        if result.returncode != 0 or any(
            key.startswith((b"include.", b"includeif."))
            or key == b"extensions.partialclone"
            or (key.startswith(b"remote.") and key.endswith(b".promisor"))
            for key in keys
        ):
            return False
    return True


def work_git_tools(workspace: str, roots: Optional[list] = None) -> list:
    """Inspect staged and working-tree changes in the approved primary Git root."""
    root = Path(workspace).expanduser().resolve()
    git_dir = root / ".git"
    head = git_dir / "HEAD"
    objects = git_dir / "objects"

    def available() -> bool:
        return (
            (roots is None or any(path == root for path, _ in _root_pairs(roots)))
            and not git_dir.is_symlink() and git_dir.is_dir()
            and not head.is_symlink() and head.is_file()
            and not objects.is_symlink() and objects.is_dir()
        )

    if not available():
        return []

    def run(*args: str) -> dict[str, Any]:
        try:
            if not available() or not _local_git_metadata(git_dir):
                return {"error": "The bound Git workspace or its local metadata is unavailable."}
            result = safe_git(
                root, f"--git-dir={git_dir}", f"--work-tree={root}", "--literal-pathspecs",
                *args, timeout=_WORK_GIT_TIMEOUT,
                env={"GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1"},
            )
        except subprocess.TimeoutExpired:
            return {"error": "The Git read timed out."}
        except (OSError, ValueError):
            return {"error": "The Git workspace could not be read."}
        if result.returncode != 0:
            return {"error": "Git could not inspect the bound workspace.", "exit_code": result.returncode}
        stdout = result.stdout.decode("utf-8", errors="replace")
        truncated = len(stdout) > _WORK_GIT_OUTPUT_CHARS
        return {
            "command": "git " + " ".join(args), "exit_code": 0,
            "stdout": stdout[:_WORK_GIT_OUTPUT_CHARS - 3] + "..." if truncated else stdout,
            "stderr": "", "truncated": truncated,
        }

    def git_status() -> dict[str, Any]:
        """List staged, unstaged and untracked paths in the bound Git workspace. Read-only."""
        return run("status", "--short", "--branch", "--ignore-submodules=all")

    def git_diff(path: Optional[str] = None, staged: bool = False) -> dict[str, Any]:
        """Read actual changed lines in the bound Git workspace. Set staged for index changes."""
        args = ["diff", "--no-ext-diff", "--no-textconv", "--no-color", "--ignore-submodules=all"]
        if staged:
            args.append("--staged")
        args.append("--")
        if path:
            try:
                selected = root / Path(path).expanduser()
                relative = selected.relative_to(root)
                if ".." in relative.parts or not selected.resolve().is_relative_to(root):
                    return {"error": "The path is outside the bound Git workspace."}
            except (OSError, RuntimeError, TypeError, ValueError):
                return {"error": "The path is outside the bound Git workspace."}
            args.append(relative.as_posix())
        return run(*args)

    return [
        ai.tool(tool, metadata=ai.ToolMetadata(category="git", risk_level="low", capabilities=[tool.__name__]))
        for tool in (git_status, git_diff)
    ]

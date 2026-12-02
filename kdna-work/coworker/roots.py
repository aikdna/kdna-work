"""Workspace roots — the directories a session is allowed to touch.

A Cowork session is "orphan": it owns a per-conversation **scratch** dir (the primary root,
writable, the default save location) and may gain access to additional folders, each chosen
read-only or read-write. The same `list[RootDir]` object is shared by reference across the
PermissionEngine (scoping), the file toolkit (resolution), and the context injector (so the
agent is told which dirs it has), so Slice C can mutate it in place at runtime and all three
see the change. Index 0 is always the primary.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .context_block import DIRECTORY_LIMIT, cap_entries


@dataclass
class RootDir:
    path: Path
    writable: bool = False
    label: str = ""  # display name; defaults to the dir's basename

    def __post_init__(self) -> None:
        self.path = Path(self.path).expanduser().resolve()
        if not self.label:
            self.label = self.path.name or str(self.path)

    def to_dict(self) -> dict[str, Any]:
        return {"path": str(self.path), "writable": self.writable, "label": self.label}


def normalize_roots(roots: Iterable[Any] | None) -> list[RootDir]:
    """Coerce a mixed list (RootDir | dict{path,writable,label} | str/Path) into RootDirs.
    Bare str/Path entries are treated as read-only; pass dicts/RootDirs to grant write.
    """
    out: list[RootDir] = []
    for r in roots or []:
        if isinstance(r, RootDir):
            out.append(r)
        elif isinstance(r, dict):
            out.append(
                RootDir(
                    path=r["path"],
                    writable=bool(r.get("writable", False)),
                    label=r.get("label", ""),
                )
            )
        elif isinstance(r, (str, Path)):
            out.append(RootDir(path=r, writable=False))
        else:  # duck-typed object with .path/.writable
            out.append(
                RootDir(
                    path=getattr(r, "path"),
                    writable=bool(getattr(r, "writable", False)),
                )
            )
    return out


def render_context(roots: list[RootDir], *, limit: int | None = DIRECTORY_LIMIT) -> str:
    """The `<system-context>` body listing the dirs available this turn. Empty when no roots.

    阶段 15-D: this is a PER-REQUEST cost (the block is re-sent on every request), so it carries
    only what changes — the paths and their access. The session-invariant half moved to
    `DIRECTORIES_GUIDANCE`, which `agent.build_engine` puts in the STABLE prefix (cached, paid
    for once) while the model still receives it on every request. Long root lists are capped at
    `limit` lines; the overflow is reachable with the `list_directories` tool, which the
    ``…+N more`` line names. `limit=None` disables the cap (the budget test's negative control).
    """
    if not roots:
        return ""
    entries: list[str] = []
    for index, root in enumerate(roots):
        access = "read-write" if root.writable else "read-only"
        tag = ", primary" if index == 0 else ""
        entries.append(f"- {root.path} [{access}{tag}]")
    return "\n".join(
        [
            "Directories this turn (primary first):",
            *cap_entries(
                entries,
                limit=limit,
                overflow_noun="directories",
                overflow_tool="list_directories",
            ),
        ]
    )


#: The session-invariant directory guidance. It lives in the STABLE prefix, not in the per-turn
#: block: same bytes every request, but the provider caches them after the first request instead
#: of the block re-writing them on all of them (阶段 15-D).
DIRECTORIES_GUIDANCE = """\
Directories: the <system-context> block lists this turn's directories (first = primary scratch,
the default place to save files). Relative paths resolve against the primary; use an absolute
path for another one. Writes are only allowed inside read-write directories. If the user cares
where a deliverable lands, ask; otherwise save it in the primary scratch. If the list is
truncated ("…+N more"), call list_directories to see every directory you have."""

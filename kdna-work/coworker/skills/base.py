"""Skill loading — Anthropic SKILL.md format with progressive disclosure.

A skill is a folder containing `SKILL.md` (YAML frontmatter: name, description,
optional allowed-tools) + a markdown body of instructions + optional resources/scripts.

Progressive disclosure: at session start only the catalog (name + description) is injected
into the agent's context; the full body is loaded on demand via the `load_skill` tool.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import sys
from typing import Callable, Optional, Union

from coworker.tools import schema as ai

from ..context_block import (
    SKILL_DESCRIPTION_LIMIT,
    SKILL_MENU_LIMIT,
    cap_entries,
    trim_description,
)


@dataclass
class Skill:
    name: str
    description: str
    instructions: str = ""  # full body — loaded on demand
    path: Optional[str] = None
    allowed_tools: list[str] = field(default_factory=list)


_DARWIN_SYSTEM_SYMLINKS: frozenset[str] = frozenset({"/tmp", "/var", "/etc"})


def _has_symlink_component(path: Path, *, boundary: Optional[Path] = None) -> bool:
    """Return True if ``path`` or any intermediate component (within ``boundary`` or all
    non-system ancestors) is a symlink, contains ``..``, or escapes ``boundary``."""
    try:
        target = path.expanduser()
        if ".." in target.parts:
            return True
        if not target.is_absolute():
            target = Path.cwd() / target
        if boundary is not None:
            bound = boundary.expanduser()
            if not bound.is_absolute():
                bound = Path.cwd() / bound
            bound_res = bound.resolve()
            if target.is_relative_to(bound):
                prefix = bound
                rel = target.relative_to(bound)
            elif target.is_relative_to(bound_res):
                prefix = bound_res
                rel = target.relative_to(bound_res)
            else:
                return True
            cur = prefix
            for part in rel.parts:
                cur = cur / part
                if cur.is_symlink():
                    return True
            if not target.resolve().is_relative_to(bound_res):
                return True
            return False
        cur = Path(target.anchor)
        for part in target.parts[1:]:
            cur = cur / part
            if cur.is_symlink():
                if not (sys.platform == "darwin" and str(cur) in _DARWIN_SYSTEM_SYMLINKS):
                    return True
        return False
    except (OSError, RuntimeError, ValueError):
        return True


def _is_safe_skill_file(base: Path, sub: Path, md: Path) -> bool:
    """Return True iff ``base``, ``sub``, and ``md`` are non-symlink paths strictly inside ``base``."""
    try:
        if _has_symlink_component(base) or sub.is_symlink() or md.is_symlink():
            return False
        if not sub.is_dir() or not md.is_file():
            return False
        base_res = base.resolve()
        sub_res = sub.resolve()
        md_res = md.resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    if sub_res == base_res or sub_res.parent != base_res:
        return False
    if md_res == sub_res or md_res.parent != sub_res:
        return False
    if not sub_res.is_relative_to(base_res) or not md_res.is_relative_to(base_res):
        return False
    return True


def _read_text_nofollow(path: Path) -> str:
    """Read UTF-8 text from ``path`` without following symlinks on any path component."""
    if path.is_symlink() or path.parent.is_symlink() or _has_symlink_component(path):
        raise ValueError(f"Refusing symlinked skill path: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        return handle.read()


class SkillLoader:
    def __init__(
        self,
        dirs: list[str | Path],
        *,
        boundaries: Optional[dict[str | Path, str | Path]] = None,
    ) -> None:
        self._dirs = [Path(d) for d in dirs]
        self._boundaries: dict[Path, Path] = {
            Path(k): Path(v) for k, v in (boundaries or {}).items()
        }
        self._skills: dict[str, Skill] = {}
        self.rescan()

    def rescan(self) -> None:
        """Re-read the skill dirs. load_skill rescans on a miss so a skill created AFTER
        the session's engine was built is still loadable (the catalog line stays static
        until the next session, but an explicitly requested skill must not 404)."""
        self._skills = {}
        for directory in self._dirs:
            self._discover(directory)

    def _discover(self, directory: Path) -> None:
        boundary = self._boundaries.get(directory)
        if _has_symlink_component(directory, boundary=boundary) or not directory.is_dir():
            return
        try:
            entries = sorted(directory.iterdir())
        except OSError:
            return
        for sub in entries:
            md = sub / "SKILL.md"
            if not _is_safe_skill_file(directory, sub, md):
                continue
            try:
                skill = _parse_skill(md, allowed_root=directory)
            except (OSError, ValueError):
                continue
            self._skills[skill.name] = skill

    def names(self) -> list[str]:
        return list(self._skills)

    def get(self, name: str) -> Optional[Skill]:
        return self._skills.get(name)

    def catalog(self) -> list[dict]:
        return [
            {"name": s.name, "description": s.description}
            for s in self._skills.values()
        ]


def _parse_skill(md: Path, *, allowed_root: Optional[Path] = None) -> Skill:
    if md.is_symlink() or md.parent.is_symlink():
        raise ValueError(f"Refusing symlinked skill path: {md}")
    if allowed_root is not None and not _is_safe_skill_file(allowed_root, md.parent, md):
        raise ValueError(f"Skill path escapes allowed root: {md}")
    text = _read_text_nofollow(md)
    name, description, allowed, body = md.parent.name, "", [], text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            frontmatter = text[3:end]
            body = text[end + 4 :].lstrip("\n")
            for line in frontmatter.splitlines():
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                key, value = key.strip().lower(), value.strip()
                if key == "name" and value:
                    name = value
                elif key == "description":
                    description = value
                elif key in ("allowed-tools", "allowed_tools"):
                    allowed = [t.strip() for t in value.split(",") if t.strip()]
    return Skill(
        name=name,
        description=description,
        instructions=body.strip(),
        path=str(md.parent),
        allowed_tools=allowed,
    )


def skill_catalog_text(
    loader: SkillLoader,
    allowed: Optional[set[str]] = None,
    *,
    limit: int | None = SKILL_MENU_LIMIT,
    description_limit: int = SKILL_DESCRIPTION_LIMIT,
) -> str:
    """The per-turn skill menu.

    阶段 15-D: this list is re-sent (and re-paid) on EVERY request, so it is capped at `limit`
    entries with descriptions trimmed to `description_limit` — and the overflow line names
    `list_skills`, which returns the complete catalog (name + full description) on demand.
    Nothing is lost: a skill beyond the cap is still listable and still loadable by name.
    `limit=None` disables the cap (the budget test's negative control).
    """
    catalog = [
        c for c in loader.catalog() if allowed is None or c["name"] in allowed
    ]
    if not catalog:
        return ""
    lines = cap_entries(
        [
            f"- {c['name']}: {trim_description(str(c['description']), description_limit)}"
            for c in catalog
        ],
        limit=limit,
        overflow_noun="skills",
        overflow_tool="list_skills",
    )
    return "Skills this turn:\n" + "\n".join(lines)


#: Session-invariant skill guidance — lives in the STABLE prefix (see `context_block` rule 1).
SKILLS_GUIDANCE = """\
Skills: the <system-context> block lists this turn's available skills by name + description.
Call load_skill(name) to load one's full instructions when it is relevant to the task, and
list_skills at any time for the complete catalog (name + full description) — the block's list
is capped on purpose, so never assume it is everything."""


AllowedSkills = Union[set, Callable[[], set], None]


def skill_tools(
    loader: SkillLoader,
    allowed: AllowedSkills = None,
    on_load: Optional[Callable[[str], None]] = None,
) -> list:
    """`allowed` gates load_skill: a set is a build-time snapshot; a CALLABLE is consulted
    on every call — the manager passes one so Settings disables apply to live sessions
    immediately, and skills created after the engine was built are still loadable
    (loader rescans on a miss).

    `on_load` is notified with the skill's name after a successful load — the lifecycle
    curator's "was this used" signal (阶段 12). It is called *after* the result is built and
    any failure in it is swallowed: bookkeeping must never change what the model receives,
    and it must never touch the instructions that were already assembled.
    """

    def _allowed_now() -> Optional[set]:
        return allowed() if callable(allowed) else allowed

    def load_skill(name: str) -> dict:
        """Load a skill's full instructions + resources path by name. Call this when a
        skill from the catalog is relevant to the current task."""
        skill = loader.get(name)
        if skill is None:
            loader.rescan()  # created after this session started? pick it up now
            skill = loader.get(name)
        gate = _allowed_now()
        if skill is None or (gate is not None and name not in gate):
            available = sorted(
                n for n in loader.names() if gate is None or n in gate
            )
            return {"error": f"unknown skill: {name}", "available": available}
        if on_load is not None:
            try:
                on_load(skill.name)
            except Exception:  # noqa: BLE001 — usage bookkeeping never breaks a load
                pass
        return {
            "name": skill.name,
            "instructions": skill.instructions,
            "resources_path": skill.path,
        }

    def list_skills() -> dict:
        """List every available skill with its full description (name + description).

        Use this when the per-turn skill menu ends with "…+N more", or whenever you want the
        complete, untrimmed catalog before deciding what to load."""
        loader.rescan()  # live like load_skill: a skill added mid-session shows up here
        gate = _allowed_now()
        return {
            "skills": [
                {"name": c["name"], "description": c["description"]}
                for c in loader.catalog()
                if gate is None or c["name"] in gate
            ]
        }

    return [
        ai.tool(
            load_skill,
            metadata=ai.ToolMetadata(
                category="skills", risk_level="low", capabilities=["load_skill"]
            ),
        ),
        ai.tool(
            list_skills,
            metadata=ai.ToolMetadata(
                category="skills", risk_level="low", capabilities=["list_skills"]
            ),
        ),
    ]

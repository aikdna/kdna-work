"""A user's folder grant covers writes and statically scoped shell forms.

File-tool writes retain the explicit folder-grant behavior. Shell shortcuts use
`scoped_shell.command_scope`: known argument semantics, real executor cwd,
canonical literal paths, and known system program identity. Unknown options,
expansion, executable lookalikes, and outside targets ask again. The existing
contained mkdir/touch forms remain available; this is not a general exec grant.
Read-only modes, hard floors and project policies remain earlier in the funnel.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Optional

from .permissions import Decision
from .recovery import write_targets
from .risk import WRITE_TOOLS
from .tools.project_executor import _under

def _resolves_inside(token: str, roots: list[Path]) -> bool:
    """Whether a path-shaped operand points inside one of the granted folders.

    Relative operands resolve against the shell's own working directory (the session scratch), so
    ``sub/report.md`` from the scratch is *not* inside a different granted folder — it names the
    scratch, and the scratch's own rules apply unchanged.
    """
    try:
        path = Path(token).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    return any(_under(path, root) for root in roots)


def _shell_verdict(command: str, roots: list[Path], *, cwd: str, env=None) -> Optional[Decision]:
    from .scoped_shell import command_scope

    if command_scope(command, roots=roots, cwd=cwd, env=env, allow_creators=True) is None:
        return None
    scope = ", ".join(str(root) for root in roots)
    return Decision(
        True,
        f"inside the folder you granted this session: {scope}",
        rule=f"directory:{scope}",
        rung=f"directory:{scope}",
    )


def authority_decision(
    tool_name: str, arguments: Optional[dict[str, Any]], roots: list[Path], *,
    cwd: Optional[str] = None, env=None,
) -> Optional[Decision]:
    """The folder-grant verdict for this call, or ``None`` when it is not this hook's business."""
    if not roots:
        return None
    arguments = arguments or {}
    if tool_name in WRITE_TOOLS:
        targets = write_targets(tool_name, arguments)
        if not targets:
            return None
        for target in targets:
            if not _resolves_inside(str(target), roots):
                return None
        scope = ", ".join(str(root) for root in roots)
        return Decision(
            True,
            f"inside the folder you granted this session: {scope}",
            rule=f"directory:{scope}",
            rung=f"directory:{scope}",
        )
    if tool_name == "run_shell":
        if arguments.get("run_in_background"):
            return None
        return _shell_verdict(str(arguments.get("command", "")), roots,
                              cwd=cwd or str(Path.cwd()), env=env)
    return None


def resolver(roots: Iterable[Any], *, context=None):
    """A ``PermissionEngine.directory_authority`` for these granted folders."""
    resolved: list[Path] = []
    for root in roots or []:
        if isinstance(root, dict):
            raw, writable = root.get("path"), bool(root.get("writable", False))
        else:
            raw = getattr(root, "path", root)
            writable = bool(getattr(root, "writable", True))
        if not writable:
            continue  # a read-only folder is not a write/exec grant
        try:
            path = Path(str(raw)).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if path.is_dir():
            resolved.append(path)
    if not resolved:
        return None

    def resolve(tool_name: str, arguments: dict[str, Any], metadata: Any = None) -> Optional[Decision]:
        # Only shell authorization depends on a live executor scope. File tools
        # keep their existing explicit-directory behavior when shell state is unknown.
        if tool_name == "run_shell" and context is not None:
            try:
                cwd, env = context()
            except Exception:
                return None
            if not cwd:
                return None
            return authority_decision(tool_name, arguments, resolved, cwd=cwd, env=env)
        return authority_decision(tool_name, arguments, resolved)

    return resolve


def configure_directory_authority(engine, *, granted: Iterable[Any]) -> bool:
    """Wire the per-session folder grant onto an engine (or straight onto a permission engine).

    Returns whether anything was wired."""
    target = getattr(engine, "permissions", engine)
    resolve = resolver(granted, context=target.scoped_shell_context)
    if resolve is None:
        return False
    target.directory_authority = resolve
    return True

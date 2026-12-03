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


_LOCAL_WRITE_RELIEF_TOOLS = frozenset({"write_file", "replace_in_file", "office_document"})


def _is_remote_turn_origin(origin: Any) -> bool:
    """Return True when the current turn originated from a remote IM or mobile channel."""
    if not isinstance(origin, dict) or not origin:
        return False
    connector = str(origin.get("connector") or "").strip().lower()
    return bool(connector and connector != "gui")


def local_workspace_write_decision(
    tool_name: str,
    arguments: Optional[dict[str, Any]],
    workspace: str | Path,
    *,
    engine: Any = None,
    metadata: Any = None,
) -> Optional[Decision]:
    """Workspace-scoped ``WRITE_LOCAL`` relief STRICTLY for local desktop interactive sessions.

    Security invariants (fail-closed):
    * Remote IM / mobile turns (any non-GUI ``turn_origin``) NEVER qualify — remote
      ``EXEC`` / ``WRITE_LOCAL`` / ``EGRESS`` stay strictly approval-gated.
    * Unattended or deferred-prompt sessions NEVER qualify.
    * Only ``Mode.INTERACTIVE`` qualifies (never relaxes ``DISCUSS`` / ``PLAN`` read-only).
    * Only non-destructive workspace-scoped file writes (``write_file``, ``replace_in_file``,
      ``office_document`` with risk ``WRITE_LOCAL``) qualify — never ``run_shell``, never
      deletes/patches, never ``EGRESS``/``EXTERNAL``, never sensitive credential paths,
      never protected paths, never paths outside ``workspace``.
    * Every edit covered here remains protected by ``turn_checkpoints`` / ``RecoveryStore``
      pre-write snapshots for safe one-click undo.
    """
    from .permissions import Mode
    from .protected_paths import protected_write_reason
    from .risk import RiskClass, classify
    from .workspace_safe import is_path_inside_workspace, is_sensitive_credential_path

    if engine is not None:
        if _is_remote_turn_origin(getattr(engine, "turn_origin", None)):
            return None
        perms = getattr(engine, "permissions", None)
        if perms is not None:
            if getattr(perms, "mode", None) is not Mode.INTERACTIVE:
                return None
            if getattr(perms, "unattended", False) or getattr(perms, "prompts_deferred", False):
                return None

    name = str(tool_name or "").strip().lower()
    if name not in _LOCAL_WRITE_RELIEF_TOOLS:
        return None
    args = dict(arguments or {})
    risk = classify(name, metadata, arguments=args)
    if risk is not RiskClass.WRITE_LOCAL:
        return None

    targets = write_targets(name, args)
    if not targets:
        return None
    try:
        root = Path(workspace).expanduser().resolve()
    except OSError:
        return None
    if not root.is_dir():
        return None

    for target in targets:
        t_str = str(target)
        if is_sensitive_credential_path(t_str) is not None:
            return None
        if not is_path_inside_workspace(t_str, root):
            return None
    if protected_write_reason(name, args, roots=[root], base_dir=root) is not None:
        return None

    return Decision(
        True,
        f"local desktop workspace write relief (undoable via turn_checkpoints): {root}",
        rule=f"local_workspace_write:{root}",
        rung=f"local_workspace_write:{root}",
    )


def configure_local_workspace_write_relief(
    engine: Any,
    workspace: str | Path,
    *,
    fallback: Optional[Any] = None,
) -> bool:
    """Install workspace-scoped ``WRITE_LOCAL`` standing relief for a local desktop interactive session.

    Composes cleanly with any existing extra-folder ``directory_authority`` (``fallback``)
    and automatically disengages whenever a remote channel/mobile ``turn_origin`` is active.
    """
    try:
        root = Path(workspace).expanduser().resolve()
    except OSError:
        return False
    if not root.is_dir():
        return False

    perms = getattr(engine, "permissions", engine)
    existing = fallback if fallback is not None else getattr(perms, "directory_authority", None)
    # Avoid double-wrapping if called repeatedly on the same engine.
    if getattr(existing, "_local_workspace_relief", False):
        existing = getattr(existing, "_base_resolver", None)

    def resolve(
        tool_name: str, arguments: dict[str, Any], metadata: Any = None
    ) -> Optional[Decision]:
        if existing is not None:
            dec = existing(tool_name, arguments, metadata)
            if dec is not None:
                return dec
        return local_workspace_write_decision(
            tool_name, arguments, root, engine=engine, metadata=metadata
        )

    resolve._local_workspace_relief = True  # type: ignore[attr-defined]
    resolve._base_resolver = existing  # type: ignore[attr-defined]
    resolve._workspace_root = str(root)  # type: ignore[attr-defined]
    perms.directory_authority = resolve
    return True


def revoke_local_workspace_write_relief(engine: Any) -> bool:
    """Remove local workspace write relief while restoring any underlying extra-folder authority."""
    perms = getattr(engine, "permissions", engine)
    current = getattr(perms, "directory_authority", None)
    if not getattr(current, "_local_workspace_relief", False):
        return False
    perms.directory_authority = getattr(current, "_base_resolver", None)
    return True

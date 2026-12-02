"""The approved project's continuous local work capability.

One root, one revocable runtime permit, one isolated executor. This does not
change the assistant/global permission mode or approve external tools. Reviewer
workspaces contain a read-only source snapshot and a separate writable scratch.
"""
from __future__ import annotations

from pathlib import Path

from .permissions import Decision, Mode
from .recovery import delete_targets, write_targets
from .risk import WRITE_TOOLS, RiskClass, classify
from .tools.project_executor import ProjectExecutor, _under
from .tools.shell import shell_tools


def configure_project_authority(engine, *, workspace, reviewer=False, validator,
                                read_only_roots=None, writable_roots=None, trusted=True):
    root = Path(workspace).resolve(strict=True)
    writable = [Path(p).resolve(strict=True) for p in ([root] if writable_roots is None else writable_roots)]
    readonly = [Path(p).resolve(strict=True) for p in (read_only_roots or [])]
    if (not writable or root == Path("/") or any(not _under(p, root) for p in (*writable, *readonly))
            or any(_under(r, w) or _under(w, r) for r in readonly for w in writable)):
        raise ValueError("project_authority_root_invalid")
    old_executor = getattr(engine, "executor", None)
    # A pre-selected container is reusable only when it enforces network=none,
    # has no arbitrary mounts and covers this exact whole writable workspace.
    # Reviewer scratch/source separation uses the local profile on macOS.
    container = None
    decision = getattr(old_executor, "backend_decision", None)
    policy = getattr(old_executor, "policy", None)
    if (str(getattr(getattr(decision, "backend", None), "value", "")) == "container"
            and getattr(getattr(policy, "network", None), "mode", "") == "none"
            and not readonly and writable == [root]
            and getattr(old_executor, "_inner", None) is None
            and not getattr(old_executor, "_executor_kwargs", {})
            and Path(getattr(old_executor, "cwd", "/")).resolve() == root
            and getattr(policy, "workspace_writable", False)):
        from dataclasses import replace
        old_executor.policy = replace(policy, allow_interactive_local_fallback=False,
                                      allow_unattended_local_fallback=False)
        # PolicyExecutor's lazy container-start failure gate is keyed by
        # unattended, not just the initial backend-selection policy flags.
        old_executor.unattended = True
        container = old_executor
    executor = ProjectExecutor(root, writable_roots=writable, validator=validator, container=container)
    if old_executor is not None and container is None:
        old_executor.close()
    engine.executor = executor
    engine._interrupt_hooks = [executor.interrupt_now]
    # A project cannot inherit a prior broad mode/session grant by accident.
    engine.permissions.mode = Mode.INTERACTIVE
    engine.permissions.session_allow_tools.clear()
    engine.permissions.session_allow_commands.clear()
    engine.permissions.roots = ([{"path": p, "writable": True} for p in writable]
                                + [{"path": p, "writable": False} for p in readonly])
    previous = engine.permissions.engine_envelope

    def envelope(name, arguments, metadata):
        executor.check()
        prior = previous(name, arguments, metadata) if previous else None
        if prior is not None and getattr(prior, "allowed", None) is False:
            return prior
        if name in WRITE_TOOLS:
            targets = write_targets(name, arguments or {})
            if not targets:
                return Decision(False, "project_write_target_unresolved")
            for raw in targets:
                path = (root / raw).resolve()
                if (not any(_under(path, p) for p in writable)
                        or any(_under(path, p) for p in readonly)):
                    return Decision(False, "project_write_outside_authority")
        if name == "run_shell" and arguments.get("run_in_background"):
            return Decision(False, "project_background_requires_preview_tool")
        return prior

    def resolve(name, arguments, metadata):
        executor.check()
        if classify(name, metadata) in {RiskClass.EGRESS, RiskClass.EXTERNAL}:
            return Decision(False, "project external action requires confirmation", needs_user=True)
        if not trusted:
            return None
        if name in WRITE_TOOLS:
            return Decision(True, "approved project workspace work", rule="project-workspace", rung="project")
        if name in {"run_shell", "project_preview_start"}:
            # Destruction remains a separate decision, even within the writable
            # root. Opaque programs cannot escape the OS/container boundary.
            if delete_targets(str(arguments.get("command", ""))) is not None:
                return Decision(False, "project deletion requires confirmation", needs_user=True)
            return Decision(True, "approved isolated project execution", rule="project-execution", rung="project")
        if name == "project_preview":
            return Decision(True, "approved project-only preview", rule="project-preview", rung="project")
        return None

    engine.permissions.engine_envelope = envelope
    engine.permissions.project_authority_resolver = resolve
    # Rebind only the engine's existing shell tools; recovery's host-side rm
    # rewriting is deliberately omitted so every script side effect stays inside
    # the kernel sandbox. Normal file-tool before-write snapshots stay enabled.
    for fn in shell_tools(executor, approvals=engine.approvals, roots=engine.permissions.roots,
                          session_id=getattr(engine, "audit_context", {}).get("session_id")):
        old = engine.registry.get(fn.__name__)
        if old is not None:
            engine.registry._replace_bound_tool(old, fn)
    engine.project_authority = {
        "workspace": str(root), "writable_roots": [str(p) for p in writable],
        "read_only_roots": [str(p) for p in readonly], "trusted": bool(trusted),
        "reviewer": bool(reviewer), "network": "none",
        "backend": "container" if container is not None else "macos-project-sandbox",
        "external_actions": "confirmation_required", "revocation": "project permit",
    }
    from .tools.project_preview import bind_project_preview_tools
    bind_project_preview_tools(engine, executor)
    return engine.project_authority

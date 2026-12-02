"""Resolve the existing session's Work stores without creating a session/root."""
from pathlib import Path
from fastapi import HTTPException


def work_scope(manager, session_id: str = ""):
    if not session_id:
        return manager.current_workspace, None
    manager.assistant_access.check(session_id)
    record = manager.session_store.load(session_id)
    engine = manager._engines.get(session_id)
    if record is None and engine is None:
        raise HTTPException(404, detail="goal-session-unavailable")
    # The ordinary goal/subagent system is not part of private actors' tools.
    # Readability under the same account does not confer that control surface.
    if (manager.assistant_access.binding(session_id)
            or manager.assistant_tasks.for_session(session_id)
            or manager.assistant_project_runtime.protected_session(session_id)
            or getattr(engine, "assistant_id", "")
            or getattr(engine, "project_permit", None)):
        raise HTTPException(403, detail="goal-private-session-unavailable")
    roots = getattr(engine, "roots", None)
    executor = getattr(engine, "executor", None)
    workspace = (str(roots[0].path) if roots else
                 str(executor.cwd) if executor is not None else
                 getattr(record, "workspace", None))
    return (str(Path(workspace).expanduser().resolve()) if workspace else None), engine

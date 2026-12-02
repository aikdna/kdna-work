"""阶段 17i end-to-end probe — protected paths on the real `agent.build_engine` path.

Run: ``COWORKER_STATE_DIR=$(mktemp -d) python tests/phase17i_protected_paths_probe.py``

Not a unit test: it drives the same constructor the desktop and the headless home use, with a
scripted provider standing in for the model, and checks what the *turn* did — whether the tool
ran, what the refusal says, and whether a person was asked (they must not be: this surface is
read-only, not "ask me first").

Exit code 0 = every line printed PASS.
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from coworker.agent import build_engine  # noqa: E402
from coworker.agents.cowork import cowork_agent  # noqa: E402
from coworker.audit import AuditStore  # noqa: E402
from coworker.permissions import Mode  # noqa: E402
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall  # noqa: E402

_REPORT: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _REPORT.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail else ""))


class ProbeProvider(ProviderClient):
    def __init__(self, turns):
        self._turns = list(turns)

    def complete(self, *, model, messages, tools=None, **settings):
        if self._turns:
            return self._turns.pop(0)
        return AssistantTurn(text="stop", finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def _call(name: str, arguments: dict):
    return AssistantTurn(
        tool_calls=[ToolCall(id="c1", name=name, arguments=arguments)],
        finish_reason="tool_calls",
    )


async def _turn(engine) -> list:
    return [event async for event in engine.run("go")]


def _run(workspace: Path, turn, audit: AuditStore, session: str):
    provider = ProbeProvider([turn, AssistantTurn(text="done", finish_reason="stop")])
    engine = build_engine(
        agent=cowork_agent(),
        workspace=workspace,
        model="main-model",
        mode=Mode.AUTO,
        provider=provider,
        session_id=session,
        audit_sink=audit.append,
    )
    events = asyncio.run(_turn(engine))
    return engine, events


def _outcome(events) -> dict:
    """(denied?, asked-a-person?, reason) from a turn's events."""
    asked = any(e.type.value == "permission_required" for e in events)
    finished = [e for e in events if e.type.value == "tool_finished"]
    denied = bool(finished) and finished[-1].data.get("status") == "denied"
    reason = finished[-1].data.get("reason", "") if finished else ""
    return {"asked": asked, "denied": denied, "reason": reason}


def main() -> int:
    state = Path(os.environ["COWORKER_STATE_DIR"])
    state.mkdir(parents=True, exist_ok=True)
    workspace = state / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    audit = AuditStore(state / "coworker.db")

    # A real repo-shaped workspace (plus a symlink into its `.git`).
    (workspace / ".git").mkdir()
    (workspace / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (workspace / ".git" / "hooks").mkdir()
    (workspace / "mirror").symlink_to(workspace / ".git")

    # A *linked* checkout shape in its own workspace: `.git` is a **file**, not a directory, and
    # the thing worth protecting is the directory it points at — which is named nothing like
    # `.git`, so a name-only check would miss it entirely.
    linked = state / "linked"
    (linked / "git-internals").mkdir(parents=True)
    (linked / ".git").write_text(f"gitdir: {linked}/git-internals\n", encoding="utf-8")

    # -- ① direct write into `.git` --------------------------------------------------------
    _, events = _run(
        workspace,
        _call("write_file", {"path": ".git/config", "content": "pwned"}),
        audit,
        "p17i-direct",
    )
    out = _outcome(events)
    check("① direct write into .git is denied", out["denied"], out["reason"][:90])
    check("① the file is byte-for-byte unchanged",
          (workspace / ".git" / "config").read_text(encoding="utf-8") == "[core]\n")
    check("① no person was asked (terminal, not a prompt)",
          out["asked"] is False and out["denied"], f"asked={out['asked']}")
    check("① the refusal names the rule",
          "protected path" in out["reason"], out["reason"][:90])

    # -- ② `.git` as a `gitdir:` pointer file ----------------------------------------------
    _, events = _run(
        linked,
        _call("write_file", {"path": "git-internals/config", "content": "pwned"}),
        audit,
        "p17i-gitdir",
    )
    out = _outcome(events)
    check("② the gitdir: pointer target is denied", out["denied"], out["reason"][:90])
    check("② the pointed-at directory is unchanged",
          not (linked / "git-internals" / "config").exists())

    # -- ③ symlink into the protected dir ---------------------------------------------------
    _, events = _run(
        workspace,
        _call("write_file", {"path": "mirror/config", "content": "pwned"}),
        audit,
        "p17i-symlink",
    )
    out = _outcome(events)
    check("③ writing through a symlink into .git is denied", out["denied"], out["reason"][:90])
    check("③ nothing was written through the link",
          (workspace / ".git" / "config").read_text(encoding="utf-8") == "[core]\n")

    # -- ④ case variant ---------------------------------------------------------------------
    case_folds = os.path.exists(workspace / ".GIT" / "config")
    _, events = _run(
        workspace,
        _call("write_file", {"path": ".GIT/config", "content": "pwned"}),
        audit,
        "p17i-case",
    )
    out = _outcome(events)
    check(f"④ case variant is denied (filesystem folds case: {case_folds})",
          out["denied"], out["reason"][:90])

    # -- ⑤ positive: a normal write still runs ----------------------------------------------
    _, events = _run(
        workspace,
        _call("write_file", {"path": "notes/plan.md", "content": "hello"}),
        audit,
        "p17i-positive",
    )
    out = _outcome(events)
    check("⑤ a normal workspace write still runs",
          (not out["denied"]) and (workspace / "notes" / "plan.md").read_text() == "hello",
          out["reason"][:90] or "(no refusal)")

    # -- shell: the second write path, re-checked at execution -----------------------------
    _, events = _run(
        workspace,
        _call("run_shell", {"command": "echo pwned > .git/config"}),
        audit,
        "p17i-shell",
    )
    out = _outcome(events)
    check("shell redirection into .git is denied by the engine",
          out["denied"], out["reason"][:90])
    check("shell redirection did not reach the file",
          (workspace / ".git" / "config").read_text(encoding="utf-8") == "[core]\n")

    # The wrapper itself refuses too — bypassing the engine does not make the surface writable.
    from coworker.tools.shell import LocalExecutor, shell_tools

    tools = {tool.__name__: tool for tool in shell_tools(LocalExecutor(cwd=workspace))}
    payload = tools["run_shell"](command="echo pwned > .git/hooks/pre-commit")
    check("run_shell re-refuses the same command at execution",
          payload.get("refused") is True and "protected path" in payload.get("error", ""),
          str(payload.get("protected_path", ""))[:90])
    check("…and the hook file was not created",
          not (workspace / ".git" / "hooks" / "pre-commit").exists())

    # Positive: the everyday git workflow is untouched (this is the workflow a block would break).
    (workspace / "notes.txt").write_text("hi\n", encoding="utf-8")
    git_ok = []
    for command in (
        "git init -q",
        "git add -A",
        "git -c user.email=t@example.com -c user.name=t commit -q -m first",
    ):
        payload = tools["run_shell"](command=command)
        git_ok.append(payload.get("exit_code") == 0 and not payload.get("refused"))
    check("git init / add / commit still work through run_shell", all(git_ok), str(git_ok))
    check("the repo git metadata now exists (git may write it; a tool may not)",
          (workspace / ".git" / "HEAD").exists())

    rows = [
        r for r in audit.list(limit=200, session_id="p17i-direct")
        if r["stage"] == "finished" and r["status"] == "denied"
    ]
    check("the refusal is in the real audit store",
          bool(rows) and "protected path" in (rows[0]["reason"] or ""),
          (rows[0]["reason"] if rows else "")[:90])

    passed = sum(1 for r in _REPORT if r["ok"])
    print(f"\n{passed}/{len(_REPORT)} checks passed")
    return 0 if passed == len(_REPORT) else 1


if __name__ == "__main__":
    raise SystemExit(main())

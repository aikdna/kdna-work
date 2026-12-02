"""阶段 11 end-to-end probe — recoverability + the independent review layer on one real turn.

Run: ``COWORKER_STATE_DIR=$(mktemp -d) python tests/phase11_trust_layers_probe.py``

This is not a unit test: it drives the real ``agent.build_engine`` path (the same constructor the
desktop and the headless home use), with a scripted provider standing in for the model. It proves
the two new defences are wired into the live turn — not merely present as modules:

1. a model write snapshots the file first, and the snapshot restores it;
2. the independent reviewer's verdict is written to the real audit store;
3. a reviewer that cannot answer (no model) fails closed to human approval;
4. a bulk delete is escalated, while a hard-floored command stays terminally refused.

Exit code 0 = every line printed a PASS.
"""

from __future__ import annotations

import asyncio
import json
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

_REVIEWER_MARKER = "VERDICT: allow|ask|deny"
_REPORT: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _REPORT.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail else ""))


class ProbeProvider(ProviderClient):
    """One provider serving both loops: the reviewer call is recognised by its system prompt."""

    def __init__(self, turns, verdict):
        self._turns = list(turns)
        self.verdict = verdict  # one-element list so the script can flip it
        self.reviewer_calls = 0
        self.main_calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        if any(_REVIEWER_MARKER in str(m.get("content", "")) for m in messages):
            self.reviewer_calls += 1
            return AssistantTurn(
                text=f"VERDICT: {self.verdict[0]}\nREASON: probe verdict", finish_reason="stop"
            )
        self.main_calls += 1
        return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


def _write_turn(path: str, content: str):
    return AssistantTurn(
        tool_calls=[
            ToolCall(id="c1", name="write_file", arguments={"path": path, "content": content})
        ],
        finish_reason="tool_calls",
    )


def _engine(workspace: Path, turns, *, verdict, audit: AuditStore):
    provider = ProbeProvider(turns, verdict)
    engine = build_engine(
        agent=cowork_agent(),
        workspace=workspace,
        model="main-model",
        mode=Mode.AUTO,
        provider=provider,
        session_id="phase11-probe",
        audit_sink=audit.append,
    )
    return engine, provider


async def _turn(engine, text="go"):
    return [event async for event in engine.run(text)]


def main() -> int:
    state = Path(os.environ["COWORKER_STATE_DIR"])
    state.mkdir(parents=True, exist_ok=True)
    workspace = state / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    # The review layer is ON, with an independent model named explicitly.
    (state / "config.toml").write_text(
        '[review]\nenabled = true\nmodel = "reviewer-model"\non_unavailable = "ask"\n'
        "[recovery]\nenabled = true\n"
    )
    audit = AuditStore(state / "coworker.db")

    # -- 1 + 2: a write is snapshotted and the verdict lands in the audit store ---------------
    target = workspace / "notes.txt"
    target.write_text("original")
    engine, provider = _engine(
        workspace,
        [_write_turn("notes.txt", "changed"), AssistantTurn(text="done", finish_reason="stop")],
        verdict=["allow"],
        audit=audit,
    )
    asyncio.run(_turn(engine))
    check("main write ran", target.read_text() == "changed")
    check("reviewer was called as its own model call", provider.reviewer_calls == 1)
    snapshots = engine.recovery.list_snapshots()
    check("a pre-change snapshot exists", len(snapshots) == 1,
          json.dumps({k: snapshots[0][k] for k in ("src", "bytes")}) if snapshots else "")
    if snapshots:
        engine.recovery.restore_snapshot(snapshots[0]["id"])
        check("the snapshot restores the original bytes", target.read_text() == "original")
    rows = [r for r in audit.list(limit=50, session_id="phase11-probe") if r["stage"] == "review"]
    check("the review verdict is in the audit store", len(rows) == 1 and rows[0]["status"] == "allow",
          rows[0]["result_preview"][:120] if rows else "")
    layer = [r for r in audit.list(limit=50, session_id="phase11-probe") if r["stage"] == "review_layer"]
    check("the review layer discloses what it does not cover",
          bool(layer) and "memory_writes" in layer[0]["reason"],
          layer[0]["reason"][:120] if layer else "")

    # -- 3: a deny refuses the next write ------------------------------------------------------
    provider.verdict[0] = "deny"
    target2 = workspace / "second.txt"
    engine2, _ = _engine(
        workspace,
        [_write_turn("second.txt", "should not appear"), AssistantTurn(text="ok", finish_reason="stop")],
        verdict=provider.verdict,
        audit=audit,
    )
    asyncio.run(_turn(engine2))
    check("a denied action did not run", not target2.exists())
    denied = [r for r in audit.list(limit=50, session_id="phase11-probe") if r["stage"] == "review"]
    check("the deny is in the audit store", any(r["status"] == "deny" for r in denied))

    # -- fail-closed: a reviewer with no model cannot allow anything ---------------------------
    (state / "config.toml").write_text(
        '[review]\nenabled = true\nmodel = ""\non_unavailable = "ask"\n[recovery]\nenabled = true\n'
    )
    target3 = workspace / "third.txt"
    engine3, provider3 = _engine(
        workspace,
        [_write_turn("third.txt", "x"), AssistantTurn(text="ok", finish_reason="stop")],
        verdict=["allow"],
        audit=audit,
    )
    events = asyncio.run(_turn(engine3))
    kinds = [e.type.value for e in events]
    check("an unavailable reviewer fails closed to approval", "permission_required" in kinds, str(kinds))
    check("the unavailable-reviewer write did not run", not target3.exists())
    check("the unavailable reviewer was never asked a question", provider3.reviewer_calls == 0)
    fallback = [
        r for r in audit.list(limit=50, session_id="phase11-probe")
        if r["stage"] == "review" and '"degraded": true' in (r["result_preview"] or "")
    ]
    check("the degradation is visible in the audit", bool(fallback))

    # -- 4: batch-delete threshold, and the hard floor still first -----------------------------
    # Symbolic: the probe checks that *a* bulk delete is escalated, not what the default is (it
    # used to bake in 11, which Track G · G2 ③'s move to 50 exposed).
    from coworker.recovery import DEFAULT_BATCH_DELETE_THRESHOLD

    bulk = "rm " + " ".join(f"f{i}" for i in range(DEFAULT_BATCH_DELETE_THRESHOLD + 1))
    decision = engine3.permissions.evaluate("run_shell", {"command": bulk}, None)
    check("a bulk delete is escalated to a confirmation",
          (not decision.allowed) and decision.needs_user and not decision.hard_floor,
          decision.reason)
    floored = engine3.permissions.evaluate("run_shell", {"command": "rm -rf /"}, None)
    check("the hard floor is still terminal (no prompt)",
          (not floored.allowed) and floored.hard_floor == "recursive_delete_protected_root"
          and not floored.needs_user,
          floored.reason)

    print("\n" + json.dumps({"passed": sum(1 for r in _REPORT if r["ok"]), "total": len(_REPORT)}))
    return 0 if all(r["ok"] for r in _REPORT) else 1


if __name__ == "__main__":
    raise SystemExit(main())

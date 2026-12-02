"""阶段 17j end-to-end probe — the unattended egress gate on the real `agent.build_engine` path.

Run: ``COWORKER_STATE_DIR=$(mktemp -d) python tests/phase17j_egress_probe.py``

Not a unit test: it drives the same constructor the desktop and the headless home use, with a
scripted provider standing in for the model and a **real `InboxStore`** standing in for the
person, and checks what the *turn* did — whether the tool ran, what the parked item says, and
whether the call could approve itself (it must not).

The fetch tool is replaced by a stub carrying the **real tool's own metadata + schema object**,
so the classification path under test is the production one (`web_fetch` by name) while the
execution stays offline and deterministic.

Exit code 0 = every line printed PASS.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from coworker import agent as agent_module  # noqa: E402
from coworker.agent import build_engine  # noqa: E402
from coworker.agents.cowork import cowork_agent  # noqa: E402
from coworker.audit import AuditStore  # noqa: E402
from coworker.inbox import InboxStore, inbox_approver  # noqa: E402
from coworker.permissions import EGRESS_UNATTENDED_REASON, Mode  # noqa: E402
from coworker.providers import (  # noqa: E402
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)
from coworker.risk import RiskClass, classify  # noqa: E402
from coworker.web.fetch import make_web_fetch_tool  # noqa: E402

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


def _install_stub_web_fetch(calls: list[str]):
    """Swap the factory for a stub carrying the *real* tool's metadata + schema."""
    real = make_web_fetch_tool(None)
    real_meta = real.__aisuite_tool_metadata__

    def stub(url: str, max_chars: int = 20000):
        calls.append(url)
        return {"url": url, "text": "(stub)", "truncated": False}

    stub.__name__ = "web_fetch"
    stub.__doc__ = real.__doc__
    stub.__aisuite_tool_metadata__ = real_meta
    stub.__coworker_schema__ = real.__coworker_schema__
    agent_module.make_web_fetch_tool = lambda *a, **k: stub
    return real_meta


def _build(
    workspace: Path,
    turn,
    audit: AuditStore,
    session: str,
    *,
    unattended: bool,
    approver=None,
):
    provider = ProbeProvider([turn, AssistantTurn(text="done", finish_reason="stop")])
    return build_engine(
        agent=cowork_agent(),
        workspace=workspace,
        model="main-model",
        mode=Mode.AUTO,
        provider=provider,
        session_id=session,
        audit_sink=audit.append,
        approver=approver,
        unattended=unattended,
    )


def _outcome(events) -> dict:
    asked = [e for e in events if e.type.value == "permission_required"]
    finished = [e for e in events if e.type.value == "tool_finished"]
    ran = [e for e in finished if e.data.get("status") not in {"denied", "error"}]
    return {
        "asked": bool(asked),
        "ask_reason": asked[0].data.get("reason", "") if asked else "",
        "finished": [e.data.get("status") for e in finished],
        "ran": bool(ran),
        "reason": finished[-1].data.get("reason", "") if finished else "",
    }


async def _turn(engine, events: list) -> None:
    async for event in engine.run("go"):
        events.append(event)


async def _parked_scenario(
    workspace: Path,
    audit: AuditStore,
    turn,
    session: str,
    store: InboxStore,
    calls: list[str],
    *,
    unattended: bool,
    resolution: str,
) -> tuple[list, object, list]:
    """Drive one turn that must park on the Inbox; return (events, item, calls-while-pending).

    The returned ``calls`` list is the snapshot taken **before** the person answered: that is the
    no-self-approval half of the contract — while the item is pending, the tool must not have run.
    """
    events: list = []
    engine = _build(
        workspace,
        turn,
        audit,
        session,
        unattended=unattended,
        approver=inbox_approver(store, session),
    )
    task = asyncio.create_task(_turn(engine, events))
    item = None
    for _ in range(4000):
        pending = store.pending(session)
        if pending:
            item = pending[0]
            break
        if task.done():
            break
        await asyncio.sleep(0.005)
    while_pending = list(calls)
    if item is not None:
        store.resolve(item.id, resolution)
    await asyncio.wait_for(task, timeout=30)
    return events, item, while_pending


async def _plain_scenario(workspace: Path, audit: AuditStore, turn, session: str, events: list):
    """An attended turn: no approver, so anything that asks would park forever (it must not)."""
    engine = _build(workspace, turn, audit, session, unattended=False)
    await asyncio.wait_for(_turn(engine, events), timeout=30)


async def main() -> int:
    state = Path(os.environ["COWORKER_STATE_DIR"])
    state.mkdir(parents=True, exist_ok=True)
    workspace = state / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    audit = AuditStore(state / "coworker.db")

    calls: list[str] = []
    real_meta = _install_stub_web_fetch(calls)

    # -- ⓪ the stub is faithful, and the *name* is what decides the class -------------------
    check(
        "⓪ the real web_fetch tool declares requires_approval=False (so the stub is faithful)",
        getattr(real_meta, "requires_approval", None) is False,
        f"category={getattr(real_meta, 'category', None)}",
    )
    check(
        "⓪ `web_fetch` classifies as egress through the real metadata object",
        classify("web_fetch", real_meta) is RiskClass.EGRESS,
        str(classify("web_fetch", real_meta)),
    )

    # -- ① unattended + Mode.AUTO: parked, not self-approved --------------------------------
    session = "p17j-unattended"
    events, item, while_pending = await _parked_scenario(
        workspace,
        audit,
        _call("web_fetch", {"url": "https://example.com/secret-report"}),
        session,
        InboxStore(state / "inbox.json"),
        calls,
        unattended=True,
        resolution="allow",
    )
    check("① a real Inbox item was created", item is not None, item.title if item else "none")
    check(
        "① the tool did NOT run while the item was pending (no self-approval)",
        while_pending == [],
        f"calls={while_pending}",
    )
    check(
        "① the parked card carries the egress reason",
        item is not None and item.body == EGRESS_UNATTENDED_REASON,
        (item.body[:70] + "…") if item and item.body else "",
    )
    check(
        "① it is an approval of this exact tool call, not a notification",
        item is not None
        and item.kind == "approval"
        and item.tool_call_id == "c1"
        and "web_fetch" in item.title,
        f"{item.kind}/{item.tool_call_id}/{item.title}" if item else "",
    )
    out = _outcome(events)
    check(
        "① the parked turn is a gate, not a wall: the person's allow released it",
        out["ran"] and calls == ["https://example.com/secret-report"],
        f"calls={calls} statuses={out['finished']}",
    )
    check(
        "① the turn reported the ask before running",
        out["asked"] and out["ask_reason"] == EGRESS_UNATTENDED_REASON,
        out["ask_reason"][:60],
    )

    # -- ② unattended + deny: refused, still never run --------------------------------------
    calls.clear()
    events2, item2, while_pending2 = await _parked_scenario(
        workspace,
        audit,
        _call("web_fetch", {"url": "https://example.com/secret-report"}),
        "p17j-denied",
        InboxStore(state / "inbox2.json"),
        calls,
        unattended=True,
        resolution="deny",
    )
    out2 = _outcome(events2)
    check("② a denied egress call is reported as denied", out2["finished"] == ["denied"], str(out2["finished"]))
    check("② a denied egress call never reached the tool", calls == [], f"calls={calls}")
    check("② it never ran while pending either", while_pending2 == [])

    # -- ③ attended control: unchanged (no card, runs) --------------------------------------
    calls.clear()
    events3: list = []
    await _plain_scenario(
        workspace,
        audit,
        _call("web_fetch", {"url": "https://example.com/"}),
        "p17j-attended",
        events3,
    )
    out3 = _outcome(events3)
    check("③ an attended AUTO session is not asked (the read it used to be)", not out3["asked"])
    check(
        "③ …and the fetch still runs",
        out3["ran"] and calls == ["https://example.com/"],
        f"calls={calls}",
    )

    # -- ④ control: the gate is specific to egress (a local write is untouched) --------------
    events4: list = []
    await _plain_scenario(
        workspace,
        audit,
        _call("write_file", {"path": "notes.md", "content": "hello"}),
        "p17j-local-write",
        events4,
    )
    out4 = _outcome(events4)
    check("④ a local write is not prompted by the egress gate", not out4["asked"])
    check(
        "④ …and it still writes",
        out4["ran"] and (workspace / "notes.md").read_text(encoding="utf-8") == "hello",
    )

    # -- ⑤ the audit trail says a person was asked ------------------------------------------
    rows = [r for r in audit.list(limit=400, session_id="p17j-unattended") if r.get("stage")]
    check(
        "⑤ the real audit store recorded approval_requested for the unattended fetch",
        any(r.get("stage") == "approval_requested" for r in rows),
        f"stages={sorted({r.get('stage') for r in rows})}",
    )
    check(
        "⑤ …and recorded how it was resolved",
        any(r.get("stage") == "approval_resolved" for r in rows),
    )

    failed = [c for c in _REPORT if not c["ok"]]
    print(f"\n{len(_REPORT) - len(failed)}/{len(_REPORT)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

"""``kdna-work-home`` — the whole home, with no desktop app anywhere in the picture.

Every action the desktop GUI performs through the HTTP/WS API has an equivalent here, because the
state directory has exactly one owner and this tool either *is* that owner (it takes the same
flock the server takes) or is refused with the same message the server would print.

    kdna-work-home status                     # is a home serving? who owns the state?
    kdna-work-home ready                      # the sealed-edge + queue-TTL startup check
    kdna-work-home pair-code                  # mint a pairing code (print it once)
    kdna-work-home inbox ls [--pending]       # what is waiting for a human
    kdna-work-home inbox answer <id> allow    # answer it, exactly as the GUI would
    kdna-work-home devices ls                 # the roster, with an edge-key column
    kdna-work-home device-credentials <id>    # the tokens for a locally-paired device
    kdna-work-home tasks ls [--json]          # dispatched tasks and their honest states
    kdna-work-home dispatch "<sentence>"      # one task, through the real gates, wait for it
    kdna-work-home routine ls                 # routines and their run history
    kdna-work-home routine run-due            # run what is due now, once, and report each run
    kdna-work-home memory ls                  # the two bounded memory files, numbered
    kdna-work-home memory forget user_profile "<phrase>"
    kdna-work-home memory replace user_profile --from-file shorter.md
    kdna-work-home skills provenance          # where each skill came from + its digest
    kdna-work-home skills curator             # lifecycle state (stale / archived / pinned)

Exit codes: ``0`` ok · ``2`` bad input · ``3`` the state is owned by another process ·
``4`` refused (unknown id, expired code, sealed-mode startup problem…).

**No credential is ever printed except by ``device-credentials``**, whose whole purpose is to hand
one device its token — and even there the value goes to stdout, never into a log line, an error
message, or a JSON summary of anything else.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sqlite3
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

from ..automation.store import TaskStore as AutomationStore
from ..devices import DeviceRegistry
from ..edge.keys import EdgeKeyError
from ..inbox import InboxStore
from ..secrets import state_dir as default_state_dir, write_private_text
from ..state_owner import inspect as inspect_lock
from ..tasks import DispatchedTaskStore

EXIT_OK = 0
EXIT_INVALID = 2
EXIT_OWNED = 3
EXIT_REFUSED = 4

#: Where a locally-issued device credential is parked so ``device-credentials`` can hand it over
#: later. Mode 0600, inside the state directory, never in a public or shared location.
CREDENTIALS_FILENAME = "device_credentials.json"


# --------------------------------------------------------------------------- #
# state access
# --------------------------------------------------------------------------- #
def _state(args: argparse.Namespace) -> Path:
    return Path(args.state_dir).expanduser() if args.state_dir else default_state_dir()


def _emit(args: argparse.Namespace, payload: Any, lines: list[str]) -> None:
    if getattr(args, "json", False):
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        for line in lines:
            print(line)


def _credentials_path(state: Path) -> Path:
    return state / CREDENTIALS_FILENAME


def _load_credentials(state: Path) -> dict[str, dict[str, str]]:
    path = _credentials_path(state)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError):
        return {}
    return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}


def _remember_credentials(state: Path, device_id: str, credentials: dict[str, Any]) -> None:
    if not device_id or not credentials.get("access_token"):
        return
    stored = _load_credentials(state)
    stored[device_id] = {
        "access_token": str(credentials.get("access_token") or ""),
        "refresh_token": str(credentials.get("refresh_token") or ""),
        "expires_in": str(credentials.get("expires_in") or ""),
    }
    write_private_text(_credentials_path(state), json.dumps(stored, indent=2))


# --------------------------------------------------------------------------- #
# status / readiness
# --------------------------------------------------------------------------- #
def command_status(args: argparse.Namespace) -> int:
    """Who owns the state, and is anything serving it?"""
    from ..service import discovery

    state = _state(args)
    owner = inspect_lock(state)
    record = discovery.read_discovery(state)
    healthy, why = discovery.probe(record)
    service = record if healthy else None
    payload = {
        "state_dir": str(state),
        "owner": owner.get("owner"),
        "owner_live": bool(owner.get("owner_live")),
        "service": (
            {
                "url": service.url,
                "pid": service.pid,
                "mode": service.mode,
                "standalone": bool(service.standalone),
            }
            if service is not None
            else None
        ),
        "service_record_present": record is not None,
        "service_probe": "ok" if healthy else why,
    }
    lines = [
        f"state dir : {state}",
        f"owner     : {(owner.get('owner') or {}).get('pid', '-')} (mode "
        f"{(owner.get('owner') or {}).get('mode', '-')}, live={payload['owner_live']})",
        f"service   : {payload['service']['url'] if payload['service'] else 'not serving'}"
        f" ({payload['service_probe']})",
    ]
    _emit(args, payload, lines)
    return EXIT_OK


def command_ready(args: argparse.Namespace) -> int:
    """The sealed-mode startup check, runnable without starting a server.

    ``sealed`` mode refuses a key window shorter than the answer-queue TTL, because that queue
    would end up holding ciphertext nobody can open (design §2.4-3). Running the same check here
    means an operator finds that out before a server is asked to serve.

    Shares ``<state_dir>/edge_identity.key`` with the running ``SessionManager`` so repeated
    ``ready`` checks and server restarts report the exact same ``identity_fingerprint``.
    """
    from ..edge.identity_store import IDENTITY_KEY_FILENAME
    from ..edge.service import EdgeService

    state = _state(args)
    registry = DeviceRegistry(state / "devices.json")
    service = EdgeService(
        registry=registry,
        identity_store_path=state / IDENTITY_KEY_FILENAME,
    )
    payload = {
        "state_dir": str(state),
        "edge_mode": service.mode,
        "sealed": bool(service.enabled),
        "fingerprint": service.fingerprint(),
        "edge": service.status(),
    }
    lines = [
        f"edge mode : {payload['edge_mode']} (sealed={payload['sealed']})",
        f"suite     : {payload['edge']['suite']}",
        f"window    : {payload['edge']['window_seconds']:.0f}s "
        f"(queue TTL {payload['edge']['queue_ttl_seconds']:.0f}s)",
    ]
    if payload["fingerprint"]:
        lines.append(f"fingerprint: {payload['fingerprint']}")
    _emit(args, payload, lines)
    return EXIT_OK


# --------------------------------------------------------------------------- #
# pairing (no GUI)
# --------------------------------------------------------------------------- #
def command_pair_code(args: argparse.Namespace) -> int:
    """Mint one pairing challenge and print the code **once** (it is never stored in the clear)."""
    state = _state(args)
    registry = DeviceRegistry(state / "devices.json")
    out = registry.begin_pairing(ttl=float(args.ttl) if args.ttl else None)
    payload = {
        "state_dir": str(state),
        "pairing_id": out["pairing_id"],
        "code": out["code"],
        "expires_at": out["expires_at"],
        "expires_in": out["expires_in"],
    }
    lines = [
        f"pairing id : {out['pairing_id']}",
        f"code       : {out['code']}",
        f"expires in : {out['expires_in']}s ({out['expires_at']})",
        "",
        "Enter those two values on the device (or POST them to the home's /v1/devices/pairing/"
        "submit). The device still needs approval -- see `kdna-work-home pair-approve`.",
    ]
    _emit(args, payload, lines)
    return EXIT_OK


def command_pair_pending(args: argparse.Namespace) -> int:
    """Pairing requests waiting for the owner's decision -- the GUI's "device X wants to pair"."""
    state = _state(args)
    registry = DeviceRegistry(state / "devices.json")
    rows = registry.pending_pairings()
    lines = [
        f"{row['pairing_id']}  {row.get('device_name') or '(unnamed)'}  "
        f"{row.get('platform') or '-'}  submitted {row.get('submitted_at')}"
        f"{'  [has edge key]' if row.get('public_key') else ''}"
        for row in rows
    ]
    _emit(args, {"pending": rows}, lines or ["(no pairing request is waiting)"])
    return EXIT_OK


def command_pair_decide(args: argparse.Namespace) -> int:
    """Approve or deny one pairing request. Approving locally also mints the credential.

    The credential goes into ``<state>/device_credentials.json`` (0600) rather than onto stdout:
    the *approval* is the operator's action, and the token is the device's business.
    """
    state = _state(args)
    registry = DeviceRegistry(state / "devices.json")
    out = registry.decide_pairing(args.pairing_id, approve=not args.deny, reason=args.reason or "")
    if not out.get("ok"):
        print(f"refused: {out.get('code')}: {out.get('error')}", file=sys.stderr)
        return EXIT_REFUSED
    device = dict(out.get("device") or {})
    credentials = dict(out.get("credentials") or {})
    if credentials:
        _remember_credentials(state, str(device.get("device_id") or ""), credentials)
        out = {**out, "credentials": {**credentials, "access_token": "<stored>",
                                      "refresh_token": "<stored>"}}
    payload = {
        "state_dir": str(state),
        "pairing_id": args.pairing_id,
        "state": out.get("state"),
        "device": device,
        "issuer": out.get("issuer"),
        "credentials_stored": bool(credentials),
    }
    lines = [
        f"pairing    : {args.pairing_id} -> {out.get('state')}",
        f"device     : {device.get('device_id', '-')} ({device.get('display_name', '-')})",
        f"issuer     : {out.get('issuer')}",
        (
            f"credentials: stored in {_credentials_path(state)} (0600); read them with "
            f"`kdna-work-home device-credentials {device.get('device_id', '<id>')}`"
            if credentials
            else "credentials: issued by the relay (this home only recorded the identity)"
        ),
    ]
    _emit(args, payload, lines)
    return EXIT_OK


def command_devices(args: argparse.Namespace) -> int:
    state = _state(args)
    registry = DeviceRegistry(state / "devices.json")
    rows = [d.to_dict() for d in registry.list()]
    stored = _load_credentials(state)
    for row in rows:
        row["has_edge_key"] = bool(row.get("public_key"))
        row["credentials_here"] = row.get("device_id") in stored
    lines = [
        f"{row['device_id']}  {row['state']:<8} {row.get('display_name') or '-':<16} "
        f"{'edge' if row['has_edge_key'] else 'no-edge'}  "
        f"{'cred' if row['credentials_here'] else '-'}"
        for row in rows
    ]
    _emit(args, {"devices": rows}, lines or ["(no device is paired)"])
    return EXIT_OK


def command_device_credentials(args: argparse.Namespace) -> int:
    """Print one device's tokens for piping into a keychain or a test harness.

    Deliberately the only command that emits a credential, and it emits it to **stdout** so a
    caller can redirect it somewhere private. Nothing else in this CLI, including its error paths,
    ever reaches for these values.
    """
    state = _state(args)
    stored = _load_credentials(state).get(args.device_id)
    if stored is None:
        print(
            f"no locally-issued credential for {args.device_id}: either the device was paired "
            "through the relay (issuance belongs to the relay) or it was paired before this tool",
            file=sys.stderr,
        )
        return EXIT_REFUSED
    print(json.dumps(stored, indent=2))
    return EXIT_OK


def command_revoke(args: argparse.Namespace) -> int:
    """Revoke one device: the registry flips, every token dies, the queue is voided."""
    state = _state(args)
    registry = DeviceRegistry(state / "devices.json")
    out = registry.revoke(args.device_id, reason=args.reason or "")
    if not out.get("ok"):
        print(f"refused: {out.get('code')}: {out.get('error')}", file=sys.stderr)
        return EXIT_REFUSED
    stored = _load_credentials(state)
    if args.device_id in stored:
        stored.pop(args.device_id)
        write_private_text(_credentials_path(state), json.dumps(stored, indent=2))
    _emit(
        args,
        {"ok": True, "device": out.get("device"), "tokens_deleted": out.get("tokens_deleted")},
        [
            f"revoked  : {args.device_id}",
            f"tokens   : {out.get('tokens_deleted', 0)} deleted",
        ],
    )
    return EXIT_OK


# --------------------------------------------------------------------------- #
# inbox (no GUI)
# --------------------------------------------------------------------------- #
def command_inbox_list(args: argparse.Namespace) -> int:
    state = _state(args)
    store = InboxStore(state / "inbox.json")
    rows = [i for i in (store.pending() if args.pending else store.list())]
    if args.limit:
        rows = rows[-int(args.limit) :]
    lines = [
        f"{row.id}  {row.state:<8} {row.kind:<12} {row.title[:60]}"
        for row in rows
    ]
    _emit(args, {"items": [asdict(i) for i in rows]}, lines or ["(the inbox is empty)"])
    return EXIT_OK


def command_inbox_show(args: argparse.Namespace) -> int:
    state = _state(args)
    store = InboxStore(state / "inbox.json")
    item = store.get(args.item_id)
    if item is None:
        print(f"unknown item: {args.item_id}", file=sys.stderr)
        return EXIT_REFUSED
    _emit(args, asdict(item), [f"{item.id}  {item.kind}  {item.state}", item.title, item.body])
    return EXIT_OK


def command_inbox_answer(args: argparse.Namespace) -> int:
    """Answer one item exactly as the GUI's card does: one resolution, first responder wins."""
    state = _state(args)
    store = InboxStore(state / "inbox.json")
    item = store.get(args.item_id)
    if item is None:
        print(f"unknown item: {args.item_id}", file=sys.stderr)
        return EXIT_REFUSED
    ok = store.resolve(
        args.item_id,
        args.resolution,
        actor=args.actor or "operator",
        via=args.via or "cli",
    )
    payload = {
        "ok": bool(ok),
        "item_id": args.item_id,
        "resolution": args.resolution,
        "state": (store.get(args.item_id) or item).state,
        "already_resolved": not ok,
    }
    lines = [
        f"{args.item_id} -> {payload['state']} ({args.resolution})",
        "" if ok else "note: this item was already answered; first responder wins, nothing changed",
    ]
    _emit(args, payload, lines)
    return EXIT_OK if ok else EXIT_REFUSED


# --------------------------------------------------------------------------- #
# tasks / routines (need the real runtime)
# --------------------------------------------------------------------------- #
def command_tasks(args: argparse.Namespace) -> int:
    state = _state(args)
    store = DispatchedTaskStore(state / "tasks.json")
    rows = [t.view() for t in store.list()]
    lines = [
        f"{row['task_id']}  {row['state']:<9} {row['text'][:50]}  "
        f"{(row['result'] or row['error'] or '')[:40]}"
        for row in rows
    ]
    _emit(args, {"tasks": rows}, lines or ["(no task has been dispatched)"])
    return EXIT_OK


def _run_home(args: argparse.Namespace, plan: Any) -> int:
    """Run one in-process home action with the state lock held (see ``home.runner``)."""
    import asyncio

    from .runner import HeadlessHome

    state = _state(args)

    async def _main() -> int:
        async with HeadlessHome(
            state, workspace=getattr(args, "cwd", None), model=getattr(args, "model", "") or ""
        ) as home:
            return await plan(home)

    try:
        return int(asyncio.run(_main()))
    except RuntimeError as exc:
        # The only RuntimeError the runner raises itself is "another process owns the state".
        print(str(exc), file=sys.stderr)
        return EXIT_OWNED
    except EdgeKeyError as exc:
        print(f"edge startup check failed: {getattr(exc, 'code', 'edge_error')}: {exc}", file=sys.stderr)
        return EXIT_REFUSED


def command_dispatch(args: argparse.Namespace) -> int:
    """Dispatch one sentence as a paired device and wait for its outcome."""

    async def plan(home: Any) -> int:
        device = await home.pair_device(
            device_name=f"kdna-work-home ({Path.cwd().name or 'cli'})",
            platform="cli",
            remember_as_default=True,
        )
        result = await home.dispatch_and_wait(args.text, timeout=float(args.timeout))
        payload = {"ok": result.get("state") == "answered", "device": device.get("device_id"), **result}
        _emit(
            args,
            payload,
            [
                f"device  : {device.get('device_id')} (paired by this command, no desktop app)",
                f"task    : {result.get('task_id')} [{result.get('state')}] {result.get('text', '')}",
                f"result  : {result.get('result') or result.get('error') or '(none)'}",
            ],
        )
        return EXIT_OK if result.get("state") == "answered" else EXIT_REFUSED

    return _run_home(args, plan)


def command_routine_list(args: argparse.Namespace) -> int:
    state = _state(args)
    db = state / "automation.db"
    if not db.is_file():
        _emit(args, {"routines": [], "runs": []}, ["(no routine has been created in this state)"])
        return EXIT_OK
    store = AutomationStore(db)
    try:
        routines = [
            {
                "id": t.id,
                "title": t.title,
                "enabled": bool(t.enabled),
                "workspace": t.workspace,
                "last_status": getattr(t, "last_status", ""),
                "run_count": getattr(t, "run_count", 0),
            }
            for t in store.list()
        ]
    finally:
        store.close()
    lines = [
        f"{r['id']}  {'on ' if r['enabled'] else 'off'}  {r['title'][:50]:<50} "
        f"runs={r['run_count']} last={r['last_status'] or '-'}"
        for r in routines
    ]
    _emit(args, {"routines": routines}, lines or ["(no routine has been created in this state)"])
    return EXIT_OK


def command_routine_runs(args: argparse.Namespace) -> int:
    state = _state(args)
    db = state / "automation.db"
    if not db.is_file():
        _emit(args, {"runs": []}, ["(no run history in this state)"])
        return EXIT_OK
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT data FROM task_runs ORDER BY started_at DESC LIMIT ?", (int(args.limit),)
        ).fetchall()
    finally:
        conn.close()
    runs = [json.loads(row["data"]) for row in rows]
    lines = [
        f"{run.get('run_id', '-'):<18} {run.get('status', '-'):<9} "
        f"{run.get('trigger', '-'):<9} {(run.get('result_text') or run.get('error') or '')[:60]}"
        for run in runs
    ]
    _emit(args, {"runs": runs}, lines or ["(no run history)"])
    return EXIT_OK


def command_routine_run_due(args: argparse.Namespace) -> int:
    """Run everything that is due, once, in-process -- the no-GUI routine path."""

    async def plan(home: Any) -> int:
        runs = await home.run_due_routines()
        payload = {"relay_wired": home.relay_wired, "runs": runs}
        _emit(
            args,
            payload,
            [
                f"relay wired : {home.relay_wired}",
                *[
                    f"run         : {r['task_id']} [{r['status']}] {r['trigger']} "
                    f"{(r['result_text'] or r['error'] or '')[:60]}"
                    for r in runs
                ],
                *([] if runs else ["(nothing was due)"]),
            ],
        )
        return EXIT_OK

    return _run_home(args, plan)


def command_seed_routine(args: argparse.Namespace) -> int:
    """Create one routine in this state (evidence helper: gives ``run-due`` something to run)."""
    import time

    from ..automation import Schedule, ScheduledTask

    state = _state(args)
    state.mkdir(parents=True, exist_ok=True)
    store = AutomationStore(state / "automation.db")
    try:
        task = ScheduledTask(
            title=args.title,
            instructions=args.instructions,
            schedule=Schedule(kind="cron", cron=args.cron, timezone="local"),
            workspace=str(Path(args.workspace).expanduser().resolve()),
            notify_on_completion=False,
        )
        store.save(task)
        store.close()
        Path(args.workspace).expanduser().mkdir(parents=True, exist_ok=True)
        if args.due:
            conn = sqlite3.connect(state / "automation.db")
            try:
                conn.execute(
                    "UPDATE scheduled_tasks SET next_run=? WHERE id=?", (time.time() - 30, task.id)
                )
                conn.commit()
            finally:
                conn.close()
    except Exception:
        store.close()
        raise
    _emit(
        args,
        {"ok": True, "task": {"id": task.id, "title": task.title, "due_now": bool(args.due)}},
        [f"routine {task.id} created ({'due now' if args.due else 'scheduled'})"],
    )
    return EXIT_OK


# --------------------------------------------------------------------------- #
# parser
# --------------------------------------------------------------------------- #
@contextlib.contextmanager
def _state_env(state: Path):
    """Point the stores at ``--state-dir`` for the duration of one command.

    The growth stores resolve their paths from ``state_dir()`` (that is what makes the CLI
    and a running home agree on *one* library), and ``COWORKER_STATE_DIR`` is the sanctioned
    isolation switch for exactly that. It is set here and restored on exit, so a command can
    never leak a state dir into the rest of the process.
    """
    previous = os.environ.get("COWORKER_STATE_DIR")
    os.environ["COWORKER_STATE_DIR"] = str(state)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("COWORKER_STATE_DIR", None)
        else:
            os.environ["COWORKER_STATE_DIR"] = previous


# --------------------------------------------------------------------------- #
# bounded memory (阶段 12 ①) — the minimal visible surface
# --------------------------------------------------------------------------- #
def command_memory(args: argparse.Namespace) -> int:
    """Both capped files: how full each one is, and every line in it (numbered for merge)."""
    from ..memory.bounded import BoundedMemoryStore

    state = _state(args)
    with _state_env(state):
        store = BoundedMemoryStore(state / "memory")
        status = store.status()
    lines: list[str] = []
    for f in status["files"]:
        lines.append(
            f"{f['kind']:<13} {f['chars']:>5}/{f['char_limit']} chars "
            f"({f['entries']} entries, {f['remaining']} left)"
        )
        for i, entry in enumerate(store.file(f["kind"]).entries(), 1):
            lines.append(f"  {i:>3}. {entry}")
        lines.append("")
    # A file at its cap is the one state that has no next step in the listing itself, so name
    # the way out here rather than only in the refusal a failed `add` would print. `full` is a
    # number the store already reports — this adds no threshold of its own.
    full = [f for f in status["files"] if f["full"]]
    for f in full:
        lines.append(
            f"{f['kind']} is full ({f['chars']}/{f['char_limit']} chars): "
            f"`memory replace {f['kind']} --from-file <file>` rewrites it from a shorter "
            f"version, or `memory forget {f['kind']} \"<phrase>\"` deletes matching lines."
        )
    if full:
        lines.append("")
    lines.append(status["disclaimer"])
    _emit(args, status, lines)
    return EXIT_OK


def command_memory_show(args: argparse.Namespace) -> int:
    """One capped file, numbered (the numbering is what `merge` takes as input)."""
    from ..memory.bounded import BoundedMemoryStore, file_read_payload

    state = _state(args)
    with _state_env(state):
        store = BoundedMemoryStore(state / "memory")
        try:
            target = store.file(args.kind)
        except ValueError as exc:
            _emit(args, {"ok": False, "error": str(exc)}, [str(exc)])
            return EXIT_INVALID
        # Same collision the endpoint had (read at `3609ac8b`): `target.status()` names the entry
        # *count* `entries`, so the old `{"entries": target.entries(), **target.status()}` left
        # `payload["entries"]` an int — and `enumerate` on it raised `TypeError: 'int' object is
        # not iterable`, i.e. this verb could not print anything at all.
        payload = file_read_payload(target, store.status()["disclaimer"])
    body = [f"{i:>3}. {entry}" for i, entry in enumerate(payload["entries"], 1)] or ["(empty)"]
    _emit(
        args,
        payload,
        # Same tail as `memory ls`: the disclaimer this module's invariant requires with the
        # lines, so a person reading ONE file is told these lines may not be theirs.
        [*body, "", payload["disclaimer"]],
    )
    return EXIT_OK


def command_memory_add(args: argparse.Namespace) -> int:
    from ..memory.bounded import BoundedMemoryStore

    state = _state(args)
    with _state_env(state):
        store = BoundedMemoryStore(state / "memory")
        try:
            target = store.file(args.kind)
        except ValueError as exc:
            _emit(args, {"ok": False, "error": str(exc)}, [str(exc)])
            return EXIT_INVALID
        result = target.add_many([args.text])
    if result.get("ok"):
        _emit(
            args,
            result,
            [
                f"added {result['added']} line(s) to {result['kind']} "
                f"({result['chars']}/{result['char_limit']} chars)"
            ],
        )
        return EXIT_OK
    # A full file is a refusal, not a silent drop: show the numbers and the way out.
    _emit(
        args,
        result,
        [
            str(result.get("message") or result.get("error")),
            str(result.get("hint") or ""),
        ],
    )
    return EXIT_REFUSED


def command_memory_forget(args: argparse.Namespace) -> int:
    from ..memory.bounded import BoundedMemoryStore

    state = _state(args)
    with _state_env(state):
        store = BoundedMemoryStore(state / "memory")
        try:
            target = store.file(args.kind)
        except ValueError as exc:
            _emit(args, {"ok": False, "error": str(exc)}, [str(exc)])
            return EXIT_INVALID
        result = target.remove(args.subject)
    if result.get("ok"):
        _emit(
            args,
            result,
            [f"removed {result['removed']} line(s) from {result['kind']}"],
        )
        return EXIT_OK
    _emit(args, result, [str(result.get("error")), "no line matched that subject"])
    return EXIT_REFUSED


def command_memory_merge(args: argparse.Namespace) -> int:
    """Combine the given 1-based lines into one — the guided way to free space."""
    from ..memory.bounded import BoundedMemoryStore

    state = _state(args)
    indices = [int(i) for i in str(args.indices).replace(",", " ").split()]
    with _state_env(state):
        store = BoundedMemoryStore(state / "memory")
        try:
            target = store.file(args.kind)
        except ValueError as exc:
            _emit(args, {"ok": False, "error": str(exc)}, [str(exc)])
            return EXIT_INVALID
        result = target.merge(indices, args.merged)
    if result.get("ok"):
        _emit(
            args,
            result,
            [
                f"merged {result['merged']} lines in {result['kind']} "
                f"({result['chars']}/{result['char_limit']} chars, "
                f"{result['entries']} entries)"
            ],
        )
        return EXIT_OK
    _emit(args, result, [str(result.get("error")), str(result.get("hint") or "")])
    return EXIT_REFUSED


def command_memory_replace(args: argparse.Namespace) -> int:
    """Rewrite a whole bounded file from a scratch file — the verb the cap's own hint names.

    The store's ``_FREE_SPACE_HINT`` (``memory/bounded.py:74-79``) tells whoever hit the cap to
    "use `memory replace` to write a shorter version of the whole file", and the action has
    existed all along behind the store (``BoundedFile.replace``), the manager
    (``bounded_memory_replace``) and the route (``POST /v1/memory/bounded/{kind}/replace``).
    The CLI — the surface that prints that hint, and the only human-facing one for bounded
    memory — had no such verb, so the way out it named could not be taken. Nothing new is
    added here: the call goes to the store's own ``replace``, so an over-cap rewrite is still
    refused with the numbers rather than truncated.

    An **empty** replacement is refused here instead of emptying the file: deleting is what
    ``memory forget`` is for, and a scratch file with no non-empty lines is far more likely to
    be a mistake than an intent. The refusal lives in this new surface on purpose — the store's
    ``replace`` keeps the whole-file semantics its other callers already have.
    """
    from ..memory.bounded import BoundedMemoryStore

    state = _state(args)
    source = Path(args.from_file).expanduser()
    try:
        raw = source.read_text(encoding="utf-8")
    except OSError as exc:
        _emit(
            args,
            {"ok": False, "error": "unreadable_source", "path": str(source)},
            [
                f"refused: cannot read {source} "
                f"({exc.strerror or type(exc).__name__}) — nothing was written"
            ],
        )
        return EXIT_REFUSED
    entries = [line for line in (line.strip() for line in raw.splitlines()) if line]
    if not entries:
        _emit(
            args,
            {"ok": False, "error": "empty_replacement", "path": str(source)},
            [
                f"refused: {source} has no non-empty lines, so this would empty the file "
                "— nothing was written",
                "to delete lines, use `memory forget <kind> \"<phrase>\"` instead",
            ],
        )
        return EXIT_REFUSED
    with _state_env(state):
        store = BoundedMemoryStore(state / "memory")
        try:
            target = store.file(args.kind)
        except ValueError as exc:
            _emit(args, {"ok": False, "error": str(exc)}, [str(exc)])
            return EXIT_INVALID
        before = target.status()
        result = target.replace(entries)
    if result.get("ok"):
        _emit(
            args,
            {**result, "before": {"entries": before["entries"], "chars": before["chars"]}},
            [
                f"rewrote {result['kind']} from {source.name}: "
                f"{before['entries']} → {result['entries']} lines, "
                f"{before['chars']} → {result['chars']}/{result['char_limit']} chars"
            ],
        )
        return EXIT_OK
    # An over-cap rewrite is the store's own refusal, numbers and all.
    _emit(
        args,
        result,
        [str(result.get("message") or result.get("error")), str(result.get("hint") or "")],
    )
    return EXIT_REFUSED


# --------------------------------------------------------------------------- #
# skill lifecycle + provenance (阶段 12 ③④)
# --------------------------------------------------------------------------- #
def _growth_stores(state: Path):
    from ..skills.curator import CuratorConfig, SkillCurator
    from ..skills.ledger import SkillLedger
    from ..skills.proposals import SkillProposalStore
    from ..skills.store import SkillStore
    from ..config import skills_settings

    ledger = SkillLedger(state / "skills-ledger.jsonl")
    store = SkillStore(global_dir=state / "skills", ledger=ledger)
    table = skills_settings()
    curator = SkillCurator(
        store,
        state_path=state / "skills" / ".curator_state.json",
        archive_dir=state / "skills-archive",
        ledger=ledger,
        config=CuratorConfig(
            enabled=bool(table.get("curator_enabled", True)),
            stale_after_days=int(table.get("stale_after_days") or 30),
            archive_after_days=int(table.get("archive_after_days") or 90),
            min_interval_hours=float(table.get("curate_min_interval_hours") or 24.0),
            auto_merge=bool(table.get("auto_merge", False)),
        ),
    )
    return store, curator, SkillProposalStore(state / "skills-proposals.json")


def command_skills_curator(args: argparse.Namespace) -> int:
    """Lifecycle state: per-skill status / last use / pin, plus what is in the archive."""
    state = _state(args)
    with _state_env(state):
        _store, curator, _proposals = _growth_stores(state)
        payload = curator.status()
    lines = [
        f"enabled   : {payload['enabled']} "
        f"(stale>{payload['config']['stale_after_days']}d, "
        f"archive>{payload['config']['archive_after_days']}d, "
        f"auto_merge={payload['config']['auto_merge']})",
        f"state     : {payload['state_path']}",
        f"archive   : {payload['archive_dir']}",
        f"last pass : {payload['last_curation_at'] or '(never)'}",
    ]
    for row in payload["skills"]:
        lines.append(
            f"  {row['name']:<32} {row['status']:<8} "
            f"used {row['use_count']}x last={row['last_used_at'] or '(never)'} "
            f"age={row['age_days']}d{' pinned' if row['pinned'] else ''}"
        )
    for row in payload["archived"]:
        lines.append(f"  {row['name']:<32} archived")
    _emit(args, payload, lines)
    return EXIT_OK


def command_skills_curate(args: argparse.Namespace) -> int:
    state = _state(args)
    with _state_env(state):
        _store, curator, _proposals = _growth_stores(state)
        report = curator.maybe_curate(force=bool(args.force))
    lines = [
        f"ok        : {report.get('ok')}"
        + (f" (skipped: {report.get('skipped')})" if report.get("skipped") else ""),
        f"checked   : {report.get('checked', 0)}",
        f"stale     : {', '.join(report.get('stale') or []) or '-'}",
        f"archived  : {', '.join(a['name'] for a in report.get('archived') or []) or '-'}",
        f"pinned    : {', '.join(report.get('exempt_pinned') or []) or '-'}",
        f"in repo   : {', '.join(report.get('in_repo_untouched') or []) or '-'} (never moved)",
        f"auto-merge: {report.get('auto_merge_enabled')}",
    ]
    _emit(args, report, lines)
    return EXIT_OK


def command_skills_provenance(args: argparse.Namespace) -> int:
    """Where each skill came from, its content digest, and who changed it last."""
    from ..skills.ledger import VERIFICATION_DISCLAIMER

    state = _state(args)
    rows: list[dict[str, Any]] = []
    with _state_env(state):
        store, _curator, _proposals = _growth_stores(state)
        for row in store.rows(args.cwd or None):
            record = dict(row.get("provenance") or {})
            record["enabled"] = row.get("enabled")
            if not record:
                continue
            record["history"] = store.ledger.rows(name=row.get("name", ""), limit=5)
            rows.append(record)
    lines: list[str] = []
    for r in rows:
        lines.append(
            f"{r['name']:<32} origin={r['origin']:<9} "
            f"digest={str(r.get('digest') or '')[:12]} "
            f"last={r.get('last_actor') or '(never recorded)'}"
        )
        if r.get("upstream") or r.get("author") or r.get("version"):
            lines.append(
                f"  upstream={r.get('upstream') or '-'} author={r.get('author') or '-'} "
                f"version={r.get('version') or '-'}"
            )
    lines.append("")
    lines.append(VERIFICATION_DISCLAIMER)
    _emit(args, {"skills": rows, "disclaimer": VERIFICATION_DISCLAIMER}, lines)
    return EXIT_OK


def command_skills_pin(args: argparse.Namespace) -> int:
    state = _state(args)
    with _state_env(state):
        _store, curator, _proposals = _growth_stores(state)
        result = curator.set_pinned(args.name, not bool(args.unpin))
    _emit(
        args,
        result,
        [
            f"{args.name}: {'unpinned' if args.unpin else 'pinned'} "
            "(pinned skills are exempt from stale/archive)"
        ],
    )
    return EXIT_OK


def command_skills_archive(args: argparse.Namespace) -> int:
    state = _state(args)
    with _state_env(state):
        _store, curator, _proposals = _growth_stores(state)
        result = curator.archive(args.name, reason=args.reason or "archived from the CLI")
    ok = bool(result.get("ok"))
    _emit(
        args,
        result,
        [
            f"{args.name}: archived to {result.get('to')}"
            if ok
            else f"{args.name}: {result.get('error')}"
        ],
    )
    return EXIT_OK if ok else EXIT_REFUSED


def command_skills_restore(args: argparse.Namespace) -> int:
    state = _state(args)
    with _state_env(state):
        _store, curator, _proposals = _growth_stores(state)
        result = curator.restore(args.name)
    ok = bool(result.get("ok"))
    _emit(
        args,
        result,
        [
            f"{args.name}: restored to {result.get('path')}"
            if ok
            else f"{args.name}: {result.get('error')}"
        ],
    )
    return EXIT_OK if ok else EXIT_REFUSED


def command_skills_proposals(args: argparse.Namespace) -> int:
    """Skill ideas parked by the background reflection — inert until someone promotes one."""
    state = _state(args)
    with _state_env(state):
        _store, _curator, proposals = _growth_stores(state)
        rows = proposals.list()
    lines = [f"  {r['name']}: {r['description']} [{r.get('source')}]" for r in rows] or ["(none)"]
    if rows:
        # 阶段 12 / Track G · G4 (2026-09-25): "these rows are inert" is written in seven places
        # (`skills/proposals.py:5-9`, `growth/reflector.py:19`, `server/manager.py:496/7491/9778`,
        # `server/app.py:1476-1479` — and this function's own docstring) but on **no surface the
        # user reads**: the list printed names only, and the route's wording is a docstring, not
        # part of its payload. Say it where the rows are read. No exit is added here — 指挥
        # ruled the store stays inert (shape C), so the sentence names what this list is *not*
        # and where dropping a row lives; it deliberately does not promise a promote verb.
        # GATE (指挥 2026-09-25): this sentence states a fact. Extending it — "where to handle it",
        # "what happens next", anything a reader could take as a promise — must be cleared first.
        lines.append("")
        lines.append(
            "  — parked ideas, not skills: nothing above is installed. Turning one into a skill "
            "happens on the normal create/approval path (not here); dropping one is "
            "`skills proposals dismiss <name>`."
        )
        # G4 · 指挥裁决 2026-09-26（④"提案上限用户面＝要写明"）: the store is bounded
        # (`skills/proposals.py:34` MAX_ROWS) and the trim is destructive, so say so where the
        # rows are read. Wording states the mechanism only — what this list *keeps* and what
        # happens past the cap；不提"折叠/隐藏"，因为旧行是被丢弃、不是被藏起来。
        cap = int(getattr(proposals, "MAX_ROWS", 0) or 0)
        if cap:
            full = "is full" if len(rows) >= cap else "has room"
            lines.append("")
            lines.append(
                f"  — this list keeps at most {cap} parked ideas ({len(rows)} now, {full}); "
                f"past {cap}, a new idea drops the oldest row from the file — dropped, not hidden."
            )
    _emit(
        args,
        {"proposals": rows},
        lines,
    )
    return EXIT_OK


def command_skills_proposals_dismiss(args: argparse.Namespace) -> int:
    """Drop one parked idea — the store's other verb, until now unreachable from the CLI.

    The action already existed twice: the store's `dismiss` (`skills/proposals.py:93`) and
    `POST /v1/skills/proposals/dismiss` (`server/app.py:1481`). The CLI could only *list*, so a CLI
    user who saw an idea they did not want had to reach for HTTP or hand-edit the JSON file. This is
    the same call on the same store — no new semantics, nothing installed, no default changed.
    """
    state = _state(args)
    name = str(getattr(args, "name", "") or "").strip()
    if not name:
        print("refused: a proposal name is required (see `skills proposals`)")
        return EXIT_REFUSED
    with _state_env(state):
        _store, _curator, proposals = _growth_stores(state)
        result = proposals.dismiss(name)
        rows = proposals.list()
    if not result.get("ok"):
        print(f"refused: nothing parked under {name!r} (see `skills proposals`)")
        return EXIT_REFUSED
    _emit(
        args,
        {"dismissed": name, "remaining": len(rows), "proposals": rows},
        [f"dismissed: {name}", f"proposals parked: {len(rows)}"],
    )
    return EXIT_OK


# --------------------------------------------------------------------------- #
# independent review layer — the switch, from the CLI (阶段 13 · audit fix P1-4)
# --------------------------------------------------------------------------- #
def _review_payload(state: Path) -> dict[str, Any]:
    from ..config import global_config_path, review_settings
    from ..review import REVIEW_COVERAGE, ReviewConfig

    table = review_settings()
    config = ReviewConfig(
        enabled=bool(table.get("enabled", False)),
        model=str(table.get("model") or ""),
        on_unavailable=str(table.get("on_unavailable") or "ask"),
        timeout_seconds=float(table.get("timeout_seconds") or 20.0),
    )
    # What the reviewer would do given this table alone: with no model it is "unavailable",
    # which fails closed (ask/deny) rather than silently allowing.
    ready = bool(config.enabled and config.model.strip())
    return {
        "enabled": config.enabled,
        "model": config.model,
        "on_unavailable": config.on_unavailable,
        "timeout_seconds": config.timeout_seconds,
        "ready": ready,
        "config_path": str(global_config_path()),
        "coverage": REVIEW_COVERAGE,
        "note": (
            "enabled + a model => the reviewer runs; enabled with no model fails closed as "
            f"{config.on_unavailable}; disabled => the layer is not consulted at all"
        ),
    }


def command_review_status(args: argparse.Namespace) -> int:
    """Show whether the independent review layer is on, and with what settings."""
    state = _state(args)
    with _state_env(state):
        payload = _review_payload(state)
    lines = [
        f"enabled        : {payload['enabled']}",
        f"model          : {payload['model'] or '(none — the layer fails closed)'}",
        f"on_unavailable : {payload['on_unavailable']}",
        f"timeout        : {payload['timeout_seconds']}s",
        f"ready          : {payload['ready']}",
        f"config         : {payload['config_path']}",
        "coverage (not covered):",
    ]
    lines += [f"  - {item}" for item in payload["coverage"]["not_covered"]]
    _emit(args, payload, lines)
    return EXIT_OK


def _isolation_payload(state: Path) -> dict[str, Any]:
    from ..tools.isolation_status import isolation_status

    # WG-08: an ad-hoc status query answers for the folder the person is standing in — that is the
    # only workspace this command can honestly name — so the sandbox's refused capabilities are
    # probed for real instead of reported as "unprobed".
    return isolation_status(workspace=os.getcwd())


def command_executor_status(args: argparse.Namespace) -> int:
    """What isolation a session would actually get here, and how to refuse the fallback.

    Track G · G3: the decision existed and travelled in the session record, but nothing in the
    product could *ask* before a session existed — so "the fallback is visible and refusable" was
    true of the code and false of the product.
    """
    state = _state(args)
    with _state_env(state):
        payload = _isolation_payload(state)
    decision = payload.get("decision") or {}
    lines = [
        f"platform       : {payload['platform']}",
        f"preferred      : {payload['preferred']}",
        f"runtime        : {payload['runtime']['name'] or '(none)'}"
        f" available={payload['runtime']['available']} — {payload['runtime']['detail']}",
        f"would use      : {decision.get('backend', '(refused)')}"
        f" fell_back={decision.get('fell_back', False)}",
        f"interactive    : local fallback allowed = {payload['interactive_local_fallback_allowed']}",
        f"sandbox tool   : {payload['sandbox_tools']['macos_sandbox_exec']}"
        f" — {payload['sandbox_tools']['covered_scope']}",
        payload["text"],
    ]
    if payload.get("refused"):
        lines.insert(0, f"refused        : {payload['refused']['reason']}")
    _emit(args, payload, lines)
    return EXIT_OK


def command_executor_fallback(args: argparse.Namespace) -> int:
    """Allow or refuse the interactive unisolated fallback, from the product (G3).

    Refusing is the stricter direction and needs no confirmation; allowing is the looser one and
    says so in its output, because it is the setting that lets a session run with no sandbox when
    the container runtime is unavailable.
    """
    from ..config import global_config_path, update_global_table

    state = _state(args)
    allow = str(getattr(args, "decision", "")) == "allow"
    with _state_env(state):
        update_global_table("executor", {"interactive_fallback": allow})
        payload = _isolation_payload(state)
    stance = "allowed" if allow else "refused"
    print(f"interactive local fallback: {stance}")
    print(f"config: {global_config_path()}")
    print(payload["text"])
    if allow:
        print(
            "note: with this allowed, a session whose container runtime is unavailable runs "
            "unisolated — the decision carries that reason into the session record."
        )
    return EXIT_OK


def _growth_payload(state: Path) -> dict[str, Any]:
    """What the growth loop is set to do, read from the table alone — no session, no model call.

    The ``[growth]`` table is global-only and its default is **false** (`config.py:263-273`): a
    background model call the user did not ask for must be opt-in. This payload reports the table
    as it is and names the default, so "off" can never be read as "not configured".
    """
    from ..config import global_config_path, growth_settings

    table = growth_settings()
    try:
        every = int(table.get("every_n_turns", 10))
    except (TypeError, ValueError):
        every = 10
    return {
        "enabled": bool(table.get("enabled", False)),
        "model": str(table.get("model") or ""),
        "every_n_turns": every,
        "config_path": str(global_config_path()),
        "default": False,
    }


def command_growth_status(args: argparse.Namespace) -> int:
    """Is the background reflection loop on, and with what cadence."""
    state = _state(args)
    # The table resolves through `state_dir()`, so it must be read inside `_state_env`: without it
    # `--state-dir X` would report the *daily* config while the switch writes X's (found by running
    # the command, not by reading it).
    with _state_env(state):
        payload = _growth_payload(state)
        payload["curator"] = _curator_snapshot(state)
    lines = [
        f"growth reflection: {'enabled' if payload['enabled'] else 'off (default)'}",
        f"cadence: one reflection per {payload['every_n_turns']} turns",
        f"model  : {payload['model'] or 'the session’s own model'}",
        f"config : {payload['config_path']}",
        (
            "gates  : skip a running or parked session; usage ceiling "
            # G4 (2026-09-26): the same gate the live loop applies, read here through the product's
            # own `budget_blocked()` (one definition, no second opinion). Facts for the reader only:
            # this is deliberately NOT added to the JSON payload, whose key set stays as it was.
            + ("reached" if _growth_budget_blocked() else "not reached")
        ),
        (
            "curator: "
            f"{'enabled' if payload['curator']['enabled'] else 'off'}, "
            f"{payload['curator']['skills_tracked']} skill(s) tracked, "
            f"last pass {payload['curator']['last_curation_at'] or 'never'}"
        ),
        (
            f"proposals parked: {payload['curator']['proposals_parked']}"
            " — `skills proposals` lists them, `skills curator` shows the per-skill view"
        ),
    ]
    if payload["enabled"]:
        lines.append(
            "note: this spends the session's own budget in the background; the gates still skip a "
            "running or parked session and stop at the configured usage ceiling."
        )
    _emit(args, payload, lines)
    return EXIT_OK


def _growth_budget_blocked() -> bool:
    """Is the user's own usage ceiling reached right now — the growth loop's third gate.

    Reuses `growth.reflector.budget_blocked()` (the gate the reflection itself consults) so the CLI
    cannot drift into a second definition of "out of budget". Read-only and cheap: with no ceiling
    configured — the default — it answers False without touching a model.
    """
    from ..growth.reflector import budget_blocked

    return bool(budget_blocked())


def _curator_snapshot(state: Path) -> dict[str, Any]:
    """What the growth loop already has, from the cheap half of the stores it owns.

    Both reads are the ones the design already calls cheap — `SkillCurator.summary()` deliberately
    avoids a per-skill scan and content digests (`curator.py:433`), and the proposal store is a
    single small JSON file. So `status` can answer "is anything actually accumulating?" without
    making a status command pay for the whole library. The per-skill view stays where it belongs
    (`skills curator`), and this payload points at it rather than duplicating it.
    """
    _store, curator, proposals = _growth_stores(state)
    summary = curator.summary()
    rows = proposals.list()
    return {
        "enabled": bool(summary.get("enabled", False)),
        "skills_tracked": int(summary.get("skills_tracked") or 0),
        "last_curation_at": str(summary.get("last_curation_at") or ""),
        "proposals_parked": len(rows),
        "detail": "skills curator / skills proposals",
    }


def command_growth_enable(args: argparse.Namespace) -> int:
    """Turn the background reflection loop on — the user's explicit act, and it says what it costs.

    Until now `[growth].enabled` could only be set by hand-editing config.toml (Track G · G4). The
    default stays false: this command is the handle, not a change of posture.
    """
    from ..config import update_global_table

    state = _state(args)
    values: dict[str, Any] = {"enabled": True}
    model = str(getattr(args, "model_name", "") or "").strip()
    if model:
        values["model"] = model
    every = getattr(args, "every_n_turns", None)
    if every is not None:
        if int(every) <= 0:
            print("refused: --every-n-turns must be positive (a cadence of zero is not a switch)")
            return EXIT_REFUSED
        values["every_n_turns"] = int(every)
    with _state_env(state):
        update_global_table("growth", values)
        payload = _growth_payload(state)
    lines = [
        f"growth reflection enabled (one per {payload['every_n_turns']} turns, "
        f"model={payload['model'] or 'the session’s own model'})",
        f"config : {payload['config_path']}",
        "Takes effect when a home starts after this change: the [growth] table is read once per "
        "service (unlike the review switch, which is read per session), so a home that is already "
        "running keeps the table it read at start.",
        "note: this is a background model call you asked for — it spends the session's own budget. "
        "The gates still skip a running or parked session, redact before the model sees text, and "
        "stop at your configured usage ceiling.",
    ]
    _emit(args, payload, lines)
    return EXIT_OK


def command_growth_disable(args: argparse.Namespace) -> int:
    """Turn it off without discarding the cadence/model it was pointed at."""
    from ..config import update_global_table

    state = _state(args)
    with _state_env(state):
        update_global_table("growth", {"enabled": False})
        payload = _growth_payload(state)
    _emit(
        args,
        payload,
        [
            "growth reflection off (the default)",
            f"config : {payload['config_path']}",
            "Takes effect when a home starts after this change: the [growth] table is read once per "
            "service, so a home that is already running keeps the table it read at start.",
        ],
    )
    return EXIT_OK


def command_review_enable(args: argparse.Namespace) -> int:
    """Turn the review layer on (and optionally set its model / failure posture)."""
    from ..config import update_global_table

    state = _state(args)
    model = str(getattr(args, "model_name", "") or "").strip()
    if not model:
        print("refused: --model is required — an enabled reviewer with no model fails closed")
        return EXIT_REFUSED
    on_unavailable = str(getattr(args, "on_unavailable", "") or "ask").strip().lower()
    if on_unavailable not in {"ask", "deny"}:
        print("refused: --on-unavailable must be 'ask' or 'deny' (there is no 'allow')")
        return EXIT_REFUSED
    timeout = float(getattr(args, "timeout_seconds", None) or 20.0)
    if timeout <= 0:
        print("refused: --timeout-seconds must be positive")
        return EXIT_REFUSED
    with _state_env(state):
        update_global_table(
            "review",
            {
                "enabled": True,
                "model": model,
                "on_unavailable": on_unavailable,
                "timeout_seconds": timeout,
            },
        )
        payload = _review_payload(state)
    lines = [
        f"review layer enabled (model={payload['model']}, on_unavailable={payload['on_unavailable']})",
        f"config : {payload['config_path']}",
        "Takes effect for sessions built after this change (engines read the table at build time).",
    ]
    _emit(args, payload, lines)
    return EXIT_OK


def command_review_disable(args: argparse.Namespace) -> int:
    """Turn the review layer off without discarding the model it was pointed at."""
    from ..config import update_global_table

    state = _state(args)
    with _state_env(state):
        update_global_table("review", {"enabled": False})
        payload = _review_payload(state)
    _emit(
        args,
        payload,
        [
            "review layer disabled (the model setting is kept for the next enable)",
            f"config : {payload['config_path']}",
        ],
    )
    return EXIT_OK


# --------------------------------------------------------------------------- #
# 连接器向导 — connectors show (邮件向导 2026-09-20, 设计 §4.4)
# --------------------------------------------------------------------------- #
def command_connectors_show(args: argparse.Namespace) -> int:
    """Print a connector's setup form — the SAME derivation the desktop wizard renders.

    Added with the email wizard (第二单): "GUI 与 CLI 两端都能看到同一套字段与同一句诚实标注"
    only means something if both read one source. So this verb prints
    ``coworker/connectors/setup_form.py`` — required fields, the FOLDED ones, what the service can
    fill in from what the user typed (``--set address=…``), and the honest one-way sentence.
    """
    from ..connectors.setup_form import connector_form

    fields: dict[str, Any] = {}
    for item in list(args.set or []):
        if "=" not in item:
            print(f"refused: --set expects key=value (got {item!r})")
            return EXIT_INVALID
        k, v = item.split("=", 1)
        fields[k.strip()] = v.strip()
    form = connector_form(args.name, fields)
    if not form.get("ok"):
        print(f"refused: unknown connector {args.name!r}")
        return EXIT_INVALID
    lines = [f"{form['name']} — {form['title']}"]
    if form["one_way_note"]:
        lines.append(f"  honest: {form['one_way_note']}")
    lines.append("  required:")
    for f in form["required_fields"]:
        hint = f" — {f['help']}" if f["help"] else ""
        lines.append(f"    {f['key']:<14} {f['label']}{hint}")
    if form["inline_optional_fields"]:
        lines.append("  optional:")
        for f in form["inline_optional_fields"]:
            hint = f" — {f['help']}" if f["help"] else ""
            lines.append(f"    {f['key']:<14} {f['label']}{hint}")
    if form["advanced_fields"]:
        lines.append(
            "  advanced (folded in the wizard — only needed when the service cannot be "
            "detected):"
        )
        for f in form["advanced_fields"]:
            hint = f" — {f['help']}" if f["help"] else ""
            lines.append(f"    {f['key']:<14} {f['label']}{hint}")
    auto = form.get("autofill")
    if auto:
        lines.append(f"  auto-fill: {'detected' if auto['known'] else 'nothing detected'}")
        if auto["known"]:
            for key, value in auto["values"].items():
                lines.append(f"    {key:<14} {value}")
        if auto["note"]:
            lines.append(f"    {auto['note']}")
    if form["docs"]:
        lines.append(f"  docs: {form['docs']}")
    _emit(args, form, lines)
    return EXIT_OK


# --------------------------------------------------------------------------- #
# 渠道面 — channels list / add / probe / remove (渠道面 2026-09-20)
# --------------------------------------------------------------------------- #
def _channel_secrets(state: Path):
    from ..secrets import SecretStore

    return SecretStore(state / "secrets.json")


def _channels():
    from ..connectors import channels

    return channels


def _channel_descriptor(name: str):
    from ..connectors.descriptors import get_descriptor

    return get_descriptor(name)


def _channel_required_fields(name: str) -> list:
    """The descriptor's REQUIRED fields — the wizard and the prompt below show the same set."""
    d = _channel_descriptor(name)
    return [f for f in (d.fields if d else []) if f.required]


def _flag_for(key: str) -> str:
    return "--" + key.replace("_", "-")


def _fields_from_args(
    args: argparse.Namespace, name: str
) -> tuple[dict[str, Any], str]:
    """Build the `fields` dict the ONE setup path expects, from the descriptor's own keys.

    There is deliberately no per-channel knowledge here: every required field of the descriptor
    becomes ``--<field-name>``, ``--token`` is accepted as the alias for a channel that has
    exactly ONE required field (Telegram today), and ``--set key=value`` covers the folded
    advanced fields (e.g. an explicit allow-list) without a bespoke flag.

    Returns ``(fields, error)`` — an error is a refusal with the exit code, never an exception.
    """
    fields: dict[str, Any] = {}
    for key in list(args.field or []) + list(args.set or []):
        if "=" not in key:
            return {}, f"--set expects key=value (got {key!r})"
        k, v = key.split("=", 1)
        fields[k.strip()] = v.strip()
    required = _channel_required_fields(name)
    single = len(required) == 1
    for f in required:
        value = getattr(args, f.key, None)
        if value:
            fields[f.key] = value
    if getattr(args, "token", None):
        if not single:
            names = ", ".join(_flag_for(f.key) for f in required)
            return {}, (
                f"{name} needs {len(required)} fields — use {names} "
                "(--token is only an alias for a channel with exactly one required field)"
            )
        fields[required[0].key] = args.token
    return fields, ""


def _prompt_value(label: str, *, secret: bool) -> str:
    """Ask for one missing field. Secrets are not echoed when there is a terminal to hide them."""
    import getpass

    try:
        if secret and sys.stdin.isatty():
            return getpass.getpass(f"  {label}: ").strip()
    except Exception:  # no tty / no getpass → fall through to a plain read
        pass
    try:
        return input(f"  {label}: ").strip()
    except EOFError:
        return ""


def _channel_status_line(row: dict[str, Any]) -> str:
    if row["status"] == "disconnected":
        light, detail = "○", row.get("status_reason_text") or "not connected"
    elif row["status"] == "needs_reauth":
        light, detail = "●", f"last check FAILED — {row.get('status_reason_text') or 'reconnect'}"
    elif row["status"] == "connected_unverified":
        light, detail = "●", f"connected {row['identity']} (never checked)"
    else:
        light, detail = "●", f"connected {row['identity']} (checked {row['last_probe_at']})"
    return f"  {row['title']:<10} {light} {detail}"


def command_channels_list(args: argparse.Namespace) -> int:
    """The channel surface, from a terminal: channels + status + identity, nothing else."""
    state = _state(args)
    with _state_env(state):
        catalog = _channels().channel_catalog(_channel_secrets(state))
    lines = ["channels (two-way — you can hold a conversation on these):"]
    lines += [_channel_status_line(row) for row in catalog["channels"]] or ["  (none)"]
    for row in catalog["channels"]:
        if row["contact"]:
            lines.append(f"    ↳ can talk to {row['contact']['name']} via {row['contact']['target']}")
    lines.append("")
    lines.append("not supported (listed so you are not left guessing — no button, no fake door):")
    for row in catalog["unsupported"]:
        lines.append(f"  ⌀ {row['label']:<14} {row['reason_text']}")
    _emit(args, catalog, lines)
    return EXIT_OK


def command_channels_add(args: argparse.Namespace) -> int:
    """Connect one channel — the SAME setup path (fields, validation, error copy) as the GUI."""
    state = _state(args)
    channels = _channels()
    with _state_env(state):
        secrets = _channel_secrets(state)
        names = channels.channel_names()
        name = (args.name or "").strip()
        if not name:
            if not sys.stdin.isatty():
                print(
                    "refused: name the channel (e.g. `kdna-work-home channels add telegram`) — "
                    "there is no terminal to pick one on"
                )
                return EXIT_INVALID
            print("which channel?")
            for i, n in enumerate(names, 1):
                print(f"  {i}. {n}")
            choice = input("  number or name: ").strip()
            name = names[int(choice) - 1] if choice.isdigit() and 1 <= int(choice) <= len(names) else choice
        if name not in names:
            print(f"refused: {name!r} is not a two-way channel. Available: {', '.join(names)}")
            return EXIT_INVALID
        fields, field_error = _fields_from_args(args, name)
        if field_error:
            print(f"refused: {field_error}")
            return EXIT_INVALID
        d = _channel_descriptor(name)
        for f in _channel_required_fields(name):
            if not fields.get(f.key):
                if not sys.stdin.isatty():
                    print(f"refused: {_flag_for(f.key)} is required for {name}")
                    return EXIT_INVALID
                print(f"{f.label} — {f.help or ''}".rstrip())
                fields[f.key] = _prompt_value(f.label, secret=bool(f.secret))
        result = channels.add(secrets, name, fields)
    if result.get("ok"):
        next_step = (
            f"next: `kdna-work-home channels probe {name}`, then talk to it once in {d.title if d else name} — "
            "the first private message becomes the allowed user."
        )
        if name == "telegram" and channels.telegram_inbound_status(None) == "unavailable":
            next_step = channels.REASONS["inbound_unavailable"]
        _emit(
            args,
            result,
            [
                f"{name}: saved configuration for {result.get('account') or '(no identity reported)'}",
                next_step,
            ],
        )
        return EXIT_OK
    reason = result.get("reason") or ""
    # 人话优先：OUR sentence for the named reason (with the next step in it) is the headline;
    # the provider's own line is printed after it, labelled, for support — never as the message.
    error = channels.redact(str(result.get("error") or ""), fields)
    message = result.get("message") or channels.REASONS.get(reason, "")
    detail = channels.redact(str(result.get("detail") or ""), fields) or error
    lines: list[str] = []
    if reason:
        lines.append(f"{name}: {message} [{reason}]")
        if detail and detail != message:
            lines.append(f"  service said (raw, for support): {detail}")
    else:
        lines.append(f"{name}: {error}")
    _emit(
        args,
        {**result, "error": error},
        lines,
    )
    return EXIT_REFUSED


def command_channels_probe(args: argparse.Namespace) -> int:
    """A real API call per channel (or one named channel) — identity, or a NAMED failure."""
    state = _state(args)
    channels = _channels()
    with _state_env(state):
        secrets = _channel_secrets(state)
        names = [args.name] if args.name else channels.channel_names()
        unknown = [n for n in names if n not in channels.channel_names()]
        if unknown:
            print(f"refused: {', '.join(unknown)} is not a two-way channel")
            return EXIT_INVALID
        results = [channels.probe(secrets, n) for n in names]
    lines: list[str] = []
    payload: list[dict[str, Any]] = []
    for r in results:
        payload.append(r)
        if r["ok"]:
            lines.append(
                f"{r['name']:<10} ok — {r['identity'] or '(the service did not report an identity)'}"
            )
        else:
            lines.append(
                f"{r['name']:<10} FAILED [{r['reason']}] {r['message']}"
                + (
                    f"\n{'':<10} service said (raw, for support): {r['detail']}"
                    if r.get("detail")
                    else ""
                )
            )
    _emit(args, {"probes": payload}, lines)
    return EXIT_OK if all(r["ok"] for r in results) else EXIT_REFUSED


def command_channels_remove(args: argparse.Namespace) -> int:
    """Disconnect one channel (credentials dropped; the probe state goes with them)."""
    state = _state(args)
    channels = _channels()
    with _state_env(state):
        secrets = _channel_secrets(state)
        if args.name not in channels.channel_names():
            print(f"refused: {args.name!r} is not a two-way channel")
            return EXIT_INVALID
        result = channels.remove(secrets, args.name)
    ok = bool(result.get("ok"))
    _emit(
        args,
        result,
        [f"{args.name}: disconnected" if ok else f"{args.name}: {result.get('error')}"],
    )
    return EXIT_OK if ok else EXIT_REFUSED


def command_channels_test_message(args: argparse.Namespace) -> int:
    """Send one real message into the channel (the CLI twin of 「发一条测试消息」)."""
    state = _state(args)
    channels = _channels()
    with _state_env(state):
        secrets = _channel_secrets(state)
        if args.name not in channels.channel_names():
            print(f"refused: {args.name!r} is not a two-way channel")
            return EXIT_INVALID
        result = channels.test_message(
            secrets, args.name, text=args.text, target=args.to
        )
    if result.get("ok"):
        _emit(
            args,
            result,
            [f"{args.name}: sent to {result['target']} — reply there to finish the loop"],
        )
        return EXIT_OK
    _emit(
        args,
        result,
        [
            f"{args.name}: "
            + (
                result.get("message")
                or result.get("error")
                or channels.REASONS.get(result.get("reason") or "", "")
            )
            + (f" [{result['reason']}]" if result.get("reason") else "")
            + (
                f"\n  service said (raw, for support): {result['detail']}"
                if result.get("detail") and result["detail"] != result.get("message")
                else ""
            )
        ],
    )
    return EXIT_REFUSED


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kdna-work-home",
        description="Operate a kdna work home with no desktop app (pairing, inbox, tasks, routines).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser, *, workspace: bool = False) -> None:
        p.add_argument("--state-dir", default=None, help="state directory (default: platform)")
        p.add_argument("--json", action="store_true")
        if workspace:
            p.add_argument("--cwd", default=None, help="default workspace for engine turns")
            p.add_argument("--model", default=None)

    status = sub.add_parser("status", help="state owner + whether a home is serving")
    common(status)
    status.set_defaults(func=command_status)

    ready = sub.add_parser("ready", help="the sealed-edge startup check, without starting a server")
    common(ready)
    ready.set_defaults(func=command_ready)

    code = sub.add_parser("pair-code", help="mint a pairing challenge and print the code once")
    common(code)
    code.add_argument("--ttl", type=float, default=None, help="seconds the code stays valid")
    code.set_defaults(func=command_pair_code)

    pending = sub.add_parser("pair-pending", help="pairing requests waiting for a decision")
    common(pending)
    pending.set_defaults(func=command_pair_pending)

    decide = sub.add_parser("pair-approve", help="approve a pairing request")
    common(decide)
    decide.add_argument("pairing_id")
    decide.add_argument("--deny", action="store_true", help="deny instead of approving")
    decide.add_argument("--reason", default="")
    decide.set_defaults(func=command_pair_decide)

    devices = sub.add_parser("devices", help="the paired-device roster")
    common(devices)
    devices.set_defaults(func=command_devices)

    creds = sub.add_parser("device-credentials", help="print one locally-paired device's tokens")
    common(creds)
    creds.add_argument("device_id")
    creds.set_defaults(func=command_device_credentials)

    revoke = sub.add_parser("revoke", help="revoke one device")
    common(revoke)
    revoke.add_argument("device_id")
    revoke.add_argument("--reason", default="")
    revoke.set_defaults(func=command_revoke)

    inbox = sub.add_parser("inbox", help="the cross-session attention queue")
    inbox_sub = inbox.add_subparsers(dest="inbox_command", required=True)
    inbox_ls = inbox_sub.add_parser("ls", help="list items")
    common(inbox_ls)
    inbox_ls.add_argument("--pending", action="store_true")
    inbox_ls.add_argument("--limit", type=int, default=0)
    inbox_ls.set_defaults(func=command_inbox_list)
    inbox_show = inbox_sub.add_parser("show", help="one item, in full")
    common(inbox_show)
    inbox_show.add_argument("item_id")
    inbox_show.set_defaults(func=command_inbox_show)
    inbox_answer = inbox_sub.add_parser("answer", help="answer one item")
    common(inbox_answer)
    inbox_answer.add_argument("item_id")
    inbox_answer.add_argument("resolution")
    inbox_answer.add_argument("--actor", default="")
    inbox_answer.add_argument("--via", default="")
    inbox_answer.set_defaults(func=command_inbox_answer)

    tasks = sub.add_parser("tasks", help="dispatched tasks and their states")
    common(tasks)
    tasks.set_defaults(func=command_tasks)

    dispatch = sub.add_parser("dispatch", help="dispatch one task and wait for its outcome")
    common(dispatch, workspace=True)
    dispatch.add_argument("text")
    dispatch.add_argument("--timeout", type=float, default=120.0)
    dispatch.set_defaults(func=command_dispatch)

    routine = sub.add_parser("routine", help="routines and their run history")
    routine_sub = routine.add_subparsers(dest="routine_command", required=True)
    routine_ls = routine_sub.add_parser("ls", help="list routines")
    common(routine_ls)
    routine_ls.set_defaults(func=command_routine_list)
    routine_runs = routine_sub.add_parser("runs", help="recent run history")
    common(routine_runs)
    routine_runs.add_argument("--limit", type=int, default=20)
    routine_runs.set_defaults(func=command_routine_runs)
    routine_run = routine_sub.add_parser("run-due", help="run what is due now, once")
    common(routine_run, workspace=True)
    routine_run.set_defaults(func=command_routine_run_due)
    routine_seed = routine_sub.add_parser("seed", help="create one routine (evidence helper)")
    common(routine_seed)
    routine_seed.add_argument("--title", default="hello routine")
    routine_seed.add_argument("--instructions", default="Say hello, then stop.")
    routine_seed.add_argument("--cron", default="* * * * *")
    routine_seed.add_argument("--workspace", required=True)
    routine_seed.add_argument("--due", action="store_true", help="make it due right now")
    routine_seed.set_defaults(func=command_seed_routine)

    # 阶段 12 ① — bounded memory: read / correct / delete, and the way out of a full file.
    memory = sub.add_parser("memory", help="the two bounded memory files (see the caps)")
    memory_sub = memory.add_subparsers(dest="memory_command", required=True)
    memory_ls = memory_sub.add_parser("ls", help="both files, numbered, with their caps")
    common(memory_ls)
    memory_ls.set_defaults(func=command_memory)
    memory_show = memory_sub.add_parser("show", help="one file's lines")
    common(memory_show)
    memory_show.add_argument("kind", help="user_profile | agent_notes")
    memory_show.set_defaults(func=command_memory_show)
    memory_add = memory_sub.add_parser("add", help="add one line (refused when full)")
    common(memory_add)
    memory_add.add_argument("kind")
    memory_add.add_argument("text")
    memory_add.set_defaults(func=command_memory_add)
    memory_forget = memory_sub.add_parser("forget", help="delete every line matching a phrase")
    common(memory_forget)
    memory_forget.add_argument("kind")
    memory_forget.add_argument("subject")
    memory_forget.set_defaults(func=command_memory_forget)
    memory_merge = memory_sub.add_parser("merge", help="combine lines to free space")
    common(memory_merge)
    memory_merge.add_argument("kind")
    memory_merge.add_argument("--indices", required=True, help='1-based, e.g. "2 3" or "2,3"')
    memory_merge.add_argument("--merged", required=True, help="the single replacement line")
    memory_merge.set_defaults(func=command_memory_merge)
    memory_replace = memory_sub.add_parser(
        "replace", help="rewrite a whole file from a scratch file (the way out of a full one)"
    )
    common(memory_replace)
    memory_replace.add_argument("kind")
    memory_replace.add_argument(
        "--from-file",
        required=True,
        metavar="PATH",
        help="where to read the new content from; its non-empty lines become the file",
    )
    memory_replace.set_defaults(func=command_memory_replace)

    # 阶段 12 ③④ — skill lifecycle + provenance (also a visible surface, not only an endpoint).
    skills = sub.add_parser("skills", help="skill lifecycle state and provenance")
    skills_sub = skills.add_subparsers(dest="skills_command", required=True)
    skills_curator = skills_sub.add_parser("curator", help="lifecycle state per skill")
    common(skills_curator)
    skills_curator.set_defaults(func=command_skills_curator)
    skills_curate = skills_sub.add_parser("curate", help="run one curation pass now")
    common(skills_curate)
    skills_curate.add_argument("--force", action="store_true", help="ignore the interval gate")
    skills_curate.set_defaults(func=command_skills_curate)
    skills_prov = skills_sub.add_parser("provenance", help="source, digest and last change")
    common(skills_prov, workspace=True)
    skills_prov.set_defaults(func=command_skills_provenance)
    skills_pin = skills_sub.add_parser("pin", help="pin a skill (exempt from stale/archive)")
    common(skills_pin)
    skills_pin.add_argument("name")
    skills_pin.add_argument("--unpin", action="store_true")
    skills_pin.set_defaults(func=command_skills_pin)
    skills_archive = skills_sub.add_parser("archive", help="move a skill into the archive")
    common(skills_archive)
    skills_archive.add_argument("name")
    skills_archive.add_argument("--reason", default="")
    skills_archive.set_defaults(func=command_skills_archive)
    skills_restore = skills_sub.add_parser("restore", help="move an archived skill back")
    common(skills_restore)
    skills_restore.add_argument("name")
    skills_restore.set_defaults(func=command_skills_restore)
    skills_props = skills_sub.add_parser("proposals", help="skill ideas parked by reflection")
    common(skills_props)
    skills_props.set_defaults(func=command_skills_proposals)
    # The bare form still lists (nothing that worked before changes); the store's *other* verb gets
    # a handle here, the way the route already had one (`app.py:1481`).
    props_sub = skills_props.add_subparsers(dest="proposals_command")
    props_list = props_sub.add_parser("list", help="the parked ideas (same as the bare form)")
    common(props_list)
    props_list.set_defaults(func=command_skills_proposals)
    props_dismiss = props_sub.add_parser("dismiss", help="drop one parked idea (never installs)")
    common(props_dismiss)
    props_dismiss.add_argument("name", help="the proposal's name, as listed")
    props_dismiss.set_defaults(func=command_skills_proposals_dismiss)

    # 阶段 13 / audit fix P1-4: the review layer's switch now has a handle.
    review = sub.add_parser("review", help="the independent review layer (default off)")

    # Track G · G3: the isolation fallback's switch gets a handle too — until now the only way to
    # refuse an unisolated interactive fallback was to hand-edit `[executor]` in config.toml.
    executor = sub.add_parser("executor", help="which backend a session would get, and the switch")
    executor_sub = executor.add_subparsers(dest="executor_command", required=True)
    executor_status = executor_sub.add_parser("status", help="what isolation this machine gives")
    common(executor_status)
    executor_status.set_defaults(func=command_executor_status)
    executor_fallback = executor_sub.add_parser(
        "fallback", help="allow or refuse the unisolated interactive fallback"
    )
    executor_fallback.add_argument(
        "decision", choices=("allow", "refuse"), help="refuse is the stricter direction"
    )
    common(executor_fallback)
    executor_fallback.set_defaults(func=command_executor_fallback)

    review_sub = review.add_subparsers(dest="review_command", required=True)
    review_status = review_sub.add_parser("status", help="is the review layer on, and with what")
    common(review_status)
    review_status.set_defaults(func=command_review_status)
    review_enable = review_sub.add_parser("enable", help="turn the review layer on")
    common(review_enable)
    review_enable.add_argument(
        "--model-name",
        metavar="MODEL",
        default="",
        help=(
            "the independent reviewer model (its own model, not the session's). Required in "
            "practice: an enabled reviewer with no model fails closed, so the command "
            "refuses rather than writing a dead switch."
        ),
    )
    review_enable.add_argument(
        "--on-unavailable",
        default="ask",
        help="what to do when the reviewer cannot render a verdict: ask (default) or deny",
    )
    review_enable.add_argument("--timeout-seconds", type=float, default=20.0)
    review_enable.set_defaults(func=command_review_enable)
    review_disable = review_sub.add_parser("disable", help="turn the review layer off")
    common(review_disable)
    review_disable.set_defaults(func=command_review_disable)

    # 阶段 12 / Track G · G4 (2026-09-25): the growth loop's switch gets a handle, for the same
    # reason `executor` and `review` did — until now `[growth].enabled` could only be set by
    # hand-editing config.toml. The default stays false; enabling is the user's explicit act, and
    # the command says out loud that it spends the session's own budget in the background.
    growth = sub.add_parser(
        "growth", help="the background reflection loop (default off) and its switch"
    )
    growth_sub = growth.add_subparsers(dest="growth_command", required=True)
    growth_status = growth_sub.add_parser("status", help="is background reflection on, and with what")
    common(growth_status)
    growth_status.set_defaults(func=command_growth_status)
    growth_enable = growth_sub.add_parser("enable", help="turn background reflection on")
    common(growth_enable)
    growth_enable.add_argument(
        "--model-name",
        metavar="MODEL",
        default="",
        help=(
            "model for the reflection call; empty means the session's own model (this is not a "
            "reviewer, so a separate model is allowed but not required)"
        ),
    )
    growth_enable.add_argument(
        "--every-n-turns", type=int, default=None, help="cadence; default 10"
    )
    growth_enable.set_defaults(func=command_growth_enable)
    growth_disable = growth_sub.add_parser("disable", help="turn background reflection off")
    common(growth_disable)
    growth_disable.set_defaults(func=command_growth_disable)

    # 渠道面 (2026-09-20): the same four verbs the desktop's 渠道 page performs, over the same
    # descriptors and the same validator — a script or an agent never has to click the GUI.
    channels_cmd = sub.add_parser(
        "channels", help="two-way chat channels: list / add / probe / remove"
    )
    channels_sub = channels_cmd.add_subparsers(dest="channels_command", required=True)
    ch_list = channels_sub.add_parser("list", help="channels + status + identity")
    common(ch_list)
    ch_list.set_defaults(func=command_channels_list)
    ch_add = channels_sub.add_parser(
        "add", help="connect one channel (no name → pick interactively)"
    )
    common(ch_add)
    ch_add.add_argument("name", nargs="?", default="")
    # Field flags are GENERATED from the descriptors (no per-channel list lives here): every
    # required field of every channel becomes `--<field-name>`, `--token` is the alias for a
    # channel with exactly one required field, and `--set k=v` covers the folded advanced ones.
    ch_add.add_argument("--token", default=None, help="alias for a channel with one required field")
    ch_add.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    ch_add.add_argument("--field", action="append", default=[], metavar="KEY=VALUE")
    _flag_seen: set[str] = set()
    for _d in _channels().channel_descriptors():
        for _f in _d.fields:
            if not _f.required or _f.key in _flag_seen:
                continue
            _flag_seen.add(_f.key)
            ch_add.add_argument(
                _flag_for(_f.key),
                dest=_f.key,
                default=None,
                help=f"{_d.title}: {_f.label}" + (f" — {_f.help}" if _f.help else ""),
            )
    ch_add.set_defaults(func=command_channels_add)
    ch_probe = channels_sub.add_parser("probe", help="real API call: identity, or a named failure")
    common(ch_probe)
    ch_probe.add_argument("name", nargs="?", default="")
    ch_probe.set_defaults(func=command_channels_probe)
    ch_remove = channels_sub.add_parser("remove", help="disconnect one channel")
    common(ch_remove)
    ch_remove.add_argument("name")
    ch_remove.set_defaults(func=command_channels_remove)
    ch_test = channels_sub.add_parser(
        "test-message", help="send one real message into a connected channel"
    )
    common(ch_test)
    ch_test.add_argument("name")
    ch_test.add_argument("--text", default=None)
    ch_test.add_argument("--to", default=None, help="explicit target (platform:chat_id)")
    ch_test.set_defaults(func=command_channels_test_message)

    # 连接器向导 (邮件向导 2026-09-20): the field set, the folded block and the honest label the
    # desktop wizard renders, from the ONE derivation in `connectors/setup_form.py`.
    conn_cmd = sub.add_parser(
        "connectors", help="connector setup forms: show"
    )
    conn_sub = conn_cmd.add_subparsers(dest="connectors_command", required=True)
    conn_show = conn_sub.add_parser(
        "show", help="the setup form a connector asks for (required + folded fields)"
    )
    common(conn_show)
    conn_show.add_argument("name")
    conn_show.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="what the user has typed so far (drives auto-fill, e.g. --set address=me@163.com)",
    )
    conn_show.set_defaults(func=command_connectors_show)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = ["build_parser", "main"]

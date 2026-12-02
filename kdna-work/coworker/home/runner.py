"""An in-process home: the real manager, for commands that need the real runtime.

Editing `inbox.json` by hand covers "answer a card". It does not cover "run the routine that was
due" or "execute the task the phone just dispatched", because both of those need engines,
providers, transports and an event loop. This module builds exactly that -- the same
``SessionManager`` the server builds, from the same state directory -- and hands the caller a
handle.

Two rules keep this honest:

* **the caller holds the state lock.** :class:`HomeOwnership` acquires the single-owner lock with
  the same flock the server uses, so an in-process home can never run beside a live one. That is
  not a convenience: two owners silently break first-responder-wins (see ``state_owner``).
* **nothing here reaches out on its own.** The relay socket is opened only when the state's own
  config names a relay endpoint, and providers are whatever the state's settings already said. A
  hermetic evidence run supplies a loopback stub, so no request leaves the machine.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Optional

from ..server.manager import SessionManager
from ..state_owner import StateOwnedByOther, StateOwnerLock

#: Task states that mean "this run is over".
TERMINAL_TASK_STATES = frozenset({"answered", "failed"})


class HomeOwnership:
    """The single-owner lock, held for the lifetime of one in-process home.

    Deliberately a context manager and not a helper function: the lock is the answer to "is
    another home running", so it must outlive the manager it protects and be released on every
    path, including an exception inside a task run.
    """

    def __init__(self, state_dir: str | Path, *, mode: str = "home-cli") -> None:
        self.state_dir = Path(state_dir)
        self.mode = mode
        self._lock: Optional[StateOwnerLock] = None

    def __enter__(self) -> "HomeOwnership":
        lock = StateOwnerLock(self.state_dir, mode=self.mode)
        try:
            lock.acquire()
        except StateOwnedByOther as exc:
            raise RuntimeError(exc.human_message()) from exc
        lock.start_heartbeat()
        self._lock = lock
        return self

    def release(self) -> None:
        if self._lock is not None:
            self._lock.release()
            self._lock = None

    def __exit__(self, *_exc: Any) -> None:
        self.release()


class HeadlessHome:
    """One live, in-process home. Use as an async context manager."""

    def __init__(
        self,
        state_dir: str | Path,
        *,
        workspace: Optional[str | Path] = None,
        model: str = "",
    ) -> None:
        self.state_dir = Path(state_dir)
        self.workspace = workspace
        self.model = model
        self.manager: Optional[SessionManager] = None
        self.connectors: list[str] = []
        #: The device a script dispatches as, when it did not name one. Set by :meth:`pair_device`
        #: so a dispatch always authenticates as a device that really exists in the registry.
        self.default_device_id = ""
        self.default_device_token = ""
        self._ownership: Optional[HomeOwnership] = None

    async def __aenter__(self) -> "HeadlessHome":
        self._ownership = HomeOwnership(self.state_dir)
        self._ownership.__enter__()
        manager = SessionManager(
            workspace=self.workspace,
            data_dir=self.state_dir,
            model=self.model or "",
        )
        manager.set_event_loop(asyncio.get_running_loop())
        # ``start_gateway`` starts the schedule tick and, when the state names a relay endpoint,
        # opens the mobile relay socket. Its return value lists messaging platforms, which is a
        # different question from "is the phone channel wired" -- see :attr:`relay_wired`.
        self.connectors = list(await manager.start_gateway())
        self.manager = manager
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        manager, self.manager = self.manager, None
        if manager is not None:
            await manager.aclose()
        if self._ownership is not None:
            self._ownership.release()
            self._ownership = None

    # -- reads -------------------------------------------------------------------
    @property
    def relay_wired(self) -> bool:
        """Whether the mobile relay socket is up. ``False`` is a fact, never an error."""
        manager = self.manager
        if manager is None:
            return False
        return manager._outbound_hub() is not None

    # -- pairing -----------------------------------------------------------------
    async def pair_device(
        self,
        *,
        device_name: str = "headless",
        platform: str = "headless",
        public_key: str = "",
        code: str = "",
        remember_as_default: bool = False,
    ) -> dict[str, Any]:
        """Walk the *local* pairing flow: mint a challenge, redeem the code, approve.

        This is the desktop half of pairing with no GUI and no relay -- the same three calls the
        desktop's HTTP routes make, with the same code hash and the same one-shot approval. It
        exists so a script pairs a device through the real state machine instead of inserting a
        record into the registry.
        """
        manager = self.manager
        if manager is None:
            raise RuntimeError("home is not running")
        challenge = manager.begin_device_pairing()
        submitted = manager.submit_device_pairing(
            pairing_id=str(challenge["pairing_id"]),
            code=code or str(challenge["code"]),
            device_name=device_name,
            platform=platform,
            public_key=public_key,
        )
        if not submitted.get("ok"):
            raise RuntimeError(f"pairing submit refused: {submitted.get('code')}")
        decision = await manager.decide_device_pairing(
            str(challenge["pairing_id"]), approve=True
        )
        if not decision.get("ok"):
            raise RuntimeError(f"pairing approval refused: {decision.get('code')}")
        device = dict(decision.get("device") or {})
        credentials = dict(decision.get("credentials") or {})
        if remember_as_default and credentials:
            self.default_device_id = str(device.get("device_id") or "")
            self.default_device_token = str(credentials.get("access_token") or "")
        return {**device, "credentials": credentials, "issuer": decision.get("issuer", "")}

    # -- routines ----------------------------------------------------------------
    async def run_due_routines(self) -> list[dict[str, Any]]:
        """Execute every routine whose ``next_run`` has passed. One row per run, ordered.

        The scheduler's own tick does this on a loop; this entry point does it once and *waits*, so
        a script can assert on the outcome instead of sleeping. Running it twice does not run
        anything twice -- idempotency is the store's ``routine_dedupe_key``.
        """
        manager = self.manager
        if manager is None:
            raise RuntimeError("home is not running")
        out: list[dict[str, Any]] = []
        for task in manager.task_store.due():
            run = await manager.scheduler.run_task(task, trigger="catchup")
            if run is None:
                continue
            out.append(
                {
                    "task_id": run.task_id,
                    "title": getattr(task, "title", ""),
                    "status": run.status,
                    "trigger": run.trigger,
                    "result_text": run.result_text,
                    "error": run.error,
                    "failure_kind": run.failure_kind,
                }
            )
        return out

    # -- dispatched tasks --------------------------------------------------------
    async def dispatch(self, text: str, *, device_id: str = "", nonce: str = "") -> str:
        """Dispatch one task through the *real* gates, as a paired device.

        Not a shortcut: the frame goes through ``accept_mobile_frame``, so the device authority,
        the frame boundary and the task payload check all run exactly as they do for a phone.
        """
        from ..mobile_relay import encode_task_payload
        from ..tasks import new_task_id, task_item_id

        manager = self.manager
        if manager is None:
            raise RuntimeError("home is not running")
        device_id = device_id or self.default_device_id
        if not device_id:
            raise RuntimeError("no paired device to dispatch as: call pair_device first")
        task_id = new_task_id()
        frame = {
            "provider": "mobile",
            "kind": "answer",
            "device_id": device_id,
            "device_token": self.default_device_token,
            "item_id": task_item_id(task_id),
            "resolution": encode_task_payload(task_id=task_id, text=text, nonce=nonce),
            "revision": 1,
            "client_nonce": nonce or task_id,
        }
        result = await manager.accept_mobile_frame(frame)
        if not result.get("ok"):
            raise RuntimeError(f"dispatch refused: {result.get('code')} {result.get('error')}")
        return task_id

    async def wait_for_tasks(
        self, task_ids: list[str], *, timeout: float = 120.0
    ) -> list[dict[str, Any]]:
        """Wait for dispatched tasks to reach a terminal state, then report each one.

        Polls the *record* rather than the job object on purpose: the record is what the phone
        reads, so "the script saw it finish" and "the phone can see the result" are one fact.
        """
        manager = self.manager
        if manager is None:
            raise RuntimeError("home is not running")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, float(timeout))
        out: list[dict[str, Any]] = []
        for task_id in task_ids:
            while True:
                record = manager.tasks.get(task_id)
                if record is not None and not manager.assistant_tasks.visible(record):
                    out.append({"task_id": task_id, "state": "unknown"})
                    break
                if record is not None and record.state in TERMINAL_TASK_STATES:
                    out.append(record.view())
                    break
                if loop.time() >= deadline:
                    out.append(
                        record.view() if record is not None else {"task_id": task_id, "state": "unknown"}
                    )
                    break
                await asyncio.sleep(0.05)
        return out

    async def dispatch_and_wait(self, text: str, *, timeout: float = 120.0) -> dict[str, Any]:
        """Dispatch one task and wait for it. The one call a script usually wants."""
        task_id = await self.dispatch(text)
        rows = await self.wait_for_tasks([task_id], timeout=timeout)
        return rows[0] if rows else {"task_id": task_id, "state": "unknown"}


__all__ = ["HeadlessHome", "HomeOwnership", "TERMINAL_TASK_STATES"]

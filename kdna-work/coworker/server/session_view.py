"""An ordered snapshot-to-events handoff for a single websocket viewer."""
from __future__ import annotations

import asyncio
from copy import deepcopy


class SessionView:
    def __init__(self, send, on_failure=None):
        self._send = send
        self._on_failure = on_failure
        self._lock = asyncio.Lock()
        self._sequence = 0
        self._ready = False
        self._pending = []
        self._failure = None

    def _check(self):
        if self._failure is not None:
            raise self._failure

    async def _fail(self, error):
        if self._failure is not None:
            return
        self._failure = error
        self._pending.clear()
        if self._on_failure is not None:
            try:
                await self._on_failure()
            except Exception:
                pass  # A dead transport still leaves this viewer permanently failed.

    async def send(self, message):
        self._check()
        async with self._lock:
            self._check()
            frame = {**message, "event_seq": self._sequence}
            self._sequence += 1
            try:
                await self._send(frame)
            except Exception as error:
                await self._fail(error)
                raise
            self._check()  # Overflow may have happened while ready was in flight.

    async def publish(self, message):
        self._check()
        if not self._ready:
            # Only the initial handshake buffers; there is no replay queue for actions.
            if len(self._pending) >= 256:
                error = RuntimeError("session snapshot delivery overflow")
                await self._fail(error)
                raise error
            self._pending.append(deepcopy(message))
            return
        await self.send(message)

    async def start(self, ready):
        await self.send(ready)
        # Drain while still buffering. Events produced during a slow send join the tail.
        while self._pending:
            await self.send(self._pending.pop(0))
        self._ready = True

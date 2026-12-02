"""Snapshot/event ordering without a browser, service, or provider."""
import asyncio
import unittest

from coworker.server.session_view import SessionView


class SessionViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_events_during_snapshot_delivery_follow_ready_once(self):
        frames = []
        gate = asyncio.Event()
        entered = asyncio.Event()

        async def send(frame):
            if frame["type"] == "ready":
                entered.set()
                await gate.wait()
            frames.append(frame)

        view = SessionView(send)
        startup = asyncio.create_task(view.start({"type": "ready", "data": {"snapshot": {"running": True}}}))
        await entered.wait()
        await view.publish({"type": "tool_finished", "data": {"tool_call_id": "a"}})
        await view.publish({"type": "turn_done", "data": {}})
        gate.set()
        await startup
        await view.publish({"type": "turn_start", "data": {}})
        self.assertEqual([f["type"] for f in frames], ["ready", "tool_finished", "turn_done", "turn_start"])
        self.assertEqual([f["event_seq"] for f in frames], [0, 1, 2, 3])

    async def test_later_mutation_cannot_change_queued_evidence(self):
        frames = []
        async def send(frame):
            frames.append(frame)
        view = SessionView(send)
        event = {"type": "tool_finished", "data": {"tool_call_id": "a"}}
        await view.publish(event)
        event["data"]["tool_call_id"] = "wrong"
        await view.start({"type": "ready", "data": {}})
        self.assertEqual(frames[1]["data"]["tool_call_id"], "a")

    async def test_buffer_is_bounded_and_transport_failure_is_not_success(self):
        async def fail(frame):
            raise OSError("offline")
        view = SessionView(fail)
        for _ in range(256):
            await view.publish({"type": "assistant_delta", "data": {"text": "a"}})
        with self.assertRaisesRegex(RuntimeError, "overflow"):
            await view.publish({"type": "assistant_delta", "data": {"text": "b"}})
        with self.assertRaisesRegex(RuntimeError, "overflow"):
            await view.start({"type": "ready", "data": {}})
        view = SessionView(fail)
        with self.assertRaises(OSError):
            await view.start({"type": "ready", "data": {}})

    async def test_overflow_closes_transport_and_cannot_finish_an_inflight_ready(self):
        gate, entered = asyncio.Event(), asyncio.Event()
        closed = []
        async def send(frame):
            entered.set()
            await gate.wait()
        async def close():
            closed.append(True)
        view = SessionView(send, on_failure=close)
        startup = asyncio.create_task(view.start({"type": "ready", "data": {}}))
        await entered.wait()
        for _ in range(256):
            await view.publish({"type": "assistant_delta", "data": {"text": "a"}})
        with self.assertRaisesRegex(RuntimeError, "overflow"):
            await view.publish({"type": "turn_done", "data": {}})
        self.assertEqual(closed, [True])
        gate.set()
        with self.assertRaisesRegex(RuntimeError, "overflow"):
            await startup
        self.assertFalse(view._ready)
        self.assertEqual(view._pending, [])
        with self.assertRaisesRegex(RuntimeError, "overflow"):
            await view.publish({"type": "mode_changed", "data": {"mode": "auto"}})

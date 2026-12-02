"""Real caption plumbing with local counting providers; no network or model.

Stop blocks later images/pages and an executor-queued caption. Already dispatched
completion results keep their normal cache and metering; no sleeping race probes.
"""
from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from functools import partial
import io
import struct
import threading
import zlib

import pytest

from coworker import pdf_support, usage, vision_caption
from coworker.engine import TurnEngine
from coworker.events import EventType
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ProviderRouter
from coworker.providers.base import StreamChunk, TokenUsage
from coworker.tools import ToolRegistry


SID = "caption-stop-regression"


def _image_url(red):
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff))

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes([0, red, 0, 0])))
           + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def _parts(kind):
    if kind == "images":
        return [{"type": "image_url", "image_url": {"url": _image_url(red)}}
                for red in (0, 255)]
    pytest.importorskip("pypdfium2", reason="Real PDF page rasterization dependency")
    from pypdf import PdfWriter

    writer = PdfWriter()
    # Different dimensions ensure two distinct rendered page hashes.
    writer.add_blank_page(width=100, height=100)
    writer.add_blank_page(width=120, height=100)
    output = io.BytesIO()
    writer.write(output)
    pdf_support.set_fallback_mode("images")
    return [{"type": "file", "file": {
        "filename": "two-pages.pdf",
        "file_data": "data:application/pdf;base64," + base64.b64encode(output.getvalue()).decode("ascii"),
    }}]


class CountingCaptionProvider(ProviderClient):
    def __init__(self, *, fail=False):
        self.calls = []
        self.stream_calls = []
        self.on_first = None
        self.release = threading.Event()
        self.fail = fail

    def capabilities(self, model):
        return ModelCapabilities(vision=False, pdf=False)

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls.append({"model": model, "messages": deepcopy(messages)})
        if len(self.calls) == 1 and self.on_first is not None:
            self.on_first()
            assert self.release.wait(5), "test did not release the in-flight caption"
        if self.fail:
            raise RuntimeError("synthetic caption failure")
        return AssistantTurn(text="An observed image.", finish_reason="stop",
                             usage=TokenUsage(input=19, output=7, cache_read=3))

    def stream(self, *, model, messages, tools=None, **settings):
        self.stream_calls.append(model)
        yield StreamChunk(turn=AssistantTurn(text="Done.", finish_reason="stop"))


def _engine(tmp_path, provider, parts):
    engine = TurnEngine(provider=provider, registry=ToolRegistry(),
                        permissions=PermissionEngine(workspace_root=tmp_path),
                        model="openai:caption-test-text", vision_model="openai:caption-test-vision")
    engine.compaction_settings = lambda: {"enabled": False}
    engine.audit_context = {"session_id": SID, "agent": "cowork", "workspace": str(tmp_path)}
    engine.messages.append({"role": "user", "content": parts})
    return engine


async def _collect(engine):
    return [event async for event in engine.run("Describe the attached material.")]


@pytest.fixture(autouse=True)
def _isolated_caption_cache():
    previous_mode = pdf_support.fallback_mode()
    vision_caption.clear_caption_cache()
    pdf_support.set_fallback_mode("text")
    yield
    vision_caption.clear_caption_cache()
    pdf_support.set_fallback_mode(previous_mode)


@pytest.mark.parametrize("kind", ["images", "pdf-pages"])
def test_stop_during_first_caption_blocks_later_inputs_and_keeps_actual_usage(tmp_path, monkeypatch, kind):
    client = CountingCaptionProvider()
    monkeypatch.setattr("coworker.providers.router.build_provider_client",
                        lambda name, profile, secrets: client)
    ledger = usage.UsageLedger(tmp_path / "usage.sqlite3", limits=usage.UsageLimits(), price_table={})
    router = ProviderRouter(secrets=None, default_provider="openai", usage_ledger=ledger)
    monkeypatch.setattr(router, "capabilities", client.capabilities)
    engine = _engine(tmp_path, router, _parts(kind))
    original = deepcopy(engine.messages)

    async def scenario():
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        client.on_first = lambda: loop.call_soon_threadsafe(entered.set)
        task = asyncio.create_task(_collect(engine))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            assert len(client.calls) == 1
            engine.request_interrupt()
            client.release.set()
            return await asyncio.wait_for(task, 3)
        finally:
            client.release.set()

    with usage.use_scope(usage.CallScope(session_id=SID)):
        events = asyncio.run(scenario())
    assert len(client.calls) == 1
    assert client.stream_calls == []
    assert sum(event.type is EventType.INTERRUPTED for event in events) == 1
    assert engine.messages[:len(original)] == original
    first_url = client.calls[0]["messages"][0]["content"][1]["image_url"]["url"]
    assert vision_caption.cached_caption((engine.vision_model, vision_caption.image_hash(first_url))) == "An observed image."
    rows = ledger.rows(session_id=SID)
    assert len(rows) == 1 and rows[0]["usage_known"] == 1
    assert rows[0]["input_tokens"] == 19 and rows[0]["output_tokens"] == 7
    assert rows[0]["cache_read_tokens"] == 3 and rows[0]["outcome"] == "ok"


def test_caption_queued_in_real_executor_is_not_dispatched_after_stop(tmp_path):
    client = CountingCaptionProvider()
    engine = _engine(tmp_path, client, _parts("images"))
    entered, release = threading.Event(), threading.Event()
    holder = {}

    class ObservedExecutor(ThreadPoolExecutor):
        def submit(self, fn, /, *args, **kwargs):
            future = super().submit(fn, *args, **kwargs)
            # asyncio.to_thread submits Context.run wrapped in partial. Observe
            # the actual caption worker; neither to_thread nor captions are mocked.
            target = fn.args[0] if isinstance(fn, partial) and fn.args else None
            if getattr(target, "__qualname__", "").endswith("caption_image.<locals>._call"):
                holder["queued"].set()
            return future

    def occupy_worker():
        entered.set()
        assert release.wait(5), "test did not release occupied executor"

    with ObservedExecutor(max_workers=1) as pool:
        blocking = pool.submit(occupy_worker)
        assert entered.wait(3)

        async def scenario():
            loop = asyncio.get_running_loop()
            loop.set_default_executor(pool)
            holder["queued"] = asyncio.Event()
            task = asyncio.create_task(_collect(engine))
            try:
                await asyncio.wait_for(holder["queued"].wait(), 3)
                assert client.calls == [] and not release.is_set()
                engine.request_interrupt()
                release.set()
                events = await asyncio.wait_for(task, 3)
                await loop.run_in_executor(None, lambda: None)
                return events
            finally:
                release.set()

        events = asyncio.run(scenario())
        blocking.result()
    assert client.calls == [] and client.stream_calls == []
    assert sum(event.type is EventType.INTERRUPTED for event in events) == 1
    assert all(vision_caption.cached_caption((engine.vision_model, vision_caption.image_hash(part["image_url"]["url"]))) is None
               for part in _parts("images"))


def test_already_stopped_caption_preparation_skips_pdf_rendering(tmp_path, monkeypatch):
    client = CountingCaptionProvider()
    engine = _engine(tmp_path, client, [{"type": "file", "file": {"file_data": "unused"}}])
    pdf_support.set_fallback_mode("images")
    rendered = []

    def rasterize(data):
        rendered.append(data)
        return [_image_url(0)]

    monkeypatch.setattr(pdf_support, "rasterize", rasterize)
    engine.request_interrupt()
    asyncio.run(engine._ensure_image_captions())
    assert rendered == [] and client.calls == []


def test_unstopped_images_keep_cache_and_normal_main_completion(tmp_path):
    client = CountingCaptionProvider()
    engine = _engine(tmp_path, client, _parts("images"))
    original = deepcopy(engine.messages)
    asyncio.run(engine._ensure_image_captions())
    assert len(client.calls) == 2 and engine.messages == original
    events = asyncio.run(_collect(engine))
    assert len(client.calls) == 2  # Both images replay from the unchanged cache.
    assert len(client.stream_calls) == 1
    assert not any(event.type is EventType.INTERRUPTED for event in events)


@pytest.mark.parametrize("fail", [False, True])
def test_optional_callback_preserves_legacy_caption_callers_and_fallback(fail):
    client = CountingCaptionProvider(fail=fail)

    async def scenario():
        return await vision_caption.caption_or_none(client, "vision", _image_url(0))

    assert asyncio.run(scenario()) == (None if fail else "An observed image.")
    assert len(client.calls) == 1

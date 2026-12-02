"""Vision caption fallback — perception-model captioning for text-only models."""

from __future__ import annotations

import asyncio
import base64
import io

import pytest

from coworker import pdf_support, vision_caption
from coworker.engine import TurnEngine
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.tools import ToolRegistry


def _image_part(data: str = "AA==") -> dict:
    return {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}}


class CaptionProvider(ProviderClient):
    """Fake provider: the MAIN model is vision-less; `complete` serves captions."""

    def __init__(self, caption: str = "a red circle on a white background", *, fail: bool = False):
        self._caption = caption
        self._fail = fail
        self.vision_calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.vision_calls += 1
        if self._fail:
            raise RuntimeError("vision model unavailable")
        return AssistantTurn(text=self._caption, finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities(vision=False, pdf=False)


class VisionMainProvider(CaptionProvider):
    def capabilities(self, model):
        return ModelCapabilities(vision=True, pdf=False)


def _engine(tmp_path, provider, *, vision_model="ollama:qwen3.5:4b"):
    registry = ToolRegistry()
    permissions = PermissionEngine(workspace_root=tmp_path)
    engine = TurnEngine(
        provider=provider,
        registry=registry,
        permissions=permissions,
        model="deepseek:deepseek-v4-pro",
        vision_model=vision_model,
    )
    return engine


def _blank_pdf_file_part() -> dict:
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=300)
    buf = io.BytesIO()
    writer.write(buf)
    url = "data:application/pdf;base64," + base64.b64encode(buf.getvalue()).decode()
    return {"type": "file", "file": {"filename": "scan.pdf", "file_data": url}}


@pytest.fixture(autouse=True)
def _reset():
    vision_caption.clear_caption_cache()
    pdf_support.set_fallback_mode("text")
    yield
    vision_caption.clear_caption_cache()
    pdf_support.set_fallback_mode("text")


# -- module --------------------------------------------------------------------


def test_caption_or_none_returns_text_and_caches():
    provider = CaptionProvider(caption="hello world")

    async def run():
        first = await vision_caption.caption_or_none(provider, "m", _image_part()["image_url"]["url"])
        second = await vision_caption.caption_or_none(provider, "m", _image_part()["image_url"]["url"])
        return first, second

    first, second = asyncio.run(run())
    assert first == second == "hello world"
    assert provider.vision_calls == 1  # second is a cache hit


def test_caption_or_none_none_on_failure():
    provider = CaptionProvider(fail=True)

    async def run():
        return await vision_caption.caption_or_none(provider, "m", _image_part()["image_url"]["url"])

    assert asyncio.run(run()) is None


# -- engine integration ---------------------------------------------------------


def test_engine_captions_image_for_text_only_model(tmp_path):
    provider = CaptionProvider(caption="a bar chart titled Revenue")
    engine = _engine(tmp_path, provider)
    engine.messages.append(
        {"role": "user", "content": [{"type": "text", "text": "look"}, _image_part()]}
    )

    asyncio.run(engine._ensure_image_captions())
    parts = engine._outbound_messages()[-1]["content"]

    assert all(p["type"] != "image_url" for p in parts)
    assert "a bar chart titled Revenue" in parts[-1]["text"]
    assert "described by a vision model" in parts[-1]["text"]
    assert provider.vision_calls == 1
    assert engine.messages[-1]["content"][1]["type"] == "image_url"  # history untouched


def test_engine_caption_cache_across_replayed_images(tmp_path):
    provider = CaptionProvider(caption="x")
    engine = _engine(tmp_path, provider)
    image = _image_part("SAME_BYTES")
    engine.messages.append(
        {"role": "user", "content": [{"type": "text", "text": "one"}, image]}
    )
    engine.messages.append(
        {"role": "user", "content": [{"type": "text", "text": "two"}, image]}
    )

    asyncio.run(engine._ensure_image_captions())

    assert provider.vision_calls == 1  # same image → single caption call


def test_engine_no_vision_model_keeps_placeholder(tmp_path):
    provider = CaptionProvider(caption="should not be called")
    engine = _engine(tmp_path, provider, vision_model="")
    engine.messages.append(
        {"role": "user", "content": [{"type": "text", "text": "look"}, _image_part()]}
    )

    parts = engine._outbound_messages()[-1]["content"]

    assert "not viewable" in parts[-1]["text"]
    assert provider.vision_calls == 0


def test_engine_caption_failure_falls_back_to_placeholder(tmp_path):
    provider = CaptionProvider(fail=True)
    engine = _engine(tmp_path, provider)
    engine.messages.append(
        {"role": "user", "content": [{"type": "text", "text": "look"}, _image_part()]}
    )

    asyncio.run(engine._ensure_image_captions())
    parts = engine._outbound_messages()[-1]["content"]

    assert "not viewable" in parts[-1]["text"]
    assert provider.vision_calls == 1


def test_engine_vision_main_model_keeps_image(tmp_path):
    provider = VisionMainProvider(caption="unused")
    engine = _engine(tmp_path, provider)
    engine.messages.append(
        {"role": "user", "content": [{"type": "text", "text": "look"}, _image_part()]}
    )

    asyncio.run(engine._ensure_image_captions())
    parts = engine._outbound_messages()[-1]["content"]

    assert any(p["type"] == "image_url" for p in parts)  # image sent directly
    assert provider.vision_calls == 0


def test_engine_captions_rasterized_pdf_pages(tmp_path):
    provider = CaptionProvider(caption="a slide with a headline")
    engine = _engine(tmp_path, provider)
    pdf_support.set_fallback_mode("images")
    engine.messages.append(
        {"role": "user", "content": [{"type": "text", "text": "read"}, _blank_pdf_file_part()]}
    )

    asyncio.run(engine._ensure_image_captions())
    parts = engine._outbound_messages()[-1]["content"]

    assert all(p["type"] != "image_url" for p in parts)
    assert "a slide with a headline" in parts[-1]["text"]
    assert provider.vision_calls == 1  # one page, one caption

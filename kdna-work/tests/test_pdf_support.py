"""pdf_support: inspect / extract / rasterize / adapt_content + the capability flag."""

from __future__ import annotations

import base64
import io
import struct
import zlib

import pytest

from coworker import pdf_support
from coworker.providers.base import ModelCapabilities
from coworker.providers.capabilities import capabilities_for


def _blank_pdf_url(pages: int = 3) -> str:
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=300)
    buf = io.BytesIO()
    writer.write(buf)
    return "data:application/pdf;base64," + base64.b64encode(buf.getvalue()).decode()


@pytest.fixture(autouse=True)
def _reset_mode():
    pdf_support._cache.clear()
    pdf_support.set_fallback_mode("text")
    yield
    pdf_support._cache.clear()
    pdf_support.set_fallback_mode("text")


# -- capability flag ------------------------------------------------------------


def test_native_three_have_pdf_capability():
    assert capabilities_for("gpt-5.6-sol").pdf
    assert capabilities_for("anthropic:claude-fable-5").pdf
    assert capabilities_for("gemini:gemini-2.5-pro").pdf


def test_compat_vendors_lack_pdf_capability():
    for model in (
        "zai:glm-5.2",
        "kimi:kimi-k2.6",
        "together:zai-org/GLM-5.2",
        "ollama:qwen3",
    ):
        assert not capabilities_for(model).pdf, model


# -- inspect --------------------------------------------------------------------


def test_inspect_counts_pages_and_bytes():
    result = pdf_support.inspect(_blank_pdf_url(pages=4))
    assert result["ok"] and result["pages"] == 4 and result["bytes"] > 0


def test_inspect_rejects_non_pdf():
    assert not pdf_support.inspect("data:image/png;base64,zz")["ok"]
    assert not pdf_support.inspect("plain text")["ok"]


# -- rasterize ------------------------------------------------------------------


def test_rasterize_produces_valid_pngs():
    urls = pdf_support.rasterize(_blank_pdf_url(pages=3), max_pages=2)
    assert urls is not None and len(urls) == 2
    png = base64.b64decode(urls[0].split(",", 1)[1])
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", png[16:24])
    assert (width, height) == (400, 600)  # 200x300 page @ RASTER_SCALE=2
    channels = 4 if png[25] == 6 else 3
    idat = png.find(b"IDAT")
    (length,) = struct.unpack(">I", png[idat - 4 : idat])
    scanlines = zlib.decompress(png[idat + 4 : idat + 4 + length])
    assert len(scanlines) == height * (1 + width * channels)


# -- adapt_content --------------------------------------------------------------


def _file_part(url: str) -> dict:
    return {"type": "file", "file": {"filename": "doc.pdf", "file_data": url}}


def test_adapt_scanned_pdf_yields_visible_note():
    caps = ModelCapabilities(vision=False, pdf=False)
    out = pdf_support.adapt_content([_file_part(_blank_pdf_url())], caps)
    assert len(out) == 1 and out[0]["type"] == "text"
    assert "no extractable text" in out[0]["text"]


def test_adapt_images_mode_needs_vision():
    url = _blank_pdf_url(pages=2)
    pdf_support.set_fallback_mode("images")
    with_vision = pdf_support.adapt_content(
        [_file_part(url)], ModelCapabilities(vision=True, pdf=False)
    )
    assert [p["type"] for p in with_vision] == ["text", "image_url", "image_url"]
    without_vision = pdf_support.adapt_content(
        [_file_part(url)], ModelCapabilities(vision=False, pdf=False)
    )
    assert all(p["type"] == "text" for p in without_vision)  # degrades to text


def test_adapt_leaves_other_parts_alone():
    caps = ModelCapabilities(vision=False, pdf=False)
    parts = [{"type": "text", "text": "hi"}, _file_part(_blank_pdf_url())]
    out = pdf_support.adapt_content(parts, caps)
    assert out[0] == {"type": "text", "text": "hi"} and len(out) == 2


def test_adapt_images_mode_renders_for_captioning():
    url = _blank_pdf_url(pages=2)
    pdf_support.set_fallback_mode("images")
    out = pdf_support.adapt_content(
        [_file_part(url)],
        ModelCapabilities(vision=False, pdf=False),
        vision_model_configured=True,
    )
    assert [p["type"] for p in out] == ["text", "image_url", "image_url"]


def test_adapt_scanned_pdf_renders_for_captioning_in_text_mode():
    url = _blank_pdf_url(pages=1)
    out = pdf_support.adapt_content(
        [_file_part(url)],
        ModelCapabilities(vision=False, pdf=False),
        vision_model_configured=True,
    )
    assert [p["type"] for p in out] == ["text", "image_url"]
    assert "rendered for captioning" in out[0]["text"]


def test_set_fallback_mode_rejects_junk():
    assert pdf_support.set_fallback_mode("images") == "images"
    assert pdf_support.set_fallback_mode("bogus") == "text"


def _text_pdf_url(texts: list[str]) -> str:
    """Real embedded-text PDF, kept in memory and never sent to a service."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    for text in texts:
        page = writer.add_blank_page(width=200, height=300)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"):
            DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 10 100 Td ({text}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = stream
    buf = io.BytesIO()
    writer.write(buf)
    return "data:application/pdf;base64," + base64.b64encode(buf.getvalue()).decode()


@pytest.mark.parametrize("texts,expected,checked,truncated", [
    (["abc"], "abc", 1, False),
    (["abcdefghij"], "abcdefghij", 1, False),
    (["abcdefghijk"], "abcdefghij", 1, True),
    (["abc", "defgh"], "abc\n\ndefgh", 2, False),
    (["abcdefghi", "TAIL"], "abcdefghi\n", 2, True),
    (["abcdefghij", "TAIL"], "abcdefghij", 1, False),
    (["", "abc", ""], "abc", 3, False),
    (["abcdefghijk", "TAIL"], "abcdefghij", 1, True),
])
def test_text_coverage_counts_separator_and_unchecked_pages(
    monkeypatch, texts, expected, checked, truncated,
):
    monkeypatch.setattr(pdf_support, "MAX_EXTRACT_CHARS", 10)
    url = _text_pdf_url(texts)
    result = pdf_support._extract_text_result(url)
    assert result.text == expected
    assert result.provided_chars == len(expected)
    assert result.pages_checked == checked
    assert result.total_pages == len(texts)
    assert result.truncated is truncated
    assert pdf_support.extract_text(url) == expected
    header = pdf_support.adapt_content([_file_part(url)], ModelCapabilities())[0]["text"].split("\n")[0]
    assert f"{len(expected)} text characters provided" in header
    assert "images/scanned content" in header
    assert ("truncated" in header) is truncated
    assert ("not checked" in header) is (checked < len(texts))


def test_coverage_and_text_share_cached_immutable_result(monkeypatch):
    from dataclasses import FrozenInstanceError

    from pypdf._page import PageObject

    url = _text_pdf_url(["cached text"])
    first = pdf_support._extract_text_result(url)

    def unexpected_read(*args, **kwargs):
        raise AssertionError("cached PDF must not be extracted again")

    monkeypatch.setattr(PageObject, "extract_text", unexpected_read)
    assert pdf_support._extract_text_result(url) is first
    assert pdf_support.extract_text(url) == "cached text"
    one = pdf_support.adapt_content([_file_part(url)], ModelCapabilities())
    assert pdf_support.adapt_content([_file_part(url)], ModelCapabilities()) == one
    with pytest.raises(FrozenInstanceError):
        first.text = "changed"


@pytest.mark.parametrize("url", ["not a PDF", "data:application/pdf;base64,YmFk"])
def test_unreadable_pdf_is_not_misreported_as_scanned(url):
    assert pdf_support.extract_text(url) is None
    text = pdf_support.adapt_content([_file_part(url)], ModelCapabilities())[0]["text"]
    assert "text extraction failed" in text
    assert "likely scanned" not in text
    assert "0 text characters provided" in text


def test_blank_pdf_is_empty_not_a_failed_extraction():
    url = _blank_pdf_url(2)
    result = pdf_support._extract_text_result(url)
    assert result.text == "" and result.pages_checked == result.total_pages == 2
    assert pdf_support.extract_text(url) == ""
    text = pdf_support.adapt_content([_file_part(url)], ModelCapabilities())[0]["text"]
    assert "no extractable text" in text and "text extraction failed" not in text


def test_page_failure_does_not_pass_partial_text_as_success(monkeypatch):
    from pypdf._page import PageObject

    url = _text_pdf_url(["first", "second"])
    original = PageObject.extract_text
    calls = 0

    def fail_second(page, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ValueError("offline extraction failure")
        return original(page, *args, **kwargs)

    monkeypatch.setattr(PageObject, "extract_text", fail_second)
    result = pdf_support._extract_text_result(url)
    assert result.text is None and result.provided_chars == 0
    assert result.pages_checked == 1 and result.total_pages == 2
    assert pdf_support.extract_text(url) is None
    text = pdf_support.adapt_content([_file_part(url)], ModelCapabilities())[0]["text"]
    assert "text extraction failed" in text and "first" not in text


def test_exact_limit_does_not_extract_unchecked_pages(monkeypatch):
    from pypdf._page import PageObject

    monkeypatch.setattr(pdf_support, "MAX_EXTRACT_CHARS", 10)
    url = _text_pdf_url(["abcdefghij", ""])
    original = PageObject.extract_text
    calls = 0

    def only_first(page, *args, **kwargs):
        nonlocal calls
        calls += 1
        assert calls == 1, "pages marked unchecked must not be extracted"
        return original(page, *args, **kwargs)

    monkeypatch.setattr(PageObject, "extract_text", only_first)
    result = pdf_support._extract_text_result(url)
    assert result.text == "abcdefghij" and calls == 1
    assert result.truncated is False
    assert result.pages_checked == 1 and result.total_pages == 2
    note = result.coverage_note()
    assert "not checked" in note and "unknown" in note
    assert "omitted" not in note and "truncated" not in note


def test_failed_text_and_unavailable_rendering_are_not_claimed_scanned(monkeypatch):
    monkeypatch.setattr(pdf_support, "rasterize", lambda _: None)
    text = pdf_support.adapt_content([_file_part("invalid")], ModelCapabilities(),
                                     vision_model_configured=True)[0]["text"]
    assert "text extraction failed" in text and "page rendering unavailable" in text
    assert "blank or scanned" not in text

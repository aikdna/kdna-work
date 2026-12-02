"""Tests for zero-dependency `.docx`/`.pptx` extraction, security guardrails, and HTTP route."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coworker.assistant_access import AssistantLease
from coworker.office_preview import (
    MAX_ARCHIVE_BYTES,
    MAX_ENTRY_BYTES,
    MAX_ENTRY_COUNT,
    MAX_TOTAL_UNCOMPRESSED_BYTES,
    OfficePreviewError,
    extract_office_preview,
    extract_office_preview_bytes,
    resolve_office_path,
)
from coworker.server.office_preview_routes import register_office_preview_routes
from coworker.super_assistant import AssistantIdentityError

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


def _build_zip(entries: dict[str, str | bytes], *, compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compression) as zf:
        for name, content in entries.items():
            raw = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(name, raw)
    return buf.getvalue()


def _sample_docx_bytes() -> bytes:
    styles_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{W_NS}">
  <w:style w:type="paragraph" w:styleId="CustomSec">
    <w:name w:val="heading 2"/>
  </w:style>
</w:styles>"""

    numbering_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering xmlns:w="{W_NS}">
  <w:abstractNum w:abstractNumId="1">
    <w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/></w:lvl>
  </w:abstractNum>
  <w:abstractNum w:abstractNumId="2">
    <w:lvl w:ilvl="0"><w:numFmt w:val="decimal"/></w:lvl>
  </w:abstractNum>
  <w:num w:numId="10"><w:abstractNumId w:val="1"/></w:num>
  <w:num w:numId="20"><w:abstractNumId w:val="2"/></w:num>
</w:numbering>"""

    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="{W_NS}">
  <w:body>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
      <w:r><w:t>季度经营复盘</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>本季度交付准时率提升至 96%。</w:t></w:r>
      <w:del><w:r><w:delText>已删除草稿内容</w:delText></w:r></w:del>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="CustomSec"/></w:pPr>
      <w:r><w:t>关键指标明细</w:t></w:r>
    </w:p>
    <w:tbl>
      <w:tr>
        <w:tc><w:p><w:r><w:t>指标</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>目标</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>实际</w:t></w:r></w:p></w:tc>
      </w:tr>
      <w:tr>
        <w:tc><w:p><w:r><w:t>交付准时率</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>90%</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>96%</w:t></w:r></w:p></w:tc>
      </w:tr>
    </w:tbl>
    <w:p>
      <w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="10"/></w:numPr></w:pPr>
      <w:r><w:t>保持周度质量评审</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="20"/></w:numPr></w:pPr>
      <w:r><w:t>第一步：冻结发布清单</w:t></w:r>
    </w:p>
  </w:body>
</w:document>"""

    return _build_zip(
        {
            "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8"?><Types/>',
            "word/styles.xml": styles_xml,
            "word/numbering.xml": numbering_xml,
            "word/document.xml": document_xml,
        }
    )


def _sample_pptx_bytes() -> bytes:
    # Presentation deliberately orders slide2.xml first, then slide1.xml, to verify
    # `ppt/presentation.xml` authoritative ordering over filename ordering.
    pres_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:presentation xmlns:p="{P_NS}" xmlns:r="{R_NS}">
  <p:sldIdLst>
    <p:sldId id="256" r:id="rIdFirst"/>
    <p:sldId id="257" r:id="rIdSecond"/>
  </p:sldIdLst>
</p:presentation>"""

    pres_rels = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="{REL_NS}">
  <Relationship Id="rIdFirst" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide2.xml"/>
  <Relationship Id="rIdSecond" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>
</Relationships>"""

    slide2_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sld xmlns:p="{P_NS}" xmlns:a="{A_NS}">
  <p:cSld>
    <p:spTree>
      <p:sp>
        <p:nvSpPr><p:cNvPr id="2" name="Title"/><p:nvPr><p:ph type="ctrTitle"/></p:nvPr></p:nvSpPr>
        <p:txBody><a:p><a:r><a:t>KDNA Work 旗舰评审</a:t></a:r></a:p></p:txBody>
      </p:sp>
      <p:sp>
        <p:nvSpPr><p:cNvPr id="3" name="Subtitle"/><p:nvPr><p:ph type="subTitle"/></p:nvPr></p:nvSpPr>
        <p:txBody>
          <a:p><a:r><a:t>零重依赖即开即阅预览</a:t></a:r></a:p>
          <a:p><a:r><a:t>面向知识工作者的交付物工作台</a:t></a:r></a:p>
        </p:txBody>
      </p:sp>
    </p:spTree>
  </p:cSld>
</p:sld>"""

    slide2_rels = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="{REL_NS}">
  <Relationship Id="rIdNotes" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide1.xml"/>
</Relationships>"""

    notes1_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:notes xmlns:p="{P_NS}" xmlns:a="{A_NS}">
  <p:cSld>
    <p:spTree>
      <p:sp>
        <p:nvSpPr><p:cNvPr id="2" name="Notes"/><p:nvPr><p:ph type="body"/></p:nvPr></p:nvSpPr>
        <p:txBody>
          <a:p><a:r><a:t>开场强调安全护栏与零外挂依赖。</a:t></a:r></a:p>
        </p:txBody>
      </p:sp>
      <p:sp>
        <p:nvSpPr><p:cNvPr id="3" name="SlideNum"/><p:nvPr><p:ph type="sldNum"/></p:nvPr></p:nvSpPr>
        <p:txBody><a:p><a:r><a:t>1</a:t></a:r></a:p></p:txBody>
      </p:sp>
    </p:spTree>
  </p:cSld>
</p:notes>"""

    slide1_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sld xmlns:p="{P_NS}" xmlns:a="{A_NS}">
  <p:cSld>
    <p:spTree>
      <p:sp>
        <p:nvSpPr><p:cNvPr id="2" name="Title"/><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>
        <p:txBody><a:p><a:r><a:t>核心里程碑</a:t></a:r></a:p></p:txBody>
      </p:sp>
      <p:grpSp>
        <p:sp>
          <p:nvSpPr><p:cNvPr id="4" name="GroupedBox"/><p:nvPr/></p:nvSpPr>
          <p:txBody><a:p><a:r><a:t>分组文本框要点</a:t></a:r></a:p></p:txBody>
        </p:sp>
      </p:grpSp>
      <p:graphicFrame>
        <a:graphic>
          <a:graphicData>
            <a:tbl>
              <a:tr>
                <a:tc><a:txBody><a:p><a:r><a:t>阶段</a:t></a:r></a:p></a:txBody></a:tc>
                <a:tc><a:txBody><a:p><a:r><a:t>状态</a:t></a:r></a:p></a:txBody></a:tc>
              </a:tr>
              <a:tr>
                <a:tc><a:txBody><a:p><a:r><a:t>M4 预览</a:t></a:r></a:p></a:txBody></a:tc>
                <a:tc><a:txBody><a:p><a:r><a:t>已完成</a:t></a:r></a:p></a:txBody></a:tc>
              </a:tr>
            </a:tbl>
          </a:graphicData>
        </a:graphic>
      </p:graphicFrame>
    </p:spTree>
  </p:cSld>
</p:sld>"""

    return _build_zip(
        {
            "ppt/presentation.xml": pres_xml,
            "ppt/_rels/presentation.xml.rels": pres_rels,
            "ppt/slides/slide2.xml": slide2_xml,
            "ppt/slides/_rels/slide2.xml.rels": slide2_rels,
            "ppt/notesSlides/notesSlide1.xml": notes1_xml,
            "ppt/slides/slide1.xml": slide1_xml,
        }
    )


# ── Extraction Tests ────────────────────────────────────────────────────────


def test_docx_extracts_headings_paragraphs_lists_and_tables_in_order(tmp_path: Path):
    doc_path = tmp_path / "review.docx"
    doc_path.write_bytes(_sample_docx_bytes())

    result = extract_office_preview("review.docx", [tmp_path], base_root=tmp_path)
    assert result["ok"] is True
    assert result["kind"] == "docx"
    assert result["filename"] == "review.docx"
    assert result["truncated"] is False

    blocks = result["blocks"]
    assert [b["type"] for b in blocks] == [
        "heading",
        "paragraph",
        "heading",
        "table",
        "list_item",
        "list_item",
    ]
    assert blocks[0] == {"type": "heading", "level": 1, "text": "季度经营复盘"}
    assert blocks[1] == {"type": "paragraph", "text": "本季度交付准时率提升至 96%。"}
    # Tracked deletion text must not leak into preview.
    assert "已删除草稿内容" not in blocks[1]["text"]
    assert blocks[2] == {"type": "heading", "level": 2, "text": "关键指标明细"}
    assert blocks[3] == {
        "type": "table",
        "rows": [
            ["指标", "目标", "实际"],
            ["交付准时率", "90%", "96%"],
        ],
    }
    assert blocks[4] == {"type": "list_item", "level": 0, "ordered": False, "text": "保持周度质量评审"}
    assert blocks[5] == {"type": "list_item", "level": 0, "ordered": True, "text": "第一步：冻结发布清单"}

    stats = result["stats"]
    assert stats["paragraphs"] == 5
    assert stats["tables"] == 1
    assert stats["characters"] > 0


def test_pptx_extracts_presentation_order_titles_body_tables_and_notes(tmp_path: Path):
    deck_path = tmp_path / "deck.pptx"
    deck_path.write_bytes(_sample_pptx_bytes())

    result = extract_office_preview("deck.pptx", [tmp_path], base_root=tmp_path)
    assert result["ok"] is True
    assert result["kind"] == "pptx"
    assert result["slide_count"] == 2
    assert result["truncated"] is False

    slides = result["slides"]
    assert len(slides) == 2

    # First slide comes from slide2.xml per presentation.xml order.
    assert slides[0]["index"] == 1
    assert slides[0]["title"] == "KDNA Work 旗舰评审"
    assert slides[0]["body_lines"] == ["零重依赖即开即阅预览", "面向知识工作者的交付物工作台"]
    assert slides[0]["tables"] == []
    assert slides[0]["notes"] == "开场强调安全护栏与零外挂依赖。"

    # Second slide comes from slide1.xml and includes grouped shape + table.
    assert slides[1]["index"] == 2
    assert slides[1]["title"] == "核心里程碑"
    assert slides[1]["body_lines"] == ["分组文本框要点"]
    assert slides[1]["tables"] == [[["阶段", "状态"], ["M4 预览", "已完成"]]]
    assert slides[1]["notes"] == ""


def test_pptx_falls_back_to_natural_slide_numeric_order():
    def _slide(title: str) -> str:
        return (
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<p:sld xmlns:p="{P_NS}" xmlns:a="{A_NS}"><p:cSld><p:spTree>'
            f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="T"/><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
            f"<p:txBody><a:p><a:r><a:t>{title}</a:t></a:r></a:p></p:txBody></p:sp>"
            f"</p:spTree></p:cSld></p:sld>"
        )

    raw = _build_zip(
        {
            "ppt/slides/slide10.xml": _slide("Tenth"),
            "ppt/slides/slide2.xml": _slide("Second"),
            "ppt/slides/slide1.xml": _slide("First"),
        }
    )
    res = extract_office_preview_bytes(raw, filename="natural.pptx")
    assert [s["title"] for s in res["slides"]] == ["First", "Second", "Tenth"]
    assert res["slide_count"] == 3


# ── Zip Bomb & Guardrail Tests ──────────────────────────────────────────────


def test_default_limits_match_security_spec():
    assert MAX_ARCHIVE_BYTES == 25 * 1024 * 1024
    assert MAX_ENTRY_BYTES == 4 * 1024 * 1024
    assert MAX_TOTAL_UNCOMPRESSED_BYTES == 16 * 1024 * 1024
    assert MAX_ENTRY_COUNT == 500


def test_rejects_single_xml_entry_zip_bomb():
    # Highly compressible 4.5 MiB XML entry compresses to a few kilobytes.
    huge_text = "A" * (4 * 1024 * 1024 + 65_536)
    doc_xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:document xmlns:w="{W_NS}"><w:body><w:p><w:r><w:t>{huge_text}</w:t></w:r></w:p></w:body></w:document>'
    )
    bomb_bytes = _build_zip({"word/document.xml": doc_xml})
    assert len(bomb_bytes) < 512 * 1024  # tiny zip, huge decompressed entry

    with pytest.raises(OfficePreviewError) as exc_info:
        extract_office_preview_bytes(bomb_bytes, filename="bomb.docx")
    assert exc_info.value.code == "zip_entry_too_large"
    assert exc_info.value.status_code == 413


def test_rejects_total_uncompressed_xml_zip_bomb():
    # Six slides each ~3 MiB (< 4 MiB single entry cap), totaling ~18 MiB (> 16 MiB total cap).
    chunk = "B" * (3 * 1024 * 1024)
    entries: dict[str, str | bytes] = {}
    for idx in range(1, 7):
        entries[f"ppt/slides/slide{idx}.xml"] = (
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<p:sld xmlns:p="{P_NS}" xmlns:a="{A_NS}"><p:cSld><p:spTree>'
            f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="T"/><p:nvPr/></p:nvSpPr>'
            f"<p:txBody><a:p><a:r><a:t>{chunk}</a:t></a:r></a:p></p:txBody></p:sp>"
            f"</p:spTree></p:cSld></p:sld>"
        )
    bomb_bytes = _build_zip(entries)
    assert len(bomb_bytes) < 1024 * 1024

    with pytest.raises(OfficePreviewError) as exc_info:
        extract_office_preview_bytes(bomb_bytes, filename="multi_bomb.pptx")
    assert exc_info.value.code == "zip_bomb_detected"
    assert exc_info.value.status_code == 413


def test_rejects_excessive_entry_count():
    entries = {f"extra/item_{i}.txt": "x" for i in range(MAX_ENTRY_COUNT + 5)}
    entries["word/document.xml"] = (
        f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{W_NS}"><w:body/></w:document>'
    )
    raw = _build_zip(entries)
    with pytest.raises(OfficePreviewError) as exc_info:
        extract_office_preview_bytes(raw, filename="many.docx")
    assert exc_info.value.code == "zip_entry_limit_exceeded"
    assert exc_info.value.status_code == 413


def test_rejects_archive_exceeding_size_limit():
    sample = _sample_docx_bytes()
    with pytest.raises(OfficePreviewError) as exc_info:
        extract_office_preview_bytes(sample, filename="big.docx", max_archive_bytes=128)
    assert exc_info.value.code == "archive_too_large"
    assert exc_info.value.status_code == 413


# ── Anti-XXE / DTD Tests ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("filename", "entry_name", "payload"),
    [
        (
            "xxe.docx",
            "word/document.xml",
            (
                f'<?xml version="1.0" encoding="UTF-8"?>'
                f'<!DOCTYPE foo [ <!ENTITY xxe SYSTEM "file:///etc/passwd"> ]>'
                f'<w:document xmlns:w="{W_NS}"><w:body><w:p><w:r><w:t>&xxe;</w:t></w:r></w:p></w:body></w:document>'
            ),
        ),
        (
            "billion_laughs.docx",
            "word/document.xml",
            (
                f'<?xml version="1.0" encoding="UTF-8"?>'
                f'<!DOCTYPE lolz [ <!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;"> ]>'
                f'<w:document xmlns:w="{W_NS}"><w:body><w:p><w:r><w:t>&lol2;</w:t></w:r></w:p></w:body></w:document>'
            ),
        ),
        (
            "xxe_slide.pptx",
            "ppt/slides/slide1.xml",
            (
                f'<?xml version="1.0" encoding="UTF-8"?>'
                f'<!DOCTYPE sld [ <!ENTITY secret SYSTEM "http://127.0.0.1:9/leak"> ]>'
                f'<p:sld xmlns:p="{P_NS}" xmlns:a="{A_NS}"><p:cSld><p:spTree/></p:cSld></p:sld>'
            ),
        ),
    ],
)
def test_rejects_xxe_and_entity_declarations_fail_closed(filename: str, entry_name: str, payload: str):
    raw = _build_zip({entry_name: payload})
    with pytest.raises(OfficePreviewError) as exc_info:
        extract_office_preview_bytes(raw, filename=filename)
    assert exc_info.value.code == "unsafe_xml_entity"
    assert exc_info.value.status_code == 400


def test_rejects_utf16_encoded_entity_declaration():
    xml_text = (
        f'<?xml version="1.0" encoding="UTF-16"?>'
        f'<!ENTITY xxe SYSTEM "file:///etc/passwd">'
        f'<w:document xmlns:w="{W_NS}"><w:body/></w:document>'
    )
    raw = _build_zip({"word/document.xml": xml_text.encode("utf-16")})
    with pytest.raises(OfficePreviewError) as exc_info:
        extract_office_preview_bytes(raw, filename="utf16_xxe.docx")
    assert exc_info.value.code == "unsafe_xml_entity"


# ── Path Traversal & Symlink Escape Tests ───────────────────────────────────


def test_rejects_path_traversal_and_symlink_escape(tmp_path: Path):
    ws = tmp_path / "workspace"
    outside = tmp_path / "outside"
    ws.mkdir()
    outside.mkdir()

    secret = outside / "secret.docx"
    secret.write_bytes(_sample_docx_bytes())

    # 1. Relative traversal `../outside/secret.docx`
    with pytest.raises(OfficePreviewError) as exc_rel:
        resolve_office_path("../outside/secret.docx", [ws], base_root=ws)
    assert exc_rel.value.code == "path_escapes_workspace"
    assert exc_rel.value.status_code == 403

    # 2. Absolute path outside workspace
    with pytest.raises(OfficePreviewError) as exc_abs:
        resolve_office_path(str(secret), [ws], base_root=ws)
    assert exc_abs.value.code == "path_escapes_workspace"
    assert exc_abs.value.status_code == 403

    # 3. File symlink inside workspace pointing outside
    sym_file = ws / "link.docx"
    sym_file.symlink_to(secret)
    with pytest.raises(OfficePreviewError) as exc_sym:
        resolve_office_path("link.docx", [ws], base_root=ws)
    assert exc_sym.value.code == "path_escapes_workspace"
    assert exc_sym.value.status_code == 403

    # 4. Directory symlink inside workspace pointing outside
    sym_dir = ws / "escape_dir"
    sym_dir.symlink_to(outside)
    with pytest.raises(OfficePreviewError) as exc_dir:
        resolve_office_path("escape_dir/secret.docx", [ws], base_root=ws)
    assert exc_dir.value.code == "path_escapes_workspace"
    assert exc_dir.value.status_code == 403


# ── Corrupt File Tests ──────────────────────────────────────────────────────


def test_corrupt_and_unsupported_files_fail_gracefully(tmp_path: Path):
    bad_zip = tmp_path / "broken.docx"
    bad_zip.write_bytes(b"definitely-not-a-zip-file")
    with pytest.raises(OfficePreviewError) as exc_zip:
        extract_office_preview("broken.docx", [tmp_path], base_root=tmp_path)
    assert exc_zip.value.code == "corrupt_office_file"
    assert exc_zip.value.status_code == 422

    empty_file = tmp_path / "empty.pptx"
    empty_file.write_bytes(b"")
    with pytest.raises(OfficePreviewError) as exc_empty:
        extract_office_preview("empty.pptx", [tmp_path], base_root=tmp_path)
    assert exc_empty.value.code == "corrupt_office_file"

    missing_doc = tmp_path / "no_doc.docx"
    missing_doc.write_bytes(_build_zip({"other.xml": "<root/>"}))
    with pytest.raises(OfficePreviewError) as exc_missing:
        extract_office_preview("no_doc.docx", [tmp_path], base_root=tmp_path)
    assert exc_missing.value.code == "corrupt_office_file"

    bad_xml = tmp_path / "malformed.docx"
    bad_xml.write_bytes(_build_zip({"word/document.xml": "<w:document><unclosed>"}))
    with pytest.raises(OfficePreviewError) as exc_xml:
        extract_office_preview("malformed.docx", [tmp_path], base_root=tmp_path)
    assert exc_xml.value.code == "corrupt_office_file"

    legacy = tmp_path / "legacy.doc"
    legacy.write_bytes(b"legacy binary")
    with pytest.raises(OfficePreviewError) as exc_legacy:
        extract_office_preview("legacy.doc", [tmp_path], base_root=tmp_path)
    assert exc_legacy.value.code == "unsupported_office_format"
    assert exc_legacy.value.status_code == 415


# ── HTTP Route & Protected Session Auth Tests ───────────────────────────────


class _FakeAssistantAccess:
    """Minimal stand-in mirroring `AssistantAccess.check(session_id, lease)` semantics."""

    def __init__(self, protected_sessions: set[str], valid_context: str = "valid-ctx") -> None:
        self.protected_sessions = protected_sessions
        self.valid_context = valid_context
        self.checked_calls: list[tuple[str, Any]] = []

    def authenticate(self, context: str) -> AssistantLease:
        if context == self.valid_context:
            return AssistantLease(subject="owner-1", context=context)
        raise AssistantIdentityError("account_context_changed")

    def check(self, session_id: str, lease: Any = None) -> str:
        self.checked_calls.append((session_id, lease))
        if session_id in self.protected_sessions:
            if lease is None or getattr(lease, "context", "") != self.valid_context:
                raise AssistantIdentityError("assistant_session_unavailable")
            return "assistant-1"
        return ""


class _FakeManager:
    def __init__(
        self,
        sessions: dict[str, Path],
        *,
        protected_sessions: set[str] | None = None,
        default_workspace: Path | None = None,
    ) -> None:
        self._sessions = sessions
        self.default_workspace = str(default_workspace) if default_workspace else None
        self.current_workspace = self.default_workspace
        self.assistant_access = _FakeAssistantAccess(protected_sessions or set())

    def _artifact_session_record(self, session_id: str) -> Any:
        ws = self._sessions.get(session_id)
        if ws is None:
            return None
        return SimpleNamespace(session_id=session_id, workspace=str(ws), extra_roots=[])

    def _artifact_roots(self, session_id: str, record: Any) -> list[Path]:
        return [Path(record.workspace).resolve()]

    def checked_artifact_snapshot(
        self, session_id: str, path: str, *, history: bool = False, reply_id: str | None = None
    ) -> dict[str, Any] | None:
        return None


def test_http_route_serves_docx_and_pptx_and_enforces_security_boundaries(tmp_path: Path):
    ws = tmp_path / "ws"
    protected_ws = tmp_path / "protected_ws"
    outside = tmp_path / "outside"
    ws.mkdir()
    protected_ws.mkdir()
    outside.mkdir()

    (ws / "plan.docx").write_bytes(_sample_docx_bytes())
    (ws / "slides.pptx").write_bytes(_sample_pptx_bytes())
    (ws / "corrupt.docx").write_bytes(b"corrupt")
    (outside / "secret.docx").write_bytes(_sample_docx_bytes())
    (ws / "escape.docx").symlink_to(outside / "secret.docx")
    (protected_ws / "private.docx").write_bytes(_sample_docx_bytes())

    manager = _FakeManager(
        {"sess-open": ws, "sess-protected": protected_ws},
        protected_sessions={"sess-protected"},
        default_workspace=ws,
    )
    app = FastAPI()
    register_office_preview_routes(app, manager)
    client = TestClient(app)

    # 1. Ordinary DOCX preview succeeds with privacy headers.
    r_docx = client.get("/v1/files/office-preview", params={"path": "plan.docx", "session_id": "sess-open"})
    assert r_docx.status_code == 200
    assert r_docx.headers["cache-control"] == "private, no-store"
    assert r_docx.headers["x-content-type-options"] == "nosniff"
    docx_data = r_docx.json()
    assert docx_data["ok"] is True
    assert docx_data["kind"] == "docx"
    assert docx_data["stats"]["tables"] == 1

    # 2. Ordinary PPTX preview succeeds.
    r_pptx = client.get("/v1/files/office-preview", params={"path": "slides.pptx", "session_id": "sess-open"})
    assert r_pptx.status_code == 200
    pptx_data = r_pptx.json()
    assert pptx_data["ok"] is True
    assert pptx_data["kind"] == "pptx"
    assert pptx_data["slide_count"] == 2
    assert pptx_data["slides"][0]["notes"] == "开场强调安全护栏与零外挂依赖。"

    # 3. Path traversal rejected (403).
    r_trav = client.get(
        "/v1/files/office-preview",
        params={"path": "../outside/secret.docx", "session_id": "sess-open"},
    )
    assert r_trav.status_code == 403
    assert r_trav.json()["code"] == "path_escapes_workspace"

    # 4. Symlink escape rejected (403).
    r_sym = client.get(
        "/v1/files/office-preview",
        params={"path": "escape.docx", "session_id": "sess-open"},
    )
    assert r_sym.status_code == 403
    assert r_sym.json()["code"] == "path_escapes_workspace"

    # 5. Corrupt file returns 422 gracefully.
    r_bad = client.get(
        "/v1/files/office-preview",
        params={"path": "corrupt.docx", "session_id": "sess-open"},
    )
    assert r_bad.status_code == 422
    assert r_bad.json()["code"] == "corrupt_office_file"

    # 6. Protected session WITHOUT valid assistant lease is rejected 403 fail-closed.
    r_denied = client.get(
        "/v1/files/office-preview",
        params={"path": "private.docx", "session_id": "sess-protected"},
    )
    assert r_denied.status_code == 403
    assert r_denied.json()["ok"] is False
    assert r_denied.json()["code"] == "assistant_session_unavailable"

    # 7. Protected session with INVALID assistant context is rejected 403.
    r_wrong = client.get(
        "/v1/files/office-preview",
        params={"path": "private.docx", "session_id": "sess-protected"},
        headers={"X-Assistant-Context": "stale-or-wrong"},
    )
    assert r_wrong.status_code == 403

    # 8. Protected session WITH valid assistant context succeeds.
    r_allowed = client.get(
        "/v1/files/office-preview",
        params={"path": "private.docx", "session_id": "sess-protected"},
        headers={"X-Assistant-Context": "valid-ctx"},
    )
    assert r_allowed.status_code == 200
    assert r_allowed.json()["kind"] == "docx"


def test_streaming_reader_stops_spoofed_zip_header_bomb(monkeypatch: pytest.MonkeyPatch):
    """Even if ZipInfo.file_size is spoofed low, bounded streaming aborts over the limit."""
    small_xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:document xmlns:w="{W_NS}"><w:body><w:p><w:r><w:t>ok</w:t></w:r></w:p></w:body></w:document>'
    )
    raw = _build_zip({"word/document.xml": small_xml})

    # Simulate a crafted stream whose actual decompressed payload vastly exceeds its ZipInfo.file_size.
    def fake_open(self: zipfile.ZipFile, name: Any, mode: str = "r", *args: Any, **kwargs: Any) -> io.BytesIO:
        return io.BytesIO(b"Z" * (200 * 1024))

    monkeypatch.setattr(zipfile.ZipFile, "open", fake_open)
    with pytest.raises(OfficePreviewError) as exc_info:
        extract_office_preview_bytes(
            raw,
            filename="spoofed.docx",
            max_entry_bytes=64 * 1024,
            max_total_uncompressed_bytes=128 * 1024,
        )
    assert exc_info.value.code == "zip_entry_too_large"
    assert exc_info.value.status_code == 413


def test_rejects_xxe_in_secondary_xml_styles_and_notes():
    xxe_styles = '<?xml version="1.0"?><!DOCTYPE s [<!ENTITY x SYSTEM "file:///etc/hosts">]><w:styles xmlns:w="' + W_NS + '"/>'
    doc_xml = f'<?xml version="1.0"?><w:document xmlns:w="{W_NS}"><w:body><w:p><w:r><w:t>ok</w:t></w:r></w:p></w:body></w:document>'
    raw_docx = _build_zip({"word/document.xml": doc_xml, "word/styles.xml": xxe_styles})
    with pytest.raises(OfficePreviewError) as exc_docx:
        extract_office_preview_bytes(raw_docx, filename="xxe_styles.docx")
    assert exc_docx.value.code == "unsafe_xml_entity"

    slide_xml = f'<?xml version="1.0"?><p:sld xmlns:p="{P_NS}" xmlns:a="{A_NS}"><p:cSld><p:spTree/></p:cSld></p:sld>'
    slide_rels = (
        f'<?xml version="1.0"?><Relationships xmlns="{REL_NS}">'
        f'<Relationship Id="rN" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide1.xml"/>'
        f"</Relationships>"
    )
    xxe_notes = f'<?xml version="1.0"?><!DOCTYPE n [<!ENTITY x SYSTEM "file:///etc/hosts">]><p:notes xmlns:p="{P_NS}" xmlns:a="{A_NS}"/>'
    raw_pptx = _build_zip(
        {
            "ppt/slides/slide1.xml": slide_xml,
            "ppt/slides/_rels/slide1.xml.rels": slide_rels,
            "ppt/notesSlides/notesSlide1.xml": xxe_notes,
        }
    )
    with pytest.raises(OfficePreviewError) as exc_pptx:
        extract_office_preview_bytes(raw_pptx, filename="xxe_notes.pptx")
    assert exc_pptx.value.code == "unsafe_xml_entity"


def test_real_session_manager_integration_and_protected_session_isolation(tmp_path: Path):
    """Verify `register_office_preview_routes` directly against a real `SessionManager`."""
    from coworker.server.manager import SessionManager
    from coworker.sessions import SessionRecord

    ws = tmp_path / "workspace"
    ws.mkdir()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (ws / "brief.docx").write_bytes(_sample_docx_bytes())
    (ws / "brief.pptx").write_bytes(_sample_pptx_bytes())

    manager = SessionManager(workspace=str(ws), data_dir=data_dir)
    manager.session_store.save(
        SessionRecord(session_id="normal-s1", workspace=str(ws), model="", mode="")
    )
    manager.session_store.save(
        SessionRecord(
            session_id="protected-s1",
            workspace=str(ws),
            model="",
            mode="",
            assistant_id="asst-private-1",
        ),
        _create_assistant=True,
    )

    app = FastAPI()
    register_office_preview_routes(app, manager)
    client = TestClient(app)

    ok_resp = client.get(
        "/v1/files/office-preview",
        params={"path": "brief.docx", "session_id": "normal-s1"},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["kind"] == "docx"

    pptx_resp = client.get(
        "/v1/files/office-preview",
        params={"path": "brief.pptx", "session_id": "normal-s1"},
    )
    assert pptx_resp.status_code == 200
    assert pptx_resp.json()["kind"] == "pptx"

    # Protected assistant-bound session must be rejected without a live matching lease.
    denied = client.get(
        "/v1/files/office-preview",
        params={"path": "brief.docx", "session_id": "protected-s1"},
    )
    assert denied.status_code == 403
    assert denied.json()["ok"] is False
    assert denied.json()["code"] == "assistant_session_unavailable"


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_p1_2_bomless_utf16_doctype_and_entity_blocked_by_expat(encoding: str) -> None:
    """P1-2 regression: BOM-less UTF-16LE/BE XML with DOCTYPE/ENTITY must raise unsafe_xml_entity."""
    evil_xml = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE foo [ <!ENTITY xxe "INJECTED_ENTITY_TEXT"> ]>'
        f'<w:document xmlns:w="{W_NS}"><w:body><w:p><w:r><w:t>&xxe;</w:t></w:r></w:p></w:body></w:document>'
    ).encode(encoding)
    assert not evil_xml.startswith((b"\xff\xfe", b"\xfe\xff"))
    docx_bytes = _build_zip({"word/document.xml": evil_xml})
    with pytest.raises(OfficePreviewError) as exc_info:
        extract_office_preview_bytes(docx_bytes, filename="evil-utf16.docx")
    assert exc_info.value.code == "unsafe_xml_entity"


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_p1_2_valid_bomless_utf16_docx_parses_cleanly(encoding: str) -> None:
    """Valid BOM-less UTF-16LE/BE XML without DTD/ENTITY still extracts cleanly via Expat."""
    good_xml = (
        '<?xml version="1.0"?>'
        f'<w:document xmlns:w="{W_NS}"><w:body><w:p><w:r><w:t>Safe UTF16 &amp; Content</w:t></w:r></w:p></w:body></w:document>'
    ).encode(encoding)
    docx_bytes = _build_zip({"word/document.xml": good_xml})
    result = extract_office_preview_bytes(docx_bytes, filename="good-utf16.docx")
    assert result["ok"] is True
    assert result["blocks"][0]["text"] == "Safe UTF16 & Content"


def test_p2_2_extract_office_preview_file_enforces_o_nofollow(tmp_path: Path) -> None:
    """P2-2 regression: direct file open uses O_NOFOLLOW to close final-component symlink TOCTOU."""
    from coworker.office_preview import extract_office_preview_file

    real_file = tmp_path / "real.docx"
    real_file.write_bytes(_sample_docx_bytes())
    link_path = tmp_path / "swap.docx"
    link_path.symlink_to(real_file)

    with pytest.raises(OfficePreviewError) as exc_info:
        extract_office_preview_file(link_path)
    assert exc_info.value.code == "symlink_escape"
    assert exc_info.value.status_code == 403


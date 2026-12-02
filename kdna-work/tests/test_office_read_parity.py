"""Tests for symmetric Office document reading (read_docx, read_pptx, read_pdf, read_xlsx)
and deterministic Excel cached formula value population on create_xlsx."""

from __future__ import annotations

import io
from pathlib import Path
import zipfile

from docx import Document
from openpyxl import load_workbook
from pptx import Presentation
from pptx.util import Inches
from pypdf import PdfWriter
import pytest

from coworker.permissions import Mode, PermissionEngine
from coworker.roots import RootDir
from coworker.recovery import write_targets
from coworker.risk import RiskClass, classify
from coworker.tools.office_docs import office_document_tools
from coworker.tools.registry import ToolRegistry


def _registry(workspace: Path, *, roots=None) -> ToolRegistry:
    reg = ToolRegistry()
    root_list = roots if roots is not None else [RootDir(path=str(workspace), writable=True)]
    reg.register_all(office_document_tools(root_list))
    return reg


def _add_docx_comments(docx_path: Path, comments_xml: str) -> None:
    """Append word/comments.xml into an existing .docx zip archive for test coverage."""
    original = docx_path.read_bytes()
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(original), "r") as zin:
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                zout.writestr(info, zin.read(info.filename))
            zout.writestr("word/comments.xml", comments_xml.encode("utf-8"))
    docx_path.write_bytes(buf.getvalue())


def test_read_docx_returns_headings_paragraphs_tables_styles_and_comments(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "brief.docx"
    doc = Document()
    doc.add_heading("Executive Overview", level=1)
    doc.add_paragraph("Quarterly results exceeded target by 14%.", style="Normal")
    doc.add_heading("Action Items", level=2)
    doc.add_paragraph("Finalize Q3 hiring budget.", style="List Bullet")
    tbl = doc.add_table(rows=2, cols=2)
    tbl.style = "Table Grid"
    tbl.cell(0, 0).text = "Owner"
    tbl.cell(0, 1).text = "Status"
    tbl.cell(1, 0).text = "Alex"
    tbl.cell(1, 1).text = "Done"
    doc.save(target)

    _add_docx_comments(
        target,
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:comment w:id="1" w:author="Reviewer" w:date="2026-09-01T10:00:00Z">'
        "<w:p><w:r><w:t>Double-check Q3 variance.</w:t></w:r></w:p>"
        "</w:comment></w:comments>",
    )

    reg = _registry(ws)
    res = reg.execute("office_document", {"action": "read_docx", "path": "brief.docx"})
    assert res["ok"] is True, res
    assert res["action"] == "read_docx"
    assert len(res["headings"]) == 2
    assert res["headings"][0]["level"] == 1
    assert res["headings"][0]["text"] == "Executive Overview"
    assert res["headings"][1]["level"] == 2
    assert any("Quarterly results" in p["text"] for p in res["paragraphs"])
    assert len(res["tables"]) == 1
    assert res["tables"][0]["rows"] == [["Owner", "Status"], ["Alex", "Done"]]
    assert "Heading 1" in res["styles"]
    assert res["comments"] == [
        {
            "id": "1",
            "author": "Reviewer",
            "date": "2026-09-01T10:00:00Z",
            "text": "Double-check Q3 variance.",
        }
    ]
    assert classify("office_document", {"action": "read_docx"}) is RiskClass.READ
    assert write_targets("office_document", {"action": "read_docx", "path": "brief.docx"}) == []


def test_read_pptx_extracts_slides_titles_shapes_tables_and_speaker_notes(tmp_path: Path):
    ws = tmp_path / "ws"
    readonly = tmp_path / "readonly"
    ws.mkdir()
    readonly.mkdir()

    # Build a rich PPTX with title, body shapes, table, and speaker notes.
    deck_path = readonly / "review.pptx"
    prs = Presentation()
    slide1 = prs.slides.add_slide(prs.slide_layouts[1])
    slide1.shapes.title.text = "Q3 Product Strategy"
    slide1.placeholders[1].text = "Expand local-first reliability\nShip multilingual STT"
    slide1.notes_slide.notes_text_frame.text = "Mention benchmark gains during Q&A."

    slide2 = prs.slides.add_slide(prs.slide_layouts[5])
    slide2.shapes.title.text = "Milestone Table"
    table_shape = slide2.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(6), Inches(2))
    table_shape.table.cell(0, 0).text = "Track"
    table_shape.table.cell(0, 1).text = "ETA"
    table_shape.table.cell(1, 0).text = "Office Parity"
    table_shape.table.cell(1, 1).text = "Wave 3"
    slide2.notes_slide.notes_text_frame.text = "Highlight zero-None Excel formula cache."
    prs.save(deck_path)

    roots = [RootDir(path=str(ws), writable=True), RootDir(path=str(readonly), writable=False)]
    reg = _registry(ws, roots=roots)
    args = {"action": "read_pptx", "path": str(deck_path)}

    # Allowed in read-only Plan/Discuss modes and on read-only roots.
    for mode in (Mode.PLAN, Mode.DISCUSS):
        pe = PermissionEngine(workspace_root=ws, roots=roots, mode=mode)
        assert pe.evaluate("office_document", args, reg.get("office_document").metadata).allowed
    assert classify("office_document", args) is RiskClass.READ
    assert write_targets("office_document", args) == []

    res = reg.execute("office_document", args)
    assert res["ok"] is True, res
    assert res["action"] == "read_pptx"
    assert res["slide_count"] == 2
    assert res["slides"][0]["title"] == "Q3 Product Strategy"
    assert any("multilingual STT" in sh["text"] for sh in res["slides"][0]["shapes"])
    assert res["slides"][0]["notes"] == "Mention benchmark gains during Q&A."
    assert res["slides"][1]["title"] == "Milestone Table"
    assert res["slides"][1]["tables"][0]["rows"] == [
        ["Track", "ETA"],
        ["Office Parity", "Wave 3"],
    ]
    assert res["slides"][1]["notes"] == "Highlight zero-None Excel formula cache."
    assert res["stats"]["notes"] == 2

    # Round-trip a deck created by create_pptx.
    created = reg.execute(
        "office_document",
        {
            "action": "create_pptx",
            "path": "generated.pptx",
            "title": "Launch Deck",
            "spec": {
                "slides": [
                    {
                        "layout": "bullets",
                        "title": "Highlights",
                        "bullets": ["Fast offline voice", "Multi-language diagnostics"],
                        "notes": "Keep this slide under 60 seconds.",
                    }
                ]
            },
        },
    )
    assert created["ok"] is True, created
    rd = reg.execute("office_document", {"action": "read_pptx", "path": "generated.pptx"})
    assert rd["ok"] is True, rd
    assert rd["slide_count"] >= 1
    assert any("Keep this slide under 60 seconds." in s["notes"] for s in rd["slides"])


def test_read_pdf_returns_page_indexed_text_and_metadata(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    reg = _registry(ws)

    # Create a real multi-section PDF via create_pdf and stamp metadata via pypdf.
    created = reg.execute(
        "office_document",
        {
            "action": "create_pdf",
            "path": "report.pdf",
            "title": "Annual Engineering Review",
            "subtitle": "FY2026 Summary",
            "spec": {
                "sections": [
                    {
                        "heading": "Reliability",
                        "paragraphs": [
                            "All core checks passed across macOS, Linux, and Windows.",
                        ],
                    }
                ]
            },
        },
    )
    assert created["ok"] is True, created

    # Add explicit PDF metadata to verify metadata extraction.
    from pypdf import PdfReader

    writer = PdfWriter()
    for page in PdfReader(ws / "report.pdf").pages:
        writer.add_page(page)
    writer.add_metadata({"/Title": "Annual Engineering Review", "/Author": "Work QA"})
    with open(ws / "report.pdf", "wb") as fh:
        writer.write(fh)

    args = {"action": "read_pdf", "path": "report.pdf"}
    assert classify("office_document", args) is RiskClass.READ
    assert write_targets("office_document", args) == []
    pe = PermissionEngine(workspace_root=ws, mode=Mode.PLAN)
    assert pe.evaluate("office_document", args, reg.get("office_document").metadata).allowed

    res = reg.execute("office_document", args)
    assert res["ok"] is True, res
    assert res["action"] == "read_pdf"
    assert res["page_count"] >= 1
    assert res["metadata"]["title"] == "Annual Engineering Review"
    assert res["metadata"]["author"] == "Work QA"
    assert res["pages"][0]["page"] == 1
    assert "Reliability" in res["pages"][0]["text"]
    assert res["pages"][0]["char_count"] == len(res["pages"][0]["text"])

    # Symlink escape outside workspace is refused for read_pdf & read_pptx too.
    outside_pdf = tmp_path / "secret.pdf"
    outside_pdf.write_bytes((ws / "report.pdf").read_bytes())
    (ws / "escape.pdf").symlink_to(outside_pdf)
    blocked = reg.execute("office_document", {"action": "read_pdf", "path": "escape.pdf"})
    assert blocked["ok"] is False and blocked.get("refused") is True


def test_create_xlsx_populates_cached_formula_values_for_openpyxl_and_read_xlsx(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    reg = _registry(ws)

    res = reg.execute(
        "office_document",
        {
            "action": "create_xlsx",
            "path": "model.xlsx",
            "spec": {
                "sheets": [
                    {
                        "name": "Revenue",
                        "headers": ["Region", "Sales", "Cost", "Profit", "Tier"],
                        "rows": [
                            ["North", 100, 60, "=B2-C2", '=IF(D2>=40, "High", "Low")'],
                            ["South", 200, 120, "=B3-C3", '=IF(D3>=40, "High", "Low")'],
                            ["West", 50, 35, "=B4-C4", '=IF(D4>=40, "High", "Low")'],
                        ],
                        "summary_row": [
                            "Total",
                            "=SUM(B2:B4)",
                            "=AVERAGE(C2:C4)",
                            "=MAX(D2:D4)",
                            "=COUNT(B2:B4)",
                        ],
                    },
                    {
                        "name": "KPIs",
                        "headers": ["Metric", "Value"],
                        "rows": [
                            ["Min Profit", "=MIN(Revenue!D2:D4)"],
                            ["Profit Margin", "=ROUND((Revenue!B5 - SUM(Revenue!C2:C4)) / Revenue!B5, 4)"],
                            ["High Tier Sales", '=SUMIF(Revenue!E2:E4, "High", Revenue!B2:B4)'],
                            ["Safe Div", "=IFERROR(10/0, 99)"],
                        ],
                    },
                ]
            },
        },
    )
    assert res["ok"] is True, res
    assert res["formula_count"] == 14
    assert res["formula_cached_count"] == 14

    # Verify openpyxl data_only=True reads real cached values (zero None!) AND data_only=False keeps formulas.
    wb_val = load_workbook(ws / "model.xlsx", data_only=True)
    wb_frm = load_workbook(ws / "model.xlsx", data_only=False)
    try:
        rev_v = wb_val["Revenue"]
        rev_f = wb_frm["Revenue"]
        assert rev_f["D2"].value == "=B2-C2"
        assert rev_v["D2"].value == 40
        assert rev_v["D3"].value == 80
        assert rev_v["D4"].value == 15
        assert rev_v["E2"].value == "High"
        assert rev_v["E4"].value == "Low"
        assert rev_v["B5"].value == 350
        assert rev_v["C5"].value == pytest.approx(215 / 3)
        assert rev_v["D5"].value == 80
        assert rev_v["E5"].value == 3

        kpi_v = wb_val["KPIs"]
        assert kpi_v["B2"].value == 15
        assert kpi_v["B3"].value == pytest.approx(round((350 - 215) / 350, 4))
        assert kpi_v["B4"].value == 300
        assert kpi_v["B5"].value == 99
    finally:
        wb_val.close()
        wb_frm.close()

    # Verify office_document(action="read_xlsx") sees cached values on EVERY formula cell.
    rd = reg.execute("office_document", {"action": "read_xlsx", "path": "model.xlsx"})
    assert rd["ok"] is True, rd
    for sheet in rd["sheets"]:
        for entry in sheet["formulas"]:
            assert entry["value"] is not None, f"Missing cached value for {sheet['name']}!{entry['cell']}"

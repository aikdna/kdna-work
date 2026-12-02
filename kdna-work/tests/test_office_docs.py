"""Comprehensive tests for out-of-the-box Office generation stack, safe `.xlsx` preview,
and fail-closed security guardrails (Zip-Bomb, XXE, path traversal, symlink escape,
protected paths, read-only roots, dangerous extensions, atomic replacement, and packaging).
"""

from __future__ import annotations

import io
import json
import os
import stat
import sys
import zipfile
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from coworker.agents.base import AgentContext
from coworker.agents.cowork import cowork_agent
from coworker.catalog import expand
from coworker.engine import ApprovalOutcome, EventType
from coworker.office_preview import (
    MAX_ENTRY_COUNT,
    SUPPORTED_OFFICE_EXTENSIONS,
    OfficePreviewError,
    extract_office_preview,
    extract_office_preview_bytes,
    extract_office_preview_file,
)
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.recovery import write_targets
from coworker.roots import RootDir
from coworker.server import SessionManager
from coworker.server.office_preview_routes import register_office_preview_routes
from coworker.tools import ToolRegistry
from coworker.tools.office_docs import office_document_tools, resolve_pdf_fonts

S_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

REPO = Path(__file__).resolve().parents[1]


def _build_zip(entries: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            raw = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(name, raw)
    return buf.getvalue()


def _registry(ws: Path, roots: Any = None, *, capability: str = "files") -> ToolRegistry:
    ctx = AgentContext(workspace=ws, roots=roots)
    reg = ToolRegistry()
    reg.register_all(expand([capability], ctx))
    return reg


def _sample_xlsx_bytes() -> bytes:
    """Hand-crafted `.xlsx` ordering sheet2 before sheet1, with rich sharedStrings, inlineStr,
    booleans, sparse columns, and formulas (both with and without cached `<v>`)."""
    wb_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="{S_NS}" xmlns:r="{R_NS}">
  <sheets>
    <sheet name="总览汇总" sheetId="1" r:id="rIdFirst"/>
    <sheet name="明细数据" sheetId="2" r:id="rIdSecond"/>
  </sheets>
</workbook>"""

    wb_rels = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="{REL_NS}">
  <Relationship Id="rIdFirst" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>
  <Relationship Id="rIdSecond" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
</Relationships>"""

    shared_strings = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<sst xmlns="{S_NS}" count="3" uniqueCount="3">
  <si><t>区域</t></si>
  <si><r><t>华东</t></r><r><t>大区</t></r><rPh sb="0" eb="2"><t>huadong</t></rPh></si>
  <si><t>合计</t></si>
</sst>"""

    sheet2_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="{S_NS}">
  <sheetData>
    <row r="1">
      <c r="A1" t="s"><v>0</v></c>
      <c r="B1" t="inlineStr"><is><t>季度收入</t></is></c>
      <c r="D1" t="inlineStr"><is><t>达标</t></is></c>
    </row>
    <row r="2">
      <c r="A2" t="s"><v>1</v></c>
      <c r="B2"><v>1200</v></c>
      <c r="D2" t="b"><v>1</v></c>
    </row>
    <row r="3">
      <c r="A3" t="s"><v>2</v></c>
      <c r="B3"><f>SUM(B2:B2)</f><v>1200</v></c>
      <c r="C3"><f>AVERAGE(B2:B2)</f></c>
    </row>
  </sheetData>
</worksheet>"""

    sheet1_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<worksheet xmlns="{S_NS}">
  <sheetData>
    <row r="1">
      <c r="A1" t="inlineStr"><is><t>项目</t></is></c>
      <c r="B1" t="inlineStr"><is><t>金额</t></is></c>
    </row>
    <row r="2">
      <c r="A2" t="inlineStr"><is><t>云服务</t></is></c>
      <c r="B2"><v>850</v></c>
    </row>
  </sheetData>
</worksheet>"""

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/worksheets/sheet2.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        "</Types>"
    )
    root_rels = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{REL_NS}">'
        f'<Relationship Id="rId1" '
        f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        f'Target="xl/workbook.xml"/>'
        f"</Relationships>"
    )

    return _build_zip(
        {
            "[Content_Types].xml": content_types,
            "_rels/.rels": root_rels,
            "xl/workbook.xml": wb_xml,
            "xl/_rels/workbook.xml.rels": wb_rels,
            "xl/sharedStrings.xml": shared_strings,
            "xl/worksheets/sheet2.xml": sheet2_xml,
            "xl/worksheets/sheet1.xml": sheet1_xml,
        }
    )


# ── Catalog & Registration Tests ────────────────────────────────────────────


def test_office_document_registered_in_files_and_code_files(tmp_path: Path):
    for cap in ("files", "code_files"):
        reg = _registry(tmp_path, capability=cap)
        spec = reg.get("office_document")
        assert spec is not None, f"office_document missing from {cap}"
        assert spec.schema["function"]["name"] == "office_document"
        assert set(spec.schema["function"]["parameters"]["properties"]["action"]["enum"]) == {
            "create_docx",
            "create_xlsx",
            "create_pptx",
            "create_pdf",
            "replace_docx_text",
            "read_docx",
            "read_xlsx",
            "read_pptx",
            "read_pdf",
        }


# ── DOCX Reading ────────────────────────────────────────────────────────────


def test_read_docx_from_read_only_root_reports_source_coordinates(tmp_path: Path):
    from docx import Document

    workspace, reference = tmp_path / "workspace", tmp_path / "reference"
    workspace.mkdir()
    reference.mkdir()
    path = reference / "检修交接.docx"
    doc = Document()
    doc.add_paragraph()
    doc.add_heading("电梯检修交接", level=1)
    doc.add_table(rows=1, cols=2)
    table = doc.add_table(rows=3, cols=2)
    table.style = "Table Grid"
    table.cell(0, 0).text = "设备"
    table.cell(0, 1).text = "时间"
    table.cell(2, 0).text = "北楼电梯"
    table.cell(2, 1).text = "周五 16:30"
    doc.add_paragraph("完成后在值班表签名。", style="List Bullet")
    doc.save(path)
    original_bytes = path.read_bytes()
    roots = [RootDir(path=str(workspace), writable=True), RootDir(path=str(reference), writable=False)]
    registry = _registry(workspace, roots=roots)
    arguments = {"action": "read_docx", "path": str(path)}
    metadata = registry.get("office_document").metadata
    permissions = PermissionEngine(workspace_root=workspace, roots=roots, mode=Mode.DISCUSS)

    assert permissions.evaluate("office_document", arguments, metadata).allowed
    assert write_targets("office_document", arguments) == []
    result = registry.execute("office_document", arguments)
    assert result["ok"], result
    assert result["source"] == "current_workspace_file"
    assert not result["truncated"]
    assert result["blocks"] == [
        {"type": "heading", "level": 1, "text": "电梯检修交接", "block_number": 1,
         "paragraph_number": 2, "style_id": "Heading1"},
        {"type": "table", "rows": [["设备", "时间"], ["北楼电梯", "周五 16:30"]],
         "block_number": 2, "table_number": 2, "row_numbers": [1, 3], "style_id": "TableGrid"},
        {"type": "paragraph", "text": "完成后在值班表签名。", "block_number": 3,
         "paragraph_number": 3, "style_id": "ListBullet"},
    ]
    assert "block_number" not in extract_office_preview_file(path)["blocks"][0]
    assert path.read_bytes() == original_bytes


def test_read_docx_rejects_outside_root_symlink_and_unavailable_bytes(tmp_path: Path):
    from docx import Document

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.docx"
    doc = Document()
    doc.add_paragraph("Outside the session")
    doc.save(outside)
    (workspace / "alias.docx").symlink_to(outside)
    (workspace / "empty.docx").touch()
    (workspace / "broken.docx").write_bytes(b"not a Word file")
    registry = _registry(workspace)

    for path, code in (
        (str(outside), "path_escapes_workspace"),
        ("alias.docx", "symlink_escape"),
        ("missing.docx", "file_not_found"),
        ("empty.docx", "corrupt_office_file"),
        ("broken.docx", "corrupt_office_file"),
    ):
        result = registry.execute("office_document", {"action": "read_docx", "path": path})
        assert not result["ok"] and result["code"] == code, result
        assert "blocks" not in result

    if hasattr(os, "mkfifo"):
        os.mkfifo(workspace / "named_pipe.docx")
        result = registry.execute("office_document", {"action": "read_docx", "path": "named_pipe.docx"})
        assert not result["ok"] and result["code"] == "not_a_regular_file", result


# ── 1. DOCX Creation & Post-Write Verification ──────────────────────────────


@pytest.fixture
def word_edit_fixture(tmp_path):
    from docx import Document
    from docx.shared import Pt

    workspace, reference = tmp_path / "workspace", tmp_path / "reference"
    workspace.mkdir()
    reference.mkdir()
    source = reference / "night-shift.docx"
    doc = Document()
    title = doc.add_paragraph(style="Title").add_run("夜班巡检")
    title.font.name, title.font.size, title.bold = "Arial", Pt(23), True
    doc.add_paragraph()
    doc.add_paragraph("先登记钥匙。", style="List Bullet")
    clock = doc.add_paragraph("本班启动时刻 ")
    clock.add_run("18:20").bold = True
    doc.add_paragraph("明日演练仍为 18:20。")
    doc.add_paragraph("两个重复时间 18:20、18:20。")
    split = doc.add_paragraph()
    split.add_run("18:").italic = True
    split.add_run("20").bold = True
    table = doc.add_table(rows=3, cols=2)
    table.style = "Table Grid"
    table.cell(0, 0).text = "地点"
    table.cell(0, 1).text = "开始"
    table.cell(2, 0).text = "北楼"
    table.cell(2, 1).paragraphs[0].add_run("18:20").italic = True
    doc.sections[0].header.paragraphs[0].text = "交班记录"
    doc.core_properties.title = "夜班巡检手册"
    doc.save(source)
    roots = [RootDir(path=str(workspace), writable=True), RootDir(path=str(reference), writable=False)]
    registry = ToolRegistry()
    registry.register_all(cowork_agent().build_tools(AgentContext(workspace=workspace, roots=roots)))
    return workspace, source, registry


def test_replace_docx_text_writes_a_distinct_word_copy_with_only_two_text_edits(word_edit_fixture):
    from docx import Document

    workspace, source, registry = word_edit_fixture
    output = workspace / "updated.docx"
    original = source.read_bytes()
    arguments = {
        "action": "replace_docx_text",
        "path": "updated.docx",
        "spec": {
            "source_path": str(source),
            "source_sha256": sha256(original).hexdigest(),
            "replacements": [
                {"paragraph_number": 4, "old": "18:20", "new": "18:35"},
                {"table_number": 1, "row_number": 3, "cell_number": 2, "old": "18:20", "new": "18:35"},
            ],
        },
    }
    assert write_targets("office_document", arguments) == ["updated.docx"]
    result = registry.execute("office_document", arguments)
    assert result["ok"], result
    assert result["verification"]["replacements"] == 2
    assert result["path"] == "updated.docx" and result["bytes"] == output.stat().st_size
    assert source.read_bytes() == original
    with zipfile.ZipFile(source) as before, zipfile.ZipFile(output) as after:
        assert set(before.namelist()) == set(after.namelist())
        assert [name for name in before.namelist() if before.read(name) != after.read(name)] == ["word/document.xml"]
    updated = Document(output)
    assert updated.paragraphs[0].style.name == "Title"
    assert updated.paragraphs[0].runs[0].font.size.pt == 23
    assert updated.paragraphs[0].runs[0].font.name == "Arial"
    assert updated.paragraphs[1].text == ""
    assert updated.paragraphs[2].style.name == "List Bullet"
    assert updated.paragraphs[3].text == "本班启动时刻 18:35"
    assert updated.paragraphs[3].runs[1].bold
    assert updated.paragraphs[4].text == "明日演练仍为 18:20。"
    cell = updated.tables[0].cell(2, 1)
    assert cell.text == "18:35" and cell.paragraphs[0].runs[0].italic
    assert updated.tables[0].style.name == "Table Grid"
    assert updated.sections[0].header.paragraphs[0].text == "交班记录"
    assert updated.core_properties.title == "夜班巡检手册"
    assert not registry.execute("office_document", arguments)["ok"]
    assert Document(output).paragraphs[3].text == "本班启动时刻 18:35"


def test_replace_docx_text_refuses_ambiguous_cross_run_ungranted_or_unsupported_sources(word_edit_fixture, tmp_path):
    workspace, source, registry = word_edit_fixture
    original = source.read_bytes()
    outside = tmp_path / "outside.docx"
    outside.write_bytes(original)
    good_change = {"paragraph_number": 4, "old": "18:20", "new": "18:35"}
    for source_path, output_path, extra, changes, code in (
        (source, "out.docx", {}, [{**good_change, "paragraph_number": 6}], "docx_expected_text_not_unique"),
        (source, "out.docx", {}, [{**good_change, "paragraph_number": 7}], "docx_text_spans_runs"),
        (source, "out.docx", {}, [{**good_change, "paragraph_number": 40}], "docx_location_invalid"),
        (source, "out.docx", {"source_sha256": "0" * 64}, [good_change], "docx_source_changed"),
        (source, "out.docx", {"reply_id": "0" * 32}, [good_change], "docx_edit_spec_invalid"),
        (outside, "out.docx", {}, [good_change], "path_escapes_workspace"),
        (source, str(source.parent / "out.docx"), {}, [good_change], "read_only_root"),
    ):
        result = registry.execute("office_document", {
            "action": "replace_docx_text", "path": output_path,
            "spec": {"source_path": str(source_path), "replacements": changes, **extra},
        })
        assert not result["ok"] and result["code"] == code, result
    assert not (workspace / "out.docx").exists()
    assert not (source.parent / "out.docx").exists()
    assert source.read_bytes() == original


def test_replace_docx_text_refuses_when_the_library_changes_an_unrelated_package_part(word_edit_fixture):
    workspace, source, registry = word_edit_fixture
    with zipfile.ZipFile(source, "a") as archive:
        archive.writestr("custom/unreferenced.bin", b"application data the editor must preserve")
    original = source.read_bytes()
    result = registry.execute("office_document", {
        "action": "replace_docx_text", "path": "out.docx",
        "spec": {"source_path": str(source),
                 "replacements": [{"paragraph_number": 4, "old": "18:20", "new": "18:35"}]},
    })
    assert not result["ok"] and result["code"] == "docx_structure_changed", result
    assert not (workspace / "out.docx").exists()
    assert source.read_bytes() == original


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="same-directory atomic exchange")
def test_replace_docx_text_in_place_preserves_manual_text_mode_and_source_path(word_edit_fixture):
    from docx import Document

    workspace, reference, registry = word_edit_fixture
    path = workspace / "working.docx"
    path.write_bytes(reference.read_bytes())
    document = Document(path)
    document.paragraphs[4].add_run(" 人工增补，保留原样。").italic = True
    document.save(path)
    path.chmod(0o640)
    manual = path.read_bytes()
    result = registry.execute("office_document", {"action": "read_docx", "path": path.name})
    assert result.get("sha256") == sha256(manual).hexdigest()
    spec = {"source_path": str(path), "source_sha256": result["sha256"],
            "replacements": [{"paragraph_number": 4, "old": "18:20", "new": "18:35"}]}
    arguments = {"action": "replace_docx_text", "path": path.name, "spec": spec}
    assert write_targets("office_document", arguments) == [path.name]
    edited = registry.execute("office_document", arguments)
    assert edited["ok"] and edited["update_mode"] == "in_place", edited
    revised = path.read_bytes()
    assert edited["sha256"] == sha256(revised).hexdigest()
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    with zipfile.ZipFile(io.BytesIO(manual)) as before, zipfile.ZipFile(path) as after:
        assert set(before.namelist()) == set(after.namelist())
        assert [name for name in before.namelist() if before.read(name) != after.read(name)] == ["word/document.xml"]
    assert Document(path).paragraphs[3].text == "本班启动时刻 18:35"
    assert Document(path).paragraphs[4].runs[-1].text == " 人工增补，保留原样。"
    assert Document(path).paragraphs[4].runs[-1].italic
    rejected = registry.execute("office_document", arguments)
    assert rejected["code"] == "docx_source_changed" and path.read_bytes() == revised


def test_replace_docx_text_in_place_requires_writable_grant_exact_sha_and_same_path(word_edit_fixture):
    workspace, source, registry = word_edit_fixture
    working = workspace / "working.docx"
    raw = source.read_bytes()
    working.write_bytes(raw)
    different = workspace / "different.docx"
    different.write_bytes(raw)
    hardlinked = workspace / "hardlinked.docx"
    os.link(working, hardlinked)
    alias = workspace / "alias.docx"
    alias.symlink_to(working)
    digest = sha256(raw).hexdigest()
    changes = [{"paragraph_number": 4, "old": "18:20", "new": "18:35"}]
    for source_path, destination, source_digest, code in (
        (working, working, None, "docx_source_sha256_required"),
        (working, working, "0" * 64, "docx_source_changed"),
        (source, source, digest, "read_only_root"),
        (working, different, digest, "destination_exists"),
        (working, hardlinked, digest, "destination_exists"),
        (alias, working, digest, "symlink_escape"),
        (working, alias, digest, "symlink_escape"),
    ):
        spec = {"source_path": str(source_path), "replacements": changes}
        if source_digest is not None:
            spec["source_sha256"] = source_digest
        result = registry.execute("office_document", {
            "action": "replace_docx_text", "path": str(destination), "spec": spec,
        })
        assert not result["ok"] and result["code"] == code, result
    assert working.read_bytes() == different.read_bytes() == hardlinked.read_bytes() == source.read_bytes() == raw
    assert alias.is_symlink()


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="same-directory atomic exchange")
@pytest.mark.parametrize("second_writer", [False, True])
def test_replace_docx_text_in_place_keeps_a_change_at_the_exchange_boundary(word_edit_fixture, monkeypatch, second_writer):
    from docx import Document

    from coworker.tools import docx_inplace

    workspace, reference, registry = word_edit_fixture
    path = workspace / "working.docx"
    raw = reference.read_bytes()
    path.write_bytes(raw)
    saves = []
    for note in ("第一次人工保存。", "第二次人工保存。"):
        document = Document(io.BytesIO(raw))
        document.add_paragraph(note)
        buffer = io.BytesIO()
        document.save(buffer)
        saves.append(buffer.getvalue())
    exchange = docx_inplace._swap_names
    attempts = 0

    def save_at_first_exchange(directory_fd, staged, target):
        nonlocal attempts
        attempts += 1
        if attempts == 1 or (attempts == 2 and second_writer):
            saved = workspace / "writer.docx"
            saved.write_bytes(saves[attempts - 1])
            os.replace(saved, path)
        exchange(directory_fd, staged, target)

    monkeypatch.setattr(docx_inplace, "_swap_names", save_at_first_exchange)
    result = registry.execute("office_document", {
        "action": "replace_docx_text", "path": path.name,
        "spec": {"source_path": path.name, "source_sha256": sha256(raw).hexdigest(),
                 "replacements": [{"paragraph_number": 4, "old": "18:20", "new": "18:35"}]},
    })
    assert not result["ok"] and result["code"] == "docx_target_conflict", result
    if second_writer:
        assert attempts == 3 and path.read_bytes() == saves[1]
        retained = workspace / result["retained_path"]
        assert retained.read_bytes() == saves[0]
        assert Document(retained).paragraphs[-1].text == "第一次人工保存。"
    else:
        assert attempts == 2 and path.read_bytes() == saves[0]
        assert list(workspace.iterdir()) == [path]


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="same-directory atomic exchange")
def test_replace_docx_text_in_place_keeps_source_if_staging_fails(word_edit_fixture, monkeypatch):
    from coworker.tools import docx_inplace

    workspace, reference, registry = word_edit_fixture
    path = workspace / "working.docx"
    original = reference.read_bytes()
    path.write_bytes(original)

    def fail_fsync(_descriptor):
        raise OSError("staging fixture failure")

    monkeypatch.setattr(docx_inplace.os, "fsync", fail_fsync)
    result = registry.execute("office_document", {
        "action": "replace_docx_text", "path": path.name,
        "spec": {"source_path": path.name, "source_sha256": sha256(original).hexdigest(),
                 "replacements": [{"paragraph_number": 4, "old": "18:20", "new": "18:35"}]},
    })
    assert not result["ok"] and path.read_bytes() == original
    assert list(workspace.iterdir()) == [path]


def test_replace_docx_text_in_place_unsupported_still_allows_a_separate_copy(word_edit_fixture, monkeypatch):
    from coworker.tools import docx_inplace

    workspace, reference, registry = word_edit_fixture
    path = workspace / "working.docx"
    original = reference.read_bytes()
    path.write_bytes(original)
    monkeypatch.setattr(docx_inplace, "_SWAP_SYMBOLS", {})
    arguments = {
        "action": "replace_docx_text", "path": path.name,
        "spec": {"source_path": path.name, "source_sha256": sha256(original).hexdigest(),
                 "replacements": [{"paragraph_number": 4, "old": "18:20", "new": "18:35"}]},
    }
    refused = registry.execute("office_document", arguments)
    assert not refused["ok"] and refused["code"] == "docx_in_place_unsupported"
    distinct = registry.execute("office_document", {**arguments, "path": "separate.docx"})
    assert distinct["ok"] and distinct["update_mode"] == "new_copy"
    assert path.read_bytes() == original and (workspace / "separate.docx").read_bytes() != original


@pytest.mark.asyncio
@pytest.mark.parametrize("in_place", [
    False,
    pytest.param(True, marks=pytest.mark.skipif(
        sys.platform not in {"darwin", "linux"}, reason="same-directory atomic exchange",
    )),
])
async def test_replace_docx_text_records_the_revised_reply_version(word_edit_fixture, tmp_path, monkeypatch, in_place):
    from docx import Document

    workspace, reference, _ = word_edit_fixture
    source = workspace / "source.docx"
    original = reference.read_bytes()
    source.write_bytes(original)
    state = tmp_path / "state"
    monkeypatch.setenv("COWORKER_STATE_DIR", str(state))
    target_name = "reviewed.docx"
    tool_args = {
        "action": "replace_docx_text", "path": target_name,
        "spec": {"source_path": source.name,
                 "replacements": [{"paragraph_number": 4, "old": "18:20", "new": "18:35"}]},
    }

    class WordProvider(ProviderClient):
        edit_in_place = False
        steps = 0

        def capabilities(self, model):
            return ModelCapabilities()

        def complete(self, *, messages, **kwargs):
            step = self.steps
            self.steps += 1
            if not self.edit_in_place:
                call = tool_args if step == 0 else None
            elif step == 0:
                call = {"action": "read_docx", "path": target_name}
            elif step == 1:
                read = json.loads(next(message["content"] for message in reversed(messages) if message["role"] == "tool"))
                call = {
                    "action": "replace_docx_text", "path": target_name,
                    "spec": {"source_path": target_name, "source_sha256": read["sha256"],
                             "replacements": [{"paragraph_number": 4, "old": "18:35", "new": "18:50"}]},
                }
            else:
                call = None
            if call:
                return AssistantTurn(tool_calls=[ToolCall(
                    id=f"word-{int(self.edit_in_place)}-{step}", name="office_document", arguments=call,
                )])
            return AssistantTurn(text="[Reviewed Word](artifact:reviewed.docx)")

    async def approve(_request):
        return ApprovalOutcome.ONCE

    provider = WordProvider()
    manager = SessionManager(workspace=workspace, data_dir=state, provider=provider, model="local:fixture")
    manager._maybe_autotitle = lambda *_: None
    session_id = "word-revision-history"
    saved_versions = {}
    try:
        engine = manager.get_engine(session_id, workspace=str(workspace), agent="cowork", approver=approve)
        events = [event async for event in engine.run("Save the revised night shift note separately.")]
        [tool] = [event.data for event in events if event.type is EventType.TOOL_FINISHED]
        assert tool["name"] == "office_document" and tool["status"] == "ok"
        [reply] = [
            event.data for event in events
            if event.type is EventType.ASSISTANT_MESSAGE and event.data.get("artifact_reply_id")
        ]
        saved = (workspace / target_name).read_bytes()
        [write] = engine.provenance.records()
        assert write.path == target_name and write.sha256 == "sha256:" + sha256(saved).hexdigest()
        manager.save(session_id, engine)
        saved_versions[reply["artifact_reply_id"]] = saved
        if in_place:
            live = workspace / target_name
            manual = Document(live)
            manual.paragraphs[4].add_run(" 人工复核已签字。")
            manual.save(live)
            provider.edit_in_place = True
            provider.steps = 0
            events = [event async for event in engine.run("Change the time in the same document.")]
            calls = [event.data for event in events if event.type is EventType.TOOL_FINISHED]
            assert len(calls) == 2 and all(row["status"] == "ok" for row in calls)
            [reply] = [
                event.data for event in events
                if event.type is EventType.ASSISTANT_MESSAGE and event.data.get("artifact_reply_id")
            ]
            saved = live.read_bytes()
            writes = engine.provenance.records()
            assert len(writes) == 1 and writes[0].existed_before is True
            assert writes[0].sha256 == "sha256:" + sha256(saved).hexdigest()
            assert Document(live).paragraphs[3].text == "本班启动时刻 18:50"
            assert Document(live).paragraphs[4].text.endswith(" 人工复核已签字。")
            manager.save(session_id, engine)
            saved_versions[reply["artifact_reply_id"]] = saved
    finally:
        await manager.aclose()

    (workspace / target_name).write_bytes(original)
    reopened = SessionManager(workspace=workspace, data_dir=state, provider=WordProvider(), model="local:fixture")
    try:
        assert len(saved_versions) == (2 if in_place else 1)
        for reply_id, saved in saved_versions.items():
            snapshot = reopened.checked_reply_artifact(session_id, target_name, reply_id)
            assert snapshot["ok"] and snapshot["historical"] and snapshot["bytes"] == saved
            assert reopened.checked_reply_artifact(session_id, source.name, reply_id)["code"] == (
                "task_artifact_version_unknown"
            )
        assert source.read_bytes() == original and (workspace / target_name).read_bytes() == original
    finally:
        await reopened.aclose()


def test_create_docx_real_file_with_cjk_styles_bullets_and_table(tmp_path: Path):
    from docx import Document
    from docx.oxml.ns import qn

    reg = _registry(tmp_path)
    res = reg.execute(
        "office_document",
        {
            "action": "create_docx",
            "path": "reports/季度经营报告.docx",
            "title": "2026 Q4 经营复盘报告",
            "subtitle": "财务与交付核心指标汇总",
            "spec": {
                "author": "KDNA Work",
                "header": "内部机密 · 经营复盘",
                "footer": "第 1 版",
                "sections": [
                    {
                        "heading": "一、核心结论",
                        "level": 1,
                        "paragraphs": ["本季度整体营收同比增长 28%，核心交付准时率达到 96.5%。"],
                        "bullets": [
                            "华东大区签约额创历史新高",
                            "企业版续费率提升至 94%",
                        ],
                        "callout": "重点提示：下季度需提前锁定供应链交付窗口。",
                    },
                    {
                        "heading": "二、分部门达成情况",
                        "level": 2,
                        "numbered": ["完成季度核算复核", "同步发布下季度目标拆解"],
                        "table": {
                            "headers": ["部门", "目标（万元）", "实际（万元）", "达成率"],
                            "rows": [
                                ["华东业务", "500", "580", "116%"],
                                ["华南业务", "400", "420", "105%"],
                            ],
                        },
                    },
                ],
            },
        },
    )
    assert res["ok"] is True, res
    assert res["action"] == "create_docx"
    assert res["path"] == "reports/季度经营报告.docx"
    assert res["bytes"] > 2_000
    assert res["verification"]["ok"] is True
    assert res["verification"]["kind"] == "docx"
    assert res["verification"]["tables"] == 1
    assert res["verification"]["paragraphs"] >= 6

    target = tmp_path / "reports" / "季度经营报告.docx"
    assert target.is_file()

    # Verify with python-docx directly: CJK eastAsia font & table contents
    doc = Document(str(target))
    rfonts = doc.styles["Normal"].element.rPr.find(qn("w:rFonts"))
    assert rfonts is not None
    assert rfonts.get(qn("w:eastAsia"))
    assert len(doc.tables) == 1
    assert doc.tables[0].cell(0, 0).text == "部门"
    assert doc.tables[0].cell(1, 2).text == "580"

    # Verify via zero-dependency preview extractor
    preview = extract_office_preview("reports/季度经营报告.docx", [tmp_path], base_root=tmp_path)
    assert preview["ok"] is True
    assert preview["kind"] == "docx"
    texts = [b.get("text", "") for b in preview["blocks"] if b["type"] != "table"]
    assert any("2026 Q4 经营复盘报告" in t for t in texts)
    assert any("华东大区签约额创历史新高" in t for t in texts)
    table_blocks = [b for b in preview["blocks"] if b["type"] == "table"]
    assert len(table_blocks) == 1
    assert table_blocks[0]["rows"][1] == ["华东业务", "500", "580", "116%"]


# ── 2. XLSX Creation (Formulas + Native Charts) + read_xlsx ─────────────────


def test_create_xlsx_with_multisheet_formulas_charts_and_read_back(tmp_path: Path):
    from openpyxl import load_workbook

    reg = _registry(tmp_path)
    res = reg.execute(
        "office_document",
        {
            "action": "create_xlsx",
            "path": "finance/2026_预算模型.xlsx",
            "title": "年度预算模型",
            "spec": {
                "sheets": [
                    {
                        "name": "季度营收",
                        "title": "2026 季度营收与毛利分析",
                        "headers": ["季度", "营收（万元）", "成本（万元）", "毛利（万元）"],
                        "rows": [
                            ["Q1", 120, 72, "=B3-C3"],
                            ["Q2", 150, 85, "=B4-C4"],
                            ["Q3", 180, 96, "=B5-C5"],
                            ["Q4", 210, 108, "=B6-C6"],
                        ],
                        "summary_row": ["合计 / 均值", "=SUM(B3:B6)", "=SUM(C3:C6)", "=AVERAGE(D3:D6)"],
                        "number_formats": {"B": "#,##0", "C": "#,##0", "D": "#,##0.0"},
                        "charts": [
                            {
                                "type": "bar",
                                "title": "季度营收对比",
                                "category_col": 1,
                                "data_cols": [2, 3],
                                "position": "F2",
                            },
                            {
                                "type": "line",
                                "title": "营收趋势",
                                "category_col": 1,
                                "data_cols": [2],
                                "position": "F20",
                            },
                        ],
                    },
                    {
                        "name": "区域明细",
                        "headers": ["区域", "客户数", "客单价"],
                        "rows": [
                            ["华东", 45, 12.5],
                            ["华南", 32, 11.0],
                        ],
                    },
                ]
            },
        },
    )
    assert res["ok"] is True, res
    assert res["chart_count"] == 2
    assert res["formula_count"] == 7
    assert res["verification"]["ok"] is True
    assert res["verification"]["kind"] == "xlsx"
    assert res["verification"]["sheet_count"] == 2
    assert res["verification"]["sheets"] == ["季度营收", "区域明细"]
    assert res["verification"]["formulas"] == 7

    target = tmp_path / "finance" / "2026_预算模型.xlsx"
    wb = load_workbook(str(target), data_only=False)
    try:
        assert wb.sheetnames == ["季度营收", "区域明细"]
        ws = wb["季度营收"]
        assert ws["B7"].value == "=SUM(B3:B6)"
        assert ws["D7"].value == "=AVERAGE(D3:D6)"
        assert ws["D3"].value == "=B3-C3"
        assert len(ws._charts) == 2
        assert ws.column_dimensions["A"].width >= 12
        assert ws.freeze_panes == "A3"
    finally:
        wb.close()

    # Structured read_xlsx
    read_all = reg.execute("office_document", {"action": "read_xlsx", "path": "finance/2026_预算模型.xlsx"})
    assert read_all["ok"] is True, read_all
    assert read_all["sheet_names"] == ["季度营收", "区域明细"]
    s0 = read_all["sheets"][0]
    assert s0["name"] == "季度营收"
    assert s0["formula_count"] == 7
    formula_map = {f["cell"]: f["formula"] for f in s0["formulas"]}
    assert formula_map["B7"] == "=SUM(B3:B6)"
    assert formula_map["D7"] == "=AVERAGE(D3:D6)"

    # Single-sheet filter & missing sheet handling
    read_one = reg.execute(
        "office_document",
        {"action": "read_xlsx", "path": "finance/2026_预算模型.xlsx", "sheet": "区域明细"},
    )
    assert read_one["ok"] is True
    assert len(read_one["sheets"]) == 1
    assert read_one["sheets"][0]["rows"][1] == ["华东", 45, 12.5]

    read_missing = reg.execute(
        "office_document",
        {"action": "read_xlsx", "path": "finance/2026_预算模型.xlsx", "sheet": "不存在"},
    )
    assert read_missing["ok"] is False
    assert read_missing["code"] == "sheet_not_found"


# ── 3. PPTX Creation (16:9 Modern Clean Template + Chart + Table + Notes) ──


def test_read_xlsx_exposes_source_rows_and_number_formats(tmp_path: Path):
    reg = _registry(tmp_path)
    for name, number_format in (("percentage", "0.0%"), ("decimal", "0.00")):
        path = f"{name}.xlsx"
        created = reg.execute(
            "office_document",
            {
                "action": "create_xlsx",
                "path": path,
                "spec": {
                    "sheet_name": "Summary",
                    "headers": ["Item", "Amount", "Flag"],
                    "rows": [["Input", 0.98, True], [], ["Calculated", "=B2"], ["Outside", 12]],
                    "cell_formats": {"B2": number_format, "B4": "#,##0.00"},
                },
            },
        )
        assert created["ok"], created
        result = reg.execute("office_document", {"action": "read_xlsx", "path": path, "max_rows": 3})
        assert result["ok"], result
        sheet = result["sheets"][0]
        assert sheet["rows"] == [["Item", "Amount", "Flag"], ["Input", 0.98, True], ["Calculated", 0.98]]
        assert sheet["truncated"] is True
        assert sheet["row_count"] == 3 and sheet["col_count"] == 3
        assert sheet["formulas"] == [{"cell": "B4", "formula": "=B2", "value": 0.98}]
        assert sheet["row_numbers"] == [1, 2, 4]
        assert sheet["number_formats"] == {number_format: ["B2"], "#,##0.00": ["B4"]}


def test_read_xlsx_preserves_cached_formula_values_on_a_sheet_without_dimensions(tmp_path: Path):
    (tmp_path / "cached.xlsx").write_bytes(_sample_xlsx_bytes())
    result = _registry(tmp_path).execute(
        "office_document", {"action": "read_xlsx", "path": "cached.xlsx", "sheet": "总览汇总"},
    )
    assert result["ok"], result
    sheet = result["sheets"][0]
    assert sheet["row_numbers"] == [1, 2, 3]
    assert sheet["truncated"] is False and sheet["col_count"] == 4
    assert sheet["rows"][2] == ["合计", 1200, "=AVERAGE(B2:B2)"]
    assert sheet["formulas"] == [
        {"cell": "B3", "formula": "=SUM(B2:B2)", "value": 1200},
        {"cell": "C3", "formula": "=AVERAGE(B2:B2)", "value": None},
    ]
    assert sheet["number_formats"] == {"General": ["B2", "B3", "C3"]}


def test_read_xlsx_keeps_number_formats_inside_the_column_limit(tmp_path: Path):
    reg = _registry(tmp_path)
    created = reg.execute(
        "office_document",
        {
            "action": "create_xlsx",
            "path": "wide.xlsx",
            "spec": {
                "headers": ["Item"],
                "rows": [["Input", *([None] * 38), 40, 41]],
                "cell_formats": {"AN2": "0.00", "AO2": "0.0%"},
            },
        },
    )
    assert created["ok"], created
    result = reg.execute("office_document", {"action": "read_xlsx", "path": "wide.xlsx"})
    assert result["ok"], result
    sheet = result["sheets"][0]
    assert sheet["col_count"] == len(sheet["rows"][1]) == 40
    assert sheet["row_numbers"] == [1, 2] and sheet["truncated"] is True
    assert sheet["number_formats"] == {"0.00": ["AN2"]}


def test_create_pptx_widescreen_deck_with_cover_toc_bullets_table_and_chart(tmp_path: Path):
    from pptx import Presentation
    from pptx.util import Inches

    reg = _registry(tmp_path)
    res = reg.execute(
        "office_document",
        {
            "action": "create_pptx",
            "path": "decks/产品战略汇报.pptx",
            "title": "KDNA Work 2026 产品战略",
            "subtitle": "面向知识工作者的交付引擎",
            "spec": {
                "theme": "navy",
                "author": "产品团队",
                "date": "2026-11",
                "slides": [
                    {
                        "layout": "toc",
                        "title": "汇报目录",
                        "items": ["核心业务进展", "财务与增长指标", "重点交付表格", "季度营收趋势"],
                    },
                    {
                        "layout": "bullets",
                        "title": "核心业务进展",
                        "subtitle": "开箱即用交付能力全面补齐",
                        "kpis": [
                            {"value": "96.5%", "label": "交付准时率"},
                            {"value": "+28%", "label": "季度营收同比"},
                            {"value": "4 种", "label": "原生 Office 格式"},
                        ],
                        "bullets": [
                            "进程内生成 Word/Excel/PPT/PDF，不依赖外部 CLI",
                            "写后自动触发零依赖安全预览闭环自检",
                        ],
                        "notes": "提醒评审关注零外挂依赖与安全护栏。",
                    },
                    {
                        "layout": "table",
                        "title": "重点交付表格",
                        "table": {
                            "headers": ["能力模块", "状态", "许可协议"],
                            "rows": [
                                ["Word 文档", "已上线", "MIT"],
                                ["Excel 公式与图表", "已上线", "MIT"],
                                ["PDF 中文报告", "已上线", "BSD"],
                            ],
                        },
                    },
                    {
                        "layout": "chart",
                        "title": "季度营收趋势",
                        "chart": {
                            "type": "column",
                            "title": "季度收入（万元）",
                            "categories": ["Q1", "Q2", "Q3", "Q4"],
                            "series": [
                                {"name": "实际收入", "values": [120, 150, 180, 210]},
                                {"name": "预算目标", "values": [110, 140, 170, 200]},
                            ],
                        },
                    },
                ],
            },
        },
    )
    assert res["ok"] is True, res
    assert res["slide_count"] == 5  # auto cover + 4 slides
    assert res["chart_count"] == 1
    assert res["table_count"] == 1
    assert res["verification"]["ok"] is True
    assert res["verification"]["kind"] == "pptx"
    assert res["verification"]["slide_count"] == 5
    assert res["verification"]["tables"] == 1

    target = tmp_path / "decks" / "产品战略汇报.pptx"
    prs = Presentation(str(target))
    assert abs(prs.slide_width - Inches(13.333)) < 10_000
    assert abs(prs.slide_height - Inches(7.5)) < 10_000
    assert len(prs.slides) == 5
    assert any(sh.has_table for sh in prs.slides[3].shapes)
    assert any(sh.has_chart for sh in prs.slides[4].shapes)
    assert "零外挂依赖" in prs.slides[2].notes_slide.notes_text_frame.text

    # Preview verification
    preview = extract_office_preview("decks/产品战略汇报.pptx", [tmp_path], base_root=tmp_path)
    assert preview["ok"] is True
    assert preview["slide_count"] == 5
    assert "KDNA Work 2026 产品战略" in preview["slides"][0]["title"]
    assert "汇报目录" in preview["slides"][1]["title"]
    assert "零外挂依赖" in preview["slides"][2]["notes"]


# ── 4. PDF Creation (CJK Font Probing + Fallback + pypdf Readability) ───────


def test_create_pdf_cjk_font_detection_and_pypdf_extraction(tmp_path: Path):
    from pypdf import PdfReader

    reg = _registry(tmp_path)
    res = reg.execute(
        "office_document",
        {
            "action": "create_pdf",
            "path": "exports/经营分析报告.pdf",
            "title": "季度经营分析报告",
            "subtitle": "2026 Q4 · R&D <核心数据>",
            "spec": {
                "page_size": "A4",
                "sections": [
                    {
                        "heading": "一、摘要",
                        "paragraphs": ["营收同比增长 28%，成本控制符合预期 & 现金流健康。"],
                        "bullets": ["核心指标全部达成", "中文排版自动换行验证"],
                        "callout": "结论：建议维持当前研发投入节奏。",
                    },
                    {
                        "heading": "二、核心财务表",
                        "table": {
                            "headers": ["指标", "Q3", "Q4"],
                            "rows": [
                                ["营业收入", "180 万元", "210 万元"],
                                ["毛利率", "46.7%", "48.6%"],
                            ],
                        },
                    },
                ],
            },
        },
    )
    assert res["ok"] is True, res
    assert res["cjk_enabled"] is True
    assert res["font_used"] != "Helvetica"
    assert res["verification"]["ok"] is True
    assert res["verification"]["kind"] == "pdf"
    assert res["verification"]["page_count"] >= 1
    assert res["verification"]["characters"] > 30

    reader = PdfReader(str(tmp_path / "exports" / "经营分析报告.pdf"))
    full_text = "\n".join(page.extract_text() or "" for page in reader.pages)
    assert "季度经营分析报告" in full_text
    assert "营业收入" in full_text
    assert "210" in full_text


def test_pdf_font_fallback_to_cid_and_helvetica(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # 1. Missing system fonts -> falls back to ReportLab built-in CJK CID font
    reg_f, bold_f, cjk_on, src = resolve_pdf_fonts(
        candidates=[("/nonexistent/PingFang.ttc", None, "Missing")],
        allow_cid_fallback=True,
    )
    assert reg_f == "STSong-Light"
    assert bold_f == "STSong-Light"
    assert cjk_on is True
    assert src == "reportlab:STSong-Light"

    # 2. Missing system fonts & CID disabled -> clean Helvetica fallback
    reg_h, bold_h, cjk_off, src_h = resolve_pdf_fonts(
        candidates=[("/nonexistent/PingFang.ttc", None, "Missing")],
        allow_cid_fallback=False,
    )
    assert (reg_h, bold_h, cjk_off, src_h) == ("Helvetica", "Helvetica-Bold", False, "builtin:Helvetica")

    # 3. End-to-end PDF creation works cleanly even when falling back to Helvetica
    import coworker.tools.office_docs as od

    monkeypatch.setattr(
        od,
        "resolve_pdf_fonts",
        lambda *_a, **_kw: ("Helvetica", "Helvetica-Bold", False, "builtin:Helvetica"),
    )
    reg = _registry(tmp_path)
    res = reg.execute(
        "office_document",
        {
            "action": "create_pdf",
            "path": "english_summary.pdf",
            "title": "Quarterly Executive Summary",
            "spec": {"paragraphs": ["Revenue grew 28% YoY with healthy cash flow."]},
        },
    )
    assert res["ok"] is True, res
    assert res["font_used"] == "Helvetica"
    assert res["cjk_enabled"] is False
    assert "Quarterly Executive Summary" in res["verification"]["sample_text"]


# ── 5. Zero-Dependency `.xlsx` Preview & HTTP Route Tests ───────────────────


def test_xlsx_preview_extracts_workbook_order_shared_strings_sparse_cols_and_formulas(tmp_path: Path):
    assert ".xlsx" in SUPPORTED_OFFICE_EXTENSIONS
    path = tmp_path / "board_pack.xlsx"
    path.write_bytes(_sample_xlsx_bytes())

    res = extract_office_preview("board_pack.xlsx", [tmp_path], base_root=tmp_path)
    assert res["ok"] is True
    assert res["kind"] == "xlsx"
    assert res["sheet_count"] == 2
    assert res["truncated"] is False

    # Workbook order places sheet2 ("总览汇总") before sheet1 ("明细数据")
    assert [s["name"] for s in res["sheets"]] == ["总览汇总", "明细数据"]
    s0 = res["sheets"][0]
    assert s0["rows"][0] == ["区域", "季度收入", "", "达标"]
    # Rich-text shared string merges runs and skips phonetic <rPh> ("huadong")
    assert s0["rows"][1] == ["华东大区", "1200", "", "TRUE"]
    assert "huadong" not in str(s0["rows"])
    # Formula with cached <v> shows value; formula without <v> displays formula text
    assert s0["rows"][2] == ["合计", "1200", "=AVERAGE(B2:B2)"]
    assert s0["formula_count"] == 2
    assert s0["formulas"] == [
        {"cell": "B3", "formula": "=SUM(B2:B2)", "value": "1200"},
        {"cell": "C3", "formula": "=AVERAGE(B2:B2)", "value": ""},
    ]
    assert res["stats"]["sheets"] == 2
    assert res["stats"]["formulas"] == 2


def test_xlsx_preview_natural_sheet_fallback_and_http_route(tmp_path: Path):
    # Natural numeric ordering when xl/workbook.xml is absent
    def _sheet(label: str) -> str:
        return (
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<worksheet xmlns="{S_NS}"><sheetData>'
            f'<row r="1"><c r="A1" t="inlineStr"><is><t>{label}</t></is></c></row>'
            f"</sheetData></worksheet>"
        )

    raw = _build_zip(
        {
            "xl/worksheets/sheet10.xml": _sheet("Tenth"),
            "xl/worksheets/sheet2.xml": _sheet("Second"),
            "xl/worksheets/sheet1.xml": _sheet("First"),
        }
    )
    res = extract_office_preview_bytes(raw, filename="natural.xlsx")
    assert [s["rows"][0][0] for s in res["sheets"]] == ["First", "Second", "Tenth"]

    # HTTP route `/v1/files/office-preview` serves `.xlsx` with privacy headers
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "metrics.xlsx").write_bytes(_sample_xlsx_bytes())

    fake_mgr = SimpleNamespace(
        default_workspace=str(ws),
        current_workspace=str(ws),
        assistant_access=None,
        _artifact_session_record=lambda sid: SimpleNamespace(session_id=sid, workspace=str(ws), extra_roots=[]),
        _artifact_roots=lambda sid, rec: [ws.resolve()],
        checked_artifact_snapshot=lambda *a, **kw: None,
    )
    app = FastAPI()
    register_office_preview_routes(app, fake_mgr)
    client = TestClient(app)
    resp = client.get("/v1/files/office-preview", params={"path": "metrics.xlsx", "session_id": "s1"})
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "private, no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"
    body = resp.json()
    assert body["ok"] is True
    assert body["kind"] == "xlsx"
    assert body["sheet_count"] == 2


# ── 6. Security Guardrails: Zip-Bomb, XXE, Traversal, Symlinks, Protected ──


def test_xlsx_rejects_zip_bombs_in_preview_and_read_xlsx(tmp_path: Path):
    # 1. Single XML entry > 4 MiB
    huge = "X" * (4 * 1024 * 1024 + 32_768)
    sheet_bomb = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<worksheet xmlns="{S_NS}"><sheetData>'
        f'<row r="1"><c r="A1" t="inlineStr"><is><t>{huge}</t></is></c></row>'
        f"</sheetData></worksheet>"
    )
    bomb_bytes = _build_zip({"xl/worksheets/sheet1.xml": sheet_bomb})
    assert len(bomb_bytes) < 512 * 1024

    with pytest.raises(OfficePreviewError) as exc1:
        extract_office_preview_bytes(bomb_bytes, filename="bomb.xlsx")
    assert exc1.value.code == "zip_entry_too_large"
    assert exc1.value.status_code == 413

    # Also blocked by office_document(action="read_xlsx") before openpyxl touches it!
    (tmp_path / "bomb.xlsx").write_bytes(bomb_bytes)
    reg = _registry(tmp_path)
    read_res = reg.execute("office_document", {"action": "read_xlsx", "path": "bomb.xlsx"})
    assert read_res["ok"] is False
    assert read_res["code"] == "zip_entry_too_large"

    # 2. Cumulative XML > 16 MiB across multiple sheets
    chunk = "Y" * (3 * 1024 * 1024)
    multi = {
        f"xl/worksheets/sheet{i}.xml": (
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<worksheet xmlns="{S_NS}"><sheetData>'
            f'<row r="1"><c r="A1" t="inlineStr"><is><t>{chunk}</t></is></c></row>'
            f"</sheetData></worksheet>"
        )
        for i in range(1, 7)
    }
    with pytest.raises(OfficePreviewError) as exc2:
        extract_office_preview_bytes(_build_zip(multi), filename="multi.xlsx")
    assert exc2.value.code == "zip_bomb_detected"
    assert exc2.value.status_code == 413

    # 3. Excessive entry count > 500
    many = {f"extra/f_{i}.txt": "x" for i in range(MAX_ENTRY_COUNT + 3)}
    many["xl/worksheets/sheet1.xml"] = f'<?xml version="1.0"?><worksheet xmlns="{S_NS}"><sheetData/></worksheet>'
    with pytest.raises(OfficePreviewError) as exc3:
        extract_office_preview_bytes(_build_zip(many), filename="many.xlsx")
    assert exc3.value.code == "zip_entry_limit_exceeded"


@pytest.mark.parametrize(
    ("entry_name", "payload"),
    [
        (
            "xl/workbook.xml",
            f'<?xml version="1.0"?><!DOCTYPE wb [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
            f'<workbook xmlns="{S_NS}"><sheets/></workbook>',
        ),
        (
            "xl/sharedStrings.xml",
            f'<?xml version="1.0"?><!DOCTYPE sst [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;">]>'
            f'<sst xmlns="{S_NS}"><si><t>&lol2;</t></si></sst>',
        ),
        (
            "xl/worksheets/sheet1.xml",
            f'<?xml version="1.0"?><!DOCTYPE ws [<!ENTITY secret SYSTEM "http://127.0.0.1:9/x">]>'
            f'<worksheet xmlns="{S_NS}"><sheetData/></worksheet>',
        ),
    ],
)
def test_xlsx_rejects_xxe_and_billion_laughs_in_preview_and_read_xlsx(
    tmp_path: Path, entry_name: str, payload: str
):
    entries: dict[str, str | bytes] = {
        "xl/worksheets/sheet1.xml": f'<?xml version="1.0"?><worksheet xmlns="{S_NS}"><sheetData/></worksheet>',
    }
    entries[entry_name] = payload
    raw = _build_zip(entries)

    with pytest.raises(OfficePreviewError) as exc:
        extract_office_preview_bytes(raw, filename="evil.xlsx")
    assert exc.value.code == "unsafe_xml_entity"
    assert exc.value.status_code == 400

    evil_file = tmp_path / "evil.xlsx"
    evil_file.write_bytes(raw)
    reg = _registry(tmp_path)
    read_res = reg.execute("office_document", {"action": "read_xlsx", "path": "evil.xlsx"})
    assert read_res["ok"] is False
    assert read_res["code"] == "unsafe_xml_entity"


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_xlsx_rejects_bomless_utf16_xxe(encoding: str):
    evil_xml = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE ws [ <!ENTITY xxe "INJECTED"> ]>'
        f'<worksheet xmlns="{S_NS}"><sheetData>'
        f'<row r="1"><c r="A1" t="inlineStr"><is><t>&xxe;</t></is></c></row>'
        f"</sheetData></worksheet>"
    ).encode(encoding)
    raw = _build_zip({"xl/worksheets/sheet1.xml": evil_xml})
    with pytest.raises(OfficePreviewError) as exc:
        extract_office_preview_bytes(raw, filename="utf16.xlsx")
    assert exc.value.code == "unsafe_xml_entity"


def test_corrupt_xlsx_fails_gracefully(tmp_path: Path):
    bad = tmp_path / "broken.xlsx"
    bad.write_bytes(b"not-a-zip")
    with pytest.raises(OfficePreviewError) as exc:
        extract_office_preview("broken.xlsx", [tmp_path], base_root=tmp_path)
    assert exc.value.code == "corrupt_office_file"
    assert exc.value.status_code == 422

    missing_sheets = _build_zip({"xl/workbook.xml": f'<?xml version="1.0"?><workbook xmlns="{S_NS}"><sheets/></workbook>'})
    with pytest.raises(OfficePreviewError) as exc2:
        extract_office_preview_bytes(missing_sheets, filename="empty_wb.xlsx")
    assert exc2.value.code == "corrupt_office_file"


def test_office_document_blocks_path_traversal_and_symlink_escapes(tmp_path: Path):
    ws = tmp_path / "ws"
    outside = tmp_path / "outside"
    ws.mkdir()
    outside.mkdir()
    outside_target = outside / "secret.docx"
    outside_target.write_bytes(b"ORIGINAL_OUTSIDE_SECRET")
    outside_xlsx = outside / "secret.xlsx"
    outside_xlsx.write_bytes(_sample_xlsx_bytes())

    reg = _registry(ws)

    # 1. Relative traversal write
    r1 = reg.execute("office_document", {"action": "create_docx", "path": "../outside/pwn.docx", "title": "x"})
    assert r1["ok"] is False and r1.get("refused") is True
    assert r1["code"] == "path_escapes_workspace"
    assert not (outside / "pwn.docx").exists()

    # 2. Absolute outside path write
    r2 = reg.execute("office_document", {"action": "create_pdf", "path": str(outside / "pwn.pdf"), "title": "x"})
    assert r2["ok"] is False and r2.get("refused") is True
    assert r2["code"] == "path_escapes_workspace"
    assert not (outside / "pwn.pdf").exists()

    # 3. File symlink pointing outside workspace (write must NOT clobber outside file)
    (ws / "link.docx").symlink_to(outside_target)
    r3 = reg.execute("office_document", {"action": "create_docx", "path": "link.docx", "title": "overwrite"})
    assert r3["ok"] is False and r3.get("refused") is True
    assert r3["code"] == "symlink_escape"
    assert outside_target.read_bytes() == b"ORIGINAL_OUTSIDE_SECRET"

    # 4. Directory symlink pointing outside workspace
    (ws / "escape_dir").symlink_to(outside)
    r4 = reg.execute("office_document", {"action": "create_xlsx", "path": "escape_dir/new.xlsx", "title": "x"})
    assert r4["ok"] is False and r4.get("refused") is True
    assert r4["code"] == "symlink_escape"
    assert not (outside / "new.xlsx").exists()

    # 5. Symlink escape on read_xlsx
    (ws / "secret_link.xlsx").symlink_to(outside_xlsx)
    r5 = reg.execute("office_document", {"action": "read_xlsx", "path": "secret_link.xlsx"})
    assert r5["ok"] is False and r5.get("refused") is True
    assert r5["code"] == "symlink_escape"

    # 6. Even an in-workspace final-component symlink is refused (O_NOFOLLOW policy)
    real_in = ws / "real.xlsx"
    real_in.write_bytes(_sample_xlsx_bytes())
    (ws / "local_link.xlsx").symlink_to(real_in)
    r6 = reg.execute("office_document", {"action": "read_xlsx", "path": "local_link.xlsx"})
    assert r6["ok"] is False and r6.get("refused") is True
    assert r6["code"] == "symlink_escape"

    r7 = reg.execute("office_document", {"action": "create_xlsx", "path": "local_link.xlsx", "title": "x"})
    assert r7["ok"] is False and r7.get("refused") is True
    assert r7["code"] == "symlink_escape"


def test_office_document_blocks_protected_paths_and_dangerous_extensions(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    for d in (".git", ".agents", ".codex", ".project-artifacts/deliveries"):
        (ws / d).mkdir(parents=True, exist_ok=True)

    reg = _registry(ws)

    # Protected surfaces (including case variant)
    for action, rel in [
        ("create_docx", ".git/hooks/doc.docx"),
        ("create_xlsx", ".GIT/config.xlsx"),
        ("create_pptx", ".agents/skills/deck.pptx"),
        ("create_pdf", ".codex/plan.pdf"),
        ("create_docx", ".project-artifacts/deliveries/snap.docx"),
    ]:
        res = reg.execute("office_document", {"action": action, "path": rel, "title": "blocked"})
        assert res["ok"] is False and res.get("refused") is True, (rel, res)
        assert res["code"] == "protected_path", (rel, res)

    # Dangerous / mismatched extensions
    for action, rel in [
        ("create_docx", "payload.sh"),
        ("create_docx", "macro.docm"),
        ("create_xlsx", "macro.xlsm"),
        ("create_pptx", "macro.pptm"),
        ("create_pdf", "script.py"),
        ("create_docx", "wrong.pdf"),
        ("read_xlsx", "not_excel.csv"),
    ]:
        res = reg.execute("office_document", {"action": action, "path": rel, "title": "blocked"})
        assert res["ok"] is False and res.get("refused") is True, (action, rel, res)
        assert res["code"] == "disallowed_extension", (action, rel, res)


def test_multiroot_readonly_enforcement_and_live_root_withdrawal(tmp_path: Path):
    primary = tmp_path / "primary"
    readonly = tmp_path / "readonly"
    primary.mkdir()
    readonly.mkdir()
    (readonly / "reference.xlsx").write_bytes(_sample_xlsx_bytes())

    roots = [RootDir(path=primary, writable=True), RootDir(path=readonly, writable=False)]
    reg = _registry(primary, roots=roots)

    # Read from read-only root succeeds
    r_read = reg.execute("office_document", {"action": "read_xlsx", "path": str(readonly / "reference.xlsx")})
    assert r_read["ok"] is True
    assert r_read["sheet_names"] == ["总览汇总", "明细数据"]

    # Write into read-only root is refused
    r_write = reg.execute(
        "office_document",
        {"action": "create_docx", "path": str(readonly / "blocked.docx"), "title": "nope"},
    )
    assert r_write["ok"] is False and r_write.get("refused") is True
    assert r_write["code"] == "read_only_root"
    assert not (readonly / "blocked.docx").exists()

    # Withdrawing root mid-session takes effect immediately
    roots.pop()
    r_after = reg.execute("office_document", {"action": "read_xlsx", "path": str(readonly / "reference.xlsx")})
    assert r_after["ok"] is False and r_after.get("refused") is True
    assert r_after["code"] == "path_escapes_workspace"


def test_atomic_write_preserves_existing_file_on_failure_and_leaves_no_temp_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import coworker.tools.office_docs as od

    reg = _registry(tmp_path)
    first = reg.execute(
        "office_document",
        {"action": "create_docx", "path": "stable.docx", "title": "Original Version"},
    )
    assert first["ok"] is True
    target = tmp_path / "stable.docx"
    original_bytes = target.read_bytes()

    # Force os.replace to fail midway — original target must remain untouched and tmp cleaned up
    def _boom(*_a, **_kw):
        raise OSError("simulated disk error")

    monkeypatch.setattr(od.os, "replace", _boom)
    failed = reg.execute(
        "office_document",
        {"action": "create_docx", "path": "stable.docx", "title": "Corrupted Overwrite"},
    )
    assert failed["ok"] is False
    assert target.read_bytes() == original_bytes
    assert list(tmp_path.glob("*.tmp")) == []


# ── 7. Dependency & Packaging Spec Contract ─────────────────────────────────


def test_pyproject_and_pyinstaller_spec_include_office_stack():
    pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    for dep in ("openpyxl>=3.1", "python-docx>=1.1", "python-pptx>=1.0", "pillow>=10", "reportlab>=4.2"):
        assert dep in pyproject, f"Missing {dep} in pyproject.toml"

    spec = (REPO / "packaging" / "kdna-work-server.spec").read_text(encoding="utf-8")
    assert '"PIL"' not in spec.split("excludes=", 1)[1].split("noarchive", 1)[0]
    for pkg in ('"openpyxl"', '"docx"', '"pptx"', '"PIL"', '"reportlab"'):
        assert pkg in spec, f"Missing {pkg} in kdna-work-server.spec"

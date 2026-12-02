"""Exact text edits in an existing Word document, with a conservative fidelity check."""

from __future__ import annotations

import io
from typing import Any
from zipfile import ZipFile

from ..office_preview import extract_office_preview_bytes, iter_docx_body_blocks

MAX_DOCX_REPLACEMENTS = 32
_MAIN = "word/document.xml"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_PARAGRAPH_KEYS = frozenset({"paragraph_number", "old", "new"})
_CELL_KEYS = frozenset({"table_number", "row_number", "cell_number", "old", "new"})
_FIDELITY_MESSAGE = "The Word package could not be preserved. No revised copy was written."


class DocxRevisionError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _at(elements: list, position: Any) -> Any:
    if type(position) is not int or not 1 <= position <= len(elements):
        raise DocxRevisionError("docx_location_invalid", "The one-based Word position is outside the document.")
    return elements[position - 1]


def _find_text_node(paragraphs: list, old: str) -> tuple[Any, int]:
    matches = 0
    for paragraph in paragraphs:
        text = "".join(node.text or "" for node in paragraph.iter(_W + "t"))
        start = text.find(old)
        if start >= 0:
            matches += 2 if text.find(old, start + 1) >= 0 else 1
            if matches > 1:
                break
    if matches != 1:
        raise DocxRevisionError(
            "docx_expected_text_not_unique", "The expected text must occur exactly once at the specified location.",
        )

    nodes = [
        node for paragraph in paragraphs for run in paragraph.findall(_W + "r")
        for node in run.findall(_W + "t") if old in (node.text or "")
    ]
    if len(nodes) != 1:
        raise DocxRevisionError(
            "docx_text_spans_runs", "The expected text must fit in one editable Word text run.",
        )
    node = nodes[0]
    return node, node.text.index(old)


def _apply_replacements(body: Any, replacements: Any) -> int:
    if not isinstance(replacements, list) or not 1 <= len(replacements) <= MAX_DOCX_REPLACEMENTS:
        raise DocxRevisionError(
            "docx_edit_spec_invalid", f"Provide 1 to {MAX_DOCX_REPLACEMENTS} exact Word replacements.",
        )

    blocks = list(iter_docx_body_blocks(body))
    body_paragraphs = [block for block in blocks if block.tag == _W + "p"]
    tables = [block for block in blocks if block.tag == _W + "tbl"]
    edits: dict[Any, list[tuple[int, int, str]]] = {}
    for item in replacements:
        if not isinstance(item, dict) or set(item) not in (_PARAGRAPH_KEYS, _CELL_KEYS):
            raise DocxRevisionError(
                "docx_edit_spec_invalid", "Each replacement needs one paragraph or table-cell position, old, and new.",
            )
        old, new = item["old"], item["new"]
        if (not isinstance(old, str) or not isinstance(new, str) or not old or old == new
                or any(char in old or char in new for char in "\r\n\t")):
            raise DocxRevisionError("docx_edit_spec_invalid", "Use a nonempty old value and different inline text.")

        if "paragraph_number" in item:
            paragraphs = [_at(body_paragraphs, item["paragraph_number"])]
        else:
            table = _at(tables, item["table_number"])
            row = _at(table.findall(_W + "tr"), item["row_number"])
            cell = _at(row.findall(_W + "tc"), item["cell_number"])
            paragraphs = cell.findall(_W + "p")
        node, start = _find_text_node(paragraphs, old)
        edits.setdefault(node, []).append((start, start + len(old), new))

    for node, ranges in edits.items():
        text = node.text
        end_limit = len(text)
        for start, end, new in sorted(ranges, reverse=True):
            if end > end_limit:
                raise DocxRevisionError("docx_edit_spec_invalid", "Word replacement ranges overlap.")
            text = text[:start] + new + text[end:]
            end_limit = start
        if text != text.strip() and node.get(_XML_SPACE) != "preserve":
            raise DocxRevisionError("docx_edit_spec_invalid", "The change requires a different Word whitespace style.")
        try:
            node.text = text
        except ValueError as exc:
            raise DocxRevisionError("docx_edit_spec_invalid", "The replacement contains invalid Word text.") from exc
    return len(replacements)


def _other_parts_preserved(original: ZipFile, candidate: ZipFile) -> bool:
    names = set(original.namelist())
    if names != set(candidate.namelist()) or original.comment != candidate.comment:
        return False
    for name in names - {_MAIN}:
        if original.getinfo(name).file_size != candidate.getinfo(name).file_size:
            return False
        with original.open(name) as before, candidate.open(name) as after:
            for block in iter(lambda: before.read(64 * 1024), b""):
                if after.read(len(block)) != block:
                    return False
    return True


def revise_docx_bytes(raw: bytes, *, filename: str, replacements: Any) -> tuple[bytes, int]:
    from docx import Document
    from lxml import etree

    # The package editor loads linked XML parts that ordinary preview need not read.
    extract_office_preview_bytes(raw, filename=filename, validate_docx_package=True)
    with ZipFile(io.BytesIO(raw)) as original:
        if any(name.lstrip("/").lower().startswith("_xmlsignatures/") for name in original.namelist()):
            raise DocxRevisionError("docx_signed_package", "Editing this Word copy would invalidate its signature.")

        parser = etree.XMLParser(remove_blank_text=True, resolve_entities=False, no_network=True)
        try:
            original_xml = etree.fromstring(original.read(_MAIN), parser=parser)
            document = Document(io.BytesIO(raw))
            if etree.tostring(original_xml, method="c14n") != etree.tostring(document.element, method="c14n"):
                raise DocxRevisionError("docx_structure_changed", _FIDELITY_MESSAGE)
            count = _apply_replacements(document.element.body, replacements)
            expected = etree.tostring(document.element, method="c14n")
            buffer = io.BytesIO()
            document.save(buffer)
            result = buffer.getvalue()
            extract_office_preview_bytes(result, filename=filename)
            with ZipFile(io.BytesIO(result)) as candidate:
                actual = etree.fromstring(candidate.read(_MAIN), parser=parser)
                if (etree.tostring(actual, method="c14n") != expected
                        or not _other_parts_preserved(original, candidate)):
                    raise DocxRevisionError("docx_structure_changed", _FIDELITY_MESSAGE)
        except (KeyError, etree.LxmlError) as exc:
            raise DocxRevisionError("docx_structure_changed", _FIDELITY_MESSAGE) from exc
    return result, count

"""Retain the exact bytes of shell-written ordinary task workbooks across restarts."""

import asyncio
import base64
from io import BytesIO
import shlex
import sys
from zipfile import ZipFile

import httpx
import pytest

from coworker.engine import ApprovalOutcome
from coworker.provenance import MAX_HASH_BYTES, ProvenanceLedger
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.recovery import RecoveryStore
from coworker.server import SessionManager, create_app
from coworker.tasks import TERMINAL_STATES, task_session_id


def workbook(value, *, padding=""):
    """A minimal OpenXML workbook with one numeric cell and one dependent formula."""
    sheet_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    office_rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package_rel = "http://schemas.openxmlformats.org/package/2006/relationships"
    content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml"
    result = BytesIO()
    with ZipFile(result, "w") as archive:
        archive.writestr("[Content_Types].xml", f"""
          <Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
            <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
            <Override PartName="/xl/workbook.xml" ContentType="{content_type}.sheet.main+xml"/>
            <Override PartName="/xl/worksheets/sheet1.xml" ContentType="{content_type}.worksheet+xml"/>
          </Types>""")
        archive.writestr("_rels/.rels", f"""
          <Relationships xmlns="{package_rel}">
            <Relationship Id="rId1" Type="{office_rel}/officeDocument" Target="xl/workbook.xml"/>
          </Relationships>""")
        archive.writestr("xl/workbook.xml", f"""
          <workbook xmlns="{sheet_ns}" xmlns:r="{office_rel}">
            <sheets><sheet name="Total" sheetId="1" r:id="rId1"/></sheets>
          </workbook>""")
        archive.writestr("xl/_rels/workbook.xml.rels", f"""
          <Relationships xmlns="{package_rel}">
            <Relationship Id="rId1" Type="{office_rel}/worksheet" Target="worksheets/sheet1.xml"/>
          </Relationships>""")
        archive.writestr("xl/worksheets/sheet1.xml", f"""
          <worksheet xmlns="{sheet_ns}"><sheetData>
            <row r="7"><c r="C7"><v>{value}</v></c><c r="D7"><f>SUM(C7)</f><v>{value}</v></c></row>
          </sheetData><!-- {padding} --></worksheet>""")
    return result.getvalue()


class CopyWorkbookProvider(ProviderClient):
    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):
        if any(message["role"] == "tool" for message in messages):
            return AssistantTurn(text="[Spreadsheet](artifact:notice.xlsx)")
        sources = {"Create first workbook.": "first.xlsx", "Create revised workbook.": "second.xlsx"}
        source = next(sources[message["content"]] for message in messages
                      if message["role"] == "user" and message["content"] in sources)
        return AssistantTurn(tool_calls=[ToolCall(
            id="fixture-workbook-copy", name="run_shell",
            arguments={"command": shlex.join(["/bin/cp", source, "notice.xlsx"])},
        )])


def client_for(manager):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(manager)), base_url="http://127.0.0.1")


def workbook_manager(workspace, state):
    manager = SessionManager(workspace=workspace, data_dir=state, provider=CopyWorkbookProvider())

    async def approve(_request):
        return ApprovalOutcome.ONCE

    manager.inbox_approver = lambda _session_id, _agent: approve
    return manager


async def dispatch_workbook(client, manager, text):
    response = await client.post("/v1/tasks", json={"text": text, "selection": "none"})
    assert response.status_code == 200, response.text
    task_id = response.json()["task"]["task_id"]

    async def settle():
        while manager.tasks.get(task_id).state not in TERMINAL_STATES:
            await asyncio.sleep(0.01)

    await asyncio.wait_for(settle(), timeout=10)
    task = manager.tasks.get(task_id)
    assert task.state == "answered", task.error
    return task_session_id(task_id)


async def assert_history(client, session_id, expected):
    path = f"/v1/sessions/{session_id}/artifacts"
    listing = await client.get(path, params={"history": "true"})
    (row,) = listing.json()["artifacts"]
    assert row["path"] == "notice.xlsx" and row["size"] == len(expected)

    params = {"path": "notice.xlsx", "history": "true"}
    inline = await client.get(f"{path}/read", params=params)
    preview = inline.json()
    assert preview.get("ok") and preview.get("historical"), preview
    assert base64.b64decode(preview["data_url"].split(",", 1)[1]) == expected
    download = await client.get(f"{path}/stream", params={**params, "download": "true"})
    assert download.status_code == 200 and download.content == expected
    assert download.headers["X-Kdna-Work-Artifact-History"] == "verified"
    assert download.headers["Content-Disposition"].startswith("attachment;")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX workbook-copy fixture")
async def test_shell_workbook_history_survives_same_name_replacement_manual_edit_and_restart(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first, second, manual = [workbook(value) for value in ("988.30", "995.55", "1240.00")]
    (workspace / "first.xlsx").write_bytes(first)
    (workspace / "second.xlsx").write_bytes(second)
    target = workspace / "notice.xlsx"
    state = tmp_path / "records"
    manager = workbook_manager(workspace, state)
    history = []
    try:
        async with client_for(manager) as client:
            for user, raw in (("Create first workbook.", first), ("Create revised workbook.", second)):
                session_id = await dispatch_workbook(client, manager, user)
                assert target.read_bytes() == raw
                await assert_history(client, session_id, raw)
                history.append((session_id, raw))
    finally:
        await manager.aclose()

    target.write_bytes(manual)
    reopened = SessionManager(workspace=workspace, data_dir=state, provider=CopyWorkbookProvider())
    try:
        async with client_for(reopened) as client:
            for session_id, expected in history:
                await assert_history(client, session_id, expected)
                live = await client.get(f"/v1/sessions/{session_id}/artifacts/read", params={"path": target.name})
                assert base64.b64decode(live.json()["data_url"].split(",", 1)[1]) == manual
    finally:
        await reopened.aclose()
    assert target.read_bytes() == manual


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX workbook-copy fixture")
@pytest.mark.parametrize("unavailable", ["missing_receipt", "changed_after_receipt", "over_hash_limit"])
async def test_unverifiable_shell_workbook_keeps_its_live_bytes_and_unknown_history(tmp_path, monkeypatch, unavailable):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "notice.xlsx"
    manual = workbook("1240.00")
    first = workbook("988.30", padding="x" * MAX_HASH_BYTES if unavailable == "over_hash_limit" else "")
    (workspace / "first.xlsx").write_bytes(first)
    if unavailable == "missing_receipt":
        monkeypatch.setattr(ProvenanceLedger, "_append", lambda _ledger, _write: False)
    elif unavailable == "changed_after_receipt":
        retain = RecoveryStore.retain_task_write

        def edit_before_retaining(store, write, *, readable_roots):
            target.write_bytes(manual)
            retain(store, write, readable_roots=readable_roots)

        monkeypatch.setattr(RecoveryStore, "retain_task_write", edit_before_retaining)

    manager = workbook_manager(workspace, tmp_path / "records")
    try:
        async with client_for(manager) as client:
            session_id = await dispatch_workbook(client, manager, "Create first workbook.")
            path = f"/v1/sessions/{session_id}/artifacts"
            params = {"path": target.name, "history": "true"}
            preview = await client.get(f"{path}/read", params=params)
            assert preview.json()["code"] == "task_artifact_version_unknown"
            download = await client.get(f"{path}/stream", params={**params, "download": "true"})
            assert download.status_code == 404
            assert target.read_bytes() == (manual if unavailable == "changed_after_receipt" else first)
            assert all(row.get("kind") != "task_write_snapshot" for row in manager.recovery._events())
    finally:
        await manager.aclose()

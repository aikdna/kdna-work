"""Offline file-workbench HTTP and source-operation contracts."""

from __future__ import annotations

import asyncio
import io
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.responses import FileResponse

from coworker.providers import ModelCapabilities, ProviderClient
from coworker.server import SessionManager, create_app
from coworker.sessions import SessionRecord


class OfflineProvider(ProviderClient):
    def complete(self, **kwargs):
        raise AssertionError("file operations must not call a model")

    def capabilities(self, model):
        return ModelCapabilities()


@pytest.fixture
def files(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = SessionManager(workspace=workspace, data_dir=tmp_path / "state",
                             provider=OfflineProvider())
    manager.session_store.save(SessionRecord(
        session_id="known", workspace=str(workspace), model="", mode="interactive", agent="cowork",
    ))
    client = TestClient(create_app(manager))
    yield manager, client, workspace
    client.close()


def stream(client, path, *, headers=None, download=False, method="GET"):
    return client.request(method, "/v1/sessions/known/artifacts/stream",
                          params={"path": path, "download": str(download).lower()},
                          headers=headers or {})


@pytest.mark.parametrize("header,expected,status", [
    (None, b"0123456789", 200), ("bytes=2-4", b"234", 206),
    ("bytes=-3", b"789", 206), ("bytes=7-", b"789", 206),
    ("bytes=7-99", b"789", 206), ("bytes=10-", None, 416),
    ("bytes=0-1garbage", None, 400), ("items=0-2", None, 400),
])
def test_file_ranges_are_exact(files, header, expected, status):
    _, client, workspace = files
    (workspace / "clip.mp4").write_bytes(b"0123456789")
    response = stream(client, "clip.mp4", headers={"Range": header} if header else None)
    assert response.status_code == status
    if expected is not None:
        assert response.content == expected
        assert int(response.headers["content-length"]) == len(expected)
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "private, no-store"


def test_multiple_ranges_are_not_silently_reduced_to_first(files):
    _, client, workspace = files
    (workspace / "clip.mp4").write_bytes(b"0123456789")
    response = stream(client, "clip.mp4", headers={"Range": "bytes=0-1,8-9"})
    assert response.status_code == 206
    assert response.headers["content-type"].startswith("multipart/byteranges")
    assert b"Content-Range: bytes 0-1/10" in response.content
    assert b"Content-Range: bytes 8-9/10" in response.content


@pytest.mark.parametrize("header", [None, "bytes=0-9", "bytes=0-1,8-9"])
@pytest.mark.parametrize("remaining", [b"", b"01234"])
def test_file_truncation_aborts_transfer_without_empty_loop_or_false_completion(files, header, remaining):
    from starlette.requests import Request

    _, client, workspace = files
    target = workspace / "changing.mp4"
    target.write_bytes(b"0123456789")
    scope = {"type": "http", "method": "GET", "headers":
             [(b"range", header.encode())] if header else []}
    route = next(r for r in client.app.routes if r.path.endswith("/artifacts/stream"))
    response = route.endpoint("known", target.name, Request(scope))
    target.write_bytes(remaining)  # after validation/stat, before streaming reads
    events = []
    async def send(event):
        events.append(event)
        if len(events) > 20:
            raise AssertionError("ASGI empty-loop guard: transfer failed to stop")
    async def receive():
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}
    with pytest.raises(RuntimeError, match="Artifact transfer failed"):
        asyncio.run(response(scope, receive, send))
    assert len(events) < 10
    assert not any(e["type"] == "http.response.body" and not e.get("more_body", False)
                   for e in events)


def test_head_if_range_and_empty_file(files):
    _, client, workspace = files
    (workspace / "clip.mp4").write_bytes(b"0123456789")
    head = stream(client, "clip.mp4", method="HEAD")
    assert head.status_code == 200 and head.content == b""
    assert head.headers["content-length"] == "10"
    etag = head.headers["etag"]
    changed = stream(client, "clip.mp4", headers={"Range": "bytes=1-2", "If-Range": '"stale"'})
    assert changed.status_code == 200 and changed.content == b"0123456789"
    same = stream(client, "clip.mp4", headers={"Range": "bytes=1-2", "If-Range": etag})
    assert same.status_code == 206 and same.content == b"12"
    (workspace / "empty.mp4").write_bytes(b"")
    assert stream(client, "empty.mp4").content == b""
    assert stream(client, "empty.mp4", headers={"Range": "bytes=0-"}).status_code == 416


@pytest.mark.parametrize("pathsend", [False, True])
def test_stream_uses_bounded_file_response_and_safe_download_name(files, pathsend):
    _, client, workspace = files
    name = '报告 "final".mp4'
    (workspace / name).write_bytes(b"x" * (256 * 1024))
    route = next(r for r in client.app.routes if r.path.endswith("/artifacts/stream"))
    from starlette.requests import Request
    response = route.endpoint("known", name, Request({"type": "http", "headers": []}))
    assert isinstance(response, FileResponse) and response.chunk_size <= 64 * 1024
    chunks = []
    async def send(event):
        assert event["type"] != "http.response.pathsend", "file reads must not bypass the EOF guard"
        if event["type"] == "http.response.body":
            chunks.append(event["body"])
    async def receive():
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}
    scope = {"type": "http", "method": "GET", "headers": [], "extensions":
             {"http.response.pathsend": {}} if pathsend else {}}
    asyncio.run(response(scope, receive, send))
    assert len(chunks) > 1 and max(map(len, chunks)) <= 64 * 1024
    assert sum(map(len, chunks)) == 256 * 1024
    download = stream(client, name, download=True)
    disposition = download.headers["content-disposition"]
    assert disposition.startswith("attachment; filename*=utf-8''")
    assert "%22final%22" in disposition and "\r" not in disposition and "\n" not in disposition


def test_file_auth_and_roots_are_not_relaxed(files, tmp_path, monkeypatch):
    manager, _, workspace = files
    (workspace / "safe.txt").write_text("safe")
    foreign = tmp_path / "foreign.txt"
    foreign.write_text("outside")
    (workspace / "escape.txt").symlink_to(foreign)
    monkeypatch.setenv("COWORKER_API_TOKEN", "offline-token")
    client = TestClient(create_app(manager))
    assert stream(client, "safe.txt").status_code == 401
    assert stream(client, "safe.txt", method="HEAD").status_code == 401
    headers = {"X-Kdna-Work-Token": "offline-token"}
    for path in ("../foreign.txt", str(foreign), "escape.txt", "missing.txt"):
        assert stream(client, path, headers=headers).status_code == 404
    # Authenticated file operations still require an actual session workspace binding.
    assert stream(client, "safe.txt", headers=headers).content == b"safe"
    query = client.get("/v1/sessions/known/artifacts/stream",
                       params={"path": "safe.txt", "token": "offline-token"})
    assert query.content == b"safe"
    client.close()


@pytest.mark.parametrize("suffix,kind,mime", [
    (".mp4", "video", "video/mp4"), (".webm", "video", "video/webm"),
    (".mp3", "audio", "audio/mpeg"), (".wav", "audio", "audio/wav"),
    (".m4a", "audio", "audio/mp4"), (".ogg", "audio", "audio/ogg"),
])
def test_media_read_only_returns_metadata_and_is_listed(files, monkeypatch, suffix, kind, mime):
    manager, _, workspace = files
    target = workspace / ("media" + suffix)
    target.write_bytes(b"\x00\xffbinary")
    record = manager.session_store.load("known")
    record.messages = [{"role": "assistant", "content": f"[Media](artifact:{target.name})"}]
    manager.session_store.save(record)
    original = Path.open
    def no_media_read(path, *args, **kwargs):
        assert path != target, "media read must not read/base64 the file"
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", no_media_read)
    result = manager.read_artifact("known", target.name)
    assert result["ok"] and result["kind"] == kind and result["mime"] == mime
    assert result["abs_path"] == str(target) and result["size"] == 8
    assert "data_url" not in result and "content" not in result
    assert next(a for a in manager.list_artifacts("known") if a["name"] == target.name)["kind"] == kind


@pytest.mark.parametrize("length,truncated", [(500000, False), (500001, True)])
def test_text_read_is_bounded_and_reports_truncation(files, monkeypatch, length, truncated):
    manager, _, workspace = files
    target = workspace / "large.txt"
    target.write_text("字" * length)
    original = Path.open
    class BoundedText(io.StringIO):
        def read(self, size=-1):
            assert 0 < size <= 500001, "text read must have a finite preview bound"
            return super().read(size)
    def opened(path, *args, **kwargs):
        return BoundedText("字" * length) if path == target else original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", opened)
    result = manager.read_artifact("known", target.name)
    assert result["ok"] and len(result["content"]) == 500000
    assert result["truncated"] is truncated


def test_native_operation_validates_mode_and_reports_launch_not_display(files, monkeypatch):
    manager, _, workspace = files
    (workspace / "safe.txt").write_text("safe")
    launched = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr("subprocess.Popen", lambda *a, **kw: launched.append(a))
    invalid = manager.reveal_artifact("known", "safe.txt", "anything")
    assert invalid["ok"] is False and launched == []
    for mode in ("open", "reveal"):
        result = manager.reveal_artifact("known", "safe.txt", mode)
        assert result["ok"] and result["action"] == "launched" and result["mode"] == mode
    assert len(launched) == 2


def test_native_operation_failure_is_visible_without_opening_any_app(files, monkeypatch):
    manager, _, workspace = files
    (workspace / "safe.txt").write_text("safe")
    monkeypatch.setattr(sys, "platform", "darwin")
    def fail(*args, **kwargs):
        raise OSError("launcher unavailable")
    monkeypatch.setattr("subprocess.Popen", fail)
    result = manager.reveal_artifact("known", "safe.txt", "open")
    assert result == {"ok": False, "error": "launcher unavailable"}
    assert manager.reveal_artifact("known", "../outside", "open")["ok"] is False


def test_office_fallback_only_exposes_original_operations(files):
    manager, client, workspace = files
    target = workspace / "report.docx"
    raw = b"fixture-not-converted"
    target.write_bytes(raw)
    metadata = manager.read_artifact("known", target.name)
    assert metadata["ok"] and metadata["kind"] == "office"
    assert metadata["path"] == target.name and metadata["abs_path"] == str(target)
    assert "data_url" not in metadata
    download = stream(client, target.name, download=True)
    assert download.content == raw and download.headers["content-disposition"].startswith("attachment;")
    # Unsupported conversion is not presented as a successful/empty PDF API.
    assert client.post("/v1/sessions/known/artifacts/preview", json={"path": target.name}).status_code == 404


def test_read_failure_is_an_error_and_not_empty_success(files, monkeypatch):
    manager, _, workspace = files
    target = workspace / "unreadable.txt"
    target.write_text("unreadable")
    original = Path.open
    def opened(path, *args, **kwargs):
        if path == target:
            raise PermissionError("fixture permission denied")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", opened)
    result = manager.read_artifact("known", target.name)
    assert not result["ok"] and "permission denied" in result["error"]
    assert "content" not in result

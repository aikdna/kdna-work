"""Authenticated local routes for the separate legacy conversation reader."""

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from ..legacy_archive import LegacyArchive, LegacyArchiveError


def register_legacy_archive_routes(app: FastAPI, manager) -> None:
    archive = LegacyArchive(manager.data_dir)
    path = "/v1/recovery/legacy-archive"

    def error_response(error: LegacyArchiveError) -> JSONResponse:
        return JSONResponse({"code": error.code}, status_code=error.http_status)

    @app.get(path)
    def legacy_archive_status():
        return archive.status()

    @app.post(f"{path}/open")
    def open_legacy_archive():
        try:
            return archive.open()
        except LegacyArchiveError as error:
            return error_response(error)

    @app.get(f"{path}/{{handle}}/sessions/{{session_id}}")
    def read_legacy_archive(handle: str, session_id: str):
        try:
            return archive.read(handle, session_id)
        except LegacyArchiveError as error:
            return error_response(error)

    @app.delete(f"{path}/{{handle}}")
    def close_legacy_archive(handle: str):
        archive.close(handle)
        return {"ok": True}

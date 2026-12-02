"""F0 native KDNA routes — exact CLI contract, registered but not wired into the GUI.

These endpoints expose ``coworker.tools.kdna_native`` over HTTP. They are additive:
the legacy ``/v1/kdna/*`` plan-load/load/activation routes keep their existing
behaviour until F1/F3 migrate their consumers. Deployment, account and release
surfaces are untouched.
"""

from __future__ import annotations

from typing import Any, Optional

from ..tools import kdna_native as _native


def _budget(value: Any) -> Any:
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return value


def register_kdna_native_routes(app, manager) -> None:
    """Attach the F0 native endpoints to the FastAPI app (one call from create_app)."""

    def _ws() -> Optional[str]:
        return manager.current_workspace

    def _failure(exc: Exception) -> dict[str, Any]:
        return {
            "ok": False,
            "error": "KDNA_NATIVE_ROUTE_FAILURE",
            "message": str(exc),
        }

    @app.get("/v1/kdna/native-status")
    def kdna_native_status() -> dict[str, Any]:
        """Fixed entry, Node, and the verified CLI/Core/Read trio. Never invokes the CLI."""
        return _native.status()

    @app.post("/v1/kdna/read")
    def kdna_native_read(body: dict[str, Any]) -> dict[str, Any]:
        """One Allow-Read call. Returns the public channel unchanged."""
        asset = body.get("asset", "")
        if not isinstance(asset, str) or not asset:
            return {"ok": False, "error": "missing 'asset' path"}
        try:
            return _native.read(
                asset,
                mode=body.get("mode") or "catalog",
                budget=_budget(body.get("budget", 1_000_000)),
                selection=body.get("selection"),
                view=body.get("view") or "raw",
                workspace=_ws(),
            )
        except Exception as exc:  # noqa: BLE001 — the route never fabricates success
            return _failure(exc)

    @app.post("/v1/kdna/session-expand")
    def kdna_native_session_expand(body: dict[str, Any]) -> dict[str, Any]:
        """exact_selection followed by expand; the returned handle is reused verbatim."""
        asset = body.get("asset", "")
        if not isinstance(asset, str) or not asset:
            return {"ok": False, "error": "missing 'asset' path"}
        try:
            return _native.session_expand(
                asset,
                body.get("selection"),
                budget=_budget(body.get("budget", 1_000_000)),
                view=body.get("view") or "raw",
                workspace=_ws(),
            )
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)

    @app.post("/v1/kdna/native-create")
    def kdna_native_create(body: dict[str, Any]) -> dict[str, Any]:
        """Create a new .kdna from an authored JSON document (no-replace)."""
        authored = body.get("authored", "")
        output = body.get("output", "")
        if not authored or not output:
            return {"ok": False, "error": "authored and output are required"}
        try:
            return _native.create(authored, output, workspace=_ws())
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)

    @app.post("/v1/kdna/source-open")
    def kdna_native_source_open(body: dict[str, Any]) -> dict[str, Any]:
        """Open a public source for edit; expected_a is passed through unchanged."""
        asset = body.get("asset", "")
        expected_a = body.get("expected_a", "")
        if not asset or not expected_a:
            return {"ok": False, "error": "asset and expected_a are required"}
        try:
            return _native.source_open(asset, expected_a, workspace=_ws())
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)

    @app.post("/v1/kdna/source-pack")
    def kdna_native_source_pack(body: dict[str, Any]) -> dict[str, Any]:
        """Save a full-replacement edit as a new .kdna (no-replace)."""
        asset = body.get("asset", "")
        edits = body.get("edits", "")
        expected_a = body.get("expected_a", "")
        output = body.get("output", "")
        if not asset or not edits or not expected_a or not output:
            return {
                "ok": False,
                "error": "asset, edits, expected_a and output are required",
            }
        try:
            return _native.source_pack(
                asset, edits, expected_a, output, workspace=_ws()
            )
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)

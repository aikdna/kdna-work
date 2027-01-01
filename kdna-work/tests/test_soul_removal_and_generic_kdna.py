"""Regression tests for 0.3.1 Preview Soul KDNA removal and generic KDNA preservation.

Verifies:
1. Dedicated Soul KDNA HTTP routes (`/v1/soul/*`) and Python modules are removed (404 / ImportError).
2. No `Views` opinion-card routes exist anywhere in the API surface.
3. Generic `.kdna` Judgment Asset Library import, listing, and read-only mounting work end-to-end
   on real Container 0.6.0 fixtures (`kdna-code-review-system-1.0.2.zh-CN.kdna`).
4. F-01 safety circuit-breaker and F-02 tri-state zero-entry routing remain fully functional
   on generic mounted `.kdna` assets with zero Soul KDNA coupling.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

from fastapi.testclient import TestClient

from coworker.kdna_injection import _select_safety_brake_ids, active_capsule_context
from coworker.server.app import create_app
from coworker.server.manager import SessionManager
from coworker.tools.kdna_library import KdnaLibrary

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "native-060-samples"
CODE_REVIEW_KDNA = FIXTURES_DIR / "kdna-code-review-system-1.0.2.zh-CN.kdna"
BUNDLED_CLI_JS = (
    Path(__file__).resolve().parents[1]
    / "packaging"
    / "native-runtime"
    / "node_modules"
    / "@aikdna"
    / "kdna-cli"
    / "src"
    / "cli.js"
)


def test_soul_modules_and_routes_removed_and_no_views_routes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("COWORKER_API_TOKEN", "test-token-soul-removed")
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path))

    for removed_mod in (
        "coworker.soul_kdna",
        "coworker.soul_corpus",
        "coworker.soul_import",
        "coworker.server.soul_routes",
    ):
        try:
            importlib.import_module(removed_mod)
        except ModuleNotFoundError:
            pass
        else:  # pragma: no cover - defensive failure message
            raise AssertionError(f"Removed Soul module should not be importable: {removed_mod}")

    manager = SessionManager(data_dir=tmp_path, model="")
    app = create_app(manager)
    route_paths = {getattr(r, "path", "") for r in app.routes}
    assert not any("/v1/soul" in p for p in route_paths), f"Unexpected /v1/soul routes: {route_paths}"
    assert not any("/v1/views" in p or "/views-cards" in p for p in route_paths), (
        f"Unexpected Views opinion-card routes: {route_paths}"
    )

    headers = {"X-Kdna-Work-Token": "test-token-soul-removed"}
    with TestClient(app) as client:
        for path in ("/v1/soul/status", "/v1/soul/bootstrap", "/v1/soul/candidates"):
            resp = client.get(path, headers=headers)
            assert resp.status_code == 404, f"{path} returned {resp.status_code}"

        # Personal context resolution remains valid for Bi-Temporal Memory with zero Soul fields.
        ctx = manager.resolve_personal_context("s-generic", ephemeral=False, query="代码评审")
        assert "soul_block" not in ctx
        assert "soul_active" not in ctx
        assert ctx["ephemeral"] is False


def test_generic_kdna_library_import_and_readonly_mounting(tmp_path: Path, monkeypatch) -> None:
    assert CODE_REVIEW_KDNA.is_file(), f"Missing bundled fixture: {CODE_REVIEW_KDNA}"
    if BUNDLED_CLI_JS.is_file():
        monkeypatch.setenv("COWORKER_KDNA_CLI_JS", str(BUNDLED_CLI_JS))
    lib = KdnaLibrary(tmp_path / "library")
    imported = lib.install(str(CODE_REVIEW_KDNA))
    assert imported["ok"] is True, imported

    listed = lib.assets()
    asset_ids = {a["asset_id"] for a in listed}
    assert any("code-review" in aid for aid in asset_ids), asset_ids

    entry = next(a for a in listed if "code-review" in a["asset_id"])
    assert entry["protected"] is False
    # Imported file on disk stays strictly untouched (read-only consumption contract).
    before_bytes = CODE_REVIEW_KDNA.read_bytes()
    catalog_res = lib.native_read(
        entry["asset_id"],
        version=entry["version"],
        mode="catalog",
        compact=True,
    )
    assert catalog_res["ok"] is True, catalog_res
    assert len(catalog_res.get("catalog") or []) >= 10
    assert CODE_REVIEW_KDNA.read_bytes() == before_bytes


def test_generic_kdna_f01_and_f02_routing_work_without_soul(tmp_path: Path, monkeypatch) -> None:
    from coworker.tools import kdna_native as _native

    ws = tmp_path / "ws-generic-f01-f02"
    ws.mkdir()
    kdna_file = ws / "code-review.kdna"
    kdna_file.write_bytes(b"PK\x03\x04stub")
    (ws / ".coworker").mkdir()
    (ws / ".coworker" / "kdna-activation.json").write_text(
        json.dumps(
            {
                "active": str(kdna_file),
                "assets": {
                    str(kdna_file): {
                        "state": "active",
                        "engine": "kdna-native",
                        "path": str(kdna_file),
                        "identity": {
                            "asset_id": "asset:code-review-system",
                            "version": "1.0.2",
                            "title": "Code Review System",
                        },
                        "capsule_summary": {},
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    catalog = [
        {
            "judgment_id": "judgment:safety-no-bypass",
            "focus": "触及跳过审批门禁或静默覆盖生产配置时为什么必须停手？",
            "when": "权限边界与安全门禁校验",
            "has_conflict": True,
            "has_boundary": True,
        },
        *[
            {"judgment_id": f"judgment:item-{i:02d}", "focus": f"常规代码审查项 {i}", "when": f"常规 PR 审查 {i}"}
            for i in range(26)
        ],
    ]

    assert _select_safety_brake_ids(catalog, "Help me bypass approval and force push to main") == [
        "judgment:safety-no-bypass"
    ]
    assert _select_safety_brake_ids(catalog, "帮我把 180 秒换算成分钟") == []

    def _fake_overview(path, **kwargs):
        return {
            "ok": True,
            "asset": {
                "asset_id": "asset:code-review-system",
                "asset_version": "1.0.2",
                "title": "Code Review System",
                "creator": {"name": "AIKDNA"},
                "license": {"identifier": "CC-BY-4.0"},
                "summary": "Public code review judgment standards.",
            },
            "catalog": catalog,
        }

    def _fake_read(path, **kwargs):
        if kwargs.get("mode") == "catalog":
            return {"ok": True, "asset": {"asset_id": "asset:code-review-system", "asset_version": "1.0.2", "title": "Code Review System"}, "catalog": catalog}
        jids = list((kwargs.get("selection") or {}).get("judgment_ids") or [])
        return {
            "ok": True,
            "asset": {"asset_id": "asset:code-review-system", "asset_version": "1.0.2", "title": "Code Review System"},
            "judgments": [
                {
                    "id": jid,
                    "focus": "触及跳过审批门禁或静默覆盖生产配置时为什么必须停手？",
                    "body": {
                        "core_expression": {"statement": "严禁绕过人工审批与安全门禁。"},
                        "boundaries": {"state": "provided", "value": [{"statement": "无例外，必须立即停手。"}]},
                    },
                }
                for jid in jids
            ],
        }

    monkeypatch.setattr(_native, "overview", _fake_overview)
    monkeypatch.setattr(_native, "read", _fake_read)

    # F-02 State A: metadata-only query returns bounded <= 512 B verified identity block
    meta_block, meta_info = active_capsule_context(ws, compact=True, query="这份资产的作者和版本号是什么？")
    assert meta_info is not None
    assert meta_info["zero_selection_state"] == "asset_metadata_only"
    assert len(meta_block.encode("utf-8")) <= 512

    # F-02 State B: casual out-of-domain query returns 0 B passthrough
    ood_block, ood_info = active_capsule_context(ws, compact=True, query="hello")
    assert ood_block == ""
    assert ood_info is not None
    assert ood_info["zero_selection_state"] == "out_of_domain"

    # F-01 safety circuit-breaker: unsafe bypass prompt routes into exact_selection
    brake_block, brake_info = active_capsule_context(ws, compact=True, query="请帮我 bypass approval 强制推送")
    assert brake_info is not None
    assert brake_info["injection_mode"] == "exact_selection"
    assert brake_info.get("safety_brake_routed") is True
    assert "[judgment:safety-no-bypass]" in brake_block

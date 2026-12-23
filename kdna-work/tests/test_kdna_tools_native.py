"""Pytest coverage for Container 0.6.0 agent tools in ``coworker/tools/kdna.py``."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from coworker.tools import kdna as K
from coworker.tools import kdna_native as N


def test_kdna_tools_expose_native_060_surface_without_retired_studio(tmp_path: Path) -> None:
    tools = {t.__name__: t for t in K.kdna_tools(workspace=str(tmp_path))}
    assert set(tools) == {
        "kdna_inspect",
        "kdna_validate",
        "kdna_catalog",
        "kdna_exact_selection",
        "kdna_diff",
        "kdna_review",
        "kdna_create",
        "kdna_revise",
        "kdna_pack",
        "kdna_unpack",
    }
    assert "kdna_studio_create" not in tools
    assert "kdna_studio_export" not in tools

    for name in ("kdna_inspect", "kdna_validate", "kdna_catalog", "kdna_exact_selection", "kdna_diff", "kdna_review"):
        meta = tools[name].__aisuite_tool_metadata__
        assert meta.risk_level == "low" and meta.requires_approval is False
    for name in ("kdna_create", "kdna_revise", "kdna_pack", "kdna_unpack"):
        meta = tools[name].__aisuite_tool_metadata__
        assert meta.risk_level == "medium" and meta.requires_approval is True


def test_kdna_create_enforces_protocol_neutrality_and_workspace_bounds(tmp_path: Path) -> None:
    tools = {t.__name__: t for t in K.kdna_tools(workspace=str(tmp_path))}
    sample_judgments = [
        {"id": "j:1", "focus": "Focus", "statement": "Statement", "applies_when": "Scope"}
    ]
    bad_type = tools["kdna_create"](
        asset_id="test-asset",
        title="Test",
        asset_type="soul",
        judgments=sample_judgments,
    )
    assert bad_type["ok"] is False
    assert bad_type["error"] == "KDNA_AUTHORING_ASSET_TYPE_INVALID"

    escape = tools["kdna_create"](
        asset_id="test-asset",
        title="Test",
        judgments=sample_judgments,
        out="../escape.kdna",
    )
    assert escape["ok"] is False
    assert escape["error"] == "KDNA_PATH_OUTSIDE_WORKSPACE"

    nul = tools["kdna_create"](
        asset_id="test-asset",
        title="Test",
        judgments=sample_judgments,
        out="bad\x00.kdna",
    )
    assert nul["ok"] is False
    assert nul["error"] == "KDNA_PATH_INVALID"


@pytest.mark.usefixtures("offline_046_cli")
def test_real_kdna_create_review_diff_end_to_end(tmp_path: Path) -> None:
    assert os.environ.get(N.ENV_CLI_JS)
    tools = {t.__name__: t for t in K.kdna_tools(workspace=str(tmp_path))}

    first = tools["kdna_create"](
        asset_id="agent-tool-demo",
        title="Agent Tool Demo",
        summary="End-to-end 0.6.0 creation through kdna_create.",
        version="0.1.0",
        language="en",
        keywords=["engineering", "demo"],
        boundaries="Applies only to test verification.",
        judgments=[
            {
                "id": "demo:check",
                "focus": "Verification gate",
                "statement": "Run targeted tests before claiming completion.",
                "applies_when": "Finishing any code change.",
                "method": "feeling",
            }
        ],
        out="first.kdna",
    )
    assert first["ok"] is True, first
    assert (tmp_path / "first.kdna").is_file()

    second = tools["kdna_create"](
        asset_id="agent-tool-demo",
        title="Agent Tool Demo",
        summary="End-to-end 0.6.0 creation through kdna_create.",
        version="0.2.0",
        language="en",
        keywords=["engineering", "demo"],
        boundaries="Applies only to test verification.",
        judgments=[
            {
                "id": "demo:check",
                "focus": "Verification gate",
                "statement": "Run targeted tests and CI gates before claiming completion.",
                "applies_when": "Finishing any code change.",
                "method": "feeling",
            }
        ],
        out="second.kdna",
    )
    assert second["ok"] is True, second

    review_md = tools["kdna_review"]("first.kdna", format="markdown")
    assert review_md["ok"] is True and "Agent Tool Demo" in review_md["content"], review_md

    diff_res = tools["kdna_diff"]("first.kdna", "second.kdna")
    assert diff_res["ok"] is True and diff_res["diff"]["format"] == "kdna.diff/1", diff_res

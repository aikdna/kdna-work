"""Standalone smoke test for the KDNA Container 0.6.0 integration layer.

Tests both:
  1. The agent tool factory contract (coworker/tools/kdna.py)
  2. The core backend dispatch (coworker/tools/kdna_core.py)

Runs WITHOUT requiring external CLIs when invoked standalone. Full native
Container 0.6.0 create/revise/diff/review execution against real
`@aikdna/kdna-cli@0.47.1` is covered in pytest tests below and in
`test_kdna_native_adapter.py` / `test_kdna_authoring.py`.

Usage: python3 tests/test_kdna_tools.py
"""

from __future__ import annotations

import os
import sys
from importlib.util import find_spec
from pathlib import Path

# The dependency-free standalone smoke may supply its own stub. Collected
# tests must leave the installed aisuite package available to other modules.
if __name__ == "__main__" and find_spec("aisuite") is None:
    import types
    from dataclasses import dataclass, field

    aisuite_stub = types.ModuleType("aisuite")


    @dataclass
    class ToolMetadata:
        name: str
        category: str = ""
        risk_level: str = "low"
        capabilities: list = field(default_factory=list)
        requires_approval: bool = False


    aisuite_stub.ToolMetadata = ToolMetadata
    sys.modules["aisuite"] = aisuite_stub

    utils_stub = types.ModuleType("aisuite.utils")
    tools_stub = types.ModuleType("aisuite.utils.tools")


    class Tools:
        def __init__(self, funcs):
            self._funcs = funcs

        def tools(self, format="openai"):
            return []


    tools_stub.Tools = Tools
    utils_stub.tools = tools_stub
    sys.modules["aisuite.utils"] = utils_stub
    sys.modules["aisuite.utils.tools"] = tools_stub

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coworker.tools import kdna as K  # noqa: E402
from coworker.tools import kdna_core as C  # noqa: E402
from coworker.tools import kdna_native as N  # noqa: E402


def check(cond: bool, label: str) -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        raise SystemExit(f"FAILED: {label}")


def test_agent_tool_factory_contract(tmp_path: Path) -> None:
    tools = K.kdna_tools(workspace=str(tmp_path))
    by_name = {t.__name__: t for t in tools}

    expected = {
        "kdna_inspect",
        "kdna_validate",
        "kdna_plan_load",
        "kdna_load",
        "kdna_diff",
        "kdna_review",
        "kdna_create",
        "kdna_revise",
        "kdna_pack",
        "kdna_unpack",
    }
    assert set(by_name) == expected
    assert "kdna_studio_create" not in by_name
    assert "kdna_studio_export" not in by_name

    read_tools = {
        "kdna_inspect",
        "kdna_validate",
        "kdna_plan_load",
        "kdna_load",
        "kdna_diff",
        "kdna_review",
    }
    write_tools = {"kdna_create", "kdna_revise", "kdna_pack", "kdna_unpack"}
    for name in read_tools:
        meta = by_name[name].__aisuite_tool_metadata__
        assert meta.risk_level == "low" and not meta.requires_approval
    for name in write_tools:
        meta = by_name[name].__aisuite_tool_metadata__
        assert meta.risk_level == "medium" and meta.requires_approval

    # Strict Protocol Neutrality: reject non-standard asset_type (e.g. "soul")
    rejected = by_name["kdna_create"](
        asset_id="my-test",
        title="Test",
        asset_type="soul",
        judgments=[
            {
                "id": "j:1",
                "focus": "Focus",
                "statement": "Statement",
                "applies_when": "Always",
            }
        ],
    )
    assert rejected["ok"] is False
    assert rejected["error"] == "KDNA_AUTHORING_ASSET_TYPE_INVALID"

    # Workspace containment & NUL safety on `out`
    escaped = by_name["kdna_create"](
        asset_id="my-test",
        title="Test",
        judgments=[{"id": "j:1", "focus": "F", "statement": "S", "applies_when": "A"}],
        out="../outside.kdna",
    )
    assert escaped["ok"] is False and escaped["error"] == "KDNA_PATH_OUTSIDE_WORKSPACE"

    nul_out = by_name["kdna_create"](
        asset_id="my-test",
        title="Test",
        judgments=[{"id": "j:1", "focus": "F", "statement": "S", "applies_when": "A"}],
        out="bad\x00.kdna",
    )
    assert nul_out["ok"] is False and nul_out["error"] == "KDNA_PATH_INVALID"


def test_real_kdna_create_review_diff_via_agent_tools(tmp_path: Path) -> None:
    if not os.environ.get(N.ENV_CLI_JS):
        import pytest

        pytest.skip("requires COWORKER_KDNA_CLI_JS")

    tools = {t.__name__: t for t in K.kdna_tools(workspace=str(tmp_path))}
    first = tools["kdna_create"](
        asset_id="code-review-sample",
        title="Code review sample",
        summary="Concise standards for reviewing patches.",
        version="0.1.0",
        language="en",
        keywords=["engineering", "review"],
        boundaries="Excludes formatting-only changes.",
        judgments=[
            {
                "id": "review:tests",
                "focus": "Tests alongside behavioral changes",
                "statement": "Require a targeted test for every behavioral fix.",
                "applies_when": "Reviewing non-trivial bug fixes.",
                "method": "feeling",
            }
        ],
        out="first.kdna",
    )
    assert first["ok"] is True, first
    assert (tmp_path / "first.kdna").is_file()

    second = tools["kdna_create"](
        asset_id="code-review-sample",
        title="Code review sample",
        summary="Concise standards for reviewing patches.",
        version="0.2.0",
        language="en",
        keywords=["engineering", "review"],
        boundaries="Excludes formatting-only changes.",
        judgments=[
            {
                "id": "review:tests",
                "focus": "Tests alongside behavioral changes",
                "statement": "Require a deterministic regression test for every behavioral fix.",
                "applies_when": "Reviewing non-trivial bug fixes.",
                "method": "feeling",
            }
        ],
        out="second.kdna",
    )
    assert second["ok"] is True, second

    rev = tools["kdna_review"]("first.kdna", format="markdown")
    assert rev["ok"] is True, rev
    assert "Code review sample" in rev["content"]

    diffed = tools["kdna_diff"]("first.kdna", "second.kdna")
    assert diffed["ok"] is True, diffed
    assert diffed["diff"]["format"] == "kdna.diff/1"


def main() -> None:
    print("KDNA Container 0.6.0 integration layer smoke test")
    print("=" * 55)

    status = C.core_status()
    check(isinstance(status, dict), "core_status returns a dict")
    check("available" in status, "core_status has 'available' key")
    check(status.get("min_supported_version") == "0.6.0", "min_supported_version == 0.6.0")

    for op_name, op in (
        ("inspect", C.inspect),
        ("validate", C.validate),
        ("plan_load", C.plan_load),
        ("load", C.load),
    ):
        r = op("/nonexistent/test.kdna", workspace="/tmp")
        check(isinstance(r, dict) and "ok" in r, f"{op_name} returns structured dict")

    tools = K.kdna_tools(workspace="/tmp")
    by_name = {t.__name__: t for t in tools}
    expected = {
        "kdna_inspect",
        "kdna_validate",
        "kdna_plan_load",
        "kdna_load",
        "kdna_diff",
        "kdna_review",
        "kdna_create",
        "kdna_revise",
        "kdna_pack",
        "kdna_unpack",
    }
    check(set(by_name) == expected, f"tool set == {sorted(expected)}")
    for name, t in by_name.items():
        check(bool(t.__doc__), f"{name}: has __doc__")
        schema = t.__coworker_schema__
        check(schema["type"] == "function", f"{name}: schema type == function")
        check(schema["function"]["name"] == name, f"{name}: schema name matches")
        check(t.__aisuite_tool_metadata__.name == name, f"{name}: metadata.name matches")

    print("\n" + "=" * 55)
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()

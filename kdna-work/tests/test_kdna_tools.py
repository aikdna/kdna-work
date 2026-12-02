"""Standalone smoke test for the KDNA integration layer.

Tests both:
  1. The agent tool factory contract (coworker/tools/kdna.py)
  2. The Python Core backend (coworker/tools/kdna_core.py)

Runs WITHOUT the real KDNA CLIs or the KDNA Python Core installed: a minimal
`aisuite` stub keeps the module importable without the full OpenWorker
dependency tree, and `kdna_core`'s deferred import handles the missing
`kdna.core` package via its CLI fallback. The full in-process Python-Core
consumption contract is covered separately by `e2e-workspace/verify_python_core.py`
against a real .kdna file.

Usage: python3 tests/test_kdna_tools.py
"""

from __future__ import annotations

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

    # registry.py (pulled in by coworker/tools/__init__.py) needs aisuite.utils.tools.Tools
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

# --- import modules under test ---------------------------------------------- #
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from coworker.tools import kdna as K  # noqa: E402
from coworker.tools import kdna_core as C  # noqa: E402


def check(cond: bool, label: str) -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        raise SystemExit(f"FAILED: {label}")


def main() -> None:
    print("KDNA integration layer smoke test (v2 — Python Core)")
    print("=" * 55)

    # ================================================================== #
    # Part A: Python Core backend
    # ================================================================== #
    print("\n── Part A: kdna_core backend ──")

    print("\nA1. Python Core integration contract (environment-independent)")
    # This smoke test is self-contained and must pass whether or not the real
    # `kdna.core` package is installed (bare `python3` vs the project venv).
    # The module is contractually designed to degrade to the CLI fallback
    # (`engine: "cli"`), so none of these should assume core is present. The
    # full in-process Python-Core path is proven separately by the e2e
    # `verify_python_core.py`, which runs against a real .kdna file in the venv.
    status = C.core_status()
    check(isinstance(status, dict), "core_status returns a dict")
    check("available" in status, "core_status has 'available' key")
    check(isinstance(status.get("available"), bool), "core_status.available is a bool")
    check(status.get("min_supported_version") == "0.6.0",
          "min_supported_version == 0.6.0 (got " + str(status.get("min_supported_version")) + ")")
    if status.get("available"):
        check(bool(status.get("version")), "core installed → version is reported")
    print(f"  [info] core_available() = {status.get('available')} "
          f"(version={status.get('version')}) — fallback path exercised when False")

    print("\nA2. Unified operations return structured dicts (no .kdna file → graceful error)")
    # These should NOT raise — they fall back to CLI or return a structured error.
    r = C.inspect("/nonexistent/test.kdna", workspace="/tmp")
    check(isinstance(r, dict), "inspect returns dict")
    check("ok" in r, "inspect result has 'ok' key")
    check("engine" in r, "inspect result has 'engine' key")

    r = C.validate("/nonexistent/test.kdna", workspace="/tmp")
    check(isinstance(r, dict), "validate returns dict")
    check("ok" in r, "validate result has 'ok' key")

    r = C.plan_load("/nonexistent/test.kdna", workspace="/tmp")
    check(isinstance(r, dict), "plan_load returns dict")
    check("ok" in r, "plan_load result has 'ok' key")

    r = C.load("/nonexistent/test.kdna", workspace="/tmp")
    check(isinstance(r, dict), "load returns dict")
    check("ok" in r, "load result has 'ok' key")

    print("\nA3. CLI fallback infrastructure")
    check(C._resolve_cmd("sh", "@x/y") == ["sh"], "existing binary → bare argv")
    resolved = C._resolve_cmd("kdna-definitely-not-xyz", "@aikdna/kdna-cli")
    check(resolved[:2] == ["npx", "--yes"], "missing binary → npx --yes")

    r = C._run_cli(["kdna-definitely-not-xyz", "inspect", "x.kdna"], cwd="/tmp")
    check(r["ok"] is False, "missing binary → ok=False")
    check("error" in r, "missing binary → structured error")

    print("\nA4. Path resolution")
    check(C._abs("/tmp/ws", "a/b.kdna") == str(Path("/tmp/ws/a/b.kdna").resolve()),
          "relative path joins onto workspace")
    check(C._abs("/tmp/ws", "/abs/x.kdna") == "/abs/x.kdna", "absolute path passes through")

    # ================================================================== #
    # Part B: Agent tool factory
    # ================================================================== #
    print("\n── Part B: agent tool factory ──")

    tools = K.kdna_tools(workspace="/tmp")
    by_name = {t.__name__: t for t in tools}

    print(f"\nB1. Factory returns the expected {len(tools)} tools")
    expected = {
        "kdna_inspect", "kdna_validate", "kdna_plan_load", "kdna_load",
        "kdna_pack", "kdna_unpack", "kdna_studio_create", "kdna_studio_export",
        "kdna_create",
    }
    check(set(by_name) == expected, f"tool set == {sorted(expected)}")

    print("\nB2. Every tool carries the registry contract annotations")
    for name, t in by_name.items():
        check(bool(t.__doc__), f"{name}: has __doc__")
        schema = t.__coworker_schema__
        check(schema["type"] == "function", f"{name}: schema type == function")
        check(schema["function"]["name"] == name, f"{name}: schema name matches")
        check("parameters" in schema["function"], f"{name}: schema has parameters")
        meta = t.__aisuite_tool_metadata__
        check(meta.name == name, f"{name}: metadata.name matches")

    print("\nB3. Risk / approval split (reads free, writes gated)")
    read_tools = ["kdna_inspect", "kdna_validate", "kdna_plan_load", "kdna_load"]
    write_tools = ["kdna_pack", "kdna_unpack", "kdna_studio_create", "kdna_studio_export"]
    for name in read_tools:
        m = by_name[name].__aisuite_tool_metadata__
        check(m.risk_level == "low" and not m.requires_approval, f"{name}: low-risk, no approval")
    for name in write_tools:
        m = by_name[name].__aisuite_tool_metadata__
        check(m.risk_level == "medium" and m.requires_approval, f"{name}: medium-risk, approval-gated")

    print("\nB4. Core tools delegate to Python Core (engine field)")
    # Call inspect on a nonexistent file — should still return a dict with engine info
    r = by_name["kdna_inspect"]("/nonexistent/x.kdna")
    check(isinstance(r, dict) and "engine" in r, "kdna_inspect returns engine-tagged result")

    print("\nB5. Studio arg validation allows scoped npm `name` and blocks traversal/injection")
    check(K._validate_studio_arg("name", "@yourscope/my-domain") is None,
          "scoped name '@yourscope/my-domain' allowed")
    check(K._validate_studio_arg("name", "my-domain") is None,
          "unscoped name 'my-domain' allowed")
    check(K._validate_studio_arg("name", "a/b") is not None,
          "unscoped slash 'a/b' rejected")
    check(K._validate_studio_arg("name", "@yourscope/../escape") is not None,
          "scoped traversal rejected")
    check(K._validate_studio_arg("domain", "@yourscope/my-domain") is not None,
          "scoped slash in domain rejected")
    check(K._validate_studio_arg("domain", "-evil") is not None,
          "leading dash in domain rejected")

    print("\n" + "=" * 55)
    print("ALL CHECKS PASSED ✅")


if __name__ == "__main__":
    main()

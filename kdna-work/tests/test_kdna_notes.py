"""Standalone smoke test for the KDNA note-source tools (coworker/tools/kdna_notes.py).

Runs WITHOUT Obsidian or lark-cli installed. Uses a minimal `aisuite` stub (same
pattern as test_kdna_tools.py) and a temporary fake vault for the filesystem logic.

Usage: python3 tests/test_kdna_notes.py
"""

from __future__ import annotations

import json
import sys
import tempfile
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

# --- import module under test ------------------------------------------------ #
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from coworker.tools import kdna_notes as N  # noqa: E402

CHECKS = []


def check(name: str, cond: bool, detail: str = "") -> None:
    CHECKS.append((name, cond, detail))


# --- factory contract -------------------------------------------------------- #
tools = N.kdna_notes_tools()
names = [t.__aisuite_tool_metadata__.name for t in tools]
expected = [
    "kdna_notes_obsidian_vaults",
    "kdna_notes_obsidian_list",
    "kdna_notes_obsidian_search",
    "kdna_notes_obsidian_read",
    "kdna_notes_feishu_status",
    "kdna_notes_feishu_fetch",
    "kdna_notes_feishu_search",
]
check("factory returns all seven tools", names == expected, f"got {names}")

for t in tools:
    md = t.__aisuite_tool_metadata__
    schema = t.__coworker_schema__
    check(f"{md.name}: schema name matches", schema["function"]["name"] == md.name)
    check(f"{md.name}: read-only low risk", md.risk_level == "low")
    check(f"{md.name}: approval-free", md.requires_approval is False)
    check(f"{md.name}: docstring set from schema", t.__doc__ == schema["function"]["description"])
    params = schema["function"]["parameters"]
    check(f"{md.name}: parameters object", params.get("type") == "object")
    for req in params.get("required", []):
        check(f"{md.name}: required param {req} declared", req in params["properties"])

by_name = {t.__aisuite_tool_metadata__.name: t for t in tools}

# --- Obsidian vault discovery ------------------------------------------------ #
with tempfile.TemporaryDirectory() as tmp:
    cfg = Path(tmp) / "obsidian.json"
    vault_a = Path(tmp) / "VaultA"
    vault_a.mkdir()
    cfg.write_text(
        json.dumps({"vaults": {"id1": {"path": str(vault_a), "ts": 1}, "id2": {"path": str(Path(tmp) / "gone")}}}),
        encoding="utf-8",
    )
    vaults = N.discover_obsidian_vaults(config_path=str(cfg))
    check("discovery finds registered vaults", len(vaults) == 2, f"got {vaults}")
    check("discovery marks existence", vaults[0]["exists"] is True and vaults[1]["exists"] is False)
    check("discovery uses folder name", vaults[0]["name"] == "VaultA")

    missing = N.discover_obsidian_vaults(config_path=str(Path(tmp) / "nope.json"))
    check("missing registry -> empty list, not error", missing == [])

    broken = Path(tmp) / "broken.json"
    broken.write_text("not json", encoding="utf-8")
    check("corrupt registry -> empty list, not error", N.discover_obsidian_vaults(config_path=str(broken)) == [])

# --- Obsidian filesystem logic on a fake vault ------------------------------- #
with tempfile.TemporaryDirectory() as tmp:
    vault = Path(tmp) / "vault"
    (vault / "Projects").mkdir(parents=True)
    (vault / ".obsidian").mkdir()
    (vault / "code-review.md").write_text("# Code review\nAlways prefer small diffs.\n", encoding="utf-8")
    (vault / "Projects" / "merge-judgment.md").write_text(
        "Judgment: merge only when CI is green and a second reviewer approved.\n",
        encoding="utf-8",
    )
    (vault / ".obsidian" / "workspace.md").write_text("app state, not a note\n", encoding="utf-8")
    (vault / "image.png").write_bytes(b"\x89PNG")

    notes = N.list_markdown_notes(vault)
    paths = [n["path"] for n in notes]
    check("list finds the two real notes", set(paths) == {"code-review.md", "Projects/merge-judgment.md"}, f"got {paths}")
    check("list skips .obsidian app state", all(".obsidian" not in p for p in paths))
    check("list skips non-markdown files", all(p.endswith(".md") for p in paths))

    sub = N.list_markdown_notes(vault, folder="Projects")
    check("folder filter works", [n["path"] for n in sub] == ["Projects/merge-judgment.md"])

    hits = N.search_notes(vault, "JUDGMENT")
    check("search is case-insensitive", len(hits) == 1 and hits[0]["path"] == "Projects/merge-judgment.md", f"got {hits}")
    check("search returns line snippets", hits and hits[0]["matches"][0]["line"] == 1)
    check("empty query -> no hits", N.search_notes(vault, "  ") == [])
    check("no match -> no hits", N.search_notes(vault, "zzz-not-present") == [])

    ok = N.read_note(vault, "code-review")
    check("read resolves missing .md suffix", ok["ok"] is True and "small diffs" in ok["content"])
    check("read reports not truncated", ok["truncated"] is False)

    big = vault / "big.md"
    big.write_text("x" * 5000, encoding="utf-8")
    capped = N.read_note(vault, "big.md", max_bytes=100)
    check("read caps content", capped["ok"] is True and len(capped["content"]) == 100)
    check("read flags truncation", capped["truncated"] is True)

    escape = N.read_note(vault, "../outside")
    check("read blocks vault escape", escape["ok"] is False and "escapes" in escape["error"])

    gone = N.read_note(vault, "no-such-note")
    check("read missing note -> structured error", gone["ok"] is False and "not found" in gone["error"])

# --- tool wrappers: error paths (no real vault / no lark-cli) ---------------- #
bad_vault = by_name["kdna_notes_obsidian_list"]("/definitely/not/a/vault")
check("list tool: bad vault -> structured error", bad_vault["ok"] is False and "vault" in bad_vault["error"].lower())

bad_read = by_name["kdna_notes_obsidian_read"]("/definitely/not/a/vault", "x")
check("read tool: bad vault -> structured error", bad_read["ok"] is False)

feishu_status = by_name["kdna_notes_feishu_status"]()
if feishu_status.get("installed"):
    check("feishu status: installed -> ok with auth probe", feishu_status["ok"] is True and "auth" in feishu_status)
else:
    check("feishu status: missing CLI -> actionable error", feishu_status["ok"] is False and "lark-cli" in feishu_status["error"])

bad_format = N.feishu_fetch_doc("https://x.feishu.cn/docx/abc", doc_format="pdf")
check("feishu fetch: unsupported format rejected", bad_format["ok"] is False and "doc_format" in bad_format["error"])

fetch = by_name["kdna_notes_feishu_fetch"]("https://x.feishu.cn/docx/abc")
check("feishu fetch: never raises, structured result", isinstance(fetch, dict) and "ok" in fetch)
if not N.shutil.which(N._LARK_CLI):
    check("feishu fetch: missing CLI -> install hint", fetch["ok"] is False and "lark-cli" in fetch["error"])

# --- feishu search argv construction (verified against lark-cli 1.0.81) ------- #
captured_argv: list = []
orig_run = N._run_lark
def fake_run(argv, timeout=60):
    captured_argv.append(argv)
    return {"ok": True, "argv": argv}

N._run_lark = fake_run
try:
    N.feishu_search_docs("代码评审", limit=15)
    check("search argv matches verified lark-cli shape",
          captured_argv[-1] == ["drive", "+search", "--query", "代码评审", "--page-size", "15", "--format", "json"],
          f"got {captured_argv[-1]}")

    N.feishu_search_docs("x" * 40)
    check("query truncated to 30 code points (server limit)",
          captured_argv[-1][3] == "x" * 30)

    N.feishu_search_docs("q", limit=99)
    check("page-size capped at 20", captured_argv[-1][5] == "20")

    r_empty = N.feishu_search_docs("   ")
    check("empty query -> structured error, no CLI call",
          r_empty["ok"] is False and r_empty["error"] == "empty_query" and len(captured_argv) == 3)

    r_tool = by_name["kdna_notes_feishu_search"]("评审")
    check("search tool routes through wrapper", r_tool["ok"] is True)
finally:
    N._run_lark = orig_run

if __name__ == "__main__":
    # --- report ------------------------------------------------------------------ #
    failed = [c for c in CHECKS if not c[1]]
    for name, ok, detail in CHECKS:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))
    print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed")
    sys.exit(1 if failed else 0)

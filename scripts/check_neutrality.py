#!/usr/bin/env python3
"""Neutrality red-line check (CI-enforceable).

The ecosystem rule: every KDNA create/consume capability in kdna work must have
a CLI/SDK/MCP-equivalent path; the protocol must never gain kdna-work-specific
fields; other agents (codex / opencode / Claude Code) must be able to do
everything kdna work does. This script turns the rule into executable checks:

  C1  Agent tools only reach KDNA through the official wrappers (Python Core
      SDK / @aikdna CLIs) — no private protocol reimplementation.
  C2  Creation payload keys are a subset of the official create-schema
      whitelist — a kdna-work-specific field fails the build.
  C3  Note-source tools are read-only (no write verbs to vaults/Feishu).
  C4  Approval grading is honest: write ops require approval, read ops don't.

Usage: python3 scripts/check_neutrality.py   (exit 1 on any violation)
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KDNA_PY = ROOT / "kdna-work" / "coworker" / "tools" / "kdna.py"
NOTES_PY = ROOT / "kdna-work" / "coworker" / "tools" / "kdna_notes.py"
ROUTES_PY = ROOT / "kdna-work" / "coworker" / "server" / "kdna_routes.py"
FORM_TSX = ROOT / "kdna-work" / "surfaces" / "gui" / "src" / "components" / "KdnaCreateForm.tsx"

# Official create-schema fields (kdna-studio create / Python Core create).
# Anything outside this list in a create payload is a work-specific protocol
# field and a neutrality violation. asset_type/license/creator_name verified
# official: SPEC.md manifest example (asset_type), kdna-core types.d.ts enum,
# and the optional creator provenance clause.
OFFICIAL_CREATE_KEYS = {
    "asset_id", "title", "version", "axioms", "highest_question", "boundaries",
    "worldview", "value_order", "judgment_role", "summary", "description",
    "language", "keywords", "out",
    # official optional manifest fields (SPEC-verified)
    "asset_type", "license", "creator_name",
}

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    CHECKS.append((name, cond, detail))


kdna_src = KDNA_PY.read_text(encoding="utf-8")
notes_src = NOTES_PY.read_text(encoding="utf-8")
routes_src = ROUTES_PY.read_text(encoding="utf-8")
form_src = FORM_TSX.read_text(encoding="utf-8")

# ── C1: tools reach KDNA only via official wrappers ────────────────────────── #
# Every subprocess invocation in kdna.py must go through _run(_resolve_cmd(...))
# or the in-process Python Core (_core). The single allowed subprocess.run is
# the one inside the _run wrapper definition itself.
direct = re.findall(r"subprocess\.(run|Popen|check_output)\(", kdna_src)
check("C1: subprocess used only inside the _run wrapper",
      direct == ["run"] and kdna_src.count("subprocess.run(") == 1,
      f"found {direct}")
pkgs = set(re.findall(r'_KDNA_\w+_PKG\s*=\s*"([^"]+)"', kdna_src))
check("C1: CLI fallbacks are official @aikdna packages only",
      pkgs <= {"@aikdna/kdna-cli", "@aikdna/kdna-studio-cli"} and len(pkgs) >= 1,
      f"got {pkgs}")
check("C1: creation uses the Python Core SDK (in-process official contract)",
      "_core.create(" in kdna_src)

# ── C2: no work-specific fields in create payloads ─────────────────────────── #
# Tool signature params (kdna.py kdna_create)
sig_match = re.search(r"def kdna_create\(([^)]*)\)", kdna_src, re.DOTALL)
sig_params = {
    p.split(":")[0].strip().rstrip(",")
    for p in sig_match.group(1).split("\n")
    if p.strip() and ":" in p
} - {"self"}
check("C2: kdna_create params ⊆ official create schema",
      sig_params <= OFFICIAL_CREATE_KEYS, f"extra={sorted(sig_params - OFFICIAL_CREATE_KEYS)}")

# GUI buildParams keys
gui_keys = set(re.findall(r"params\.(\w+)\s*=", form_src)) | set(
    re.findall(r'params\["(\w+)"\]', form_src)
)
gui_literal = set(re.findall(r'^\s{8}(\w+):\s', form_src, re.MULTILINE))
gui_keys = (gui_keys | gui_literal) & {
    "asset_id", "title", "version", "axioms", "highest_question", "boundaries",
    "worldview", "value_order", "judgment_role", "summary", "description",
    "language", "keywords", "out",
} | (gui_keys - OFFICIAL_CREATE_KEYS - {""})
check("C2: GUI create payload keys ⊆ official create schema",
      gui_keys <= OFFICIAL_CREATE_KEYS, f"extra={sorted(gui_keys - OFFICIAL_CREATE_KEYS)}")

# Server create endpoint forwards only official keys
create_route = re.search(r'def kdna_create\(body[^)]*\)(.*?)(?=@app\.|\Z)', routes_src, re.DOTALL)
if create_route:
    forwarded = set(re.findall(r'body\.get\("(\w+)"', create_route.group(1)))
    check("C2: REST create forwards only official keys",
          forwarded <= OFFICIAL_CREATE_KEYS, f"extra={sorted(forwarded - OFFICIAL_CREATE_KEYS)}")
else:
    check("C2: REST create endpoint found", False, "kdna_create route missing")

# ── C3: note sources are read-only ─────────────────────────────────────────── #
write_verbs = re.findall(r'"(?:\+create|\+update|\+delete|\+import|\+push|append|prepend|move|rename)"', notes_src)
check("C3: note-source tools issue no write verbs", write_verbs == [], f"found {write_verbs}")
check("C3: note tools never write to vault/FS", "write_text" not in notes_src and "write_bytes" not in notes_src)

# ── C4: approval grading honesty ───────────────────────────────────────────── #
annotated = re.findall(
    r"_annotate\((\w+),\s*_\w+_SCHEMA,\s*\"kdna\",\s*\"(\w+)\",\s*(True|False)", kdna_src
)
writes = {"kdna_pack", "kdna_unpack", "kdna_studio_create", "kdna_studio_export", "kdna_create"}
for name, risk, approval in annotated:
    if name in writes:
        check(f"C4: write op {name} requires approval", approval == "True")
    elif name.startswith("kdna_"):
        check(f"C4: read op {name} is approval-free", approval == "False")
notes_annotated = re.findall(
    r"_annotate\((\w+),\s*_\w+_SCHEMA,\s*\"kdna\",\s*\"(\w+)\",\s*(True|False)", notes_src
)
check("C4: all note tools are approval-free read-only",
      all(a == "False" for _, _, a in notes_annotated) and len(notes_annotated) >= 6)

# ── C5: native CLI floor & vendored Python Core parity guards ──────────────── #
NATIVE_PKG = ROOT / "kdna-work" / "packaging" / "native-runtime" / "package.json"
VENDOR_LOAD = ROOT / "vendor" / "kdna-python-sdk" / "kdna" / "core" / "load.py"
SETUP_SH = ROOT / "scripts" / "setup_dev.sh"
TOOLCHAIN_E2E = ROOT / "e2e-workspace" / "verify_toolchain.py"

native_pkg_data = json.loads(NATIVE_PKG.read_text(encoding="utf-8"))
pinned_cli = str(native_pkg_data.get("dependencies", {}).get("@aikdna/kdna-cli", ""))
pinned_match = re.match(r"^(\d+)\.(\d+)\.(\d+)$", pinned_cli)
load_src = VENDOR_LOAD.read_text(encoding="utf-8")
setup_src = SETUP_SH.read_text(encoding="utf-8")
toolchain_src = TOOLCHAIN_E2E.read_text(encoding="utf-8")

floor = re.search(r'MIN_CLI_VERSION="(\d+)\.(\d+)\.(\d+)"', setup_src)
e2e_floor = re.search(r'MIN_CLI_VERSION\s*=\s*\((\d+),\s*(\d+),\s*(\d+)\)', toolchain_src)
check("C5: native runtime CLI pin == setup_dev.sh & verify_toolchain.py floor",
      pinned_match is not None and floor is not None and e2e_floor is not None
      and pinned_match.group(1, 2, 3) == floor.group(1, 2, 3) == e2e_floor.group(1, 2, 3),
      f"pinned={pinned_cli!r}, setup={floor and floor.group(0)}, verify_toolchain={e2e_floor and e2e_floor.group(0)}")
check("C5: core_structure projection is unconditional (JS-core parity)",
      'content["core_structure"] = _project_core_structure' in load_src
      and 'if "core_structure" in core:' not in load_src)

# ── report ─────────────────────────────────────────────────────────────────── #
failed = [c for c in CHECKS if not c[1]]
for name, ok, detail in CHECKS:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))
print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} neutrality checks passed")
sys.exit(1 if failed else 0)

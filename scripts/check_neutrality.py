#!/usr/bin/env python3
"""Neutrality & Container 0.6.0 protocol-integrity check (CI-enforceable).

The ecosystem rule: every KDNA create/consume capability in KDNA Work must have
a CLI/SDK/MCP-equivalent path; the protocol must never gain Work-specific fields
or invented asset types; other agents (Codex / OpenCode / Claude Code) must be
able to do everything KDNA Work does via ``kdna.draft/1`` and the pinned
``@aikdna/kdna-cli`` toolchain.

Executable checks:

  C1  Agent tools reach KDNA strictly through official native Container 0.6.0
      wrappers (``kdna_native``, ``kdna_authoring``, ``kdna_revision``,
      ``kdna_core``) — zero direct subprocess calls in ``kdna.py``, zero retired
      ``@aikdna/kdna-studio-cli`` paths, zero legacy ``_core.create(`` calls,
      zero legacy ``0.43.2`` CLI fallback baggage, and zero legacy pre-0.6.0
      JSON pack compilers/directories.
  C2  Creation payload keys are a subset of the official ``kdna.draft/1`` create
      schema; ``kdna_authoring.py`` targets ``kdna.draft/1`` without legacy
      ``0.36.0`` or unsupported-method hardcodes; zero non-standard
      ``asset_type`` inventions (strictly ``domain|cluster|tool|sample|fixture|bundle``).
  C3  Note-source tools are read-only (no write verbs to vaults/Feishu).
  C4  Approval grading is honest: write ops require approval, read ops don't.
  C5  4-file CLI pin lockstep across ``native-runtime/package.json``,
      ``kdna_native.py``, ``setup_dev.sh``, and ``verify_toolchain.py`` (plus
      ``stage_kdna_native.py`` and ``kdna-native-pins.json``).

Usage: python3 scripts/check_neutrality.py   (exit 1 on any violation)
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KDNA_PY = ROOT / "kdna-work" / "coworker" / "tools" / "kdna.py"
AUTHORING_PY = ROOT / "kdna-work" / "coworker" / "tools" / "kdna_authoring.py"
NATIVE_PY = ROOT / "kdna-work" / "coworker" / "tools" / "kdna_native.py"
PACKS_PY = ROOT / "kdna-work" / "coworker" / "tools" / "kdna_packs.py"
NOTES_PY = ROOT / "kdna-work" / "coworker" / "tools" / "kdna_notes.py"
LEGACY_PACKS_DIR = ROOT / "kdna-work" / "coworker" / "data" / "packs"
LEGACY_LIBRARY_DIR = ROOT / "kdna-work" / "coworker" / "data" / "library"

# Official kdna.draft/1 create-tool parameter whitelist (Container 0.6.0).
# Anything outside this set on `kdna_create` is a Work-specific protocol field
# and a neutrality violation.
OFFICIAL_DRAFT_CREATE_KEYS = {
    "asset_id",
    "title",
    "judgments",
    "summary",
    "scope",
    "highest_question",
    "version",
    "language",
    "asset_type",
    "creator",
    "boundaries",
    "exceptions",
    "misuse",
    "worldview",
    "value_order",
    "sources",
    "sections",
    "relationships",
    "keywords",
    "description",
    "license",
    "lineage",
    "out",
}

OFFICIAL_ASSET_TYPES = {"domain", "cluster", "tool", "sample", "fixture", "bundle"}

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    CHECKS.append((name, cond, detail))


kdna_src = KDNA_PY.read_text(encoding="utf-8")
authoring_src = AUTHORING_PY.read_text(encoding="utf-8")
native_src = NATIVE_PY.read_text(encoding="utf-8")
packs_src = PACKS_PY.read_text(encoding="utf-8")
notes_src = NOTES_PY.read_text(encoding="utf-8")

# ── C1: official Container 0.6.0 wrappers only (no retired studio / legacy) ── #
direct_subproc = re.findall(r"subprocess\.(run|Popen|check_output)\(", kdna_src)
check(
    "C1: kdna.py uses zero raw subprocess calls (delegates to native wrappers)",
    direct_subproc == [],
    f"found {direct_subproc}",
)
check(
    "C1: retired @aikdna/kdna-studio-cli and kdna_studio_* tools removed",
    "@aikdna/kdna-studio-cli" not in kdna_src
    and "kdna_studio_create" not in kdna_src
    and "kdna_studio_export" not in kdna_src,
)
check(
    "C1: legacy _core.create() removed from kdna.py; native kdna.draft/1 authoring used",
    "_core.create(" not in kdna_src
    and "_authoring.create_from_kdna_draft(" in kdna_src
    and "_revision.revise_from_draft(" in kdna_src,
)
check(
    "C1: non-pinned CLI compatibility requires an explicit source binding",
    "LEGACY_CLI_VERSION" not in native_src
    and re.search(
        r'if source == "app-private":\s+'
        r"cli_version = _check_version\(cli_manifest, CLI_PACKAGE, CLI_VERSION, cli_path\).*?"
        r"_verify_bundled_manifest\(cli_dir, cli_path, core_path, read_path\)\s+"
        r"else:",
        native_src,
        re.DOTALL,
    ) is not None
    and re.search(
        r"if is_compatible_semver\(cli_version, MIN_COMPAT_CLI_VERSION\):.*?"
        r"elif cli_version in _EXPLICIT_CLI_COMPANIONS:",
        native_src,
        re.DOTALL,
    ) is not None,
)
legacy_json_count = (
    len(list(LEGACY_PACKS_DIR.glob("*.json"))) if LEGACY_PACKS_DIR.is_dir() else 0
) + (
    len(list(LEGACY_LIBRARY_DIR.glob("*.json"))) if LEGACY_LIBRARY_DIR.is_dir() else 0
)
check(
    "C1: legacy pre-0.6.0 packs/library JSONs deleted and kdna_packs.py has no legacy compiler",
    legacy_json_count == 0
    and "_core.create(" not in packs_src
    and "axioms" not in packs_src,
    f"legacy_json_count={legacy_json_count}",
)

# ── C2: Protocol Neutrality & kdna.draft/1 schema discipline ───────────────── #
sig_match = re.search(r"def kdna_create\(([^)]*)\)", kdna_src, re.DOTALL)
sig_params: set[str] = set()
if sig_match:
    sig_params = {
        p.split(":")[0].strip().rstrip(",")
        for p in sig_match.group(1).split("\n")
        if p.strip() and ":" in p
    } - {"self"}
check(
    "C2: kdna_create params ⊆ official kdna.draft/1 create schema",
    bool(sig_match) and sig_params <= OFFICIAL_DRAFT_CREATE_KEYS and "judgments" in sig_params,
    f"extra={sorted(sig_params - OFFICIAL_DRAFT_CREATE_KEYS)}",
)
check(
    "C2: kdna_create carries no legacy 0.1.0 axioms/judgment_role params",
    "axioms" not in sig_params and "judgment_role" not in sig_params,
    f"params={sorted(sig_params)}",
)
check(
    "C2: kdna_authoring.py targets kdna.draft/1 with no 0.36.0 or method-rejection hardcodes",
    'DRAFT_FORMAT = "kdna.draft/1"' in authoring_src
    and '"0.36.0"' not in authoring_src
    and "KDNA_AUTHORING_METHOD_TERM_UNSUPPORTED" not in authoring_src,
)

# Verify kdna_authoring.ASSET_TYPES matches the exact official enum and no tool
# invents non-standard asset_type values (e.g. "soul" or "personal").
enum_match = re.search(
    r"ASSET_TYPES\s*=\s*frozenset\(\{([^}]*)\}\)", authoring_src, re.DOTALL
)
declared_asset_types = (
    set(re.findall(r'"([^"]+)"', enum_match.group(1))) if enum_match else set()
)
check(
    "C2: kdna_authoring.ASSET_TYPES == official Core enum",
    declared_asset_types == OFFICIAL_ASSET_TYPES,
    f"got={sorted(declared_asset_types)}",
)

invented_hits: list[str] = []
non_standard_type_re = re.compile(
    r"""["']?asset_type["']?\s*[:=]\s*["'](soul|personal|work|memory|custom)["']"""
)
for path, src in (
    (KDNA_PY, kdna_src),
    (AUTHORING_PY, authoring_src),
    (NATIVE_PY, native_src),
    (PACKS_PY, packs_src),
):
    for match in non_standard_type_re.finditer(src):
        invented_hits.append(f"{path.name}:{match.group(0)}")
check(
    "C2: zero non-standard asset_type inventions (e.g. asset_type='soul')",
    invented_hits == [],
    f"found {invented_hits}",
)

# ── C3: note sources are read-only ─────────────────────────────────────────── #
write_verbs = re.findall(
    r'"(?:\+create|\+update|\+delete|\+import|\+push|append|prepend|move|rename)"',
    notes_src,
)
check("C3: note-source tools issue no write verbs", write_verbs == [], f"found {write_verbs}")
check(
    "C3: note tools never write to vault/FS",
    "write_text" not in notes_src and "write_bytes" not in notes_src,
)

# ── C4: approval grading honesty ───────────────────────────────────────────── #
annotated = re.findall(
    r"_annotate\((\w+),\s*_\w+_SCHEMA,\s*\"kdna\",\s*\"(\w+)\",\s*(True|False)",
    kdna_src,
)
writes = {"kdna_create", "kdna_revise", "kdna_pack", "kdna_unpack"}
reads = {
    "kdna_inspect",
    "kdna_validate",
    "kdna_catalog",
    "kdna_read",
    "kdna_exact_selection",
    "kdna_diff",
    "kdna_review",
}
annotated_names = {name for name, _, _ in annotated}
check(
    "C4: kdna_tools exposes the expected read + write Container 0.6.0 tools",
    annotated_names == (writes | reads),
    f"got={sorted(annotated_names)}",
)
for name, _risk, approval in annotated:
    if name in writes:
        check(f"C4: write op {name} requires approval", approval == "True")
    elif name.startswith("kdna_"):
        check(f"C4: read op {name} is approval-free", approval == "False")

notes_annotated = re.findall(
    r"_annotate\((\w+),\s*_\w+_SCHEMA,\s*\"kdna\",\s*\"(\w+)\",\s*(True|False)",
    notes_src,
)
check(
    "C4: all note tools are approval-free read-only",
    all(a == "False" for _, _, a in notes_annotated) and len(notes_annotated) >= 6,
)

# ── C5: 4-file CLI pin lockstep & native runtime pin consistency ───────────── #
NATIVE_PKG = ROOT / "kdna-work" / "packaging" / "native-runtime" / "package.json"
STAGE_PY = ROOT / "kdna-work" / "packaging" / "stage_kdna_native.py"
PINS_JSON = ROOT / "kdna-work" / "packaging" / "kdna-native-pins.json"
SETUP_SH = ROOT / "scripts" / "setup_dev.sh"
TOOLCHAIN_E2E = ROOT / "e2e-workspace" / "verify_toolchain.py"

native_pkg_data = json.loads(NATIVE_PKG.read_text(encoding="utf-8"))
pinned_cli = str(native_pkg_data.get("dependencies", {}).get("@aikdna/kdna-cli", ""))
pinned_match = re.match(r"^(\d+)\.(\d+)\.(\d+)$", pinned_cli)

native_cli_m = re.search(r'CLI_VERSION\s*=\s*"(\d+)\.(\d+)\.(\d+)"', native_src)
native_core_m = re.search(r'CORE_VERSION\s*=\s*"(\d+)\.(\d+)\.(\d+)"', native_src)
native_read_m = re.search(r'READ_VERSION\s*=\s*"(\d+)\.(\d+)\.(\d+)"', native_src)

setup_src = SETUP_SH.read_text(encoding="utf-8")
toolchain_src = TOOLCHAIN_E2E.read_text(encoding="utf-8")
floor = re.search(r'MIN_CLI_VERSION="(\d+)\.(\d+)\.(\d+)"', setup_src)
e2e_floor = re.search(r"MIN_CLI_VERSION\s*=\s*\((\d+),\s*(\d+),\s*(\d+)\)", toolchain_src)

check(
    "C5: 4-file CLI pin lockstep (package.json == kdna_native.py == setup_dev.sh == verify_toolchain.py)",
    pinned_match is not None
    and native_cli_m is not None
    and floor is not None
    and e2e_floor is not None
    and (
        pinned_match.group(1, 2, 3)
        == native_cli_m.group(1, 2, 3)
        == floor.group(1, 2, 3)
        == e2e_floor.group(1, 2, 3)
    ),
    f"package.json={pinned_cli!r}, kdna_native={native_cli_m and native_cli_m.group(0)}, "
    f"setup_dev={floor and floor.group(0)}, verify_toolchain={e2e_floor and e2e_floor.group(0)}",
)

stage_src = STAGE_PY.read_text(encoding="utf-8")
stage_expected_m = re.search(
    r'EXPECTED\s*=\s*\("([^"]+)",\s*"([^"]+)",\s*"([^"]+)"\)', stage_src
)
pins_data = json.loads(PINS_JSON.read_text(encoding="utf-8"))
native_tuple = (
    ".".join(native_cli_m.group(1, 2, 3)) if native_cli_m else "",
    ".".join(native_core_m.group(1, 2, 3)) if native_core_m else "",
    ".".join(native_read_m.group(1, 2, 3)) if native_read_m else "",
)
pins_tuples = {
    target: (row.get("cli_version"), row.get("core_version"), row.get("read_version"))
    for target, row in (pins_data.get("targets") or {}).items()
}
check(
    "C5: native tuple (CLI/Core/Read) matches stage_kdna_native.py and kdna-native-pins.json",
    stage_expected_m is not None
    and stage_expected_m.group(1, 2, 3) == native_tuple
    and bool(pins_tuples)
    and all(t == native_tuple for t in pins_tuples.values()),
    f"native={native_tuple}, stage={stage_expected_m and stage_expected_m.group(1, 2, 3)}, pins={pins_tuples}",
)

check(
    "C5: setup_dev.sh has no retired @aikdna/kdna-studio-cli references",
    "kdna-studio" not in setup_src,
)
check(
    "C5: retired vendor/kdna-python-sdk directory is absent",
    not (ROOT / "vendor" / "kdna-python-sdk").exists(),
)

# ── report ─────────────────────────────────────────────────────────────────── #
failed = [c for c in CHECKS if not c[1]]
for name, ok, detail in CHECKS:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))
print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} neutrality checks passed")
sys.exit(1 if failed else 0)

#!/usr/bin/env python3
"""i18n coverage gate — the reason translation kept regressing was the absence
of this check. Two ratchets, both enforced in CI:

  COVERED files: zero hardcoded user-facing strings allowed. Every visible
    string must come from the locale dictionaries (react-i18next).
  BACKLOG files: hardcoded-string count may only DECREASE from the recorded
    baseline. Translate a file, then move it to COVERED in the same commit.

Detection is heuristic (JSX text literals + common user-facing string props).
False positives are whitelisted inline with the marker comment `i18n-ok`
on the same line — use sparingly, every one is reviewed.

Usage:
  python3 scripts/check_i18n.py                    # default English-literal & backlog ratchet gate
  python3 scripts/check_i18n.py --check-cjk-leaks  # also detect hardcoded CJK literals in TSX / locales/en.ts
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

GUI = Path(__file__).resolve().parents[1] / "kdna-work" / "surfaces" / "gui" / "src"

# Files fully translated in Wave 9 — held at zero by this gate.
COVERED = [
    "App.tsx",
    "components/Sidebar.tsx",
    "components/SettingsView.tsx",
    "components/Onboarding.tsx",
    "components/LocalSetup.tsx",
    "components/SessionIntro.tsx",
    "components/BoundedWorkControl.tsx",
    "components/RightRail.tsx",
    "components/Composer.tsx",
    "components/KdnaPanel.tsx",
    "components/KdnaDomainsView.tsx",
    "components/KdnaInsightsView.tsx",
    "components/KdnaWelcome.tsx",
    "components/KdnaCreateForm.tsx",
    "components/KdnaMaterialsPanel.tsx",
    "components/KdnaInterviewPanel.tsx",
    "components/KdnaSignalsPanel.tsx",
    "components/KdnaMcpPanel.tsx",
    "components/KdnaLineageView.tsx",
    "components/AccessSection.tsx",
    "components/RootRow.tsx",
    "components/InboxView.tsx",
    # 阶段 1 ②: the employee roster — i18n'd from day one, like Landing/AccountSection.
    "components/EmployeeRosterView.tsx",
    # 阶段 10 (D36): the dispatched-tasks surface — i18n'd from day one (source labels, states
    # and the three actions are all words the owner reads, so none of them is a literal).
    "components/TasksView.tsx",
    "components/IntegrationsView.tsx",
    "components/connectors/ConnectorsList.tsx",
    "components/SearchModal.tsx",
    "components/AuditView.tsx",
    # 阶段 17m: the top-right overview HUD + its fact layer — fully i18n'd from day one (every row,
    # group title and door label goes through t(); nothing in them is a user-facing literal).
    "components/HudPanel.tsx",
    "hudFacts.tsx",
    # B3 / P2: the rail's projects band + its one derivation — i18n'd from day one. Every word
    # the owner reads (常驻员工 / 项目员工 / 含归档 / 需要你 …) comes from the locale files,
    # because R24 makes the vocabulary a decision, not a literal.
    "components/ProjectsRail.tsx",
    "components/ProjectFeedbackPanel.tsx",
    "projectView.ts",
    "components/GoalsView.tsx",
    "components/PacksView.tsx",
    "components/PackDetail.tsx",
    "components/SkillsTab.tsx",
    "components/ScheduledView.tsx",
    "components/AutomationQuickstart.tsx",
    "components/ManageTabs.tsx",
    "components/UpdateBanner.tsx",
    # M1 (GUI design line): narrative landing view — fully i18n'd from day one.
    "components/Landing.tsx",
    # #4 (GUI design line): D1 login-wall skeleton + proof page — i18n'd from day one.
    "components/AccountSection.tsx",
    # R3 language parity: the bring-your-own-key provider setup was hardcoded English; every
    # visible word now comes from the `providerSetup` dictionary (see ProviderSetup.tsx).
    "providers/ProviderSetup.tsx",
]

# 光复面 backlog: count may only decrease. Move to COVERED when done.
BACKLOG: dict[str, int] = {
    "components/GalleryModal.tsx": 15,
    "components/InboxConfigure.tsx": 15,
    "components/PersonasTab.tsx": 11,
    "components/PersonaView.tsx": 9,
    "components/AddFolderForm.tsx": 8,
    "components/DirectoryRequestCard.tsx": 7,
    "components/PlanCard.tsx": 6,
    "components/ApprovalCard.tsx": 4,
    "components/InboxItemCard.tsx": 4,
    "components/connectors/SlackHowItWorks.tsx": 29,
    "components/connectors/SlackDetail.tsx": 23,
    "components/connectors/GithubDetail.tsx": 13,
    "components/connectors/HubSpotDetail.tsx": 12,
    "components/connectors/GmailDetail.tsx": 12,
    "components/connectors/AddConnectionModal.tsx": 10,
    "components/connectors/CalendarDetail.tsx": 7,
    "components/connectors/AccountsDetail.tsx": 5,
}

PROP_RE = re.compile(r'(?:placeholder|title|label|sub|alt|aria-label)="([^"{]{3,})"')
TEXT_RE = re.compile(r'>\s*([A-Z][A-Za-z][A-Za-z0-9 ,.\'’:;!&%?()/+—–-]{3,})\s*<')
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
CJK_PROP_RE = re.compile(r'(?:placeholder|title|label|sub|alt|aria-label)="([^"{]*[\u4e00-\u9fff][^"{]*)"')
CJK_TEXT_RE = re.compile(r'>\s*([^<{]*[\u4e00-\u9fff][^<{]*)\s*<')
SKIP_PREFIXES = ("http", "~/", "kdna:", "function", "const")
BRAND_OK = {"KDNA", "OK", "FAIL", "HubSpot", "GitHub", "Slack", "PowerPoint", "Mac", "Windows", "Promise"}


def violations(path: Path) -> list[str]:
    out: list[str] = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if "i18n-ok" in line or line.strip().startswith("//"):
            continue
        for m in PROP_RE.finditer(line):
            t = m.group(1)
            if t.startswith(SKIP_PREFIXES) or t in BRAND_OK:
                continue
            out.append(f"{path.name}:{i} prop {t!r}")
        for m in TEXT_RE.finditer(line):
            t = m.group(1).strip()
            if t.startswith(SKIP_PREFIXES) or t in BRAND_OK or len(t) <= 3:
                continue
            out.append(f"{path.name}:{i} text {t!r}")
    return out


def cjk_leak_violations(path: Path) -> list[str]:
    """Detect hardcoded user-facing CJK literals in TSX files or English locale files."""
    out: list[str] = []
    is_en_locale = path.name == "en.ts"
    in_block_comment = False
    for i, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        stripped = raw.strip()
        if "/*" in stripped:
            in_block_comment = True
        if in_block_comment:
            if "*/" in stripped:
                in_block_comment = False
            continue
        if "i18n-ok" in raw or stripped.startswith("//") or stripped.startswith("*"):
            continue
        code = raw.split("//", 1)[0]
        if is_en_locale:
            if CJK_RE.search(code):
                out.append(f"{path.name}:{i} en-locale-cjk {stripped[:80]!r}")
            continue
        for m in CJK_PROP_RE.finditer(code):
            out.append(f"{path.name}:{i} cjk-prop {m.group(1).strip()!r}")
        for m in CJK_TEXT_RE.finditer(code):
            out.append(f"{path.name}:{i} cjk-text {m.group(1).strip()!r}")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GUI i18n coverage & optional CJK leak gate.")
    parser.add_argument(
        "--check-cjk-leaks",
        action="store_true",
        help="Also scan non-test TSX files and locales/en.ts for hardcoded CJK UI literals.",
    )
    args = parser.parse_args(argv)
    failures: list[str] = []

    for rel in COVERED:
        f = GUI / rel
        if not f.is_file():
            failures.append(f"COVERED file missing: {rel}")
            continue
        vs = violations(f)
        if vs:
            failures.append(f"COVERED {rel} has {len(vs)} hardcoded strings (must be 0):")
            failures.extend(f"    {v}" for v in vs[:10])

    for rel, baseline in BACKLOG.items():
        f = GUI / rel
        if not f.is_file():
            continue
        n = len(violations(f))
        if n > baseline:
            failures.append(f"BACKLOG {rel}: {n} hardcoded strings > baseline {baseline} (ratchet may only decrease)")

    for f in sorted(GUI.rglob("*.tsx")):
        rel = f.relative_to(GUI).as_posix()
        if rel.endswith((".test.tsx", ".spec.tsx")) or rel in BACKLOG or rel in COVERED:
            continue
        vs = violations(f)
        if vs:
            failures.append(f"UNLISTED {rel} has {len(vs)} hardcoded strings (translate it, or add it to BACKLOG):")
            failures.extend(f"    {v}" for v in vs[:10])

    if args.check_cjk_leaks:
        en_locale = GUI / "locales" / "en.ts"
        if en_locale.is_file():
            cjk_en = cjk_leak_violations(en_locale)
            if cjk_en:
                failures.append(f"CJK_LEAK locales/en.ts has {len(cjk_en)} CJK entries:")
                failures.extend(f"    {v}" for v in cjk_en[:10])
        for f in sorted(GUI.rglob("*.tsx")):
            rel = f.relative_to(GUI).as_posix()
            if rel.endswith((".test.tsx", ".spec.tsx")):
                continue
            cjk_vs = cjk_leak_violations(f)
            if cjk_vs:
                failures.append(f"CJK_LEAK {rel} has {len(cjk_vs)} hardcoded CJK UI literal(s):")
                failures.extend(f"    {v}" for v in cjk_vs[:10])

    if failures:
        print("\n".join(failures))
        print(f"\ni18n gate FAILED ({len(failures)} finding(s))")
        return 1
    mode = " + CJK leak check" if args.check_cjk_leaks else ""
    print(f"i18n gate PASSED{mode} ({len(COVERED)} covered files clean, {len(BACKLOG)} backlog files within ratchet)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

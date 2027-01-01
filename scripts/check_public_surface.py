#!/usr/bin/env python3
"""Public-surface privacy, secret, and hygiene gate for kdna-work.

Runs across all tracked/non-ignored files in the repository, including member
entries inside `.zip`, `.tar`, `.tgz`, and `.tar.gz` archives.

Private identifiers (usernames, Team IDs, internal/retired IPs, legacy
codenames, private repository names, and internal runner names) are matched via
SHA-256 digests so none of those strings appear in plaintext inside the public
repository.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import re
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]

# Categorized SHA-256 digests of lowercase forbidden tokens.
# Includes ecosystem baseline hashes alongside repo-specific private tokens.
FORBIDDEN_HASH_CATEGORIES: dict[str, set[str]] = {
    "ecosystem_private_token": {
        "068c8b48752eba18baf46af3324f3ffb9306457c54b6624fade5792109af536b",
        "0f89e837194f291beef89dcde345233adf1443f61763f05ee5cef5ad12d44c0a",
        "32a183bfe17c2d785b66d5a328402623bc5ab674c86bd8ad29905a05c1a6319c",
        "3ce236400925c24e9e5416bdc69abe5427b3183e2abe6f848b297334cfdeaa25",
        "4c94af7ca105abc9c4e2c9c7dce3b778b4bde7e6445c9e68101a0d9eb59f97bd",
        "5a02d80676cf1acf987c1787c1201a7648f8cc606b6014a29ecda4eed68e6315",
        "5de109ce9d5d074259ce2b3757d33b0a68afaaf88ca599ed77d78a46797cfdb0",
        "5f60fde8e355d8d81ffbb60095c2bb25a52f723940c4c01a77473badd3faa8cd",
        "61e79d887fa6b41acfebaeee47c2ba816bc76c892b1f72a3c2ba3f34900a22f8",
        "7206c17a81fdc22e097e4b78d33fee460804b0c5bf4c0e461adc7114d16d85ed",
        "ad832a18658e09393a42c9966b94625c82effd30dfe8bc0a6d8c000fa8056222",
        "e2f6321a5972a38700c02f6b4344c8b9deb52b523fceb7ce25a255fb44f0917c",
    },
    "private_identity": {
        "31bcc414884a01f66754bc4c064d2d76d4b371c5c7a5c6a302917a40edebf85c",
        "a173f03a9ba5545baec82e9e1a13682c68b89c97ad99c9350a04a84ee30e22c0",
        "c88f3ca55f9369569166ddc87366e99d84dc963c548849fc0ef9032352dff675",
        "d13c0930c70c5900ff8a7f98b4d6319c9a705088166ab5c97b2cc269f9a1474c",
        "dd936bfa948178365a2c424987dac9b51e0dc2fa5168acb6cf4cdd14d0d9a075",
    },
    "team_or_signing_id": {
        "b9af3143ffd0763afb57434c9b4c4a684ef14554f0839d83c82d2ac2ea3c3359",
    },
    "internal_or_retired_ip": {
        "1fd436d0ee92df2e1e3502294155b479bc6331291760bff8f859ddc89e493480",
        "8dc8b5632d0e2e2d3dfd9667d0d11008c7e51d4446a18af58a4add5cea4aeb7c",
        "8f2336f9e5f560e4cfff6f7e07fa0332b7dfcbdecbe5828c1158d5cad4a5b880",
    },
    "legacy_codename": {
        "2514fc49d584a12fd1b3f33d361176a72357123fd51655e2f3f3534111ad9967",
        "66cf10de2197f0b408a015161953b2755d063ad3c0c5c44e7e60611090a97456",
        "854f85c9f569a167837e303e95f96eb1308c4c3fb1de9a53fbd60b452ca0164c",
    },
    "self_hosted_runner": {
        "4367679bcc5430de3600b7b2a4db7077bbcac588c219cc64dec084328cee439c",
        "8821941752be384a13b2b9285c45be592b0642f7ea94483c9635ef4ed886903c",
        "9c210957a6fa9784db996b108d82cfa24b0707d63acb01cb0d6ff356d655a8f",
        "a1c9ff54bdc143075cc11f69c54c5e3bdcbac18d8b1e7e1b0b59a00539be1e17",
    },
    "private_repo_or_product": {
        "01db11c6169cf9a24ee7c64b9417a23225864866f76d3e2c283eafaed1363d4e",
        "08097b6f8698ad118e54d963494e9e1da302c2ae1e3838b854af7c1541af6e7f",
        "0a3dbac9384137eab964d09c3aaf7322721d00e76c8b95d3c3066d60f0b5a626",
        "0a644859ee785d4531bdc7053641138cf0e06df5af92cbb542dc864c317be7f6",
        "0fda9f1027a6894b6080806e526bdcff4d40489e2c308f87fc73f65a7507f5cd",
        "1465a40510948268d12a130b418317b104e8d163438efa8af6cba3928c31531c",
        "151c9db3412d2ab2036ff3de4246e21c544d6c3c01759ed11eef540cdae6b286",
        "1a48561bc29c35d3979b92c2945e7eb7d2cae5135ea1bafade8a2ab9ff69e7ff",
        "1a70c17298ab58f6d418cc49687bb78489965597cd8c5eba00aa70a0ebc793c5",
        "1d17559d3003822d9682c779feda1f5406fd5fadbf4d34d90bf19298669e9705",
        "1e741ee5b1c821ebfaf402096be406b4908d4243ecebdb484fb4258d5216f181",
        "2032732bf7170f527dc7a26912f482c6bf6adec382168fc8c1d95bdd720e53ea",
        "2bec8cf8adfe5177287671827f83f4d3722593f60f2f679f66064496ff3c9f49",
        "3d3656c00c606ebfdd899ed880a7159395bfea1bdd446203c1caa8387b55cc8d",
        "3d9856618af4ca3bfdbc1d3be6834697c0d90f2625d3c9a55691cd923da83be5",
        "47f9c0e50384f95b24d23bc491055cc039543165bd5a99a56062f28775659bfc",
        "527af34a467e7530c600423546056782bb07a6d7384b817891aada648b5ba72c",
        "55d7b6895809b590aa4719e6a1c5cb45e8fcdbc8635f22f85526ffcb00a76cff",
        "58080f0573c911c84de4ee2696f129a907cb957d4eb594ab9050da7f236c96a2",
        "646053c82112d9b476cfaabe789e6fef9dc23c5e980404a83ff3c68046cb1093",
        "67f665abf5cf55ca4d31f9f8228af336c19268db1e98dabf107912adfb0fcacc",
        "695c004e6aaada7a0b7df8bdaeabdaa99d8b77ed3ca7d70a1a0c8367629bf577",
        "6bd1d49be2002340ab1649a42650d264374d935cd44d798128007fe9f2e82b16",
        "72686747e95930a7b8f478d768818ace309ef4cfbe6d06019d535737d604882a",
        "834727767183e62e351263361fe0ddcf3b20d4ac3d0cf9e52fc3210104d703a8",
        "9068f18203b40fea720e88fb09ec1a02b37e96cc9d9ae6a2769af7886eab56b2",
        "9d8c7a54d08f56efa854683d6c399d3930dc01099bece34ca1640430ab4db893",
        "9e7dbff288c14b549a41c508fa647ca1a14e43c35ec54827f39d837a60993eb6",
        "a1dd729cf06996c59e72bbeeb39249eeef2ee8f3c6bdc454d658ba07649f01a1",
        "a3db4e35ca6a0903c3bf21be04359f938ba78092946c7bc4a131a3deebb9b6c6",
        "ad1c6e5fb623c9d38c74397958e3e30519e14a234c616ddf209e25bca626e92d",
        "b47e8b63127cc66d668b44af1095321638f20b5f5337371b7874af890f798195",
        "c1a7e054e0a29bb9435c87cb8d8350189430e49b3be295ae1ff06c074137d1e2",
        "c7ee30bc5c218f04459919024aca4a847b0c2598ddcdfc4e967ce912bb736713",
        "c84e3543ef316fa4fa6497f067cc2477cf7626afb8f372a2657ba029337b23d2",
        "cc3a7d343b8bd81176fd1e52ed6e861fafb48323cfaee501466549cfb5877673",
        "d1f164f3043d1e8c0bbea1826918c8ff51aa5a563212019779dde0055ea427b8",
        "d59ca5f8c68b9cdb2ad30c0c20476aecb2c5bd3c53278dedc455ae8d9c3e4f24",
        "d8fb0822ca5ec9944eb49a7bd7c4c3705f2f81428d450b44404f3ad1c00b558c",
        "d971752f756e923a49f2c027f41044d29b0159a4d626d8451e6f2b0ef8f89cd1",
        "e5366f547c91d607bf330c93592563d91c0983507b888ee9e4ea197b779b9f2c",
        "e7674467e03f6a0866047d8ff94c8f895bbd8a52d1ffeda7e9f86d3f27208d39",
        "edc7b1e4a667876111271f68981480aeba500554f40e21d355c4ceba71374faa",
        "f03423938fc97d4cbefb82767d645fd4019f111dee3fa8d28b5b610899470ecf",
        "f35d04c76256388d2485734964fcda7cd4df9698eea578ed6fbe229c05949631",
        "f6e7eee7103cd716b6815d09016f7f80e90f1b7b90936414a1b60bdfade99c2c",
        "1311373242e7633a4e4d6bf2e9855904ba660082648f4e0662a2af47cf838343",
        "b87b1896c05665a653c5ca5d8018ce4644e1446c4dc9e96dcabd6c0207ebb584",
        "c7f66918c6f0e5f2ff97d49d5335abed403b0e0f8f5864707e3d10c710d87f9c",
        "f99351fe3106851da17f480e38318640e6ec39184d2697b88b83a8c55677a116",
    },
}

HASH_TO_CATEGORY: dict[str, str] = {}
for _cat, _hashes in FORBIDDEN_HASH_CATEGORIES.items():
    for _digest in _hashes:
        HASH_TO_CATEGORY.setdefault(_digest, _cat)

BANNED_REPO_PATHS = {"brand/system/validation.md"}

BANNED_EXACT_FILENAMES = {
    "agents.md",
    "worklog.md",
    "handoff.md",
    "claude.md",
    "eula-draft.md",
    "secret-mask-ledger.jsonl",
    "proofdata.ts",
    "proofpage.tsx",
}

BANNED_FILENAME_PREFIXES = (
    "owner-prompt",
    "w0-",
    "w1-",
    "w2-",
    "w2a-",
)

SKIP_WALK_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    "target",
    "dist",
    "build",
    "test-results",
    ".worktrees",
}

BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".icns", ".tiff",
    ".pdf", ".woff", ".woff2", ".ttf", ".otf", ".mp4", ".mov", ".wav",
    ".mp3", ".sqlite", ".db", ".pyc", ".so", ".dylib", ".dll", ".exe",
    ".docx", ".xlsx", ".pptx",
}

ARCHIVE_EXTENSIONS = (".zip", ".tar", ".tgz", ".tar.gz")

# Synthetic/placeholder usernames explicitly permitted in sample/test paths.
SAFE_USERS = (
    "example", "alice", "bob", "me", "someone", "test", "mock",
    "x", "you", "runner", "user", "<user>", "username",
)
_SAFE_USER_RE = "|".join(re.escape(u) for u in SAFE_USERS)

# Build patterns piecewise so this script stays clean when scanning itself.
# Case-sensitive `/Users/` avoids false-positiving on lowercase REST API routes (`/users/...`).
LOCAL_USER_PATH_RE = re.compile(
    r"(?:"
    + "/" + "Users/(?!(?:" + _SAFE_USER_RE + r")(?:[/\"'\s,`)]|$))[A-Za-z0-9_][A-Za-z0-9._-]*"
    + r"|"
    + r"[A-Za-z]:\\Users\\(?!(?:" + _SAFE_USER_RE + r")(?:[\\\"'\s,`)]|$))[A-Za-z0-9_][A-Za-z0-9._-]*"
    + r"|"
    + "/private/" + "tmp/(?:c12-|dispatch-|v27-)"
    + r"|"
    + "/home/" + "runner/work/"
    + r")"
)

PASS_PRIVATE_PATH_RE = re.compile(
    r"(?:"
    + r"\bpass\s+(?:apple|aikdna|notary)/"
    + r"|"
    + r"\bapple/" + "teams/"
    + r"|"
    + r"(?:entry:\s*|`)aikdna/" + "kdnawork/"
    + r"|"
    + r"\bpass\b[^\n]{0,30}notary/"
    + r")",
    re.IGNORECASE,
)

PASS_CMD_RE = re.compile(
    r"\b" + "pass" + r"\s+(?:show|insert|edit|git)\b",
    re.IGNORECASE,
)

# Unit tests that explicitly verify Workspace Safe / Review Tiers block credential CLI commands.
PASS_CMD_TEST_ALLOWLIST = {
    "kdna-work/tests/test_compaction_facts_and_workspace_safe.py",
    "kdna-work/tests/test_review_tiers.py",
    "kdna-work/tests/test_sleep_consolidation.py",
    "kdna-work/tests/test_w221_same_class_exec.py",
    "kdna-work/tests/test_w222_same_class_exec_segmentation.py",
}

PRIVATE_KEY_RE = re.compile(
    "-----BEGIN " + r"(?:RSA |EC |ED25519 |OPENSSH |PGP )?" + "PRIVATE KEY-----"
)

LIVE_SECRET_RE = re.compile(
    r"(?:"
    + "(?:ghp" + "_|gho" + "_|github_pat" + "_)[A-Za-z0-9_]{20,}"
    + r"|"
    + "AI" + "za[0-9A-Za-z_-]{35}"
    + r"|"
    + "AK" + "IA[0-9A-Z]{16}"
    + r")"
)

# Unit tests that explicitly test secret-masking regexes with synthetic dummy keys.
SECRET_MASK_TEST_ALLOWLIST = {
    "kdna-work/tests/test_growth_gating.py",
    "kdna-work/tests/test_sleep_consolidation.py",
}

SELF_HOSTED_WORKFLOW_RE = re.compile(r"^\s*runs-on\s*:.*self-hosted", re.IGNORECASE | re.MULTILINE)

# Public-facing documentation anti-jargon firewall (uses piecewise / escaped patterns
# so this public script never carries raw internal slogans verbatim).
PUBLIC_DOC_PATH_RE = re.compile(
    r"(?:^(?:README(?:\.[A-Za-z-]+)?|OPEN_CORE|CHANGELOG)\.md$|^(?:docs|examples)/.+\.md$)",
    re.IGNORECASE,
)

PUBLIC_DOC_JARGON_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("internal_req_id", re.compile(r"\bF-" + r"(?:0[1-9]|1[0-9])\b")),
    ("internal_redline_id", re.compile(r"\bRL-" + r"(?:0[1-9]|1[0-9])[A-Za-z]?\b|POLISHING_" + r"RL09_PUBLIC_CLAIM_FORBIDDEN")),
    ("internal_track_id", re.compile(r"\bTrack\s+" + r"[AB]\b")),
    ("internal_phase_wave", re.compile(r"\b(?:Phase\s+\d" + r"[A-Za-z]?(?:\s+R\d+)?|Wave\s+\d[A-Za-z]?)\b")),
    ("internal_route_plan", re.compile(r"\bRoute\s+" + r"1\b|\bplan-" + r"a\b", re.IGNORECASE)),
    ("internal_batch_code", re.compile(r"\b(?:U1-" + r"[1-9]|Option\s+C\+|KT-0\d+|K22|K05)\b")),
    ("internal_five_never", re.compile("\u4e94\u7edd" + "\u4e0d\u78b0")),
    ("internal_default_gated", re.compile("\u9ed8\u8ba4" + "\u95e8\u63a7")),
    ("internal_22_module", re.compile(r"22\s*(?:\u4e2a|\u9879)?\u6a21" + r"\u5757|\b22-mod" + r"ule\b", re.IGNORECASE)),
    ("internal_four_arm", re.compile("\u6e05\u6d01\u56db" + "\u81c2|\u56db\u81c2\u8bc4\u6d4b|\\bArm\\s+D\\b")),
    ("internal_heartbeat", re.compile("\u540e\u53f0\u4fdd\u6d3b|\u4e91\u7aef\u5fc3\u8df3|cloud\\s+heart" + "beat", re.IGNORECASE)),
    ("internal_boundary_surgery", re.compile("\u8fb9\u754c\u6536\u675f|\u5f52\u4f4d\u4e0a\u6e38|Boundary\\s+Conver" + "gence|never\\s+silently,\\s+and\\s+with\\s+zero\\s+contradiction", re.IGNORECASE)),
    ("internal_allowlist_public", re.compile(r"[89]-Repo\s+Allow" + r"list|[89]\s*\u4ed3\u516c\u5f00\u767d\u540d\u5355|\u516c\u5f00\u767d\u540d\u5355|public\s+allow" + r"list|repo(?:sitory)?\s+allow" + r"list", re.IGNORECASE)),
    ("banned_byok_pitch", re.compile(r"\bBYO-?" + r"LLM\b|\bBYO" + r"K\b", re.IGNORECASE)),
    ("banned_freeware", re.compile(r"\bfree" + r"ware\b", re.IGNORECASE)),
    ("defensive_without_kdna", re.compile("\u4e0d\u6302\\s*`?\\.kdna`?\\s*\u4e5f|even\\s+without\\s+a\\s+`?\\.kdna`?", re.IGNORECASE)),
    ("internal_views_card", re.compile(r"Views\s*\u770b\u6cd5\u5361\u7247|No\s+`?Views`?\s+opinion\s+car" + r"ds", re.IGNORECASE)),
    ("banned_consequences", re.compile("\u627f\u62c5" + "\u540e\u679c")),
    ("retired_three_words", re.compile(r"thinking,\s*judgment,\s*and\s*tas" + r"te|\u601d\u8003\u3001\u5224\u65ad\u4e0e\u54c1\u5473", re.IGNORECASE)),
    ("internal_release_excuse", re.compile(r"no\s+API\s+token(?:\s+provisioned)?|removed\s+jar" + r"gon|Stranger-Run" + r"nable", re.IGNORECASE)),
    ("internal_cost_fixture", re.compile(r"\$0\s*(?:R2\s*egress|\u7eaf\u9759\u6001)|\u5408\u6210\u8bc1\u636e|\u81ea\u52a8\u5316\u516c\u5f00\u9762\u8131\u654f|\u5e72\u771f\u6d3b", re.IGNORECASE)),
)


def scan_public_doc_jargon(rel_path: str, text: str) -> list[str]:
    norm = rel_path.rsplit("!/", 1)[-1].removeprefix("./")
    if not PUBLIC_DOC_PATH_RE.match(norm):
        return []
    findings: list[str] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for rule_id, pattern in PUBLIC_DOC_JARGON_RULES:
            m = pattern.search(line)
            if m:
                findings.append(
                    f"{rel_path}:{lineno}: [public_doc_jargon:{rule_id}] prohibited public-surface wording ({m.group(0)!r})"
                )
    return findings


def run_self_test() -> int:
    cases = [
        ("internal req/redline/track/phase/wave", "README.md", "F-" + "01 RL-" + "09 Track " + "B Phase " + "1A Wave " + "3", True),
        ("internal route/plan/byok/freeware/heartbeat", "README.md", "Route " + "1 plan-" + "a BYO-" + "LLM free" + "ware cloud heart" + "beat", True),
        ("internal surgery/defensive/views/three-words", "OPEN_CORE.md", "Boundary Conver" + "gence even without a .kdna No Views opinion car" + "ds thinking, judgment, and tas" + "te", True),
        ("internal zh slogans", "README.zh-CN.md", "\u4e94\u7edd\u4e0d\u78b0 \u9ed8\u8ba4\u95e8\u63a7 22 \u6a21\u5757 \u6e05\u6d01\u56db\u81c2 \u540e\u53f0\u4fdd\u6d3b \u8fb9\u754c\u6536\u675f \u5f52\u4f4d\u4e0a\u6e38 \u4e0d\u6302 .kdna \u4e5f \u627f\u62c5\u540e\u679c", True),
        ("internal allowlist & release excuse", "CHANGELOG.md", "8-" + "Repo Allow" + "list no API token provisioned", True),
        ("clean public README baseline", "README.md", "KDNA Work is an open-source desktop AI Agent workbench that runs locally on your machine and supports .kdna files.", False),
    ]
    failed = 0
    for name, path_label, sample, expect_fail in cases:
        hits = scan_public_doc_jargon(path_label, sample)
        got_fail = len(hits) > 0
        if got_fail != expect_fail:
            print(f"SELF-TEST FAIL: {name}: expected fail={expect_fail}, got fail={got_fail} ({hits})", file=sys.stderr)
            failed += 1
        else:
            print(f"SELF-TEST PASS: {name} ({'caught ' + str(len(hits)) + ' hits' if expect_fail else 'clean'})")
    return 1 if failed else 0

# Unbounded quantifier matches long runs as ONE token so `len > 160` skips them in O(1).
SUPER_TOKEN_BYTES_RE = re.compile(rb"[A-Za-z0-9_.@/-]{4,}")
SUPER_TOKEN_RE = re.compile(r"[A-Za-z0-9_.@/-]{4,}")
DATA_URI_MEDIA_BYTES_RE = re.compile(
    rb"data:(?:image|font|audio|video)/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=]{64,}"
)
PURE_NUM_RE = re.compile(r"^\d+(?:\.\d+)?$")
HAS_USERS_RE = re.compile(r"Users[/\\]|/private/" + r"tmp/|/home/" + r"runner/")
HAS_PASS_RE = re.compile(r"pass|apple/" + r"teams/|aikdna/" + r"kdnawork/", re.IGNORECASE)

_HASH_CACHE: dict[str, str | None] = {}


def lookup_forbidden_token(token: str) -> str | None:
    low = token.lower()
    if low in _HASH_CACHE:
        return _HASH_CACHE[low]
    cat = HASH_TO_CATEGORY.get(hashlib.sha256(low.encode("utf-8")).hexdigest())
    _HASH_CACHE[low] = cat
    return cat


def _expand_tokens(raw_tokens: Iterable[str]) -> set[str]:
    tokens: set[str] = set()
    for raw_tok in raw_tokens:
        if len(raw_tok) > 160:
            continue
        tok = raw_tok.strip("./")
        if len(tok) < 4:
            continue
        if tok[0].isdigit() and PURE_NUM_RE.match(tok):
            continue
        tokens.add(tok)
        if "/" in tok:
            parts = [p.strip(".") for p in tok.split("/") if p.strip(".")]
            for i, part in enumerate(parts):
                if len(part) >= 4 and not (part[0].isdigit() and PURE_NUM_RE.match(part)):
                    tokens.add(part)
                    if "." in part:
                        for sub in part.split("."):
                            if len(sub) >= 4 and not sub.isdigit():
                                tokens.add(sub)
                if i + 1 < len(parts):
                    pair = f"{part}/{parts[i + 1]}"
                    if len(pair) >= 4:
                        tokens.add(pair)
        elif "." in tok:
            for sub in tok.split("."):
                if len(sub) >= 4 and not sub.isdigit():
                    tokens.add(sub)
    return tokens


def extract_candidate_tokens(text: str) -> set[str]:
    return _expand_tokens(set(SUPER_TOKEN_RE.findall(text)))


def extract_candidate_tokens_bytes(raw: bytes) -> set[str]:
    # Filter >160-byte base64 blobs at bytes level before decoding to str.
    short = {b.decode("ascii") for b in set(SUPER_TOKEN_BYTES_RE.findall(raw)) if len(b) <= 160}
    return _expand_tokens(short)


def check_filename(rel_path: str) -> list[str]:
    findings: list[str] = []
    member_path = rel_path.rsplit("!/", 1)[-1].lower().removeprefix("./")
    if member_path in BANNED_REPO_PATHS:
        findings.append(f"{rel_path}:0: [banned_path] forbidden internal review record")
    name_low = Path(rel_path).name.lower()
    if name_low in BANNED_EXACT_FILENAMES or any(
        name_low.startswith(pref) for pref in BANNED_FILENAME_PREFIXES
    ):
        findings.append(f"{rel_path}:0: [banned_filename] forbidden internal/coordination filename")
    for tok in extract_candidate_tokens(rel_path):
        cat = lookup_forbidden_token(tok)
        if cat:
            findings.append(f"{rel_path}:0: [forbidden_path:{cat}] path contains forbidden identifier")
            break
    return findings


def scan_text(rel_path: str, text: str, raw: bytes | None = None) -> list[str]:
    is_workflow = (
        rel_path.startswith(".github/workflows/") or "!/.github/workflows/" in rel_path
    ) and rel_path.endswith((".yml", ".yaml"))
    allow_pass_cmd = rel_path in PASS_CMD_TEST_ALLOWLIST
    allow_dummy_secret = rel_path in SECRET_MASK_TEST_ALLOWLIST

    # Fast file-level pre-checks without copying giant buffers via .lower().
    has_local_path = bool(HAS_USERS_RE.search(text)) and bool(LOCAL_USER_PATH_RE.search(text))
    has_pass_marker = bool(HAS_PASS_RE.search(text))
    has_pass_priv = has_pass_marker and bool(PASS_PRIVATE_PATH_RE.search(text))
    has_pass_cmd = (not allow_pass_cmd) and has_pass_marker and bool(PASS_CMD_RE.search(text))
    has_priv_key = (not allow_dummy_secret) and ("PRIVATE" + " KEY-----" in text) and bool(PRIVATE_KEY_RE.search(text))
    has_secret = (
        (not allow_dummy_secret)
        and any(p in text for p in ("ghp" + "_", "gho" + "_", "github_pat" + "_", "AI" + "za", "AK" + "IA"))
        and bool(LIVE_SECRET_RE.search(text))
    )
    has_self_hosted = is_workflow and bool(SELF_HOSTED_WORKFLOW_RE.search(text))

    bad_tokens: dict[str, str] = {}
    cand_tokens = extract_candidate_tokens_bytes(raw) if raw is not None else extract_candidate_tokens(text)
    for tok in cand_tokens:
        cat = lookup_forbidden_token(tok)
        if cat:
            bad_tokens[tok.lower()] = cat

    doc_jargon_findings = scan_public_doc_jargon(rel_path, text)

    if not (
        has_local_path
        or has_pass_priv
        or has_pass_cmd
        or has_priv_key
        or has_secret
        or has_self_hosted
        or bad_tokens
        or doc_jargon_findings
    ):
        return []

    findings: list[str] = list(doc_jargon_findings)
    for lineno, line in enumerate(text.splitlines(), 1):
        if has_local_path:
            m = LOCAL_USER_PATH_RE.search(line)
            if m:
                findings.append(f"{rel_path}:{lineno}: [local_user_path] matched `{m.group(0)}`")

        if has_pass_priv and PASS_PRIVATE_PATH_RE.search(line):
            findings.append(f"{rel_path}:{lineno}: [pass_store_path] references private password-store path")
        elif has_pass_cmd and PASS_CMD_RE.search(line):
            findings.append(f"{rel_path}:{lineno}: [pass_store_cmd] references `pass` CLI command")

        if has_priv_key and PRIVATE_KEY_RE.search(line):
            findings.append(f"{rel_path}:{lineno}: [private_key] private key header detected")

        if has_secret and LIVE_SECRET_RE.search(line):
            findings.append(f"{rel_path}:{lineno}: [secret_token] secret-shaped token detected")

        if has_self_hosted and SELF_HOSTED_WORKFLOW_RE.search(line):
            findings.append(f"{rel_path}:{lineno}: [self_hosted_runner] workflow targets self-hosted runner")

        if bad_tokens:
            seen_cats: set[str] = set()
            for tok in extract_candidate_tokens(line):
                cat = bad_tokens.get(tok.lower())
                if cat and cat not in seen_cats:
                    seen_cats.add(cat)
                    findings.append(
                        f"{rel_path}:{lineno}: [forbidden_token:{cat}] matched hashed forbidden identifier"
                    )

    return findings


def scan_blob(rel_path: str, raw: bytes) -> list[str]:
    findings = check_filename(rel_path)
    low = rel_path.lower()

    # Recursively inspect archive contents (.zip, .tar, .tgz, .tar.gz)
    if low.endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    member_path = f"{rel_path}!/{info.filename}"
                    findings.extend(scan_blob(member_path, zf.read(info.filename)))
        except zipfile.BadZipFile:
            findings.append(f"{rel_path}:0: [corrupt_archive] unreadable zip archive")
        return findings

    if low.endswith((".tar", ".tgz", ".tar.gz")):
        try:
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tf:
                for member in tf.getmembers():
                    if not member.isfile():
                        continue
                    extracted = tf.extractfile(member)
                    if extracted is None:
                        continue
                    member_path = f"{rel_path}!/{member.name}"
                    findings.extend(scan_blob(member_path, extracted.read()))
        except tarfile.TarError:
            findings.append(f"{rel_path}:0: [corrupt_archive] unreadable tar archive")
        return findings

    if Path(low).suffix in BINARY_EXTENSIONS:
        return findings

    if b"\x00" in raw[:8192]:
        return findings

    scan_raw = DATA_URI_MEDIA_BYTES_RE.sub(b"data:media;base64,...", raw) if b";base64," in raw else raw
    text = scan_raw.decode("utf-8", errors="replace")
    findings.extend(scan_text(rel_path, text, scan_raw))
    return findings


def collect_files(root: Path) -> list[Path]:
    git_dir = root / ".git"
    if git_dir.exists():
        try:
            out = subprocess.check_output(
                ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
                cwd=root,
            )
            paths: list[Path] = []
            for entry in out.split(b"\x00"):
                if not entry:
                    continue
                p = root / entry.decode("utf-8", errors="surrogateescape")
                if p.is_file() and not p.is_symlink():
                    paths.append(p)
            return sorted(paths)
        except subprocess.CalledProcessError:
            pass

    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_WALK_DIRS)
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            if p.is_file() and not p.is_symlink():
                files.append(p)
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check public-surface privacy and leak gates.")
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root to scan")
    parser.add_argument("--max-findings", type=int, default=0, help="Truncate output after N findings (0 = all)")
    parser.add_argument("--self-test", action="store_true", help="Run negative fault-injection self-test and exit")
    args = parser.parse_args(argv)

    if args.self_test:
        return run_self_test()

    t0 = time.monotonic()
    root = args.root.resolve()
    files = collect_files(root)
    findings: list[str] = []

    for p in files:
        rel = p.relative_to(root).as_posix()
        findings.extend(scan_blob(rel, p.read_bytes()))

    elapsed = time.monotonic() - t0
    if findings:
        shown = findings[: args.max_findings] if args.max_findings > 0 else findings
        for line in shown:
            print(line)
        if args.max_findings > 0 and len(findings) > args.max_findings:
            print(f"... ({len(findings) - args.max_findings} more findings suppressed)")
        print(
            f"\nPUBLIC SURFACE GATE: FAIL ({len(findings)} findings across {len(files)} files in {elapsed:.2f}s)",
            file=sys.stderr,
        )
        return 1

    print(f"PUBLIC SURFACE GATE: PASS (0 findings across {len(files)} files in {elapsed:.2f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

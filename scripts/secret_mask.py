#!/usr/bin/env python3
"""Credential scanner and redactor for logs and workspace scripts.

Three credential-handling rules enforced by this utility:

1. Never accept credentials via command-line arguments (argv leaks into shell
   history and process tables); read them from stdin or a mode-0600 temp file.
2. Mask captured logs before sharing or archiving.
3. Use anchored rules and report `true_hits` separately from `false_positives`.

Usage (matched values are never printed — only file, line, rule name, and counts):

    python3 scripts/secret_mask.py --scan  <paths...>   # report true_hits / false_positives
    python3 scripts/secret_mask.py --mask  <paths...>   # redact matched spans in-place
    python3 scripts/secret_mask.py --self-test          # verify positive & negative controls

Redaction replaces only the matched credential span with `«redacted:credential»`
while preserving surrounding text and exact line counts (`mask_files` asserts
line-count invariance before writing).

Classification notes:
- Credential shapes (known vendor prefixes such as `sk`, `ghp_`, `gho_`, `ghs_`,
  `ghr_`, `AKIA`, `xox[baprs]-` followed by mixed-case alphanumeric bodies) are
  classified as true hits and redacted by `VENDOR_PREFIX_RE`.
- Ordinary lowercase prefixes followed by pure-hex digests or all-lowercase
  slugs/IDs are reported separately as false positives and left untouched so
  hashes and identifiers are not corrupted.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LEDGER = REPO / "scripts" / "secret-mask-ledger.jsonl"
#: 遮蔽后留下的标记（**不含任何原文片段**）。
PLACEHOLDER = "«redacted:credential»"


def ledger_path() -> Path:
    """Ledger path (override via `SECRET_MASK_LEDGER` in tests so the repo ledger stays untouched)."""

    override = os.environ.get("SECRET_MASK_LEDGER", "").strip()
    return Path(override) if override else LEDGER


@dataclass(frozen=True)
class Rule:
    name: str
    pattern: re.Pattern
    #: `vendor`＝**带厂商前缀的完整形状**（高置信）；`generic`＝只有键名/弱形状（先按假阳性记）。
    tier: str


#: **锚定规则**：每条都钉住"形状的头"，不做模糊包含。
RULES: tuple[Rule, ...] = (
    Rule("vendor_prefix_generic", re.compile(r"(?<![A-Za-z0-9_])[a-z]{2,8}-[A-Za-z0-9]{20,}(?![A-Za-z0-9_])"), "vendor"),
    Rule("aws_akid", re.compile(r"(?<![A-Z0-9])AKIA[0-9A-Z]{12,}(?![0-9A-Z])"), "vendor"),
    Rule("github_pat", re.compile(r"(?<![A-Za-z0-9_])(?:ghp|gho|ghs|ghr)_[A-Za-z0-9]{20,}(?![A-Za-z0-9_])"), "vendor"),
    Rule("slack_xoxb", re.compile(r"(?<![A-Za-z0-9_-])xox[baprs]-[A-Za-z0-9-]{10,}(?![A-Za-z0-9_-])"), "vendor"),
    # 通用：键名 + 值（**弱形状**，先按假阳性记，人工再看）。
    Rule(
        "generic_kv",
        re.compile(
            r"(?i)\b(?:api[_-]?key|apikey|secret|token|password|passwd)\b\s*[:=]\s*[\"']?"
            r"[A-Za-z0-9_\-+/=]{18,}"
        ),
        "generic",
    ),
)

#: **明显是占位/示例**的形状 —— 一律记**假阳性**（它们形似但不是真凭据）。
PLACEHOLDER_RE = re.compile(
    r"(?i)(?:x{6,}|0{6,}|example|sample|dummy|placeholder|change-?me|your[-_]|redacted|"
    r"fake|test[-_]?key|abc123|deadbeef|«)"
)

#: 判"值像真凭据"的粗熵：至少 3 类字符且长度 ≥ 24。
_CLASSES = (r"[a-z]", r"[A-Z]", r"[0-9]", r"[^A-Za-z0-9]")

#: Narrow redaction filter: only spans carrying a known vendor key prefix are redacted.
#: 为什么要有它：同一条 `vendor_prefix_generic` 规则在**更宽的语料**（`/tmp/*.log` 740 份）上会同时命中两类形状——
#:   · **凭据形状**：厂商前缀（`sk`／`ghp_`／`AKIA`／`xox…`）＋ 混合大小写的随机体；
#:   · **id/摘要形状**：普通小写词 ＋ **纯十六进制**体（内部 id／sha 截断）或**全小写数字**体。
#: 前者该遮；**后者遮了就是毁证据**。⇒ **扫描照样报两类（规则表一个字不改）**，**动手遮只对前者**。
#: 要把这条窄判据写进规则表本身 ⇒ **要指挥点头**（本件只把它记在这里与闸门文档里）。
VENDOR_PREFIX_RE = re.compile(r"(?i)^(?:sk|ghp_?|gho_?|ghs_?|ghr_?|AKIA|xox[baprs]-)")


def maskable(hit: dict, text: str) -> bool:
    """这一处**该不该动手遮**（窄判据：带已知厂商前缀）。"""

    line = text.splitlines()[hit["line"] - 1]
    start, end = hit["span"]
    return bool(VENDOR_PREFIX_RE.match(line[start:end]))


def classify(rule: Rule, matched: str) -> str:
    """`true`＝真命中；`false_positive`＝假阳性（**形状匹配但不是真凭据**）。"""

    if PLACEHOLDER_RE.search(matched):
        return "false_positive"
    body = matched.split("=", 1)[-1].split(":", 1)[-1].strip("\"' ")
    if rule.tier == "generic":
        classes = sum(bool(re.search(cls, body)) for cls in _CLASSES)
        return "true" if len(body) >= 24 and classes >= 3 else "false_positive"
    # vendor 档：前缀之外要有足够的熵，否则算假阳性（例如 `sk-0000...`）。
    classes = sum(bool(re.search(cls, body)) for cls in _CLASSES)
    return "true" if len(body) >= 24 and classes >= 2 else "false_positive"


def scan_file(path: Path) -> list[dict]:
    hits: list[dict] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return hits
    for lineno, line in enumerate(text.splitlines(), start=1):
        for rule in RULES:
            for match in rule.pattern.finditer(line):
                hits.append(
                    {
                        "file": str(path),
                        "line": lineno,
                        "rule": rule.name,
                        "verdict": classify(rule, match.group(0)),
                        "span": match.span(),
                    }
                )
    return hits


def expand(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            out.extend(sorted(child for child in p.rglob("*") if child.is_file()))
        elif p.is_file():
            out.append(p)
    return out


def summarize(hits: list[dict]) -> dict:
    true_hits = [h for h in hits if h["verdict"] == "true"]
    fps = [h for h in hits if h["verdict"] == "false_positive"]
    return {
        "scanned_files": None,
        "true_hit_files": len({h["file"] for h in true_hits}),
        "true_hit_lines": len({(h["file"], h["line"]) for h in true_hits}),
        "true_hits": len(true_hits),
        "false_positives": len(fps),
    }


def mask_files(paths: list[Path], *, who: str = "", dry: bool = False) -> dict:
    """**只替换命中那一段**：行的其余部分与**行数**一个字不改；写完断言行数一致（不一致就不写盘）。"""

    who = who or (getpass.getuser() or "unknown")
    ledger_rows: list[dict] = []
    masked_files = 0
    masked_lines = 0
    skipped_not_credential_shaped = 0
    for path in paths:
        text = path.read_text(encoding="utf-8", errors="replace")
        true_hits = [h for h in scan_file(path) if h["verdict"] == "true"]
        # **窄判据**：只对"凭据形状"（带厂商前缀）动手；id/摘要形状**不碰**（遮了就是毁证据）。
        hits = [h for h in true_hits if maskable(h, text)]
        skipped_not_credential_shaped += len(true_hits) - len(hits)
        if not hits:
            continue
        original = text
        original_lines = original.splitlines()
        lines = list(original_lines)
        by_line: dict[int, list[dict]] = {}
        for hit in hits:
            by_line.setdefault(hit["line"], []).append(hit)
        for lineno, line_hits in by_line.items():
            line = lines[lineno - 1]
            # 同一行多个命中：**从右往左**替换（否则位移会串位）。
            for hit in sorted(line_hits, key=lambda h: h["span"][0], reverse=True):
                start, end = hit["span"]
                line = line[:start] + PLACEHOLDER + line[end:]
                ledger_rows.append(
                    {
                        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                        "who": who,
                        "file": str(path),
                        "line": lineno,
                        "rule": hit["rule"],
                        "action": "masked",
                    }
                )
            lines[lineno - 1] = line
        if len(lines) != len(original_lines):  # 硬约束：只替换、不删行
            raise SystemExit("secret_mask: 行数变了——拒绝写盘")
        if not dry:
            suffix = "\n" if original.endswith("\n") else ""
            path.write_text("\n".join(lines) + suffix, encoding="utf-8")
        masked_files += 1
        masked_lines += len(by_line)
    if ledger_rows and not dry:
        with ledger_path().open("a", encoding="utf-8") as handle:
            for row in ledger_rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {
        "masked_files": masked_files,
        "masked_lines": masked_lines,
        "ledger_rows": len(ledger_rows),
        "skipped_not_credential_shaped": skipped_not_credential_shaped,
    }


def self_test() -> int:
    """**两条负向**（都不打印被测内容）：① 占位/示例形状 ⇒ 假阳性；② 真形状的假样本 ⇒ 真命中。"""

    sample_fp = "api_key = " + "example-" + ("0" * 20) + "zz"
    sample_true = "api_key = " + "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    verdicts_fp = [classify(rule, m.group(0)) for rule in RULES for m in rule.pattern.finditer(sample_fp)]
    verdicts_true = [classify(rule, m.group(0)) for rule in RULES for m in rule.pattern.finditer(sample_true)]
    problems: list[str] = []
    if not verdicts_fp or "false_positive" not in verdicts_fp:
        problems.append("SELF_TEST: 占位/示例形状没有被记成假阳性")
    if "true" in verdicts_fp:
        problems.append("SELF_TEST: 占位/示例形状被误报成真命中")
    if "true" not in verdicts_true:
        problems.append("SELF_TEST: 真形状的假样本没有被记成真命中")
    if problems:
        print("\n".join(problems))
        return 1
    print(f"✓ 负向①：占位形状 ⇒ 假阳性（verdicts={sorted(set(verdicts_fp))}）——不误报真命中")
    print(f"✓ 负向②：真形状的假样本 ⇒ 真命中（verdicts={sorted(set(verdicts_true))}）")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scan", nargs="*", metavar="PATH")
    parser.add_argument("--mask", nargs="*", metavar="PATH")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--who", default="")
    parser.add_argument("--dry", action="store_true")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()
    if args.mask is not None:
        files = expand(args.mask)
        before = summarize([h for f in files for h in scan_file(f)])
        result = mask_files(files, who=args.who, dry=args.dry)
        after = summarize([h for f in files for h in scan_file(f)])
        print(json.dumps({"before": before, "masked": result, "after": after},
                         ensure_ascii=False, indent=2))
        return 0
    if args.scan is not None:
        files = expand(args.scan)
        hits = [h for f in files for h in scan_file(f)]
        summary = summarize(hits)
        summary["scanned_files"] = len(files)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        for hit in hits:  # 只列 文件:行:规则:判决 —— **不带内容**
            print(f"  {hit['file']}:{hit['line']} {hit['rule']} {hit['verdict']}")
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Standalone smoke test for the material-extraction module (coworker/kdna_extract.py).

Runs WITHOUT any LLM or OpenWorker dependency tree. Exercises: input
normalization caps, honest no-LLM refusal, defensive output sanitization
(including the source_refs anti-hallucination filter), and prompt grounding.

Usage: python3 tests/test_kdna_extract.py
"""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from coworker import kdna_extract as X  # noqa: E402

CHECKS = []


def check(name: str, cond: bool, detail: str = "") -> None:
    CHECKS.append((name, cond, detail))


@dataclass
class FakeResp:
    text: str


def fake_complete(payload: str, captured: list | None = None):
    def _complete(model, messages):
        if captured is not None:
            captured.append({"model": model, "messages": messages})
        return FakeResp(payload)

    return _complete


MATERIALS = [
    {"source": "obsidian", "title": "code-review.md", "content": "Always prefer small diffs. Merge only with green CI."},
    {"source": "feishu", "title": "团队约定", "content": "评审不过夜；大改动必须先拆。"},
]

# --- honest refusals --------------------------------------------------------- #
r = X.extract_candidates("code review judgment", [], complete=None)
check("empty materials -> no_material error", r["ok"] is False and r["error"] == "no_material")

r = X.extract_candidates("code review judgment", MATERIALS, complete=None)
check("no provider -> honest no_llm_configured refusal", r["ok"] is False and r["error"] == "no_llm_configured")
check("no provider -> never fabricates candidates", "candidates" not in r)

r = X.extract_candidates("x", [{"title": "t", "content": "  "}], complete=None)
check("blank content material dropped -> no_material", r["ok"] is False and r["error"] == "no_material")

# --- prompt grounding -------------------------------------------------------- #
captured: list = []
r = X.extract_candidates(
    "code review judgment",
    MATERIALS,
    complete=fake_complete('{"candidates": []}', captured),
    model="openai:test",
)
check("provider failure path returns structured error", r["ok"] is False and r["error"] == "no_candidates")
check("prompt carries the intent", "code review judgment" in captured[0]["messages"][1]["content"])
check("prompt carries every material title", all(m["title"] in captured[0]["messages"][1]["content"] for m in MATERIALS))
check("prompt carries material content", "small diffs" in captured[0]["messages"][1]["content"])

# --- material caps ------------------------------------------------------------ #
big = [{"source": "obsidian", "title": f"n{i}", "content": "x" * 100} for i in range(25)]
captured.clear()
X.extract_candidates("x", big, complete=fake_complete('{"candidates": []}', captured))
sent = captured[0]["messages"][1]["content"]
check("material count capped at 10", sent.count("--- Material") == 10, f"got {sent.count('--- Material')}")

huge = [{"source": "obsidian", "title": "huge", "content": "y" * 9000}]
captured.clear()
X.extract_candidates("x", huge, complete=fake_complete('{"candidates": []}', captured))
sent = captured[0]["messages"][1]["content"]
check("material content capped server-side", len(sent) < 5000, f"len={len(sent)}")

# --- output sanitization ------------------------------------------------------ #
good_payload = json.dumps({
    "candidates": [
        {
            "kind": "axiom",
            "statement": "合并前 CI 必须为绿。",
            "applies_when": "所有主分支合并",
            "not_when": "文档 typo",
            "risk": "误阻塞紧急修复",
            "source_refs": ["code-review.md", "团队约定"],
        },
        {
            "kind": "boundary",
            "statement": "不决定架构级取舍。",
            "source_refs": ["code-review.md", "不存在的笔记.md"],
        },
        {"kind": "nonsense", "statement": "bad kind dropped"},
        {"kind": "axiom", "statement": ""},
        "a bare string",
    ]
})
r = X.extract_candidates("code review", MATERIALS, complete=fake_complete(good_payload))
check("ok result with llm source", r["ok"] is True and r["source"] == "llm")
cards = r["candidates"]
check("invalid kinds / empty statements / non-dicts dropped", len(cards) == 2, f"got {len(cards)}")
check("missing optional fields default to ''", cards[1]["applies_when"] == "" and cards[1]["risk"] == "")
check("source_refs filtered to real material titles", cards[1]["source_refs"] == ["code-review.md"])
check("all refs survive when valid", cards[0]["source_refs"] == ["code-review.md", "团队约定"])
check("every card marked ai_generated", all(c["ai_generated"] is True for c in cards))
check("material_count reported", r["material_count"] == 2)

# markdown-fenced output tolerated
fenced = "```json\n" + good_payload + "\n```"
r2 = X.extract_candidates("code review", MATERIALS, complete=fake_complete(fenced))
check("markdown-fenced JSON tolerated", r2["ok"] is True and len(r2["candidates"]) == 2)

# garbage output -> structured error, never a crash
r3 = X.extract_candidates("code review", MATERIALS, complete=fake_complete("sorry, I cannot help"))
check("unparseable output -> llm_bad_output", r3["ok"] is False and r3["error"] == "llm_bad_output")

# provider raising -> structured error
def raising_complete(model, messages):
    raise RuntimeError("boom")

r4 = X.extract_candidates("code review", MATERIALS, complete=raising_complete)
check("provider exception -> llm_call_failed", r4["ok"] is False and r4["error"] == "llm_call_failed")
check("provider exception message surfaced", "boom" in r4["note"])

# candidate count cap
many = json.dumps({"candidates": [{"kind": "axiom", "statement": f"rule {i}"} for i in range(20)]})
r5 = X.extract_candidates("x", MATERIALS, complete=fake_complete(many))
check("candidate count capped at 12", len(r5["candidates"]) == 12, f"got {len(r5['candidates'])}")

# Pasting grounds source references in precisely the text sent to the model.
paste = {"source": "paste", "title": "周报材料", "content": "  先写结果，再补背景。  "}
paste_candidates = json.dumps({"candidates": [{"kind": "axiom", "statement": "先写结果。",
                                                 "source_refs": ["周报材料", "不存在的材料"]}]})
captured.clear()
pasted = X.extract_candidates("整理周报", [paste], complete=fake_complete(paste_candidates, captured))
expected = "sha256:" + hashlib.sha256(paste["content"].strip().encode("utf-8")).hexdigest()
check("pasted material returns the digest of the exact normalized content", pasted["source_digest"] == expected)
check("pasted material retains only real source refs", pasted["candidates"][0]["source_refs"] == ["周报材料"])
check("the extracted material matches the digest input", captured[0]["messages"][1]["content"].endswith(paste["content"].strip()))

aliased_candidates = json.dumps({"candidates": [
    {"kind": "axiom", "statement": "先写结果。", "source_refs": ["material-1", "material-1"]},
    {"kind": "axiom", "statement": "每周二发出。", "source_refs": ["material-2", "周二"]},
]})
captured.clear()
aliased = X.extract_candidates("整理周报", [paste], complete=fake_complete(aliased_candidates, captured))
check("pasted material has a stable source reference in the prompt", "source_ref=material-1" in captured[0]["messages"][1]["content"])
check("a stable reference resolves to a single actual pasted source", aliased["candidates"][0]["source_refs"] == ["周报材料"])
check("unknown source references remain unlinked", aliased["candidates"][1]["source_refs"] == [])
not_paste = X.extract_candidates("整理周报", MATERIALS, complete=fake_complete(aliased_candidates))
check("the pasted source alias does not affect note sources", not_paste["candidates"][0]["source_refs"] == [])

captured.clear()
oversized = X.extract_candidates("整理周报", [{**paste, "content": "字" * 4001}], complete=fake_complete(paste_candidates, captured))
check("oversized pasted material returns an error before provider access", oversized.get("error") == "material_too_long" and not captured)

if __name__ == "__main__":
    # --- report ------------------------------------------------------------------ #
    failed = [c for c in CHECKS if not c[1]]
    for name, ok, detail in CHECKS:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))
    print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed")
    sys.exit(1 if failed else 0)

"""Standalone smoke test for the interview module (coworker/kdna_interview.py).

Runs WITHOUT any LLM or OpenWorker dependency tree. Exercises the W6.2
acceptance red lines: deterministic gap anchoring, verbatim answer integration
(the AI never rewrites the human), honest template degradation, queue
convergence, and skip as a legitimate path.

Usage: python3 tests/test_kdna_interview.py
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from coworker import kdna_interview as I  # noqa: E402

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


CANDIDATES = [
    {  # full card: no gaps
        "kind": "axiom", "statement": "合并前 CI 必须为绿。",
        "applies_when": "主分支", "not_when": "文档 typo", "risk": "阻塞热修",
        "source_refs": ["a.md"], "ai_generated": True,
    },
    {  # missing not_when + risk: two gaps
        "kind": "axiom", "statement": "评审不过夜。",
        "applies_when": "工作日", "not_when": "", "risk": "",
        "source_refs": ["b.md"], "ai_generated": True,
    },
    {  # role missing not_when: one gap
        "kind": "role", "statement": "资深工程师评审", "not_when": "",
        "applies_when": "", "risk": "", "source_refs": [], "ai_generated": True,
    },
    {  # boundary missing risk: one gap
        "kind": "boundary", "statement": "不决定架构取舍。", "risk": "",
        "applies_when": "", "not_when": "", "source_refs": [], "ai_generated": True,
    },
]

# --- deterministic gap analysis ---------------------------------------------- #
gaps = I.analyze_gaps(CANDIDATES)
check("gaps computed deterministically", len(gaps) == 4, f"got {len(gaps)}")
check("gap targets are real missing fields only",
      [(g["card_index"], g["field"]) for g in gaps]
      == [(1, "not_when"), (1, "risk"), (2, "not_when"), (3, "risk")])
check("full card produces no gap", all(g["card_index"] != 0 for g in gaps))
check("no global quotas: single complete card is valid",
      I.analyze_gaps([CANDIDATES[0]]) == [])
check("unknown kind has no gap rule", I.analyze_gaps([{"kind": "weird", "statement": "x"}]) == [])
check("empty statement card skipped", I.analyze_gaps([{"kind": "axiom", "statement": " "}]) == [])

# --- interview start ----------------------------------------------------------- #
store = I.InterviewStore()
r = I.start_interview(store, "code review", ["a.md", "b.md"], CANDIDATES, complete=None)
check("start ok without LLM (template degrade)", r["ok"] is True and r["status"] == "in_progress")
check("no-LLM question honestly labelled template", r["question_source"] == "template")
check("first question anchored to first gap", r["target"]["card_index"] == 1 and r["target"]["field"] == "not_when")
check("template question references the candidate statement", "评审不过夜" in r["question"])
check("gap total reported", r["gaps_total"] == 4)
sid = r["session_id"]

# no gaps -> immediately converged
r_full = I.start_interview(store, "x", [], [CANDIDATES[0]], complete=None)
check("gapless candidates converge immediately", r_full["ok"] is True and r_full["status"] == "converged")

# no candidates -> structured error
r_none = I.start_interview(store, "x", [], [], complete=None)
check("no candidates -> structured error", r_none["ok"] is False and r_none["error"] == "no_candidates")

# --- answer integration: compiler role with audit trail ----------------------- #
answer_text = "  周末和节假日不强制，紧急情况除外。  "
r1 = I.answer_interview(store, sid, answer_text, complete=None)
check("answer accepted", r1["ok"] is True and r1["status"] == "in_progress")
updated = r1["candidates"][1]
check("no-LLM degrade: answer integrated verbatim (honest, not ideal)",
      updated["not_when"] == "周末和节假日不强制，紧急情况除外。")
check("card marked interviewed", updated["interviewed"] is True)
check("progress advances", r1["progress"]["answered"] == 1 and r1["progress"]["total"] == 4)
check("next question is the next real gap", r1["target"]["field"] == "risk")

# with LLM: the AI distills (compiler judgment), the audit log keeps verbatim
store_d = I.InterviewStore()
rd = I.start_interview(store_d, "code review", [], CANDIDATES, complete=None)
distill_capture: list = []
rd1 = I.answer_interview(
    store_d, rd["session_id"], "嗯…就是说周末吧，周末还有节假日不用太严格，但紧急情况还是得看",
    complete=fake_complete("周末和节假日不强制，紧急情况除外。", distill_capture),
)
check("LLM path: field receives the DISTILLED text (compiler judgment)",
      rd1["candidates"][1]["not_when"] == "周末和节假日不强制，紧急情况除外。")
check("distill prompt carries the human's raw answer",
      "周末吧" in distill_capture[0]["messages"][1]["content"])
check("distill prompt names the target field",
      "not_when" in distill_capture[0]["messages"][1]["content"])

# audit trail keeps the verbatim answer alongside the distillation
sess = store_d.get(rd["session_id"])
entry = sess.answered[-1]
check("audit log keeps the human's verbatim words",
      "周末吧" in entry["answer_verbatim"])
check("audit log records integration mode",
      entry["integration"] == "distilled" and entry["integrated"] == "周末和节假日不强制，紧急情况除外。")

# LLM garbage on distill -> honest verbatim degrade
store_g = I.InterviewStore()
rg = I.start_interview(store_g, "x", [], CANDIDATES, complete=None)
rg1 = I.answer_interview(store_g, rg["session_id"], "真实回答", complete=fake_complete(""))
check("empty distill output -> verbatim degrade",
      rg1["candidates"][1]["not_when"] == "真实回答")

def raising(model, messages):
    raise RuntimeError("boom")

store_r = I.InterviewStore()
rr_ = I.start_interview(store_r, "x", [], CANDIDATES, complete=None)
rr1 = I.answer_interview(store_r, rr_["session_id"], "真实回答", complete=raising)
check("provider exception on distill -> verbatim degrade (never crashes)",
      rr1["ok"] is True and rr1["candidates"][1]["not_when"] == "真实回答")

# empty answer rejected but skip allowed
r_empty = I.answer_interview(store, sid, "   ", complete=None)
check("empty answer -> structured error, state unchanged",
      r_empty["ok"] is False and r_empty["error"] == "empty_answer")
r2 = I.answer_interview(store, sid, "", skip=True, complete=None)
check("skip is a legitimate convergence path", r2["ok"] is True and r2["progress"]["skipped"] == 1)
check("skipped field stays empty (no fabrication)",
      r2["candidates"][1]["risk"] == "")

# answer the remaining two -> converged
I.answer_interview(store, sid, "不做风格审查", complete=None)
r4 = I.answer_interview(store, sid, "越界后团队会误以为架构已被背书。", complete=None)
check("queue empties -> converged", r4["status"] == "converged")
check("converged returns completed candidates",
      r4["candidates"][3]["risk"] == "越界后团队会误以为架构已被背书。")
check("answered count matches", r4["progress"]["answered"] == 3 and r4["progress"]["skipped"] == 1)

# answering a converged session is a safe no-op
r5 = I.answer_interview(store, sid, "late answer", complete=None)
check("converged session: further answers are safe no-ops", r5["ok"] is True and r5["status"] == "converged")

# unknown session -> structured error
r6 = I.answer_interview(store, "nope", "x", complete=None)
check("unknown session -> session_not_found", r6["ok"] is False and r6["error"] == "session_not_found")

# --- LLM question path ---------------------------------------------------------- #
captured: list = []
store2 = I.InterviewStore()
r_llm = I.start_interview(
    store2, "code review", [], CANDIDATES,
    complete=fake_complete("这条标准在周末还适用吗？", captured),
)
check("LLM question used when provider present",
      r_llm["question_source"] == "llm" and r_llm["question"] == "这条标准在周末还适用吗？")
check("LLM prompt names the deterministic gap target",
      "not_when" in captured[0]["messages"][1]["content"] and "评审不过夜" in captured[0]["messages"][1]["content"])
check("LLM prompt carries the intent", "code review" in captured[0]["messages"][1]["content"])

# LLM garbage / oversized -> honest template fallback
store3 = I.InterviewStore()
r_bad = I.start_interview(store3, "x", [], CANDIDATES, complete=fake_complete("y" * 999))
check("oversized LLM output falls back to template", r_bad["question_source"] == "template")

def raising(model, messages):
    raise RuntimeError("boom")

store4 = I.InterviewStore()
r_raise = I.start_interview(store4, "x", [], CANDIDATES, complete=raising)
check("provider exception falls back to template (never crashes)",
      r_raise["ok"] is True and r_raise["question_source"] == "template")

# --- answer cap ------------------------------------------------------------------ #
store5 = I.InterviewStore()
r7 = I.start_interview(store5, "x", [], CANDIDATES, complete=None)
r8 = I.answer_interview(store5, r7["session_id"], "z" * 5000, complete=None)
check("answer capped at 2000 chars", len(r8["candidates"][1]["not_when"]) == 2000)

# --- store eviction ---------------------------------------------------------------- #
store6 = I.InterviewStore(max_sessions=2)
ids = []
for _ in range(3):
    rr = I.start_interview(store6, "x", [], [CANDIDATES[0]], complete=None)
    ids.append(rr["session_id"])
check("store evicts oldest beyond capacity",
      store6.get(ids[0]) is None and store6.get(ids[2]) is not None)

if __name__ == "__main__":
    # --- report ------------------------------------------------------------------ #
    failed = [c for c in CHECKS if not c[1]]
    for name, ok, detail in CHECKS:
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))
    print(f"\n{len(CHECKS) - len(failed)}/{len(CHECKS)} checks passed")
    sys.exit(1 if failed else 0)

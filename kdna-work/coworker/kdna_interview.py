"""KDNA interview mode: elicit the human's judgment to fill candidate gaps.

Wave 6.2 (Studio port — Interview Room). After Wave 7.4 extracts candidate
judgment cards from material, some cards have real gaps: an axiom without a
"when not to apply", a role without a "does not act as". This module runs a
structured interview that closes those gaps with the HUMAN's own words.

Architecture decisions (acceptance red lines for W6.2):

  1. Anchored to real gaps, never invented concerns. Gap analysis is
     DETERMINISTIC (no LLM): missing fields are computed mechanically from the
     candidate cards. The LLM then exercises its challenger/compiler judgment
     to phrase and pursue each gap — the deterministic spine guarantees
     coverage, it does not limit the AI's intelligence.
  2. Capability vs authority. The AI fully exercises judgment: it distills the
     human's answers into well-formed field entries (the compiler role), it
     challenges, it structures. What it never does is usurp AUTHORITY: the
     distilled content re-enters the per-card human review list, and the raw
     answer is kept as an audit trail. The human's *position* is sacred — the
     AI must not substitute its own stance — but the AI absolutely helps the
     human SAY it well. (Constitution alignment: agent-authored and autonomous
     paths are legitimate; human confirmation is an authority gate, not a
     capability cap.)
  3. Honest degradation. Without an LLM, distillation is impossible, so the
     answer is integrated VERBATIM and honestly labelled source="verbatim"
     (a degrade, not the ideal); questions fall back to anchored templates.
  4. Feeds W6.3 per-card confirm: completed candidates flow back into the
     review list; every card still requires explicit human application.
  5. Converging session state: a gap queue is built once, popped per answer,
     never re-asks; "skip" is a legitimate convergence path; empty queue means
     converged.

Grading: interviewing is read-only eliciting — sessions live in memory, nothing
touches disk, so it is approval-free like the other read-only KDNA surfaces.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Callable, Optional

# Completion callable: (model, messages) -> object with a `.text` attribute.
CompleteFn = Callable[[str, list[dict[str, Any]]], Any]

_MAX_ANSWER_CHARS = 2000
_MAX_QUESTION_CHARS = 600

# Which missing fields constitute a real gap, per candidate kind. Deliberately
# per-card only: port-spec discipline says one complete card with no relations
# can be valid, so there are NO global quotas (no "must have N axioms").
_GAP_FIELDS: dict[str, tuple[str, ...]] = {
    "axiom": ("applies_when", "not_when", "risk"),
    "boundary": ("risk",),
    "value": ("risk",),
    "role": ("not_when",),
}

_FIELD_LABEL_ZH = {
    "applies_when": "何时用",
    "not_when": "何时不用",
    "risk": "会出什么错",
}

_TEMPLATE_QUESTION_ZH = {
    "applies_when": "「{statement}」——这条判断在什么情况下应该适用？",
    "not_when": "「{statement}」——有没有它绝对不适用的情形？哪怕只说一个反例。",
    "risk": "「{statement}」——如果这条被误用，最可能出什么问题？",
}

_SYSTEM = """You are a KDNA judgment interviewer. The user is capturing their own
decision-making standard as a judgment asset. A specific candidate judgment has
a specific missing piece, and your ONLY job is to phrase one natural question
that asks the human to supply it.

Rules:
  - Ask about the given candidate and the given missing field only. Do not
    introduce new concerns, new judgments, or your own opinions.
  - Write in the same language the user has been using.
  - One question, at most two sentences, ordinary language a non-expert
    understands.
  - Reference the candidate's statement so the human knows what you are
    asking about.

Return ONLY the question text (no JSON, no quotes, no preamble)."""

_DISTILL_SYSTEM = """You are a KDNA judgment compiler. The human just answered an
interview question about their own judgment. Your job is to distill their
answer into a concise, well-formed entry for ONE specific field of their
judgment card.

Rules:
  - Preserve the human's POSITION exactly: every stance, condition, exception,
    and caveat they expressed must survive. Never substitute your own judgment
    for theirs, never soften or reverse what they said.
  - But DO exercise craft: compress rambling into crisp ordinary language,
    structure conditions clearly, drop filler. You are the compiler — helping
    the human say it well is your job.
  - Write in the human's language.
  - If the answer is already crisp, keep it nearly as-is.

Return ONLY the distilled field text (no JSON, no quotes, no preamble)."""


def _integrate_answer(
    gap: dict[str, Any],
    answer: str,
    intent: str,
    complete: Optional[CompleteFn],
    model: str,
) -> dict[str, Any]:
    """Distill the human's answer into the targeted field (compiler role).

    The AI exercises full judgment in FORMULATION — compressing, structuring,
    clarifying — while the human's POSITION is preserved exactly. The raw
    answer stays in the session audit log; the distilled text re-enters
    per-card human review (W6.3). Without an LLM, honest degrade: integrate
    verbatim and label it.
    """
    if complete is None:
        return {"text": answer, "source": "verbatim"}
    field_label = _FIELD_LABEL_ZH.get(gap["field"], gap["field"])
    user_msg = (
        f"Judgment intent: {intent.strip() or '(unspecified)'}\n"
        f"Candidate ({gap['kind']}): {gap['statement']}\n"
        f"Field to fill: {gap['field']} ({field_label})\n"
        f"The human's answer:\n{answer}\n\n"
        "Distill the answer into the field text."
    )
    try:
        resp = complete(model, [
            {"role": "system", "content": _DISTILL_SYSTEM},
            {"role": "user", "content": user_msg},
        ])
    except Exception:
        return {"text": answer, "source": "verbatim"}
    distilled = re.sub(r"\s+", " ", (getattr(resp, "text", "") or "").strip()).strip('"').strip()
    if not distilled or len(distilled) > _MAX_ANSWER_CHARS:
        return {"text": answer, "source": "verbatim"}
    return {"text": distilled, "source": "distilled"}


def analyze_gaps(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deterministically compute real gaps from candidate cards.

    Returns [{card_index, kind, field, statement}] in card order. No LLM, no
    invention: a gap is exactly a required-by-kind field that is empty.
    """
    gaps: list[dict[str, Any]] = []
    for idx, card in enumerate(candidates):
        if not isinstance(card, dict):
            continue
        kind = str(card.get("kind", ""))
        statement = str(card.get("statement", "")).strip()
        if not statement:
            continue
        for field in _GAP_FIELDS.get(kind, ()):
            if not str(card.get(field, "")).strip():
                gaps.append(
                    {"card_index": idx, "kind": kind, "field": field, "statement": statement}
                )
    return gaps


def _template_question(gap: dict[str, Any]) -> str:
    template = _TEMPLATE_QUESTION_ZH.get(gap["field"], "「{statement}」——请补充。")
    return template.format(statement=gap["statement"][:120])


def _phrase_question(
    gap: dict[str, Any],
    intent: str,
    complete: Optional[CompleteFn],
    model: str,
) -> dict[str, Any]:
    """Phrase one anchored question. LLM only wordsmiths a deterministic gap;
    without one, an anchored template is used and honestly labelled."""
    if complete is None:
        return {"question": _template_question(gap), "source": "template"}
    field_label = _FIELD_LABEL_ZH.get(gap["field"], gap["field"])
    user_msg = (
        f"Judgment intent: {intent.strip() or '(unspecified)'}\n"
        f"Candidate ({gap['kind']}): {gap['statement']}\n"
        f"Missing piece: {gap['field']} ({field_label})\n"
        "Ask the human to supply the missing piece."
    )
    try:
        resp = complete(model, [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": user_msg},
        ])
    except Exception:
        return {"question": _template_question(gap), "source": "template"}
    question = re.sub(r"\s+", " ", (getattr(resp, "text", "") or "").strip())
    question = question.strip('"').strip()
    if not question or len(question) > _MAX_QUESTION_CHARS:
        return {"question": _template_question(gap), "source": "template"}
    return {"question": question, "source": "llm"}


class InterviewSession:
    """One converging interview over a fixed candidate list."""

    def __init__(self, intent: str, material_titles: list[str], candidates: list[dict[str, Any]]):
        self.id = uuid.uuid4().hex[:12]
        self.intent = intent
        self.material_titles = material_titles
        self.candidates = [dict(c) for c in candidates]  # evolving copies
        self.queue = analyze_gaps(self.candidates)
        self.total_gaps = len(self.queue)
        self.answered: list[dict[str, Any]] = []
        self.skipped: list[dict[str, Any]] = []
        self.current: Optional[dict[str, Any]] = None  # gap + phrased question

    @property
    def converged(self) -> bool:
        return not self.queue and self.current is None

    def progress(self) -> dict[str, int]:
        done = len(self.answered) + len(self.skipped)
        return {"answered": len(self.answered), "skipped": len(self.skipped),
                "done": done, "total": self.total_gaps}


class InterviewStore:
    """In-memory session registry. Read-only eliciting: nothing touches disk."""

    def __init__(self, max_sessions: int = 100):
        self._sessions: dict[str, InterviewSession] = {}
        self._max = max_sessions

    def add(self, session: InterviewSession) -> None:
        if len(self._sessions) >= self._max:
            # Evict the oldest converged session first, else the oldest overall.
            for sid, s in list(self._sessions.items()):
                if s.converged:
                    del self._sessions[sid]
                    break
            else:
                del self._sessions[next(iter(self._sessions))]
        self._sessions[session.id] = session

    def get(self, session_id: str) -> Optional[InterviewSession]:
        return self._sessions.get(session_id)


def _public_gap(gap: dict[str, Any]) -> dict[str, Any]:
    return {
        "card_index": gap["card_index"],
        "kind": gap["kind"],
        "field": gap["field"],
        "statement": gap["statement"],
    }


def _question_payload(session: InterviewSession, phrased: dict[str, Any]) -> dict[str, Any]:
    gap = session.current
    assert gap is not None
    return {
        "question": phrased["question"],
        "question_source": phrased["source"],
        "target": _public_gap(gap),
        "progress": session.progress(),
    }


def start_interview(
    store: InterviewStore,
    intent: str,
    material_titles: list[str],
    candidates: list[dict[str, Any]],
    complete: Optional[CompleteFn] = None,
    model: str = "",
) -> dict[str, Any]:
    """Open an interview session over extracted candidates.

    Returns the session id, the deterministic gap list, and the first
    question — or an immediate converged state when there is nothing to ask.
    """
    if not candidates:
        return {"ok": False, "error": "no_candidates",
                "note": "没有候选判断可访谈 — 请先提取候选。"}
    session = InterviewSession(intent, list(material_titles or []), candidates)
    store.add(session)
    base: dict[str, Any] = {
        "ok": True,
        "session_id": session.id,
        "gaps_total": session.total_gaps,
        "candidates": session.candidates,
    }
    if session.total_gaps == 0:
        base["status"] = "converged"
        base["note"] = "候选判断没有缺口 — 可以直接进入逐条确认。"
        return base
    session.current = session.queue.pop(0)
    phrased = _phrase_question(session.current, intent, complete, model)
    base["status"] = "in_progress"
    base.update(_question_payload(session, phrased))
    return base


def answer_interview(
    store: InterviewStore,
    session_id: str,
    answer: str,
    skip: bool = False,
    complete: Optional[CompleteFn] = None,
    model: str = "",
) -> dict[str, Any]:
    """Record the human's answer and advance to the next gap.

    The answer is distilled by the AI into the targeted field (compiler role:
    full judgment in formulation, the human's position preserved); the raw
    answer is kept in the session audit log. Without an LLM the field receives
    the answer verbatim, honestly labelled. ``skip`` marks the gap as
    consciously left open, which is a legitimate convergence path.
    """
    session = store.get(session_id)
    if session is None:
        return {"ok": False, "error": "session_not_found",
                "note": "访谈会话不存在或已过期 — 请重新开始访谈。"}
    if session.current is None:
        return {"ok": True, "session_id": session.id, "status": "converged",
                "candidates": session.candidates, "progress": session.progress()}

    gap = session.current
    if skip:
        session.skipped.append(_public_gap(gap))
    else:
        text = answer.strip()[:_MAX_ANSWER_CHARS]
        if not text:
            return {"ok": False, "error": "empty_answer",
                    "note": "回答为空 — 可以填写回答，或选择跳过这个问题。"}
        # The AI distills the human's answer into the field (compiler role);
        # the raw answer stays in the audit log, and the card re-enters
        # per-card human review. Position is the human's; craft is the AI's.
        integrated = _integrate_answer(gap, text, session.intent, complete, model)
        session.candidates[gap["card_index"]][gap["field"]] = integrated["text"]
        session.candidates[gap["card_index"]]["interviewed"] = True
        session.answered.append(
            {**_public_gap(gap), "answer_verbatim": text,
             "integrated": integrated["text"], "integration": integrated["source"]}
        )

    session.current = session.queue.pop(0) if session.queue else None
    base: dict[str, Any] = {
        "ok": True,
        "session_id": session.id,
        "candidates": session.candidates,
        "progress": session.progress(),
    }
    if session.current is None:
        base["status"] = "converged"
        base["note"] = "所有缺口已处理 — 候选判断已补全，请逐条确认。"
        return base
    phrased = _phrase_question(session.current, session.intent, complete, model)
    base["status"] = "in_progress"
    base.update(_question_payload(session, phrased))
    return base

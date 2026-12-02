"""KDNA create-draft: natural-language intent -> structured judgment draft.

Wave 2 (create-side cold start). A newcomer cannot fill the raw create form —
asset_id, axioms, boundaries, value_order are KDNA jargon. This module turns a
plain-language description ("help my team decide whether to merge code") into a
structured draft that pre-fills the form. The human reviews and edits every
field; the AI only drafts, never creates. Authorization gate unchanged.

Honesty constraints (project red lines):
  - Every draft is marked ``ai_generated: true`` so the UI can label it
    "AI 生成，请审阅" — never presented as authoritative.
  - When no LLM is configured (or the call fails), we degrade to a *template*
    draft derived from the intent text and say so via ``source: "template"`` —
    we never fabricate a "smart" draft we didn't actually produce.
  - The draft must validate against the same inputs ``create()`` requires
    (asset_id + title + >=1 axiom), so a draft is always creatable after review.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Optional

# Completion callable: (model, messages) -> object with a `.text` attribute.
# Matches manager.provider_complete. Kept as a parameter so the module is
# testable without a live provider and degrades cleanly when one is absent.
CompleteFn = Callable[[str, list[dict[str, Any]]], Any]

_DRAFT_MODEL_DEFAULT = ""  # "" -> caller supplies the session/default model

_SYSTEM = """You are a KDNA judgment-asset drafting assistant. A KDNA judgment asset
captures a reusable decision-making standard. Given a user's plain-language
description of the judgment they want, produce a structured draft.

Return ONLY a JSON object (no markdown fence, no prose) with these keys:
  asset_id        string  kebab-case identifier like "kdna:team:code-review"
  title           string  short human title
  summary         string  one-sentence discovery summary
  highest_question string  the single most important question this judgment answers
  axioms          array   2-4 core judgment statements; each an object
                          {"one_sentence": "...", "full_statement": "...", "applies_when": ["..."]}
                          (applies_when optional)
  boundaries      array   2-3 things this judgment deliberately does NOT decide
  worldview       array   2-3 underlying beliefs that inform the judgment
  value_order     array   3-5 values in priority order (most important first)
  judgment_role   object  {"acts_as": "...", "does_not_act_as": "...", "responsibility": "..."}
  keywords        array   3-6 discovery keywords

Write in the same language the user used. Be concrete and specific to the
described domain, not generic. Every axiom must be a real decision rule, not a
platitude."""


def _slugify(text: str) -> str:
    """Best-effort kebab-case slug for a fallback asset_id."""
    text = text.strip().lower()
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", text)
    text = re.sub(r"-{2,}", "-", text).strip("-")
    return text[:40] or "judgment"


def _fallback_asset_id(intent: str) -> str:
    return f"kdna:my:{_slugify(intent)}"


def _template_draft(intent: str) -> dict[str, Any]:
    """Template draft used when no LLM is available. Honest placeholder derived
    from the intent text — clearly a starting scaffold, not an AI inference."""
    short = intent.strip().rstrip("。.").strip()
    title = short[:24] if short else "我的判断资产"
    return {
        "asset_id": _fallback_asset_id(intent),
        "title": title,
        "summary": short[:120],
        "highest_question": "",
        "axioms": [
            {
                "one_sentence": short[:60] or "（请用一句话写下这个判断的核心标准）",
                "full_statement": "",
            }
        ],
        "boundaries": [],
        "worldview": [],
        "value_order": [],
        "judgment_role": {},
        "keywords": [],
    }


def _extract_json(text: str) -> Optional[dict[str, Any]]:
    """Parse the model's JSON, tolerating a markdown fence or surrounding prose."""
    if not text:
        return None
    # Strip a ```json ... ``` fence if present.
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    candidate = fence.group(1) if fence else text
    # Find the outermost JSON object.
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        return json.loads(candidate[start : end + 1])
    except (ValueError, json.JSONDecodeError):
        return None


def _sanitize_draft(raw: dict[str, Any], intent: str) -> dict[str, Any]:
    """Coerce an LLM draft into the create()-compatible shape, filling required
    fields so the draft is always creatable after review. Never trust the model
    to produce valid structure — normalize defensively."""
    draft: dict[str, Any] = {}

    asset_id = raw.get("asset_id")
    draft["asset_id"] = (
        str(asset_id).strip() if isinstance(asset_id, str) and asset_id.strip()
        else _fallback_asset_id(intent)
    )

    title = raw.get("title")
    draft["title"] = (
        str(title).strip() if isinstance(title, str) and title.strip()
        else (intent.strip()[:24] or "我的判断资产")
    )

    for key in ("summary", "highest_question"):
        val = raw.get(key)
        draft[key] = str(val).strip() if isinstance(val, str) else ""

    # Axioms: keep only entries with a usable one_sentence; coerce strings.
    axioms: list[dict[str, Any]] = []
    for a in raw.get("axioms") or []:
        if isinstance(a, str) and a.strip():
            axioms.append({"one_sentence": a.strip(), "full_statement": ""})
        elif isinstance(a, dict):
            one = str(a.get("one_sentence", "")).strip()
            if not one:
                continue
            entry: dict[str, Any] = {"one_sentence": one}
            full = a.get("full_statement")
            if isinstance(full, str) and full.strip():
                entry["full_statement"] = full.strip()
            applies = a.get("applies_when")
            if isinstance(applies, list):
                entry["applies_when"] = [str(x).strip() for x in applies if str(x).strip()]
            axioms.append(entry)
    if not axioms:
        axioms = _template_draft(intent)["axioms"]
    draft["axioms"] = axioms

    for key in ("boundaries", "worldview", "value_order", "keywords"):
        val = raw.get(key)
        if isinstance(val, list):
            draft[key] = [str(x).strip() for x in val if str(x).strip()]
        else:
            draft[key] = []

    role = raw.get("judgment_role")
    if isinstance(role, dict):
        draft["judgment_role"] = {
            k: str(v).strip()
            for k, v in role.items()
            if isinstance(v, str) and v.strip()
        }
    else:
        draft["judgment_role"] = {}

    return draft


def generate_draft(
    intent: str,
    *,
    complete: Optional[CompleteFn] = None,
    model: str = _DRAFT_MODEL_DEFAULT,
) -> dict[str, Any]:
    """Turn a natural-language intent into a structured create-draft.

    Returns a dict::

        {
          "ok": True,
          "ai_generated": True,          # always — UI must label it
          "source": "llm" | "template",  # honest provenance
          "draft": {...create()-compatible fields...},
          # when source == "template": "note": "no LLM configured..."
        }

    Never raises for a missing/broken provider — degrades to a template draft.
    Returns {"ok": False, "error": ...} only for an empty intent.
    """
    intent = (intent or "").strip()
    if not intent:
        return {"ok": False, "error": "intent is required"}

    if complete is None:
        return {
            "ok": True,
            "ai_generated": True,
            "source": "template",
            "note": "no LLM configured — this is a scaffold to edit, not an AI draft",
            "draft": _template_draft(intent),
        }

    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": intent},
    ]
    try:
        turn = complete(model, messages)
        text = getattr(turn, "text", None) or ""
    except Exception as exc:  # provider error -> honest template degradation
        return {
            "ok": True,
            "ai_generated": True,
            "source": "template",
            "note": f"LLM draft failed ({exc}); scaffold provided instead",
            "draft": _template_draft(intent),
        }

    raw = _extract_json(text)
    if raw is None:
        return {
            "ok": True,
            "ai_generated": True,
            "source": "template",
            "note": "LLM returned unparseable output; scaffold provided instead",
            "draft": _template_draft(intent),
        }

    return {
        "ok": True,
        "ai_generated": True,
        "source": "llm",
        "draft": _sanitize_draft(raw, intent),
    }

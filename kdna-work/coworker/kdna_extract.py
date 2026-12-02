"""KDNA material extraction: note material -> candidate judgment cards.

Wave 7.4 (materials layer, Studio port). The user stages real material from
their notes (Obsidian / Feishu) plus a plain-language intent; this module asks
an LLM to extract *candidate* judgment cards from that material. It is the
backend half of the Studio "Materials Room": classify what the material says
and propose ordinary-language judgment candidates the human will later review,
interrogate (interview), and lock one by one (confirm).

Studio principles preserved (see the internal port-spec), read correctly as a
capability/authority split:
  - The AI fully exercises judgment here: it reads the material, decides what
    is judgment-shaped, and formulates candidates (compiler + evaluator
    roles). Extraction without judgment would be grep, not engineering.
  - What the AI never holds by default is AUTHORITY: every card is marked
    ai_generated and re-enters human review before creation. (With explicit
    user authorization, KDNA also supports agent-authored creation — the gate
    is authority, not capability.)
  - Evidence discipline: each candidate must name the material it came from
    (source_refs). We validate those refs against the actual inputs so
    the model cannot cite material that was never provided.

Honesty constraints (project red lines):
  - Unlike the intent-draft path, there is NO template fallback here: without
    an LLM we cannot honestly "extract" anything, so we return a structured
    no_llm_configured error instead of fabricating candidates.
  - Material content is capped server-side (defence in depth — the GUI also
    caps) so a huge vault dump can't flood the model context.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable, Optional

# Completion callable: (model, messages) -> object with a `.text` attribute.
# Matches manager.provider_complete. Kept as a parameter so the module is
# testable without a live provider and refuses honestly when one is absent.
CompleteFn = Callable[[str, list[dict[str, Any]]], Any]

_MAX_MATERIALS = 10
_MAX_MATERIAL_CHARS = 4000
_MAX_CANDIDATES = 12
_VALID_KINDS = ("axiom", "boundary", "value", "role")
PASTED_MATERIAL_SOURCE = "paste"
_PASTED_MATERIAL_REF = "material-1"

_SYSTEM = """You are a KDNA judgment-extraction assistant. A KDNA judgment asset
captures a reusable decision-making standard. The user provides (1) a
plain-language description of the judgment they want and (2) real material from
their own notes. Your job is to extract CANDIDATE judgments FROM THE MATERIAL —
not to invent generic advice.

Rules:
  - Ground every candidate in the provided material. If the material is thin,
    produce fewer candidates. Never pad with platitudes.
  - Write in the same language the user used.
  - Each candidate is ordinary language a non-expert can review: what to
    remember, when it applies, when it must NOT apply, and what can go wrong.
  - Keep an exception with the rule it limits in that rule's not_when field.

Return ONLY a JSON object (no markdown fence, no prose) with one key:
  candidates  array of 1-12 objects, each:
    kind         one of "axiom" (core judgment rule), "boundary" (what this
                 judgment deliberately does not decide), "value" (a priority
                 ordering value), "role" (who/what the judgment acts as)
    statement    string  the candidate in one ordinary sentence
    applies_when string  when this applies ("" if unknown)
    not_when     string  when this must NOT apply ("" if unknown)
    risk         string  what can go wrong if misapplied ("" if unknown)
    source_refs  array   exact source_ref identifiers from material headers
                 (if a header has source_ref=material-1, use ["material-1"];
                 otherwise use the exact header title)."""


def _extract_json(text: str) -> Optional[dict[str, Any]]:
    """Parse the model's JSON, tolerating a markdown fence or surrounding prose."""
    if not text:
        return None
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    candidate = fence.group(1) if fence else text
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        return json.loads(candidate[start : end + 1])
    except (ValueError, json.JSONDecodeError):
        return None


def _normalize_materials(materials: Any) -> list[dict[str, str]]:
    """Coerce the input material list into [{source, title, content}], capped."""
    normalized: list[dict[str, str]] = []
    if not isinstance(materials, list):
        return normalized
    for m in materials[:_MAX_MATERIALS]:
        if not isinstance(m, dict):
            continue
        content = str(m.get("content", "")).strip()
        if not content:
            continue
        normalized.append(
            {
                "source": str(m.get("source", "note")).strip()[:40] or "note",
                "title": str(m.get("title", "")).strip()[:200] or "(untitled)",
                "content": content[:_MAX_MATERIAL_CHARS],
            }
        )
    return normalized


def pasted_material_snapshot(material: Any) -> dict[str, str]:
    """Describe the exact normalized pasted text sent for extraction."""
    if not isinstance(material, dict):
        raise ValueError("invalid_pasted_material")
    title = material.get("title")
    content = material.get("content")
    if not isinstance(title, str) or not isinstance(content, str):
        raise ValueError("invalid_pasted_material")
    title, content = title.strip(), content.strip()
    if not title or len(title) > 200 or not content:
        raise ValueError("invalid_pasted_material")
    if len(content) > _MAX_MATERIAL_CHARS:
        raise ValueError("material_too_long")
    return {
        "source": PASTED_MATERIAL_SOURCE,
        "title": title,
        "content": content,
        "digest": "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest(),
    }


def _sanitize_candidates(raw: Any, source_titles: dict[str, str]) -> list[dict[str, Any]]:
    """Coerce model output into clean candidate cards.

    Defensive by default: unknown kinds are dropped, refs that name material
    which was never provided are dropped (anti-hallucination), and every card
    must carry a non-empty statement.
    """
    cards: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return cards
    for c in raw:
        if len(cards) >= _MAX_CANDIDATES:
            break
        if not isinstance(c, dict):
            continue
        statement = str(c.get("statement", "")).strip()
        kind = str(c.get("kind", "")).strip()
        if not statement or kind not in _VALID_KINDS:
            continue
        supplied_refs = c.get("source_refs")
        refs = list(dict.fromkeys(
            source_titles[r.strip()]
            for r in (supplied_refs if isinstance(supplied_refs, list) else [])
            if isinstance(r, str) and r.strip() in source_titles
        ))
        cards.append(
            {
                "kind": kind,
                "statement": statement[:500],
                "applies_when": str(c.get("applies_when", "")).strip()[:500],
                "not_when": str(c.get("not_when", "")).strip()[:500],
                "risk": str(c.get("risk", "")).strip()[:500],
                "source_refs": refs,
                "ai_generated": True,
            }
        )
    return cards


def extract_candidates(
    intent: str,
    materials: Any,
    complete: Optional[CompleteFn] = None,
    model: str = "",
) -> dict[str, Any]:
    """Extract candidate judgment cards from staged note material.

    Returns a structured result. Without a usable LLM provider this is an
    honest refusal (no_llm_configured) — extraction without reading the
    material would be fabrication, and this project does not fabricate.
    """
    pasted = None
    if (isinstance(materials, list) and len(materials) == 1
            and isinstance(materials[0], dict) and materials[0].get("source") == PASTED_MATERIAL_SOURCE):
        try:
            pasted = pasted_material_snapshot(materials[0])
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
    normalized = [pasted] if pasted is not None else _normalize_materials(materials)
    if not normalized:
        return {
            "ok": False,
            "error": "no_material",
            "note": "没有可用材料 — 请先从 Obsidian / 飞书加入至少一条材料。",
        }
    if complete is None:
        return {
            "ok": False,
            "error": "no_llm_configured",
            "note": (
                "未配置 LLM，无法诚实地从材料中提取候选判断"
                "（提取必须真正读过材料，没有模板替身）。请配置模型后重试。"
            ),
        }

    source_ref = f", source_ref={_PASTED_MATERIAL_REF}" if pasted is not None else ""
    blocks = [
        f"--- Material ({m['source']}{source_ref}): {m['title']} ---\n{m['content']}" for m in normalized
    ]
    user_msg = (
        f"Judgment intent: {intent.strip() or '(not specified — infer from material)'}\n\n"
        + "\n\n".join(blocks)
    )
    try:
        resp = complete(model, [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": user_msg},
        ])
    except Exception as exc:  # provider failure is a normal, reportable outcome
        return {"ok": False, "error": "llm_call_failed", "note": f"模型调用失败：{exc}"}

    raw = _extract_json(getattr(resp, "text", "") or "")
    if raw is None:
        return {
            "ok": False,
            "error": "llm_bad_output",
            "note": "模型未返回可解析的结构化结果，请重试。",
        }

    source_titles = {m["title"]: m["title"] for m in normalized}
    if pasted is not None:
        source_titles[_PASTED_MATERIAL_REF] = pasted["title"]
    cards = _sanitize_candidates(raw.get("candidates"), source_titles)
    if not cards:
        return {
            "ok": False,
            "error": "no_candidates",
            "note": "材料中未提取到候选判断 — 可以补充更相关的笔记，或直接用意图起草。",
        }
    return {
        "ok": True,
        "source": "llm",
        "candidates": cards,
        "material_count": len(normalized),
        **({"source_digest": pasted["digest"]} if pasted is not None else {}),
        "note": "AI 从材料中提取的候选判断，请逐条审阅——只有确认过的内容才会进入资产。",
    }

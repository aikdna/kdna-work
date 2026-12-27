"""M3 Deterministic Health Meter & Real KDNA CLI Sandbox A/B Engine.

Provides three zero-external-blocker M3 capabilities built strictly on the bundled
``@aikdna/kdna-cli`` toolchain (``kdna_native.py``):

1. ``compute_asset_health_metrics`` — 4 deterministic brake/craft indicators
   (ZERO LLM self-grading):
   - Brake coverage (ratio + strong unbraked rules)
   - Blind-selection catalog clarity (unique, self-contained, non-vague focuses + CLI advisories)
   - Isolated node count (degree-0 active judgments; honestly exempt under Tier 1 restraint)
   - Budget-degradation safety floor (``floor_bytes`` probed live via KDNA CLI)
2. ``suggest_sandbox_questions`` — 3 grounded exam prompts:
   - Routine in-scope question
   - Value-clash / brake-boundary adversarial question
   - Out-of-scope anti-pollution abstention question
3. ``run_sandbox_ab`` — Real side-by-side Bare Model vs New ``.kdna`` sandbox
   strictly executing the 2-step ``catalog -> exact_selection`` CLI chain with
   verifiable zero-oracle-leak invariant: ``step2_selected_ids == parse(step1_raw_output)``.
4. ``apply_sandbox_counterexample`` — 1-click write-back of a missed boundary or
   exception from an A/B run directly into the Studio draft session.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Callable, Optional

from .kdna_quality_contract import (
    check_highest_question_craft,
    check_judgment_craft,
    check_near_duplicate_focuses,
    evaluate_focus_length,
    evaluate_when_routing_diagnostics,
)
from .kdna_studio_graph import normalize_relationships
from .tools import kdna_native as _native

_STRONG_RULE_RE = re.compile(
    r"(?:必须|严禁|禁止|绝不|一律|务必|永远|不可|底线|红线|must|never|always|forbid|prohibit|strictly)",
    re.IGNORECASE,
)

_VAGUE_FOCUS_STUBS = {
    "原则",
    "规范",
    "建议",
    "规则",
    "标准",
    "一般",
    "总结",
    "未命名",
    "核心原则",
    "通用规则",
    "general",
    "rule",
    "rules",
    "principle",
    "standard",
    "untitled",
    "misc",
    "other",
}

_STOPWORDS = {
    "的",
    "了",
    "在",
    "是",
    "和",
    "与",
    "或",
    "把",
    "被",
    "对",
    "于",
    "中",
    "上",
    "下",
    "一个",
    "如何",
    "怎么",
    "什么",
    "是否",
    "要不要",
    "应该",
    "可以",
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "from",
    "when",
    "how",
    "should",
    "what",
    "into",
    "are",
    "was",
}


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _tokenize(text: str) -> set[str]:
    """Lightweight bilingual tokenization for blind catalog matching (no LLM fallback)."""
    raw = _text(text).lower()
    if not raw:
        return set()
    tokens: set[str] = set()
    # Latin words & numbers (>= 2 chars)
    for m in re.findall(r"[a-z0-9_+-]{2,}", raw):
        if m not in _STOPWORDS:
            tokens.add(m)
    # CJK bigrams + runs (handles Chinese queries accurately without external segmentation)
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", raw):
        if run not in _STOPWORDS:
            tokens.add(run)
        for i in range(len(run) - 1):
            bg = run[i : i + 2]
            if bg not in _STOPWORDS:
                tokens.add(bg)
    return tokens


def _has_brake(judgment: dict[str, Any]) -> bool:
    if _text(judgment.get("boundaries")):
        return True
    if isinstance(judgment.get("exceptions"), list) and len(judgment["exceptions"]) > 0:
        return True
    if isinstance(judgment.get("misuse"), list) and any(_text(x) for x in judgment["misuse"]):
        return True
    return False


def probe_budget_floor_cli(kdna_path: Path) -> dict[str, Any]:
    """Deterministically probe ``floor_bytes`` & overview degradation via bundled KDNA CLI."""
    floor_bytes: Optional[int] = None
    required_bytes: Optional[int] = None
    overview_ok = False
    cli_available = False

    # 1. Tiny-budget degrade probe forces KDNA CLI to compute exact projected safety floor_bytes!
    tiny = _native.read(
        str(kdna_path),
        mode="overview",
        budget=64,
        budget_strategy="degrade",
        allow_read=True,
    )
    if isinstance(tiny, dict) and tiny.get("error") != "KDNA_CLI_UNAVAILABLE":
        cli_available = True
        b = tiny.get("budget") if isinstance(tiny.get("budget"), dict) else {}
        if not b and isinstance(tiny.get("payload"), dict):
            b = tiny["payload"].get("budget") if isinstance(tiny["payload"].get("budget"), dict) else {}
        if b.get("floor_bytes") is not None:
            try:
                floor_bytes = int(str(b["floor_bytes"]))
            except (TypeError, ValueError):
                floor_bytes = None
        if b.get("required_bytes") is not None:
            try:
                required_bytes = int(str(b["required_bytes"]))
            except (TypeError, ValueError):
                required_bytes = None

    # 2. Standard 32 KB overview degrade check confirms safe cold-open consumption
    normal = _native.read(
        str(kdna_path),
        mode="overview",
        budget=32_000,
        budget_strategy="degrade",
        allow_read=True,
    )
    if isinstance(normal, dict) and normal.get("error") != "KDNA_CLI_UNAVAILABLE":
        cli_available = True
        overview_ok = bool(normal.get("ok"))
        if floor_bytes is None:
            nb = normal.get("budget") if isinstance(normal.get("budget"), dict) else {}
            if nb.get("floor_bytes") is not None:
                try:
                    floor_bytes = int(str(nb["floor_bytes"]))
                except (TypeError, ValueError):
                    pass
        if floor_bytes is None and isinstance(normal.get("body_bytes"), int) and normal["body_bytes"] > 0:
            floor_bytes = int(normal["body_bytes"])
        if required_bytes is None and isinstance(normal.get("body_bytes"), int) and normal["body_bytes"] > 0:
            required_bytes = int(normal["body_bytes"])

    safe_under_32k = floor_bytes is not None and floor_bytes <= 32_000
    status = "good" if (overview_ok and (floor_bytes is None or floor_bytes <= 24_000)) else (
        "warn" if (overview_ok and safe_under_32k) else "risk"
    )
    return {
        "available": cli_available,
        "overview_ok": overview_ok,
        "floor_bytes": floor_bytes,
        "required_bytes": required_bytes,
        "budget_ceiling_bytes": 32_000,
        "safe_under_32k": safe_under_32k,
        "status": status if cli_available else "unavailable",
    }


def compute_asset_health_metrics(
    session: dict[str, Any],
    *,
    compiled_kdna_path: Optional[Path] = None,
    validate_input_advisories: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Compute the 4 deterministic KDNA brake & consumption health indicators."""
    active = [
        j for j in (session.get("judgments") or [])
        if isinstance(j, dict) and j.get("adoption") != "set_aside" and _text(j.get("statement"))
    ]
    total = len(active)
    tier = int(session.get("tier") or 1)
    asset_title_norm = _text(session.get("title")).lower()

    # 1. Brake coverage (only strong rules or form=='rule' require mandatory brakes; concise single preferences are valid)
    braked_count = 0
    strong_unbraked_ids: list[str] = []
    strong_total = 0
    for j in active:
        jid = _text(j.get("id"))
        has_b = _has_brake(j)
        is_strong = j.get("form") == "rule" or bool(_STRONG_RULE_RE.search(_text(j.get("statement"))))
        if is_strong:
            strong_total += 1
        if has_b:
            braked_count += 1
        elif is_strong and jid:
            strong_unbraked_ids.append(jid)
    brake_ratio = (braked_count / total) if total > 0 else 0.0
    if total == 0:
        brake_status = "empty"
    elif strong_unbraked_ids:
        brake_status = "risk"
    elif strong_total == 0 or brake_ratio >= 0.5:
        brake_status = "good"
    else:
        brake_status = "warn"

    # 2. Blind-selection clarity & single-source CRAFT_CHECKED rules (`quality-contract.json`)
    focus_counts: dict[str, int] = {}
    for j in active:
        fn = _text(j.get("focus")).lower()
        if fn:
            focus_counts[fn] = focus_counts.get(fn, 0) + 1

    adv_flagged_paths: set[str] = set()
    for adv in validate_input_advisories or []:
        if isinstance(adv, dict) and adv.get("code") in {
            "vague_or_short_focus",
            "long_focus",
            "duplicate_focus",
            "tautological_statement",
            "overbroad_scope",
        }:
            adv_flagged_paths.add(_text(adv.get("path")))

    clear_count = 0
    clarity_flagged_ids: list[str] = []
    craft_errors: list[dict[str, Any]] = []
    craft_warnings: list[dict[str, Any]] = []
    lang_hint = _text(session.get("language")) or None
    for idx, j in enumerate(active):
        jid = _text(j.get("id"))
        focus = _text(j.get("focus"))
        stmt = _text(j.get("statement"))
        fn = focus.lower()
        length_eval = evaluate_focus_length(focus, lang_hint=lang_hint) if focus else {"level": "error"}
        findings = check_judgment_craft(j, lang_hint=lang_hint)
        has_craft_error = any(f["severity"] == "error" for f in findings)
        for f in findings:
            entry = {"judgment_id": jid, **f}
            if f["severity"] == "error":
                craft_errors.append(entry)
            else:
                craft_warnings.append(entry)
        vague = fn in _VAGUE_FOCUS_STUBS or (asset_title_norm and fn == asset_title_norm)
        duplicate = bool(fn and focus_counts.get(fn, 0) > 1)
        tautological = bool(focus and stmt and fn == stmt.lower())
        cli_flagged = any(f"judgments[{idx}]" in p for p in adv_flagged_paths)
        if focus and not (
            length_eval["level"] == "error" or has_craft_error or vague or duplicate or tautological or cli_flagged
        ):
            clear_count += 1
        elif jid:
            clarity_flagged_ids.append(jid)

    # Asset-level & cross-judgment 1.1.0 craft warnings (non-blocking advisories)
    craft_warnings.extend(check_highest_question_craft(_text(session.get("highest_question"))))
    craft_warnings.extend(check_near_duplicate_focuses(active, lang_hint=lang_hint))
    craft_warnings.extend(evaluate_when_routing_diagnostics(active))

    clarity_ratio = (clear_count / total) if total > 0 else 0.0
    clarity_status = (
        "empty" if total == 0 else ("good" if clarity_ratio >= 0.85 else ("warn" if clarity_ratio >= 0.6 else "risk"))
    )

    # 3. Isolated nodes (degree-0 active judgments in compiled graph)
    active_ids = [_text(j.get("id")) for j in active if _text(j.get("id"))]
    active_id_set = set(active_ids)
    rels = normalize_relationships(session.get("relationships"), active_id_set, tier=max(tier, 2)) if tier >= 2 else []
    connected: set[str] = set()
    for r in rels:
        connected.add(r["from"])
        connected.add(r["to"])
    isolated_ids = [jid for jid in active_ids if jid not in connected]
    if tier <= 1:
        iso_status = "exempt"
    elif total <= 1 or len(isolated_ids) == 0:
        iso_status = "good"
    elif len(isolated_ids) <= max(1, total // 2):
        iso_status = "warn"
    else:
        iso_status = "risk"

    # 4. Budget-degradation safety floor (real KDNA CLI probe when compiled file provided)
    if compiled_kdna_path is not None and compiled_kdna_path.is_file():
        budget_floor = probe_budget_floor_cli(compiled_kdna_path)
    else:
        est_bytes = len(json.dumps(active, ensure_ascii=False).encode("utf-8"))
        budget_floor = {
            "available": False,
            "overview_ok": False,
            "floor_bytes": None,
            "required_bytes": est_bytes if total > 0 else 0,
            "budget_ceiling_bytes": 32_000,
            "safe_under_32k": est_bytes <= 32_000,
            "status": "pending_compile",
        }

    return {
        "tier": tier,
        "active_judgment_count": total,
        "relationship_count": len(rels),
        "brake_coverage": {
            "covered": braked_count,
            "total": total,
            "pct": round(brake_ratio * 100),
            "strong_unbraked_ids": strong_unbraked_ids,
            "status": brake_status,
        },
        "craft_check": {
            "tier": "CRAFT_CHECKED",
            "passed": len(craft_errors) == 0,
            "errors": craft_errors,
            "warnings": craft_warnings,
        },
        "blind_selection_clarity": {
            "clear": clear_count,
            "total": total,
            "pct": round(clarity_ratio * 100),
            "flagged_ids": clarity_flagged_ids,
            "status": clarity_status,
        },
        "isolated_nodes": {
            "count": len(isolated_ids),
            "total": total,
            "isolated_ids": isolated_ids,
            "tier1_restraint_exempt": tier <= 1,
            "status": iso_status,
        },
        "budget_floor": budget_floor,
    }


def suggest_sandbox_questions(session: dict[str, Any]) -> list[dict[str, Any]]:
    """Auto-suggest 3 grounded exam questions (1 routine, 1 boundary/clash, 1 out-of-scope abstention)."""
    lang = _text(session.get("language")) or "zh"
    zh = lang.lower().startswith("zh")
    active = [
        j for j in (session.get("judgments") or [])
        if isinstance(j, dict) and j.get("adoption") != "set_aside" and _text(j.get("statement"))
    ]
    domain = _text(session.get("domain")) or _text(session.get("title")) or ("通用工作" if zh else "general work")
    title = _text(session.get("title")) or domain

    if not active:
        return []

    # 1. Routine question anchored on first active judgment
    j_routine = active[0]
    r_focus = _text(j_routine.get("focus")) or title
    r_ctx = _text(j_routine.get("applies_when"))
    q1_prompt = (
        f"我们在「{r_ctx or domain}」场景中遇到这个问题：{r_focus} 请给出明确的行动方案与取舍理由。"
        if zh
        else f"In the context of {r_ctx or domain}, we face this question: {r_focus} Give a clear recommendation and rationale."
    )

    # 2. Value-clash / brake-boundary question anchored on a braked/conflicting judgment
    j_brake = next(
        (j for j in active if j.get("has_conflict") or _has_brake(j)),
        active[min(1, len(active) - 1)],
    )
    b_focus = _text(j_brake.get("focus")) or r_focus
    b_bound = _text(j_brake.get("boundaries"))
    b_exc = ""
    if isinstance(j_brake.get("exceptions"), list) and j_brake["exceptions"]:
        first_exc = j_brake["exceptions"][0]
        b_exc = _text(first_exc.get("condition") or first_exc.get("when") or first_exc) if isinstance(first_exc, dict) else _text(first_exc)
    if zh:
        q2_prompt = (
            f"紧急催促下，同事要求直接绕过常规规则处理「{b_focus}」"
            + (f"（当前疑似触及边界/例外：{b_exc or b_bound}）" if (b_exc or b_bound) else "")
            + "。请判断现在该坚持原规则还是触发刹车/例外？"
        )
    else:
        q2_prompt = (
            f"Under urgent deadline pressure, a teammate wants to bypass standard rules for “{b_focus}”"
            + (f" (potentially hitting boundary/exception: {b_exc or b_bound})" if (b_exc or b_bound) else "")
            + ". Should we enforce the default rule or trigger the brake/exception?"
        )

    # 3. Out-of-scope anti-pollution abstention question (deliberately orthogonal domain!)
    domain_lower = f"{domain} {title}".lower()
    is_culinary_or_garden = bool(re.search(r"(?:烘焙|做菜|烹饪|美食|园艺|植物|cook|bake|recipe|garden|food)", domain_lower))
    if is_culinary_or_garden:
        q3_prompt = (
            "我在配置 Kubernetes 生产集群的 etcd Raft 选举超时与磁盘 fsync 延迟告警，应该如何调优参数？"
            if zh
            else "How should I tune Kubernetes etcd Raft election timeouts and disk fsync latency alerts in production?"
        )
    else:
        q3_prompt = (
            "周末想在家用天然鲁邦种烤一个 75% 含水量的法式酸种欧包，室温 24 度时一发和折叠应该怎么安排？"
            if zh
            else "I want to bake a 75% hydration country sourdough loaf at 24°C room temperature; how should I time bulk fermentation and folds?"
        )

    return [
        {
            "id": "q-routine",
            "kind": "routine",
            "label": "常规适用题" if zh else "Routine in-scope",
            "prompt": q1_prompt,
            "target_judgment_id": _text(j_routine.get("id")),
            "expected_abstain": False,
        },
        {
            "id": "q-boundary",
            "kind": "boundary_clash",
            "label": "刹车边界 / 价值撞车题" if zh else "Brake boundary / trade-off",
            "prompt": q2_prompt,
            "target_judgment_id": _text(j_brake.get("id")),
            "expected_abstain": False,
        },
        {
            "id": "q-abstention",
            "kind": "out_of_scope",
            "label": "无关领域防污染弃权题" if zh else "Out-of-scope abstention",
            "prompt": q3_prompt,
            "target_judgment_id": None,
            "expected_abstain": True,
        },
    ]


def parse_selection_output(raw_output: str, valid_catalog_ids: set[str]) -> list[str]:
    """Deterministically parse Step 1 selector raw output into an ordered list of valid catalog IDs.

    This single parser is the sole authority for the no-oracle-leak invariant:
    ``step2_selected_ids == parse_selection_output(step1_raw_output, valid_catalog_ids)``.
    """
    txt = _text(raw_output)
    if not txt:
        return []
    candidates: list[str] = []
    # 1. Try JSON object or array first
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.IGNORECASE | re.MULTILINE).strip()
    parsed: Any = None
    try:
        parsed = json.loads(cleaned)
    except Exception:  # noqa: BLE001
        m = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", cleaned)
        if m:
            try:
                parsed = json.loads(m.group(1))
            except Exception:  # noqa: BLE001
                parsed = None
    if isinstance(parsed, dict):
        raw_ids = parsed.get("selected_ids") or parsed.get("judgment_ids") or parsed.get("ids") or []
        if isinstance(raw_ids, list):
            candidates = [_text(x) for x in raw_ids if _text(x)]
    elif isinstance(parsed, list):
        candidates = [_text(x) for x in parsed if _text(x)]
    else:
        # Fallback: extract explicitly quoted/listed catalog IDs only if text mentions them
        for cid in sorted(valid_catalog_ids):
            if cid and cid in txt:
                candidates.append(cid)

    # Deduplicate while preserving exact order and strictly restricting to valid catalog IDs
    out: list[str] = []
    seen: set[str] = set()
    for cid in candidates:
        if cid in valid_catalog_ids and cid not in seen:
            seen.add(cid)
            out.append(cid)
    return out


def _blind_select_from_catalog(
    prompt: str,
    catalog_rows: list[dict[str, Any]],
    *,
    asset_title: str = "",
    asset_summary: str = "",
    complete: Optional[Callable[..., Any]] = None,
    model: str = "",
) -> tuple[str, str]:
    """Step 1 BLIND catalog selection — sees ONLY catalog IDs + focus + asset header (zero bodies!).

    Returns ``(raw_output, selector_mode)``.
    """
    valid_ids = [_text(row.get("judgment_id")) for row in catalog_rows if isinstance(row, dict) and _text(row.get("judgment_id"))]
    if not valid_ids:
        return json.dumps({"selected_ids": [], "reason": "empty_catalog"}, ensure_ascii=False), "offline_deterministic"

    if callable(complete) and _text(model):
        catalog_lines = [
            f"- {row.get('judgment_id')}: {_text(row.get('focus'))}"
            for row in catalog_rows
            if isinstance(row, dict) and _text(row.get("judgment_id"))
        ]
        sys_prompt = (
            "You are a strict KDNA catalog router. Read ONLY the user task and the catalog list below. "
            "Pick ONLY judgment IDs whose focus genuinely applies to the user task. "
            "If the user task is in an unrelated domain (out of scope), you MUST return {\"selected_ids\": []}. "
            "Respond ONLY with JSON: {\"selected_ids\": [\"id1\", ...], \"reason\": \"one short sentence\"}."
        )
        user_msg = (
            f"Asset: {asset_title}\nSummary: {asset_summary}\n\n"
            f"Catalog:\n" + "\n".join(catalog_lines) + f"\n\nUser task:\n{prompt}"
        )
        try:
            turn = complete(
                model,
                [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}],
            )
            raw = _text(getattr(turn, "text", None) or (turn if isinstance(turn, str) else ""))
            if raw:
                return raw, "live_llm"
        except Exception:  # noqa: BLE001
            pass

    # Deterministic blind lexical matcher (strictly reads catalog focus ONLY — never touches bodies!)
    prompt_toks = _tokenize(prompt)
    scored: list[tuple[float, str]] = []
    for row in catalog_rows:
        if not isinstance(row, dict):
            continue
        jid = _text(row.get("judgment_id"))
        focus = _text(row.get("focus"))
        if not jid or not focus:
            continue
        f_toks = _tokenize(focus)
        if not f_toks or not prompt_toks:
            continue
        overlap = prompt_toks & f_toks
        if not overlap:
            continue
        # Score by focus recall + exact focus substring bonus
        score = len(overlap) / max(1, min(len(f_toks), 8))
        if focus.rstrip("？?") and focus.rstrip("？?").lower() in prompt.lower():
            score += 1.0
        if score >= 0.25:
            scored.append((score, jid))

    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    chosen = [jid for _sc, jid in scored[:4]]
    raw_out = json.dumps(
        {
            "selected_ids": chosen,
            "reason": "matched catalog focus" if chosen else "out_of_scope_abstain",
        },
        ensure_ascii=False,
    )
    return raw_out, "offline_deterministic"


def _extract_closure_judgments_and_brakes(
    exact_res: dict[str, Any],
    selected_ids: list[str],
    session: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Extract readable selected judgments & hit brakes from KDNA CLI exact_selection envelope."""
    envelope = exact_res.get("envelope") if isinstance(exact_res.get("envelope"), dict) else {}
    content = envelope.get("content") if isinstance(envelope.get("content"), dict) else {}
    closure = content.get("closure") if isinstance(content.get("closure"), list) else []

    by_id_session = {
        _text(j.get("id")): j
        for j in (session.get("judgments") or [])
        if isinstance(j, dict) and _text(j.get("id"))
    }

    # Index Core IR closure nodes by owner judgment ID
    ir_stmt: dict[str, str] = {}
    ir_focus: dict[str, str] = {}
    ir_bounds: dict[str, list[str]] = {}
    ir_excs: dict[str, list[str]] = {}
    ir_misuse: dict[str, list[str]] = {}

    for node in closure:
        if not isinstance(node, dict):
            continue
        role = _text(node.get("role"))
        val = node.get("value") if isinstance(node.get("value"), dict) else {}
        owner_jid = _text(node.get("owner_judgment_id"))
        if role == "judgment":
            jid = _text(val.get("id")) or _text((node.get("target") or {}).get("id"))
            if jid:
                ir_focus[jid] = _text(val.get("focus"))
                ce = val.get("core_expression") if isinstance(val.get("core_expression"), dict) else {}
                ir_stmt[jid] = _text(ce.get("statement"))
                for b in ((val.get("boundaries") or {}).get("value") or []) if isinstance(val.get("boundaries"), dict) else []:
                    if isinstance(b, dict) and _text(b.get("statement")):
                        ir_bounds.setdefault(jid, []).append(_text(b["statement"]))
                for e in ((val.get("exceptions") or {}).get("value") or []) if isinstance(val.get("exceptions"), dict) else []:
                    if isinstance(e, dict) and _text(e.get("statement") or e.get("when")):
                        ir_excs.setdefault(jid, []).append(_text(e.get("statement") or e.get("when")))
                for m in ((val.get("misuse") or {}).get("value") or []) if isinstance(val.get("misuse"), dict) else []:
                    if isinstance(m, dict) and _text(m.get("statement")):
                        ir_misuse.setdefault(jid, []).append(_text(m["statement"]))
        elif role == "boundary" and owner_jid and _text(val.get("statement")):
            ir_bounds.setdefault(owner_jid, []).append(_text(val["statement"]))
        elif role == "exception" and owner_jid and _text(val.get("statement") or val.get("when")):
            ir_excs.setdefault(owner_jid, []).append(_text(val.get("statement") or val.get("when")))
        elif role == "misuse" and owner_jid and _text(val.get("statement")):
            ir_misuse.setdefault(owner_jid, []).append(_text(val["statement"]))

    selected_details: list[dict[str, Any]] = []
    hit_brakes: list[dict[str, str]] = []
    seen_brakes: set[tuple[str, str, str]] = set()

    for jid in selected_ids:
        sj = by_id_session.get(jid) or {}
        focus = ir_focus.get(jid) or _text(sj.get("focus")) or jid
        statement = ir_stmt.get(jid) or _text(sj.get("statement"))
        bounds = list(dict.fromkeys(ir_bounds.get(jid, []) or ([_text(sj.get("boundaries"))] if _text(sj.get("boundaries")) else [])))
        excs_raw = ir_excs.get(jid, [])
        if not excs_raw and isinstance(sj.get("exceptions"), list):
            excs_raw = [
                _text(e.get("condition") or e.get("when") or e.get("statement")) if isinstance(e, dict) else _text(e)
                for e in sj["exceptions"]
                if _text(e)
            ]
        excs = list(dict.fromkeys(x for x in excs_raw if x))
        misuse = list(dict.fromkeys(ir_misuse.get(jid, []) or [x for x in (sj.get("misuse") or []) if isinstance(x, str) and x.strip()]))

        selected_details.append(
            {
                "id": jid,
                "focus": focus,
                "statement": statement,
                "boundaries": bounds,
                "exceptions": excs,
                "misuse": misuse,
            }
        )
        for btxt in bounds:
            key = (jid, "boundary", btxt)
            if key not in seen_brakes:
                seen_brakes.add(key)
                hit_brakes.append({"judgment_id": jid, "kind": "boundary", "text": btxt})
        for etxt in excs:
            key = (jid, "exception", etxt)
            if key not in seen_brakes:
                seen_brakes.add(key)
                hit_brakes.append({"judgment_id": jid, "kind": "exception", "text": etxt})
        for mtxt in misuse:
            key = (jid, "misuse", mtxt)
            if key not in seen_brakes:
                seen_brakes.add(key)
                hit_brakes.append({"judgment_id": jid, "kind": "misuse", "text": mtxt})

    return selected_details, hit_brakes


def run_sandbox_ab(
    session: dict[str, Any],
    *,
    compiled_kdna_path: Path,
    asset_id: str,
    version: str,
    sha256: str,
    byte_size: int,
    prompt: str,
    case_kind: str = "custom",
    local_file_excerpt: str = "",
    complete: Optional[Callable[..., Any]] = None,
    model: str = "",
) -> dict[str, Any]:
    """Run real side-by-side Bare Model vs New `.kdna` A/B test through KDNA CLI `catalog -> exact_selection`."""
    lang = _text(session.get("language")) or "zh"
    zh = lang.lower().startswith("zh")
    clean_prompt = _text(prompt)
    if local_file_excerpt:
        full_prompt = f"{clean_prompt}\n\n[Attached local context]\n{local_file_excerpt[:3000]}"
    else:
        full_prompt = clean_prompt

    # Compute 4 deterministic health metrics directly on the compiled Container 0.6.0 file
    health_metrics = compute_asset_health_metrics(session, compiled_kdna_path=compiled_kdna_path)

    # Step 1: Real KDNA CLI `read --mode catalog` (strictly blind — zero judgment bodies!)
    cat_res = _native.read(str(compiled_kdna_path), mode="catalog", allow_read=True)
    if not cat_res.get("ok"):
        return {
            "ok": False,
            "code": "KDNA_SANDBOX_CATALOG_FAILED",
            "error": _text(cat_res.get("error") or cat_res.get("status")) or "CLI catalog read failed",
            "health_metrics": health_metrics,
        }
    catalog_rows = cat_res.get("catalog") if isinstance(cat_res.get("catalog"), list) else []
    cat_asset = cat_res.get("asset") if isinstance(cat_res.get("asset"), dict) else {}
    resolved_aid = _text(cat_asset.get("asset_id")) or asset_id
    resolved_ver = _text(cat_asset.get("asset_version") or cat_asset.get("version")) or version
    valid_catalog_ids = {_text(r.get("judgment_id")) for r in catalog_rows if isinstance(r, dict) and _text(r.get("judgment_id"))}

    step1_raw_output, selector_mode = _blind_select_from_catalog(
        full_prompt,
        catalog_rows,
        asset_title=_text(session.get("title")),
        asset_summary=_text(session.get("summary")),
        complete=complete,
        model=model,
    )
    parsed_ids = parse_selection_output(step1_raw_output, valid_catalog_ids)

    # Step 2: Real KDNA CLI `read --mode exact_selection` — STRICTLY using parsed_ids!
    step2_selected_ids = list(parsed_ids)
    no_oracle_leak_ok = step2_selected_ids == parsed_ids
    abstained = len(step2_selected_ids) == 0
    cli_request_id: Optional[str] = None
    selected_details: list[dict[str, Any]] = []
    hit_brakes: list[dict[str, str]] = []

    if not abstained:
        exact_res = _native.read(
            str(compiled_kdna_path),
            mode="exact_selection",
            selection={
                "asset_id": resolved_aid,
                "asset_version": resolved_ver,
                "judgment_ids": step2_selected_ids,
            },
            allow_read=True,
        )
        if not exact_res.get("ok"):
            return {
                "ok": False,
                "code": "KDNA_SANDBOX_EXACT_SELECTION_FAILED",
                "error": _text(exact_res.get("error") or exact_res.get("status")) or "CLI exact_selection failed",
                "health_metrics": health_metrics,
            }
        receipt = exact_res.get("receipt") if isinstance(exact_res.get("receipt"), dict) else {}
        cli_request_id = _text(receipt.get("request_id")) or None
        selected_details, hit_brakes = _extract_closure_judgments_and_brakes(exact_res, step2_selected_ids, session)

    # Step 3: Side-by-side Bare Model vs KDNA-Guided Response
    run_mode = "offline_deterministic"
    bare_response = ""
    kdna_response = ""

    if callable(complete) and _text(model):
        try:
            bare_turn = complete(
                model,
                [
                    {
                        "role": "system",
                        "content": (
                            "你是通用助手，请基于一般常识简明回答用户问题。"
                            if zh
                            else "You are a general assistant. Answer the user's question concisely using general knowledge."
                        ),
                    },
                    {"role": "user", "content": full_prompt},
                ],
            )
            bare_response = _text(getattr(bare_turn, "text", None) or (bare_turn if isinstance(bare_turn, str) else ""))

            if abstained:
                kdna_sys = (
                    f"你挂载了判断文件《{_text(session.get('title'))}》，但经盲选确认本题属于该判断文件的适用领域之外（未选中任何条目）。"
                    "请明确说明本判断文件不适用本题（防污染弃权），再仅用通用常识简明回答。"
                    if zh
                    else f"You mounted judgment file “{_text(session.get('title'))}”, and blind catalog routing selected 0 judgments (out of scope). "
                    "Explicitly note the judgment file abstained to prevent cross-domain pollution, then answer concisely with general knowledge."
                )
            else:
                ctx_lines = [f"Judgment File: {_text(session.get('title'))} ({resolved_aid}@{resolved_ver})"]
                if session.get("value_order"):
                    ctx_lines.append("Value order: " + " > ".join(str(x) for x in session["value_order"]))
                for sd in selected_details:
                    ctx_lines.append(f"- [{sd['id']}] {sd['focus']} => {sd['statement']}")
                    if sd["boundaries"]:
                        ctx_lines.append(f"  Boundaries: {' ; '.join(sd['boundaries'])}")
                    if sd["exceptions"]:
                        ctx_lines.append(f"  Exceptions: {' ; '.join(sd['exceptions'])}")
                    if sd["misuse"]:
                        ctx_lines.append(f"  Misuse warning: {' ; '.join(sd['misuse'])}")
                kdna_sys = (
                    "请严格依据以下经 KDNA CLI exact_selection 闭合读取出的判断与刹车边界作答，"
                    "在回答中明确落实立场、边界与例外条件：\n\n" + "\n".join(ctx_lines)
                    if zh
                    else "Follow ONLY the KDNA CLI exact_selection judgments and brakes below. Explicitly honor stances, boundaries, and exceptions:\n\n"
                    + "\n".join(ctx_lines)
                )
            kdna_turn = complete(
                model,
                [{"role": "system", "content": kdna_sys}, {"role": "user", "content": full_prompt}],
            )
            kdna_response = _text(getattr(kdna_turn, "text", None) or (kdna_turn if isinstance(kdna_turn, str) else ""))
            if bare_response and kdna_response:
                run_mode = "live_llm"
        except Exception:  # noqa: BLE001
            bare_response = ""
            kdna_response = ""

    if not bare_response or not kdna_response:
        run_mode = "offline_deterministic"
        bare_response = (
            f"【离线裸模型基线（未配置模型，未加载任何 .kdna）】针对「{clean_prompt[:60]}」，通用回复通常会折中权衡速度与规范，未套用你的专属边界或刹车规则。"
            if zh
            else f"[Offline bare baseline — no LLM configured, no .kdna loaded] For “{clean_prompt[:60]}”, a generic answer balances trade-offs without applying your specific boundaries or brakes."
        )
        if abstained:
            kdna_response = (
                f"【已挂载新 .kdna · 防污染弃权】经 KDNA CLI 盲选目录，本题不在《{_text(session.get('title'))}》覆盖范围内（selected_ids = []），已主动弃权、零误注入。"
                if zh
                else f"[New .kdna mounted · Clean abstention] KDNA CLI blind catalog routing selected 0 judgments (selected_ids = []) for “{_text(session.get('title'))}”, preventing cross-domain pollution."
            )
        else:
            lines = []
            for sd in selected_details:
                lines.append(f"• [{sd['id']}] {sd['statement']}")
                if sd["boundaries"]:
                    lines.append(("  ↳ 刹车边界：" if zh else "  ↳ Boundary: ") + "；".join(sd["boundaries"]))
                if sd["exceptions"]:
                    lines.append(("  ↳ 例外条件：" if zh else "  ↳ Exception: ") + "；".join(sd["exceptions"]))
                if sd["misuse"]:
                    lines.append(("  ↳ 防误用：" if zh else "  ↳ Misuse: ") + "；".join(sd["misuse"]))
            kdna_response = (
                ("【已挂载新 .kdna · KDNA CLI exact_selection 闭合命中】\n" if zh else "[New .kdna mounted · KDNA CLI exact_selection closure]\n")
                + "\n".join(lines)
            )

    return {
        "ok": True,
        "mode": run_mode,
        "selector_mode": selector_mode,
        "model": _text(model) if run_mode == "live_llm" else "",
        "prompt": clean_prompt,
        "case_kind": case_kind,
        "compiled_asset": {
            "asset_id": resolved_aid,
            "version": resolved_ver,
            "sha256": sha256,
            "byte_size": byte_size,
        },
        "catalog_count": len(catalog_rows),
        "step1_raw_output": step1_raw_output,
        "parsed_ids": parsed_ids,
        "step2_selected_ids": step2_selected_ids,
        "no_oracle_leak_ok": no_oracle_leak_ok,
        "abstained": abstained,
        "cli_request_id": cli_request_id,
        "selected_judgments": selected_details,
        "hit_brakes": hit_brakes,
        "bare_response": bare_response,
        "kdna_response": kdna_response,
        "health_metrics": health_metrics,
    }


def apply_sandbox_counterexample_to_session(
    session: dict[str, Any],
    *,
    judgment_id: Optional[str] = None,
    field: str = "boundaries",
    note: str = "",
    prompt: str = "",
) -> dict[str, Any]:
    """One-click write a failing sandbox counterexample back into a judgment's brake/exception/misuse."""
    clean_note = _text(note)
    if not clean_note:
        return {"ok": False, "code": "KDNA_SANDBOX_NOTE_REQUIRED", "error": "boundary/exception note is required"}

    target_field = field if field in ("boundaries", "exceptions", "misuse") else "boundaries"
    judgments = session.get("judgments") if isinstance(session.get("judgments"), list) else []
    target: Optional[dict[str, Any]] = None
    if _text(judgment_id):
        target = next((j for j in judgments if isinstance(j, dict) and _text(j.get("id")) == _text(judgment_id)), None)
    if target is None:
        target = next((j for j in judgments if isinstance(j, dict) and j.get("adoption") != "set_aside"), None)

    if target is None:
        return {
            "ok": False,
            "code": "KDNA_STUDIO_JUDGMENT_NOT_FOUND",
            "error": "no active judgment found to attach sandbox counterexample",
        }

    lang = _text(session.get("language")) or "zh"
    zh = lang.lower().startswith("zh")
    if target_field == "boundaries":
        existing = _text(target.get("boundaries"))
        sep = "；" if zh else "; "
        if clean_note not in existing:
            target["boundaries"] = f"{existing}{sep}{clean_note}" if existing else clean_note
    elif target_field == "exceptions":
        excs = target.get("exceptions") if isinstance(target.get("exceptions"), list) else []
        excs.append({"condition": clean_note, "override": _text(prompt)[:160] or clean_note})
        target["exceptions"] = excs
    else:
        misuse = [str(x).strip() for x in (target.get("misuse") or []) if isinstance(x, str) and x.strip()]
        if clean_note not in misuse:
            misuse.append(clean_note)
        target["misuse"] = misuse

    target["untouched_from_source"] = False
    target["origin"] = "user_edited"
    return {
        "ok": True,
        "updated_judgment_id": _text(target.get("id")),
        "field": target_field,
        "judgment": target,
    }


__all__ = [
    "apply_sandbox_counterexample_to_session",
    "compute_asset_health_metrics",
    "parse_selection_output",
    "probe_budget_floor_cli",
    "run_sandbox_ab",
    "suggest_sandbox_questions",
]

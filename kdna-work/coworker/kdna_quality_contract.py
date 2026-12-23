"""Single-source loader and deterministic CRAFT_CHECKED validator for KDNA Work.

Loads ``coworker/data/quality-contract.json`` (exact byte mirror of
``aikdna/kdna`` ``schema/quality-contract.json``) and enforces deterministic
craft checks matching the Stage 1/2 protocol contract with zero LLM calls.
"""

from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

QUALITY_CONTRACT_PATH = Path(__file__).resolve().parent / "data" / "quality-contract.json"

_EN_QUESTION_START_RE = re.compile(
    r"^(?:what|why|how|which|who|whom|whose|where|when|is|are|was|were|do|does|did|"
    r"can|could|will|would|shall|should|may|might|must|have|has|had|don't|doesn't|didn't|"
    r"isn't|aren't|wasn't|weren't|won't|wouldn't|can't|cannot|couldn't|shouldn't|haven't|"
    r"hasn't|hadn't)\b",
    re.IGNORECASE,
)
_EN_CLAUSE_QUESTION_RE = re.compile(
    r"(?:,|;|—|–|:)\s*(?:what|why|how|which|who|whom|whose|where|when|is|are|was|were|"
    r"do|does|did|can|could|will|would|shall|should|may|might|must|have|has|had|"
    r"don't|doesn't|didn't|isn't|aren't|won't|can't|shouldn't|wouldn't|couldn't)\b",
    re.IGNORECASE,
)
_EN_IMPERATIVE_OPENER_RE = re.compile(
    r"^(?:(?:never|always|only|first|immediately|explicitly|jointly|gracefully|strictly|"
    r"quietly|safely|deterministically)\s+)?"
    r"(?:contain|stop|keep|require|capture|state|verify|validate|block|shadow|ship|decline|"
    r"build|halt|route|externalize|bind|run|use|avoid|ensure|enforce|maintain|preserve|"
    r"protect|allow|forbid|prohibit|prevent|prefer|prioritize|check|test|audit|log|emit|"
    r"reject|accept|add|remove|strip|document|display|pair|align|trigger|handle|cut|fix|"
    r"write|read|send|set|make|take|give|put|move|split|merge|drop|skip|freeze|gate|pin|"
    r"lock|limit|cap|expose|separate|isolate|treat|mark|label|record|review|approve|defer|"
    r"confirm|clarify|measure|track|monitor|report|notify|escalate|deploy|release|rollback|"
    r"revert|replace|migrate|upgrade|refactor|clean|trim|tighten|simplify|define|specify|"
    r"declare|include|exclude|omit|ignore|suppress|hide|show|pass|fail|return|throw|raise|"
    r"catch|retry|cache|store|save|load|fetch|parse|format|render|encode|decode|encrypt|"
    r"decrypt|sign|hash|grant|revoke|deny|restrict|enable|disable|support|choose|pick|"
    r"select|order|rank|sort|filter|map|wrap|unwrap|follow|obey|respect|honor|violate|"
    r"bypass|override|assume|invent|guess|fabricate|copy|paste|duplicate|repeat|delete|"
    r"purge|archive|prune|flush|reset|clear|start|finish|close|open|create|update|edit|"
    r"modify|change|adopt|publish|submit|commit|push|pull|branch|tag|hold|give|balance|attach)\b",
    re.IGNORECASE,
)

_ZH_INTERROGATIVE_RE = re.compile(
    r"(?:如何|怎样|怎么|为何|为什么|哪(?:几|条|类|一|个|种|些|位|边|方|儿|里|"
    r"[一二三四五六七八九十两百千\d]+[\u4e00-\u9fff])|谁|什么|何时|什么时候|多少|多久|"
    r"多大|多长|几秒|几个|几条|几类|几点|是否|能否|可否|可不可以|能不能|会不会|该不该|"
    r"值不值|算不算|是不是|要不要|需不需要|应不应该|须不须|有没有|有何|何种|何处|何在|"
    r"在哪|怎么选|怎么算|怎办|还是|吗[？?]$|呢[？?]$)"
)
_ZH_DIRECTIVE_RE = re.compile(
    r"(?:必须|严禁|禁止|不得|务必|切勿|不要|须先|须具备|须兼容|须核对|须测|须显式|"
    r"须分级|留给.{1,12}独立成|先跟岗|先写|先核验)"
)
_ZH_OPEN_ENDED_RE = re.compile(
    r"(?:如何|怎样|怎么|为什么|为何|哪(?:几|条|类|一|个|种|些|位|边|方|儿|里|"
    r"[一二三四五六七八九十两百千\d]+[\u4e00-\u9fff])|什么|何时|何种|何处|多少|多久|"
    r"多大|有何不同|有何区别|区别|差异)"
)
_ZH_BINARY_QUESTION_RE = re.compile(
    r"(?:还是|是否|能否|可否|可不可以|能不能|会不会|算不算|是不是|要不要|该不该|"
    r"值不值|需不需要|有没有|吗[？?]$)"
)
_ZH_BARE_BINARY_LEAD_RE = re.compile(
    r"^(?:不是|是的|不对|对的|没错|没有|不会|不能|不可以|不行|可以|能|会|需要|不需要|"
    r"不算|算|应该|不应该|明确拒绝|当然不是|当然是|绝对不是|绝对是)(?:[。！!，,；;—–]|$)"
)
_EN_OPEN_ENDED_RE = re.compile(r"^(?:how|why|what|which|where|when|who)\b", re.IGNORECASE)
_EN_BINARY_LEAD_RE = re.compile(
    r"^(?:no|yes|nope|yep|correct|incorrect|true|false)(?:[.,!;:—–-]|$)",
    re.IGNORECASE,
)

_ZH_STRAWMAN_RE = re.compile(
    r"(?:卡在空白(?:首屏|页面)?|放任.{0,8}(?:溢出|崩溃|失控|腐化|泄露|报错|恶化)|"
    r"一上来连环索权|连环索权|出了事再(?:临场)?想办法|出事后再(?:临场)?想办法|"
    r"看退出码\s*0\s*就收工|只看退出码|笼统(?:宣称|声称|说)全部(?:搞定|完成|修好)|"
    r"凭静态检查或旧日志放行|凭旧日志放行|靠旧日志放行|直接传裸截屏|只藏界面按钮|"
    r"把下版本半成品.{0,8}藏进|硬造虚假.{0,6}按钮|拍脑袋|闭眼放行|撞大运|"
    r"假装(?:没事|完成|已修)|不管不顾|直接裸奔)"
)
_EN_STRAWMAN_RE = re.compile(
    r"\b(?:let (?:the )?reviewers? (?:hit|stall on|get stuck on) (?:a )?blank|"
    r"wait until (?:an )?outage|ship (?:broken|untested|blindly)|"
    r"ignore (?:overflow|errors|failures|security)|claim (?:everything|all) (?:works|done)|"
    r"cold-launch ambush|spam permission|raw uncaptioned screen dumps|only hiding UI)\b",
    re.IGNORECASE,
)

_REPEAT_PUNCT_RE = re.compile(r"[？?]{2,}|[！!]{2,}|[。]{2,}|[，,]{2,}|[；;]{2,}|[：:]{2,}")
_REPEAT_CJK_PHRASE_DIRECT_RE = re.compile(r"([\u4e00-\u9fff]{4,})\s*\1")
_REPEAT_CJK_PHRASE_NEAR_RE = re.compile(r"([\u4e00-\u9fff]{6,})[\u4e00-\u9fff]{1,3}\1")
_REPEAT_EN_PHRASE_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9'-]*(?:\s+[A-Za-z][A-Za-z0-9'-]*){2,})\s+\1\b",
    re.IGNORECASE,
)
_LEGIT_AABB_RE = re.compile(
    r"(?:时时刻刻|实实在在|从从容容|清清楚楚|明明白白|认认真真|踏踏实实|干干净净|安安静静|"
    r"方方面面|点点滴滴|反反复复|陆陆续续|世世代代|源源不断|头头是道|井井有条|息息相关|"
    r"蒸蒸日上|比比皆是|滔滔不绝|栩栩如生|津津有味|斤斤计较|喋喋不休|闷闷不乐|欣欣向荣|"
    r"跃跃欲试|格格不入|遥遥无期|摇摇欲坠|岌岌可危|匆匆忙忙|急急忙忙|马马虎虎|模模糊糊|"
    r"隐隐约约|吞吞吐吐|支支吾吾|磕磕绊绊|零零碎碎|零零散散|密密麻麻|结结巴巴|迷迷糊糊|"
    r"战战兢兢|唯唯诺诺|彬彬有礼|落落大方|熙熙攘攘|朝朝暮暮|和和美美|家家户户|大大咧咧|"
    r"絮絮叨叨|坦坦荡荡|堂堂正正|兢兢业业|勤勤恳恳)"
)
_EXPLICIT_TYPO_PAIR_RE = re.compile(r"(?<![超定及实同按准临随暂限延])时时(?=[，,。；;：:！!？?\s]|$)")
_NEVER_REPEAT_FUNCTION_HAN = "的了与和或并被把将在以为因但且即则若如而由向于之也都不却又才就虽既故凡须必"
_DUP_FUNC_HAN_RE = re.compile(rf"([{_NEVER_REPEAT_FUNCTION_HAN}])\1")
_BOILERPLATE_PREFIX_RE = re.compile(
    r"(?:说明性情境：|Illustrative scenario:|用于体系说明、事前准备、实时现场或事后复盘：)"
)
_CJK_CHAR_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")
_EN_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’.-][A-Za-z0-9]+)*")
_LEADING_QUOTES_RE = re.compile(r"^[\s\"'“”‘’「」『』《》*`>-]+")


@lru_cache(maxsize=1)
def load_quality_contract() -> dict[str, Any]:
    """Load the single-source ``kdna.quality-contract/1`` JSON contract."""
    return json.loads(QUALITY_CONTRACT_PATH.read_text(encoding="utf-8"))


def get_focus_limits() -> dict[str, Any]:
    return load_quality_contract()["focus_limits"]


def _normalize_bare(text: str) -> str:
    norm = unicodedata.normalize("NFC", text or "").lower()
    return "".join(ch for ch in norm if unicodedata.category(ch)[0] not in ("Z", "P", "S", "C"))


def weighted_focus_units(text: str) -> int:
    """Count weighted focus units per ``schema/quality-contract.json``.

    Excludes whitespace, control, punctuation, and symbol characters.
    Each non-ASCII letter/Han character = 1 unit; each contiguous ASCII word = 1 unit.
    """
    normalized = unicodedata.normalize("NFC", text or "")
    units = 0
    in_ascii_word = False
    for ch in normalized:
        cat = unicodedata.category(ch)
        if cat[0] in ("Z", "C", "P", "S"):
            if ch not in "._-":
                in_ascii_word = False
            continue
        if cat[0] == "M":
            continue
        if ch.isascii() and ch.isalnum():
            if not in_ascii_word:
                units += 1
                in_ascii_word = True
            continue
        if cat[0] in ("L", "N"):
            in_ascii_word = False
            units += 1
            continue
        in_ascii_word = False
    return units


def count_english_words(text: str) -> int:
    normalized = unicodedata.normalize("NFC", text or "")
    return len(_EN_WORD_RE.findall(normalized))


def detect_focus_language(text: str, lang_hint: Optional[str] = None) -> str:
    normalized = unicodedata.normalize("NFC", text or "")
    if len(_CJK_CHAR_RE.findall(normalized)) >= 2:
        return "zh"
    if re.search(r"[A-Za-z]", normalized):
        return "en"
    return "zh" if (lang_hint or "").lower().startswith("zh") else "en"


def evaluate_focus_length(text: str, lang_hint: Optional[str] = None) -> dict[str, Any]:
    trimmed = unicodedata.normalize("NFC", text or "").strip()
    limits = get_focus_limits()
    lang = detect_focus_language(trimmed, lang_hint)
    chars = len(trimmed)
    norm_bare = _normalize_bare(trimmed)
    is_vague_stub = bool(norm_bare) and any(_normalize_bare(s) == norm_bare for s in limits.get("vague_stubs") or [])

    if lang == "zh":
        units = weighted_focus_units(trimmed)
        lim = limits["zh"]
        level = "ok"
        reason = None
        if is_vague_stub:
            level, reason = "error", "vague_stub"
        elif units < int(lim["min_units"]):
            level, reason = "error", "below_min_units"
        elif units > int(lim["error_above_units"]):
            level, reason = "error", "above_error_units"
        elif chars > int(lim["max_chars"]):
            level, reason = "error", "above_max_chars"
        elif units > int(lim["warning_above_units"]):
            level, reason = "warning", "above_warning_units"
        return {"lang": lang, "units": units, "words": None, "chars": chars, "level": level, "reason": reason, "limits": lim}

    words = count_english_words(trimmed)
    lim = limits["en"]
    level = "ok"
    reason = None
    if is_vague_stub:
        level, reason = "error", "vague_stub"
    elif words < int(lim["min_words"]):
        level, reason = "error", "below_min_words"
    elif words > int(lim["error_above_words"]):
        level, reason = "error", "above_error_words"
    elif chars > int(lim["error_above_chars"]):
        level, reason = "error", "above_error_chars"
    elif words > int(lim["warning_above_words"]) or chars > int(lim["preferred_max_chars"]):
        level, reason = "warning", "above_warning_limit"
    return {"lang": lang, "units": None, "words": words, "chars": chars, "level": level, "reason": reason, "limits": lim}


def _detect_typo_or_repeat(text: str) -> Optional[dict[str, str]]:
    raw = unicodedata.normalize("NFC", text or "")
    if not raw.strip():
        return None
    pm = _REPEAT_PUNCT_RE.search(raw)
    if pm:
        return {"reason": "repeated_punctuation", "snippet": pm.group(0)}
    dm = _REPEAT_CJK_PHRASE_DIRECT_RE.search(raw)
    if dm:
        return {"reason": "repeated_phrase", "snippet": dm.group(0)[:32]}
    nm = _REPEAT_CJK_PHRASE_NEAR_RE.search(raw)
    if nm:
        return {"reason": "repeated_phrase", "snippet": nm.group(0)[:36]}
    em = _REPEAT_EN_PHRASE_RE.search(raw)
    if em:
        return {"reason": "repeated_phrase", "snippet": em.group(0)[:48]}
    scrubbed = _LEGIT_AABB_RE.sub("□", raw)
    tm = _EXPLICIT_TYPO_PAIR_RE.search(scrubbed)
    if tm:
        return {"reason": "duplicate_char_typo", "snippet": scrubbed[max(0, tm.start() - 4) : tm.start() + 6]}
    fm = _DUP_FUNC_HAN_RE.search(scrubbed)
    if fm:
        return {"reason": "duplicate_char_typo", "snippet": fm.group(0)}
    return None


def _strip_leading_quotes(text: str) -> str:
    return _LEADING_QUOTES_RE.sub("", text or "").strip()


def check_focus_craft(
    focus: str,
    *,
    lang_hint: Optional[str] = None,
    statement: str = "",
) -> list[dict[str, str]]:
    """Run deterministic CRAFT_CHECKED rules on one judgment ``focus`` (and optional ``statement``)."""
    trimmed = unicodedata.normalize("NFC", focus or "").strip()
    if not trimmed:
        return [{"rule_id": "single_question_only", "severity": "error", "reason": "missing_focus"}]
    lang = detect_focus_language(trimmed, lang_hint)
    findings: list[dict[str, str]] = []

    # 1. single_question_only
    q_marks = len(re.findall(r"[?？]", trimmed))
    if q_marks == 0:
        findings.append({"rule_id": "single_question_only", "severity": "error", "reason": "missing_question_mark"})
    elif q_marks > 1:
        findings.append({"rule_id": "single_question_only", "severity": "error", "reason": "multiple_question_marks"})
    elif not trimmed.endswith(("?", "？")):
        findings.append({"rule_id": "single_question_only", "severity": "error", "reason": "non_terminal_question_mark"})

    # 2. no_imperative_question (only when formatted as a single question)
    if q_marks == 1 and trimmed.endswith(("?", "？")):
        if lang == "en":
            if not _EN_QUESTION_START_RE.search(trimmed) and not _EN_CLAUSE_QUESTION_RE.search(trimmed):
                if _EN_IMPERATIVE_OPENER_RE.search(trimmed):
                    findings.append({"rule_id": "no_imperative_question", "severity": "error", "reason": "en_imperative_with_question_mark"})
        else:
            if not _ZH_INTERROGATIVE_RE.search(trimmed) and _ZH_DIRECTIVE_RE.search(trimmed):
                findings.append({"rule_id": "no_imperative_question", "severity": "error", "reason": "zh_directive_with_question_mark"})

    # 3. focus_length_ceiling
    length_eval = evaluate_focus_length(trimmed, lang_hint)
    if length_eval["level"] in ("warning", "error"):
        findings.append({
            "rule_id": "focus_length_ceiling",
            "severity": str(length_eval["level"]),
            "reason": str(length_eval["reason"]),
        })

    # 4. no_strawman_binary
    if (lang == "zh" and "还是" in trimmed and _ZH_STRAWMAN_RE.search(trimmed)) or (
        lang == "en" and re.search(r"\bor\b", trimmed, re.IGNORECASE) and _EN_STRAWMAN_RE.search(trimmed)
    ):
        findings.append({"rule_id": "no_strawman_binary", "severity": "error", "reason": "strawman_alternative"})

    # 5. no_repeated_substring_or_typo
    rep = _detect_typo_or_repeat(trimmed)
    if rep:
        findings.append({"rule_id": "no_repeated_substring_or_typo", "severity": "error", "reason": rep["reason"]})

    # 6. qa_polarity_consistency
    stmt = _strip_leading_quotes(unicodedata.normalize("NFC", statement or ""))
    if stmt and q_marks == 1:
        if lang == "zh":
            is_open = bool(_ZH_OPEN_ENDED_RE.search(trimmed)) and not bool(_ZH_BINARY_QUESTION_RE.search(trimmed))
            if is_open and _ZH_BARE_BINARY_LEAD_RE.search(stmt):
                findings.append({"rule_id": "qa_polarity_consistency", "severity": "error", "reason": "open_question_bare_binary_lead"})
        else:
            is_open = bool(_EN_OPEN_ENDED_RE.search(trimmed)) and not bool(re.search(r"\bor\b", trimmed, re.IGNORECASE))
            if is_open and _EN_BINARY_LEAD_RE.search(stmt):
                findings.append({"rule_id": "qa_polarity_consistency", "severity": "error", "reason": "open_question_bare_binary_lead"})

    # 7. register_purity (warning)
    if _BOILERPLATE_PREFIX_RE.search(trimmed) or (stmt and _BOILERPLATE_PREFIX_RE.search(stmt)):
        findings.append({"rule_id": "register_purity", "severity": "warning", "reason": "boilerplate_prefix"})

    return findings


def check_judgment_craft(judgment: dict[str, Any], *, lang_hint: Optional[str] = None) -> list[dict[str, str]]:
    """Run deterministic CRAFT_CHECKED rules across a judgment dict's focus, statement, and prose fields."""
    focus = str(judgment.get("focus") or "").strip()
    statement = str(judgment.get("statement") or "").strip()
    findings = check_focus_craft(focus, lang_hint=lang_hint, statement=statement)
    for field_name in ("statement", "applies_when", "boundaries"):
        val = judgment.get(field_name)
        if isinstance(val, str) and val.strip():
            rep = _detect_typo_or_repeat(val)
            if rep:
                findings.append({"rule_id": "no_repeated_substring_or_typo", "severity": "error", "reason": f"{field_name}:{rep['reason']}"})
    return findings

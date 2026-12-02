"""Deterministic pinned-facts extraction for context compaction.

Extracts explicit retractions, cancellations, supersessions, and authoritative
revisions stated by the user or in latest readable materials (Chinese & English),
producing a deduplicated, length-bounded :class:`PinnedFactsBlock` that survives
compaction verbatim without LLM involvement.

Design invariants:
* Pure stdlib, zero LLM calls, 100% deterministic.
* Zero overhead when no retraction or revision is present (``block.is_empty`` -> ``""``).
* Hard caps on item count, per-item character length, and total block size prevent
  context-window inflation across long or repeated compactions.
* Output lines are single-line sanitized and envelope-safe so user text cannot close
  the host-owned ``<compacted-history>`` boundary.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

MAX_CONFIRMED_RULES = 12
MAX_RETRACTED_ITEMS = 12
MAX_ITEM_CHARS = 180
MAX_CLAUSE_CHARS = 800
MAX_BLOCK_CHARS = 2_400

PINNED_FACTS_HEADING = (
    "## Pinned updates & retracted facts "
    "(authoritative — do not resurrect retracted items)"
)
PINNED_FACTS_DIRECTIVE = (
    "以下已撤回内容不得作为现行规则引用；请严格以最新确认口径为准。"
    " (Retracted/superseded items below MUST NOT be cited as active rules; "
    "follow the confirmed current rules.)"
)
CONFIRMED_SECTION_HEADER = "Confirmed current rules / 现行确认口径:"
RETRACTED_SECTION_HEADER = (
    "Retracted / superseded items (DO NOT cite as active) / "
    "已撤回或已替代内容（不得作为现行规则引用）:"
)

# Material/document read tools eligible for natural-language revision extraction.
_MATERIAL_TOOLS = frozenset({"read_file", "read_file_lines"})

# Host-generated envelope prefixes that must never be re-parsed as user facts.
_HOST_ENVELOPE_PREFIXES = (
    "<compacted-history>",
    "<system-context>",
    "[Synthesis output budget]",
)

# Lines that clearly look like source code rather than natural-language prose/materials.
_CODE_LINE_RE = re.compile(
    r"(?:^\s*(?:def |class |import |from \S+ import |return |assert |const |let |var "
    r"|function |export |if __name__|@dataclass|@pytest|//|/\*|\* )|=>|===|!==|re\.compile\()"
)

# Hypothetical / interrogative guards so questions are not misclassified as retractions.
_ZH_HYPOTHETICAL_RE = re.compile(
    r"^(?:如果|假如|要是|万一|是否|能不能|可不可以|要不要|请问|为什么|为何|怎么)"
)
_ZH_INTERROGATIVE_TAIL_RE = re.compile(
    r"(?:吗|好不好|行不行|行吗|可以吗|可不可以|对不对|对吗|是不是)$"
)
_EN_HYPOTHETICAL_RE = re.compile(
    r"^(?:if|whether|what if|should we|could we|would you|can we|can you|do we|why|how)\b",
    re.IGNORECASE,
)

# Primary sentence/clause boundary splitter: keeps `?`/`？` attached to its sentence so
# question guards reliably reject interrogatives, while preserving decimals and paths/URLs.
_CLAUSE_SPLIT_RE = re.compile(
    r"(?:[\r\n]+|[。！；;]+|(?<=[？])\s*|(?<=\?)(?:\s+|$)|(?<=\S)\.(?:\s+|$)|(?<=\S)!(?:\s+|$))"
)

# Sub-clause connective splitters for natural speech joining two updates with a comma.
_ZH_CONNECTIVE_SPLIT_RE = re.compile(
    r"[，,]\s*(?=(?:另外|还有|此外|顺便(?:说一下|提一下|改一下|更正一下)?|再就是|再者|"
    r"同时(?:我们|我|团队|把|将|也|撤回|撤销|取消|放弃|不再|改为|改用|改到|改成|调整为)|"
    r"以及(?:我们|我|团队)?(?:撤回|撤销|取消|放弃|不再|把|将)))"
)
_EN_CONNECTIVE_SPLIT_RE = re.compile(
    r",\s+(?:and\s+)?(?=(?:also|additionally|furthermore|moreover|besides|separately|"
    r"in\s+addition|on\s+top\s+of\s+that|meanwhile)\b|"
    r"(?:we|i)\s+(?:also\s+|hereby\s+|officially\s+|now\s+)?"
    r"(?:retract|withdraw|rescind|revoke|cancel|drop|abandon|reverse|replace|supersede)\b)",
    re.IGNORECASE,
)

# Colloquial / discourse prefixes preceding an actual revision or retraction.
_ZH_CORRECTION_PREFIX_RE = re.compile(
    r"^(?:更正(?:一下|说明)?|纠正(?:一下)?|修正(?:一下)?|修改(?:一下)?|改一下|"
    r"调整(?:一下|一次)?|再调整(?:一下|一次)?|再改(?:一下|一次)?|"
    r"更新(?:一下|口径|说明)?|最新更新|变更(?:一下|说明)?)\s*[，,：:、]\s*(.+)$"
)
_ZH_SOFT_PREFIX_RE = re.compile(
    r"^(?:不好意思|抱歉(?:哈|啊|一下)?|对不起|补充(?:一下|说明)?|再补充(?:一下)?|"
    r"说明(?:一下)?|同步(?:一下)?|确认(?:一下)?|再确认(?:一下)?|强调(?:一下)?|"
    r"提醒(?:一下)?|顺便(?:说一下|提一下|改一下|更正一下)?|哦?对了|其实|实际上|"
    r"另外|此外|还有|再就是|再者|最后(?:补充一下|确认一下|说明一下)?|"
    r"好的|行|注意|重要)\s*[，,：:、]\s*(.+)$"
)
_ZH_BARE_CONNECTIVE_RE = re.compile(
    r"^(?:另外|此外|还有|顺便|其实|实际上|而且|并且|同时|再者)\s*(.+)$"
)
_ZH_SPEAKER_PREFIX_RE = re.compile(
    r"^(?:我们|我|本人|团队|这边|产品组|项目组|官方|公司)\s*"
    r"(?:这边|这里|刚才|刚|已经?|现已|现在|特此|决定|正式|明确|统一)?\s*"
    r"(?=(?:撤回|撤销|收回|取消|废止|废弃|作废|推翻|放弃|不再|停止使用|停用|把|将|从|由))"
)
_EN_CORRECTION_PREFIX_RE = re.compile(
    r"^(?:correction|quick\s+correction|revised|revision|change\s+of\s+plan|"
    r"update|quick\s+update)\s*[:,]\s*(.+)$",
    re.IGNORECASE,
)
_EN_SOFT_PREFIX_RE = re.compile(
    r"^(?:actually|sorry|apologies|note|please\s+note|fyi|by\s+the\s+way|btw|"
    r"also|additionally|furthermore|moreover|besides|separately|in\s+addition|"
    r"one\s+more\s+thing|to\s+clarify|clarification|wait)\s*[:,]\s*(.+)$",
    re.IGNORECASE,
)
_EN_BARE_CONNECTIVE_RE = re.compile(
    r"^(?:also|and\s+also|additionally|furthermore|moreover|besides|and)\s+(.+)$",
    re.IGNORECASE,
)

# ── Chinese paired change patterns (old -> new) ──────────────────────────────

# Pattern 1: "[主体]原定/原计划/此前定在/之前定在 <OLD> [，,] [现/现在/已/统一/全部/最终]? 改为/改到/改成/调整为/变更为/替换为/改用 <NEW>"
_ZH_PAIRED_ORIG_RE = re.compile(
    r"^(?P<subject>[^，,：:]{0,24}?)"
    r"(?:原定于?|原计划(?:在|于)?|原本(?:定在|定于|安排在|是)?|此前(?:定在|定于|约定|规定|安排)?|之前(?:定在|定于|说的|安排)?|原来(?:定在|定于|是)?)"
    r"\s*(?P<old>.+?)\s*"
    r"(?:[，,、]?\s*(?:现|现在|目前已?|已|统一|最终|正式)?\s*)"
    r"(?:改为|改到|改成|改至|改在|调整为|调整到|调整至|变更为|变为|替换为|更换为|改用|换为|换成|定在|定为)\s*"
    r"(?P<new>.+)$"
)

# Pattern 1b: "[主体] 不再是/不再为/不再采用/不再使用/不再按/不再走/不是 <OLD> [，,|而是] [而是/现/现在/已/统一/最终]? 改为/改成/改到/改用/调整为/定为 <NEW>"
_ZH_PAIRED_NO_LONGER_RE = re.compile(
    r"^(?P<subject>[^，,：:]{0,24}?)"
    r"(?:不再是|不再为|不再定为|不再定在|不再采用|不再使用|不再执行|不再沿用|不再按|不再走|不采用|不使用|不用|不是)\s*"
    r"(?P<old>.+?)\s*(?:[，,]\s*|而是\s*)"
    r"(?:(?:而是|现|现在|目前已?|已|统一|全部|后续|最终|正式|直接|请)?\s*)"
    r"(?:改为|改到|改成|改至|改在|改用|改按|改由|调整为|调整到|调整至|变更为|变为|替换为|更换为|换成|换为|定在|定为|统一为|统一采用|统一使用)\s*"
    r"(?P<new>.+)$"
)

# Pattern 2: "[把/将]? [主体] 从/由 <OLD> 改为/调整为/变更为/改到/改成/替换为/定为 <NEW>"
_ZH_PAIRED_FROM_TO_RE = re.compile(
    r"^(?:(?:把|将)\s*)?(?P<subject>[^，,：:]{0,24}?)"
    r"(?:从|由)\s*(?P<old>.+?)\s*"
    r"(?:[，,]?\s*(?:现|现在|目前已?|已|统一|最终|正式)?\s*)"
    r"(?:改为|改到|改成|改至|改在|调整为|调整到|调整至|变更为|变为|替换为|更换为|换成|换为|迁至|移至|下调为|下调至|上调为|上调至|定为|定在)\s*"
    r"(?P<new>.+)$"
)

# Pattern 3: "[我们]? 不再采用/.../放弃/取消/撤回/废止/作废 <OLD> [，,|并] 改为/改用/改到/统一采用/现采用/以 <NEW> [为准]?"
_ZH_PAIRED_DROP_USE_RE = re.compile(
    r"^(?:(?:(?:我|我们|本人|团队|官方|产品组|项目组)\s*)?(?:已|现已|决定|正式|明确|直接)?\s*)?"
    r"(?:不再采用|不再使用|不再执行|不再沿用|放弃|取消|撤回|撤销|收回|废止|废弃|作废|推翻|停止使用|停止执行|停用)\s*"
    r"(?P<old>.+?)\s*(?:[，,]\s*|并\s*)"
    r"(?:(?:现|现在|统一|全部|后续|最终|正式|直接|请)?\s*)"
    r"(?:改为|改用|改到|改成|改按|改由|统一使用|统一采用|统一为|换成|换为|替换为|更换为|调整为|调整到|调整至|变更为|定为|定在|采用|使用|以)\s*"
    r"(?P<new>.+)$"
)

# Pattern 4: "[把/将]? <OLD> (已)?(撤回|取消|废止|作废|不再采用|不再适用)[，,|并] (现|现在|后续|最终)?(改为|改用|改到|调整为|定为|以...为准) <NEW>"
_ZH_PAIRED_SUFFIX_RE = re.compile(
    r"^(?:(?:把|将)\s*)?(?P<old>.+?)\s*(?:已经?|现已|正式)?(?:撤回|撤销|收回|取消|废止|废弃|作废|失效|推翻|不再采用|不再适用|不再执行|不再有效)\s*"
    r"(?:[，,]\s*|并\s*)(?:(?:现|现在|后续|统一|最终|全部|正式|请)?\s*)"
    r"(?:改为|改用|改到|改成|调整为|调整到|调整至|变更为|替换为|统一为|定为|定在|以)\s*(?P<new>.+)$"
)

# Explicit-correction-only single-sided patterns (activated only after an explicit
# correction marker like "更正一下，" / "修正：" to avoid catching ordinary prose/edit tasks).
_ZH_CORRECTION_CHANGE_TO_RE = re.compile(
    r"^(?:(?:把|将)\s*)?(?P<subject>[^，,：:]{1,24}?)\s*"
    r"(?:现|现在|目前已?|已|统一|最终|正式)?\s*"
    r"(?:改为|改到|改成|改至|改在|改用|调整为|调整到|调整至|变更为|定为|定在|统一为)\s*"
    r"(?P<new>.+)$"
)
_ZH_CORRECTION_NO_LONGER_RE = re.compile(
    r"^(?P<subject>[^，,：:]{1,24}?)(?:不再是|不再为|不再定为|不再定在)\s*(?P<old>.+)$"
)

# ── Chinese standalone retraction & authoritative confirmation patterns ──────

_ZH_RETRACT_PREFIX_RE = re.compile(
    r"^(?:(?:我|我们|本人|团队|最新通知|更新)?\s*(?:决定|正式|明确|现|现在|特此|已经?)?\s*)?"
    r"(?P<verb>撤回|撤销|收回|取消|废止|废弃|作废|推翻|不再采用|不再使用|不再适用|不再执行|不再沿用|不再有效|停止执行|停用)"
    r"\s*(?P<item>.+)$"
)

_ZH_RETRACT_SUFFIX_RE = re.compile(
    r"^(?P<item>.+?)\s*(?:已经?|现已|均已|全部|正式|予以|明确)?\s*"
    r"(?P<verb>撤回|撤销|取消|废止|废弃|作废|失效|不再采用|不再使用|不再适用|不再执行|不再沿用|不再有效|收回|推翻)"
    r"(?:\s*[，,]\s*(?:请勿|不要|切勿|不得).*)?$"
)

_ZH_RETRACT_DO_NOT_RE = re.compile(
    r"^(?:请勿|不要|切勿|不得|别再?)\s*(?:再)?(?:采用|使用|执行|沿用|引用|按)\s*"
    r"(?P<item>(?:此前|之前|原先|原定|旧版|旧的|刚才|上轮|上一轮|上述|原有).+)$"
)

_ZH_CONFIRMED_AS_OF_RE = re.compile(
    r"^(?P<clause>(?=.*为准).*(?:最终|全部|统一|一律|后续|均)?以\s*[^以\s][^以。；;]{0,120}?为准.*)$"
)

_ZH_CONFIRMED_PREFIX_RE = re.compile(
    r"^(?:最新口径|现行口径|最新确认|现行规则|最终口径|最终决定|口径统一为|统一口径为)\s*[：:]?\s*(?P<rule>.+)$"
)

# ── English paired change patterns (old -> new) ──────────────────────────────

# Pattern 1: "<OLD> (is|was|has been|have been) (superseded|replaced) by <NEW>"
_EN_SUPERSEDED_BY_RE = re.compile(
    r"^(?P<old>.+?)\s+(?:is|was|are|were|has\s+been|have\s+been)\s+"
    r"(?:superseded|replaced|overridden)\s+by\s+(?P<new>.+)$",
    re.IGNORECASE,
)

# Pattern 2: "replace(d)? <OLD> with <NEW>" / "supersede(d|s)? <OLD> with <NEW>"
_EN_REPLACE_WITH_RE = re.compile(
    r"^(?:(?:we|i)\s+(?:have\s+)?)?(?:replaced?|supersed(?:ed|es|e))\s+"
    r"(?P<old>.+?)\s+with\s+(?P<new>.+)$",
    re.IGNORECASE,
)

# Pattern 3: "[subject] changed/moved/rescheduled/updated/shifted [obj]? from <OLD> to <NEW>"
_EN_CHANGED_FROM_TO_RE = re.compile(
    r"^(?P<subject>[^,.;:?!]{0,60}?)\b(?:was\s+|were\s+|has\s+been\s+|have\s+been\s+|is\s+)?"
    r"(?:changed|moved|rescheduled|updated|shifted|revised|switched)\s+"
    r"(?:(?P<obj>[^,.;:?!]{1,40}?)\s+)?"
    r"from\s+(?P<old>[^.;:?!]{1,160}?)\s+to\s+(?P<new>.+)$",
    re.IGNORECASE,
)

# Pattern 3b: "<subject> is/are no longer <OLD>, change/switch/update/set [it] to <NEW>"
_EN_NO_LONGER_CHANGE_TO_RE = re.compile(
    r"^(?P<subject>[^,.;:?!]{1,60}?)\s+(?:is|are|was|were)\s+no\s+longer\s+"
    r"(?P<old>[^.;:?!]{1,160}?)\s*"
    r"(?:,\s*|\s+and\s+|\s*[-—–]\s*)"
    r"(?:(?:it\s+(?:is|has\s+been)\s+|we\s+(?:are|have|will)\s+|please\s+|now\s+)?"
    r"(?:change(?:d|ing)?|switch(?:ed|ing)?|update(?:d|ing)?|adjust(?:ed|ing)?|"
    r"revise(?:d|ing)?|move(?:d|ing)?|set(?:ting)?|reset(?:ting)?)\s+(?:it\s+|this\s+)?to\s+|"
    r"now\s+(?:set\s+to\s+|use\s+|using\s+)?|"
    r"instead\s+(?:use|using|set\s+(?:it\s+)?to|it\s+is|we\s+(?:will\s+)?use)\s+)"
    r"(?P<new>.+)$",
    re.IGNORECASE,
)

# Pattern 3c: "[we/I]? retract/withdraw/cancel/drop <OLD>[,] and instead / change to <NEW>"
_EN_RETRACT_INSTEAD_RE = re.compile(
    r"^(?:(?:i|we)\s+(?:hereby\s+|officially\s+|now\s+|have\s+|also\s+)*)?"
    r"(?:retract(?:ed|ing)?|withdraw(?:n|ing)?|rescind(?:ed)?|revoke(?:d)?|"
    r"cancel(?:led|ed)?|drop(?:ped)?|abandon(?:ed)?|reverse(?:d)?)\s+"
    r"(?P<old>.+?)\s*"
    r"(?:,\s*(?:and\s+)?|\s+and\s+)"
    r"(?:instead\s+(?:(?:we|i)\s+(?:will\s+|must\s+|should\s+)?|please\s+)?|"
    r"(?:(?:we|i)\s+(?:will\s+|must\s+|now\s+)?)?(?:change(?:d)?|switch(?:ed)?|update(?:d)?|move(?:d)?|set)\s+(?:it\s+)?to\s+|"
    r"now\s+(?:require|support|use|adopt|go\s+with)\s+)"
    r"(?P<new>.+)$",
    re.IGNORECASE,
)

# Pattern 4: "originally/previously <OLD>, (now|updated to|changed to|moved to) <NEW>"
_EN_ORIG_NOW_RE = re.compile(
    r"^(?:originally|previously)\s+(?P<old>.+?)\s*,\s*"
    r"(?:now\s+(?:changed\s+to\s+|moved\s+to\s+|set\s+to\s+)?|updated\s+to\s+|changed\s+to\s+|moved\s+to\s+|replaced\s+by\s+)"
    r"(?P<new>.+)$",
    re.IGNORECASE,
)

# Pattern 5a: "instead of <OLD>, <NEW>"
_EN_INSTEAD_LEAD_RE = re.compile(
    r"^(?:instead\s+of|rather\s+than)\s+(?P<old>.+?)\s*,\s*(?P<new>.+)$",
    re.IGNORECASE,
)

# Pattern 5b: "<NEW> instead of <OLD>"
_EN_INSTEAD_MID_RE = re.compile(
    r"^(?P<new>.+?)\s+instead\s+of\s+(?P<old>.+)$",
    re.IGNORECASE,
)

# Explicit-correction-only English patterns (activated only after "correction:" / "update:" etc.)
_EN_CORRECTION_CHANGE_TO_RE = re.compile(
    r"^(?:(?:we|i)\s+(?:have\s+)?)?(?P<subject>[^,;:]{1,40}?)\s+"
    r"(?:(?:is|was|has\s+been)\s+)?(?:now\s+)?"
    r"(?:changed|updated|revised|switched|moved|adjusted|set)\s+to\s+(?P<new>.+)$",
    re.IGNORECASE,
)
_EN_CORRECTION_NO_LONGER_RE = re.compile(
    r"^(?P<subject>[^,;:]{1,40}?)\s+(?:is|are|was|were)\s+no\s+longer\s+(?P<old>.+)$",
    re.IGNORECASE,
)

# ── English standalone retraction & authoritative confirmation patterns ──────

_EN_RETRACT_VERB_RE = re.compile(
    r"^(?:(?:i|we)\s+(?:hereby\s+|officially\s+|now\s+|have\s+)?)?"
    r"(?P<verb>retract(?:ed|ing)?|withdraw(?:n|ing)?|rescind(?:ed)?|revoke(?:d)?|"
    r"cancel(?:led|ed)?|void(?:ed)?|invalidate(?:d)?|disregard|drop(?:ped)?|"
    r"supersede(?:d)?)\s+(?P<item>.+)$",
    re.IGNORECASE,
)

_EN_RETRACT_PASSIVE_RE = re.compile(
    r"^(?P<item>.+?)\s+(?:is|was|are|were|has\s+been|have\s+been)\s+"
    r"(?:now\s+|officially\s+|hereby\s+)?(?P<verb>retracted|superseded|replaced|"
    r"cancelled|canceled|revoked|rescinded|withdrawn|voided|void|invalidated|obsolete|deprecated)\b.*$",
    re.IGNORECASE,
)

_EN_NO_LONGER_RE = re.compile(
    r"^(?P<item>.+?)\s+no\s+longer\s+(?:applies|apply|valid|holds|hold|in\s+effect|active|used|adopted)\b.*$",
    re.IGNORECASE,
)

_EN_DO_NOT_USE_RE = re.compile(
    r"^(?:do\s+not|don't|never|stop)\s+(?:use|using|apply|applying|follow|following|cite|citing|reference|referencing)\s+"
    r"(?P<item>(?:the\s+)?(?:earlier|previous|old|prior|former|original|retracted|superseded|cancelled|canceled).+)$",
    re.IGNORECASE,
)

_EN_CONFIRMED_PREFIX_RE = re.compile(
    r"^(?:going\s+forward|effective\s+immediately|authoritative\s+rule|final\s+decision|"
    r"latest\s+rule|confirmed\s+rule|confirmed|official\s+rule)\s*[:,]?\s*(?P<rule>.+)$",
    re.IGNORECASE,
)

_EN_TAKES_PRECEDENCE_RE = re.compile(
    r"^(?P<clause>.+?\s+(?:takes\s+precedence|is\s+authoritative|is\s+now\s+the\s+(?:final|official|active)\s+\w+).*)$",
    re.IGNORECASE,
)


def _collapse_ws(text: str) -> str:
    return " ".join(str(text or "").split())


def _sanitize_line(text: str) -> str:
    """Keep every pinned entry on one physical line and safe inside `<compacted-history>`."""
    cleaned = re.sub(r"[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]+", " ", str(text or ""))
    cleaned = _collapse_ws(cleaned)
    # Neutralize any attempt to inject/close the host-owned compaction envelope.
    cleaned = re.sub(r"(?i)</?\s*compacted-history\s*>", "[compacted-history]", cleaned)
    cleaned = cleaned.replace("<", "‹").replace(">", "›")
    return cleaned.strip(" \t,;，；。.")


def _clip_item(text: str, max_chars: int = MAX_ITEM_CHARS) -> tuple[str, bool]:
    cleaned = _sanitize_line(text)
    if not cleaned:
        return "", False
    if len(cleaned) <= max_chars:
        return cleaned, False
    budget = max(8, max_chars - 1)
    return cleaned[:budget].rstrip() + "…", True


def _norm_key(text: str) -> str:
    cleaned = _sanitize_line(text).lower()
    cleaned = re.sub(r"[\s，,。.;；:：!！?？'\"“”‘’()（）\[\]【】]+", "", cleaned)
    return cleaned


def _core_phrase(text: str) -> str:
    cleaned = _sanitize_line(text)
    # Strip leading framing tokens to get a comparable core for contradiction pruning.
    cleaned = re.sub(
        r"^(?:原定于?|原计划(?:在|于)?|原本|此前|之前|原来|不再是|不再为|不再采用|不再使用|"
        r"改为|改到|改成|改用|调整为|变更为|替换为|定为|"
        r"撤回|撤销|取消|废止|作废|收回|the\s+|a\s+|an\s+|use\s+|using\s+|to\s+)",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip(" ：:，,'\"“”‘’")
    cleaned = re.sub(
        r"(?:的(?:决定|口径|方案|建议|提议|安排|规则|政策|策略|约定|限制))$",
        "",
        cleaned,
    ).strip(" ：:，,'\"“”‘’")
    return _norm_key(cleaned)


def _is_hypothetical_or_question(clause: str) -> bool:
    stripped = clause.strip()
    if not stripped:
        return True
    if stripped.endswith(("?", "？")):
        return True
    if _ZH_HYPOTHETICAL_RE.match(stripped) or _EN_HYPOTHETICAL_RE.match(stripped):
        return True
    if _ZH_INTERROGATIVE_TAIL_RE.search(stripped.rstrip("。！!.,;；")):
        return True
    return False


def _split_clauses(text: str) -> list[str]:
    """Split text into sentences and natural-speech sub-clauses while preserving question guards."""
    clauses: list[str] = []
    for raw_sentence in _CLAUSE_SPLIT_RE.split(text):
        sentence = raw_sentence.strip()
        if not sentence:
            continue
        # Reject hypothetical/interrogative whole sentences before splitting on connectives
        # (e.g. "如果定价不再是 299，改为 199，另外取消飞书会怎样？").
        if _is_hypothetical_or_question(sentence):
            continue
        sub_clauses: list[str] = []
        for zh_part in _ZH_CONNECTIVE_SPLIT_RE.split(sentence):
            for en_part in _EN_CONNECTIVE_SPLIT_RE.split(zh_part):
                part = en_part.strip()
                if part:
                    sub_clauses.append(part)
        clauses.extend(sub_clauses)
    return clauses


def _strip_discourse_prefixes(text: str) -> tuple[str, bool]:
    """Iteratively strip leading colloquial/connective prefixes.

    Returns ``(stripped_text, had_explicit_correction_prefix)``.
    """
    current = text.strip(" \t,;，；。.")
    had_correction = False
    for _ in range(4):
        changed = False
        m = _ZH_CORRECTION_PREFIX_RE.match(current) or _EN_CORRECTION_PREFIX_RE.match(current)
        if m:
            candidate = m.group(1).strip(" \t,;，；。.")
            if candidate and candidate != current:
                current = candidate
                had_correction = True
                changed = True
                continue
        m = (
            _ZH_SOFT_PREFIX_RE.match(current)
            or _EN_SOFT_PREFIX_RE.match(current)
            or _ZH_BARE_CONNECTIVE_RE.match(current)
            or _EN_BARE_CONNECTIVE_RE.match(current)
        )
        if m:
            candidate = m.group(1).strip(" \t,;，；。.")
            if candidate and candidate != current:
                current = candidate
                changed = True
                continue
        m_speaker = _ZH_SPEAKER_PREFIX_RE.match(current)
        if m_speaker:
            candidate = current[m_speaker.end():].strip(" \t,;，；。.")
            if candidate and candidate != current:
                current = candidate
                changed = True
                continue
        if not changed:
            break
    return current, had_correction


def _strip_subject_prefix(subject: str) -> str:
    s = subject.strip(" ，,：:、")
    s = re.sub(r"^(?:把|将|关于|针对|对于|我们|我)\s*", "", s).strip(" ，,：:、")
    # Discard overly generic or empty subjects.
    if s in {"", "这个", "那个", "它", "时间", "方案", "规则", "it", "this", "that", "we", "i"}:
        return ""
    return s


def _with_subject(subject: str, value: str) -> str:
    subj = _strip_subject_prefix(subject)
    val = value.strip(" ，,：:、")
    if not subj or subj.lower() in val.lower():
        return val
    return f"{subj}: {val}" if subj.isascii() and val.isascii() else f"{subj}：{val}"


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                text = part.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text)
        return "\n".join(parts)
    return ""


def _tool_material_text(msg: dict[str, Any], allowed_call_ids: set[str]) -> str:
    """Extract prose material text only from safe document-read tool receipts."""
    call_id = msg.get("tool_call_id")
    if allowed_call_ids and (not isinstance(call_id, str) or call_id not in allowed_call_ids):
        return ""
    display = msg.get("_display")
    if isinstance(display, dict):
        status = display.get("tool_status")
        if status is not None and status != "ok":
            return ""
    raw = msg.get("content")
    if not isinstance(raw, str) or not raw.strip():
        return ""
    text = raw
    stripped = raw.lstrip()
    if stripped.startswith("{"):
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            # Ignore shell receipts, error payloads, or structured non-document objects.
            if "exit_code" in parsed or "error" in parsed:
                return ""
            extracted = parsed.get("content") or parsed.get("text")
            if not isinstance(extracted, str):
                return ""
            text = extracted
    # Drop lines that look like source code.
    prose_lines = [
        line for line in text.splitlines()
        if line.strip() and not _CODE_LINE_RE.search(line)
    ]
    return "\n".join(prose_lines)


def _material_call_ids(messages: Sequence[dict[str, Any]]) -> set[str]:
    """Identify tool_call ids belonging to document-read tools in the span."""
    ids: set[str] = set()
    for msg in messages:
        if msg.get("role") != "assistant":
            continue
        for tc in msg.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            cid = tc.get("id")
            fn = tc.get("function") or {}
            name = fn.get("name") if isinstance(fn, dict) else ""
            if isinstance(cid, str) and cid and isinstance(name, str) and name.lower() in _MATERIAL_TOOLS:
                ids.add(cid)
    return ids


def _extract_from_clause(clause: str) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Extract ``(confirmed_pairs, retracted_pairs)`` from one normalized clause.

    Each pair is ``(display_text, core_key)``.
    """
    text = _collapse_ws(clause).strip(" \t,;，；。.")
    if not text or len(text) < 4 or len(text) > MAX_CLAUSE_CHARS or _is_hypothetical_or_question(text):
        return [], []
    if _CODE_LINE_RE.search(text):
        return [], []

    # Keep authoritative confirmation headers ("最新口径：...", "Final decision: ...") intact.
    if _ZH_CONFIRMED_PREFIX_RE.match(text) or _EN_CONFIRMED_PREFIX_RE.match(text):
        confirmed, retracted = _match_clause_patterns(text, allow_correction_only=False)
        if confirmed or retracted:
            return confirmed, retracted

    # Strip colloquial/discourse prefixes first so subject/old captures stay clean
    # (e.g. "更正一下，", "另外我们", "actually, ", "correction: ").
    stripped, had_correction = _strip_discourse_prefixes(text)
    if stripped and stripped != text:
        if _is_hypothetical_or_question(stripped):
            return [], []
        if len(stripped) >= 4:
            confirmed, retracted = _match_clause_patterns(
                stripped, allow_correction_only=had_correction
            )
            if confirmed or retracted:
                return confirmed, retracted

    confirmed, retracted = _match_clause_patterns(text, allow_correction_only=False)
    if confirmed or retracted:
        return confirmed, retracted

    # Handle arbitrary short framing prefixes like "最新纪要：原定周六的线下沙龙已取消，改为周日线上直播".
    colon_match = re.match(r"^[^：:]{1,20}[：:]\s*(.+)$", text)
    if colon_match:
        remainder = colon_match.group(1).strip(" \t,;，；。.")
        if remainder and len(remainder) >= 4 and not _is_hypothetical_or_question(remainder):
            rem_stripped, rem_corr = _strip_discourse_prefixes(remainder)
            if rem_stripped and rem_stripped != remainder:
                if _is_hypothetical_or_question(rem_stripped):
                    return [], []
                if len(rem_stripped) >= 4:
                    confirmed, retracted = _match_clause_patterns(
                        rem_stripped, allow_correction_only=rem_corr
                    )
                    if confirmed or retracted:
                        return confirmed, retracted
            return _match_clause_patterns(remainder, allow_correction_only=False)
    return [], []


def _match_clause_patterns(
    text: str,
    *,
    allow_correction_only: bool = False,
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    confirmed: list[tuple[str, str]] = []
    retracted: list[tuple[str, str]] = []

    # ── 1. Chinese paired replacements (highest precision) ───────────────────
    for pattern in (_ZH_PAIRED_ORIG_RE, _ZH_PAIRED_NO_LONGER_RE, _ZH_PAIRED_FROM_TO_RE):
        m = pattern.match(text)
        if m:
            subj = m.group("subject")
            old = m.group("old").strip(" ，,：:、")
            new = m.group("new").strip(" ，,：:、")
            if old and new and _norm_key(old) != _norm_key(new):
                old_disp = _with_subject(subj, f"原定{old}" if not old.startswith("原") else old)
                new_disp = _with_subject(subj, f"改为{new}" if not new.startswith(("改", "以")) else new)
                retracted.append((old_disp, _core_phrase(old)))
                confirmed.append((new_disp, _core_phrase(new)))
                return confirmed, retracted

    for pattern in (_ZH_PAIRED_DROP_USE_RE, _ZH_PAIRED_SUFFIX_RE):
        m = pattern.match(text)
        if m:
            old = m.group("old").strip(" ，,：:、")
            new = m.group("new").strip(" ，,：:、")
            if old and new and _norm_key(old) != _norm_key(new):
                retracted.append((old, _core_phrase(old)))
                new_disp = new if new.endswith("为准") or new.startswith(("改", "以")) else f"改为{new}"
                confirmed.append((new_disp, _core_phrase(new)))
                return confirmed, retracted

    # ── 2. English paired replacements ───────────────────────────────────────
    m = _EN_SUPERSEDED_BY_RE.match(text) or _EN_REPLACE_WITH_RE.match(text)
    if m:
        old = m.group("old").strip(" ,;:")
        new = m.group("new").strip(" ,;:")
        if old and new and _norm_key(old) != _norm_key(new):
            retracted.append((old, _core_phrase(old)))
            confirmed.append((new, _core_phrase(new)))
            return confirmed, retracted

    m = _EN_NO_LONGER_CHANGE_TO_RE.match(text)
    if m:
        subj = m.group("subject").strip(" ,;:")
        old = m.group("old").strip(" ,;:")
        new = m.group("new").strip(" ,;:")
        if old and new and _norm_key(old) != _norm_key(new):
            retracted.append((_with_subject(subj, old), _core_phrase(old)))
            confirmed.append((_with_subject(subj, new), _core_phrase(new)))
            return confirmed, retracted

    m = _EN_RETRACT_INSTEAD_RE.match(text)
    if m:
        old = m.group("old").strip(" ,;:")
        new = m.group("new").strip(" ,;:")
        if old and new and _norm_key(old) != _norm_key(new):
            retracted.append((old, _core_phrase(old)))
            confirmed.append((new, _core_phrase(new)))
            return confirmed, retracted

    m = _EN_CHANGED_FROM_TO_RE.match(text)
    if m:
        raw_subj = (m.group("subject") or "").strip(" ,;:")
        raw_obj = (m.group("obj") or "").strip(" ,;:")
        subj = raw_obj if (_strip_subject_prefix(raw_subj) == "" and raw_obj) else raw_subj
        old = m.group("old").strip(" ,;:")
        new = m.group("new").strip(" ,;:")
        if old and new and _norm_key(old) != _norm_key(new):
            retracted.append((_with_subject(subj, old), _core_phrase(old)))
            confirmed.append((_with_subject(subj, new), _core_phrase(new)))
            return confirmed, retracted

    m = _EN_ORIG_NOW_RE.match(text)
    if m:
        old = m.group("old").strip(" ,;:")
        new = m.group("new").strip(" ,;:")
        if old and new and _norm_key(old) != _norm_key(new):
            retracted.append((old, _core_phrase(old)))
            confirmed.append((new, _core_phrase(new)))
            return confirmed, retracted

    m = _EN_INSTEAD_LEAD_RE.match(text) or _EN_INSTEAD_MID_RE.match(text)
    if m:
        old = m.group("old").strip(" ,;:")
        new = m.group("new").strip(" ,;:")
        if old and new and _norm_key(old) != _norm_key(new):
            retracted.append((old, _core_phrase(old)))
            confirmed.append((new, _core_phrase(new)))
            return confirmed, retracted

    # ── 3. Standalone Chinese retractions & authoritative rules ──────────────
    m = _ZH_RETRACT_PREFIX_RE.match(text)
    if m:
        item = m.group("item").strip(" ，,：:、")
        verb = m.group("verb")
        if len(item) >= 2:
            retracted.append((f"{verb}：{item}", _core_phrase(item)))
            return confirmed, retracted

    m = _ZH_RETRACT_SUFFIX_RE.match(text)
    if m:
        item = m.group("item").strip(" ，,：:、")
        verb = m.group("verb")
        if len(item) >= 2:
            retracted.append((f"{item}（{verb}）", _core_phrase(item)))
            return confirmed, retracted

    m = _ZH_RETRACT_DO_NOT_RE.match(text)
    if m:
        item = m.group("item").strip(" ，,：:、")
        if len(item) >= 3:
            retracted.append((f"不再采用：{item}", _core_phrase(item)))
            return confirmed, retracted

    m = _ZH_CONFIRMED_AS_OF_RE.match(text) if "为准" in text else None
    if m:
        clause_val = m.group("clause").strip(" ，,：:、")
        if len(clause_val) >= 4:
            confirmed.append((clause_val, _core_phrase(clause_val)))
            return confirmed, retracted

    m = _ZH_CONFIRMED_PREFIX_RE.match(text)
    if m:
        rule = m.group("rule").strip(" ，,：:、")
        if len(rule) >= 2:
            confirmed.append((rule, _core_phrase(rule)))
            return confirmed, retracted

    # ── 4. Standalone English retractions & authoritative rules ──────────────
    m = _EN_RETRACT_PASSIVE_RE.match(text)
    if m:
        item = m.group("item").strip(" ,;:")
        verb = m.group("verb").lower()
        if len(item) >= 3:
            retracted.append((f"{item} ({verb})", _core_phrase(item)))
            return confirmed, retracted

    m = _EN_NO_LONGER_RE.match(text)
    if m:
        item = m.group("item").strip(" ,;:")
        if len(item) >= 3:
            retracted.append((f"{item} (no longer applies)", _core_phrase(item)))
            return confirmed, retracted

    m = _EN_RETRACT_VERB_RE.match(text)
    if m:
        item = m.group("item").strip(" ,;:")
        verb = m.group("verb").lower()
        if len(item) >= 3:
            retracted.append((f"{verb}: {item}", _core_phrase(item)))
            return confirmed, retracted

    m = _EN_DO_NOT_USE_RE.match(text)
    if m:
        item = m.group("item").strip(" ,;:")
        if len(item) >= 4:
            retracted.append((f"do not use: {item}", _core_phrase(item)))
            return confirmed, retracted

    m = _EN_CONFIRMED_PREFIX_RE.match(text)
    if m:
        rule = m.group("rule").strip(" ,;:")
        if len(rule) >= 3:
            confirmed.append((rule, _core_phrase(rule)))
            return confirmed, retracted

    m = _EN_TAKES_PRECEDENCE_RE.match(text)
    if m:
        clause_val = m.group("clause").strip(" ,;:")
        if len(clause_val) >= 5:
            confirmed.append((clause_val, _core_phrase(clause_val)))
            return confirmed, retracted

    # ── 5. Explicit-correction single-sided patterns (high-precision gated) ──
    if allow_correction_only:
        m = _ZH_CORRECTION_CHANGE_TO_RE.match(text)
        if m:
            subj = m.group("subject")
            new = m.group("new").strip(" ，,：:、")
            if new:
                new_disp = _with_subject(subj, f"改为{new}" if not new.startswith(("改", "以")) else new)
                confirmed.append((new_disp, _core_phrase(new)))
                return confirmed, retracted

        m = _ZH_CORRECTION_NO_LONGER_RE.match(text)
        if m:
            subj = m.group("subject")
            old = m.group("old").strip(" ，,：:、")
            if old:
                old_disp = _with_subject(subj, f"原定{old}" if not old.startswith("原") else old)
                retracted.append((old_disp, _core_phrase(old)))
                return confirmed, retracted

        m = _EN_CORRECTION_CHANGE_TO_RE.match(text)
        if m:
            subj = m.group("subject").strip(" ,;:")
            new = m.group("new").strip(" ,;:")
            if new:
                confirmed.append((_with_subject(subj, new), _core_phrase(new)))
                return confirmed, retracted

        m = _EN_CORRECTION_NO_LONGER_RE.match(text)
        if m:
            subj = m.group("subject").strip(" ,;:")
            old = m.group("old").strip(" ,;:")
            if old:
                retracted.append((_with_subject(subj, old), _core_phrase(old)))
                return confirmed, retracted

    return confirmed, retracted


@dataclass
class PinnedFactsBlock:
    """Bounded, deduplicated record of confirmed revisions and retracted items."""

    confirmed_rules: list[str] = field(default_factory=list)
    retracted_items: list[str] = field(default_factory=list)
    truncated: bool = False

    @property
    def is_empty(self) -> bool:
        return not self.confirmed_rules and not self.retracted_items

    def __bool__(self) -> bool:
        return not self.is_empty

    def as_dict(self) -> dict[str, Any]:
        return {
            "confirmed_rules": list(self.confirmed_rules),
            "retracted_items": list(self.retracted_items),
            "truncated": bool(self.truncated),
        }

    @classmethod
    def from_dict(cls, raw: Any) -> Optional["PinnedFactsBlock"]:
        if isinstance(raw, cls):
            return raw if not raw.is_empty else None
        if not isinstance(raw, dict):
            return None
        raw_confirmed = raw.get("confirmed_rules")
        raw_retracted = raw.get("retracted_items")
        if not isinstance(raw_confirmed, list) and not isinstance(raw_retracted, list):
            return None
        confirmed = [str(item) for item in (raw_confirmed or []) if isinstance(item, str) and item.strip()]
        retracted = [str(item) for item in (raw_retracted or []) if isinstance(item, str) and item.strip()]
        block = _bound_block(
            confirmed,
            retracted,
            already_truncated=bool(raw.get("truncated", False)),
        )
        return block if not block.is_empty else None

    def render(self, *, max_chars: int = MAX_BLOCK_CHARS) -> str:
        """Render the structured pinned block, or ``""`` when empty (zero overhead)."""
        if self.is_empty:
            return ""
        lines: list[str] = [
            PINNED_FACTS_HEADING,
            PINNED_FACTS_DIRECTIVE,
        ]
        if self.confirmed_rules:
            lines.append(CONFIRMED_SECTION_HEADER)
            lines.extend(f"- {_sanitize_line(rule)}" for rule in self.confirmed_rules)
        if self.retracted_items:
            lines.append(RETRACTED_SECTION_HEADER)
            lines.extend(f"- {_sanitize_line(item)}" for item in self.retracted_items)
        truncated_note = "(older or overly long pinned entries truncated to bound context size)"
        if self.truncated:
            lines.append(truncated_note)
        rendered = "\n".join(lines)
        if len(rendered) <= max_chars:
            return rendered
        # Hard byte/char ceiling fallback: trim from oldest entries while preserving directive.
        confirmed = list(self.confirmed_rules)
        retracted = list(self.retracted_items)
        while confirmed or retracted:
            candidate_lines = [PINNED_FACTS_HEADING, PINNED_FACTS_DIRECTIVE]
            if confirmed:
                candidate_lines.append(CONFIRMED_SECTION_HEADER)
                candidate_lines.extend(f"- {_sanitize_line(rule)}" for rule in confirmed)
            if retracted:
                candidate_lines.append(RETRACTED_SECTION_HEADER)
                candidate_lines.extend(f"- {_sanitize_line(item)}" for item in retracted)
            candidate_lines.append(truncated_note)
            candidate = "\n".join(candidate_lines)
            if len(candidate) <= max_chars:
                return candidate
            if len(confirmed) >= len(retracted) and confirmed:
                confirmed.pop(0)
            elif retracted:
                retracted.pop(0)
            else:
                break
        # Extreme tiny ceiling: hard-clip safely.
        return rendered[: max(0, max_chars - 1)].rstrip() + ("…" if max_chars > 0 else "")


def _dedupe_and_cap(
    items: Sequence[str],
    *,
    max_items: int,
    max_item_chars: int,
) -> tuple[list[str], bool]:
    """Deduplicate preserving newest occurrence order, clip long lines, and cap count."""
    truncated = False
    ordered: list[tuple[str, str]] = []
    seen_index: dict[str, int] = {}
    for raw in items:
        clipped, was_clipped = _clip_item(raw, max_chars=max_item_chars)
        if was_clipped:
            truncated = True
        if not clipped:
            continue
        key = _norm_key(clipped)
        if not key:
            continue
        if key in seen_index:
            # Refresh position to newest occurrence without duplicating.
            ordered[seen_index[key]] = ("", "")
        seen_index[key] = len(ordered)
        ordered.append((key, clipped))
    deduped = [val for _k, val in ordered if val]
    if len(deduped) > max_items:
        deduped = deduped[-max_items:]
        truncated = True
    return deduped, truncated


def _bound_block(
    confirmed: Sequence[str],
    retracted: Sequence[str],
    *,
    max_confirmed: int = MAX_CONFIRMED_RULES,
    max_retracted: int = MAX_RETRACTED_ITEMS,
    max_item_chars: int = MAX_ITEM_CHARS,
    max_block_chars: int = MAX_BLOCK_CHARS,
    already_truncated: bool = False,
) -> PinnedFactsBlock:
    conf_list, conf_trunc = _dedupe_and_cap(
        confirmed, max_items=max_confirmed, max_item_chars=max_item_chars
    )
    retr_list, retr_trunc = _dedupe_and_cap(
        retracted, max_items=max_retracted, max_item_chars=max_item_chars
    )
    truncated = bool(already_truncated or conf_trunc or retr_trunc)
    block = PinnedFactsBlock(
        confirmed_rules=conf_list,
        retracted_items=retr_list,
        truncated=truncated,
    )
    if block.is_empty:
        return block
    # Enforce total block character budget by dropping oldest entries first.
    while len(block.render(max_chars=max_block_chars + 10_000)) > max_block_chars:
        if len(block.confirmed_rules) + len(block.retracted_items) <= 1:
            # Single entry exceeds budget: clip that entry tighter.
            overhead = len(PINNED_FACTS_HEADING) + len(PINNED_FACTS_DIRECTIVE) + 160
            allow = max(24, max_block_chars - overhead)
            if block.confirmed_rules:
                block.confirmed_rules[0], _ = _clip_item(block.confirmed_rules[0], max_chars=allow)
            if block.retracted_items:
                block.retracted_items[0], _ = _clip_item(block.retracted_items[0], max_chars=allow)
            block.truncated = True
            break
        if len(block.confirmed_rules) >= len(block.retracted_items) and block.confirmed_rules:
            block.confirmed_rules.pop(0)
        elif block.retracted_items:
            block.retracted_items.pop(0)
        block.truncated = True
    return block


def _cores_overlap(earlier_core: str, retracted_core: str) -> bool:
    if not earlier_core or not retracted_core:
        return False
    if earlier_core == retracted_core:
        return True
    min_len = 2 if not earlier_core.isascii() else 4
    if len(earlier_core) >= min_len and earlier_core in retracted_core:
        return True
    return False


def _split_subject_core(text: str) -> tuple[str, str]:
    cleaned = _sanitize_line(text)
    match = re.match(r"^([^：:]{1,24})[：:]\s*(.+)$", cleaned)
    if match:
        return _norm_key(match.group(1)), _core_phrase(match.group(2))
    return "", _core_phrase(cleaned)


def _entries_overlap(earlier_text: str, retracted_text: str) -> bool:
    e_subj, e_val = _split_subject_core(earlier_text)
    r_subj, r_val = _split_subject_core(retracted_text)
    if e_subj and r_subj and e_subj != r_subj and e_subj not in r_subj and r_subj not in e_subj:
        return False
    return _cores_overlap(e_val, r_val)


def extract_pinned_facts(
    messages: Sequence[dict[str, Any]],
    *,
    max_confirmed: int = MAX_CONFIRMED_RULES,
    max_retracted: int = MAX_RETRACTED_ITEMS,
    max_item_chars: int = MAX_ITEM_CHARS,
    max_block_chars: int = MAX_BLOCK_CHARS,
) -> PinnedFactsBlock:
    """Deterministically extract confirmed updates and retracted items from messages.

    Scans ``user`` messages and prose ``tool`` read receipts (skipping host-generated
    envelopes, hypothetical questions, and source-code lines). Later retractions
    automatically supersede conflicting earlier confirmed entries.
    """
    if not messages:
        return PinnedFactsBlock()

    material_ids = _material_call_ids(messages)
    confirmed_entries: list[tuple[str, str]] = []
    retracted_entries: list[tuple[str, str]] = []

    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role == "user":
            text = _message_text(msg.get("content"))
            stripped = text.lstrip()
            if not stripped or stripped.startswith(_HOST_ENVELOPE_PREFIXES):
                continue
        elif role == "tool":
            text = _tool_material_text(msg, material_ids)
            if not text:
                continue
        else:
            continue

        for clause in _split_clauses(text):
            conf_pairs, retr_pairs = _extract_from_clause(clause)
            for disp, core in retr_pairs:
                # If a later retraction explicitly supersedes an earlier confirmed rule, drop the stale one.
                if core:
                    confirmed_entries = [
                        entry for entry in confirmed_entries
                        if not _entries_overlap(entry[0], disp)
                    ]
                retracted_entries.append((disp, core))
            for disp, core in conf_pairs:
                confirmed_entries.append((disp, core))

    if not confirmed_entries and not retracted_entries:
        return PinnedFactsBlock()

    return _bound_block(
        [disp for disp, _core in confirmed_entries],
        [disp for disp, _core in retracted_entries],
        max_confirmed=max_confirmed,
        max_retracted=max_retracted,
        max_item_chars=max_item_chars,
        max_block_chars=max_block_chars,
    )


def merge_pinned_facts(
    prior: Optional[PinnedFactsBlock],
    newer: Optional[PinnedFactsBlock],
    *,
    max_confirmed: int = MAX_CONFIRMED_RULES,
    max_retracted: int = MAX_RETRACTED_ITEMS,
    max_item_chars: int = MAX_ITEM_CHARS,
    max_block_chars: int = MAX_BLOCK_CHARS,
) -> PinnedFactsBlock:
    """Merge an earlier compaction's pinned facts with newly extracted facts."""
    p = prior if prior is not None and not prior.is_empty else None
    n = newer if newer is not None and not newer.is_empty else None
    if p is None and n is None:
        return PinnedFactsBlock()
    if p is None:
        return _bound_block(
            n.confirmed_rules,  # type: ignore[union-attr]
            n.retracted_items,  # type: ignore[union-attr]
            max_confirmed=max_confirmed,
            max_retracted=max_retracted,
            max_item_chars=max_item_chars,
            max_block_chars=max_block_chars,
            already_truncated=n.truncated,  # type: ignore[union-attr]
        )
    if n is None:
        return _bound_block(
            p.confirmed_rules,
            p.retracted_items,
            max_confirmed=max_confirmed,
            max_retracted=max_retracted,
            max_item_chars=max_item_chars,
            max_block_chars=max_block_chars,
            already_truncated=p.truncated,
        )

    # Drop any older confirmed rule explicitly superseded by a newer retraction.
    kept_prior_confirmed = [
        rule for rule in p.confirmed_rules
        if not any(_entries_overlap(rule, retracted) for retracted in n.retracted_items)
    ]
    return _bound_block(
        [*kept_prior_confirmed, *n.confirmed_rules],
        [*p.retracted_items, *n.retracted_items],
        max_confirmed=max_confirmed,
        max_retracted=max_retracted,
        max_item_chars=max_item_chars,
        max_block_chars=max_block_chars,
        already_truncated=p.truncated or n.truncated,
    )


__all__ = [
    "CONFIRMED_SECTION_HEADER",
    "MAX_BLOCK_CHARS",
    "MAX_CONFIRMED_RULES",
    "MAX_ITEM_CHARS",
    "MAX_RETRACTED_ITEMS",
    "PINNED_FACTS_DIRECTIVE",
    "PINNED_FACTS_HEADING",
    "PinnedFactsBlock",
    "RETRACTED_SECTION_HEADER",
    "extract_pinned_facts",
    "merge_pinned_facts",
]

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
# Common 2-char lexical compounds containing characters from _NEVER_REPEAT_FUNCTION_HAN,
# preventing false positives on legitimate adjacent word boundaries like "在在线" or "把把握".
_LEGIT_FUNC_HAN_COMPOUNDS: frozenset[str] = frozenset({
    "在线", "所在", "存在", "正在", "现在", "内在", "外在", "自在", "实在",
    "把握", "把控", "把关", "把手",
    "并发", "并行", "合并", "一并", "并且", "并非", "并存", "并列",
    "认为", "作为", "成为", "以为", "因为", "行为", "为了", "为止", "为此", "人为",
    "因此", "因素", "原因", "诱因", "起因", "动因", "基因", "因果",
    "如此", "如果", "如何", "不如", "假如", "譬如", "比如", "例如", "自如", "犹如",
    "于是", "关于", "对于", "属于", "处于", "由于", "基于", "用于", "高于", "低于",
    "小于", "大于", "等于", "位于", "至于", "终于", "易于", "难于", "利于", "善于",
    "或者", "或许", "否则", "或将", "或可",
    "而且", "而且", "尚且", "暂且", "姑且", "况且",
    "但是", "但凡", "不但", "然而", "而是", "从而", "进而", "继而",
    "虽然", "尽管", "既然", "既定", "即使", "随即", "立即", "即便", "即将",
    "不过", "不是", "不能", "不得", "不会", "不必", "不要", "不可", "不该", "不止", "不只", "不断", "不停", "不仅",
    "才能", "才华", "人才", "刚才", "方才", "天才", "都会", "全都", "首都", "都市", "大都",
    "就是", "也是", "都是", "也不", "也许", "也有", "成就", "造就", "迁就",
    "原则", "规则", "准则", "细则", "守则", "通则", "法则", "实则",
    "必须", "必要", "必然", "必定", "务必", "须知", "无须", "何必",
    "故障", "事故", "故事", "故意", "何故", "缘故", "变故",
    "和平", "和谐", "和解", "总和", "饱和", "温和", "柔和",
    "参与", "与其", "与之", "赋予", "给予", "授予",
    "以及", "以上", "以下", "以内", "以外", "以前", "以后", "以来", "以免", "以便",
    "自由", "自动", "自己", "路由", "理由", "由来", "由于", "经由",
    "被动", "被试", "将被", "将来", "将近", "向导", "方向", "面向", "趋向", "倾向", "指向", "导向",
    "之内", "之外", "之间", "之前", "之后", "之中", "之上", "之下", "之一",
    "凡是", "平凡", "超凡", "又有", "又是", "又如", "却步", "退却", "冷却", "忘却",
    "了解", "了结", "明确", "目的", "标的", "的确",
})
_BOILERPLATE_PREFIX_RE = re.compile(
    r"(?:说明性情境：|Illustrative scenario:|用于体系说明、事前准备、实时现场或事后复盘：)"
)
_INTERNAL_ID_LEAK_RE = re.compile(r"(?:^|[:_-])(?:snf|eval|tmp|wip)(?:$|[:_-])", re.IGNORECASE)
_SOFT_DOMAIN_RE = re.compile(
    r"(?:沟通|情感|关系|写作|审美|哲学|摄影|设计|生活|修养|人际|品味|品位|烹饪|美食|音乐|艺术|育儿|随笔|表达|"
    r"communication|interpersonal|relationship|writing|aesthetic|philosophy|photography|design|essay|"
    r"cooking|culinary|taste|lifestyle|personal|music|parenting|coaching)",
    re.IGNORECASE,
)
_TECH_DOMAIN_RE = re.compile(
    r"(?:软件|代码|工程|架构|数据库|运维|部署|发布门禁|安全审计|网络安全|协议|标准|系统设计|产品设计|研发|接口|容器|"
    r"\b(?:api|cli|sdk|saas|devops|sre|code review|deployment|release gate|database|kubernetes|security|"
    r"engineering|software|protocol|infrastructure|architecture|agent|compiler|runtime|container|audit|compliance)\b)",
    re.IGNORECASE,
)
_CJK_CHAR_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")
_HAN_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_EN_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’.-][A-Za-z0-9]+)*")
_LEADING_QUOTES_RE = re.compile(r"^[\s\"'“”‘’「」『』《》*`>-]+")
_TRAILING_WHEN_PUNCT_RE = re.compile(r"[；。！？;,.—–、，:!?-]+$")
_TRAILING_ELLIPSIS_RE = re.compile(r"(?:…|\.\.\.)$")
_WHEN_QUOTED_TERM_RE = re.compile(
    r"“([^”\n]{2,16})”|「([^」\n]{2,16})」|『([^』\n]{2,16})』|"
    r"《([^》\n]{2,16})》|（([^）\n]{2,16})）|\(([^()\n]{2,16})\)"
)
_LATIN_TRIGGER_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*")

IMPLEMENTED_CRAFT_RULE_IDS: tuple[str, ...] = (
    "single_question_only",
    "no_imperative_question",
    "focus_length_ceiling",
    "no_strawman_binary",
    "no_repeated_substring_or_typo",
    "qa_polarity_consistency",
    "register_purity",
    "no_near_duplicate_focus",
    "highest_question_form",
)

# Shared with `kdna-cli/src/lint-core.js` for deterministic parity.
_EN_STOPWORDS: frozenset[str] = frozenset({
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "when", "where", "while", "which", "what", "who",
    "how", "why", "is", "are", "was", "were", "be", "been", "being", "have", "has", "had", "do", "does", "did",
    "will", "would", "shall", "should", "can", "could", "may", "might", "must", "to", "of", "in", "on", "at", "by",
    "for", "from", "with", "into", "onto", "upon", "out", "off", "over", "under", "all", "any", "each", "every",
    "some", "no", "not", "only", "than", "that", "this", "these", "those", "their", "its", "our", "your", "use",
    "used", "using", "before", "after", "during", "unless", "until", "without", "within", "about", "against",
    "between", "through", "never", "always", "allow", "allowed", "forbid", "forbidden", "prohibit", "prohibited",
    "ban", "banned", "permit", "permitted", "skip", "bypass", "require", "required", "mandatory", "optional",
    "block", "blocked", "enable", "enabled", "disable", "disabled", "reject", "rejected", "accept", "accepted",
})

_WHEN_TRIGGER_EN_EXTRA_EXCLUDE: frozenset[str] = frozenset({
    "about", "above", "across", "after", "again", "almost", "alone", "along", "already", "also", "although",
    "always", "among", "another", "around", "asking", "because", "become", "becomes", "before", "being",
    "below", "beside", "besides", "beyond", "doing", "either", "enough", "especially", "first", "firsthand",
    "further", "getting", "given", "going", "having", "hence", "however", "indeed", "instead", "itself",
    "jumping", "just", "large", "later", "likely", "making", "maybe", "might", "mostly", "myself", "neither",
    "never", "nothing", "often", "other", "others", "otherwise", "overall", "people", "perhaps", "quite",
    "rather", "really", "several", "should", "simply", "since", "small", "someone", "something", "sometimes",
    "still", "taking", "their", "theirs", "there", "therefore", "these", "thing", "things", "think", "those",
    "though", "through", "throughout", "trying", "under", "unlike", "usually", "various", "whether", "which",
    "while", "whole", "whose", "within", "without", "would", "yourself",
})

_WHEN_TRIGGER_ZH_BREAK_CHAR: frozenset[str] = frozenset(
    "的了着过地得和与或及并而但且即则若如在于对把被将向从为给让使由以之时中内上下前后等也都就才又再还很更最太只仅已各每某该此其这那哪谁吗呢吧啊呀哦"
    "却虽既便乃故因遂仍尚竟偏倒反亦纵宁岂何倘凡不没无非未别勿莫是有会能可要应须必敢愿想当正刚曾跟同替帮往朝到至起自离经按照据凭靠连除像似比所者们个种类些点件条次项份位"
)

_WHEN_TRIGGER_ZH_FALLBACK_PARTICLES: frozenset[str] = frozenset(
    "的了着过地得和与或及并而但却且即则若如在于把被向由之时"
)

# Strictly grammatical particles safe to trim from extreme phrase edges without mangling content nouns.
_WHEN_TRIGGER_ZH_EDGE_FILLER: frozenset[str] = frozenset(
    "的了着过地得和与或及并而但却且也都最只仅这那哪吗呢吧啊呀哦"
)

_WHEN_TRIGGER_ZH_STOPWORDS: frozenset[str] = frozenset({
    "的时候", "情况下", "场景下", "前提下", "条件下", "基础上", "范围内",
    "时候", "情况", "场景", "条件", "方式", "方面", "程度", "问题",
    "以及", "或者", "还是", "如果", "要是", "假如", "但是", "可是", "不过", "然而",
    "并且", "而且", "同时", "此外", "另外", "因此", "所以", "虽然", "尽管", "无论", "不管",
    "需要", "应该", "应当", "必须", "可以", "可能", "能够", "愿意", "准备", "开始",
    "已经", "正在", "曾经", "仍然", "依然", "一直", "总是", "经常", "往往",
    "一般", "通常", "主要", "具体", "相关", "涉及", "包括", "包含", "属于", "作为",
    "进行", "开展", "实施", "执行", "处理", "操作", "使用", "采用", "出现", "发生",
    "处于", "面对", "针对", "关于", "对于", "通过", "基于", "根据", "按照", "用于",
    "其中", "其他", "其它", "一些", "某些", "任何", "所有", "全部", "各种", "不同", "相同",
    "自己", "对方", "别人", "他人", "人们", "大家", "某个", "某种", "这样", "那样",
    "你好", "您好", "名义", "以为", "认为", "觉得", "因为", "由于", "导致", "造成", "产生",
    "引起", "带来", "容易", "尚未", "直接", "遭遇", "遇到", "碰到",
})

_WHEN_TRIGGER_ZH_FILLER_PHRASES: frozenset[str] = frozenset({
    "这种", "那种", "都会", "都能", "就会", "也会", "还能", "才会",
})

_WHEN_TRIGGER_ZH_STOPWORD_SPLIT_RE = re.compile(
    "|".join(
        re.escape(w)
        for w in sorted(_WHEN_TRIGGER_ZH_STOPWORDS | _WHEN_TRIGGER_ZH_FILLER_PHRASES, key=len, reverse=True)
    )
)


def _as_str(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _pos_int(value: Any, default: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return default


@lru_cache(maxsize=1)
def load_quality_contract() -> dict[str, Any]:
    """Load the single-source ``kdna.quality-contract/1`` JSON contract."""
    return json.loads(QUALITY_CONTRACT_PATH.read_text(encoding="utf-8"))


def get_focus_limits() -> dict[str, Any]:
    return load_quality_contract()["focus_limits"]


def get_catalog_routing_config() -> dict[str, Any]:
    return load_quality_contract().get("catalog_routing") or {
        "when_max_weighted_units": 12,
        "when_cjk_char_weight": 0.5,
        "catalog_array_target_budget_bytes": 8192,
        "cue_source": "scope.statement",
        "focus_role": "human_question",
        "when_truncated_trigger_warn": True,
        "when_duplicate_prefix_min_units": 6,
    }


def _is_cjk_char_qc(ch: str) -> bool:
    code = ord(ch)
    return (
        0x3040 <= code <= 0x30FF
        or 0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0xAC00 <= code <= 0xD7AF
        or 0x20000 <= code <= 0x2EBEF
    )


def catalog_when_weighted_units(text: Any, *, cjk_weight: Optional[float] = None) -> float:
    """Count weighted ``when`` cue units aligned with ``schema/quality-contract.json``.

    Each CJK character counts ``when_cjk_char_weight`` (default ``0.5``), each contiguous
    ASCII word token counts ``1.0``, and each non-CJK non-ASCII letter/number counts ``1.0``.
    """
    cfg = get_catalog_routing_config()
    raw_w = cjk_weight if cjk_weight is not None else cfg.get("when_cjk_char_weight", 0.5)
    cw = float(raw_w) if isinstance(raw_w, (int, float)) and not isinstance(raw_w, bool) and raw_w > 0 else 0.5
    normalized = unicodedata.normalize("NFC", _as_str(text))
    units = 0.0
    in_ascii_word = False
    n = len(normalized)
    for i, ch in enumerate(normalized):
        cat = unicodedata.category(ch)
        if cat[0] in ("Z", "C", "P", "S"):
            if in_ascii_word and ch in (".", "_", "-", "'", "’"):
                nxt = normalized[i + 1] if i + 1 < n else ""
                if not (nxt.isascii() and nxt.isalnum()):
                    in_ascii_word = False
            else:
                in_ascii_word = False
            continue
        if cat[0] == "M":
            continue
        if ch.isascii() and ch.isalnum():
            if not in_ascii_word:
                units += 1.0
                in_ascii_word = True
            continue
        if _is_cjk_char_qc(ch):
            in_ascii_word = False
            units += cw
            continue
        if cat[0] in ("L", "N"):
            in_ascii_word = False
            units += 1.0
            continue
        in_ascii_word = False
    return int(units) if units.is_integer() else units


def _normalize_bare(text: Any) -> str:
    norm = unicodedata.normalize("NFC", _as_str(text)).lower()
    return "".join(ch for ch in norm if unicodedata.category(ch)[0] not in ("Z", "P", "S", "C"))


def weighted_focus_units(text: Any) -> int:
    """Count weighted focus units per ``schema/quality-contract.json``.

    Excludes whitespace, control, punctuation, and symbol characters.
    Each non-ASCII letter/Han character = 1 unit; each contiguous ASCII word = 1 unit.
    """
    normalized = unicodedata.normalize("NFC", _as_str(text))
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


def count_english_words(text: Any) -> int:
    normalized = unicodedata.normalize("NFC", _as_str(text))
    return len(_EN_WORD_RE.findall(normalized))


def detect_focus_language(text: Any, lang_hint: Optional[str] = None) -> str:
    normalized = unicodedata.normalize("NFC", _as_str(text))
    if len(_CJK_CHAR_RE.findall(normalized)) >= 2:
        return "zh"
    if re.search(r"[A-Za-z]", normalized):
        return "en"
    return "zh" if _as_str(lang_hint).lower().startswith("zh") else "en"


def evaluate_focus_length(text: Any, lang_hint: Optional[str] = None) -> dict[str, Any]:
    trimmed = unicodedata.normalize("NFC", _as_str(text)).strip()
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


_QUOTE_OPEN_TO_CLOSE = {
    "“": "”",
    "‘": "’",
    "「": "」",
    "『": "』",
    "《": "》",
}
_QUOTE_CLOSE_SET = frozenset(_QUOTE_OPEN_TO_CLOSE.values())
_COUNTER_EXAMPLE_LEFT_ZH_RE = re.compile(
    r"(?:不要|别|避免|切忌|不宜|不应|动辄|称为|称作|叫做|甩出|扔出|贴上|写成|说成|改成|把|像|诸如|比如|例如|而非|不是|去掉|删掉|取代|换成|少用|禁用)"
)
_COUNTER_EXAMPLE_RIGHT_ZH_RE = re.compile(
    r"(?:之类的|一类|这种|这类|式的|官话|术语|套话|腔调|标签|字眼|字样|词汇|词|改|换)"
)
_COUNTER_EXAMPLE_LEFT_EN_RE = re.compile(
    r"\b(?:avoid|never|don't|do not|stop|instead of|rather than|not|calling|labeling|labelling|referring to|treating|example|such as|like|quoted?)\b",
    re.IGNORECASE,
)
_COUNTER_EXAMPLE_RIGHT_EN_RE = re.compile(
    r"\b(?:jargon|wording|label|term|tone|phrasing|cliche|cliché|boilerplate)\b",
    re.IGNORECASE,
)
_HESHI_SUPPORT_AFTER_RE = re.compile(
    r"^(?:工单|订单|账单|账号|账户|资质|权限|用户信息|客户信息|客户|数据|日志|流水|凭证|参数|配置|记录|材料|所有细节|全部细节|每一项|各项|清单|无误|后处理|后反馈|后回复|如下|情况如下|结果如下|完毕|通过)"
)
_HESHI_SUPPORT_BEFORE_RE = re.compile(
    r"(?:请先|先予|予以|加以|进行|提交|等待|待|完成|逐条|逐项|反复|急着)$"
)
_HESHI_NATURAL_AFTER_RE = re.compile(
    r"^(?:事实|真相|真伪|真假|身份|来源|客观事实|真实情况|对方|一下|清楚|是否|情况)"
)


def _is_ascii_alnum_ch(ch: str) -> bool:
    return len(ch) == 1 and ch.isascii() and ch.isalnum()


def _find_quoted_spans(text: str) -> list[tuple[int, int, int]]:
    """Linear O(n) scan returning (open_idx, close_idx, inner_len) for paired quotes."""
    spans: list[tuple[int, int, int]] = []
    stack: list[tuple[str, int]] = []
    sym_open: dict[str, int] = {}
    n = len(text)
    for i, ch in enumerate(text):
        prev = text[i - 1] if i > 0 else ""
        nxt = text[i + 1] if i + 1 < n else ""
        if ch in _QUOTE_OPEN_TO_CLOSE:
            stack.append((_QUOTE_OPEN_TO_CLOSE[ch], i))
            continue
        if ch in _QUOTE_CLOSE_SET:
            if ch == "’" and _is_ascii_alnum_ch(prev) and _is_ascii_alnum_ch(nxt):
                continue
            for k in range(len(stack) - 1, -1, -1):
                if stack[k][0] == ch:
                    open_idx = stack[k][1]
                    spans.append((open_idx, i, i - open_idx - 1))
                    stack.pop(k)
                    break
            continue
        if ch in ('"', "`", "'"):
            if ch == "'" and _is_ascii_alnum_ch(prev) and _is_ascii_alnum_ch(nxt):
                continue
            if ch in sym_open:
                open_idx = sym_open.pop(ch)
                spans.append((open_idx, i, i - open_idx - 1))
            else:
                sym_open[ch] = i
    return spans


def _find_enclosing_quote_span(
    spans: list[tuple[int, int, int]],
    start: int,
    end: int,
    max_inner_len: int = 10_000,
) -> Optional[tuple[int, int, int]]:
    best: Optional[tuple[int, int, int]] = None
    for sp in spans:
        if sp[0] < start and end <= sp[1] and sp[2] <= max_inner_len:
            if best is None or sp[2] < best[2]:
                best = sp
    return best


def _is_quoted_counter_example(
    text: str,
    spans: list[tuple[int, int, int]],
    start: int,
    end: int,
) -> bool:
    span = _find_enclosing_quote_span(spans, start, end, 20)
    if span is None:
        return False
    open_idx, close_idx, _ = span
    raw_left = text[max(0, open_idx - 24) : open_idx]
    left_clause = re.split(r"[。！？!?\n]", raw_left)[-1]
    raw_right = text[close_idx + 1 : min(len(text), close_idx + 1 + 16)]
    right_clause = re.split(r"[。！？!?\n]", raw_right)[0]
    if _COUNTER_EXAMPLE_LEFT_ZH_RE.search(left_clause) or _COUNTER_EXAMPLE_RIGHT_ZH_RE.search(right_clause):
        return True
    if _COUNTER_EXAMPLE_LEFT_EN_RE.search(left_clause) or _COUNTER_EXAMPLE_RIGHT_EN_RE.search(right_clause):
        return True
    return False


def _count_register_jargon_matches(
    text: str,
    pattern: re.Pattern[str],
    spans: list[tuple[int, int, int]],
    *,
    heshi_context_only: bool = False,
) -> int:
    count = 0
    for m in pattern.finditer(text):
        start, end = m.start(), m.end()
        if _is_quoted_counter_example(text, spans, start, end):
            continue
        if heshi_context_only:
            before = text[max(0, start - 8) : start]
            after = text[end : min(len(text), end + 12)]
            is_support_after = bool(_HESHI_SUPPORT_AFTER_RE.search(after))
            is_support_before = bool(_HESHI_SUPPORT_BEFORE_RE.search(before)) and not bool(
                _HESHI_NATURAL_AFTER_RE.search(after)
            )
            if not is_support_after and not is_support_before:
                continue
        count += 1
    return count


def _detect_typo_or_repeat(text: Any) -> Optional[dict[str, str]]:
    raw = unicodedata.normalize("NFC", _as_str(text))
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
    scrubbed_spans = _find_quoted_spans(scrubbed)
    for tm in _EXPLICIT_TYPO_PAIR_RE.finditer(scrubbed):
        if _find_enclosing_quote_span(scrubbed_spans, tm.start(), tm.end(), 12) is not None:
            continue
        return {"reason": "duplicate_char_typo", "snippet": scrubbed[max(0, tm.start() - 4) : tm.start() + 6]}
    for fm in _DUP_FUNC_HAN_RE.finditer(scrubbed):
        idx = fm.start()
        if _find_enclosing_quote_span(scrubbed_spans, idx, fm.end(), 12) is not None:
            continue
        # Skip legitimate compound boundaries (e.g., "在" + "在线" or "把" + "把握" or "存在" + "在")
        right_compound = scrubbed[idx + 1 : idx + 3]
        left_compound = scrubbed[idx - 1 : idx + 1] if idx > 0 else ""
        if right_compound in _LEGIT_FUNC_HAN_COMPOUNDS or left_compound in _LEGIT_FUNC_HAN_COMPOUNDS:
            continue
        return {"reason": "duplicate_char_typo", "snippet": fm.group(0)}
    return None


def _strip_leading_quotes(text: Any) -> str:
    return _LEADING_QUOTES_RE.sub("", _as_str(text)).strip()


def check_focus_craft(
    focus: Any,
    *,
    lang_hint: Optional[str] = None,
    statement: Any = "",
) -> list[dict[str, str]]:
    """Run deterministic CRAFT_CHECKED rules on one judgment ``focus`` (and optional ``statement``)."""
    trimmed = unicodedata.normalize("NFC", _as_str(focus)).strip()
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

    # 2. no_imperative_question (only when formatted as a single question; parity with lint-core.js)
    if q_marks == 1 and trimmed.endswith(("?", "？")):
        if lang == "en":
            if not _EN_QUESTION_START_RE.search(trimmed) and not _EN_CLAUSE_QUESTION_RE.search(trimmed):
                if _EN_IMPERATIVE_OPENER_RE.search(trimmed):
                    findings.append({"rule_id": "no_imperative_question", "severity": "error", "reason": "en_imperative_with_question_mark"})
        else:
            if not _ZH_INTERROGATIVE_RE.search(trimmed):
                reason = "zh_directive_with_question_mark" if _ZH_DIRECTIVE_RE.search(trimmed) else "statement_with_question_mark"
                findings.append({"rule_id": "no_imperative_question", "severity": "error", "reason": reason})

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

    # 6. qa_polarity_consistency (parity with lint-core.js main-clause comma split)
    stmt = _strip_leading_quotes(unicodedata.normalize("NFC", _as_str(statement)))
    if stmt and q_marks == 1 and trimmed.endswith(("?", "？")):
        if lang == "zh":
            is_open = bool(_ZH_OPEN_ENDED_RE.search(trimmed)) and not bool(_ZH_BINARY_QUESTION_RE.search(trimmed))
            if is_open and _ZH_BARE_BINARY_LEAD_RE.search(stmt):
                findings.append({"rule_id": "qa_polarity_consistency", "severity": "error", "reason": "open_question_bare_binary_lead"})
        else:
            comma_idx = trimmed.find(",")
            main_clause = trimmed[comma_idx + 1 :].strip() if comma_idx >= 0 else trimmed
            is_open = bool(_EN_OPEN_ENDED_RE.search(main_clause)) or (
                comma_idx < 0 and bool(_EN_OPEN_ENDED_RE.search(trimmed))
            )
            if is_open and _EN_BINARY_LEAD_RE.search(stmt):
                findings.append({"rule_id": "qa_polarity_consistency", "severity": "error", "reason": "open_question_bare_binary_lead"})

    # 7. register_purity (warning)
    if _BOILERPLATE_PREFIX_RE.search(trimmed) or (stmt and _BOILERPLATE_PREFIX_RE.search(stmt)):
        findings.append({"rule_id": "register_purity", "severity": "warning", "reason": "boilerplate_prefix"})

    return findings


def check_judgment_craft(judgment: Any, *, lang_hint: Optional[str] = None) -> list[dict[str, str]]:
    """Run deterministic CRAFT_CHECKED rules across a judgment dict's focus, statement, and prose fields."""
    if not isinstance(judgment, dict):
        return [{"rule_id": "single_question_only", "severity": "error", "reason": "missing_focus"}]
    focus = _as_str(judgment.get("focus")).strip()
    statement = _as_str(judgment.get("statement")).strip()
    findings = check_focus_craft(focus, lang_hint=lang_hint, statement=statement)
    jid = _as_str(judgment.get("id")).strip()
    if jid and _INTERNAL_ID_LEAK_RE.search(jid):
        findings.append({"rule_id": "register_purity", "severity": "warning", "reason": "internal_eval_id_token"})
    for field_name in ("statement", "applies_when", "boundaries"):
        val = judgment.get(field_name)
        if isinstance(val, str) and val.strip():
            rep = _detect_typo_or_repeat(val)
            if rep:
                findings.append({"rule_id": "no_repeated_substring_or_typo", "severity": "error", "reason": f"{field_name}:{rep['reason']}"})
            if field_name != "statement" and _BOILERPLATE_PREFIX_RE.search(val):
                findings.append({"rule_id": "register_purity", "severity": "warning", "reason": "boilerplate_template_prefix"})
    return findings


# --------------------------------------------------------------------------- #
# Rule 8: no_near_duplicate_focus (quality-contract.json 1.1.0 parity)
# --------------------------------------------------------------------------- #


def normalize_focus_for_sim(text: Any) -> str:
    """Normalize a focus string for exact/near-duplicate detection (NFC, lower, strip ws/punct/symbols)."""
    norm = unicodedata.normalize("NFC", _as_str(text)).lower()
    return "".join(
        ch
        for ch in norm
        if not ch.isspace() and unicodedata.category(ch)[0] not in ("Z", "P", "S", "C")
    )


def focus_similarity_tokens(text: Any, lang: str) -> set[str]:
    """Extract language-aware similarity tokens matching ``kdna-cli/src/lint-core.js``."""
    norm = unicodedata.normalize("NFC", _as_str(text)).lower()
    if lang == "zh":
        chars = [
            ch
            for ch in norm
            if not ch.isspace() and unicodedata.category(ch)[0] not in ("Z", "P", "S", "C")
        ]
        return {chars[i] + chars[i + 1] for i in range(len(chars) - 1)}
    words = re.findall(r"[a-z0-9]+", norm)
    return {w for w in words if w not in _EN_STOPWORDS}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / (len(a) + len(b) - inter)


def check_near_duplicate_focuses(
    judgments: list[dict[str, Any]],
    *,
    lang_hint: Optional[str] = None,
    allow_read: bool = True,
    field_prefix: str = "judgments",
) -> list[dict[str, Any]]:
    """Detect exact and near-duplicate ``focus`` strings across judgments (``no_near_duplicate_focus``)."""
    entries: list[dict[str, Any]] = []
    for idx, j in enumerate(judgments or []):
        if not isinstance(j, dict):
            continue
        raw_focus = j.get("focus")
        if not isinstance(raw_focus, str) or not raw_focus.strip():
            continue
        focus = unicodedata.normalize("NFC", raw_focus).strip()
        lang = detect_focus_language(focus, lang_hint)
        jid = str(j.get("id") or "").strip() or None
        entries.append(
            {
                "path": f"{field_prefix}[{idx}].focus",
                "judgment_id": jid,
                "lang": lang,
                "norm": normalize_focus_for_sim(focus),
                "tokens": focus_similarity_tokens(focus, lang),
                "raw": focus,
            }
        )

    warnings: list[dict[str, Any]] = []
    for i in range(len(entries)):
        a = entries[i]
        if not a["norm"]:
            continue
        for k in range(i + 1, len(entries)):
            b = entries[k]
            if not b["norm"]:
                continue
            if a["norm"] == b["norm"]:
                finding: dict[str, Any] = {
                    "code": "KDNA_CRAFT_NO_NEAR_DUPLICATE_FOCUS",
                    "rule_id": "no_near_duplicate_focus",
                    "severity": "warning",
                    "stage": "craft",
                    "field": b["path"],
                    "reason": "exact_duplicate_focus",
                    "message": (
                        f'focus duplicates {a["path"]} ("{b["raw"]}").'
                        if allow_read
                        else 'Craft check "no_near_duplicate_focus" (exact_duplicate_focus) triggered.'
                    ),
                }
                if allow_read:
                    if b["judgment_id"]:
                        finding["judgment_id"] = b["judgment_id"]
                    finding["duplicate_of"] = a["judgment_id"] or a["path"]
                    finding["hint"] = "Split distinct sub-questions or merge duplicate entries."
                warnings.append(finding)
                continue

            if a["lang"] != b["lang"]:
                continue
            min_size = 6 if a["lang"] == "zh" else 4
            if len(a["tokens"]) < min_size or len(b["tokens"]) < min_size:
                continue
            sim = _jaccard(a["tokens"], b["tokens"])
            if sim >= 0.72:
                finding = {
                    "code": "KDNA_CRAFT_NO_NEAR_DUPLICATE_FOCUS",
                    "rule_id": "no_near_duplicate_focus",
                    "severity": "warning",
                    "stage": "craft",
                    "field": b["path"],
                    "reason": "near_duplicate_focus",
                    "similarity": round(sim, 4),
                    "message": (
                        f'focus closely overlaps {a["path"]} (Jaccard={sim:.2f}).'
                        if allow_read
                        else 'Craft check "no_near_duplicate_focus" (near_duplicate_focus) triggered.'
                    ),
                }
                if allow_read:
                    if b["judgment_id"]:
                        finding["judgment_id"] = b["judgment_id"]
                    finding["duplicate_of"] = a["judgment_id"] or a["path"]
                    finding["hint"] = "Clarify how these two questions differ or merge overlapping entries."
                warnings.append(finding)

    return warnings


# --------------------------------------------------------------------------- #
# Rule 9: highest_question_form (quality-contract.json 1.1.0 parity)
# --------------------------------------------------------------------------- #


def check_highest_question_craft(
    highest_question: Optional[str],
    *,
    field: str = "highest_question",
    allow_read: bool = True,
) -> list[dict[str, Any]]:
    """Validate asset-level ``highest_question`` framing (warning only; single or compound questions allowed)."""
    hq = unicodedata.normalize("NFC", highest_question or "").strip() if isinstance(highest_question, str) else ""
    if not hq:
        return []
    if not re.search(r"[?？]", hq):
        finding: dict[str, Any] = {
            "code": "KDNA_CRAFT_HIGHEST_QUESTION_FORM",
            "rule_id": "highest_question_form",
            "severity": "warning",
            "stage": "craft",
            "field": field,
            "reason": "missing_question_mark",
            "message": (
                f'highest_question "{hq}" is written as a declarative statement (missing ? / ？).'
                if allow_read
                else 'Craft check "highest_question_form" (missing_question_mark) triggered.'
            ),
        }
        if allow_read:
            finding["hint"] = "Rewrite highest_question as a genuine question (single or compound) ending with ? or ？."
        return [finding]
    if not re.search(r"[?？]\s*$", hq):
        finding = {
            "code": "KDNA_CRAFT_HIGHEST_QUESTION_FORM",
            "rule_id": "highest_question_form",
            "severity": "warning",
            "stage": "craft",
            "field": field,
            "reason": "question_mark_not_trailing",
            "message": (
                f'highest_question "{hq}" contains a question mark before the end without a trailing ? / ？.'
                if allow_read
                else 'Craft check "highest_question_form" (question_mark_not_trailing) triggered.'
            ),
        }
        if allow_read:
            finding["hint"] = "End highest_question with ? or ？ so the asset frames an authentic overarching question."
        return [finding]
    return []


# --------------------------------------------------------------------------- #
# Catalog `when` Routing Diagnostics (1.1.0 `catalog_routing` parity)
# --------------------------------------------------------------------------- #


def clip_when_cue(
    raw_text: Any,
    *,
    max_units: Optional[int] = None,
    focus: Any = None,
) -> str:
    """Project a judgment scope into a ``<= max_units`` (default 12, 0.5 per CJK char) catalog ``when`` cue."""
    cfg = get_catalog_routing_config()
    default_limit = _pos_int(cfg.get("when_max_weighted_units"), 12)
    limit = _pos_int(max_units, default_limit)
    s = re.sub(r"\s+", " ", unicodedata.normalize("NFC", _as_str(raw_text))).strip()
    if not s:
        return ""
    if isinstance(focus, str) and focus.strip():
        norm_focus = re.sub(r"\s+", " ", unicodedata.normalize("NFC", focus)).strip()
        if s == norm_focus:
            return ""
    if catalog_when_weighted_units(s) <= limit:
        return s
    out = ""
    for ch in s:
        nxt = out + ch
        if catalog_when_weighted_units(nxt) > limit:
            break
        out = nxt
    trimmed = _TRAILING_WHEN_PUNCT_RE.sub("", out.strip()).strip()
    base = trimmed or out.strip()
    return f"{base}…" if base else ""


def compute_when_truncation(raw_scope: Any, projected_when: Any) -> dict[str, Any]:
    """Compare full scope against projected ``when`` cue to recover any truncated tail."""
    clean_scope = re.sub(r"\s+", " ", unicodedata.normalize("NFC", _as_str(raw_scope))).strip()
    clean_when = re.sub(r"\s+", " ", unicodedata.normalize("NFC", _as_str(projected_when))).strip()
    if not clean_scope or not clean_when or clean_scope == clean_when:
        return {"truncated": False, "truncated_tail": ""}
    has_ellipsis = bool(_TRAILING_ELLIPSIS_RE.search(clean_when))
    stem = _TRAILING_ELLIPSIS_RE.sub("", clean_when).strip()
    if not stem:
        return {"truncated": False, "truncated_tail": ""}
    if clean_scope.startswith(stem):
        match_end = len(stem)
    else:
        i = 0
        limit = min(len(clean_scope), len(stem))
        while i < limit and clean_scope[i] == stem[i]:
            i += 1
        match_end = i
    tail = clean_scope[match_end:].strip()
    truncated = bool(tail) and (has_ellipsis or weighted_focus_units(tail) > 0)
    return {
        "truncated": truncated,
        "truncated_tail": tail if truncated else "",
    }


def _extract_zh_trigger_candidates(tail: str) -> list[str]:
    """Pure-Python CJK phrase segmentation mirroring ``lint-core.js`` fallback trigger extraction.

    Preserves multi-character domain nouns (e.g. ``配置文件``, ``数据备份``, ``文件``, ``备份``, ``证据``)
    by splitting only on pure grammatical particles and multi-character stopwords instead of
    stripping content morphemes from phrase boundaries.
    """
    candidates: list[str] = []
    for han_run in re.findall(r"[\u4e00-\u9fff]+", tail):
        # First split around multi-character Chinese stopwords and filler phrases (longest-first).
        stop_parts = _WHEN_TRIGGER_ZH_STOPWORD_SPLIT_RE.split(han_run)
        for sp in stop_parts:
            if not sp:
                continue
            # Split around pure clause/function particles (matches lint-core.js fallbackParticles).
            sub_buf: list[str] = []
            parts: list[str] = []
            for ch in sp:
                if ch in _WHEN_TRIGGER_ZH_FALLBACK_PARTICLES:
                    if sub_buf:
                        parts.append("".join(sub_buf))
                        sub_buf = []
                else:
                    sub_buf.append(ch)
            if sub_buf:
                parts.append("".join(sub_buf))
            for part in parts:
                # Trim only strictly grammatical edge filler characters (never content morphemes like 件/份/据/点/上/下/时).
                start = 0
                end = len(part)
                while start < end and part[start] in _WHEN_TRIGGER_ZH_EDGE_FILLER:
                    start += 1
                while end > start and part[end - 1] in _WHEN_TRIGGER_ZH_EDGE_FILLER:
                    end -= 1
                cleaned = part[start:end]
                if len(cleaned) < 2 or cleaned in _WHEN_TRIGGER_ZH_STOPWORDS or cleaned in _WHEN_TRIGGER_ZH_FILLER_PHRASES:
                    continue
                if len(cleaned) <= 4:
                    candidates.append(cleaned)
                else:
                    for j in range(0, len(cleaned), 4):
                        chunk = cleaned[j : j + 4]
                        if (
                            len(chunk) >= 2
                            and chunk not in _WHEN_TRIGGER_ZH_STOPWORDS
                            and chunk not in _WHEN_TRIGGER_ZH_FILLER_PHRASES
                        ):
                            candidates.append(chunk)
    return candidates


def extract_dropped_trigger_terms(
    truncated_tail: Any,
    focus: Any = "",
    projected_when: Any = "",
    *,
    max_terms: int = 6,
) -> list[str]:
    """Extract high-signal trigger terms lost in ``truncated_tail`` (not visible in ``focus``/``when``)."""
    limit_terms = _pos_int(max_terms, 6)
    tail = unicodedata.normalize("NFC", _as_str(truncated_tail)).strip()
    if not tail:
        return []
    visible_lower = unicodedata.normalize("NFC", f"{_as_str(focus)} {_as_str(projected_when)}").lower()
    dropped: list[str] = []
    seen_lower: set[str] = set()

    def _add(raw_term: str) -> None:
        if len(dropped) >= limit_terms:
            return
        term = raw_term.strip()
        if not term:
            return
        lower = term.lower()
        if lower in seen_lower or lower in visible_lower:
            return
        seen_lower.add(lower)
        dropped.append(term)

    # 1. Quoted / parenthetical terms inside truncated_tail (ZH & EN)
    for qm in _WHEN_QUOTED_TERM_RE.finditer(tail):
        if len(dropped) >= limit_terms:
            break
        inner = next((g for g in qm.groups() if g is not None), "").strip()
        if not inner or inner in _WHEN_TRIGGER_ZH_STOPWORDS:
            continue
        inner_lower = inner.lower()
        if inner_lower in _EN_STOPWORDS or inner_lower in _WHEN_TRIGGER_EN_EXTRA_EXCLUDE:
            continue
        if weighted_focus_units(inner) >= 1:
            _add(inner)

    # 2. High-signal Latin/EN words (>=5 chars) and capitalized/hyphenated domain terms (>=4 chars)
    for tok in _LATIN_TRIGGER_RE.findall(tail):
        if len(dropped) >= limit_terms:
            break
        lower = tok.lower()
        if lower in _EN_STOPWORDS or lower in _WHEN_TRIGGER_EN_EXTRA_EXCLUDE:
            continue
        is_hyphenated = "-" in tok and len(tok) >= 4
        is_capitalized_proper = tok[0].isupper() and len(tok) >= 4
        if is_hyphenated:
            parts = [p for p in lower.split("-") if p]
            if parts and all(p in _EN_STOPWORDS or p in _WHEN_TRIGGER_EN_EXTRA_EXCLUDE for p in parts):
                continue
            _add(tok)
        elif is_capitalized_proper:
            _add(tok)
        elif len(tok) >= 5:
            _add(lower)

    # 3. High-signal ZH/CJK 2-4 char content phrases
    if len(dropped) < limit_terms and _HAN_CHAR_RE.search(tail):
        for cand in _extract_zh_trigger_candidates(tail):
            if len(dropped) >= limit_terms:
                break
            _add(cand)

    return dropped


def extract_when_weighted_units(text: Any) -> dict[str, Any]:
    """Tokenize a ``when`` cue into weighted units with exact character spans for LCP prefix comparison."""
    raw = _TRAILING_ELLIPSIS_RE.sub("", unicodedata.normalize("NFC", _as_str(text))).strip()
    if not raw:
        return {"raw": "", "units": []}
    units: list[dict[str, Any]] = []
    ascii_start = -1
    ascii_end = -1
    ascii_buf = ""

    def _flush_ascii() -> None:
        nonlocal ascii_start, ascii_end, ascii_buf
        if not ascii_buf:
            return
        units.append({"norm": ascii_buf.lower(), "raw": ascii_buf, "start": ascii_start, "end": ascii_end})
        ascii_buf = ""
        ascii_start = -1
        ascii_end = -1

    n = len(raw)
    for idx, ch in enumerate(raw):
        cat = unicodedata.category(ch)
        if ch.isspace() or cat[0] in ("Z", "C", "P", "S"):
            if ascii_buf and ch in (".", "_", "-", "'", "’"):
                nxt = raw[idx + 1] if idx + 1 < n else ""
                if nxt.isascii() and nxt.isalnum():
                    ascii_buf += ch
                    ascii_end = idx + 1
                    continue
            _flush_ascii()
            continue
        if cat[0] == "M":
            if ascii_buf:
                ascii_buf += ch
                ascii_end = idx + 1
            elif units:
                units[-1]["raw"] += ch
                units[-1]["end"] = idx + 1
            continue
        if ch.isascii() and ch.isalnum():
            if not ascii_buf:
                ascii_start = idx
            ascii_buf += ch
            ascii_end = idx + 1
            continue
        if cat[0] in ("L", "N"):
            _flush_ascii()
            units.append({"norm": ch.lower(), "raw": ch, "start": idx, "end": idx + 1})
            continue
        _flush_ascii()
    _flush_ascii()
    return {"raw": raw, "units": units}


def _extract_raw_scope(judgment: dict[str, Any]) -> tuple[str, str]:
    """Extract ``(raw_scope, field_label)`` from either draft-format or compiled-format judgment dicts."""
    applies = judgment.get("applies_when")
    if isinstance(applies, str) and applies.strip():
        return applies.strip(), "applies_when"
    scope = judgment.get("scope")
    if isinstance(scope, str) and scope.strip():
        return scope.strip(), "scope"
    if isinstance(scope, dict) and isinstance(scope.get("statement"), str) and scope["statement"].strip():
        return scope["statement"].strip(), "scope.statement"
    return "", "applies_when"


def evaluate_when_routing_diagnostics(
    judgments: list[dict[str, Any]],
    *,
    max_when_units: Optional[int] = None,
    when_duplicate_prefix_min_units: Optional[int] = None,
    when_truncated_trigger_warn: Optional[bool] = None,
    allow_read: bool = True,
    field_prefix: str = "judgments",
) -> list[dict[str, Any]]:
    """Evaluate ``KDNA_CRAFT_WHEN_TRUNCATED_TRIGGER`` and ``KDNA_CRAFT_WHEN_DUPLICATE_PREFIX`` advisories."""
    cfg = get_catalog_routing_config()
    max_units = _pos_int(max_when_units, _pos_int(cfg.get("when_max_weighted_units"), 12))
    dup_min_units = _pos_int(when_duplicate_prefix_min_units, _pos_int(cfg.get("when_duplicate_prefix_min_units"), 6))
    warn_truncated = (
        bool(when_truncated_trigger_warn)
        if when_truncated_trigger_warn is not None
        else bool(cfg.get("when_truncated_trigger_warn", True))
    )

    items: list[dict[str, Any]] = []
    for idx, j in enumerate(judgments or []):
        if not isinstance(j, dict):
            continue
        raw_jid = j.get("id")
        jid = raw_jid.strip() if isinstance(raw_jid, str) and raw_jid.strip() else f"{field_prefix}[{idx}]"
        focus = _as_str(j.get("focus")).strip()
        raw_scope, scope_label = _extract_raw_scope(j)
        explicit_when = _as_str(j.get("when")).strip()
        projected_when = explicit_when or clip_when_cue(raw_scope, max_units=max_units, focus=focus)
        items.append(
            {
                "judgment_id": jid,
                "field": f"{field_prefix}[{idx}].{scope_label}",
                "scope_field_label": scope_label,
                "focus": focus,
                "raw_scope": raw_scope,
                "when": projected_when,
            }
        )

    diagnostics: list[dict[str, Any]] = []

    # 1. KDNA_CRAFT_WHEN_TRUNCATED_TRIGGER
    if warn_truncated:
        for item in items:
            if not item["when"] or not item["raw_scope"]:
                continue
            trunc = compute_when_truncation(item["raw_scope"], item["when"])
            if not trunc["truncated"] or not trunc["truncated_tail"]:
                continue
            dropped = extract_dropped_trigger_terms(trunc["truncated_tail"], item["focus"], item["when"])
            if len(dropped) < 2:
                continue
            if allow_read:
                diagnostics.append(
                    {
                        "code": "KDNA_CRAFT_WHEN_TRUNCATED_TRIGGER",
                        "rule_id": "when_truncated_trigger",
                        "severity": "warning",
                        "stage": "advisory",
                        "judgment_id": item["judgment_id"],
                        "field": item["field"],
                        "when": item["when"],
                        "truncated_tail": trunc["truncated_tail"],
                        "dropped_terms": dropped,
                        "message": (
                            f'Catalog routing cue "{item["when"]}" for "{item["judgment_id"]}" drops '
                            f'high-signal trigger terms ({", ".join(dropped)}) past the {max_units}-unit ceiling.'
                        ),
                        "hint": (
                            f'Front-load trigger terms ({", ".join(dropped[:3])}) within the first '
                            f'{max_units} weighted units of {item["scope_field_label"]}.'
                        ),
                    }
                )
            else:
                diagnostics.append(
                    {
                        "code": "KDNA_CRAFT_WHEN_TRUNCATED_TRIGGER",
                        "rule_id": "when_truncated_trigger",
                        "severity": "warning",
                        "stage": "advisory",
                        "field": item["field"],
                        "dropped_term_count": len(dropped),
                        "redacted": True,
                        "message": (
                            f"Catalog routing cue (when) truncates {len(dropped)} high-signal trigger term(s) "
                            f"past the {max_units}-unit ceiling."
                        ),
                    }
                )

    # 2. KDNA_CRAFT_WHEN_DUPLICATE_PREFIX
    buckets: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        if not item["when"] or not item["judgment_id"]:
            continue
        parsed = extract_when_weighted_units(item["when"])
        if not parsed["units"]:
            continue
        when_units = catalog_when_weighted_units(item["when"])
        exact_norm = "".join(u["norm"] for u in parsed["units"])
        if not exact_norm:
            continue
        if len(parsed["units"]) >= dup_min_units and when_units <= max_units:
            bucket_key = "prefix:" + "\x00".join(u["norm"] for u in parsed["units"][:dup_min_units])
        else:
            bucket_key = f"exact:{exact_norm}"
        buckets.setdefault(bucket_key, []).append(
            {
                "judgment_id": item["judgment_id"],
                "when": item["when"],
                "raw": parsed["raw"],
                "units": parsed["units"],
            }
        )

    for group in buckets.values():
        seen_ids: set[str] = set()
        distinct: list[dict[str, Any]] = []
        for member in group:
            if member["judgment_id"] in seen_ids:
                continue
            seen_ids.add(member["judgment_id"])
            distinct.append(member)
        if len(distinct) < 2:
            continue

        lcp_len = len(distinct[0]["units"])
        for member in distinct[1:]:
            candidate = member["units"]
            k = 0
            limit = min(lcp_len, len(candidate))
            while k < limit and distinct[0]["units"][k]["norm"] == candidate[k]["norm"]:
                k += 1
            lcp_len = k
        shared_prefix = (
            distinct[0]["raw"][: distinct[0]["units"][lcp_len - 1]["end"]].strip()
            if lcp_len > 0
            else distinct[0]["raw"]
        )
        judgment_ids = [m["judgment_id"] for m in distinct]
        if allow_read:
            diagnostics.append(
                {
                    "code": "KDNA_CRAFT_WHEN_DUPLICATE_PREFIX",
                    "rule_id": "when_duplicate_prefix",
                    "severity": "warning",
                    "stage": "advisory",
                    "judgment_ids": judgment_ids,
                    "shared_prefix": shared_prefix,
                    "message": (
                        f'{len(judgment_ids)} judgments ({", ".join(judgment_ids)}) share the catalog '
                        f'routing prefix "{shared_prefix}", reducing Step-1 disambiguation.'
                    ),
                    "hint": (
                        "Lead each judgment's applies_when / scope with its distinguishing condition so "
                        "Step-1 catalog routing cues remain mutually distinct."
                    ),
                }
            )
        else:
            diagnostics.append(
                {
                    "code": "KDNA_CRAFT_WHEN_DUPLICATE_PREFIX",
                    "rule_id": "when_duplicate_prefix",
                    "severity": "warning",
                    "stage": "advisory",
                    "collision_count": len(judgment_ids),
                    "redacted": True,
                    "message": (
                        f"{len(judgment_ids)} judgments share an identical or colliding catalog routing cue (when) prefix."
                    ),
                }
            )

    return diagnostics


def _extract_highest_question_text(draft_or_session: dict[str, Any], payload: dict[str, Any]) -> Optional[str]:
    """Extract highest_question from draft/session or compiled payload (declarations or top-level)."""
    for container in (draft_or_session, payload):
        raw = container.get("highest_question")
        if isinstance(raw, str) and raw.strip():
            return raw
        if isinstance(raw, dict) and isinstance(raw.get("value"), str) and raw["value"].strip():
            return raw["value"]
    decls = payload.get("declarations") if isinstance(payload.get("declarations"), dict) else {}
    hq_decl = decls.get("highest_question")
    if isinstance(hq_decl, dict) and isinstance(hq_decl.get("value"), str) and hq_decl["value"].strip():
        return hq_decl["value"]
    if isinstance(hq_decl, str) and hq_decl.strip():
        return hq_decl
    return None


def _collect_asset_text_entries(
    draft_or_session: dict[str, Any],
    payload: dict[str, Any],
    judgments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Collect authored prose entries across judgments, shared declarations, and examples (parity with lint-core.js)."""
    entries: list[dict[str, Any]] = []

    def _push(field: str, val: Any, judgment_id: Optional[str] = None) -> None:
        if isinstance(val, str) and val.strip():
            entries.append({"field": field, "text": val.strip(), "judgment_id": judgment_id})

    for idx, j in enumerate(judgments):
        base = f"judgments[{idx}]"
        jid = _as_str(j.get("id")).strip() or None
        _push(f"{base}.focus", j.get("focus"), jid)
        stmt = _as_str(j.get("statement")).strip()
        if not stmt and isinstance(j.get("core_expression"), dict):
            stmt = _as_str(j["core_expression"].get("statement")).strip()
        _push(f"{base}.statement", stmt, jid)
        raw_scope, _ = _extract_raw_scope(j)
        _push(f"{base}.applies_when", raw_scope, jid)

        bval = j.get("boundaries")
        if isinstance(bval, str):
            _push(f"{base}.boundaries", bval, jid)
        elif isinstance(bval, dict):
            _push(f"{base}.boundaries", bval.get("statement"), jid)
            if isinstance(bval.get("value"), list):
                for bi, bi_item in enumerate(bval["value"]):
                    _push(f"{base}.boundaries[{bi}]", bi_item if isinstance(bi_item, str) else (bi_item.get("statement") if isinstance(bi_item, dict) else None), jid)
        elif isinstance(bval, list):
            for bi, bi_item in enumerate(bval):
                _push(f"{base}.boundaries[{bi}]", bi_item if isinstance(bi_item, str) else (bi_item.get("statement") if isinstance(bi_item, dict) else None), jid)

        excs = j.get("exceptions")
        exc_list = excs if isinstance(excs, list) else (excs.get("value") if isinstance(excs, dict) and isinstance(excs.get("value"), list) else [])
        for ei, exc in enumerate(exc_list):
            if isinstance(exc, dict):
                when_v = exc.get("when")
                _push(f"{base}.exceptions[{ei}].when", when_v if isinstance(when_v, str) else (when_v.get("statement") if isinstance(when_v, dict) else None), jid)
                _push(f"{base}.exceptions[{ei}].statement", exc.get("statement"), jid)
                _push(f"{base}.exceptions[{ei}].replace_boundary", exc.get("replace_boundary"), jid)

        mis = j.get("misuse")
        mis_list = mis if isinstance(mis, list) else (mis.get("value") if isinstance(mis, dict) and isinstance(mis.get("value"), list) else [])
        for mi, m_item in enumerate(mis_list):
            _push(f"{base}.misuse[{mi}]", m_item if isinstance(m_item, str) else (m_item.get("statement") if isinstance(m_item, dict) else None), jid)

        if isinstance(j.get("reasons"), list):
            for ri, r_item in enumerate(j["reasons"]):
                _push(f"{base}.reasons[{ri}]", r_item if isinstance(r_item, str) else (r_item.get("statement") if isinstance(r_item, dict) else None), jid)

        if isinstance(j.get("method"), dict):
            roles = j["method"].get("roles")
            if isinstance(roles, dict):
                for rk, rv in roles.items():
                    _push(f"{base}.method.roles.{rk}", rv, jid)
            comps = j["method"].get("components")
            if isinstance(comps, list):
                for ci, c_item in enumerate(comps):
                    if isinstance(c_item, dict):
                        _push(f"{base}.method.components[{ci}]", c_item.get("statement"), jid)

        ex_items: list[tuple[dict[str, Any], str]] = []
        if isinstance(j.get("example"), dict):
            ex_items.append((j["example"], f"{base}.example"))
        if isinstance(j.get("examples"), list):
            for ei, ex in enumerate(j["examples"]):
                if isinstance(ex, dict):
                    ex_items.append((ex, f"{base}.examples[{ei}]"))
        for ex_obj, pfx in ex_items:
            for ek in ("summary", "title", "context", "input", "application", "result"):
                _push(f"{pfx}.{ek}", ex_obj.get(ek), jid)

    # Asset-level prose & shared declarations
    asset_block = draft_or_session.get("asset") if isinstance(draft_or_session.get("asset"), dict) else {}
    manifest_block = draft_or_session.get("manifest") if isinstance(draft_or_session.get("manifest"), dict) else {}
    _push("asset.summary", draft_or_session.get("summary") or asset_block.get("summary") or manifest_block.get("summary"))
    scope_top = draft_or_session.get("scope") or payload.get("scope")
    _push("scope", scope_top if isinstance(scope_top, str) else (scope_top.get("statement") if isinstance(scope_top, dict) else None))
    _push("highest_question", _extract_highest_question_text(draft_or_session, payload))

    for list_key in ("worldview", "value_order"):
        vals = draft_or_session.get(list_key) if isinstance(draft_or_session.get(list_key), list) else payload.get(list_key)
        if isinstance(vals, list):
            for vi, item in enumerate(vals):
                _push(f"{list_key}[{vi}]", item if isinstance(item, str) else (item.get("statement") if isinstance(item, dict) else None))

    sds = draft_or_session.get("shared_declarations") if isinstance(draft_or_session.get("shared_declarations"), list) else payload.get("shared_declarations")
    if isinstance(sds, list):
        for si, sd in enumerate(sds):
            if isinstance(sd, str):
                _push(f"shared_declarations[{si}]", sd)
            elif isinstance(sd, dict):
                _push(f"shared_declarations[{si}].statement", sd.get("statement"))
                if isinstance(sd.get("value"), str):
                    _push(f"shared_declarations[{si}].value", sd["value"])
                elif isinstance(sd.get("value"), list):
                    for vi, v in enumerate(sd["value"]):
                        _push(f"shared_declarations[{si}].value[{vi}]", v)

    top_examples = payload.get("examples") if isinstance(payload.get("examples"), list) else []
    for ei, ex in enumerate(top_examples):
        if not isinstance(ex, dict):
            continue
        for ek in ("title", "summary", "context", "input", "application", "result"):
            _push(f"examples[{ei}].{ek}", ex.get(ek))
    return entries


def check_asset_craft(
    draft_or_session: Any,
    *,
    lang_hint: Optional[str] = None,
    allow_read: bool = True,
) -> dict[str, Any]:
    """Run full ``quality-contract.json`` (1.1.0) deterministic checks across an asset/draft/session.

    Covers all 9 ``craft_rules`` (including ``no_near_duplicate_focus``, ``highest_question_form``,
    and ``register_purity`` soft-domain jargon / internal ID / boilerplate checks) plus catalog ``when``
    routing diagnostics (``KDNA_CRAFT_WHEN_TRUNCATED_TRIGGER`` and ``KDNA_CRAFT_WHEN_DUPLICATE_PREFIX``).
    """
    contract = load_quality_contract()
    if not isinstance(draft_or_session, dict):
        return {
            "tier": "CRAFT_CHECKED",
            "contract": contract.get("schema", "kdna.quality-contract/1"),
            "contract_version": contract.get("version", "1.1.0"),
            "status": "clean",
            "error_count": 0,
            "warning_count": 0,
            "errors": [],
            "warnings": [],
            "when_diagnostics": [],
        }

    payload = draft_or_session.get("payload") if isinstance(draft_or_session.get("payload"), dict) else draft_or_session
    raw_judgments = payload.get("judgments") if isinstance(payload, dict) else []
    judgments = [
        j
        for j in (raw_judgments or [])
        if isinstance(j, dict) and j.get("adoption") != "set_aside"
    ]

    effective_lang = lang_hint if isinstance(lang_hint, str) and lang_hint.strip() else None
    if not effective_lang:
        asset_block = draft_or_session.get("asset") if isinstance(draft_or_session.get("asset"), dict) else {}
        effective_lang = (
            _as_str(draft_or_session.get("language")).strip()
            or _as_str(asset_block.get("language")).strip()
            or None
        )

    raw_hq = _extract_highest_question_text(draft_or_session, payload)

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    # Rule 9: highest_question_form
    warnings.extend(check_highest_question_craft(raw_hq, allow_read=allow_read))

    # Rules 1-7 per judgment
    seen_boilerplate_jids: set[str] = set()
    for idx, j in enumerate(judgments):
        raw_jid = j.get("id")
        jid = raw_jid.strip() if isinstance(raw_jid, str) and raw_jid.strip() else f"judgments[{idx}]"
        j_for_check = dict(j)
        if not _as_str(j_for_check.get("statement")).strip():
            core_expr = j.get("core_expression")
            if isinstance(core_expr, dict) and isinstance(core_expr.get("statement"), str):
                j_for_check["statement"] = core_expr["statement"]
        if not _as_str(j_for_check.get("applies_when")).strip():
            raw_scope, _ = _extract_raw_scope(j)
            if raw_scope:
                j_for_check["applies_when"] = raw_scope
        for f in check_judgment_craft(j_for_check, lang_hint=effective_lang):
            entry: dict[str, Any] = {"judgment_id": jid, **f}
            if f.get("severity") == "error":
                errors.append(entry)
            else:
                if f.get("rule_id") == "register_purity" and f.get("reason") in ("boilerplate_prefix", "boilerplate_template_prefix"):
                    seen_boilerplate_jids.add(jid)
                warnings.append(entry)

    # Rule 5 & Rule 7 across full asset/example/shared_declaration text entries (lint-core.js parity)
    asset_block = draft_or_session.get("asset") if isinstance(draft_or_session.get("asset"), dict) else {}
    manifest_block = draft_or_session.get("manifest") if isinstance(draft_or_session.get("manifest"), dict) else {}
    scope_val = draft_or_session.get("scope") or payload.get("scope")
    scope_str = scope_val if isinstance(scope_val, str) else (_as_str(scope_val.get("statement")) if isinstance(scope_val, dict) else "")
    asset_meta_text = " ".join(
        s
        for s in (
            _as_str(draft_or_session.get("title")),
            _as_str(draft_or_session.get("domain")),
            _as_str(draft_or_session.get("summary")),
            _as_str(asset_block.get("title")),
            _as_str(asset_block.get("summary")),
            _as_str(manifest_block.get("title")),
            _as_str(manifest_block.get("summary")),
            scope_str,
        )
        if s.strip()
    )
    is_soft_non_tech = bool(_SOFT_DOMAIN_RE.search(asset_meta_text)) and not bool(_TECH_DOMAIN_RE.search(asset_meta_text))

    text_entries = _collect_asset_text_entries(draft_or_session, payload, judgments)
    seen_extra_repeat: set[str] = set()
    seen_jargon_fields: set[str] = set()
    yonghu_count = 0
    yanjin_count = 0
    heshi_count = 0
    en_user_count = 0

    for te in text_entries:
        field_name = te["field"]
        text_val = te["text"]
        te_jid = te["judgment_id"]
        # Scan additional non-core fields (examples, reasons, exceptions, misuse, worldview, shared_declarations, etc.)
        is_already_scanned_core = bool(
            re.fullmatch(r"judgments\[\d+\]\.(?:focus|statement|applies_when|boundaries)", field_name)
        )
        if not is_already_scanned_core:
            rep = _detect_typo_or_repeat(text_val)
            if rep:
                dedup_k = f"{te_jid or field_name}|{rep['reason']}|{rep['snippet']}"
                if dedup_k not in seen_extra_repeat:
                    seen_extra_repeat.add(dedup_k)
                    err_entry: dict[str, Any] = {
                        "code": "KDNA_CRAFT_NO_REPEATED_SUBSTRING_OR_TYPO",
                        "rule_id": "no_repeated_substring_or_typo",
                        "severity": "error",
                        "field": field_name,
                        "reason": rep["reason"],
                    }
                    if te_jid:
                        err_entry["judgment_id"] = te_jid
                    errors.append(err_entry)
            if _BOILERPLATE_PREFIX_RE.search(text_val):
                warn_bp: dict[str, Any] = {
                    "code": "KDNA_CRAFT_REGISTER_PURITY",
                    "rule_id": "register_purity",
                    "severity": "warning",
                    "field": field_name,
                    "reason": "boilerplate_template_prefix",
                }
                if te_jid:
                    warn_bp["judgment_id"] = te_jid
                warnings.append(warn_bp)

        if is_soft_non_tech and field_name not in seen_jargon_fields:
            seen_jargon_fields.add(field_name)
            entry_spans = _find_quoted_spans(text_val)
            yonghu_count += _count_register_jargon_matches(text_val, re.compile(r"用户"), entry_spans)
            yanjin_count += _count_register_jargon_matches(text_val, re.compile(r"严禁"), entry_spans)
            heshi_count += _count_register_jargon_matches(
                text_val, re.compile(r"核实"), entry_spans, heshi_context_only=True
            )
            en_user_count += _count_register_jargon_matches(
                text_val, re.compile(r"\busers?\b", re.IGNORECASE), entry_spans
            )

    if is_soft_non_tech and yonghu_count >= 2:
        warnings.append(
            {
                "code": "KDNA_CRAFT_REGISTER_PURITY",
                "rule_id": "register_purity",
                "severity": "warning",
                "stage": "craft",
                "field": "judgments",
                "reason": "domain_register_jargon_yonghu",
                "message": (
                    f'Detected engineering/support term "用户" {yonghu_count} times in a non-engineering/interpersonal/aesthetic work.'
                    if allow_read
                    else 'Craft check "register_purity" (domain_register_jargon_yonghu) triggered.'
                ),
            }
        )
    if is_soft_non_tech and yanjin_count >= 1:
        warnings.append(
            {
                "code": "KDNA_CRAFT_REGISTER_PURITY",
                "rule_id": "register_purity",
                "severity": "warning",
                "stage": "craft",
                "field": "judgments",
                "reason": "domain_register_jargon_yanjin",
                "message": (
                    f'Detected legalistic/bureaucratic term "严禁" {yanjin_count} time(s) in a non-engineering/interpersonal/aesthetic work.'
                    if allow_read
                    else 'Craft check "register_purity" (domain_register_jargon_yanjin) triggered.'
                ),
            }
        )
    if is_soft_non_tech and heshi_count >= 1:
        warnings.append(
            {
                "code": "KDNA_CRAFT_REGISTER_PURITY",
                "rule_id": "register_purity",
                "severity": "warning",
                "stage": "craft",
                "field": "judgments",
                "reason": "domain_register_jargon_heshi",
                "message": (
                    f'Detected support/audit term "核实" {heshi_count} time(s) in a non-engineering/interpersonal/aesthetic work.'
                    if allow_read
                    else 'Craft check "register_purity" (domain_register_jargon_heshi) triggered.'
                ),
            }
        )
    if is_soft_non_tech and en_user_count >= 1:
        warnings.append(
            {
                "code": "KDNA_CRAFT_REGISTER_PURITY",
                "rule_id": "register_purity",
                "severity": "warning",
                "stage": "craft",
                "field": "judgments",
                "reason": "domain_register_jargon_user",
                "message": (
                    f'Detected product/engineering term "user(s)" {en_user_count} time(s) in a non-engineering/interpersonal/aesthetic work.'
                    if allow_read
                    else 'Craft check "register_purity" (domain_register_jargon_user) triggered.'
                ),
            }
        )

    # Rule 8: no_near_duplicate_focus
    warnings.extend(check_near_duplicate_focuses(judgments, lang_hint=effective_lang, allow_read=allow_read))

    # Catalog `when` routing diagnostics
    when_diagnostics = evaluate_when_routing_diagnostics(judgments, allow_read=allow_read)
    warnings.extend(when_diagnostics)

    return {
        "tier": "CRAFT_CHECKED",
        "contract": contract.get("schema", "kdna.quality-contract/1"),
        "contract_version": contract.get("version", "1.1.0"),
        "status": "errors" if errors else ("warnings" if warnings else "clean"),
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "when_diagnostics": when_diagnostics,
    }


__all__ = [
    "IMPLEMENTED_CRAFT_RULE_IDS",
    "QUALITY_CONTRACT_PATH",
    "check_asset_craft",
    "check_focus_craft",
    "check_highest_question_craft",
    "check_judgment_craft",
    "check_near_duplicate_focuses",
    "clip_when_cue",
    "compute_when_truncation",
    "count_english_words",
    "detect_focus_language",
    "evaluate_focus_length",
    "evaluate_when_routing_diagnostics",
    "extract_dropped_trigger_terms",
    "extract_when_weighted_units",
    "focus_similarity_tokens",
    "get_catalog_routing_config",
    "get_focus_limits",
    "load_quality_contract",
    "normalize_focus_for_sim",
    "weighted_focus_units",
]

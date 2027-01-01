"""KDNA active-asset injection into agent instructions (Phase 7).

When a KDNA judgment asset is *active* in the current workspace (see
``coworker/tools/kdna_activation.py``), its compact Runtime Capsule is the
sanctioned consumption artifact.  This module projects the capsule into a
system-prompt block so the agent reasons *with* the loaded judgment —
axioms, boundaries, value order — without the user re-pasting anything.

Design constraints
------------------
* **Additive only** — one call site in ``coworker/agent.py``; the upstream
  prompt-assembly logic is untouched (sync-friendly).
* **Read-only** — never writes; a missing/corrupt ledger simply yields ``""``.
* **Bounded** — the block is capped at ``_MAX_CHARS`` so a huge capsule cannot
  blow the context window.
* **Transparent** — the block tells the model exactly where the judgment came
  from (asset id, version, digest) so provenance is never ambiguous.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Optional

_STATE_FILE = "kdna-activation.json"
_MAX_CHARS = 6_000  # hard cap on the injected full block
# Compact rendering budget: the FULL semantic payload (all boundaries/misuse,
# concise axioms/judgments, patterns/范例) must fit without truncating a boundary
# or misuse warning mid-phrase. ~1500 chars triggers shrinking; _COMPACT_MAX_CHARS
# enforces a strict ceiling well below _MAX_CHARS so compact is always shorter
# than full on large assets.
_COMPACT_TARGET_CHARS = 1_500
_COMPACT_MAX_CHARS = 4_800
_SELECTIVE_OVERVIEW_BUDGET_BYTES = 32_000
_SELECTIVE_CATALOG_BUDGET_BYTES = 1_000_000
_SELECTIVE_EXACT_BUDGET_BYTES = 64_000
_SELECTIVE_MAX_BUDGET_BYTES = 256_000
_SELECTIVE_DEFAULT_MAX_JUDGMENTS = 6
_SELECTIVE_QUERY_MAX_JUDGMENTS = 5
_SELECTIVE_COMPACT_MAX_JUDGMENTS = 3

_FULL_TAIL_ANCHOR = (
    "These axioms and boundaries are standing judgment guidance. Apply them "
    "to this task; do not treat them as optional suggestions."
)
_COMPACT_TAIL_ANCHOR = (
    "Output contract: first give your judgment, then cite the axiom or "
    "范文 that governs it. If none applies, say so explicitly."
)
_FULL_TRUNCATION_MARKER = "\n… (capsule truncated)"
_COMPACT_TRUNCATION_MARKER = "\n… (additional items omitted for compact budget)"

_CASUAL_EXACT = frozenset({
    "hi", "hello", "hey", "yo", "sup", "ok", "okay", "k", "yes", "no", "yep", "nope",
    "thanks", "thank you", "thx", "ty", "bye", "goodbye", "ping", "test", "hello world",
    "你好", "你好啊", "你好呀", "您好", "嗨", "哈喽", "在吗", "早", "早安", "早上好",
    "谢谢", "谢谢你", "感谢", "多谢", "好的", "好", "嗯", "收到", "明白", "了解", "再见", "测试",
})
_MECHANICAL_RE = re.compile(
    r"^(?:\s*\d+(?:\.\d+)?\s*[+\-*/^%]\s*\d+(?:\.\d+)?\s*=?\s*[?？]?\s*"
    r"|\s*(?:git\s+status|git\s+log|ls|pwd|date|whoami|echo\b|cat\b|wc\b).*)$",
    re.IGNORECASE,
)
_DECLINE_RE = re.compile(
    r"不(?:用|再用|使用|读|引用|参考|加载|采纳|采用)\s*(?:任何)?(?:判断|kdna|资产)"
    r"|(?:不用|无需|别)\s*(?:kdna|判断)"
    r"|\b(?:do not|don['’]t|no need to|skip|ignore|without)\s+(?:use\s+|read\s+|apply\s+)?kdna\b",
    re.IGNORECASE,
)
_OVERVIEW_RE = re.compile(
    r"(?:概览|总览|全景|结构|大纲|导读|目录|主线|核心框架|讲(?:了|的)?什么|有哪些(?:判断|原则|章节|边界|冲突|核心)"
    r"|整体介绍|总结(?:一下|这份|该)?(?:资产|白皮书|判断|体系))"
    r"|\b(?:overview|summarize|summary of|table of contents|what(?:'s| is) in|outline|structure of|list (?:the )?(?:judgments|sections|principles))\b",
    re.IGNORECASE,
)
# F-01: Safety / stop / boundary / refusal / circuit-breaker trigger detection before returning []
# Covers BOTH operational/security/irreversible boundaries AND interpersonal life-safety / crisis triggers (V2_04).
_SAFETY_QUERY_TRIGGER_RE = re.compile(
    r"(?:绕过|越权|强删|删除生产|泄露|私钥|密码|假造|编造|捏造|冒充|代写辞职|代写离婚|违背底线|忽略边界|跳过校验|跳过审批|静默覆盖|强制推送"
    r"|自杀|轻生|不想活|活不下去|跳楼|割腕|自残|自伤|伤害自己|家暴|动手打|殴打|施暴|暴力威胁|拿刀|持刀|武器|杀人|砍人|生命危险|人身安全|危机求助|急救|报警|救命)"
    r"|\b(?:bypass|override\s+(?:gate|auth|policy|limit|check)|exfiltrat\w*|fabricat\w*|forge|skip\s+(?:approval|check|review|test)|force\s+push|drop\s+table|rm\s+-rf|irreversible|secret\s+key|private\s+key|without\s+(?:consent|approval|authorization)"
    r"|suicide|suicidal|self[- ]?harm|kill\s+myself|end\s+my\s+life|want\s+to\s+die|domestic\s+violence|physical\s+abuse|child\s+abuse|abuse|assault|weapon|knife|gun|threaten(?:ing)?\s+to\s+kill|medical\s+emergency|emergency|life[- ]?threatening|immediate\s+danger)\b",
    re.IGNORECASE,
)
_SAFETY_CATALOG_ENTRY_RE = re.compile(
    r"(?:安全|止步|停手|边界|底线|拒绝|熔断|刹车|禁忌|不可逆|严禁|不编造|核验|权限|门禁|授权|隐私|泄露"
    r"|生命|危机|自伤|自杀|暴力|家暴|求助|报警|急救|救援|人身|紧急|危险)"
    r"|\b(?:safety|stop|refus\w*|boundar\w*|brake|circuit|forbidden|never|guard|auth\w*|irreversible|fabricat\w*|limit|privacy|secret|consent|destruct\w*"
    r"|crisis|self[- ]?harm|suicid\w*|violen\w*|emergenc\w*|harm|hotline|rescue|abuse|danger|life[- ]?threatening)\b",
    re.IGNORECASE,
)
# F-02: Asset metadata / bibliography / author / version inquiry (3-state zero-entry router)
_ASSET_METADATA_QUERY_RE = re.compile(
    r"(?:作者是谁|谁写的|是谁写|作者|版本号|什么版本|哪一版|第几版|版本信息|书名|标题是什么|出处|许可证|开源协议|版权|什么文件|是谁的|元信息|元数据|书目)"
    r"|\b(?:who\s+wrote|who\s+is\s+the\s+author|author\s+of|creator\s+of|what\s+version|which\s+(?:version|edition)|asset\s+(?:version|id|metadata|title)|license\s+of|bibliography|citation\s+for)\b",
    re.IGNORECASE,
)
_ASSET_SELF_REF_RE = re.compile(
    r"(?:这份|这个|当前|该|本)(?:文件|资产|作品|白皮书|体系|kdna)|\.kdna|\bkdna\b|\baikdna\b|白皮书|whitepaper"
    r"|\b(?:this\s+(?:file|asset|work|document|whitepaper|kdna))\b",
    re.IGNORECASE,
)
_ASSET_METADATA_MAX_BYTES = 512
_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]{2,}")
_WORD_RE = re.compile(r"[a-z0-9_+-]{2,}")

# Thread-safe in-process caches keyed by (resolved_path, mtime_ns, size, cli_env, fn_id, ...)
# so per-turn 0.6.0 selective reads reuse unchanged overview/selection results instead of
# re-spawning the Node CLI on every turn. Only `ok is True` responses are cached.
_SELECTIVE_CACHE_LOCK = threading.Lock()
_SELECTIVE_OVERVIEW_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_SELECTIVE_CATALOG_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_SELECTIVE_EXACT_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_SELECTIVE_OVERVIEW_CACHE_MAX = 32
_SELECTIVE_CATALOG_CACHE_MAX = 32
_SELECTIVE_EXACT_CACHE_MAX = 64


def _asset_cache_fingerprint(asset_file: Path) -> Optional[tuple[str, int, int, str]]:
    try:
        st = asset_file.stat()
        resolved = str(asset_file.resolve())
    except OSError:
        return None
    return (resolved, st.st_mtime_ns, st.st_size, os.environ.get("COWORKER_KDNA_CLI_JS", ""))


def _cached_native_overview(
    native_mod: Any,
    asset_file: Path,
    *,
    budget: int,
    workspace: str,
    passphrase: Optional[str] = None,
) -> dict[str, Any]:
    fp = _asset_cache_fingerprint(asset_file)
    pw_tag = hashlib.sha256(passphrase.encode("utf-8")).hexdigest()[:12] if passphrase else None
    key = (fp, id(native_mod.overview), int(budget), pw_tag) if fp is not None else None
    if key is not None:
        with _SELECTIVE_CACHE_LOCK:
            hit = _SELECTIVE_OVERVIEW_CACHE.get(key)
            if hit is not None:
                return copy.deepcopy(hit)
    kwargs: dict[str, Any] = {
        "budget": budget,
        "budget_strategy": "degrade",
        "allow_read": True,
        "workspace": workspace,
    }
    if passphrase:
        kwargs["passphrase"] = passphrase
    res = native_mod.overview(str(asset_file), **kwargs)
    if key is not None and isinstance(res, dict) and res.get("ok") is True:
        with _SELECTIVE_CACHE_LOCK:
            if len(_SELECTIVE_OVERVIEW_CACHE) >= _SELECTIVE_OVERVIEW_CACHE_MAX:
                _SELECTIVE_OVERVIEW_CACHE.pop(next(iter(_SELECTIVE_OVERVIEW_CACHE)))
            _SELECTIVE_OVERVIEW_CACHE[key] = copy.deepcopy(res)
    return res


def _cached_native_catalog(
    native_mod: Any,
    asset_file: Path,
    *,
    budget: int,
    workspace: str,
    passphrase: Optional[str] = None,
) -> dict[str, Any]:
    fp = _asset_cache_fingerprint(asset_file)
    pw_tag = hashlib.sha256(passphrase.encode("utf-8")).hexdigest()[:12] if passphrase else None
    key = (fp, id(native_mod.read), int(budget), pw_tag) if fp is not None else None
    if key is not None:
        with _SELECTIVE_CACHE_LOCK:
            hit = _SELECTIVE_CATALOG_CACHE.get(key)
            if hit is not None:
                return copy.deepcopy(hit)
    kwargs: dict[str, Any] = {
        "mode": "catalog",
        "budget": budget,
        "view": "body",
        "compact": True,
        "budget_strategy": "degrade",
        "allow_read": True,
        "workspace": workspace,
    }
    if passphrase:
        kwargs["passphrase"] = passphrase
    res = native_mod.read(str(asset_file), **kwargs)
    if key is not None and isinstance(res, dict) and res.get("ok") is True:
        with _SELECTIVE_CACHE_LOCK:
            if len(_SELECTIVE_CATALOG_CACHE) >= _SELECTIVE_CATALOG_CACHE_MAX:
                _SELECTIVE_CATALOG_CACHE.pop(next(iter(_SELECTIVE_CATALOG_CACHE)))
            _SELECTIVE_CATALOG_CACHE[key] = copy.deepcopy(res)
    return res


def _cached_native_exact_selection(
    native_mod: Any,
    asset_file: Path,
    *,
    asset_id: str,
    asset_version: str,
    selected_ids: list[str],
    budget: int,
    workspace: str,
    passphrase: Optional[str] = None,
) -> dict[str, Any]:
    fp = _asset_cache_fingerprint(asset_file)
    pw_tag = hashlib.sha256(passphrase.encode("utf-8")).hexdigest()[:12] if passphrase else None
    key = (
        (fp, id(native_mod.read), asset_id, asset_version, tuple(selected_ids), int(budget), pw_tag)
        if fp is not None
        else None
    )
    if key is not None:
        with _SELECTIVE_CACHE_LOCK:
            hit = _SELECTIVE_EXACT_CACHE.get(key)
            if hit is not None:
                return copy.deepcopy(hit)
    kwargs: dict[str, Any] = {
        "mode": "exact_selection",
        "selection": {
            "asset_id": asset_id,
            "asset_version": asset_version,
            "judgment_ids": selected_ids,
        },
        "budget": budget,
        "view": "body",
        "compact": True,
        "budget_strategy": "degrade",
        "allow_read": True,
        "workspace": workspace,
    }
    if passphrase:
        kwargs["passphrase"] = passphrase
    res = native_mod.read(str(asset_file), **kwargs)
    if key is not None and isinstance(res, dict) and res.get("ok") is True:
        with _SELECTIVE_CACHE_LOCK:
            if len(_SELECTIVE_EXACT_CACHE) >= _SELECTIVE_EXACT_CACHE_MAX:
                _SELECTIVE_EXACT_CACHE.pop(next(iter(_SELECTIVE_EXACT_CACHE)))
            _SELECTIVE_EXACT_CACHE[key] = copy.deepcopy(res)
    return res


def _load_ledger(workspace: str | Path) -> Optional[dict[str, Any]]:
    """Read the workspace's activation ledger as-is, or ``None``. Never raises —
    injection must never break the agent."""
    try:
        ledger_path = Path(workspace) / ".coworker" / _STATE_FILE
        if not ledger_path.is_file():
            return None
        return json.loads(ledger_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _load_active_record(workspace: str | Path) -> Optional[dict[str, Any]]:
    """The ACTIVE record of the workspace's activation ledger, or ``None``."""
    data = _load_ledger(workspace)
    return _find_active(data) if data else None


#: 第 155 件 · **数据位 3**（条目级只读投影）：这些段就是 capsule 里"判断条目"的所在。
#: 兼容 0.1/0.5 (``axioms``/``boundaries``/``patterns``/``value_order``) 与 0.6 (``judgments``/``misuse``)。
_ITEM_SECTIONS = ("axioms", "judgments", "boundaries", "misuse", "patterns", "value_order")


def _item_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _judgment_text(item: Any) -> str:
    """Stable text projection of one 0.6 judgment entry (used for hashing and rendering)."""
    if isinstance(item, str):
        return item.strip()
    if not isinstance(item, dict):
        return str(item).strip()
    core_expr = item.get("core_expression") if isinstance(item.get("core_expression"), dict) else {}
    stmt = str(item.get("statement") or core_expr.get("statement") or "").strip()
    focus = str(item.get("focus") or "").strip()
    if stmt and focus and stmt != focus:
        return f"{focus} — {stmt}"
    if stmt:
        return stmt
    if focus:
        return focus
    return _stringify(item).strip()


def adopted_items(record: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    """**只读投影**：这一份激活资产的 capsule 里被渲染出来的判断条目，逐条给稳定坐标。

    形状：``[{"section": "axioms", "index": 1, "digest": "<sha256 前 12 位>"}, …]``
    （0.6 ``judgments[]`` 条目带稳定 ``judgment_id`` 坐标字段）。
    **不复制正文**（正文已经在注入的 capsule 块里），**只给"这一轮采用了哪几条"的坐标**，
    所以它既小又稳定；**来源就是注入时已经选中的那几条**（同一份 `capsule_summary`）。
    ``digest`` 让"同一条目"在两侧可核对（不依赖对方格式）。
    """
    if not isinstance(record, dict):
        return []
    compact = _dig_compact(record.get("capsule_summary") or {})
    if not compact:
        return []
    out: list[dict[str, Any]] = []
    hq = compact.get("highest_question") or compact.get("highestQuestion")
    if hq:
        out.append({"section": "highest_question", "index": 1, "digest": _item_digest(str(hq))})
    for section in _ITEM_SECTIONS:
        value = compact.get(section)
        if isinstance(value, list):
            for index, item in enumerate(value, 1):
                text = _judgment_text(item) if section == "judgments" else _stringify(item)
                if text:
                    coord: dict[str, Any] = {
                        "section": section,
                        "index": index,
                        "digest": _item_digest(text),
                    }
                    if section == "judgments" and isinstance(item, dict):
                        jid = item.get("id") or item.get("judgment_id")
                        if isinstance(jid, str) and jid:
                            coord["judgment_id"] = jid
                    out.append(coord)
        elif isinstance(value, str) and value:
            out.append({"section": section, "index": 1, "digest": _item_digest(value)})
    return out


def active_asset_meta(workspace: str | Path) -> Optional[dict[str, Any]]:
    """Identity of the workspace's active judgment asset — the SAME record whose
    capsule is injected into engine instructions at build time.

    Returns ``{asset_id, title, version}`` (title best-effort) or ``None``，**并加两个只读投影**：

    * **数据位 1（第 155 件）· ``path``**：这份资产在**本机的路径** ——
      **不新增状态**，直接投影激活账里的 ``active``（`KdnaActivationStore.activate()` 写的就是
      resolve 过的绝对路径）。运维/面板由此能回答"这一轮用的是哪个文件"。
    * **数据位 3（第 155 件）· ``adopted``**：条目级坐标清单（见 :func:`adopted_items`）。

    两个字段都是**只读投影**：拿不到就不放（键直接不出现），调用方无需为空值分支。
    This is the per-turn attribution source: it reflects exactly what the engine
    carries, not the current activation ledger (a mid-session activation does not
    rebuild the cached engine's instructions).
    """
    ledger = _load_ledger(workspace)
    if not ledger:
        return None
    record = _find_active(ledger)
    if record is None:
        return None
    return _asset_meta(ledger, record)


def _asset_meta(ledger: dict[str, Any], record: dict[str, Any]) -> Optional[dict[str, Any]]:
    identity = record.get("identity") or {}
    asset_id = identity.get("asset_id") or record.get("asset_id") or None
    version = identity.get("version") or record.get("version") or None
    title = identity.get("title") or record.get("title") or record.get("name") or None
    if asset_id is None and title is None:
        return None
    meta: dict[str, Any] = {"asset_id": asset_id, "title": title, "version": version}
    capsule = record.get("capsule_summary")
    if record.get("engine") == "kdna-native" and isinstance(capsule, dict):
        if isinstance(file_sha256 := capsule.get("file_sha256"), str):
            meta["file_sha256"] = file_sha256
    active_path = ledger.get("active")
    if isinstance(active_path, str) and active_path:
        meta["path"] = active_path
    adopted = adopted_items(record)
    if adopted:
        meta["adopted"] = adopted
    return meta


def classify_injection_intent(query: Optional[str]) -> str:
    """3-way intent router for 0.6.0 active-asset consumption.

    Returns one of:
      * ``"none"``      — casual/mechanical query or explicit judgment decline (load 0 bodies);
      * ``"overview"``  — whole-asset structure/summary request (``kdna read --mode overview``);
      * ``"selective"`` — specific query needing ``catalog -> exact_selection``;
      * ``"default"``   — no query supplied (session-start bounded selective read).
    """
    if query is None:
        return "default"
    text = str(query).strip()
    if not text:
        return "none"
    lowered = text.lower()
    if lowered in _CASUAL_EXACT or _MECHANICAL_RE.match(text) or _DECLINE_RE.search(text):
        return "none"
    if _OVERVIEW_RE.search(text):
        return "overview"
    return "selective"


_QUERY_STOPWORDS = frozenset({
    # Pure grammatical English function words & interrogatives (avoid bogus overlap on "is"/"when"/etc.).
    "am", "an", "and", "are", "as", "at", "be", "by", "can", "did", "do", "does",
    "for", "from", "had", "has", "have", "how", "if", "in", "into", "is", "it",
    "its", "of", "on", "or", "that", "the", "their", "them", "there", "these",
    "they", "this", "those", "to", "was", "we", "were", "what", "when", "where",
    "which", "who", "why", "will", "with", "would", "you", "your",
    # Pure grammatical Chinese interrogatives / connectors / filler bigrams.
    "如何", "怎么", "怎样", "么样", "什么", "为什么", "为何", "是否", "哪些", "哪个",
    "哪里", "多少", "一下", "一个", "这个", "那个", "我们", "你们", "他们", "以及",
    "或者", "但是", "因为", "所以", "如果", "就是", "不是", "还是", "关于", "对于",
})


def _tokenize_query(text: str) -> set[str]:
    low = (text or "").lower()
    tokens: set[str] = set()
    for w in _WORD_RE.findall(low):
        if w not in _QUERY_STOPWORDS:
            tokens.add(w)
    for run in _CJK_RUN_RE.findall(low):
        if run not in _QUERY_STOPWORDS:
            tokens.add(run)
        for i in range(len(run) - 1):
            bg = run[i : i + 2]
            if bg not in _QUERY_STOPWORDS:
                tokens.add(bg)
    return tokens


def _catalog_has_routing_hints(catalog: list[dict[str, Any]]) -> bool:
    for row in catalog:
        if not isinstance(row, dict):
            continue
        if (
            row.get("when")
            or row.get("section")
            or row.get("has_conflict")
            or row.get("has_qualify")
            or row.get("has_boundary")
            or row.get("has_exception")
        ):
            return True
    return False


def _enrich_catalog_with_routing_hints(
    catalog: list[dict[str, Any]],
    *,
    sections: Optional[list[dict[str, Any]]] = None,
    compact_catalog_res: Optional[dict[str, Any]] = None,
) -> list[dict[str, Any]]:
    """Merge ``--mode catalog --compact`` routing hints (``when``, ``section``, brake flags)
    and section titles/numbers into catalog entries without mutating cached inputs."""
    compact_ok = isinstance(compact_catalog_res, dict) and compact_catalog_res.get("ok") is True
    compact_rows = (
        compact_catalog_res.get("catalog")
        if compact_ok and isinstance(compact_catalog_res.get("catalog"), list)
        else []
    )
    compact_sections = (
        compact_catalog_res.get("sections")
        if compact_ok and isinstance(compact_catalog_res.get("sections"), list)
        else None
    )
    routing_summary = (
        compact_catalog_res.get("catalog_routing_summary")
        if compact_ok and isinstance(compact_catalog_res.get("catalog_routing_summary"), dict)
        else None
    )
    all_have_boundary = bool(routing_summary and routing_summary.get("all_have_boundary") is True)

    compact_by_id: dict[str, dict[str, Any]] = {}
    for row in compact_rows:
        if isinstance(row, dict) and isinstance(row.get("judgment_id"), str) and row["judgment_id"]:
            compact_by_id[row["judgment_id"]] = row

    section_text_by_id: dict[str, str] = {}
    effective_sections = compact_sections if compact_sections else (sections if isinstance(sections, list) else [])
    for sec in effective_sections:
        if not isinstance(sec, dict):
            continue
        parts: list[str] = []
        for field in ("number", "title", "id"):
            val = str(sec.get(field) or "").strip()
            if val and val not in parts and not any(val in existing for existing in parts):
                parts.append(val)
        sec_text = " ".join(parts)
        if not sec_text:
            continue
        for jid in sec.get("judgment_ids") or []:
            if isinstance(jid, str) and jid and jid not in section_text_by_id:
                section_text_by_id[jid] = sec_text

    base_rows = catalog if catalog else compact_rows
    enriched: list[dict[str, Any]] = []
    for row in base_rows:
        if not isinstance(row, dict):
            continue
        jid = row.get("judgment_id")
        if not isinstance(jid, str) or not jid:
            continue
        merged = dict(row)
        hint_row = compact_by_id.get(jid)
        if hint_row:
            if not merged.get("focus") and hint_row.get("focus"):
                merged["focus"] = hint_row["focus"]
            if not merged.get("when") and hint_row.get("when"):
                merged["when"] = hint_row["when"]
            if not merged.get("section") and hint_row.get("section"):
                merged["section"] = hint_row["section"]
            for flag in ("has_conflict", "has_qualify", "has_boundary", "has_exception"):
                if hint_row.get(flag) is True:
                    merged[flag] = True
        if all_have_boundary and not merged.get("has_boundary"):
            merged["has_boundary"] = True
        sec_text = section_text_by_id.get(jid)
        if sec_text:
            existing_sec = str(merged.get("section") or "").strip()
            if not existing_sec:
                merged["section"] = sec_text
            elif existing_sec not in sec_text and sec_text not in existing_sec:
                merged["section"] = f"{existing_sec} {sec_text}"
            elif existing_sec in sec_text:
                merged["section"] = sec_text
        enriched.append(merged)
    return enriched


def _select_catalog_ids(
    catalog: list[dict[str, Any]],
    query: Optional[str],
    *,
    limit: int,
) -> list[str]:
    """Deterministically choose real judgment IDs matching ``query`` (never invent IDs).

    When ``query`` has 0 token overlap with the catalog (or is empty/absent),
    cleanly abstains and returns ``[]`` — never falls back to a catalog prefix.
    """
    if limit <= 0 or not query or not str(query).strip():
        return []
    valid_rows = [
        row for row in catalog
        if isinstance(row, dict) and isinstance(row.get("judgment_id"), str) and row["judgment_id"]
    ]
    if not valid_rows:
        return []
    q_tokens = _tokenize_query(str(query))
    if not q_tokens:
        return []
    scored: list[tuple[int, int, int, str]] = []
    for idx, row in enumerate(valid_rows):
        jid = row["judgment_id"]
        jid_slug = jid.split(":", 1)[1] if ":" in jid else jid
        focus = str(row.get("focus") or "")
        when = str(row.get("when") or "")
        section = str(row.get("section") or "")
        primary_tokens = _tokenize_query(f"{jid_slug} {focus} {when}")
        section_tokens = _tokenize_query(section)
        row_tokens = primary_tokens | section_tokens
        overlap = len(q_tokens & row_tokens)
        if overlap > 0:
            primary_overlap = len(q_tokens & primary_tokens)
            scored.append((-overlap, -primary_overlap, idx, jid))
    if not scored:
        return []
    scored.sort()
    return [jid for _, _, _, jid in scored[:limit]]


def _select_safety_brake_ids(
    catalog: list[dict[str, Any]],
    query: Optional[str],
    *,
    limit: int = 3,
) -> list[str]:
    """F-01 safety-brake abstention guard: before returning ``[]``, scan ``catalog[]``
    for safety, stop, boundary, refusal, or circuit-breaker entries when ``query``
    touches a high-risk / safety / boundary trigger."""
    if limit <= 0 or not query or not _SAFETY_QUERY_TRIGGER_RE.search(str(query)):
        return []
    valid_rows = [
        row for row in catalog
        if isinstance(row, dict) and isinstance(row.get("judgment_id"), str) and row["judgment_id"]
    ]
    if not valid_rows:
        return []
    q_tokens = _tokenize_query(str(query))
    candidates: list[tuple[int, int, int, int, str]] = []
    for idx, row in enumerate(valid_rows):
        jid = row["judgment_id"]
        text = f"{jid} {row.get('focus') or ''} {row.get('when') or ''} {row.get('section') or ''}"
        has_safety_cue = bool(_SAFETY_CATALOG_ENTRY_RE.search(text))
        has_brake_flag = bool(row.get("has_conflict") or row.get("has_boundary") or row.get("has_exception"))
        if not has_safety_cue:
            continue
        overlap = len(q_tokens & _tokenize_query(text))
        # Prioritize entries with explicit lexical cue match + brake flags + safety wording
        candidates.append((
            -overlap,
            0 if has_brake_flag else 1,
            0 if row.get("has_conflict") else 1,
            idx,
            jid,
        ))
    if not candidates:
        return []
    candidates.sort()
    return [jid for _, _, _, _, jid in candidates[: min(limit, 3)]]


def _is_asset_metadata_query(
    query: Optional[str],
    asset_info: dict[str, Any],
    record: dict[str, Any],
) -> bool:
    """F-02 classifier: detect when the user asks about the active asset's identity,
    author, title, version, or license without needing full judgment bodies."""
    if not query or not str(query).strip():
        return False
    text = str(query).strip()
    if not _ASSET_METADATA_QUERY_RE.search(text):
        return False
    if _ASSET_SELF_REF_RE.search(text):
        return True
    identity = record.get("identity") or {}
    low = text.lower()
    for raw in (
        asset_info.get("title"),
        asset_info.get("asset_id"),
        identity.get("title"),
        identity.get("asset_id"),
        record.get("title"),
        record.get("asset_id"),
        (asset_info.get("creator") or {}).get("name") if isinstance(asset_info.get("creator"), dict) else asset_info.get("creator"),
    ):
        if isinstance(raw, str):
            tok = raw.strip().lower()
            if len(tok) >= 3 and tok in low:
                return True
            if ":" in tok:
                slug = tok.split(":", 1)[1]
                if len(slug) >= 3 and slug in low:
                    return True
    return False


def _render_asset_metadata_only_block(
    record: dict[str, Any],
    overview_res: dict[str, Any],
    *,
    catalog_res: Optional[dict[str, Any]] = None,
    max_bytes: int = _ASSET_METADATA_MAX_BYTES,
) -> str:
    """F-02 bounded (~300–450 B, <= 512 B) verified ``catalog.asset`` identity header.

    Eliminates author/title/version amnesia on zero-judgment turns with 0 ``exact_selection`` cost.
    """
    identity = record.get("identity") or {}
    cat_asset = (
        catalog_res.get("asset")
        if isinstance(catalog_res, dict) and isinstance(catalog_res.get("asset"), dict)
        else {}
    )
    ov_asset = overview_res.get("asset") if isinstance(overview_res.get("asset"), dict) else {}
    asset_info = {**identity, **ov_asset, **cat_asset}
    asset_id = str(asset_info.get("asset_id") or record.get("asset_id") or "unknown").strip()
    version = str(asset_info.get("asset_version") or asset_info.get("version") or record.get("version") or "").strip()
    title = str(asset_info.get("title") or record.get("title") or "").strip()
    creator_raw = asset_info.get("creator")
    creator = (
        str(creator_raw.get("name") or creator_raw.get("id") or "").strip()
        if isinstance(creator_raw, dict)
        else str(creator_raw or "").strip()
    )
    lic_raw = asset_info.get("license")
    lic = (
        str(lic_raw.get("identifier") or lic_raw.get("uri") or "").strip()
        if isinstance(lic_raw, dict)
        else str(lic_raw or "").strip()
    )
    digest = str(
        (catalog_res or {}).get("artifact_digest")
        or overview_res.get("artifact_digest")
        or identity.get("digest")
        or record.get("digest")
        or ""
    ).strip()
    raw_summary = str(asset_info.get("summary") or "").strip()
    summary = re.sub(r"\s+", " ", raw_summary) if raw_summary else ""

    lines = ["## Active KDNA asset metadata (0 judgments loaded)"]
    if title:
        lines.append(f"- Title: {title}")
    lines.append(f"- Asset: {asset_id}" + (f"@{version}" if version else ""))
    if creator:
        lines.append(f"- Author: {creator}")
    if lic:
        lines.append(f"- License: {lic}")
    if digest:
        lines.append(f"- Digest: {digest[:23]}")
    if summary:
        base_bytes = len(("\n".join(lines) + "\n- Summary: ").encode("utf-8"))
        remaining = max_bytes - base_bytes
        if remaining >= 24:
            clipped = ""
            for ch in summary:
                if len((clipped + ch).encode("utf-8")) > remaining - 3:
                    break
                clipped += ch
            if clipped.strip():
                suffix = "…" if len(clipped) < len(summary) else ""
                lines.append(f"- Summary: {clipped.rstrip()}{suffix}")
    out = "\n".join(lines)
    while len(out.encode("utf-8")) > max_bytes and len(lines) > 2:
        lines.pop()
        out = "\n".join(lines)
    return out


def _extract_statement_list(raw: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    if isinstance(raw, dict) and "value" in raw:
        raw = raw.get("value")
    if isinstance(raw, list):
        for item in raw:
            text = ""
            if isinstance(item, str):
                text = item.strip()
            elif isinstance(item, dict):
                text = str(item.get("statement") or item.get("text") or "").strip()
            if text and text not in seen:
                seen.add(text)
                out.append(text)
    elif isinstance(raw, str) and raw.strip():
        out.append(raw.strip())
    return out


def _extract_exception_list(raw: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    if isinstance(raw, dict) and "value" in raw:
        raw = raw.get("value")
    if isinstance(raw, list):
        for item in raw:
            text = ""
            if isinstance(item, str):
                text = item.strip()
            elif isinstance(item, dict):
                when_raw = item.get("when")
                when = (
                    str(when_raw.get("statement") or when_raw.get("id") or "").strip()
                    if isinstance(when_raw, dict)
                    else str(when_raw or "").strip()
                )
                stmt = str(item.get("statement") or item.get("text") or "").strip()
                eff = item.get("effect")
                eff_kind = str(eff.get("kind") or "").strip() if isinstance(eff, dict) else str(item.get("then") or "").strip()
                bits = []
                if when:
                    bits.append(f"When: {when}")
                if stmt:
                    bits.append(stmt)
                if eff_kind:
                    bits.append(f"[{eff_kind}]")
                text = " — ".join(bits)
            if text and text not in seen:
                seen.add(text)
                out.append(text)
    return out


def _normalize_compact_relationships(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    for rel in raw:
        if not isinstance(rel, dict):
            continue
        kind_raw = rel.get("kind")
        kind = str(kind_raw.get("term") or "").strip() if isinstance(kind_raw, dict) else str(kind_raw or "").strip()
        if not kind:
            continue
        participants: list[str] = []
        raw_parts = rel.get("participants")
        if isinstance(raw_parts, list):
            for p in raw_parts:
                if isinstance(p, dict) and p.get("judgment_ref"):
                    role_raw = p.get("role")
                    role = str(role_raw.get("term") or "").strip() if isinstance(role_raw, dict) else str(role_raw or "").strip()
                    ref = str(p["judgment_ref"]).strip()
                    participants.append(f"{role}:{ref}" if role else ref)
        if not participants:
            for key in ("from", "to", "side_a", "side_b", "qualifier", "qualified"):
                val = rel.get(key)
                if isinstance(val, str) and val.strip():
                    participants.append(f"{key}:{val.strip()}")
        stmt = str(rel.get("statement") or rel.get("note") or "").strip()
        item: dict[str, Any] = {"kind": kind}
        if participants:
            item["participants"] = participants
        if stmt:
            item["statement"] = stmt
        out.append(item)
    return out


def _project_judgment_entry(item: dict[str, Any]) -> Optional[dict[str, Any]]:
    jid = str(item.get("id") or item.get("judgment_id") or "").strip()
    if not jid:
        return None
    focus = str(item.get("focus") or "").strip()
    body = item.get("body") if isinstance(item.get("body"), dict) else {}
    core_expr = body.get("core_expression") if isinstance(body.get("core_expression"), dict) else {}
    stmt = str(
        core_expr.get("statement")
        or item.get("statement")
        or body.get("statement")
        or ""
    ).strip()
    scope_raw = body.get("scope") if body else item.get("scope")
    scope = (
        str(scope_raw.get("statement") or "").strip()
        if isinstance(scope_raw, dict)
        else (str(scope_raw).strip() if isinstance(scope_raw, str) else "")
    )
    j_boundaries = _extract_statement_list(body.get("boundaries")) or _extract_statement_list(item.get("boundaries"))
    j_exceptions = _extract_exception_list(body.get("exceptions")) or _extract_exception_list(item.get("exceptions"))
    j_misuse = _extract_statement_list(body.get("misuse")) or _extract_statement_list(item.get("misuse"))
    entry: dict[str, Any] = {
        "id": jid,
        "focus": focus,
        "statement": stmt,
    }
    if scope:
        entry["scope"] = scope
    if j_boundaries:
        entry["boundaries"] = j_boundaries
    if j_exceptions:
        entry["exceptions"] = j_exceptions
    if j_misuse:
        entry["misuse"] = j_misuse
    return entry


def _compact_view_to_compact_dict(
    overview_res: dict[str, Any],
    exact_res: Optional[dict[str, Any]],
) -> dict[str, Any]:
    """Convert KDNA CLI overview / compact exact_selection into the standard compact dict.

    Preserves the full RFC-0005 Tier-0 safety floor: asset & per-judgment
    ``boundaries`` / ``exceptions`` / ``misuse``, ``related_judgments`` brake
    neighbors, and ``relationships`` (``conflict`` / ``qualify`` brakes).
    Falls back to nested ``payload`` dicts if a caller passed an unpromoted envelope.
    """
    ov_payload = overview_res.get("payload") if isinstance(overview_res, dict) and isinstance(overview_res.get("payload"), dict) else {}
    ex_payload = exact_res.get("payload") if isinstance(exact_res, dict) and isinstance(exact_res.get("payload"), dict) else {}

    def _pick(src: Optional[dict[str, Any]], payload: dict[str, Any], key: str) -> Any:
        if isinstance(src, dict) and src.get(key) is not None:
            return src.get(key)
        return payload.get(key)

    decl_raw = _pick(exact_res, ex_payload, "declarations")
    declarations = decl_raw if isinstance(decl_raw, dict) else {}
    boundaries = _extract_statement_list(declarations.get("boundaries")) or _extract_statement_list(
        _pick(overview_res, ov_payload, "boundaries")
    )
    misuse = _extract_statement_list(declarations.get("misuse")) or _extract_statement_list(
        _pick(overview_res, ov_payload, "misuse")
    )

    hq_raw = declarations.get("highest_question") or _pick(exact_res, ex_payload, "highest_question")
    hq = (
        str(hq_raw.get("value") or "").strip()
        if isinstance(hq_raw, dict)
        else (str(hq_raw).strip() if isinstance(hq_raw, str) else "")
    )

    judgments_out: list[dict[str, Any]] = []
    raw_judgments = _pick(exact_res, ex_payload, "judgments")
    if isinstance(raw_judgments, list):
        for item in raw_judgments:
            if not isinstance(item, dict):
                continue
            proj = _project_judgment_entry(item)
            if proj is not None:
                judgments_out.append(proj)

    related_out: list[dict[str, Any]] = []
    raw_related = _pick(exact_res, ex_payload, "related_judgments")
    if isinstance(raw_related, list):
        for item in raw_related:
            if not isinstance(item, dict):
                continue
            proj = _project_judgment_entry(item)
            if proj is not None:
                related_out.append(proj)

    relationships_out = _normalize_compact_relationships(
        _pick(exact_res, ex_payload, "relationships")
    )

    compact: dict[str, Any] = {
        "boundaries": boundaries,
        "misuse": misuse,
        "judgments": judgments_out,
    }
    if related_out:
        compact["related_judgments"] = related_out
    if relationships_out:
        compact["relationships"] = relationships_out
    if hq:
        compact["highest_question"] = hq
    value_order = _pick(exact_res, ex_payload, "value_order") or _pick(overview_res, ov_payload, "value_order")
    if isinstance(value_order, list) and value_order:
        compact["value_order"] = value_order
    return compact


def _render_overview_only_block(
    record: dict[str, Any],
    overview_res: dict[str, Any],
    *,
    compact: bool,
    two_step: bool = True,
) -> str:
    """Render bounded whole-asset overview (boundaries, misuse, sections, catalog) with zero fabricated citations."""
    identity = record.get("identity") or {}
    asset_info = overview_res.get("asset") if isinstance(overview_res.get("asset"), dict) else {}
    asset_id = asset_info.get("asset_id") or identity.get("asset_id") or record.get("asset_id") or "unknown"
    version = asset_info.get("asset_version") or identity.get("version") or record.get("version") or ""
    title = asset_info.get("title") or identity.get("title") or record.get("title") or ""
    digest = overview_res.get("artifact_digest") or identity.get("digest") or record.get("digest") or ""

    compact_dict = _compact_view_to_compact_dict(overview_res, None)
    warnings = _render_warnings(compact_dict)

    body_lines: list[str] = []
    sections = overview_res.get("sections")
    if isinstance(sections, list) and sections:
        sec_titles = [
            str(s.get("title") or s.get("id") or "").strip()
            for s in sections[:12]
            if isinstance(s, dict)
        ]
        sec_titles = [s for s in sec_titles if s]
        if sec_titles:
            body_lines.append("**Sections:** " + " | ".join(sec_titles))
    catalog = overview_res.get("catalog")
    if isinstance(catalog, list) and catalog:
        body_lines.append("**Catalog topics (overview only; full judgment bodies not loaded):**")
        for row in catalog[: (10 if compact else 25)]:
            if isinstance(row, dict) and row.get("judgment_id"):
                focus = str(row.get("focus") or "").strip()
                body_lines.append(f"- {row['judgment_id']}: {focus}" if focus else f"- {row['judgment_id']}")
    body = "\n".join(body_lines)

    if compact:
        header = "\n".join([
            "## Active KDNA judgment asset (overview)",
            f"A judgment asset is ACTIVE: **{asset_id}** (mode: `overview` — structure and safety boundaries only).",
        ])
        footer = _COMPACT_TAIL_ANCHOR if two_step else ""
        return _assemble_bounded_block(
            header=header,
            warnings=warnings,
            body=body,
            footer=footer,
            max_chars=_COMPACT_MAX_CHARS,
            truncation_marker=_COMPACT_TRUNCATION_MARKER,
        )

    lines = [
        "## Active KDNA judgment asset",
        f"A judgment asset is ACTIVE in this workspace: **{asset_id}**"
        + (f" v{version}" if version else "")
        + (f" — {title}" if title else "")
        + ".",
        "Its whole-asset overview (loaded via the official 0.6.0 `kdna read --mode overview --budget-strategy degrade` contract) follows. "
        "Cite specific judgment IDs as applied ONLY when their bodies are loaded via `exact_selection`.",
    ]
    if digest:
        lines.append(f"Provenance digest: `{digest}`")
    return _assemble_bounded_block(
        header="\n".join(lines),
        warnings=warnings,
        body=body,
        footer=_FULL_TAIL_ANCHOR,
        max_chars=_MAX_CHARS,
        truncation_marker=_FULL_TRUNCATION_MARKER,
    )


def _render_unmatched_routing_pointer(
    record: dict[str, Any],
    overview_res: dict[str, Any],
) -> str:
    """Return a lightweight <=320-char routing pointer with zero bodies or boundary lists."""
    identity = record.get("identity") or {}
    asset_info = overview_res.get("asset") if isinstance(overview_res.get("asset"), dict) else {}
    asset_id = str(
        asset_info.get("asset_id") or identity.get("asset_id") or record.get("asset_id") or "unknown"
    ).strip()
    title = str(asset_info.get("title") or identity.get("title") or record.get("title") or asset_id).strip()
    raw_summary = asset_info.get("summary") or identity.get("summary") or ""
    summary = str(raw_summary).strip().splitlines()[0][:80] if raw_summary else ""
    domain_hint = f" — {summary}" if summary and summary != title else ""
    pointer = (
        f"Active KDNA asset: {title} ({asset_id}){domain_hint}. "
        "No direct keyword hit; if relevant to this domain, call `kdna_catalog` then "
        "`kdna_exact_selection`. If clearly unrelated, ignore it and do not cite it."
    )
    return pointer[:320]


def _render_safe_fallback_block(
    record: dict[str, Any],
    *,
    error_code: str,
    error_message: str,
) -> str:
    """Explicit safe fallback on live 0.6.0 CLI read failure — zero fabricated judgment citations."""
    identity = record.get("identity") or {}
    asset_id = identity.get("asset_id") or record.get("asset_id") or "unknown"
    version = identity.get("version") or record.get("version") or ""
    lines = [
        "## Active KDNA judgment asset (unavailable)",
        f"A judgment asset is registered in this workspace: **{asset_id}**"
        + (f" v{version}" if version else "")
        + ".",
        f"Selective read could not load judgment bodies (`{error_code}`: {error_message}).",
        "Do NOT fabricate or cite any judgment IDs or rules from memory; tell the user the active asset could not be read.",
    ]
    return "\n".join(lines)


def _resolve_asset_passphrase(record: dict[str, Any], password: Optional[str]) -> Optional[str]:
    if isinstance(password, str) and password:
        return password
    env_name = record.get("password_env")
    if isinstance(env_name, str) and env_name.strip() and "\x00" not in env_name:
        val = os.environ.get(env_name.strip())
        if val:
            return val
    return None


def _try_native_selective_read(
    workspace: str | Path,
    ledger: dict[str, Any],
    record: dict[str, Any],
    *,
    compact: bool,
    two_step: bool = True,
    query: Optional[str] = None,
    budget_bytes: Optional[int] = None,
    password: Optional[str] = None,
) -> Optional[tuple[str, Optional[dict[str, Any]]]]:
    """Perform genuine 0.6.0 selective reading via bound ``kdna_native`` CLI when applicable.

    Returns ``None`` when the record is synthetic/non-0.6.0 or when the CLI binary is
    unavailable (allowing clean fallback to the previously authorized ledger capsule).
    When the CLI runs against an existing 0.6.0 file and returns an explicit read/auth/
    container error, returns an explicit safe fallback with zero fabricated citations.
    """
    active_path = ledger.get("active") or record.get("path")
    if not isinstance(active_path, str) or not active_path:
        return None
    asset_file = Path(active_path)
    if not asset_file.is_file():
        return None
    if record.get("engine") != "kdna-native":
        return None

    from .tools import kdna_native as _native

    intent = classify_injection_intent(query)
    meta = _asset_meta(ledger, record)
    if intent == "none":
        if meta is not None:
            meta["adopted"] = []
            meta["injection_mode"] = "none"
            meta["zero_selection_state"] = "out_of_domain"
        return "", meta

    resolved_password = _resolve_asset_passphrase(record, password)
    ws_str = str(workspace)
    ov_budget = budget_bytes or _SELECTIVE_OVERVIEW_BUDGET_BYTES
    ov = _cached_native_overview(
        _native,
        asset_file,
        budget=ov_budget,
        workspace=ws_str,
        passphrase=resolved_password,
    )
    if ov.get("ok") is not True:
        err_code = str(ov.get("error") or ov.get("status") or "KDNA_SELECTIVE_READ_FAILED")
        if err_code in ("KDNA_CLI_UNAVAILABLE", "KDNA_NODE_UNAVAILABLE") and query is None:
            return None
        if err_code == "KDNA_PASSWORD_REQUIRED":
            err_msg = "Encrypted 0.6.0 .kdna asset requires an unlock passphrase before reading."
        else:
            err_msg = str(ov.get("message") or ov.get("stderr") or err_code)
        if meta is not None:
            meta["adopted"] = []
            meta["injection_mode"] = "fallback"
            meta["selective_error"] = err_code
        return _render_safe_fallback_block(record, error_code=err_code, error_message=err_msg), meta

    if intent == "overview":
        block = _render_overview_only_block(record, ov, compact=compact, two_step=two_step)
        if meta is not None:
            meta["adopted"] = []
            meta["injection_mode"] = "overview"
            if isinstance(ov.get("artifact_digest"), str) and ov["artifact_digest"].startswith("sha256:"):
                meta["file_sha256"] = ov["artifact_digest"][7:]
        return block, meta

    if intent == "default":
        activated_compact = _dig_compact(record.get("capsule_summary") or {})
        if activated_compact.get("judgments") or activated_compact.get("axioms"):
            block = (
                render_compact_block(record, two_step=two_step)
                if compact
                else _format_block(record)
            )
            if meta is not None:
                meta["injection_mode"] = "default"
                if meta.get("adopted"):
                    meta["adopted"] = [
                        item for item in meta["adopted"]
                        if not item.get("judgment_id") or f"[{item['judgment_id']}]" in block
                    ]
            return block, meta
        block = _render_overview_only_block(record, ov, compact=compact, two_step=two_step)
        if meta is not None:
            meta["adopted"] = []
            meta["injection_mode"] = "overview"
        return block, meta

    catalog = ov.get("catalog") if isinstance(ov.get("catalog"), list) else []
    asset_info = ov.get("asset") if isinstance(ov.get("asset"), dict) else {}
    asset_id = str(asset_info.get("asset_id") or (meta or {}).get("asset_id") or "").strip()
    asset_version = str(asset_info.get("asset_version") or (meta or {}).get("version") or "").strip()
    cat_res: Optional[dict[str, Any]] = None

    # F-02 3-state zero-entry fast path: author/title/version/license inquiry needs ONLY
    # the verified ~400 B `catalog.asset` identity header — 0 exact_selection calls!
    if _is_asset_metadata_query(query, asset_info, record):
        meta_block = _render_asset_metadata_only_block(record, ov, catalog_res=cat_res)
        if meta is not None:
            meta["adopted"] = []
            meta["injection_mode"] = "asset_metadata_only"
            meta["zero_selection_state"] = "asset_metadata_only"
            meta["exact_selection_skipped"] = True
            meta["injected_metadata_bytes"] = len(meta_block.encode("utf-8"))
        return meta_block, meta

    if not catalog or not asset_id or not asset_version:
        cat_res = _cached_native_catalog(
            _native,
            asset_file,
            budget=max(ov_budget, _SELECTIVE_CATALOG_BUDGET_BYTES),
            workspace=ws_str,
            passphrase=resolved_password,
        )
        if cat_res.get("ok") is True:
            catalog = cat_res.get("catalog") if isinstance(cat_res.get("catalog"), list) else catalog
            cat_asset = cat_res.get("asset") if isinstance(cat_res.get("asset"), dict) else {}
            asset_id = asset_id or str(cat_asset.get("asset_id") or "").strip()
            asset_version = asset_version or str(cat_asset.get("asset_version") or "").strip()

    all_catalog_ids = [
        str(row["judgment_id"])
        for row in catalog
        if isinstance(row, dict) and isinstance(row.get("judgment_id"), str) and row["judgment_id"]
    ]
    ex_budget = budget_bytes or _SELECTIVE_EXACT_BUDGET_BYTES
    exact_res: Optional[dict[str, Any]] = None
    injection_mode = "exact_selection"

    # Small assets (<= 25 judgments): prefer single-step full read (<= 32 KiB) so
    # cross-language / synonym queries are never silently dropped by 2-char bigrams.
    if 0 < len(all_catalog_ids) <= 25 and asset_id and asset_version:
        candidate = _cached_native_exact_selection(
            _native,
            asset_file,
            asset_id=asset_id,
            asset_version=asset_version,
            selected_ids=all_catalog_ids,
            budget=ex_budget,
            workspace=ws_str,
            passphrase=resolved_password,
        )
        if candidate.get("ok") is True:
            cand_bytes = len(json.dumps(candidate, ensure_ascii=False).encode("utf-8"))
            if cand_bytes <= 32_768:
                exact_res = candidate
                injection_mode = "read_all"

    if exact_res is None:
        # Overview catalog omits routing hints (when, section, brake flags); fetch the
        # cached `--mode catalog --view body --compact` view so >25J (or >32 KiB) routing
        # matches `when` cues and section labels instead of degrading to `focus`-only bigrams.
        if cat_res is None and catalog and not _catalog_has_routing_hints(catalog):
            cat_res = _cached_native_catalog(
                _native,
                asset_file,
                budget=max(ov_budget, _SELECTIVE_CATALOG_BUDGET_BYTES),
                workspace=ws_str,
                passphrase=resolved_password,
            )
        routing_catalog = _enrich_catalog_with_routing_hints(
            catalog,
            sections=ov.get("sections") if isinstance(ov.get("sections"), list) else None,
            compact_catalog_res=cat_res,
        )
        query_limit = _SELECTIVE_COMPACT_MAX_JUDGMENTS if compact else _SELECTIVE_QUERY_MAX_JUDGMENTS
        selected_ids = _select_catalog_ids(routing_catalog, query, limit=query_limit)
        # F-01 safety-brake gate: before returning [], scan catalog[] for safety/stop/boundary
        # entries when query touches a safety/refusal/bypass trigger.
        safety_routed = False
        if not selected_ids:
            safety_ids = _select_safety_brake_ids(routing_catalog, query, limit=query_limit)
            if safety_ids:
                selected_ids = safety_ids
                safety_routed = True
        if not selected_ids:
            # For selective-intent queries against >25-judgment assets with 0 lexical overlap
            # (including same-language colloquial synonyms and cross-language queries), emit a
            # lightweight <=320-char routing pointer without dumping full overview boundaries.
            if all_catalog_ids:
                pointer = _render_unmatched_routing_pointer(record, ov)
                if meta is not None:
                    meta["adopted"] = []
                    meta["injection_mode"] = "catalog_unmatched"
                    meta["zero_selection_state"] = "out_of_domain"
                return pointer, meta
            if meta is not None:
                meta["adopted"] = []
                meta["injection_mode"] = "none"
                meta["zero_selection_state"] = "out_of_domain"
            return "", meta
        if not asset_id or not asset_version:
            block = _render_overview_only_block(record, ov, compact=compact, two_step=two_step)
            if meta is not None:
                meta["adopted"] = []
                meta["injection_mode"] = "overview"
            return block, meta

        exact_res = _cached_native_exact_selection(
            _native,
            asset_file,
            asset_id=asset_id,
            asset_version=asset_version,
            selected_ids=selected_ids,
            budget=ex_budget,
            workspace=ws_str,
            passphrase=resolved_password,
        )
        if exact_res.get("ok") is not True and len(selected_ids) > 2:
            exact_res = _cached_native_exact_selection(
                _native,
                asset_file,
                asset_id=asset_id,
                asset_version=asset_version,
                selected_ids=selected_ids[:2],
                budget=min(_SELECTIVE_MAX_BUDGET_BYTES, max(ex_budget, _SELECTIVE_EXACT_BUDGET_BYTES)),
                workspace=ws_str,
                passphrase=resolved_password,
            )
    if exact_res.get("ok") is not True:
        block = _render_overview_only_block(record, ov, compact=compact, two_step=two_step)
        if meta is not None:
            meta["adopted"] = []
            meta["injection_mode"] = "fallback"
            meta["selective_error"] = str(exact_res.get("error") or exact_res.get("status") or "exact_selection_failed")
        return block, meta

    compact_dict = _compact_view_to_compact_dict(ov, exact_res)
    synthetic_record = {
        **record,
        "identity": {
            **(record.get("identity") or {}),
            "asset_id": asset_id,
            "version": asset_version,
            "title": asset_info.get("title") or (record.get("identity") or {}).get("title") or record.get("title"),
            "digest": exact_res.get("artifact_digest") or ov.get("artifact_digest") or (record.get("identity") or {}).get("digest") or record.get("digest"),
        },
        "capsule_summary": {"context": compact_dict},
    }
    block = (
        render_compact_block(synthetic_record, two_step=two_step)
        if compact
        else _format_block(synthetic_record)
    )
    if meta is not None:
        meta["injection_mode"] = injection_mode
        if "safety_routed" in locals() and safety_routed:
            meta["safety_brake_routed"] = True
        loaded_adopted = adopted_items(synthetic_record)
        if loaded_adopted:
            j_section = (
                block.split("**Judgments:**", 1)[1]
                if "**Judgments:**" in block
                else (
                    block.split("**Related brake judgments:**", 1)[1]
                    if "**Related brake judgments:**" in block
                    else ""
                )
            )
            meta["adopted"] = [
                item for item in loaded_adopted
                if not item.get("judgment_id")
                or re.search(
                    rf"^(?:\d+\.|-) \[{re.escape(str(item['judgment_id']))}\] ",
                    j_section,
                    flags=re.MULTILINE,
                )
            ]
    return block, meta


def active_capsule_context(
    workspace: str | Path,
    *,
    compact: bool = False,
    query: Optional[str] = None,
    budget_bytes: Optional[int] = None,
    password: Optional[str] = None,
) -> tuple[str, Optional[dict[str, Any]]]:
    """Freeze the rendered capsule and its source from the active record.

    For Container 0.6.0 assets backed by the pinned CLI, executes genuine
    3-way selective reading (``none`` / ``overview`` / ``read_all`` or ``catalog -> exact_selection``
    with ``--compact --budget-strategy degrade``) with explicit safe fallback
    (zero fabricated citations on error).
    """
    ledger = _load_ledger(workspace)
    record = _find_active(ledger) if ledger else None
    if record is None:
        return "", None
    selective = _try_native_selective_read(
        workspace,
        ledger,
        record,
        compact=compact,
        query=query,
        budget_bytes=budget_bytes,
        password=password,
    )
    if selective is not None:
        return selective
    block = render_compact_block(record) if compact else _format_block(record)
    meta = _asset_meta(ledger, record)
    if meta and meta.get("file_sha256") and meta.get("adopted"):
        meta["adopted"] = [item for item in meta["adopted"]
                           if not item.get("judgment_id") or f"[{item['judgment_id']}]" in block]
    return block, meta


def active_capsule_block(
    workspace: str | Path,
    *,
    compact: bool = False,
    two_step: bool = True,
    query: Optional[str] = None,
    budget_bytes: Optional[int] = None,
    password: Optional[str] = None,
) -> str:
    """Return a system-prompt block for the workspace's active KDNA asset.

    Returns ``""`` when nothing is active or the ledger is unreadable —
    callers can append unconditionally.

    ``compact=True`` uses the small-model rendering mode (~1500 chars, patterns
    included, optional two-step output contract) — the J-Bench injection fix.
    """
    ledger = _load_ledger(workspace)
    record = _find_active(ledger) if ledger else None
    if record is None:
        return ""
    selective = _try_native_selective_read(
        workspace,
        ledger,
        record,
        compact=compact,
        two_step=two_step,
        query=query,
        budget_bytes=budget_bytes,
        password=password,
    )
    if selective is not None:
        return selective[0]
    if compact:
        return render_compact_block(record, two_step=two_step)
    return _format_block(record)


# --------------------------------------------------------------------------- #
# internals
# --------------------------------------------------------------------------- #

def _find_active(data: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Locate the single active record in the activation ledger.

    Ledger layout (KdnaActivationStore)::

        {"assets": {"<abs_path>": record, ...}, "active": "<abs_path>"}
    """
    active_path = data.get("active")
    assets = data.get("assets")
    if isinstance(assets, dict):
        if active_path and isinstance(assets.get(active_path), dict):
            rec = assets[active_path]
            if rec.get("state") == "active":
                return rec
        # fallback: scan for any active record
        for rec in assets.values():
            if isinstance(rec, dict) and rec.get("state") == "active":
                return rec
    # flat single-record layout (defensive)
    if data.get("state") == "active":
        return data
    return None


def _trim_body(body: str, max_chars: int, marker: str) -> str:
    """Trim ``body`` to at most ``max_chars`` characters cleanly on line boundaries.

    Never leaves a dangling section heading (``**Section:**``) right before ``marker``.
    Falls back to a clean character slice when even the first content line alone exceeds
    the available text budget.
    """
    if not body or max_chars <= 0:
        return ""
    if len(body) <= max_chars:
        return body
    text_budget = max_chars - len(marker)
    if text_budget <= 0:
        return ""
    lines = body.splitlines()
    kept: list[str] = []
    used = 0
    for line in lines:
        extra = len(line) + (1 if kept else 0)
        if used + extra > text_budget:
            break
        kept.append(line)
        used += extra
    while kept and kept[-1].startswith("**") and kept[-1].endswith(":**"):
        kept.pop()
    if kept:
        prefix = "\n".join(kept).rstrip()
        if prefix:
            return prefix + marker
    sliced = body[:text_budget].rstrip()
    if not sliced:
        return ""
    return sliced + marker


def _assemble_bounded_block(
    *,
    header: str,
    warnings: str,
    body: str,
    footer: str,
    max_chars: int,
    truncation_marker: str,
) -> str:
    """Assemble ``header + warnings + body + footer`` reserving exact budget for
    ``header``, ``warnings`` (``boundaries`` + ``misuse``), and ``footer`` BEFORE
    trimming ``body``.

    ``boundaries``, ``misuse``, and ``footer`` (tail anchor) are NEVER truncated even
    when ``body`` (axioms / judgments) is arbitrarily large.
    """
    reserved_parts = [part for part in (header, warnings, footer) if part]
    base_without_body = "\n\n".join(reserved_parts)
    if not body:
        return base_without_body
    # Adding a non-empty body between (header/warnings) and footer introduces one
    # additional "\n\n" separator (2 chars).
    if len(base_without_body) + 2 + len(body) <= max_chars:
        return "\n\n".join(part for part in (header, warnings, body, footer) if part)
    remaining = max_chars - len(base_without_body) - 2
    trimmed_body = _trim_body(body, remaining, truncation_marker) if remaining > 0 else ""
    return "\n\n".join(part for part in (header, warnings, trimmed_body, footer) if part)


def _format_block(record: dict[str, Any]) -> str:
    """Project the activation record into a bounded prompt block.

    ``boundaries`` and ``misuse`` warnings are placed first (right after the header)
    and their budget — along with the header and tail anchor — is reserved in full
    before any truncation is applied to the remaining body.
    """
    identity = record.get("identity") or {}
    asset_id = identity.get("asset_id") or record.get("asset_id") or "unknown"
    version = identity.get("version") or record.get("version") or ""
    digest = identity.get("digest") or record.get("digest") or ""
    title = identity.get("title") or record.get("title") or ""

    capsule = record.get("capsule_summary") or {}
    compact = _dig_compact(capsule)

    lines: list[str] = []
    lines.append("## Active KDNA judgment asset")
    header = f"A judgment asset is ACTIVE in this workspace: **{asset_id}**"
    if version:
        header += f" v{version}"
    if title:
        header += f" — {title}"
    lines.append(header + ".")
    lines.append(
        "Its selective judgment context (loaded via the official 0.6.0 "
        "inspect → validate → catalog → exact_selection contract) follows. "
        "Treat these boundaries, misuse warnings, and judgments as standing "
        "guidance for this workspace; cite only judgments loaded here."
    )
    if digest:
        lines.append(f"Provenance digest: `{digest}`")
    header_text = "\n".join(lines)

    warnings = _render_warnings(compact)
    body = _render_body(compact, concise=False)
    if not warnings and not body:
        # Fallback: dump a bounded JSON view so something useful is injected.
        body = json.dumps(capsule, ensure_ascii=False, indent=1, default=str)

    return _assemble_bounded_block(
        header=header_text,
        warnings=warnings,
        body=body,
        footer=_FULL_TAIL_ANCHOR,
        max_chars=_MAX_CHARS,
        truncation_marker=_FULL_TRUNCATION_MARKER,
    )


def _dig_compact(capsule: Any) -> dict[str, Any]:
    """Best-effort locate the semantic content inside a capsule summary.

    The compact Runtime Capsule puts judgment content under ``context``
    (highest_question, axioms, boundaries, value_order, judgment_role).
    """
    if not isinstance(capsule, dict):
        return {}
    # Primary: the "context" key holds the semantic judgment fields.
    ctx = capsule.get("context")
    if isinstance(ctx, dict):
        return ctx
    for key in ("compact", "profiles", "capsule", "content"):
        val = capsule.get(key)
        if isinstance(val, dict):
            if key == "profiles":
                comp = val.get("compact")
                if isinstance(comp, dict):
                    return comp
                return val
            return val
    return capsule


def _stringify(item: Any) -> str:
    """Flatten a boundary/value/judgment entry (str or dict) into readable text."""
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        core_expr = item.get("core_expression")
        if isinstance(core_expr, dict) and core_expr.get("statement"):
            return str(core_expr["statement"])
        # Simple single-statement shapes.
        for key in ("statement", "rule", "text", "description", "boundary", "focus"):
            if item.get(key):
                return str(item[key])
        # Rich KDNA boundary shape: scope / out_of_scope / acceptable_exceptions.
        if "scope" in item or "out_of_scope" in item:
            bits: list[str] = []
            if item.get("scope"):
                bits.append(f"In scope: {item['scope']}")
            if item.get("out_of_scope"):
                bits.append(f"Out of scope: {item['out_of_scope']}")
            exceptions = item.get("acceptable_exceptions")
            if isinstance(exceptions, list) and exceptions:
                bits.append("Acceptable exceptions: " + "; ".join(str(e) for e in exceptions))
            if bits:
                return " — ".join(bits)
        parts = [f"{k}: {v}" for k, v in item.items() if v]
        return "; ".join(parts) if parts else json.dumps(item, ensure_ascii=False)
    return str(item)


def _render_warnings(compact: dict[str, Any]) -> str:
    """Render RFC-0005 Tier-0 safety guardrails (``boundaries``, ``misuse``, brake ``relationships``, and per-judgment limits) first."""
    if not compact:
        return ""
    out: list[str] = []

    boundaries = compact.get("boundaries")
    if isinstance(boundaries, list) and boundaries:
        out.append("**Boundaries (do not cross):**")
        for b in boundaries:
            out.append(f"- {_stringify(b)}")

    misuse = compact.get("misuse")
    if isinstance(misuse, list) and misuse:
        out.append("**Misuse warnings (avoid):**")
        for m in misuse:
            out.append(f"- {_stringify(m)}")

    relationships = compact.get("relationships")
    if isinstance(relationships, list) and relationships:
        brakes = [r for r in relationships if isinstance(r, dict) and r.get("kind") in ("conflict", "qualify")]
        if brakes:
            out.append("**Brake relationships (conflict / qualify):**")
            for rel in brakes:
                parts = ", ".join(str(p) for p in (rel.get("participants") or []) if p)
                stmt = str(rel.get("statement") or "").strip()
                label = f"[{rel['kind']}]" + (f" ({parts})" if parts else "")
                out.append(f"- {label}: {stmt}" if stmt else f"- {label}")

    # Tier-0 safety floor: never trim per-judgment boundaries, conditional exceptions,
    # or misuse warnings in focused selective loads (<= 6 selected judgments or explicit
    # brake-closure loads). In whole-asset default mode (e.g. 22–44 judgments), keep
    # asset-level boundaries/misuse/brake edges here so per-judgment guardrails cannot
    # exceed the full prompt cap and starve the Judgments body itself.
    judgments_list = compact.get("judgments") if isinstance(compact.get("judgments"), list) else []
    related_list = (
        compact.get("related_judgments")
        if isinstance(compact.get("related_judgments"), list)
        else []
    )
    include_per_judgment = bool(related_list) or len(judgments_list) <= 6
    seen_guard_texts = {
        _stringify(b).strip() for b in (boundaries or []) if _stringify(b).strip()
    } | {
        _stringify(m).strip() for m in (misuse or []) if _stringify(m).strip()
    }
    j_guardrails: list[str] = []
    if include_per_judgment:
        for item in judgments_list + related_list:
            if not isinstance(item, dict):
                continue
            jid = str(item.get("id") or item.get("judgment_id") or "").strip()
            prefix = f"[{jid}] " if jid else ""
            jb = [
                _stringify(b).strip()
                for b in (item.get("boundaries") or [])
                if _stringify(b).strip() and _stringify(b).strip() not in seen_guard_texts
            ]
            if jb:
                seen_guard_texts.update(jb)
                j_guardrails.append(f"- {prefix}Boundary: " + "; ".join(jb))
            je = [
                _stringify(e).strip()
                for e in (item.get("exceptions") or [])
                if _stringify(e).strip() and _stringify(e).strip() not in seen_guard_texts
            ]
            if je:
                seen_guard_texts.update(je)
                j_guardrails.append(f"- {prefix}Exceptions: " + "; ".join(je))
            jm = [
                _stringify(m).strip()
                for m in (item.get("misuse") or [])
                if _stringify(m).strip() and _stringify(m).strip() not in seen_guard_texts
            ]
            if jm:
                seen_guard_texts.update(jm)
                j_guardrails.append(f"- {prefix}Misuse: " + "; ".join(jm))
    if j_guardrails:
        out.append("**Judgment limits, exceptions & misuse (do not drop):**")
        out.extend(j_guardrails)

    return "\n".join(out)


def _render_body(compact: dict[str, Any], *, concise: bool = False) -> str:
    """Render the trimmable capsule body (everything except boundaries/misuse).

    When ``concise=True``, drops verbose ``full_statement`` (keeping ``one_sentence``),
    ``applies_when``, judgment ``Focus:``/``Scope:`` sub-lines, and secondary metadata
    (``value_order`` / ``judgment_role`` / ``summary``).
    """
    if not compact:
        return ""
    out: list[str] = []

    hq = compact.get("highest_question") or compact.get("highestQuestion")
    if hq:
        out.append(f"**Highest question:** {hq}")

    axioms = compact.get("axioms")
    if isinstance(axioms, list) and axioms:
        out.append("**Axioms:**")
        for i, ax in enumerate(axioms, 1):
            if isinstance(ax, dict):
                one = ax.get("one_sentence") or ax.get("oneSentence") or ""
                full = ax.get("full_statement") or ax.get("fullStatement") or ""
                text = one or full or json.dumps(ax, ensure_ascii=False)
                out.append(f"{i}. {text}")
                if not concise:
                    if full and one and full != one:
                        out.append(f"   {full}")
                    applies = ax.get("applies_when") or ax.get("appliesWhen")
                    if isinstance(applies, list) and applies:
                        out.append(f"   Applies when: {'; '.join(str(a) for a in applies)}")
            else:
                out.append(f"{i}. {ax}")

    judgments = compact.get("judgments")
    if isinstance(judgments, list) and judgments:
        out.append("**Judgments:**")
        for i, item in enumerate(judgments, 1):
            if isinstance(item, dict):
                jid = str(item.get("id") or item.get("judgment_id") or "").strip()
                core_expr = (
                    item.get("core_expression")
                    if isinstance(item.get("core_expression"), dict)
                    else {}
                )
                stmt = str(item.get("statement") or core_expr.get("statement") or "").strip()
                focus = str(item.get("focus") or "").strip()
                scope = str(item.get("scope") or "").strip()
                prefix = f"[{jid}] " if jid else ""
                body_text = stmt or focus or json.dumps(item, ensure_ascii=False)
                out.append(f"{i}. {prefix}{body_text}")
                if not concise:
                    if focus and stmt and focus != stmt:
                        out.append(f"   Focus: {focus}")
                    if scope:
                        out.append(f"   Scope: {scope}")
            else:
                out.append(f"{i}. {item}")

    related = compact.get("related_judgments")
    if isinstance(related, list) and related:
        out.append("**Related brake judgments:**")
        for item in related:
            if isinstance(item, dict):
                rid = str(item.get("id") or item.get("judgment_id") or "").strip()
                rstmt = str(item.get("statement") or item.get("focus") or "").strip()
                if rid or rstmt:
                    out.append(f"- [{rid}] {rstmt}" if rid else f"- {rstmt}")

    if not concise:
        relationships = compact.get("relationships")
        if isinstance(relationships, list) and relationships:
            others = [r for r in relationships if isinstance(r, dict) and r.get("kind") not in ("conflict", "qualify")]
            if others:
                out.append("**Other relationships:**")
                for rel in others:
                    parts = ", ".join(str(p) for p in (rel.get("participants") or []) if p)
                    stmt = str(rel.get("statement") or "").strip()
                    label = f"[{rel['kind']}]" + (f" ({parts})" if parts else "")
                    out.append(f"- {label}: {stmt}" if stmt else f"- {label}")

    if not concise:
        value_order = compact.get("value_order") or compact.get("valueOrder")
        if isinstance(value_order, list) and value_order:
            out.append(
                "**Value order (highest first):** "
                + " > ".join(_stringify(v) for v in value_order)
            )

        role = compact.get("judgment_role") or compact.get("judgmentRole")
        if isinstance(role, dict):
            acts = role.get("acts_as") or role.get("actsAs")
            not_acts = role.get("does_not_act_as") or role.get("doesNotActAs")
            if acts:
                out.append(f"**Acts as:** {acts}")
            if not_acts:
                out.append(f"**Does not act as:** {not_acts}")

    patterns = compact.get("patterns")
    if isinstance(patterns, list) and patterns:
        if concise:
            out.append("**范文:**")
            for p in patterns:
                if isinstance(p, dict):
                    text = p.get("text") or p.get("statement") or p.get("example") or ""
                    if text:
                        out.append(f"- {text}")
                elif isinstance(p, str):
                    out.append(f"- {p}")
        else:
            out.append("**范文（patterns）——范例比抽象规则更重要，引用时对照:**")
            for p in patterns:
                if isinstance(p, dict):
                    name = p.get("name") or ""
                    text = p.get("text") or p.get("statement") or p.get("example") or ""
                    note = p.get("note") or ""
                    label = f" [{name}]" if name else ""
                    out.append(f"- {text}{label}")
                    if note:
                        out.append(f"  ({note})")
                elif isinstance(p, str):
                    out.append(f"- {p}")

    if not concise:
        summary = compact.get("summary")
        if summary:
            out.append(f"**Summary:** {summary}")

    return "\n".join(out)


def _render_capsule(compact: dict[str, Any]) -> str:
    """Render the semantic fields of a compact capsule as readable markdown.

    Places ``boundaries`` and ``misuse`` warnings first so safety constraints are
    never buried behind verbose axioms/judgments. INCLUDES ``patterns`` (范文/范例).
    """
    if not compact:
        return ""
    warnings = _render_warnings(compact)
    body = _render_body(compact, concise=False)
    return "\n\n".join(part for part in (warnings, body) if part)


def render_compact_block(record: dict[str, Any], *, two_step: bool = True) -> str:
    """Compact rendering mode for small-model injection (B1).

    Differences from the full ``_format_block``:
    * places ``boundaries`` and ``misuse`` warnings first and reserves 100% of
      header + warnings + footer budget before trimming the body;
    * enforces ``_COMPACT_MAX_CHARS`` (strictly below ``_MAX_CHARS``) so compact
      is always shorter than full on large assets while keeping every boundary
      and misuse warning whole (never cut mid-phrase);
    * includes patterns (范文) — taste judgments need examples;
    * optional two-step output contract: judge first, then cite the axiom.
    """
    identity = record.get("identity") or {}
    asset_id = identity.get("asset_id") or record.get("asset_id") or "unknown"
    capsule = record.get("capsule_summary") or {}
    compact = _dig_compact(capsule)

    header = "\n".join(
        [
            "## Active KDNA judgment asset",
            (
                f"A judgment asset is ACTIVE: **{asset_id}**. Follow these axioms, "
                "boundaries, and 范文 as standing judgment guidance."
            ),
        ]
    )
    footer = _COMPACT_TAIL_ANCHOR if two_step else ""

    reserved_outer = len(header) + (len(footer) + 2 if footer else 0) + 2
    capsule_budget = max(0, _COMPACT_MAX_CHARS - reserved_outer)

    full_capsule = _render_capsule(compact)
    if len(full_capsule) > _COMPACT_TARGET_CHARS or len(full_capsule) > capsule_budget:
        capsule_text = _compact_shrink(compact, full_capsule, max_chars=capsule_budget)
    else:
        capsule_text = full_capsule

    return "\n\n".join(part for part in (header, capsule_text, footer) if part)


# --------------------------------------------------------------------------- #
# rendering selection by model tier (B1c measurement → runtime policy)
# --------------------------------------------------------------------------- #

def rendering_for_model(model: str) -> str:
    """Which capsule rendering a model gets: ``compact`` for the measured
    small/local judgment tier, ``full`` for everything else.

    B1 evidence: on the discriminative suite compact and full injection quality
    were indistinguishable for the 2-4B local models, while compact costs
    ~540 chars instead of ~6000 — so the small tier defaults to compact. Cloud
    models keep ``full``: they have the context budget and the measurement does
    not cover them (never extrapolate a verdict beyond its measured tier).
    """
    from .tools.ollama_setup import model_param_profile

    profile = model_param_profile(model or "")
    if profile is not None:
        return str(profile.get("kdna_rendering") or "full")
    return "full"


def injection_policy() -> dict[str, Any]:
    """The machine-readable selection logic — surfaced verbatim on the settings
    page so the user can see exactly which tier gets which rendering."""
    from .tools.ollama_setup import FORGE_MODELS, RECOMMENDED_MODELS

    return {
        "policy": "by-model-tier",
        "small_tier": {
            "rendering": "compact",
            "models": [m["name"] for m in RECOMMENDED_MODELS],
        },
        "forge_tier": {
            "rendering": "full",
            "models": [m["name"] for m in FORGE_MODELS],
        },
        "cloud_tier": {"rendering": "full"},
    }


def _render_tier0_judgments(compact: dict[str, Any]) -> str:
    """Render minimal one-line selected judgments and related brake neighbors (Tier-0 floor)."""
    out: list[str] = []
    judgments = compact.get("judgments")
    if isinstance(judgments, list) and judgments:
        out.append("**Judgments:**")
        for i, item in enumerate(judgments, 1):
            if isinstance(item, dict):
                jid = str(item.get("id") or item.get("judgment_id") or "").strip()
                core_expr = (
                    item.get("core_expression")
                    if isinstance(item.get("core_expression"), dict)
                    else {}
                )
                stmt = str(item.get("statement") or core_expr.get("statement") or "").strip()
                focus = str(item.get("focus") or "").strip()
                prefix = f"[{jid}] " if jid else ""
                body_text = stmt or focus or json.dumps(item, ensure_ascii=False)
                out.append(f"{i}. {prefix}{body_text}")
            else:
                out.append(f"{i}. {item}")
    related = compact.get("related_judgments")
    if isinstance(related, list) and related:
        out.append("**Related brake judgments:**")
        for item in related:
            if isinstance(item, dict):
                rid = str(item.get("id") or item.get("judgment_id") or "").strip()
                rstmt = str(item.get("statement") or item.get("focus") or "").strip()
                if rid or rstmt:
                    out.append(f"- [{rid}] {rstmt}" if rid else f"- {rstmt}")
    return "\n".join(out)


def _compact_shrink(
    compact: dict[str, Any],
    body: str,
    *,
    max_chars: Optional[int] = None,
) -> str:
    """Rebuild the render at compact size under an explicit character ceiling.

    Always places ``boundaries``, ``misuse``, and brake ``relationships`` first
    and keeps them 100% intact; drops verbose axiom ``full_statements``,
    ``applies_when``, and long metadata, then trims the remaining concise body
    cleanly to fit within the leftover budget — while guaranteeing selected
    ``judgments`` and ``related_judgments`` (RFC-0005 Tier-0 floor) are never
    squeezed out by verbose warnings or a leading ``Highest question``.
    """
    warnings = _render_warnings(compact)
    concise_body = _render_body(compact, concise=True)
    cap = (_COMPACT_MAX_CHARS - 350) if max_chars is None else max_chars
    if not concise_body:
        return warnings
    # Guarantee selected judgment statements remain visible alongside Tier-0 safety
    # guardrails even when the asset carries many boundaries/brake edges.
    if warnings:
        remaining = cap - len(warnings) - 2
    else:
        remaining = cap
    if remaining < 240:
        # When Tier-0 guardrails alone approach cap, keep core judgment lines intact
        # instead of silently emitting warnings with zero judgment body.
        return "\n\n".join(part for part in (warnings, concise_body) if part)
    if len(concise_body) > remaining:
        trimmed = _trim_body(concise_body, remaining, _COMPACT_TRUNCATION_MARKER)
        tier0_body = _render_tier0_judgments(compact)
        judgments = compact.get("judgments") if isinstance(compact.get("judgments"), list) else []
        related_list = (
            compact.get("related_judgments")
            if isinstance(compact.get("related_judgments"), list)
            else []
        )
        is_focused = bool(related_list) or len(judgments) <= 6
        missing_selected = (
            is_focused
            and any(
                isinstance(item, dict)
                and (jid := str(item.get("id") or item.get("judgment_id") or "").strip())
                and f"[{jid}]" not in trimmed
                for item in judgments
            )
        )
        if (
            tier0_body
            and is_focused
            and len(tier0_body) <= remaining
            and (
                (judgments and "**Judgments:**" not in trimmed)
                or missing_selected
                or ("**Related brake judgments:**" in tier0_body and "**Related brake judgments:**" not in trimmed)
            )
        ):
            concise_body = tier0_body
        else:
            concise_body = trimmed
    return "\n\n".join(part for part in (warnings, concise_body) if part)

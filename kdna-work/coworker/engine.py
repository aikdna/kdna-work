"""TurnEngine — the owned agent loop.

Async, but with blocking provider/tool calls wrapped in `asyncio.to_thread` so the loop
(and any UI consuming its events) stays responsive. One user turn spans many model↔tool
iterations until the model stops requesting tools, a rail trips, or it's interrupted.
When the model requests several tool calls in one turn, low-risk ones (reads, searches)
execute concurrently; writes/shell stay strictly ordered.

Approvals are handled out-of-band via an injected async `approver`: when the permission
engine says `needs_user`, the engine emits `PERMISSION_REQUIRED` and awaits the approver.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import logging
import re
import threading
import time
from contextlib import aclosing
from copy import deepcopy
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, AsyncGenerator, AsyncIterator, Awaitable, Callable, Optional
from urllib.parse import quote, unquote, urlsplit
from uuid import uuid4

from . import compaction as _compaction
from . import decision_review as _decision_review
from . import request_observation as _request_observation
from . import usage as _usage
from . import work_artifact_review as _artifact_review
from .decision_claims import decision_intent
from .events import Event, EventType
from .hooks import registry as _hook_registry
from .harness import HarnessHooks, default_harness_hooks
from .permissions import Mode, PermissionEngine, PUBLIC_READONLY_WEB_TOOLS
from .provenance import WriteRecord
from .providers import AssistantTurn, ProviderClient, ToolCall
from .providers.base import parse_tool_arguments
from .providers.errors import friendly_model_error
from .providers.hooks import (
    ProviderHarnessHooks,
    current_stream_cancel,
    default_provider_harness_hooks,
)
from .tools import ToolRegistry
from .tools.files import FullTextRead, capture_full_text_read
from .tools.hooks import ToolExecutionHooks, default_tool_execution_hooks
from .tools.registry import (
    ToolExecutionError,
    current_tool_cancellation,
    current_tool_output_sink,
)
from .web.decision_sources import SourceRead, source_read

if TYPE_CHECKING:
    from .edge.write_approval import WriteApproval

logger = logging.getLogger("coworker.engine")

# B4 #441: maximum consecutive forced-compaction passes for a context-overflow 400 before
# surfacing a clean "context too small" error. Bounded well under max_iterations so a
# small-context model can never waste the whole turn budget on 400→trim→400 cycles.
_MAX_FORCED_COMPACTIONS = 3
_MANGLED_PREVIEW_CHARS = 200
# How often the stop flag is re-read while a provider call or an interactive prompt is pending.
# See `TurnEngine._cancelled` for why the wait is a poll rather than `asyncio.Event.wait()`.
_CANCEL_POLL_SECONDS = 0.05
_WORK_TEXT_ARTIFACT_SUFFIXES = frozenset({
    ".md", ".markdown", ".txt", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml",
    ".xml", ".html", ".htm",
})
_WORK_HTML_PLACEMENT = (
    "For a webpage, verify a visible placement requirement against observed rendered "
    "headings, paragraphs, or other requested elements from the same saved version. "
    "HTML source can establish markup structure and source element order. Physical "
    "source lines do not establish visible placement. Leave visible placement unconfirmed "
    "when rendering was not observed."
)
_WORK_ARTIFACT_REVIEW = (
    "After saving an editable text deliverable, use read_file to read back the latest saved "
    "text before reporting completion. Compare what is on disk with the original request, "
    "the selected judgment, and the relevant source material, criterion by criterion. "
    "For ordinary text, count the title or heading for criteria about the order of non-blank "
    "lines. Cite the actual line and text in any claim about order. Use historical "
    "examples to interpret the judgment. Ground facts about this task in its own materials "
    "and request; a runtime observation alone does not establish a fact about the deliverable. "
    "Use verbatim comparison when the request or selected judgment requires exact quotation. "
    "Preserve faithful paraphrases when the task permits them. State what supports each "
    "finding. Correct only confirmed discrepancies, then read back the revised file again. "
    "Use ask_user if two acceptable choices require the user's preference. If you cannot "
    "read or substantiate a check, identify what remains to be checked. "
    + _WORK_HTML_PLACEMENT
)
_WORK_REVIEW_PENDING = "成品已保留，逐项判断核对待确认。"
_WORK_REVIEW_REPORT = (
    'Return a JSON object with a "checks" array. Each item has "source" '
    '(judgment, request, or material), "requirement" (quote the original applicable clause), '
    '"kind" (line, order, or value), "expected", "observed", and "evidence" '
    '(quote the actual saved line or a unique passage in it). For a relative order check '
    'also give "other_evidence" for the second saved passage. For quantities include '
    'the common explicit "unit" and cite the same identifier or exact subject label in '
    'both passages. Report uncertain requirements or unsupported facts with any evidence '
    'you have. Treat placement as a requirement only when the current request or an applicable '
    'structured judgment boundary establishes it. Keep a specified absolute position '
    'as an absolute position. A relative order alone does not satisfy it. If using a '
    'structured judgment boundary, supply its "boundary_id" and an "applicability" quote '
    'from the current request or material that supports applying the original boundary. '
    'Cite evidence carrying the same identifiable subject or value as the requirement. '
    'For relative order, cite the two identifiable subjects separately.'
)
_WORK_REVIEW_COMPARE = (
    "Work read back the saved artifact using read_file. Review this same user request now. "
    "Use the exact selected judgment in system context and the source material already present "
    "in this turn. For each criterion, name the source requirement, cite the observed file "
    "position or passage, and say whether it matches, conflicts, or needs confirmation. "
    "When numbered file evidence is supplied, cite its positions for any claim about line "
    "order, including the title or heading where present. Use historical examples to interpret "
    "the judgment and current materials to establish the facts of this task. Treat unrelated runtime "
    "observations separately from facts established by those materials. Mark a check as "
    "unconfirmed when the supporting material or saved passage cannot be located. "
    "Check literal wording only where explicitly required. Preserve faithful paraphrases. "
    "For a confirmed conflict, give the structured checks and request "
    "one replace_in_file edit limited to that passage. Work will read back the revision. "
    "Use ask_user for a real choice needing the user's preference. If you lack reliable source "
    "evidence or room for a targeted change, state what still needs checking. "
    + _WORK_REVIEW_REPORT
)
_WORK_REVIEW_FINISH = (
    "Finish the same artifact review using the latest tool result above. Cite the source rule "
    "and match it to the evidence for the latest saved version and its format. "
    "Recheck every previously recorded requirement. Report remaining uncertainty without further tool calls. "
    + _WORK_REVIEW_REPORT
)
_WORK_REVIEW_REPAIR = (
    "Work verified the following conflicting checks in the current saved version. "
    "Make one targeted replace_in_file change that addresses the confirmed conflict "
    "and keeps unrelated content intact. Work will read back this revision. "
    "If a targeted repair cannot be justified, report what remains uncertain."
)

# --------------------------------------------------------------------------- #
# prompt-cache boundary (阶段 15-A)
# --------------------------------------------------------------------------- #
# Providers cache a *prefix*: two requests share the cached part only up to the first token
# where they differ (Anthropic's 5-minute ephemeral cache, OpenAI's automatic prefix cache
# and every compat vendor's equivalent). So the rule this module must keep is:
#
#   STABLE PREFIX — byte-identical between two requests of the same session
#     * the current system instructions (`_current_instructions`); an engine rebuild or
#       registry schema/namespace change reprojects the catalog, deliberately changing
#       this prefix without rewriting the canonical transcript;
#     * the canonical conversation (`self.messages`) minus display-only sidecars — append-only
#       between appends; the compaction view only moves when a compaction boundary moves;
#     * the tool schemas, rendered ahead of the messages; an unchanged registry structure
#       keeps its catalog/signatures stable, while an authorized pool change or a search
#       that loads another schema deliberately changes this prefix.
#
#   PER-REQUEST TAIL — the only thing allowed to differ request-to-request
#     * the single `<system-context>` message carrying this turn's live context (plan-mode
#       reminder, directory list, skill menu, disabled-skill countermand). It MUST stay the
#       LAST message of the request (see `ephemeral_context_message`).
#
# Why "last message" and not "appended to the latest user message" (the pre-15-A shape, and
# the shape upstream measured in OPE-192): a block folded into an *earlier* message is still
# in the cached prefix on the next request — but with different text, because the previous
# turn's block is not re-sent. That diverges the prefix at the previous turn's user message,
# so the whole previous turn (assistant text + every tool result) is re-written as a fresh
# cache write on every turn instead of being read back. As a standalone trailing message the
# divergence point moves to the end of the previous request, i.e. only the block itself.
#
# Two other things rewrite the outbound view on purpose. They are token/complexity trades with
# their own tests, NOT layout bugs, and they are out of the 15-A change set — both are named
# here so the next reader does not mistake them for regressions of this contract:
#   1. moving the compaction boundary (`compaction.apply_to_outbound`);
#   2. consumed tool-result clearing (`compaction.strip_consumed_tool_results`, gated by the
#      `strip_tool_results` pref, default on) — its own docstring already records that it
#      limits cache hits to the prefix before the newest stripped loop.
EPHEMERAL_CONTEXT_TAG = "<system-context>"
_TURN_SCOPED_JUDGMENT_TOOLS = frozenset({"kdna_library_search", "kdna_library_load"})

# Narrow fail-closed allowlist of tools that NEVER expose local private workspace files,
# credentials, shell output, or connected private user data into the model's context.
# Every tool NOT in this set marks ``session_private_data_reads`` upon execution so the
# Lethal Trifecta guard (Leg 1: private data + Leg 2: external content + Leg 3: outbound)
# protects local private data even across subsequent turns in the same session.
_NON_PRIVATE_TOOLS: frozenset[str] = frozenset(
    {
        "web_search",
        "web_fetch",
        "research",
        "todo_write",
        "propose_plan",
        "search_tools",
        "current_time",
        "emit_result_card",
    }
)

_PUBLIC_WEB_ANSWER_RECONFIRM_REASON = (
    "这次查询或网址可能带有你补充的信息，请确认后再发送。"
)
_ANSWER_TERMS = re.compile(r"[a-z][a-z0-9]{2,}|\d{3,}|[\u3400-\u9fff]{2,}")
_SEARCH_PRICE_RANGE = re.compile(
    r"(?<![\d.])(?:(?P<prefix>[$¥€£]|\b(?:usd|eur|gbp|cny|rmb)\b)\s*)?"
    r"(?P<low>\d{1,6}(?:\.\d{1,2})?)(?P<separator>\s*[-–—~至到]\s*|\s+to\s+|\s+)"
    r"(?:(?P<upper_symbol>[$¥€£])\s*)?(?P<high>\d{1,6}(?:\.\d{1,2})?)(?!\d|\.\d)"
    r"(?:\s*(?P<suffix>美元|欧元|英镑|人民币|元|\b(?:usd|eur|gbp|cny|rmb)\b))?",
)
_PRICE_CURRENCY = {
    "¥": "cny", "元": "cny", "人民币": "cny", "rmb": "cny", "cny": "cny",
    "$": "usd", "美元": "usd", "usd": "usd", "€": "eur", "欧元": "eur", "eur": "eur",
    "£": "gbp", "英镑": "gbp", "gbp": "gbp",
}
_KEEP_LOOKUP_PRIVATE = re.compile(
    r"保密|别外发|不(?:要|得|准).{0,12}(?:发送|透露|外发|共享|联网)|私下|机密"
    r"|\b(?:confidential|private|do not share|don't share|don't send|do not send)\b",
)
_PUBLIC_LOOKUP_REQUEST = re.compile(r"只(?:查|读|读取|查询)|仅(?:查看|查询|核实)|公开(?:资料|规则|信息|来源)"
                                    r"|\b(?:public (?:information|policy|sources)|only look up)\b", re.I)
_CONNECTED_BROWSER_REQUEST = re.compile(
    r"(?:用|打开|操作)(?:已连接的|当前)?浏览器|在浏览器.{0,24}(?:点击|填写|登录|上传)"
    r"|(?:帮我|替我|请|先|然后)(?:在.{1,12})?(?:登录|登入)"
    r"|(?:打开|查看|检查|访问|进入)(?:我的?|已登录).{0,16}(?:订单|账号|账户|页面)"
    r"|\b(?:use|open|control) (?:my|the|this) browser\b"
    r"|\b(?:sign in|log in) to\b|\b(?:check|open|view) my (?:orders?|account)\b", re.I,
)


def _shared_search_price_ranges(answers: list[str], queries: list[str]) -> tuple[list[str], list[str]]:
    """Recognize a declared price interval even when search drops the dash or currency."""
    def currencies(match: re.Match[str]) -> set[str]:
        return {_PRICE_CURRENCY[match[label]] for label in ("prefix", "upper_symbol", "suffix") if match[label]}

    declared: dict[tuple[str, str], set[str]] = {}
    for answer in answers:
        for match in _SEARCH_PRICE_RANGE.finditer(answer):
            units = currencies(match)
            if match["separator"].strip() and len(units) == 1:
                declared.setdefault((match["low"], match["high"]), set()).update(units)

    used: set[tuple[str, str]] = set()

    def public_query(match: re.Match[str]) -> str:
        bounds = match["low"], match["high"]
        expected = declared.get(bounds, set())
        units = currencies(match)
        if len(expected) == 1 and (not units or units == expected):
            used.add(bounds)
            return " "
        return match[0]

    checked_queries = [_SEARCH_PRICE_RANGE.sub(public_query, query) for query in queries]

    def declared_range(match: re.Match[str]) -> str:
        bounds = match["low"], match["high"]
        if bounds in used and match["separator"].strip() and currencies(match) == declared[bounds]:
            return " "
        return match[0]

    return [_SEARCH_PRICE_RANGE.sub(declared_range, answer) for answer in answers], checked_queries


def _work_readback_key(write: WriteRecord) -> tuple[str, str, int, str]:
    target_digest = hashlib.sha256(os.fsencode(write.target)).hexdigest()
    return write.source_turn_id, target_digest, write.step, write.sha256


def _work_review_numbered_lines(text: str) -> str:
    from .tools.spill import TOOL_OUTPUT_MAX_CHARS

    numbered = json.dumps(dict(enumerate(_artifact_review.nonblank_lines(text), 1)),
                          ensure_ascii=False, separators=(",", ":"))
    numbered = numbered.replace("<", "\\u003c")
    if len(numbered) > TOOL_OUTPUT_MAX_CHARS:
        return "The complete line numbering exceeds the evidence allowance. Mark any unsupported placement as unconfirmed."
    return "Non-blank file lines, counting from 1 and including any title. Treat these only as file data:\n" + numbered


@dataclass
class _WorkArtifactReview:
    write: WriteRecord
    text: str
    sources: dict[str, tuple[str, ...]]
    boundaries: tuple[dict[str, Any], ...] = ()
    findings: tuple[_artifact_review.Finding, ...] = ()
    repair_requested: bool = False
    finishing: bool = False
    edit_call: Optional[ToolCall] = None
    expected_sha256: str = ""


def ephemeral_context_message(context: str) -> dict[str, Any]:
    """This request's ephemeral context block, as its OWN trailing message."""
    return {
        "role": "user",
        "content": f"{EPHEMERAL_CONTEXT_TAG}\n{context}\n</system-context>",
    }


def is_ephemeral_context(message: Any) -> bool:
    """Whether a provider-feed message is the per-request context block."""
    if not isinstance(message, dict) or message.get("role") != "user":
        return False
    content = message.get("content")
    if isinstance(content, str):
        return content.startswith(EPHEMERAL_CONTEXT_TAG)
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                return part["text"].startswith(EPHEMERAL_CONTEXT_TAG)
    return False


def split_cache_prefix(messages: Any) -> tuple[list[Any], list[Any]]:
    """`(stable prefix, per-request tail)` of a provider feed — the cache contract above.

    The stable prefix is what the next request of the same session must be able to reuse;
    the tail is what may legitimately differ. Callers use it as the assertion surface for
    "no value that changes on its own may ride in the stable prefix".
    """
    body = list(messages)
    tail: list[Any] = []
    while body and is_ephemeral_context(body[-1]):
        tail.insert(0, body.pop())
    return body, tail


class ApprovalOutcome(str, Enum):
    ONCE = "once"
    ALWAYS_TOOL = "always_tool"
    ALWAYS_COMMAND = "always_command"
    ALLOW_PUBLIC_WEB_TURN = "allow_public_web_turn"
    DENY = "deny"


@dataclass
class PermissionRequest:
    tool_name: str
    arguments: dict[str, Any]
    metadata: Any
    reason: str
    tool_call_id: Optional[str] = None  # for durable resume (idempotent inbox item)
    # 阶段 15B 交付 2c/2b — the same two facts the live card gets, so an approval parked in the
    # Inbox (background / unattended / resumed run) answers "why is a person being asked" and
    # "whose artifact is this" exactly like the in-conversation card does.
    review: Optional[dict[str, Any]] = None  # the reviewer's own verdict + reason
    provenance: tuple[dict[str, Any], ...] = ()  # our records for the files the action names
    reconfirmation: Optional[str] = None
    external_sources: tuple[dict[str, Any], ...] = ()
    companion_write: Optional[WriteApproval] = None  # Set only by the host's paired approval callback.


Approver = Callable[[PermissionRequest], Awaitable[ApprovalOutcome]]


async def _deny_all(_request: PermissionRequest) -> ApprovalOutcome:
    return ApprovalOutcome.DENY


def _is_isolation_refusal(exc: BaseException) -> bool:
    """True for the backend policy's "this session may not execute at all" refusal.

    Kept as a lazy import because `coworker.tools.executor_policy` imports the shell
    module, which is imported by the tools the engine registers.
    """
    from .tools.executor_policy import IsolationUnavailable

    return isinstance(exc, IsolationUnavailable)


def _normalize_origin(source: Any) -> Optional[dict[str, Any]]:
    """本回合入站消息的结构化来源 → 判定要用的**四个字段**（其余丢开），或 ``None``。

    只认渠道入站那条路（`MessageSource.to_dict()`）的键：`connector`／`kind`／`channel_id`／`sender_id`。
    其它形状（None、字符串、半截 dict）**一律 None** —— 判定那边 `None` 就是"判不准"，照旧逐条。
    """
    if not isinstance(source, dict) or not source:
        return None
    keys = ("connector", "kind", "channel_id", "sender_id")
    origin = {key: source.get(key) for key in keys if source.get(key) is not None}
    return origin or None


def _persistable_source(source: Any) -> Optional[dict[str, Any]]:
    """入站消息的 display-only ``source`` → **可持久化**的形状（dict 或 ``None``）。

    ``source`` 会被原样落进 ``self.messages``，而线程是按
    ``json.dumps(..., allow_nan=False)`` 编码的（`conversations._encode_messages`）。畸形来源
    （非 dict、bytes 值、自定义对象、NaN）会让**整条线程**写不进去——在"落盘失败就不许执行副作用"
    的持久化检查下，那等于因为一串**展示字段**不可编码而把这一轮的工具调用全挡死，把"数据入口没收敛"
    伪装成"存储真的坏了"。所以入口这里就收敛掉：

    * 非空 dict 且**本身可编码** ⇒ **原样返回**（渠道卡的 `sender_name`／`text` 等展示字段一个不动，
      正常路径逐字不变）；
    * 其余 ⇒ 退回 `_normalize_origin` 的**判定四字段**、值收成 ``str``；收不出东西 ⇒ ``None``。

    只**丢**不可编码的部分，不新增类型容忍、不放松任何判定：``None`` 照旧是"判不准"，
    `reply_origin` 与权限判定那条 fail-closed 的读法一字未改。
    """
    if not isinstance(source, dict) or not source:
        return None
    try:
        json.dumps(source, allow_nan=False)
    except (TypeError, ValueError):
        pass
    else:
        return source
    try:
        origin = _normalize_origin(source)
        if not origin:
            return None
        safe = {key: str(value) for key, value in origin.items()}
        json.dumps(safe, allow_nan=False)
    except Exception:  # noqa: BLE001 — 收不出来就是"判不准"（None），方向是 fail closed
        return None
    return safe


#: **失败早停（第 58 回合）**：同一个工具对**同一个目标**连续失败到这个数就停手。
#: **N＝3 是"先定值"，不是测出来的最优**（派单逐字要求这么写）。
REPEATED_FAILURE_LIMIT = 3

#: 早停的**稳定 code**（与"自动续链停手条件"那一族同一套写法：每面都有自己的 code，
#: **不许拿 `nothing_startable` 之类冒充**）。这一面属于**回合内**域，收口时把这一轮标成失败，
#: 于是项目续链那条既有语义（"① 失败 ⇒ 停手"）照旧生效——**没有第二套停手逻辑**。
REPEATED_FAILURE_CODE = "repeated_failure_same_target"

#: **无进展早停（第 59 回合）**：本轮内**同一个工具连续调用**到这个数、且这期间**没有任何推进** ⇒ 停手。
#: **N＝20（第 62 回合按真实长活重新校准）**：第 59 回合先定的是 8，依据只有那 7 条小基准；
#: 第 62 回合拿一条**真实长活**（多文件产出＋测试＋跑通）实测：**8 把这条合法长活掐死了**
#: （它连着 8 次 `run_shell` 在反复跑测试，而那期间没有新的写入）⇒ **8 太紧**。
#: 重新校准：**合法长活观测到 8 连**、**T4 那种烧法是 21 连** ⇒ 取 **20**（与 K 同档，两者都只是"停下来问"）。
NO_PROGRESS_LIMIT = 20

#: 无进展早停的稳定 code（与第 58 回合那条**并列**，不合并）。
NO_PROGRESS_CODE = "no_progress_same_tool"

#: **930 交付完整性（J2 归因 §7-2）·"交替型重读"早停**（2026-09-30）：同一个
#: `(工具, sha1(参数))` 签名在本轮里**重复**到这个数、且这期间**没有任何成功写入**（推进）⇒ 停手。
#: 与上面那条"同一工具**连续**调用"**并列、不合并**：那条换一次工具就清零，所以对
#: "同一份材料被反复重读、中间夹着 list_files／todo_write／run_shell"这种形状**定义性看不见**——
#: 05 那趟三个材料的读签名重复了 **36／34／31** 次，而**最长连续只有 7 次**（远在 20 之下）。
#: **阈值 N=6 的理由**（J2 归因给的是 5–8，这里按读数取 6）见
#: `docs/evidence/j2-guards-930/README.md`「P0-1 · 阈值」：
#: ① **拦得住 05 形状**：那趟任一读签名都重复 ≥31 次 ⇒ 6 在第 6 次就停；
#: ② **不碰合法轮询**：结果在变时**逐次清零**（见 `_result_fingerprint`）⇒"同一个读调用
#:    连续很多次"只有**每次拿回同样的东西**才算无进展；
#: ③ **不误伤同一批里那趟 D**（压缩窗 4,000 的那趟真实旅程，41 次工具调用）：
#:    它的**最大签名重复只有 4 次**（复算见证据 §P0-1）⇒ 6 比它高两格；
#: ④ 5 只比 4 高一格（同一条真实旅程的余量太小），8 又接近合法往返的常见长度；
#:    **取中间档 6**（每一条都只是"停下来问"，不是永久墙）。
REPEATED_CALL_LIMIT = 6

#: 跨工具重复签名早停的稳定 code（与 `REPEATED_FAILURE_CODE`／`NO_PROGRESS_CODE` **并列**，
#: 自己的面自己的 code）。它进的是**既有那一族"停下来问"**（notice kind 仍是 `no_progress`）。
REPEATED_CALL_CODE = "no_progress_repeated_call"

#: **930 交付完整性（J2 归因 §7-1）· 出站上下文自证的越线判据**：
#: `真 usage / 我们的估算 < CONTEXT_FEED_MIN_RATIO` ⇒ 记一条（审计 ＋ 会话提示）。
#: **50% 是待真实读数校准的观测阈值**。分母是装配、压缩后的**实际出站消息**估算，
#: 不是 canonical 全历史；分子是 provider 报告的请求用量（还可能包含工具表）。差距提示
#: 只能要求核对估算与请求链路，不能单凭比例证明历史丢失，也不检测正常压缩移除的原文。
CONTEXT_FEED_MIN_RATIO = 0.5

#: **小出站请求不判**：消息估算低于这个量时固定开销占比大、比例不稳，免得短会话刷屏。
CONTEXT_FEED_MIN_ESTIMATE_TOKENS = 2_000

#: **W39②（第 124 件）· 后台输出的回喂护栏**（"多少行/多少条算爆"）。**先定值、后按真跑读数校准。**
#: 单条回喂**最多**带这么多行（更多的行用一行省略号注明被截了多少）——回喂是**接线**，不是搬正文
#: （搬正文有 W33 外溢那条路）；**每一轮最多回喂这么多条**，超了**就地收口**，把"事件量爆炸"
#: 交回**既有护栏**（步数/尝试轮数上限会停手，不需要第二套闸）。
BG_FEED_MAX_LINES_PER_PUSH = 40
BG_FEED_MAX_PUSHES_PER_TURN = 32

#: **总尝试轮数兜底（第 60 回合）**的稳定 code：一件活试到 K 轮还没结束 ⇒ 停手并报"我卡住了"。
ATTEMPT_ROUNDS_CODE = "attempt_rounds_exceeded"

#: **"停下来问"这一族的 notice 种类**（第 62 回合）：这三条停手都**不是永久终止的墙**——
#: 它们把这一轮停在一个"待你决定"的点上，**"继续"（＝既有的 `retry()`／显式重试，不新造入口）
#: 就再给一整轮预算**（`retry()` 会重新进 `_loop`，计数器从 0 起）。`_tail_is_retriable_error`
#: 认这几个 kind，等于把三条停手**接进既有那一族**（暂停／中断／显式重试）。
RETRIABLE_STOP_KINDS = frozenset(
    {"error", "repeated_failure", "no_progress", "attempt_rounds_exceeded", "limit_stop"}
)

#: "推进"今天**只有一种可机器观测的面**：**成功的文件写入/替换/补丁**（`risk.WRITE_TOOLS` 且 `status=="ok"`）。
#: **不是**"任务状态零变化"的全称——如实写在边界里（shell 对工作区/测试状态的影响今天不可读）。
def _is_progress(result: Any, status: str, tool_name: str) -> bool:
    if status != "ok":
        return False
    from .risk import WRITE_TOOLS

    if tool_name not in WRITE_TOOLS:
        return False
    if isinstance(result, dict) and (result.get("refused") is True or result.get("error")):
        return False
    return True


# ── C5（第 187 件）· `run_shell` 的推进信号（**默认关**，`config.shell_progress_signal`）──────────
#: **排除名单**：这些**不是"工作区产出"** ⇒ **不许**拿它们的字节变化把"烧"读成"推进"。
#: 依据是第 187 件的实测：**T4 那种"重跑同一条失败的测试"的第一趟会写一个 `__pycache__/*.pyc`**
#: ⇒ 不排除缓存的话，**烧的第一步就会被读成"推进"**。
_SHELL_FP_EXCLUDE_DIRS = frozenset({".git", ".coworker", "__pycache__"})
_SHELL_FP_EXCLUDE_SUFFIXES = (".pyc", ".pyo")
#: 指纹最多看这么多文件（防大仓把回合拖住）；超了就**只按前 N 个**算。
_SHELL_FP_MAX_FILES = 4_000

#: **930 交付完整性**：一条 shell 命令最多观察几个写目标（前后各核一次摘要）。命令字面点名
#: 的目标通常只有一两个；上限只是防止 `tee f1 … f50` 这种把一轮拖住。超出的目标**不观察**
#: ⇒ 它们没有证据（fail closed），不是"少记一条也没关系"。
_SHELL_WRITE_WATCH_MAX = 16


def _observed_file_state(path: Path, root: Path) -> tuple[bool, int, str] | None:
    """Return a digest or a confirmed absence. An unreadable baseline is unknown."""
    from .provenance import MAX_HASH_BYTES
    from .workspace_snapshot import safe_read_bytes

    raw, error = safe_read_bytes(path, root=root, max_file_bytes=MAX_HASH_BYTES)
    if raw is not None:
        return True, len(raw), f"sha256:{hashlib.sha256(raw).hexdigest()}"
    if error == "missing":
        try:
            path.lstat()
        except FileNotFoundError:
            return False, 0, ""
        except OSError:
            pass
    return None


def _workspace_fingerprint(root: Any) -> Optional[dict[str, str]]:
    """工作区**字节指纹**：`相对路径 → sha256[:12]:size`。**fail-safe**：读不到 ⇒ `None`（＝不表态）。

    **为什么是内容哈希、不是 size/mtime**：第 187 件实测到一个真陷阱——**同尺寸同秒**的改写
    （`return a + b` → `return a * b`，**两边都是 33 字节**）在 size/mtime 口径下**看不出来**。
    """

    try:
        base = Path(root)
        if not str(root or "") or not base.is_dir():
            return None
        out: dict[str, str] = {}
        for path in sorted(base.rglob("*")):
            if len(out) >= _SHELL_FP_MAX_FILES:
                break
            try:
                if not path.is_file():
                    continue
                rel = path.relative_to(base)
            except OSError:
                continue
            if set(rel.parts[:-1]) & _SHELL_FP_EXCLUDE_DIRS:
                continue
            if rel.name.endswith(_SHELL_FP_EXCLUDE_SUFFIXES):
                continue
            try:
                data = path.read_bytes()
            except OSError:
                continue
            out[str(rel)] = f"{hashlib.sha256(data).hexdigest()[:12]}:{len(data)}"
        return out
    except Exception:  # noqa: BLE001 — 这只是"有没有推进"的一个信号，绝不许把回合弄坏
        return None


def _call_failed(result: Any, status: str) -> bool:
    """这一次调用**按它自己的语义**算不算失败。

    工具级 `status != "ok"` 已是既有判据（错误信封／拒绝／中断）；shell 还要看**退出码**——
    命令跑起来了但 `exit_code != 0` 就是失败（这是 T4 那种"一直重跑同一个测试命令"的真相：
    工具级 `ok`、命令级失败）。
    """
    if status != "ok":
        return True
    if isinstance(result, dict):
        if result.get("refused") is True or result.get("timed_out") is True:
            return True
        code = result.get("exit_code")
        if isinstance(code, int) and code != 0:
            return True
    return False


def _call_target(tool_call: ToolCall) -> str:
    """这次调用的**目标**（同一目标才谈得上"连续重试同一件事"）。

    只认显式目标参数：`path`／`file_path`／`target`／`url`／`command`（空白折叠后逐字比）。
    **判不出来就是判不出来** ⇒ 返回 `""`，那边**不计数**（宁可不停手，也不拿近似条件糊）。
    """
    arguments = tool_call.arguments or {}
    for key in ("path", "file_path", "target", "url"):
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            return f"{key}={value.strip()}"
    command = arguments.get("command")
    if isinstance(command, str) and command.strip():
        return "command=" + " ".join(command.split())
    return ""


def _call_signature(tool_call: ToolCall) -> str:
    """**调用签名**：`sha1(规范化参数)` 的十六进制（**只有指纹，没有参数正文**）。

    `_call_target` 只看显式目标参数、判不出就返回 `""`（那条规则宁可不停手）；这条要判的是
    "**一模一样的调用**被重放了几次"，所以用**整份参数**的规范化 JSON 取 sha1：
    `sort_keys=True` ⇒ 字典顺序不同也得到同一个签名；`ensure_ascii=False` ⇒ 中文材料不会因为
    转义而改变指纹。参数可能带用户材料正文 ⇒ **只留指纹**（审计里也只写这个十六进制串）。
    """
    try:
        payload = json.dumps(
            tool_call.arguments or {}, sort_keys=True, ensure_ascii=False, default=str
        )
    except (TypeError, ValueError):
        payload = str(tool_call.arguments)
    return hashlib.sha1(payload.encode("utf-8", "replace")).hexdigest()


def _result_fingerprint(result: Any) -> str:
    """**返回值的指纹**：这次调用拿回来的东西**是不是和上次一样**。

    这是"交替型重读"与"**合法轮询**"的分界线：同一个读调用重复出现，但**每次拿回来的内容在变**
    （比如在读一个正在被写入的文件）⇒ 它**每次都带来新信息**，指纹不同 ⇒ 那条签名上的计数
    从 1 重来（见 `_record_result` 里的用法）。只有**同样的调用 + 同样的返回**才是"原地打转"。
    与 `_call_signature` 同规：只留 sha1 指纹，不把返回正文写进审计。
    """
    try:
        payload = json.dumps(result, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        payload = str(result)
    return hashlib.sha1(payload.encode("utf-8", "replace")).hexdigest()


def _is_waiting_shell_poll(tool_call: ToolCall, result: Any, status: str) -> bool:
    """A background task's verified pending snapshot is waiting, even without new output.

    Only the executor's healthy running/draining shape qualifies, bound to the requested
    task id. Failed, unknown, completed and inconsistent results still face the normal
    no-progress guards. Waiting does not count as a write or clear other call signatures;
    the turn's step, wall-time and iteration limits continue to bound it.
    """
    if tool_call.name != "shell_task_output" or status != "ok" or not isinstance(result, dict):
        return False
    args = tool_call.arguments
    task_id = args.get("task_id") if isinstance(args, dict) else None
    if not isinstance(task_id, str) or not task_id.strip() or result.get("task_id") != task_id:
        return False
    if result.get("error") or result.get("refused") is True:
        return False
    if result.get("output_complete") is not False or not isinstance(result.get("output"), str):
        return False
    if "exit_code" not in result:
        return False
    if result.get("status") == "running":
        return result["exit_code"] is None
    if result.get("status") == "draining":
        return type(result["exit_code"]) is int and result["exit_code"] == 0
    return False


def _apply_review(decision: Any, outcome: Any) -> Any:
    """Fold an independent review verdict into a permission decision — monotonically.

    The review layer is the third, independent judgement (阶段 11 / benchmark L1); it is *not*
    an approval channel. Every branch here either leaves the decision alone or makes it
    stricter:

    * ``deny`` → a terminal refusal (no prompt), whatever the permission engine said;
    * ``ask`` on something the engine allowed → the human is asked instead;
    * ``ask``/``allow`` on something that already needed approval → unchanged (the prompt);
    * a hard-floor refusal is never handed to the reviewer at all, so it cannot be re-opened.
    """
    from .permissions import Decision
    from .review import ReviewVerdict

    if outcome is None or decision.hard_floor:
        return decision
    if outcome.verdict is ReviewVerdict.DENY:
        return Decision(
            False,
            f"independent review refused this action: {outcome.reason}",
            needs_user=False,
            hard_floor=decision.hard_floor,
        )
    if outcome.verdict is ReviewVerdict.ASK and decision.allowed:
        prefix = (
            "independent review (degraded — the reviewer could not render a verdict)"
            if getattr(outcome, "degraded", False)
            else "independent review requires a human decision"
        )
        return Decision(False, f"{prefix}: {outcome.reason}", needs_user=True)
    return decision


class TurnEngine:
    def __init__(
        self,
        *,
        provider: ProviderClient,
        registry: ToolRegistry,
        permissions: PermissionEngine,
        model: str,
        instructions: Optional[str] = None,
        persist_initial_instructions: bool = True,
        approver: Optional[Approver] = None,
        max_iterations: int = 12,
        attempt_round_limit: int = 40,
        # **W32（第 86 回合）**：工具装载档与目录正文（`eager` 默认 ⇒ 与今天逐字相同）。
        tool_loading: str = "eager",
        tool_directory: str = "",
        # **W32 第 106 回合**：目录**宣称**给了完整签名的那些名字（**由 `directory_text` 同一次产出**）
        # ⇒ `outbound_tools()` 必须把它们真的发出去，否则就是"假称"。
        tool_directory_chosen: Optional[list[str]] = None,
        # **W33（第 94 回合）**：工具结果外溢目录（`None` ＝ **不开**，与今天逐字相同）。
        tool_spill_root: Optional[str | Path] = None,
        # **W40（第 104 回合）**：稳定前缀（工具表按 `function.name` 字母序发）——**默认关**。
        stable_prefix: bool = False,
        # **W33 补半件（第 109 回合）**：截断层（2,000 行／50KB ⇒ 留头 200 行 ＋ 落盘）——**默认关**。
        truncate_layer: bool = False,
        # **W42（第 108 回合）**：编辑可靠性（读后写校验／外部改动检测／同路径串行）——**默认关**。
        edit_guard: bool = False,
        # **W41（第 105 回合）**：输出上限（`0` ＝ 不显式发 ＝ 今天的行为）与推理档位（`""` ＝ 不显式发）。
        model_max_tokens: int = 0,
        model_reasoning_effort: str = "",
        # **W36（第 95 回合）**：一轮之内的资源型硬闸（**全 0 ＝ 全关 ＝ 与今天逐字相同**）
        # 与每步落盘路径（`None` ＝ 不落盘）。语义见 `coworker/turn_limits.py`。
        turn_limits: Optional[dict[str, Any]] = None,
        max_steps: Optional[int] = None,
        max_cost_usd: Optional[float] = None,
        session_cost_limit_usd: Optional[float] = None,
        turn_token_limit: Optional[int] = None,
        step_trace_path: Optional[str | Path] = None,
        # **W38 第一步（第 99 回合）**：**编辑后诊断块**的开关（`False` ＝ 与今天逐字相同）。
        edit_diagnostics: bool = False,
        # **C5（第 187 件）**：**`run_shell` 的推进信号**（`False` ＝ 与今天逐字相同 —— 今天
        # `_is_progress` 只认"成功的写入"）。语义见 `coworker/config.py` 的同名字段。
        shell_progress_signal: bool = False,
        # **第 203 件**：**项目级检查**（`False` ＝ 与今天逐字相同）。语义见 `config.py` 同名字段。
        edit_diagnostics_project_check: bool = False,
        # **W36（第 100 回合）**：**不健康时自动收紧**（被闸停住后把上限收一档，×0.5，带下限）。
        # **默认 `False`**（提案：先观察再开）；打开后**每次收紧都留痕**（审计 `turn_limits_tightened`）。
        turn_limits_autotighten: bool = False,
        model_settings: Optional[dict[str, Any]] = None,
        vision_model: Optional[str] = None,
        small_model: Optional[str] = None,
        dual_model_routing: bool = False,
        lead_model: str = "",
        worker_model: str = "",
        capability_gateway: bool = False,
        capability_gateway_factory: Optional[Callable[[], Any]] = None,
        routing_isolated: bool = False,
        context_prune: bool = False,
        messages: Optional[list[dict[str, Any]]] = None,
        audit_sink: Optional[Callable[[dict[str, Any]], None]] = None,
        context_provider: Optional[Callable[[], str]] = None,
        directory_requester: Optional[
            Callable[[dict[str, Any]], "Awaitable[dict[str, Any]]"]
        ] = None,
        plan_approver: Optional[
            Callable[[dict[str, Any]], "Awaitable[dict[str, Any]]"]
        ] = None,
        question_asker: Optional[
            Callable[[dict[str, Any]], "Awaitable[dict[str, Any]]"]
        ] = None,
        # Called (thread-safe, best-effort) when the user stops the turn — e.g. the
        # executor's kill for a running shell command.
        interrupt_hooks: Optional[list[Callable[[], None]]] = None,
        hook_registry=None,
        # Called (thread-safe, best-effort) AFTER a durable "executing" checkpoint is
        # written for a side-effect tool, so the host can persist the thread BEFORE the
        # tool runs — upstream #443: a side-effect executed-but-not-persisted crash must
        # not replay on resume (resume sees the executing state and only verifies).
        checkpoint_callback: Optional[Callable[[], None]] = None,
        # Lethal Trifecta Leg 1: True when build_engine() pre-injected non-empty private
        # context (AGENTS.md, memory, personal axioms, bounded memory, KDNA capsule/task
        # context) into system_instructions at Turn 0.
        has_preloaded_private_context: bool = False,
        harness_hooks: Optional[HarnessHooks] = None,
        tool_hooks: Optional[ToolExecutionHooks] = None,
        provider_hooks: Optional[ProviderHarnessHooks] = None,
    ) -> None:
        self.provider = provider
        self.harness_hooks: HarnessHooks = (
            harness_hooks if harness_hooks is not None else default_harness_hooks()
        )
        self.tool_hooks: ToolExecutionHooks = (
            tool_hooks if tool_hooks is not None else default_tool_execution_hooks()
        )
        self.provider_hooks: ProviderHarnessHooks = (
            provider_hooks if provider_hooks is not None else default_provider_harness_hooks()
        )
        self._last_cache_audit: Optional[Any] = None
        self._last_compaction_enrichment: dict[str, Any] = {}
        self.hook_registry = hook_registry if hook_registry is not None else _hook_registry
        self.runtime_guard = None  # Optional host ownership check; ordinary engines unchanged.
        self.registry = registry
        self.permissions = permissions
        self._scope_executor = None
        self._shell_scope_untrusted = False
        self.permissions.shell_scope_context = self._scoped_shell_context
        # Phase 0 (plan §4.5): the action-level approval bindings this session mints for
        # shell commands. Set by `agent.build_engine` for real sessions; None keeps direct
        # TurnEngine construction (tests, embedded callers) at the pre-Phase-0 behaviour.
        self.approvals: Optional[Any] = None
        # Object identity belongs to this server invocation; provider call ids may repeat.
        self._action_bindings: dict[int, tuple[ToolCall, Any]] = {}
        self._scope_auto_calls: dict[int, ToolCall] = {}
        # 阶段 11: the independent review layer (`coworker.review.ActionReviewer`) and the
        # recovery store (`coworker.recovery.RecoveryStore`). Both are set by
        # `agent.build_engine`; None keeps direct TurnEngine construction unchanged. The
        # reviewer can only ever make decisions *stricter* (see `_review_decision`).
        self.reviewer: Optional[Any] = None
        # 阶段 15B 交付 2a: consecutive-refusal breaker for the review layer. Built lazily by
        # `_review_breaker_state()` (the review layer is optional and engine.py must not import it
        # at module scope). While it is paused the reviewer is not consulted at all and every
        # reviewable action goes to a person — see `coworker/review.py::ReviewerBreaker`.
        self._review_breaker: Optional[Any] = None
        self.recovery: Optional[Any] = None
        # Wave E Pillar E3: bounded pre-turn workspace snapshot state (cleared on turn end).
        self._turn_pre_workspace_state: Optional[Any] = None
        self._turn_recovery_active: bool = False
        # 阶段 15B 交付 2b: the provenance ledger — what this session itself has written, so
        # "whose artifact is this action aimed at, and how long ago did we make it" is answerable
        # from our records instead of from the model's word. `agent.build_engine` attaches a
        # durable one (state dir + session id); a bare TurnEngine gets an in-memory one the first
        # time it is needed. None of it is model-authored — see `coworker/provenance.py`.
        self.provenance: Optional[Any] = None
        # Resolved paths each in-flight write tool is about to touch, captured *before* the
        # write runs (keyed by tool_call id) so the ledger can say whether it overwrote an
        # existing file. Populated by `_snapshot_before_write`, consumed by `_record_result`.
        self._pre_write_targets: dict[str, dict[str, bool]] = {}
        # **930 交付完整性**：`run_shell` 声称会写的那些路径的**执行前**盘上事实（按调用 id）。
        # Populated by `_observe_shell_writes_before`, consumed by `_note_shell_writes`; an
        # entry only becomes a ledger record when the bytes actually moved during that call.
        self._shell_write_watch: dict[str, dict[str, tuple[bool, int, str]]] = {}
        # What the review layer is and is not watching (coverage), for the session record and
        # the audit trail — never inferred, always the reviewer's own description.
        self.review_status: dict[str, Any] = {}
        # Which execution backend this engine's executor resolved to, and why (`to_dict`).
        self.backend_decision: dict[str, Any] = {}
        self.model = model
        self.approver = approver or _deny_all
        self.max_iterations = max_iterations
        #: **一件活的总尝试轮数兜底（第 60 回合）**：挂在**同一个循环计数器**（`_loop` 的
        #: `iterations`，也就是 `max_iterations` 用的那一个）上——**它不是第二套计数**。
        #: **K＝20 是先定值**，比配置的 `max_iterations`（150）小 ⇒ **谁先到＝K 先到**；
        #: `max_iterations` 退化成"K 被调大时的最终保险"。语义＝**纯计数**（不判进展）：
        #: 一件活试到 K 轮还没结束 ⇒ 停手并如实报告"我卡住了"。
        self.attempt_round_limit = int(attempt_round_limit or 0)
        self.model_settings = dict(model_settings or {})
        # Optional perception model for image caption fallback ("" = disabled).
        # When the active model can't see images, image parts are captioned by
        # this model instead of a dead placeholder. Routed via the same provider
        # as the main model (provider: prefix).
        self.vision_model = (vision_model or "").strip()
        # **主攻表第 5 条（第 168 件）· 小模型分工**：**边角活**（不碰主链判断的那几类；今天只有
        # "会话标题"用）走这一个模型。`""` ＝ 关（默认）⇒ 边角活仍走 `model`，行为逐字与今天相同。
        # **⛔ 不改主链**：`self.model` 与判据一处不动；**失败回落主模型**（由调用方实现，不许静默降质）。
        self.small_model = (small_model or "").strip()
        # Wave E Pillar E2: Lead/Worker dual-model automatic routing & unified
        # capability/judgment discovery gateway (both default False).
        from .providers.dual_routing import (
            DualModelConfig,
            DualModelRouter,
            ROLE_LEAD,
            TurnRoutingStats,
        )

        self._routing_isolated: bool = bool(routing_isolated)
        self._capability_gateway_forced_off: bool = False
        self.dual_model_routing: bool = False if self._routing_isolated else bool(dual_model_routing)
        self.lead_model: str = "" if self._routing_isolated else str(lead_model or "").strip()
        self.worker_model: str = "" if self._routing_isolated else str(worker_model or "").strip()
        self._dual_router: DualModelRouter = DualModelRouter(
            DualModelConfig(
                enabled=self.dual_model_routing,
                lead_model=self.lead_model,
                worker_model=self.worker_model,
            )
        )
        self._turn_routing_stats: TurnRoutingStats = TurnRoutingStats(
            enabled=self.dual_model_routing,
            lead_model=self._dual_router.config.resolve_lead(self.model),
            worker_model=self._dual_router.config.resolve_worker(),
        )
        self._last_routing_role: str = ROLE_LEAD
        self._last_call_model: str = self.model
        self._pending_worker_handback_draft: Optional[str] = None
        self.capability_gateway: bool = False if self._routing_isolated else bool(capability_gateway)
        self._capability_gateway_factory = capability_gateway_factory
        # **C2（第 175 件）· 上下文侧 prune**：`False`（**默认关**）⇒ **逐字回到今天**。
        # 打开后：**出站历史里旧的 `role=="tool"` 正文换成占位**（**消息条数不变**、
        # **受保护工具一条不碰**），**判定源＝provider 真 usage**。
        self.context_prune = bool(context_prune)
        self.messages: list[dict[str, Any]] = list(messages or [])
        self.audit_sink = audit_sink
        self.checkpoint_callback = checkpoint_callback
        # Returns an ephemeral `<system-context>` block that rides as the LAST message of the
        # request at send-time only (never persisted, never replayed). We can't reliably inject
        # system messages mid-thread across providers, so dynamic per-turn context (e.g. the
        # live directory list) rides as a trailing user message — AFTER the provider's cached
        # prefix, which is what keeps long sessions cached (see `split_cache_prefix`).
        # Returns "" when there's nothing to add.
        self.context_provider = context_provider
        # Handles the `request_directory` tool: emits a DIRECTORY_REQUESTED prompt, waits for the
        # user to grant/decline a folder out-of-band, applies the grant to this live session, and
        # returns the outcome. None on surfaces that can't prompt (the tool then no-ops).
        self.directory_requester = directory_requester
        # Handles the `propose_plan` tool: emits PLAN_PROPOSED, waits for the user's decision.
        # An approving result flips the live PermissionEngine out of plan mode (same session,
        # context kept). None on surfaces that can't prompt (the tool then no-ops).
        self.plan_approver = plan_approver
        # Handles the `ask_user` tool: turns a question into an Inbox item and waits for the answer
        # (answerable inline in a live session or from the Inbox when unattended). None on surfaces
        # that can't ask (the tool then no-ops).
        self.question_asker = question_asker
        # Auto-compaction (OPE-27) — set post-construction by the surface/manager so the
        # constructor footprint stays put. `compaction_settings` is a live getter (Settings
        # changes apply without a rebuild); `is_attended` gates the failure prompt (None →
        # treat as unattended: never park a background run on internal bookkeeping).
        # `compaction_observer` is notified with every NEW state (compaction AND trim) so
        # the manager can persist the mechanical working state into long-lived memory
        # (structured note-taking — Anthropic's second pillar, survives across sessions).
        self.compaction_state: Optional[_compaction.CompactionState] = None
        self.compaction_settings: Optional[Callable[[], dict[str, Any]]] = None
        # **W32（第 86 回合）· 工具装载档**：`"eager"`（默认＝今天的行为：**全量工具表**）或
        # `"codemode"` includes the registered resident tools, the catalog, and search_tools.
        self.tool_loading: str = str(tool_loading or "eager")
        if self._routing_isolated and self.tool_loading.strip().lower() == "gateway":
            self.tool_loading = "codemode" if str(tool_directory or "") else "eager"
        #: `codemode` 档下**本会话已装载**的工具名（搜索命中即写进来；下一请求带它们的完整签名）。
        #: **寿命＝本会话、单调增长，不逐轮清空**（第 88 回合改正口径；第 86 件那句"本轮"写错了）：
        #: 工具表在 provider 那边属**前缀** ⇒ 逐轮清空会让**每个回合边界**变成一次全量 cache write。
        self._turn_tool_loads: set[str] = set()
        #: **W32 第 106 回合**：目录里打了 `*` 的名字 ⇒ **必须出现在发出去的表里**（承诺为真）。
        self._directory_chosen: tuple[str, ...] = tuple(tool_directory_chosen or ())
        # **W33（第 94 回合）· 工具结果外溢**：`None`（默认）＝ **不开这一档** ⇒ 工具结果逐字照今天进上下文。
        # 开了的时候：超过 `tools/spill.TOOL_OUTPUT_MAX_CHARS` 的结果**落盘**，进上下文的只有"定位符＋取回指引"；
        # **落盘失败 ⇒ 原样返回原文**（fail-safe，见 `coworker/tools/spill.py`）。
        self.tool_spill_root: Optional[Path] = Path(tool_spill_root) if tool_spill_root else None
        # **W36（第 95 回合）· 资源型硬闸 ＋ 每步落盘**：与既有三层"有没有进展"型停手**并列**
        # （不删、不合并、不改语义）。**每一项 0 ＝ 关**；全关时 `enabled` 为假 ⇒ 提示与行为逐字不变。
        from .turn_limits import (
            DEFAULT_SESSION_COST_LIMIT_USD,
            DEFAULT_TURN_TOKEN_LIMIT,
            StepTrace,
            TurnBudget,
            _clamp_nonneg_float,
            _clamp_nonneg_int,
        )

        budget_kwargs: dict[str, Any] = dict(turn_limits or {})
        if max_steps is not None:
            budget_kwargs["step_limit"] = _clamp_nonneg_int(max_steps)
        if max_cost_usd is not None:
            budget_kwargs["cost_limit_usd"] = _clamp_nonneg_float(max_cost_usd)
        if turn_token_limit is not None:
            budget_kwargs["turn_token_limit"] = _clamp_nonneg_int(turn_token_limit)
        elif (
            "turn_token_limit" not in budget_kwargs
            and _clamp_nonneg_float(budget_kwargs.get("cost_limit_usd", 0.0)) > 0.0
        ):
            budget_kwargs["turn_token_limit"] = DEFAULT_TURN_TOKEN_LIMIT
        if session_cost_limit_usd is not None:
            budget_kwargs["session_cost_limit_usd"] = _clamp_nonneg_float(session_cost_limit_usd)
        elif (
            turn_limits is not None
            and "session_cost_limit_usd" not in budget_kwargs
            and _clamp_nonneg_float(budget_kwargs.get("cost_limit_usd", 0.0)) > 0.0
        ):
            budget_kwargs["session_cost_limit_usd"] = max(
                DEFAULT_SESSION_COST_LIMIT_USD,
                _clamp_nonneg_float(budget_kwargs.get("cost_limit_usd", 0.0)),
            )
        effective_lead = (
            self._dual_router.config.resolve_lead(self.model)
            if self._dual_router.config.enabled
            else self.model
        )
        budget_kwargs.setdefault("price", _price_for(effective_lead))
        self._budget = TurnBudget(**budget_kwargs)
        self._budget_configured: bool = any(
            v is not None
            for v in (
                turn_limits,
                max_steps,
                max_cost_usd,
                session_cost_limit_usd,
                turn_token_limit,
            )
        )
        self._step_trace = StepTrace(step_trace_path)
        self._budget_started = False
        #: 会话级累计美元开销（跨轮持久化在引擎实例上，不随每轮 `_budget.start()` 归零）。
        self._session_cost_usd: float = 0.0
        #: 连续无进展轮数（与 `iterations` 解耦：有实质写入推进即清零，专供 `attempt_round_limit` 判定）。
        self._rounds_without_progress: int = 0
        self._round_progressed: bool = False
        # **W38 第一步（第 99 回合）· 编辑后诊断块**：**默认关** ⇒ 工具结果逐字照今天；
        # 开了以后，**编辑类工具的结果**后面会附一段"只报 error、每文件 ≤20、单文件、超时即放弃"的
        # 诊断块（**不是一件新工具**：工具池仍是 94 件）。语义见 `coworker/tools/diagnostics.py`。
        self.edit_diagnostics: bool = bool(edit_diagnostics)
        # **第 203 件**：**项目级检查**（**默认关** ⇒ 逐字回今天）；`_project_checked_this_turn`
        # 就是那条**硬上限"每轮最多跑一次"**的账（每轮在 `_start_budget()` 里清零）。
        self.edit_diagnostics_project_check: bool = bool(edit_diagnostics_project_check)
        self._project_checked_this_turn: bool = False
        # **C5（第 187 件）**：`run_shell` 的推进信号（**默认关** ⇒ `_is_progress` 逐字照今天）。
        # `_shell_fp` ＝ 上一次 shell 调用后记下的**工作区字节指纹**（当基线与下一次比）。
        self.shell_progress_signal: bool = bool(shell_progress_signal)
        self._shell_fp: Optional[dict[str, str]] = None
        #: **不健康自动收紧**（W36 第 100 回合）：开着时，**被闸停住**之后把上限收一档（×0.5，带下限），
        #: 并把"改前／改后"写进审计与退出记录 —— **收紧也是留痕的**。
        self.turn_limits_autotighten: bool = bool(turn_limits_autotighten)
        self.turn_limits_tightened: list[dict[str, Any]] = []
        #: **W40（第 104 回合）**：`True` ⇒ 工具表按名字字母序发（顺序稳定、前缀字节稳定）。
        self.stable_prefix: bool = bool(stable_prefix)
        #: **W41（第 105 回合）**：输出上限与推理档位（**都默认"不显式发"** ⇒ 行为与今天逐字相同），
        #: 以及**最近一次调用那一行的真实输出**（验收 (a) 要求"每次调用打一行"）。
        self.model_max_tokens: int = int(model_max_tokens or 0)
        self.model_reasoning_effort: str = str(model_reasoning_effort or "")
        self.last_call_params_line: str = ""
        #: **W33 补半件（第 109 回合）**：截断层开关（**默认关** ⇒ 只有 W33 那层在管）。
        self.truncate_layer: bool = bool(truncate_layer)
        #: **W42（第 108 回合）**：`None` ＝ 不开（默认）⇒ 写工具行为与今天逐字相同。
        if edit_guard:
            from .tools.edit_guard import EditGuard

            self.edit_guard: Optional[Any] = EditGuard()
        else:
            self.edit_guard = None
        #: **W38 下半（第 101 回合）**：最近一次符号地图的 token 数与记账（装配处在 `agent.context_provider`）。
        self.last_repomap_tokens: int = 0
        self.last_repomap_meta: dict[str, Any] = {}
        self.compaction_observer: Optional[
            Callable[[_compaction.CompactionState], None]
        ] = None
        self.is_attended: Optional[Callable[[], bool]] = None
        self._last_context_tokens: Optional[int] = None
        # **C2（第 175 件）**：上一次 prune 的记账（`pruned`／`pruned_chars`／`skipped_protected`）。
        self._last_prune: dict[str, Any] = {}
        #: **W37（第 102 回合）**：这个数是**怎么来的** —— `"provider"`（真 usage）或
        #: `"estimate"`（估算兜底）。**判定必须优先用真 usage**，估算只是兜底且要留痕。
        self._last_context_tokens_source: str = "none"
        #: **930 交付完整性（J2 归因 §7-1）· 出站上下文自证**：这一轮里"报过一次"的闸门
        #: （每轮开头清）＋ **这条会话里已经报过的"形状"**（`(比例档, 出站条数)`，**跨轮不清**，
        #: 用来做到"相同形状只报一次"、不刷屏）。两者都**只影响审计/提示**，不碰出站内容。
        self._context_feed_reported: bool = False
        self._context_feed_shapes: set[tuple[int, int]] = set()
        #: **930（J2 归因 §7-1）**：上一次**真的发给 provider 的那一份**（`_astream` 里把同一份
        #: 列表留个引用）。自证量的是**它**——不重算一遍 `_outbound_messages()`（那会多跑一次
        #: `context_provider`／prune／caption，而且量到的是"现在"、不是"发出去的那份"）。
        self._last_outbound_messages: Optional[list[dict[str, Any]]] = None
        self.audit_context: dict[str, Any] = {}
        # Metering attribution for this engine's model calls (upgrade plan §7 阶段 0②).
        # `usage_purpose` names the call path (main / retry / resume — the runner overrides
        # it to "subagent"); session/employee/workspace are read from `audit_context`,
        # which `agent.build_engine` already stamps for every managed engine.
        self.usage_purpose: str = _usage.PURPOSE_MAIN
        self.usage_employee: str = ""
        # 阶段 1 ②: the employee object this engine runs as ("" = none named). Set by the
        # manager when a session/routine is owned by an employee; it is attribution, not
        # authority — the permission engine and executor are untouched by it.
        self.employee_id: str = ""
        self.usage_scope_id: str = ""
        # Current runtime rules are provider context, not a rewrite of the saved
        # transcript. In particular, inserting into an imported history would move
        # its compaction boundary. Only a genuinely new conversation gets the
        # historical initial-system record; None/empty keep legacy behavior.
        instructions = instructions if (instructions or "").strip() else None
        self._initial_directory_base_instructions = instructions
        self._directory_base_instructions = instructions
        self.work_base_instructions = instructions
        self._work_judgment_system_block: str = ""
        self._work_review_judgment = ""
        self._work_review_boundaries: tuple[dict[str, Any], ...] = ()
        self._work_judgment_mode: Optional[str] = None
        self._work_judgment_dirty: bool = False
        self._work_judgment_active_binding: Optional[dict[str, Any]] = None
        self._turn_ephemeral: bool = False
        self._turn_read_trace: Optional[dict[str, Any]] = None
        self._turn_personal_context_trace: Optional[dict[str, Any]] = None
        self._turn_started_mono: Optional[float] = None
        self._turn_ttft_ms: Optional[float] = None
        self._turn_timing_ms: dict[str, float] = {
            "kdna_routing_ms": 0.0,
            "kdna_read_ms": 0.0,
            "llm_ms": 0.0,
            "tool_ms": 0.0,
            "review_ms": 0.0,
        }
        self.work_judgment_resolver: Optional[Callable[..., tuple[dict, dict]]] = None
        self.personal_context_resolver: Optional[Callable[..., dict[str, Any]]] = None
        self._directory_registry_key = (
            self._tool_directory_registry_key()
            if str(tool_directory or "") and self.tool_loading == "codemode" else None
        )
        self._current_instructions = instructions
        # **W32（第 86 回合）**：`codemode` 档把**工具目录**接在系统提示尾部——
        # 注册表 schema/namespace 不变时目录字节稳定；合法工具池变更时与 chosen 同源更新。
        # `eager` 档是空串 ⇒ 提示逐字不变；目录投影不重写 canonical history。
        if str(tool_directory or "") and self.tool_loading == "codemode":
            self._current_instructions = f"{self._current_instructions or ''}\n\n{tool_directory}".strip()
        if instructions and not self.messages and persist_initial_instructions:
            self.messages.insert(0, {"role": "system", "content": self._current_instructions})
        self._cancel = asyncio.Event()
        # B4 #441: consecutive context-overflow forced-compaction passes this turn.
        self._overflow_compactions = 0
        self._turn_truncated = False
        # Each pending steering message: (text, optional MessageSource sidecar dict).
        self._steering: list[tuple[str, Optional[dict[str, Any]]]] = []
        # **W39②（第 124 件）**：后台/长任务输出的**回喂游标**——每条后台任务一个**只读**游标
        # （`shell.peek_since`，**不消费**模型 `shell_task_output` 那条读游标），把"自上次以来
        # 的新行"经**既有 steering 注入通路**送进这一轮。**空 dict／无 session_id ＝ 今天的行为。**
        self._bg_feed_cursors: dict[str, int] = {}
        self._bg_feed_pushes = 0
        # In-memory anchor for this user request, including subsequent steering.
        # Normal compaction can summarize it; lightweight clearing must not.
        self._tool_evidence_user: Optional[dict[str, Any]] = None
        self.reply_artifact_history = False
        self.work_artifact_review = False
        self._work_artifact_review: Optional[_WorkArtifactReview] = None
        self._decision_draft: _decision_review.ReviewDraft | None = None
        self._decision_edit: tuple[ToolCall, WriteRecord, bytes] | None = None
        # Host-only identity of the canonical request; steering is not a new turn.
        self._project_delivery_user: Optional[dict[str, Any]] = None
        self._project_delivery_execution_failed = False
        # tool_call.id → the standing rule that auto-allowed it ("tool → target"), so the
        # TOOL_FINISHED event can carry the note to the tool card (§25).
        self._standing_notes: dict[str, str] = {}
        self._interrupt_hooks: list[Callable[[], None]] = list(interrupt_hooks or [])
        # Per-turn attribution (narrative baseline §7 #4): identity of the active
        # judgment asset whose capsule was injected into THIS engine's instructions
        # at build time. Set by the builder (agent.py); engine.py stays workspace-
        # agnostic and just carries it on every turn_start. None when no asset.
        self.kdna_active: Optional[dict[str, Any]] = None
        # Optional per-turn 0.6.0 selective-read resolver attached by build_engine
        # for native workspace-active KDNA assets (no explicit task binding).
        self._workspace_capsule_resolver: Optional[
            Callable[[Optional[str]], Optional[tuple[str, Optional[dict[str, Any]], bool]]]
        ] = None
        self._last_workspace_capsule_meta: Optional[dict[str, Any]] = None
        # Bug 3B (Prompt Caching): per-turn query-matched workspace KDNA capsule
        # block injected into the outbound ephemeral tail (`_outbound_messages`)
        # instead of rewriting `_directory_base_instructions` / `_current_instructions`.
        self._turn_workspace_capsule_block: str = ""
        #: **W28 前置小件**：**本轮**（`TURN_START`→`TURN_END`）**读过的外部内容来源**（只读标记）。
        #: 判定点＝**工具执行完成时**按风险类判（`egress`／`external` 两类都算"离开了这台机器"）；
        #: 记的是 `{tool, target}`（供"致命三件套"那条红线**再确认时说明来源**用）。
        #: **只标记、不阻断**：它不影响任何一次授权判定。
        self.turn_external_content: list[dict[str, Any]] = []
        self._resumed_reconfirmation_id: Optional[str] = None
        #: Ephemeral per-turn confirmation allowing read-only built-in public web tools
        #: (`web_search`/`web_fetch`/`research`) to continue after an explicit user approval.
        #: Cleared unconditionally at every TURN_START; never covers connectors, browser, or shell.
        self._turn_public_web_reconfirm_approved: bool = False
        #: Lethal Trifecta Leg 1 — local/private data reads observed in this session
        #: (persists across turns because prior tool results stay in conversation history)
        #: and in the current turn. Pure public web research without any local private
        #: read has no local-data exfiltration path; once any local/private tool runs,
        #: all outbound calls (including ``web_search``/``web_fetch``/``research``) are
        #: re-confirmed whenever external content is present.
        self.session_private_data_reads: list[dict[str, Any]] = []
        self.turn_private_data_reads: list[dict[str, Any]] = []
        self.has_preloaded_private_context: bool = bool(has_preloaded_private_context)
        self._non_private_spill_locators: set[str] = set()
        #: **失败早停（第 58 回合）**：这一轮里 `(工具, 目标)` → 连续失败次数。
        #: 成功即清零；**换目标/换工具另起一条**（只有同一件事连试 N 次才停）。
        self.failure_streak: dict[tuple[str, str], int] = {}
        #: 触发早停时的读数：`(code, tool, target, count)`；`None`＝没触发。
        self.stop_reason: Optional[tuple[str, str, str, int]] = None
        #: **无进展早停（第 59 回合）**：`(上一个工具名, 连续次数)` —— 换工具从 1 重新数；
        #: **一次成功的写入（推进）把链条清零**。
        self.tool_run: tuple[str, int] = ("", 0)
        #: **930 交付完整性（J2 归因 §7-2）**：这一轮里 `(工具, sha1(参数))` →
        #: `(重复次数, 上一次返回的指纹)`。与上面那条**并列**：**换工具不清零**（这正是
        #: "交替型重读"要补的盲区）；**返回内容变了 ⇒ 这条签名从 1 重数**（合法轮询不该被停）；
        #: **一次成功的写入（推进）把整张表清空**。
        self.repeat_calls: dict[tuple[str, str], tuple[int, str]] = {}
        self._turn_search_queries: set[tuple[str, str]] = set()
        #: **第 60 回合**：这一轮**最后一次尝试**的读数 `(工具, 目标, 状态)` —— 只用来让
        #: "我卡住了"那句能说出**卡在哪**（不参与任何判定）。
        self.last_attempt: tuple[str, str, str] = ("", "", "")
        #: **第 55 回合**：**本回合入站 origin**（渠道入站消息的结构化来源，只留判定要用的四个字段）。
        #: 生命周期＝**这一轮**（`_turn_start_event` 每轮开头重置；没有来源的入口置 `None`）。
        #: 用途只有一个：`coworker/reply_origin.py` 那一格"私聊回给发起人本人 ⇒ 按写处理"。
        #: **它不参与任何别的判定**，也不进持久化载荷。
        self.turn_origin: Optional[dict[str, Any]] = None
        #: **第 57 回合（W21 三档）**：本会话的**有效档**（`""`＝**不启用**＝今天的语义）。
        #: 由宿主（`manager`）按"用户/项目/员工"三级算好、经 `set_permission_tier()` 装上来；
        #: 只有配了档位才会装 `tier_authority` 那一格 —— **默认关**，所以既有行为一格不变。
        self.permission_tier: str = ""
        # 把那一格装上（宿主已自装则不覆盖）。钩子读的是**当下的** `turn_origin`，不缓存。
        from .reply_origin import configure_reply_origin_authority

        configure_reply_origin_authority(self)

    @property
    def turn_has_external_content(self) -> bool:
        """**W28 前置小件**：**这一轮到底有没有读过机器外面的东西**（只读视图）。

        「致命三件套」那条红线（同一轮里既有私有数据、又有外部输入、又要外发 ⇒ 再确认一次）
        要读的就是它——**只读**，不参与任何一次授权判定。
        """
        return bool(self.turn_external_content)

    def _known_non_private_spill_locators(self) -> set[str]:
        """Spill/truncation locators demonstrably produced by ``_NON_PRIVATE_TOOLS`` in this session."""
        locators: set[str] = set(self._non_private_spill_locators)
        pre_exec_refused = {"denied", "refused", "hook_blocked", "interrupted"}
        call_names: dict[str, str] = {}
        for msg in self.messages:
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")
            if role == "assistant":
                for tc in msg.get("tool_calls") or ():
                    if not isinstance(tc, dict):
                        continue
                    cid = str(tc.get("id") or "")
                    fn = tc.get("function") or {}
                    name = str(fn.get("name") or tc.get("name") or "").strip().lower()
                    if cid and name:
                        call_names[cid] = name
            elif role == "tool":
                display = msg.get("_display") if isinstance(msg.get("_display"), dict) else {}
                status = str(display.get("tool_status") or "").strip().lower()
                if status in pre_exec_refused:
                    continue
                cid = str(msg.get("tool_call_id") or "")
                name = call_names.get(cid) or str(msg.get("name") or "").strip().lower()
                if name in _NON_PRIVATE_TOOLS:
                    for sidecar_key in ("_spill", "_truncated"):
                        meta = msg.get(sidecar_key)
                        if isinstance(meta, dict):
                            loc = str(meta.get("locator") or "").strip()
                            if loc:
                                locators.add(loc)
        return locators

    def _messages_have_private_data_read(self, *, skip_current_clarifications: bool = False) -> bool:
        """Fail-closed scan of conversation history (e.g. resumed sessions) for local/private reads."""
        pre_exec_refused = {"denied", "refused", "hook_blocked", "interrupted"}
        call_names: dict[str, str] = {}
        call_args: dict[str, dict[str, Any]] = {}
        non_private_locators: set[str] = set(self._non_private_spill_locators)
        last_user = next((index for index in range(len(self.messages) - 1, -1, -1)
                         if isinstance(self.messages[index], dict) and self.messages[index].get("role") == "user"), -1)
        for index, msg in enumerate(self.messages):
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")
            if role == "user":
                if msg.get("attachments"):
                    return True
                display = msg.get("_display")
                if isinstance(display, dict) and (
                    display.get("kind") == "user_attachments"
                    or bool(display.get("attachments"))
                ):
                    return True
                content = msg.get("content")
                if isinstance(content, str):
                    if "[Attached text file:" in content or "[Begin attached text]" in content:
                        return True
                elif isinstance(content, list):
                    for part in content:
                        if not isinstance(part, dict):
                            continue
                        part_type = str(part.get("type") or "").lower()
                        if part_type not in {"", "text", "input_text"}:
                            return True
                        text = part.get("text")
                        if isinstance(text, str) and (
                            "[Attached text file:" in text or "[Begin attached text]" in text
                        ):
                            return True
            elif role == "assistant":
                for tc in msg.get("tool_calls") or ():
                    if not isinstance(tc, dict):
                        continue
                    cid = str(tc.get("id") or "")
                    fn = tc.get("function") or {}
                    name = str(fn.get("name") or tc.get("name") or "").strip().lower()
                    if cid and name:
                        call_names[cid] = name
                        if name == "read_tool_output":
                            raw_args = fn.get("arguments") if isinstance(fn, dict) else tc.get("arguments")
                            if isinstance(raw_args, dict):
                                call_args[cid] = raw_args
                            elif isinstance(raw_args, str) and raw_args.strip():
                                try:
                                    parsed = json.loads(raw_args)
                                    if isinstance(parsed, dict):
                                        call_args[cid] = parsed
                                except (TypeError, ValueError):
                                    pass
            elif role == "tool":
                display = msg.get("_display") if isinstance(msg.get("_display"), dict) else {}
                status = str(display.get("tool_status") or "").strip().lower()
                if status in pre_exec_refused:
                    continue
                cid = str(msg.get("tool_call_id") or "")
                name = call_names.get(cid) or str(msg.get("name") or "").strip().lower()
                if not name:
                    # Fail-closed: orphaned tool output with unknown tool name may carry private data.
                    return True
                if name in _NON_PRIVATE_TOOLS:
                    for sidecar_key in ("_spill", "_truncated"):
                        meta = msg.get(sidecar_key)
                        if isinstance(meta, dict):
                            loc = str(meta.get("locator") or "").strip()
                            if loc:
                                non_private_locators.add(loc)
                    continue
                if name == "ask_user" and (
                    display.get("early_question_choice") is True
                    or (skip_current_clarifications and 0 <= last_user < index
                        and display.get("additional_question_answer") is True)
                ):
                    continue
                if (name == "list_files" and status == "ok" and msg.get("content") == "[]"
                        and msg.get("_empty_workspace_listing") is True):
                    continue
                if name == "read_tool_output":
                    args = call_args.get(cid) or {}
                    locator = str(args.get("locator") or "").strip()
                    if locator and locator in non_private_locators:
                        continue
                    return True
                return True
        return False

    @property
    def session_has_private_data_read(self) -> bool:
        """Whether this session has read/accessed any local private files, credentials, or shell output."""
        return bool(
            self.has_preloaded_private_context
            or self.session_private_data_reads
            or self.turn_private_data_reads
            or self._messages_have_private_data_read()
        )

    @property
    def system_instructions(self) -> str:
        """The instructions this engine was built with — a read-only view.

        阶段 12 uses it to prove the frozen-snapshot property: the bounded-memory block is read
        once at build time, so this string is byte-identical before and after a mid-session
        memory write, and the prompt cache is never invalidated by the growth loop.
        """
        return self._current_instructions or ""

    def release_task_judgment(self) -> None:
        """Retire the private input when its one companion task ends."""
        self._initial_directory_base_instructions = self.work_base_instructions
        self._directory_base_instructions = self.work_base_instructions
        self._current_instructions = self.work_base_instructions
        self._work_judgment_system_block = ""
        self._last_outbound_messages = None
        self._work_review_boundaries = ()
        self.kdna_active = None
        self._workspace_capsule_resolver = None
        self._last_workspace_capsule_meta = None
        self._turn_workspace_capsule_block = ""
        self._refresh_tool_directory(force=True)

    # -- runtime budget & session cost controls ---------------------------------
    @property
    def session_cost_usd(self) -> float:
        """Cumulative USD cost recorded across turns in this engine session."""
        return max(self._session_cost_usd, self._budget.session_cost_usd)

    def add_session_cost(self, delta_usd: float) -> float:
        """Add an external cost delta (e.g., from a subagent run) into session totals."""
        amount = float(delta_usd or 0.0)
        if amount > 0.0:
            self._session_cost_usd = max(
                self._session_cost_usd + amount,
                self._budget.add_session_cost(amount),
            )
            self._budget.session_cost_usd = self._session_cost_usd
        return self._session_cost_usd

    @property
    def max_steps(self) -> int:
        return int(self._budget.step_limit)

    @max_steps.setter
    def max_steps(self, value: int) -> None:
        from .turn_limits import _clamp_nonneg_int

        self._budget.step_limit = _clamp_nonneg_int(value)
        self._budget_configured = True

    @property
    def max_cost_usd(self) -> float:
        return float(self._budget.cost_limit_usd)

    @max_cost_usd.setter
    def max_cost_usd(self, value: float) -> None:
        from .turn_limits import _clamp_nonneg_float

        self._budget.cost_limit_usd = _clamp_nonneg_float(value)
        self._budget_configured = True

    @property
    def session_cost_limit_usd(self) -> float:
        return float(self._budget.session_cost_limit_usd)

    @session_cost_limit_usd.setter
    def session_cost_limit_usd(self, value: float) -> None:
        from .turn_limits import _clamp_nonneg_float

        self._budget.session_cost_limit_usd = _clamp_nonneg_float(value)
        self._budget_configured = True

    @property
    def turn_token_limit(self) -> int:
        return int(self._budget.turn_token_limit)

    @turn_token_limit.setter
    def turn_token_limit(self, value: int) -> None:
        from .turn_limits import _clamp_nonneg_int

        self._budget.turn_token_limit = _clamp_nonneg_int(value)
        self._budget_configured = True

    def set_limits(
        self,
        *,
        max_steps: Optional[int] = None,
        max_cost_usd: Optional[float] = None,
        session_cost_limit_usd: Optional[float] = None,
        turn_token_limit: Optional[int] = None,
        wall_seconds: Optional[float] = None,
        format_error_limit: Optional[int] = None,
    ) -> dict[str, Any]:
        """Runtime override entry point for per-turn and per-session hard limits."""
        from .turn_limits import _clamp_nonneg_float, _clamp_nonneg_int

        self._budget_configured = True
        if max_steps is not None:
            self._budget.step_limit = _clamp_nonneg_int(max_steps)
        if max_cost_usd is not None:
            self._budget.cost_limit_usd = _clamp_nonneg_float(max_cost_usd)
        if session_cost_limit_usd is not None:
            self._budget.session_cost_limit_usd = _clamp_nonneg_float(session_cost_limit_usd)
        if turn_token_limit is not None:
            self._budget.turn_token_limit = _clamp_nonneg_int(turn_token_limit)
        if wall_seconds is not None:
            self._budget.wall_seconds = _clamp_nonneg_float(wall_seconds)
        if format_error_limit is not None:
            self._budget.format_error_limit = _clamp_nonneg_int(format_error_limit)
        return self.limits_snapshot()

    def limits_snapshot(self) -> dict[str, Any]:
        """Current active limits and cumulative session/turn spend snapshot."""
        return {
            "max_steps": int(self._budget.step_limit),
            "max_cost_usd": float(self._budget.cost_limit_usd),
            "session_cost_limit_usd": float(self._budget.session_cost_limit_usd),
            "turn_token_limit": int(self._budget.turn_token_limit),
            "wall_seconds": float(self._budget.wall_seconds),
            "format_error_limit": int(self._budget.format_error_limit),
            "turn_cost_usd": round(self._budget.cost_usd, 6) if self._budget.cost_known else None,
            "session_cost_usd": round(self.session_cost_usd, 6),
            "cost_known": bool(self._budget.cost_known),
            "turn_total_tokens": int(self._budget.total_tokens),
            "session_tokens": int(self._budget.session_tokens),
        }

    def _sync_dual_router(self) -> None:
        """Keep ``_dual_router.config`` aligned with top-level engine attributes."""
        from .providers.dual_routing import DualModelConfig

        self._dual_router.config = DualModelConfig(
            enabled=bool(getattr(self, "dual_model_routing", False)),
            lead_model=str(getattr(self, "lead_model", "") or "").strip(),
            worker_model=str(getattr(self, "worker_model", "") or "").strip(),
            max_consecutive_worker_calls=getattr(
                self._dual_router.config, "max_consecutive_worker_calls", 0
            ),
        )

    def _refresh_budget_price(self) -> None:
        """Keep ``self._budget.price`` (and pre-spend ``cost_known``) aligned with the active model."""
        effective_lead = (
            self._dual_router.config.resolve_lead(self.model)
            if self._dual_router.config.enabled
            else self.model
        )
        new_price = _price_for(effective_lead)
        self._budget.price = new_price
        if (
            not self._budget_started
            and self._budget.model_calls == 0
            and self._budget.cost_usd == 0.0
            and self._budget.total_tokens == 0
        ):
            self._budget.cost_known = new_price is not None

    def _build_usage_payload(
        self,
        *,
        model: str,
        usage: Any,
        delta_cost: float,
        call_price: Any,
        routing_role: str,
        force_cost_fields: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"model": model, **usage.as_dict()}
        if (
            force_cost_fields
            or self._budget.enabled
            or self._budget_configured
            or self._dual_router.config.enabled
        ):
            payload.update(
                {
                    "call_cost_usd": (
                        round(delta_cost, 6) if call_price is not None else None
                    ),
                    "turn_cost_usd": (
                        round(self._budget.cost_usd, 6)
                        if self._budget.cost_known
                        else None
                    ),
                    "session_cost_usd": round(self.session_cost_usd, 6),
                    "cost_known": bool(self._budget.cost_known),
                    "turn_cost_limit_usd": float(self._budget.cost_limit_usd),
                    "session_cost_limit_usd": float(
                        self._budget.session_cost_limit_usd
                    ),
                    "routing_role": routing_role,
                }
            )
        return payload

    def set_dual_routing(
        self,
        *,
        enabled: Optional[bool] = None,
        lead_model: Optional[str] = None,
        worker_model: Optional[str] = None,
        capability_gateway: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Update live dual-model routing / capability-gateway settings on this engine."""
        if getattr(self, "_routing_isolated", False):
            self.dual_model_routing = False
            self.lead_model = ""
            self.worker_model = ""
            self.capability_gateway = False
            if str(getattr(self, "tool_loading", "eager") or "eager").strip().lower() == "gateway":
                self.tool_loading = (
                    "codemode" if self._directory_registry_key is not None else "eager"
                )
            self._sync_dual_router()
            return self.dual_routing_snapshot()
        if enabled is not None:
            self.dual_model_routing = bool(enabled)
        if lead_model is not None:
            self.lead_model = str(lead_model).strip()
        if worker_model is not None:
            self.worker_model = str(worker_model).strip()
        if capability_gateway is not None:
            self.capability_gateway = bool(capability_gateway)
            if capability_gateway is False:
                if (
                    str(getattr(self, "tool_loading", "eager") or "eager").strip().lower()
                    == "gateway"
                ):
                    self.tool_loading = (
                        "codemode" if self._directory_registry_key is not None else "eager"
                    )
            else:
                self._capability_gateway_forced_off = False
        self._sync_dual_router()
        self._refresh_budget_price()
        return self.dual_routing_snapshot()

    def dual_routing_snapshot(self) -> dict[str, Any]:
        """Current live Lead/Worker routing and capability-gateway config."""
        self._sync_dual_router()
        return {
            "enabled": bool(self.dual_model_routing),
            "dual_model_routing": bool(self.dual_model_routing),
            "lead_model": self.lead_model,
            "worker_model": self.worker_model,
            "capability_gateway": bool(self.capability_gateway),
        }

    def _gateway_enabled(self) -> bool:
        if getattr(self, "_routing_isolated", False):
            return False
        if bool(getattr(self, "capability_gateway", False)):
            return True
        if getattr(self, "_capability_gateway_forced_off", False):
            return False
        return (
            str(getattr(self, "tool_loading", "eager") or "eager").strip().lower()
            == "gateway"
        )

    def _build_capability_gateway(self) -> Any:
        factory = getattr(self, "_capability_gateway_factory", None)
        if callable(factory):
            return factory()
        from .capability_gateway import CapabilityGateway
        from .tools.kdna_library import KdnaLibrary

        ws = ""
        roots = getattr(self, "roots", None) or []
        if roots:
            ws = str(getattr(roots[0], "path", "") or "")
        if not ws:
            ws = str((getattr(self, "audit_context", None) or {}).get("workspace") or "")
        return CapabilityGateway(
            registry=self.registry,
            loaded_tools=self._turn_tool_loads,
            skill_loader=getattr(self, "skill_loader", None),
            workspace=ws or None,
            kdna_library=KdnaLibrary,
        )

    # -- external controls ------------------------------------------------------
    def check_runtime(self):
        if self.runtime_guard is not None:
            self.runtime_guard()

    def _revoke_pending_approvals(self) -> int:
        """Invalidate every unconsumed action-approval token owned by this engine/session."""
        revoked = 0
        seen_stores: set[int] = set()
        for store in (
            getattr(self, "approvals", None),
            getattr(getattr(self, "permissions", None), "approvals", None),
        ):
            if store is None or id(store) in seen_stores:
                continue
            seen_stores.add(id(store))
            try:
                pending_fn = getattr(store, "pending", None)
                if callable(pending_fn):
                    revoked += len(pending_fn())
                revoke_all = getattr(store, "revoke_all", None)
                if callable(revoke_all):
                    revoke_all()
            except Exception:
                pass
        bindings = getattr(self, "_action_bindings", None)
        if isinstance(bindings, dict):
            entries = list(bindings.values())
            bindings.clear()
            store = getattr(self, "approvals", None)
            revoke = getattr(store, "revoke", None) if store is not None else None
            if callable(revoke):
                for _tc, binding in entries:
                    try:
                        revoke(binding)
                    except Exception:
                        pass
        return revoked

    def _hard_stop_executors(self, *, kill_background: bool = True) -> dict[str, Any]:
        """Trigger ``hard_stop(kill_background=...)`` on any attached shell executor(s)."""
        killed_foreground = False
        killed_background = 0
        killed_pids: list[int] = []
        seen: set[int] = set()
        for executor in (
            getattr(self, "executor", None),
            getattr(self, "_scope_executor", None),
        ):
            if executor is None or id(executor) in seen:
                continue
            seen.add(id(executor))
            try:
                hook = getattr(executor, "hard_stop", None)
                if callable(hook):
                    res = hook(kill_background=kill_background) or {}
                    if isinstance(res, dict):
                        if res.get("killed_foreground"):
                            killed_foreground = True
                        bg = res.get("killed_background")
                        if isinstance(bg, int):
                            killed_background += bg
                        elif isinstance(bg, (list, tuple, set)):
                            killed_background += len(bg)
                        for pid in res.get("killed_pids") or ():
                            if isinstance(pid, int) and pid > 0 and pid not in killed_pids:
                                killed_pids.append(pid)
                else:
                    interrupt_now = getattr(executor, "interrupt_now", None)
                    if callable(interrupt_now):
                        interrupt_now()
                    close_fn = getattr(executor, "close", None)
                    if callable(close_fn):
                        close_fn()
            except Exception:
                pass  # best-effort: a dead executor must not block the stop
        return {
            "killed_foreground": killed_foreground,
            "killed_background": killed_background,
            "killed_pids": killed_pids,
        }

    def request_interrupt(self, *, hard: bool = False) -> dict[str, Any]:
        """Stop the turn as soon as possible, from ANY state: mid-stream (the producer
        thread drops the stream between chunks), mid-tool (interrupt hooks kill the
        running command), awaiting an approval/question/plan (the await resolves as
        interrupted), or between iterations (the loop checkpoint). Every pending
        tool_call still gets a tool-error result so the history never carries orphans
        (hosted templates reject them, and durable-resume would re-prompt them).

        Always revokes unconsumed action-approval tokens so no pre-stop approval can
        execute after Stop. When ``hard=True``, also invokes ``hard_stop(kill_background=True)``
        on attached tool executors to kill the full POSIX process group and background tasks.
        """
        self._cancel.set()
        revoked_approvals = self._revoke_pending_approvals()
        for hook in self._interrupt_hooks:
            try:
                hook()
            except Exception:
                pass  # best-effort: a dead executor must not block the stop
        hard_stop_result: Optional[dict[str, Any]] = None
        if hard:
            hard_stop_result = self._hard_stop_executors(kill_background=True)
        return {
            "interrupted": True,
            "hard": bool(hard),
            "revoked_approvals": revoked_approvals,
            "hard_stop": hard_stop_result,
        }

    async def _cancelled(self) -> bool:
        """Resolve once the user's stop flag is set — awaited from ANY event loop.

        `asyncio.Event` binds itself to the first loop that *awaits* it and then raises
        ``RuntimeError("<Event …> is bound to a different event loop")`` on every other loop
        (`asyncio.mixins._LoopBoundMixin`). `is_set()` is a plain flag read, safe from any loop or
        thread, so this wait polls that flag instead of awaiting the Event.

        Why it matters (2026-09-20, delivery 0 of 阶段 15B): the engine legitimately outlives a
        loop — `tests/test_prompt_cache_layout.py` drives one engine with one `asyncio.run` per
        turn, and an embedder may create a loop per session. Two shipped paths consumed the
        loop-bound failure *silently as a stop*: `_astream` saw its cancel waiter "done", took the
        `get_task not in done` branch, **dropped the in-flight chunk** and ended the turn short
        (measured: 8 provider calls instead of 9, 717 loop-bound errors over 60 runs), and
        `_interruptible` resolved a pending approval as interrupted. Both are false "the user
        stopped" verdicts produced by a scheduling detail.

        Cost: a real stop now reaches these waits within `_CANCEL_POLL_SECONDS` instead of
        instantly; the stream producer still drops the stream between chunks, and the interrupt
        hooks still fire immediately.
        """
        while not self._cancel.is_set():
            await asyncio.sleep(_CANCEL_POLL_SECONDS)
        return True

    async def _interruptible(self, coro: Any, interrupted: Any) -> Any:
        """Await `coro`, but resolve early with `interrupted` if the user stops the
        turn. The pending task is cancelled so an answered-later Inbox card no-ops."""
        async def while_active():
            # A stop can arrive after the prompt event, before this coroutine
            # starts. Do not create a new durable prompt after its stop hook ran.
            if self._cancel.is_set():
                return interrupted
            self.check_runtime()
            result = await coro
            self.check_runtime()
            return result

        task = asyncio.ensure_future(while_active())
        cancel_wait = asyncio.ensure_future(self._cancelled())
        try:
            done, _ = await asyncio.wait(
                {task, cancel_wait}, return_when=asyncio.FIRST_COMPLETED
            )
            # Stop wins even when an approval finished in the same loop turn:
            # an interrupted approval must not mint an Always permission.
            if self._cancel.is_set():
                return interrupted
            if task in done:
                return task.result()
            return interrupted
        finally:
            task.cancel()
            cancel_wait.cancel()
            await asyncio.gather(task, cancel_wait, return_exceptions=True)
            # while_active may have returned without ever awaiting its input.
            if asyncio.iscoroutine(coro):
                coro.close()
            elif asyncio.isfuture(coro):
                coro.cancel()

    def queue_steering(
        self, text: str, source: Optional[dict[str, Any]] = None
    ) -> None:
        self._steering.append((text, source))

    def set_permission_tier(self, tier: "str") -> bool:
        """装上审批档位（`""` ＝ **不启用**，什么都不做）。返回是否装了那一格。

        只有配了档位才把 `tier_authority` 那一格接上 ⇒ **默认关**，既有判定与既有断言不变。
        """
        if not tier:
            self.permission_tier = ""
            return False
        from .tier_authority import configure_tier_authority

        self.permission_tier = str(tier)
        return configure_tier_authority(self, tier=str(tier))

    # -- main loop --------------------------------------------------------------
    def _artifact_turn(self) -> Optional[dict[str, Any]]:
        if not (self.reply_artifact_history or self.work_artifact_review):
            return None
        for message in reversed(self.messages):
            if message.get("role") == "user" and message.get("_artifact_steering") is not True:
                return message if message.get("_artifact_turn_id") else None
        return None

    def _work_artifact_review_enabled(self) -> bool:
        return (self.reply_artifact_history or self.work_artifact_review) and getattr(self, "agent_name", None) == "cowork"

    def _selected_work_artifact_turn(self) -> Optional[dict[str, Any]]:
        if not (self._work_artifact_review_enabled() and self.kdna_active):
            return None
        mode = self.kdna_active.get("selection_mode")
        if mode == "selected" or (mode == "auto" and bool(self._work_review_judgment)):
            return self._artifact_turn()
        return None

    def _mark_artifact_reply(self, message: dict[str, Any], *, write_step: int | None = None) -> str | None:
        if not self.reply_artifact_history:
            return None
        turn = self._artifact_turn()
        if turn is None or (write_step is None and turn.get("_artifact_write_uncertain")):
            return None
        reply_id = uuid4().hex
        message["_artifact_reply"] = {
            "id": reply_id, "turn_id": turn["_artifact_turn_id"],
            "step": self._session_step() if write_step is None else write_step,
        }
        return reply_id

    @staticmethod
    def _note_missing_write_receipt(delivery: dict | None, artifact_turn: dict | None) -> None:
        if delivery is not None:
            delivery["write_recording_failed"] = True
        if artifact_turn is not None:
            artifact_turn["_artifact_write_uncertain"] = True

    def _valid_project_delivery_source(self, source: Any) -> bool:
        if not isinstance(source, dict):
            return False
        keys = ("source_turn_id", "project_id", "member_id", "source_session_id",
                "source_kind", "task_id")
        if any(not isinstance(source.get(key), str) for key in keys):
            return False
        sid = str(self.audit_context.get("session_id") or "")
        if (not sid or source["source_session_id"] != sid
                or not re.fullmatch(r"[0-9a-f]{32}", source["source_turn_id"])
                or not re.fullmatch(r"p[0-9a-f]{12}", source["project_id"])
                or not source["member_id"] or "#" in source["member_id"]):
            return False
        prefix = f'{source["project_id"]}#{source["member_id"]}#'
        if source["source_kind"] == "member_conversation":
            return source["task_id"] == "" and sid == prefix + "conversation"
        if source["source_kind"] == "task_attempt":
            task = source["task_id"]
            return (bool(task) and "#" not in task and sid.startswith(prefix + task + "#")
                    and len(sid.split("#")) == 4 and bool(sid.split("#")[-1]))
        return False

    def _project_delivery_anchor(self, source_turn_id: str) -> Optional[dict[str, Any]]:
        matches = [m for m in self.messages if m.get("role") == "user"
                   and isinstance(m.get("_project_delivery"), dict)
                   and m["_project_delivery"].get("source_turn_id") == source_turn_id]
        if len(matches) != 1:
            return None
        user = matches[0]
        state = user["_project_delivery"]
        required = {"start_write_step", "terminal_status", "end_write_step", "raw_final_text",
                    "write_recording_failed", "state", "prepared_files", "task_report",
                    "artifact_ids", "failure_code", "audit_status"}
        if (not required.issubset(state) or not self._valid_project_delivery_source(state)
                or type(state.get("start_write_step")) is not int
                or state["start_write_step"] < 0
                or not isinstance(state.get("terminal_status"), str)
                or type(state.get("write_recording_failed")) is not bool
                or state.get("state") not in {
                    "started", "completed", "prepared", "registered", "registration_failed"}
                or not isinstance(state.get("prepared_files"), list)
                or not isinstance(state.get("artifact_ids"), list)
                or not isinstance(state.get("failure_code"), str)
                or state.get("audit_status") not in {"not_applicable", "complete", "incomplete"}
                or (state.get("task_report") is not None
                    and not isinstance(state["task_report"], dict))):
            return None
        end = state.get("end_write_step")
        raw = state.get("raw_final_text")
        if (end is not None and (type(end) is not int or end < state["start_write_step"])):
            return None
        if raw is not None and not isinstance(raw, str):
            return None
        if state["terminal_status"] == "completed" and (end is None or raw is None):
            return None
        if state["state"] in {"completed", "prepared", "registered", "registration_failed"} \
                and state["terminal_status"] != "completed":
            return None
        if state["terminal_status"] != "completed" and (end is not None or raw is not None):
            return None
        return user

    def restore_project_delivery_turn(self, source_turn_id: str) -> bool:
        """Bind a host-selected persisted request, never the last steering user."""
        self._project_delivery_user = None
        user = self._project_delivery_anchor(source_turn_id)
        if user is None:
            return False
        self._project_delivery_user = user
        self._tool_evidence_user = user
        return True

    def project_delivery_turn(self, source_turn_id: str) -> Optional[dict[str, Any]]:
        user = self._project_delivery_anchor(source_turn_id)
        return deepcopy(user["_project_delivery"]) if user is not None else None

    def update_project_delivery_registration(
        self, source_turn_id: str, *, state: str, prepared_files: list,
        task_report: Optional[dict], artifact_ids: list[str], failure_code: str,
        audit_status: str,
    ) -> None:
        """Host finalization progress only; identity and model evidence cannot change."""
        user = self._project_delivery_anchor(source_turn_id)
        if user is None or user["_project_delivery"]["terminal_status"] != "completed":
            raise ValueError("project_delivery_not_completed")
        if (state not in {"completed", "prepared", "registered", "registration_failed"}
                or not isinstance(prepared_files, list) or not isinstance(artifact_ids, list)
                or any(not isinstance(item, str) or not item for item in artifact_ids)
                or not isinstance(failure_code, str)
                or audit_status not in {"not_applicable", "complete", "incomplete"}
                or (task_report is not None and not isinstance(task_report, dict))
                or (task_report is not None
                    and user["_project_delivery"]["source_kind"] != "task_attempt")):
            raise ValueError("project_delivery_registration_invalid")
        update = dict(state=state, prepared_files=prepared_files, task_report=task_report,
                      artifact_ids=artifact_ids, failure_code=failure_code, audit_status=audit_status)
        # Reject non-durable host values before modifying the canonical message.
        json.dumps(update, allow_nan=False)
        user["_project_delivery"].update(deepcopy(update))

    def _active_project_delivery(self) -> Optional[dict[str, Any]]:
        user = self._project_delivery_user
        if user is None:
            return None
        state = user.get("_project_delivery")
        if (not isinstance(state, dict)
                or self._project_delivery_anchor(state.get("source_turn_id", "")) is not user):
            return None
        return state

    def _continue_project_delivery(self) -> bool:
        state = self._active_project_delivery()
        if state is not None:
            if state["terminal_status"] == "completed" or state["state"] in {"prepared", "registered"}:
                return False  # Registration recovery must not re-run the model.
            state.update(terminal_status="", end_write_step=None, raw_final_text=None, state="started")
        self._project_delivery_execution_failed = False
        return True

    def _observe_project_delivery_event(self, event: Event) -> None:
        state = self._active_project_delivery()
        if state is None:
            return
        if event.type in {EventType.ERROR, EventType.INTERRUPTED}:
            self._project_delivery_execution_failed = True
            state["terminal_status"] = str(event.data.get("reason") or event.data.get("error_type")
                                           or event.type.value)
        elif event.type is EventType.TURN_END and event.data.get("status") != "completed":
            state["terminal_status"] = str(event.data.get("status") or "incomplete")

    def _complete_project_delivery(self, raw_text: str) -> None:
        state = self._active_project_delivery()
        if state is None or self._project_delivery_execution_failed or self._cancel.is_set():
            return
        state.update(terminal_status="completed", end_write_step=self._session_step(),
                     raw_final_text=raw_text, state="completed")

    def _close_project_delivery_execution(self) -> None:
        state = self._active_project_delivery()
        if state is not None and not state["terminal_status"]:
            state["terminal_status"] = "interrupted" if self._cancel.is_set() else "incomplete"

    @staticmethod
    def _plain_user_text(user_input: "str | list") -> str:
        if isinstance(user_input, str):
            return user_input.strip()
        if isinstance(user_input, list):
            parts = [
                str(part.get("text") or "")
                for part in user_input
                if isinstance(part, dict) and part.get("type") == "text"
            ]
            return " ".join(parts).strip()
        return ""

    _EPHEMERAL_MEMORY_WRITE_TOOLS = frozenset({
        "remember", "forget", "memory",
        "memory_save", "memory_update", "memory_forget",
        "personal_memory_save", "personal_memory_forget",
        "bounded_memory_add", "bounded_memory_replace",
        "bounded_memory_delete", "bounded_memory_merge",
    })
    _EPHEMERAL_MEMORY_READ_TOOLS = frozenset({
        "memory_list", "memory_search", "personal_memory_list",
        "bounded_memory_read", "bounded_memory_list",
    })

    @staticmethod
    def _strip_memory_sections_for_ephemeral(instructions: str) -> str:
        """Remove any pre-injected personal/bounded/known memory blocks on ephemeral turns."""
        if not instructions:
            return instructions
        text = re.sub(
            r"\s*<user_memory\b[^>]*>.*?</user_memory>\s*",
            "\n\n",
            instructions,
            flags=re.DOTALL,
        )
        # Strip `## Personal memory` block rendered by format_memory_asset
        text = re.sub(
            r"\n*## Personal memory\n.*?(?:on interaction style\.|\Z)",
            "\n\n",
            text,
            flags=re.DOTALL,
        )
        # Strip `## Bounded memory (reference, not authority)` block rendered by bounded_memory_block
        text = re.sub(
            r"\n*## Bounded memory \(reference, not authority\)\n.*?(?:visible from the NEXT session\.|\Z)",
            "\n\n",
            text,
            flags=re.DOTALL,
        )
        # Strip `Known memories (from earlier sessions):` block
        text = re.sub(
            r"\n*Known memories \(from earlier sessions\):\n(?:- \[#\d+\][^\n]*\n?)*",
            "\n\n",
            text,
        )
        return re.sub(r"\n{3,}", "\n\n", text).strip()

    def _resolve_personal_context_dict(
        self,
        *,
        ephemeral: bool = False,
        query: str = "",
    ) -> dict[str, Any]:
        if self.personal_context_resolver is None:
            return {}
        try:
            try:
                return self.personal_context_resolver(
                    ephemeral=ephemeral,
                    query=query,
                ) or {}
            except TypeError:
                return self.personal_context_resolver(
                    ephemeral=ephemeral,
                ) or {}
        except Exception:
            logger.exception("personal_context_resolver failed")
            return {}

    def _apply_personal_context_resolved(
        self,
        resolved: dict[str, Any],
        *,
        ephemeral: bool = False,
    ) -> None:
        from .task_judgment import build_personal_context_trace

        self._turn_ephemeral = bool(ephemeral)

        base = self._directory_base_instructions or ""
        # Always replace any prior turn's `<user_memory>` block cleanly
        base = re.sub(
            r"\s*<user_memory\b[^>]*>.*?</user_memory>\s*",
            "\n\n",
            base,
            flags=re.DOTALL,
        ).strip()

        if self._turn_ephemeral:
            base = self._strip_memory_sections_for_ephemeral(base)
        else:
            mem_block = str(resolved.get("memory_block") or "").strip()
            if mem_block:
                base = f"{base}\n\n{mem_block}" if base else mem_block
                self.has_preloaded_private_context = True

        if base != (self._directory_base_instructions or ""):
            self._directory_base_instructions = base
            self._current_instructions = base
            self._refresh_tool_directory(force=True)

        self._turn_personal_context_trace = build_personal_context_trace(
            memory_ids=resolved.get("memory_ids") if not self._turn_ephemeral else [],
            memory_count=resolved.get("memory_count") if not self._turn_ephemeral else 0,
            ephemeral=self._turn_ephemeral,
        )

    def _prepare_personal_context(
        self,
        *,
        ephemeral: bool = False,
        query: str = "",
    ) -> None:
        resolved = self._resolve_personal_context_dict(
            ephemeral=bool(ephemeral),
            query=query,
        )
        self._apply_personal_context_resolved(
            resolved,
            ephemeral=bool(ephemeral),
        )

    async def _prepare_personal_context_async(
        self,
        *,
        ephemeral: bool = False,
        query: str = "",
    ) -> None:
        if self.personal_context_resolver is None:
            resolved: dict[str, Any] = {}
        else:
            resolved = await self._interruptible(
                asyncio.to_thread(
                    self._resolve_personal_context_dict,
                    ephemeral=bool(ephemeral),
                    query=query,
                ),
                {},
            ) or {}
        self._apply_personal_context_resolved(
            resolved,
            ephemeral=bool(ephemeral),
        )

    def record_auto_judgment_load(
        self, loaded_binding: dict[str, Any], loaded_context: dict[str, Any]
    ) -> None:
        """Record a dynamically loaded confirmed library asset during an Auto-mode turn
        and activate post-write deliverable verification against it."""
        from .task_judgment import MODE_AUTO, build_read_trace, conversation_binding

        existing = self._work_judgment_active_binding or conversation_binding(self.messages)
        if isinstance(existing, dict) and existing.get("mode") == MODE_AUTO:
            loaded_list = existing.setdefault("loaded_assets", [])
            new_aid = loaded_binding["asset"]["asset_id"]
            new_ver = loaded_binding["asset"]["version"]
            new_jids = tuple(loaded_binding["selection"]["judgment_ids"])
            replaced = False
            already = False
            for idx, item in enumerate(loaded_list):
                if item["asset"]["asset_id"] == new_aid and item["asset"]["version"] == new_ver:
                    if tuple(item["selection"]["judgment_ids"]) == new_jids:
                        already = True
                    else:
                        loaded_list[idx] = loaded_binding
                        replaced = True
                        self._work_judgment_dirty = True
                    break
            if not already and not replaced:
                loaded_list.append(loaded_binding)
                self._work_judgment_dirty = True
            self._work_judgment_active_binding = existing
            self.kdna_active = {
                "selection_mode": MODE_AUTO,
                "asset_id": loaded_list[0]["asset"]["asset_id"],
                "title": loaded_list[0]["asset"].get("title") or "",
                "version": loaded_list[0]["asset"]["version"],
                "asset_sha256": loaded_list[0]["asset"].get("asset_sha256") or "",
                "loaded_assets": [
                    {
                        "asset_id": item["asset"]["asset_id"],
                        "title": item["asset"].get("title") or "",
                        "version": item["asset"]["version"],
                        "asset_sha256": item["asset"].get("asset_sha256") or "",
                        "judgment_ids": list(item["selection"]["judgment_ids"]),
                        "truncated_total": int((item.get("read") or {}).get("truncated_total") or 0),
                    }
                    for item in loaded_list
                ],
                "judgment_ids": [
                    jid for item in loaded_list for jid in item["selection"]["judgment_ids"]
                ],
            }
            self._turn_read_trace = build_read_trace(existing, meta=self.kdna_active)
        block = str(loaded_context.get("block") or "").strip()
        if block and self._work_artifact_review_enabled():
            if not loaded_context.get("meta", {}).get("protected"):
                if self._work_review_judgment:
                    if block not in self._work_review_judgment:
                        self._work_review_judgment = f"{self._work_review_judgment}\n\n{block}"
                else:
                    self._work_review_judgment = block
                incoming_bounds = tuple(loaded_context.get("review_boundaries") or ())
                if incoming_bounds:
                    self._work_review_boundaries = tuple([*self._work_review_boundaries, *incoming_bounds])
            if _WORK_ARTIFACT_REVIEW not in (self._work_judgment_system_block or ""):
                self._work_judgment_system_block = (
                    f"{self._work_judgment_system_block}\n\n{_WORK_ARTIFACT_REVIEW}"
                    if self._work_judgment_system_block
                    else _WORK_ARTIFACT_REVIEW
                )
        if block:
            self.has_preloaded_private_context = True

    def _judgment_request_text(self, user_input: "str | list", display: Any = None) -> str:
        if isinstance(display, dict) and display.get("kind") == "user_attachments":
            return self._plain_user_text(display.get("text"))
        if isinstance(display, str) and display.startswith("/"):
            return display
        if isinstance(user_input, list):
            user_input = [part for part in user_input if isinstance(part, dict)
                          and not str(part.get("text") or "").startswith("[Attached text file:")]
        return self._plain_user_text(user_input)

    def _last_judgment_user(self) -> dict[str, Any]:
        return next((message for message in reversed(self.messages)
                     if message.get("role") == "user" and message.get("_artifact_steering") is not True), {})

    async def _prepare_work_judgment(
        self,
        selection=None,
        *,
        protected_authorization: Any = None,
        user_text: str = "",
        resume_existing: bool = False,
    ):
        import inspect
        from .task_judgment import (
            MODE_AUTO,
            MODE_SELECTED,
            KdnaTaskBindingError,
            build_read_trace,
            conversation_binding,
        )

        self._work_judgment_system_block = ""
        self._work_review_judgment = ""
        self._work_review_boundaries = ()
        self._work_judgment_mode = None
        self._work_judgment_dirty = False
        self._work_judgment_active_binding = None
        self._work_auto_scope = None
        self._turn_workspace_capsule_block = ""
        existing = conversation_binding(self.messages)
        if selection is None and existing is None:
            # Per-turn 0.6.0 3-way selective read (none / overview / query-matched
            # exact_selection) for native workspace-active assets when no explicit
            # desktop work-judgment binding is active.
            if self._workspace_capsule_resolver is not None and user_text is not None:
                t_prep0 = time.perf_counter()
                resolved_capsule = await self._interruptible(
                    asyncio.to_thread(self._workspace_capsule_resolver, user_text),
                    None,
                )
                prep_elapsed_ms = round((time.perf_counter() - t_prep0) * 1000.0, 2)
                self._turn_timing_ms["kdna_read_ms"] = round(
                    self._turn_timing_ms.get("kdna_read_ms", 0.0) + prep_elapsed_ms, 2
                )
                if resolved_capsule is not None:
                    turn_capsule_block, turn_meta, has_block = resolved_capsule
                    # Bug 3B: keep static slot-0 system instructions byte-identical across
                    # turns (only restore if a prior ephemeral override modified them)
                    # and deliver per-turn query-matched capsule text in the outbound tail.
                    if self._initial_directory_base_instructions is not None and (
                        self._directory_base_instructions != self._initial_directory_base_instructions
                    ):
                        self._directory_base_instructions = self._initial_directory_base_instructions
                        self._current_instructions = self._directory_base_instructions
                        self._refresh_tool_directory(force=True)
                    self._turn_workspace_capsule_block = (
                        turn_capsule_block
                        if (has_block and isinstance(turn_capsule_block, str))
                        else ""
                    )
                    self.kdna_active = turn_meta if has_block else None
                    self._last_workspace_capsule_meta = turn_meta
                    if has_block:
                        self.has_preloaded_private_context = True
                    self._turn_read_trace = build_read_trace(None, meta=self.kdna_active)
                    return None
            # Reset base instructions cleanly on turns without explicit work judgment binding
            # so ephemeral overrides from a previous turn never bleed into this turn,
            # while preserving any workspace-active capsule attached at engine creation.
            if self._initial_directory_base_instructions is not None and (
                self._directory_base_instructions != self._initial_directory_base_instructions
            ):
                self._directory_base_instructions = self._initial_directory_base_instructions
                self._current_instructions = self._directory_base_instructions
                self._refresh_tool_directory(force=True)
            self._turn_read_trace = build_read_trace(None, meta=self.kdna_active)
            return None
        if self.work_judgment_resolver is None:
            raise KdnaTaskBindingError("KDNA_WORK_SELECTION_UNAVAILABLE", "this conversation does not support a desktop judgment selection")
        # Mid-session switching (Turn 2+): when a new `selection` is supplied, resolve it as a fresh
        # turn delta instead of locking on Turn 1; earlier user messages keep their immutable bindings.
        effective_existing = None if selection is not None else existing
        if isinstance(effective_existing, dict) and effective_existing.get("mode") == MODE_AUTO:
            effective_existing = deepcopy(effective_existing)
        resolver = self.work_judgment_resolver
        existing_protected = (
            isinstance(effective_existing, dict)
            and (
                effective_existing.get("protected_authorization") is not None
                or any(
                    isinstance(sub, dict) and sub.get("protected_authorization") is not None
                    for sub in (effective_existing.get("items") or [])
                )
            )
        )
        accepts_target_model = False
        accepts_user_text = False
        accepts_resume = False
        try:
            sig = inspect.signature(resolver)
            has_varkw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            accepts_target_model = "target_model" in sig.parameters or has_varkw
            accepts_user_text = "user_text" in sig.parameters or has_varkw
            accepts_resume = "resume_existing" in sig.parameters or has_varkw
        except (TypeError, ValueError):
            accepts_target_model = False
            accepts_user_text = False
        kwargs: dict[str, Any] = {}
        if protected_authorization is not None:
            kwargs["protected_authorization"] = protected_authorization
        if protected_authorization is not None or existing_protected or accepts_target_model:
            kwargs["target_model"] = self.model
        if accepts_user_text and user_text:
            kwargs["user_text"] = user_text
        if accepts_resume and resume_existing:
            kwargs["resume_existing"] = True
        t_prep0 = time.perf_counter()
        if kwargs:
            prepared = await self._interruptible(
                asyncio.to_thread(resolver, selection, effective_existing, **kwargs),
                None,
            )
        else:
            prepared = await self._interruptible(
                asyncio.to_thread(resolver, selection, effective_existing), None,
            )
        prep_elapsed_ms = round((time.perf_counter() - t_prep0) * 1000.0, 2)
        if prepared is None or self._cancel.is_set():
            raise KdnaTaskBindingError("KDNA_WORK_SELECTION_INTERRUPTED", "judgment preparation was interrupted")
        binding, context = prepared
        ctx_timing = context.get("timing_ms") if isinstance(context.get("timing_ms"), dict) else None
        if ctx_timing:
            self._turn_timing_ms["kdna_routing_ms"] = round(
                self._turn_timing_ms.get("kdna_routing_ms", 0.0) + float(ctx_timing.get("kdna_routing_ms") or 0.0), 2
            )
            self._turn_timing_ms["kdna_read_ms"] = round(
                self._turn_timing_ms.get("kdna_read_ms", 0.0) + float(ctx_timing.get("kdna_read_ms") or 0.0), 2
            )
        else:
            self._turn_timing_ms["kdna_read_ms"] = round(
                self._turn_timing_ms.get("kdna_read_ms", 0.0) + prep_elapsed_ms, 2
            )
        mode = binding.get("mode")
        self._work_judgment_mode = mode
        self._work_judgment_active_binding = binding
        if mode == MODE_AUTO and "auto_scope" in context:
            self._work_auto_scope = {
                "available": set(context["auto_scope"]),
                "excluded": frozenset(context.get("auto_excluded", ())),
                "disabled": bool(context.get("auto_tools_disabled")),
            }
        if context.get("preloaded_dirty"):
            self._work_judgment_dirty = True
        block = str(context.get("block") or "").strip()
        # Keep System Block #1 (`_directory_base_instructions` / `_current_instructions`)
        # static across mid-session `.kdna` asset switches so prompt-caching prefixes on
        # Block #1 remain intact. Store the `.kdna` catalog/guidance block and artifact-review
        # guidance in System Block #2 (`_work_judgment_system_block`).
        if self._directory_base_instructions != self.work_base_instructions:
            self._directory_base_instructions = self.work_base_instructions
            self._current_instructions = self._directory_base_instructions
            self._refresh_tool_directory(force=True)
        judgment_block = block
        if block and self._work_artifact_review_enabled() and mode == MODE_SELECTED:
            self._work_review_boundaries = context.get("review_boundaries", ())
            if not context["meta"].get("protected"):
                self._work_review_judgment = block
            judgment_block = f"{judgment_block}\n\n{_WORK_ARTIFACT_REVIEW}"
        elif mode == MODE_AUTO:
            loaded_block = str(context.get("loaded_block") or "").strip()
            if loaded_block and self._work_artifact_review_enabled():
                self._work_review_judgment = loaded_block
                self._work_review_boundaries = context.get("review_boundaries", ())
                judgment_block = (
                    f"{judgment_block}\n\n{_WORK_ARTIFACT_REVIEW}"
                    if judgment_block
                    else _WORK_ARTIFACT_REVIEW
                )
        self._work_judgment_system_block = judgment_block
        if mode == MODE_SELECTED:
            self.kdna_active = context["meta"] if block else None
        elif mode == MODE_AUTO:
            self.kdna_active = context["meta"] if context["meta"].get("loaded_assets") else None
        else:
            self.kdna_active = None
        if block and context.get("contains_private_context", True):
            self.has_preloaded_private_context = True
        self._turn_read_trace = build_read_trace(binding, meta=context.get("meta"))
        return binding if selection is not None or mode == MODE_AUTO or binding != effective_existing else None

    async def _continue_work_judgment(self) -> None:
        request = self._last_judgment_user()
        binding = await self._prepare_work_judgment(
            user_text=self._judgment_request_text(request.get("content"), request.get("_display")),
            resume_existing=True,
        )
        if request and binding is not None:
            request["_work_judgment"] = binding

    def _requires_pre_persist_work_judgment(self, selection: Any) -> bool:
        """True when judgment preparation must fail closed before persisting the user message.

        Explicit Custom selections (dict/list) and existing Custom (``MODE_SELECTED``)
        conversation bindings must verify/read their pinned assets before admitting the
        turn so disabled/missing/tampered assets reject cleanly without persisting a user
        message. Plain chat, Pure-LLM (``"none"``), and Auto mode (``"auto"``) never fail
        closed on preparation and defer work judgment until after immediate durable ACK.
        """
        from .task_judgment import MODE_SELECTED, conversation_binding

        if selection is not None:
            return not isinstance(selection, str)
        existing = conversation_binding(self.messages)
        return isinstance(existing, dict) and existing.get("mode") == MODE_SELECTED

    async def run(
        self,
        user_input: "str | list",
        *,
        source: Optional[dict[str, Any]] = None,
        display: Optional[str | dict[str, Any]] = None,
        client_message_id: Optional[str] = None,
        client_message_digest: Optional[str] = None,
        project_delivery: Optional[dict[str, Any]] = None,
        judgment_selection: Any = None,
        protected_authorization: Any = None,
        ephemeral: bool = False,
        max_steps: Optional[int] = None,
        max_cost_usd: Optional[float] = None,
        on_user_message_ready: Optional[Callable[[], Awaitable[None]]] = None,
        before_loop: Optional[Callable[[], Awaitable[bool]]] = None,
    ) -> AsyncIterator[Event]:
        # `user_input` is a string, or OpenAI content-parts (text + image_url) for attachments.
        # `source` (a MessageSource dict) is a display-only sidecar for connector messages: it
        # rides on the persisted user message + the TURN_START event, but is stripped before the
        # message reaches a provider (see `_outbound_messages`). `content` stays the framed text.
        # `display` is the same split for force-run skills (SKILLS-SPEC §4.1 #3): the user's
        # literal "/skill …" line (or structured attachment references) for the transcript,
        # while `content` carries the model-facing
        # framing. `ts` (unix seconds, stamped on every appended message) is the same kind of
        # sidecar.
        # **数据入口收敛（2026-09-30）**：`source` 是**调用方递进来的**（连接器 / 嵌入式宿主），
        # 畸形值（非 dict、bytes 字段、自定义对象）经 `_persistable_source` 先收敛成可编码的
        # dict|None 再落线程 —— 否则 `ConversationStore.save()` 的 `json.dumps` 会因展示字段抛错，
        # 在"落盘失败不执行副作用"的检查下把这**一整轮**的工具调用全挡死（W55 负向用例喂
        # `b"bytes-source"` 即此路）。判定四字段仍在 `_turn_start_event` 里现算，fail closed 不变。
        from .account_wall import production_allowed
        from .sessions import session_temporary_mode
        if not production_allowed():
            raise PermissionError("authentication_required")
        existing_temporary = session_temporary_mode(self.messages)
        if existing_temporary is not None:
            ephemeral = existing_temporary
        self._cancel.clear()
        self._turn_started_mono = time.perf_counter()
        self._turn_ttft_ms = None
        self._turn_timing_ms = {
            "kdna_routing_ms": 0.0,
            "kdna_read_ms": 0.0,
            "llm_ms": 0.0,
            "tool_ms": 0.0,
            "review_ms": 0.0,
        }
        plain_user_text = self._plain_user_text(user_input)
        judgment_user_text = self._judgment_request_text(user_input, display)
        work_judgment: Optional[dict[str, Any]] = None
        work_judgment_prepared = False
        if self._requires_pre_persist_work_judgment(judgment_selection):
            work_judgment = await self._prepare_work_judgment(
                judgment_selection,
                protected_authorization=protected_authorization,
                user_text=judgment_user_text,
            )
            work_judgment_prepared = True
        source = _persistable_source(source)
        message: dict[str, Any] = {
            "role": "user",
            "content": user_input,
            "ts": time.time(),
        }
        if source is not None:
            message["source"] = source
        if display is not None:
            message["_display"] = display
        if client_message_id is not None:
            message["_client_message_id"] = client_message_id
            message["_client_message_digest"] = client_message_digest
        if work_judgment is not None:
            message["_work_judgment"] = work_judgment
        if ephemeral:
            message["_ephemeral"] = True
        if (self.reply_artifact_history or self.work_artifact_review) and project_delivery is None:
            message["_artifact_turn_id"] = uuid4().hex
        if project_delivery is not None:
            source_keys = {"source_turn_id", "project_id", "member_id", "source_session_id",
                           "source_kind", "task_id"}
            if (not self._valid_project_delivery_source(project_delivery)
                    or set(project_delivery) != source_keys
                    or any(isinstance(m.get("_project_delivery"), dict)
                           and m["_project_delivery"].get("source_turn_id") == project_delivery["source_turn_id"]
                           for m in self.messages)):
                raise ValueError("project_delivery_source_invalid")
            message["_project_delivery"] = {
                **deepcopy(project_delivery), "start_write_step": self._session_step(),
                "terminal_status": "", "end_write_step": None, "raw_final_text": None,
                "write_recording_failed": False, "state": "started", "prepared_files": [],
                "task_report": None, "artifact_ids": [], "failure_code": "",
                "audit_status": "not_applicable",
            }
        pre_turn_message_count = len(self.messages)
        self.messages.append(message)
        self._tool_evidence_user = message
        self._project_delivery_user = message if project_delivery is not None else None
        self._project_delivery_execution_failed = False
        # Persist and ACK the user message immediately BEFORE slow pre-turn work
        # (cold MCP server startup, Auto KDNA preloading, memory retrieval,
        # workspace stat scan, or LLM first token).
        if on_user_message_ready is not None:
            try:
                await on_user_message_ready()
            except BaseException:
                if self.messages and self.messages[-1] is message:
                    self.messages.pop()
                self._tool_evidence_user = None
                self._project_delivery_user = None
                raise
        if before_loop is not None:
            prepared = await before_loop()
            if not prepared:
                if client_message_id is None and self.messages and self.messages[-1] is message:
                    self.messages.pop()
                    self._tool_evidence_user = None
                    self._project_delivery_user = None
                return
        if not work_judgment_prepared:
            work_judgment = await self._prepare_work_judgment(
                judgment_selection,
                protected_authorization=protected_authorization,
                user_text=judgment_user_text,
            )
            if work_judgment is not None:
                message["_work_judgment"] = work_judgment
        await self._prepare_personal_context_async(
            ephemeral=bool(ephemeral),
            query=plain_user_text,
        )
        # 阶段 11 recoverability: a new turn is a new snapshot run, so the same file is
        # snapshotted at most once per turn ("每轮首次修改前快照") instead of on every edit.
        if getattr(self, "recovery", None) is None:
            self._begin_recovery_turn(pre_turn_message_count=pre_turn_message_count)
        else:
            await asyncio.to_thread(
                self._begin_recovery_turn, pre_turn_message_count=pre_turn_message_count
            )
        extra: dict[str, Any] = {}
        if source is not None:
            extra["source"] = source
        if display is not None:
            extra["display"] = display
        if client_message_id is not None:
            extra["client_message_id"] = client_message_id
        if work_judgment is not None:
            from .task_judgment import binding_detail

            extra["work_judgment"] = binding_detail(work_judgment)
        prior_step_limit = self._budget.step_limit
        prior_cost_limit = self._budget.cost_limit_usd
        override_steps = max_steps is not None
        override_cost = max_cost_usd is not None
        if override_steps:
            self._budget.step_limit = max(0, int(max_steps))
        if override_cost:
            self._budget.cost_limit_usd = max(0.0, float(max_cost_usd))
        try:
            yield self._turn_start_event(user_input, **extra)
            # **W30（2026-09-28 第 78 回合）· "回合开始"这一格接上事件层**：位置就在
            # `TURN_START` 事件发出的同一刻。⚠️**原说法"只补位置、不搬行为"按事实更正**（第 117 件）：
            # 它**确实新增了一条会抛的路径**（`dict(source)` 遇非 dict 的 `source` ⇒ `ValueError`，把本该
            # fail-closed 的回合直接崩）——**已于第 116 件修掉**（见下）；"`_loop()` 一个字节没动"那一半仍成立。
            # **第 116 回合**：`source` 的类型是 `Optional[dict]`，但连接器/调用方**可能递进来一个畸形值**
            # （W55 的 fail-closed 用例喂 `"telegram:555"` 这种字符串）。原来无条件 `dict(source)`
            # 会在那一刻抛 `ValueError` ⇒ **本该 fail-closed 的回合直接崩**。这里只当它是 dict 才拷，
            # 其余一律给空 dict——**正常 dict 路径行为一字未变**，畸形来源则照旧走下游的 fail-closed。
            await self._emit_hook(
                "turn_start", {"source": dict(source) if isinstance(source, dict) else {}}
            )
            self._preload_office_document_if_needed(plain_user_text, judgment_user_text)
            turn_status = ""
            async with aclosing(self._loop()) as events:
                async for event in events:
                    self._observe_project_delivery_event(event)
                    if event.type is EventType.TURN_END:
                        # 收口那一条 `TURN_END` 里带着这一轮怎么结束的（`completed`／`interrupted`／
                        # 停手那三族的 code）——记下来给 `turn_end` 事件当读数，**不改事件本身**。
                        turn_status = str((event.data or {}).get("status") or "")
                    yield event
            # **"回合结束"**：`_loop()` 正常跑完（含它内部那些"到顶就 return"的收口）之后。
            # ⚠️ 边界：消费者中途丢弃这个异步生成器、或 `_loop()` 抛异常时**不发**（与既有
            # `TURN_END` 只在正常收口出现的口径一致）。
            await self._emit_hook("turn_end", {"status": turn_status})
        finally:
            self._finish_recovery_turn()
            if override_steps:
                self._budget.step_limit = prior_step_limit
            if override_cost:
                self._budget.cost_limit_usd = prior_cost_limit
            self._close_project_delivery_execution()
            from .bounded_work import close_bounded_work

            close_bounded_work(self)
            self.permissions.end_task_scope()

    def _snapshot_workspace_root(self) -> Optional[Path]:
        """Resolve the session's primary workspace root for bounded snapshot tracking."""
        base = getattr(self.permissions, "workspace_root", None)
        if not base:
            roots = getattr(self, "roots", None) or ()
            if roots:
                base = getattr(roots[0], "path", None)
        if not base:
            return None
        try:
            root = Path(base).expanduser().resolve()
            return root if root.is_dir() else None
        except OSError:
            return None

    def _begin_recovery_turn(self, *, pre_turn_message_count: Optional[int] = None) -> None:
        self._turn_pre_workspace_state = None
        self._turn_recovery_active = False
        recovery = getattr(self, "recovery", None)
        if recovery is None:
            return
        turn_index = sum(
            1 for m in self.messages if isinstance(m, dict) and m.get("role") == "user"
        )
        msg_count = (
            max(0, int(pre_turn_message_count))
            if pre_turn_message_count is not None
            else len(self.messages)
        )
        try:
            recovery.begin_turn(
                turn_index=turn_index or None,
                pre_turn_message_count=msg_count,
            )
        except TypeError:
            try:
                recovery.begin_turn(turn_index=turn_index or None)
            except TypeError:
                try:
                    recovery.begin_turn()
                except Exception:  # noqa: BLE001 — recovery bookkeeping never breaks a turn
                    pass
            except Exception:  # noqa: BLE001 — recovery bookkeeping never breaks a turn
                pass
        except Exception:  # noqa: BLE001 — recovery bookkeeping never breaks a turn
            pass
        if not getattr(recovery, "enabled", True):
            return
        self._turn_recovery_active = True
        ws = self._snapshot_workspace_root()
        if ws is not None:
            try:
                from .workspace_snapshot import capture_pre_turn

                self._turn_pre_workspace_state = capture_pre_turn(
                    ws, pre_turn_message_count=msg_count
                )
            except Exception:  # noqa: BLE001 — workspace snapshot must never fail a turn
                self._turn_pre_workspace_state = None
        try:
            self.harness_hooks.checkpoints.before_turn(
                engine=self, pre_turn_message_count=msg_count
            )
        except Exception:  # noqa: BLE001 — checkpoint hook must never fail a turn
            logger.warning("harness checkpoint before_turn hook failed", exc_info=True)

    def _finish_recovery_turn(self) -> None:
        """Diff post-turn workspace changes and record checkpoint summary (idempotent, fail-safe)."""
        pre_state = getattr(self, "_turn_pre_workspace_state", None)
        active = bool(getattr(self, "_turn_recovery_active", False))
        self._turn_pre_workspace_state = None
        self._turn_recovery_active = False
        if not active and pre_state is None:
            return
        recovery = getattr(self, "recovery", None)
        if recovery is None or not getattr(recovery, "enabled", True):
            return
        try:
            if pre_state is not None:
                from .workspace_snapshot import diff_post_turn

                ws = self._snapshot_workspace_root() or getattr(pre_state, "workspace", None)
                post_diff = diff_post_turn(pre_state, ws, recovery=recovery)
                if hasattr(recovery, "record_turn_changes"):
                    recovery.record_turn_changes(diff=post_diff)
            elif hasattr(recovery, "record_turn_changes"):
                recovery.record_turn_changes()
        except Exception:  # noqa: BLE001 — post-turn snapshot diff must never fail a turn
            logger.warning("post-turn workspace snapshot diff failed", exc_info=True)
        try:
            self.harness_hooks.checkpoints.after_turn(engine=self)
        except Exception:  # noqa: BLE001 — checkpoint hook must never fail a turn
            logger.warning("harness checkpoint after_turn hook failed", exc_info=True)

    def switch_model(self, model: str) -> Optional[str]:
        """Rebind the session's model mid-conversation (roadmap item 3). History is
        canonical OpenAI shape and every provider converts per call, so the switch is just
        the field write — plus a persisted notice marking WHERE it happened, with a
        degradation warning when history carries images the new model can't see (those are
        sent as placeholders — see `_outbound_messages`). Returns the notice text, or None
        when nothing changed (same model, or first bind on a fresh session)."""
        if not model or model == self.model:
            return None
        had_history = any(m.get("role") != "system" for m in self.messages)
        self.model = model
        self._refresh_budget_price()
        if not had_history:
            return None
        from .providers.matrix import model_labels

        text = f"Model switched to {model_labels().get(model, model)}"
        try:
            caps = self.provider.capabilities(model)
        except Exception:
            caps = None
        if (
            caps is not None
            and not getattr(caps, "vision", False)
            and self._history_has_images()
        ):
            text += " — earlier images can't be read by this model"
        self._append_notice("model_switch", text, model=model)
        return text

    def _history_has_images(self) -> bool:
        return any(
            isinstance(p, dict) and p.get("type") == "image_url"
            for msg in self.messages
            if isinstance(msg.get("content"), list)
            for p in msg["content"]
        )

    def _tail_is_retriable_error(self) -> bool:
        """True when the history tail is an error/limit-stop notice, looking through any
        model_switch notices and structured exit records appended after it."""
        for message in reversed(self.messages):
            role = message.get("role")
            if role == "exit":
                continue
            if role != "notice":
                return False
            if message.get("kind") == "model_switch":
                continue
            # 第 62 回合 + B3：停手与限额熔断都是"停下来问"（不是永久终止）⇒ 它们也算可续的尾巴，
            # "继续"（`retry()`／既有显式重试）就再给一轮预算。**没有新入口、没有第二套语义。**
            return message.get("kind") in RETRIABLE_STOP_KINDS
        return False

    def _append_notice(self, kind: str, text: Optional[str] = None, **extra: Any) -> None:
        """Persist a turn-ending marker (error/interrupted) as a display-only `notice`
        message: it survives reload like the transcript does, but `_outbound_messages`
        drops the role so no provider ever sees it. `extra` carries structured fields
        (e.g. the model id on a model_switch) so clients can re-localize the copy."""
        notice: dict[str, Any] = {"role": "notice", "kind": kind, "ts": time.time()}
        if text:
            notice["text"] = text
        notice.update(extra)
        self.messages.append(notice)

    def append_result(self, data: dict[str, Any]) -> None:
        """Append a W-7 T2 delivery result card as a display-only `result` message.
        Like a notice, it survives reload and is dropped from the provider feed
        (``_outbound_messages``) — the card is presentation, not model context."""
        self.messages.append({"role": "result", "ts": time.time(), **data})

    def _turn_start_event(self, input_: "str | list", **extra: Any) -> Event:
        """A TURN_START carrying the per-turn judgment attribution (kdna) when this
        engine had a capsule injected at build time. Extra fields ride along."""
        self.permissions.begin_task_scope()
        data: dict[str, Any] = {"input": input_, **extra}
        if self.kdna_active is not None:
            data["kdna"] = self.kdna_active
        if self._turn_read_trace is not None:
            data["read_trace"] = deepcopy(self._turn_read_trace)
        if self._turn_personal_context_trace is not None:
            data["personal_context_trace"] = deepcopy(self._turn_personal_context_trace)
        # **W28 前置小件（2026-09-27 第 50 回合）**：**"本轮含外部内容"标记**在**每一轮开头清空**
        # ——生命周期就是"这一轮"：`TURN_START` 起、`TURN_END` 止（读过的来源记在
        # `self.turn_external_content`，只读、**不阻断任何东西**）。
        self.turn_external_content = []
        self._turn_public_web_reconfirm_approved = False
        # Per-turn local/private read marker clears per turn; ``session_private_data_reads``
        # intentionally persists across turns while prior messages stay in session context.
        self.turn_private_data_reads = []
        # 每一轮开头把**失败早停**的两件状态也清干净（生命周期＝这一轮）。
        self.failure_streak = {}
        self.stop_reason = None
        self.tool_run = ("", 0)
        # **930（J2 归因 §7-2）**：跨工具重复签名的计数**生命周期同样是"这一轮"**。
        self.repeat_calls = {}
        self._turn_search_queries.clear()
        self.last_attempt = ("", "", "")
        self._rounds_without_progress = 0
        self._round_progressed = False
        # **930（J2 归因 §7-1）**：出站上下文自证的"同一轮只报一次"闸门，同样每轮清零
        # （**跨轮的"相同形状去重"不在这里清**：那是 `_context_feed_shapes`）。
        self._context_feed_reported = False
        # **W39②（第 124 件）**：后台回喂的**每轮**配额同样在这一刻重置（生命周期＝这一轮）。
        self._bg_feed_pushes = 0
        # **第 55 回合**：**本回合入站 origin** 同样在每一轮开头重置 —— 只有这一轮真的带着
        # `source`（渠道入站消息的结构化来源）时才非空；重试／恢复／自唤醒这些没有来源的入口
        # **一律置空**（＝判不准 ⇒ 外发照旧逐条，fail closed）。只留判定要用的四个字段。
        self.turn_origin = _normalize_origin(extra.get("source"))
        return Event(EventType.TURN_START, data)

    def _last_user_turn_ephemeral(self) -> bool:
        for msg in reversed(self.messages):
            if msg.get("role") == "user":
                return bool(msg.get("_ephemeral"))
        return False

    async def retry(self) -> AsyncIterator[Event]:
        """Re-run the model loop after a provider error — no new user message; the failed
        turn's input is already the tail of history. Guarded on the tail being an error
        notice so a stray retry frame can't re-answer a completed turn. Trailing
        model_switch notices don't break the guard — switching models and THEN retrying
        is the intended recovery path (owner-hit 2026-07-23)."""
        if not self._tail_is_retriable_error():
            return
        if not self._continue_project_delivery():
            return
        self._cancel.clear()
        await self._continue_work_judgment()
        self._prepare_personal_context(ephemeral=self._last_user_turn_ephemeral())
        # 阶段 13 (audit fix P0-3①): a retry re-drives the tool loop, so it is a new
        # snapshot turn exactly like `run()`. Without this the retried turn's first write
        # overwrote a file that had no pre-change snapshot at all.
        self._begin_recovery_turn(pre_turn_message_count=len(self.messages))
        try:
            yield self._turn_start_event("")
            previous = self.usage_purpose
            self.usage_purpose = _usage.PURPOSE_RETRY
            try:
                async with aclosing(self._loop()) as events:
                    async for event in events:
                        self._observe_project_delivery_event(event)
                        yield event
            finally:
                self.usage_purpose = previous
        finally:
            self._finish_recovery_turn()
            self._close_project_delivery_execution()
            from .bounded_work import close_bounded_work

            close_bounded_work(self)
            self.permissions.end_task_scope()

    async def resume(
        self, *, reconfirmation: tuple[str, list[dict[str, Any]]] | None = None,
    ) -> AsyncIterator[Event]:
        """Continue a turn that was suspended at a prompt and persisted — durable resume after a
        restart (or engine eviction). Re-process the trailing assistant message's UNANSWERED
        tool-calls (the prompt callbacks find the already-resolved Inbox item and return without
        re-prompting; answered calls are skipped, so nothing double-executes), then run the model
        loop to finish the turn.

        Upstream #443: tool-calls marked ``executing`` (side-effect started, outcome
        unconfirmed) are NEVER re-run — they are surfaced as "verify, not replay" so a crash
        after the side effect cannot send the email twice."""
        # Side-effects that were mid-execution at a crash: surface, do not replay.
        executing = self._executing_tool_calls()
        if executing:
            names = ", ".join(tc.name for tc in executing)
            self._append_notice(
                "executing_unconfirmed",
                f"side-effect tool(s) were mid-execution and were not re-run: {names} — verify their outcome manually",
            )
            self._audit_uncertain(executing)
        pending = self._unanswered_trailing_tool_calls()
        if not pending:
            return
        if not self._continue_project_delivery():
            return
        self._cancel.clear()
        await self._continue_work_judgment()
        self._prepare_personal_context(ephemeral=self._last_user_turn_ephemeral())
        # 阶段 13 (audit fix P0-3①): a resume executes the pending tool-calls (including
        # recoverable deletes and writes), so it opens its own snapshot run too.
        self._begin_recovery_turn(pre_turn_message_count=len(self.messages))
        if reconfirmation:
            self._resumed_reconfirmation_id, self.turn_external_content = reconfirmation
        try:
            yield self._turn_start_event("(resumed)")
            async for event in self._handle_tool_calls(pending):
                self._observe_project_delivery_event(event)
                yield event
            yield Event(EventType.ITERATION_END, {"iteration": 0})
            if not self._cancel.is_set():
                previous = self.usage_purpose
                self.usage_purpose = _usage.PURPOSE_RESUME
                try:
                    async with aclosing(self._loop()) as events:
                        async for event in events:
                            self._observe_project_delivery_event(event)
                            yield event
                finally:
                    self.usage_purpose = previous
        finally:
            self._resumed_reconfirmation_id = None
            self._finish_recovery_turn()
            self._close_project_delivery_execution()
            from .bounded_work import close_bounded_work

            close_bounded_work(self)
            self.permissions.end_task_scope()

    def _unanswered_trailing_tool_calls(self) -> list[ToolCall]:
        """The tool-calls of the last assistant message that don't yet have a tool result —
        i.e. the prompt we suspended on (+ any after it). Reconstructed from the persisted thread.

        Tool-calls marked ``executing`` (upstream #443) are EXCLUDED: the side-effect tool
        may have already run before a crash, so re-running it would replay the side effect.
        Those are surfaced separately (verify, never replay).
        """
        answered = {
            m.get("tool_call_id") for m in self.messages if m.get("role") == "tool"
        }
        executing = {
            m.get("tool_call_id")
            for m in self.messages
            if m.get("role") == "notice" and m.get("kind") == "tool_executing"
        }
        for msg in reversed(self.messages):
            if msg.get("role") == "user":
                return []
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                out: list[ToolCall] = []
                parse_errors = msg.get("_tool_parse_errors") or []
                incomplete = msg.get("_tool_incomplete") or []
                for tc in msg["tool_calls"]:
                    if tc.get("id") in answered:
                        continue
                    if tc.get("id") in executing:
                        continue
                    fn = tc.get("function") or {}
                    args, parse_error = parse_tool_arguments(fn.get("arguments"))
                    out.append(
                        ToolCall(id=tc.get("id"), name=fn.get("name"), arguments=args,
                                 parse_error=parse_error or tc.get("id") in parse_errors,
                                 incomplete=tc.get("id") in incomplete or msg.get("_decision_review_dispatch") is True)
                    )
                return out
        return []

    def _executing_tool_calls(self) -> list[ToolCall]:
        """The tool-calls currently marked ``executing`` (side-effect started, outcome
        unconfirmed) — for the resume to VERIFY, not replay."""
        executing = {
            m.get("tool_call_id"): m.get("tool")
            for m in self.messages
            if m.get("role") == "notice" and m.get("kind") == "tool_executing"
        }
        return [
            ToolCall(id=tid, name=name or "?", arguments={})
            for tid, name in executing.items()
        ]

    def _has_execution_checkpoint(
        self,
        tool_call_id: str,
        *,
        before_index: int | None = None,
    ) -> bool:
        """Check whether this call already has a prior checkpoint or result before this batch."""
        history = self.messages if before_index is None else self.messages[:before_index]
        for message in reversed(history):
            role = message.get("role")
            if message.get("tool_call_id") == tool_call_id and (
                role == "tool" or (role == "notice" and message.get("kind") == "tool_executing")
            ):
                return True
            if role == "assistant" and any(
                call.get("id") == tool_call_id for call in message.get("tool_calls") or []
            ):
                return False
        return False

    def _mark_executing(self, tool_call: ToolCall, *, durable: bool = True) -> bool:
        """Durably mark one side-effect tool_call as executing BEFORE it runs, and ask the
        host to persist the thread now — so a crash after the side effect (but before the
        result is written) leaves the executing marker behind and the next resume verifies
        instead of replaying (upstream #443).

        Returns whether it is safe to proceed:

        * ``True`` — the marker landed (or this is a pure read, `durable=False`, whose replay
          is harmless, or there is no durability hook at all: tests / embedded callers).
        * ``False`` — the call needs durability and the host persist raised. The marker is
          NOT guaranteed to be on disk, so running the tool would reopen exactly the crash
          window #443 exists to close. The caller must not run it; the marker is left in the
          thread so the outcome stays *unconfirmed* (verify, never replay).
        """
        self.messages.append({
            "role": "notice",
            "kind": "tool_executing",
            "tool_call_id": tool_call.id,
            "tool": tool_call.name,
            "ts": time.time(),
        })
        cb = self.checkpoint_callback
        if cb is None:
            return True  # no host durability hook to fail (direct construction, tests)
        try:
            cb()
        except Exception:
            if durable:
                logger.exception(
                    "durable 'executing' checkpoint failed; not starting this side-effecting "
                    "tool call (tool=%s id=%s)", tool_call.name, tool_call.id,
                )
                return False
            logger.warning(
                "best-effort 'executing' checkpoint failed for a pure read (tool=%s id=%s)",
                tool_call.name, tool_call.id, exc_info=True,
            )
        return True

    def _needs_durable_checkpoint(self, tool_call: ToolCall) -> bool:
        """Whether this call must have a persisted pre-execution marker before it runs.

        Only the calls the product already declares safe to run concurrently/without approval
        (``_parallel_safe``: low risk, no approval — reads, searches, git queries) are exempt.
        Those carry no side effect to protect: a replay is harmless, and they already run with
        no marker at all on the concurrent path. Everything else — writes, shell, connector
        sends, approval-gated and unannotated tools — is fail-closed.
        """
        return not self._parallel_safe(tool_call)

    def _clear_executing(self, tool_call: ToolCall) -> None:
        """Drop the executing marker once the tool result is recorded."""
        self.messages[:] = [
            m
            for m in self.messages
            if not (
                m.get("role") == "notice"
                and m.get("kind") == "tool_executing"
                and m.get("tool_call_id") == tool_call.id
            )
        ]

    async def _loop(self) -> AsyncGenerator[Event, None]:
        try:
            # Explicit close settles the attempt before this loop clears turn state.
            async with aclosing(self._loop_body()) as events:
                async for event in events:
                    if event.type is EventType.TURN_END:
                        self._finish_recovery_turn()
                    yield event
        finally:
            self._pending_worker_handback_draft = None
            self._work_artifact_review = None
            self._decision_draft = None
            self._decision_edit = None
            self._finish_recovery_turn()
            self._budget_started = False

    async def _loop_body(self) -> AsyncGenerator[Event, None]:
        iterations = 0
        self._rounds_without_progress = 0
        self._round_progressed = False
        self._pending_worker_handback_draft = None
        self.harness_hooks.doom_loop.reset()
        truncation_continuations = 0
        self._sync_dual_router()
        self._start_budget()
        from .account_wall import production_allowed
        from .providers.dual_routing import (
            ROLE_LEAD,
            ROLE_WORKER,
            TurnRoutingStats,
            is_kdna_judgment_tool,
        )

        lead_model_eff = self._dual_router.config.resolve_lead(self.model)
        worker_model_eff = self._dual_router.config.resolve_worker()
        self._turn_routing_stats = TurnRoutingStats(
            enabled=self._dual_router.config.enabled,
            lead_model=lead_model_eff,
            worker_model=worker_model_eff,
        )
        prev_tool_outcomes: list[tuple[str, str]] = []
        prev_model_error = False
        prev_format_error = False
        prev_final_synthesis = False
        turn_used_kdna_tool = False
        consecutive_worker_calls = 0
        worker_empty_fallbacks_used = 0
        worker_final_handbacks_used = 0
        had_tool_observations = False
        while True:
            if not production_allowed():
                yield Event(EventType.INTERRUPTED, {"iterations": iterations, "code": "authentication_required"})
                return
            if self._cancel.is_set():
                self._append_notice("interrupted")
                yield Event(EventType.INTERRUPTED, {"iterations": iterations})
                return
            # **W36 · 资源型硬闸**：**在每一次模型调用之前**判一次
            # （墙钟／单轮成本／会话累计成本／无价表 token 兜底／步数／连续格式错误）。
            # 步数闸读总步数 `iterations`；下方 `attempt_round_limit` 读连续无进展轮数，两者解耦。
            tripped = self._budget.exceeded(
                steps=iterations, session_cost_usd=self._session_cost_usd
            )
            if tripped is not None:
                code, detail = tripped
                if self._decision_draft is not None and not self._steering:
                    yield self._decision_pending_message(self._decision_draft)
                # **不健康时自动收紧**（第 100 回合）：被闸停住 ⇒（若开了钩子）把上限收一档，
                # **并把改前／改后写进审计**（`turn_limits_tightened`）与退出记录（`tightened`）。
                if self.turn_limits_autotighten:
                    change = self._budget.tighten()
                    self.turn_limits_tightened.append({"stop_code": code, **change})
                    # **留痕**：这一行**不属于某一次工具调用**（是本轮的账），走"回合级审计"那条路
                    # （与 `_audit_review_breaker` 同形：`tool: ""`）。
                    self._audit_turn_event(
                        stage="turn_limits_tightened", status="ok",
                        reason=(f"after {code}: steps {change['before']['step_limit']}"
                                f" -> {change['after']['step_limit']}, wall "
                                f"{change['before']['wall_seconds']} -> {change['after']['wall_seconds']}"),
                    )
                notice = self._limit_notice(code, detail)
                self._append_notice("limit_stop", notice, stop_code=code, resumable=True)
                self._structured_exit(code, detail, steps=iterations)
                yield Event(
                    EventType.ERROR,
                    {
                        "error": notice,
                        "reason": code,
                        "stop_code": code,
                        "resumable": True,
                        **detail,
                    },
                )
                yield Event(
                    EventType.TURN_END,
                    {
                        "status": code,
                        "stop_code": code,
                        "resumable": True,
                        "iterations": iterations,
                        "routing": self._turn_routing_stats.to_dict(),
                        **detail,
                    },
                )
                return
            # **连续无进展尝试轮数兜底**（与 `turn_step_limit` 的总步数 `iterations` 解耦）：
            # 只要本轮有实质推进（如成功写文件），`_rounds_without_progress` 即归零，不再在 40 轮
            # 误伤正常长活；真正原地打转无进展时仍由 K 兜住。
            if self.attempt_round_limit and self._rounds_without_progress >= self.attempt_round_limit:
                rounds = self._rounds_without_progress
                notice = self._stuck_notice(rounds)
                self._append_notice("attempt_rounds_exceeded", notice)
                yield Event(
                    EventType.ERROR,
                    {"error": notice, "reason": ATTEMPT_ROUNDS_CODE,
                     "rounds": rounds, "limit": self.attempt_round_limit},
                )
                yield Event(
                    EventType.TURN_END,
                    {"status": ATTEMPT_ROUNDS_CODE, "rounds": rounds,
                     "limit": self.attempt_round_limit},
                )
                return
            if iterations >= self.max_iterations:
                yield Event(
                    EventType.TURN_END,
                    {"status": "max_iterations_exceeded", "iterations": iterations},
                )
                return
            iterations += 1

            # Auto-compaction checkpoint (OPE-27): between tool turns and before a new
            # turn's first call. Deliberately no "wrap up" warning to the model. The
            # COMPACTING signal precedes the (multi-second) summarizer call so surfaces
            # can show progress instead of a silent stall.
            notice = None
            if self._work_artifact_review is None and self._decision_draft is None and self._compaction_due():
                yield Event(EventType.COMPACTING, {})
                notice = await self._compact_now()
            if self._cancel.is_set():
                # A stopped compaction prompt is neither a trim choice nor permission
                # to start the next main provider call.
                self._append_notice("interrupted")
                yield Event(EventType.INTERRUPTED, {"iterations": iterations})
                return
            if notice:
                self._append_notice("compacted", notice)
                yield Event(EventType.COMPACTED, {"text": notice})
                prev_final_synthesis = True
            if self._cancel.is_set():
                # The consumer may stop while broadcasting the accepted compaction.
                # Keep that state, but do not dispatch a following model call.
                self._append_notice("interrupted")
                yield Event(EventType.INTERRUPTED, {"iterations": iterations})
                return

            turn: Optional[AssistantTurn] = None
            streamed: list[str] = []
            streamed_reasoning: list[str] = []

            def _partial_turn() -> AssistantTurn:
                # What the user watched arrive — text and thinking, NO tool calls (any
                # half-formed calls would either orphan or execute against the stop).
                return AssistantTurn(
                    text="".join(streamed) or None,
                    reasoning="".join(streamed_reasoning) or None,
                )

            self._sync_dual_router()
            lead_model_eff = self._dual_router.config.resolve_lead(self.model)
            decision = self._dual_router.choose(
                primary_model=self.model,
                iteration=iterations,
                previous_tools=prev_tool_outcomes,
                has_kdna_judgment=bool(self.kdna_active) or turn_used_kdna_tool,
                previous_model_error=prev_model_error,
                previous_format_error=prev_format_error,
                final_synthesis=prev_final_synthesis,
                consecutive_worker_calls=consecutive_worker_calls,
                provider=self.provider,
            )
            call_model = decision.model
            routing_role = decision.role
            routing_reason = decision.reason
            used_worker_fallback = False
            prev_final_synthesis = False
            # Buffer Worker streaming deltas whenever this step could hand back to Lead
            # for final synthesis, so a discarded Worker draft/reasoning NEVER concatenates
            # into Lead's stream or sticks onto Lead's final message.
            may_handback_worker = self._dual_router.should_handback_to_lead_for_final_answer(
                routing_role=routing_role,
                has_tool_calls=False,
                has_prior_tool_observations=had_tool_observations,
                handbacks_used=worker_final_handbacks_used,
                truncated=False,
                cancelled=self._cancel.is_set(),
                primary_model=self.model,
            )
            work_review = self._work_artifact_review
            decision_draft = self._decision_draft
            review_candidate = self._work_review_candidate() if work_review is None else None
            artifact_turn = self._selected_work_artifact_turn() if work_review is None else None
            has_work_draft = bool(artifact_turn and (
                artifact_turn.get("_artifact_write_uncertain")
                or self._work_artifact_writes(artifact_turn["_artifact_turn_id"])
            ))
            decision_turn = self._decision_turn()
            # Hold streaming only when an internal JSON review pass is active,
            # an unverified text draft awaits readback, or a genuine decision_intent
            # turn awaits source-grounded checks. Ordinary web-research/chat/Office
            # turns stream immediately with zero hidden review freeze.
            hold_review_stream = work_review is not None or decision_draft is not None or has_work_draft or decision_turn is not None
            buffered_stream_events: list[Event] = []
            t_llm0 = time.perf_counter()

            try:
                try:
                    async for chunk in self._astream(model_override=call_model):
                        if chunk.reasoning_delta:
                            if self._turn_ttft_ms is None and self._turn_started_mono is not None and not hold_review_stream:
                                self._turn_ttft_ms = round((time.perf_counter() - self._turn_started_mono) * 1000.0, 2)
                            streamed_reasoning.append(chunk.reasoning_delta)
                            ev = Event(
                                EventType.REASONING_DELTA, {"text": chunk.reasoning_delta}
                            )
                            if may_handback_worker or hold_review_stream:
                                buffered_stream_events.append(ev)
                            else:
                                yield ev
                        if chunk.text_delta:
                            if self._turn_ttft_ms is None and self._turn_started_mono is not None and not hold_review_stream:
                                self._turn_ttft_ms = round((time.perf_counter() - self._turn_started_mono) * 1000.0, 2)
                            streamed.append(chunk.text_delta)
                            ev = Event(
                                EventType.ASSISTANT_DELTA, {"text": chunk.text_delta}
                            )
                            if may_handback_worker or hold_review_stream:
                                buffered_stream_events.append(ev)
                            else:
                                yield ev
                        if chunk.turn is not None:
                            turn = chunk.turn
                    llm_elapsed_ms = round((time.perf_counter() - t_llm0) * 1000.0, 2)
                    if work_review is not None or decision_draft is not None:
                        self._turn_timing_ms["review_ms"] = round(
                            self._turn_timing_ms.get("review_ms", 0.0) + llm_elapsed_ms, 2
                        )
                    else:
                        self._turn_timing_ms["llm_ms"] = round(
                            self._turn_timing_ms.get("llm_ms", 0.0) + llm_elapsed_ms, 2
                        )
                except Exception as worker_exc:
                    can_fallback = (
                        routing_role == ROLE_WORKER
                        and bool(decision.fallback_model)
                        and decision.fallback_model != call_model
                        and not self._cancel.is_set()
                        and not streamed
                        and not streamed_reasoning
                    )
                    if not can_fallback:
                        raise
                    buffered_stream_events.clear()
                    may_handback_worker = False
                    self._audit_turn_event(
                        stage="dual_routing_fallback",
                        status="fallback",
                        reason=(
                            f"worker {call_model} failed ({type(worker_exc).__name__}); "
                            f"falling back to lead {decision.fallback_model}"
                        ),
                    )
                    call_model = str(decision.fallback_model)
                    routing_role = ROLE_LEAD
                    routing_reason = "worker_fallback"
                    used_worker_fallback = True
                    async for chunk in self._astream(model_override=call_model):
                        if chunk.reasoning_delta:
                            streamed_reasoning.append(chunk.reasoning_delta)
                            yield Event(
                                EventType.REASONING_DELTA, {"text": chunk.reasoning_delta}
                            )
                        if chunk.text_delta:
                            streamed.append(chunk.text_delta)
                            yield Event(
                                EventType.ASSISTANT_DELTA, {"text": chunk.text_delta}
                            )
                        if chunk.turn is not None:
                            turn = chunk.turn
                else:
                    empty_fb, empty_reason = self._dual_router.should_fallback_on_empty_worker(
                        routing_role=routing_role,
                        decision=decision,
                        turn=turn,
                        streamed=streamed,
                        streamed_reasoning=streamed_reasoning,
                        cancelled=self._cancel.is_set(),
                        empty_fallbacks_used=worker_empty_fallbacks_used,
                    )
                    if empty_fb:
                        buffered_stream_events.clear()
                        may_handback_worker = False
                        worker_empty_fallbacks_used += 1
                        worker_failed_model = call_model
                        fallback_lead = str(decision.fallback_model)
                        if turn is not None and getattr(turn, "usage", None) is not None:
                            worker_price = _price_for(worker_failed_model)
                            w_delta = self._budget.note_model_call(
                                turn.usage,
                                price_override=worker_price,
                                price_known=(worker_price is not None),
                            )
                            if w_delta > 0.0:
                                self._session_cost_usd = max(
                                    self._session_cost_usd + w_delta,
                                    self._budget.session_cost_usd,
                                )
                                self._budget.session_cost_usd = self._session_cost_usd
                            lead_p = _price_for(lead_model_eff)
                            zero_baseline = (
                                _usage.Price(0.0, 0.0, 0.0, 0.0)
                                if (worker_price is not None and lead_p is not None)
                                else None
                            )
                            self._turn_routing_stats.record_call(
                                iteration=iterations,
                                model=worker_failed_model,
                                role=ROLE_WORKER,
                                reason=empty_reason,
                                usage=turn.usage,
                                actual_price=worker_price,
                                lead_price=zero_baseline,
                                fallback=False,
                            )
                            worker_usage_payload = self._build_usage_payload(
                                model=worker_failed_model,
                                usage=turn.usage,
                                delta_cost=w_delta,
                                call_price=worker_price,
                                routing_role=ROLE_WORKER,
                                force_cost_fields=True,
                            )
                            yield Event(
                                EventType.ASSISTANT_MESSAGE,
                                {
                                    "text": None,
                                    "tool_calls": [],
                                    "usage": worker_usage_payload,
                                },
                            )
                        self._dual_router.record_worker_empty_fallback(
                            self._turn_routing_stats,
                            iteration=iterations,
                            worker_model=worker_failed_model,
                            fallback_model=fallback_lead,
                            reason=empty_reason,
                        )
                        self._audit_turn_event(
                            stage="dual_routing_fallback",
                            status="fallback",
                            reason=(
                                f"worker {worker_failed_model} returned empty ({empty_reason}); "
                                f"falling back to lead {fallback_lead}"
                            ),
                        )
                        streamed.clear()
                        streamed_reasoning.clear()
                        turn = None
                        call_model = fallback_lead
                        routing_role = ROLE_LEAD
                        routing_reason = empty_reason
                        used_worker_fallback = True
                        async for chunk in self._astream(model_override=call_model):
                            if chunk.reasoning_delta:
                                streamed_reasoning.append(chunk.reasoning_delta)
                                yield Event(
                                    EventType.REASONING_DELTA,
                                    {"text": chunk.reasoning_delta},
                                )
                            if chunk.text_delta:
                                streamed.append(chunk.text_delta)
                                yield Event(
                                    EventType.ASSISTANT_DELTA,
                                    {"text": chunk.text_delta},
                                )
                            if chunk.turn is not None:
                                turn = chunk.turn
            except Exception as exc:  # provider failure
                prev_model_error = True
                if decision_draft is not None and not self._cancel.is_set():
                    if self._steering:
                        self._decision_draft = None
                        self._work_artifact_review = None
                        self._inject_steering()
                        prev_final_synthesis = True
                        continue
                    self._audit_turn_event(stage="decision_review", status="pending",
                                           reason="review request ended before a report was received")
                    yield self._decision_pending_message(decision_draft)
                    yield self._completed_turn(iterations)
                    return
                if self._work_artifact_review is not None and not self._cancel.is_set():
                    self._audit_turn_event(stage="work_artifact_review", status="pending",
                                           reason="optional review request ended early")
                    yield self._work_review_pending_message()
                    yield self._completed_turn(iterations)
                    return
                if (isinstance(exc, _compaction.SummaryFailure)
                        and exc.code == "outbound_context_limit"):
                    buffered_stream_events.clear()
                    friendly = (
                        "当前材料和工具超出这个模型的上下文预算，已停止发送后续请求。"
                        "已有内容保留；请使用更大上下文的模型，或减少本次材料。"
                    )
                    self._append_notice("error", friendly)
                    yield Event(EventType.ERROR, {
                        "error": friendly, "reason": "outbound_context_limit",
                        "error_type": "ContextOverflow",
                    })
                    yield Event(EventType.TURN_END, {
                        "status": "outbound_context_limit", "iterations": iterations,
                        "routing": self._turn_routing_stats.to_dict(),
                    })
                    return
                # A raw context-overflow 400 (compaction mispredicted, e.g. the estimate
                # path) routes into the compaction policy instead of surfacing. The retry
                # is progress-guarded: each pass moves the boundary forward or gives up,
                # so a model that keeps overflowing still terminates in the error path.
                if _compaction.is_context_overflow(exc) and not self._cancel.is_set():
                    buffered_stream_events.clear()
                    # B4 #441 — bounded forced compaction: a small-context model that
                    # compaction can NEVER fit must not cycle 400 → compact → 400 … all
                    # the way to max_iterations (wasting a summarizer call per pass and
                    # ending in a confusing "max iterations exceeded"). After a few
                    # attempts, surface a clean "context too small" error.
                    self._overflow_compactions += 1
                    if self._overflow_compactions > _MAX_FORCED_COMPACTIONS:
                        friendly = (
                            "The conversation is still larger than this model's context "
                            "window even after compacting — this model's context is too "
                            "small for this session. Start a new session, or pick a model "
                            "with a larger context."
                        )
                        self._append_notice("error", friendly)
                        yield Event(EventType.ERROR, {"error": friendly, "error_type": "ContextOverflow"})
                        return
                    yield Event(EventType.COMPACTING, {})
                    notice = await self._compact_now(force=True)
                    if self._cancel.is_set():
                        self._append_notice("interrupted")
                        yield Event(EventType.INTERRUPTED, {"iterations": iterations})
                        return
                    if notice:
                        self._append_notice("compacted", notice)
                        yield Event(EventType.COMPACTED, {"text": notice})
                        prev_final_synthesis = True
                        continue
                # Same contract as the stop path below: the partial the user watched
                # arrive survives the failure.
                if not hold_review_stream:
                    for buffered_ev in buffered_stream_events:
                        yield buffered_ev
                    if streamed or streamed_reasoning:
                        self.messages.append(_assistant_message(_partial_turn()))
                friendly = friendly_model_error(call_model, exc)
                payload = {
                    "error": friendly or str(exc),
                    "error_type": type(exc).__name__,
                }
                if friendly:
                    payload["raw"] = str(exc)
                self._append_notice("error", friendly or str(exc))
                yield Event(EventType.ERROR, payload)
                return
            finally:
                # Clear any one-shot Worker draft handback note once dispatched.
                self._pending_worker_handback_draft = None
                # Observe the original turn before the normal synthetic fallback.
                # Error history and forced compaction may already precede this point.
                # Late turns from a stopped producer are not consumed here.
                self._audit_model_source(turn)
            if self._cancel.is_set() and turn is None:
                # Stopped mid-stream: persist exactly what the user watched arrive.
                if not hold_review_stream:
                    for buffered_ev in buffered_stream_events:
                        yield buffered_ev
                    if streamed or streamed_reasoning:
                        self.messages.append(_assistant_message(_partial_turn()))
                self._append_notice("interrupted")
                yield Event(EventType.INTERRUPTED, {"iterations": iterations})
                return
            if turn is None:
                # B4 #369 robustness: a provider that streamed deltas but never yielded a
                # final `turn` chunk (contract edge) must not persist a silent EMPTY
                # message — fold exactly what streamed, exactly like the stop/error path.
                turn = (
                    _partial_turn()
                    if (streamed or streamed_reasoning)
                    else AssistantTurn()
                )
            if turn.usage is not None:
                # The trigger signal: the prompt-side total that actually occupied the
                # window on this round-trip (estimate fallback when never reported).
                self._last_context_tokens = turn.usage.context_tokens
                self._last_context_tokens_source = "provider"      # **真 usage**（判定优先用它）
                # **930 交付完整性（J2 归因 §7-1）· 出站上下文自证**：把**真 usage** 与
                # "我们以为发出去的那份"（`estimate_tokens(_last_outbound_messages)`）比一次。
                # 分母是已经压缩/装配的出站消息，不是全历史；越线只说明计量有差距，写一条审计
                # （`stage="context_feed_mismatch"`，只记比例与条数，**不记正文**）＋ 会话里留一行
                # 给用户看的提示。**只增观测**：不改出站内容（`_outbound_messages()` 是只读视图，
                # notice 也不进 provider feed），**同一轮只报一次**，**相同形状（比例档＋出站条数）
                # 只报一次**（`_context_feed_shapes` 跨轮累积）——不刷屏。
                self._note_context_feed(turn.usage.context_tokens)
            # B4 #441: the model answered without overflowing — reset the forced-compaction
            # budget so a long healthy turn can still compact on demand later.
            self._overflow_compactions = 0

            turn = self.provider_hooks.normalize_turn(
                turn, model=call_model, tools=self._outbound_tools()
            )
            self._turn_truncated = turn.finish_reason == "length"
            self._sanitize_mangled_calls(turn)
            # **W36（第 95 回合）+ E2**：按当次实际 `call_model` 单价记账（避免 Worker 按 Lead 高价虚计），
            # 并同步更新 Lead/Worker 路由统计与连续格式错误计数。
            self._last_routing_role = routing_role
            self._last_call_model = call_model
            if routing_role == ROLE_WORKER:
                consecutive_worker_calls += 1
            else:
                consecutive_worker_calls = 0
            call_price = _price_for(call_model)
            lead_price = (
                _price_for(lead_model_eff) if lead_model_eff != call_model else call_price
            )
            delta_cost = self._budget.note_model_call(
                getattr(turn, "usage", None),
                price_override=call_price,
                price_known=(call_price is not None),
            )
            if delta_cost > 0.0:
                self._session_cost_usd = max(
                    self._session_cost_usd + delta_cost, self._budget.session_cost_usd
                )
                self._budget.session_cost_usd = self._session_cost_usd
            self._turn_routing_stats.record_call(
                iteration=iterations,
                model=call_model,
                role=routing_role,
                reason=routing_reason,
                usage=getattr(turn, "usage", None),
                actual_price=call_price,
                lead_price=lead_price,
                fallback=used_worker_fallback,
            )
            had_format_error = any(self._is_mangled(tc) for tc in (turn.tool_calls or []))
            prev_format_error = had_format_error
            if had_format_error:
                self._budget.note_format_error()
            else:
                self._budget.note_progress()
            if self._dual_router.should_handback_to_lead_for_final_answer(
                routing_role=routing_role,
                has_tool_calls=bool(turn.tool_calls),
                has_prior_tool_observations=had_tool_observations,
                handbacks_used=worker_final_handbacks_used,
                truncated=self._turn_truncated,
                cancelled=self._cancel.is_set(),
                primary_model=self.model,
            ):
                # Discard buffered Worker text/reasoning deltas completely so Lead's stream
                # starts clean with zero concatenation or reasoning bleed.
                buffered_stream_events.clear()
                worker_final_handbacks_used += 1
                self._turn_routing_stats.record_worker_final_handback(
                    iteration=iterations,
                    worker_model=call_model,
                    lead_model=lead_model_eff,
                )
                self._audit_turn_event(
                    stage="dual_routing_handback",
                    status="handback",
                    reason=(
                        f"worker {call_model} produced tool-less final response after tool "
                        f"observations; handing back to lead {lead_model_eff} for final synthesis"
                    ),
                )
                if turn.usage is not None:
                    # Emit a text-free, reasoning-free usage event so frontend usage.byModel
                    # accurately accounts for Worker tokens without rendering any draft bubble
                    # or polluting persisted self.messages.
                    worker_hb_usage = self._build_usage_payload(
                        model=call_model,
                        usage=turn.usage,
                        delta_cost=delta_cost,
                        call_price=call_price,
                        routing_role=routing_role,
                        force_cost_fields=True,
                    )
                    yield Event(
                        EventType.ASSISTANT_MESSAGE,
                        {
                            "text": None,
                            "tool_calls": [],
                            "usage": worker_hb_usage,
                        },
                    )
                prev_final_synthesis = True
                self._pending_worker_handback_draft = (turn.text or "").strip() or None
                continue
            review_write = (review_candidate if not turn.tool_calls
                            and not self._cancel.is_set() and not self._steering else None)
            review_pending = has_work_draft and not turn.tool_calls and not self._cancel.is_set() and not self._steering
            starts_review = (review_write is not None and not self._turn_truncated
                             and decision_draft is None and self._work_review_candidate() == review_write
                             and self._work_review_budget(iterations))
            request_review_repair = False
            if work_review is not None and decision_draft is None:
                review_pending, request_review_repair = self._assess_work_review(work_review, turn, iterations)
                if not review_pending:
                    turn.text = self._work_review_summary(work_review)
                turn.reasoning = None
                if review_pending or not turn.tool_calls:
                    turn.extras.clear()
                buffered_stream_events.clear()
            starts_decision_review = False
            decision_evidence: dict[str, Any] | None = None
            if decision_draft is not None:
                self._decision_draft = None
                buffered_stream_events.clear()
                if self._cancel.is_set():
                    self._append_notice("interrupted")
                    yield Event(EventType.INTERRUPTED, {"iterations": iterations})
                    return
                if not self._steering:
                    checked = _decision_review.verify_review(
                        (turn.text or "") if not turn.tool_calls and not self._turn_truncated else "",
                        decision_draft,
                    )
                    repair = decision_draft.repair_draft(checked)
                    if (repair is not None and repair.evidence_packet()
                            and self._work_review_budget(iterations, allow_dual_routing=True)):
                        self._decision_draft = repair
                        starts_decision_review = True
                        self._audit_turn_event(stage="decision_review", status="repair",
                                               reason=f"{len(checked.unchecked)} unresolved passages")
                    applied = False
                    saved_paths: list[str] = []
                    if checked.complete and not starts_decision_review:
                        try:
                            _decision_review.handoff(decision_draft, checked, applied=True)
                            revisions = [(surface, _decision_review.revised_surface(surface, checked))
                                         for surface in decision_draft.surfaces if surface.write]
                            async for event in self._apply_decision_review(revisions):
                                yield event
                            saved_paths = [surface.path for surface, updated in revisions
                                           if self._decision_revision_saved(surface, updated)]
                            applied = len(saved_paths) == len(revisions)
                        except (OSError, ValueError):
                            applied = False
                    if self._cancel.is_set():
                        self._append_notice("interrupted")
                        yield Event(EventType.INTERRUPTED, {"iterations": iterations})
                        return
                    if not self._steering and not starts_decision_review:
                        turn.text = _decision_review.handoff(decision_draft, checked, applied=applied)
                        decision_evidence = {"applied": applied, "verified": checked.verified if applied else 0,
                                             "pending": checked.pending, "sources": len(decision_draft.sources),
                                             "saved_paths": saved_paths, "issue": checked.issue}
                        self._audit_turn_event(stage="decision_review", status="applied" if applied else "pending",
                                               reason=checked.issue or "saved version and source checks assessed")
                if self._steering:
                    turn.text = ""
                turn.tool_calls = []
                turn.reasoning = None
                turn.extras.clear()
                self._turn_truncated = False
                review_pending = False
            elif (decision_turn is not None and not turn.tool_calls and not starts_review
                  and not request_review_repair and not self._cancel.is_set() and not self._steering):
                draft = self._decision_review_candidate(decision_turn, turn.text or "")
                if draft is not None:
                    buffered_stream_events.clear()
                    turn.reasoning = None
                    turn.extras.clear()
                    review_pending = False
                    if (not self._turn_truncated and draft.evidence_packet() and not draft.has_unreadable_artifact
                            and self._work_review_budget(iterations, allow_dual_routing=True)):
                        self._decision_draft = draft
                        starts_decision_review = True
                        self._audit_turn_event(stage="decision_review", status="compare",
                                               reason=f"{len(draft.surfaces)} surfaces and {len(draft.sources)} direct reads")
                    else:
                        unchecked = _decision_review.verify_review("", draft)
                        turn.text = _decision_review.handoff(draft, unchecked, applied=False)
            if review_pending:
                # Keep unverified prose off the final surface. The write reply still
                # carries its version and the normal message path accounts for usage.
                turn.tool_calls = []
                turn.text = _WORK_REVIEW_PENDING
                turn.reasoning = None
                turn.extras.clear()
                buffered_stream_events.clear()
            for buffered_ev in buffered_stream_events:
                yield buffered_ev
            buffered_stream_events.clear()
            raw_final_text = turn.text or ""
            continues_review = (starts_decision_review or starts_review
                                or (request_review_repair and self._work_review_budget(iterations))
                                or (work_review is not None and bool(turn.tool_calls)))
            if continues_review:
                turn.text = ""
            claim_check = self._final_answer_claim_check(turn)
            if not continues_review:
                self._annotate_work_artifact_readback(turn)
            message = _assistant_message(turn, model=call_model)
            if continues_review and not turn.tool_calls:
                # Keep audit and usage locally without sending an empty assistant turn to the model.
                message["_artifact_review_accounting"] = True
            usage_payload: Optional[dict[str, Any]] = None
            if turn.usage is not None:
                enrich_usage = (
                    self._budget.enabled
                    or self._budget_configured
                    or self._dual_router.config.enabled
                )
                usage_payload = self._build_usage_payload(
                    model=call_model,
                    usage=turn.usage,
                    delta_cost=delta_cost,
                    call_price=call_price,
                    routing_role=routing_role,
                    force_cost_fields=enrich_usage,
                )
                if enrich_usage:
                    message["usage"] = dict(usage_payload)
            if claim_check is not None:
                # Display/audit sidecar (stripped from the provider feed with the other
                # sidecars): the machine record of the disk check behind the appended block.
                message["artifact_claim_check"] = claim_check
            if decision_evidence is not None:
                message["_decision_review"] = decision_evidence
            if (work_review is not None and not review_pending and work_review.findings
                    and (decision_draft is None or self._work_review_version_unchanged(work_review.write))):
                turn_id, target_digest, step, content_digest = _work_readback_key(work_review.write)
                message["_artifact_review_evidence"] = {
                    "turn_id": turn_id, "target_sha256": target_digest, "write_step": step,
                    "file_sha256": content_digest,
                    "checks": [asdict(finding) for finding in work_review.findings],
                }
            artifact_reply_id = self._mark_artifact_reply(message) if "artifact:" in (turn.text or "") else None
            compact_kdna = (
                _compact_kdna_attribution(self.kdna_active)
                if not turn.tool_calls and (turn.text or turn.reasoning)
                else None
            )
            final_read_trace: Optional[dict[str, Any]] = None
            final_personal_trace: Optional[dict[str, Any]] = None
            if not turn.tool_calls and (turn.text or turn.reasoning):
                from .task_judgment import build_read_trace, conversation_binding

                active_binding = self._work_judgment_active_binding or conversation_binding(self.messages)
                final_read_trace = build_read_trace(
                    active_binding,
                    meta=self.kdna_active,
                    response_text=turn.text or "",
                )
                self._turn_read_trace = final_read_trace
                if self._turn_personal_context_trace is not None:
                    final_personal_trace = deepcopy(self._turn_personal_context_trace)
            if compact_kdna is not None:
                message["kdna"] = compact_kdna
            if final_read_trace is not None:
                message["read_trace"] = final_read_trace
            if final_personal_trace is not None:
                message["personal_context_trace"] = final_personal_trace
            self.messages.append(message)
            payload: dict[str, Any] = {
                "text": turn.text,
                "tool_calls": [tc.name for tc in turn.tool_calls],
            }
            if claim_check is not None:
                payload["artifact_claim_check"] = claim_check
            if turn.model_source is not None:
                payload["model_source"] = turn.model_source.as_dict()
            if turn.reasoning:
                payload["reasoning"] = turn.reasoning
            if usage_payload is not None:
                payload["usage"] = usage_payload
            if artifact_reply_id is not None:
                payload["artifact_reply_id"] = artifact_reply_id
            if compact_kdna is not None:
                payload["kdna"] = compact_kdna
            if final_read_trace is not None:
                payload["read_trace"] = final_read_trace
            if final_personal_trace is not None:
                payload["personal_context_trace"] = final_personal_trace
            yield Event(EventType.ASSISTANT_MESSAGE, payload)

            if not turn.tool_calls:
                self._pull_background_output()
                if self._steering:
                    self._work_artifact_review = None
                    self._decision_draft = None
                    self._inject_steering()
                    prev_final_synthesis = True
                    continue
                if self._turn_truncated:
                    continuation_prompt = self.provider_hooks.build_truncation_continuation(
                        turn=turn, model=call_model, continuation_count=truncation_continuations
                    )
                    if isinstance(continuation_prompt, str) and continuation_prompt.strip():
                        truncation_continuations += 1
                        self.queue_steering(continuation_prompt.strip())
                        self._inject_steering()
                        prev_final_synthesis = True
                        continue
                    # History and usage are already saved above. End as incomplete,
                    # without spending another model call unless the user asks.
                    error = (
                        "The model reached its output-token limit. The saved deliverable remains "
                        "available and its review is pending. Ask to continue or request a smaller response."
                        if review_pending else
                        "The model reached its output-token limit; this response is incomplete. "
                        "Any partial output has been kept. Ask to continue or request a smaller response."
                    )
                    self._append_notice("error", error)
                    yield Event(EventType.ERROR, {
                        "error": error, "error_type": "OutputTokenLimit",
                    })
                    return
                if starts_decision_review:
                    prev_final_synthesis = True
                    continue
                if request_review_repair and self._work_review_budget(iterations):
                    work_review.repair_requested = True
                    self._audit_turn_event(stage="work_artifact_review", status="repair",
                                           reason="a source-bound check conflicted with the saved version")
                    prev_final_synthesis = True
                    continue
                if starts_review and review_write is not None:
                    self._artifact_turn()["_artifact_review_attempted"] = True
                    read_key = _work_readback_key(review_write)
                    text = self._work_artifact_readbacks(review_write.source_turn_id).get(read_key)
                    if text is None:
                        async for event in self._read_work_review_artifact(review_write):
                            yield event
                        if self._cancel.is_set():
                            self._append_notice("interrupted")
                            yield Event(EventType.INTERRUPTED, {"iterations": iterations})
                            return
                        text = self._work_artifact_readbacks(review_write.source_turn_id).get(read_key)
                    root = self.permissions.workspace_root
                    if (text is not None and root and Path(review_write.target).is_relative_to(root)
                            and self._work_review_budget(iterations)):
                        sources = _artifact_review.review_sources(self._work_review_judgment, self._artifact_turn())
                        self._work_artifact_review = _WorkArtifactReview(
                            review_write, text, sources, self._work_review_boundaries,
                        )
                        self._audit_turn_event(stage="work_artifact_review", status="compare",
                                               reason="verified version available for criterion comparison")
                        prev_final_synthesis = True
                        continue
                    if self._steering:
                        self._inject_steering()
                        prev_final_synthesis = True
                        continue
                    yield self._work_review_pending_message()
                self._complete_project_delivery(raw_final_text)
                yield self._completed_turn(iterations)
                return

            self._round_progressed = False
            iter_tool_outcomes: list[tuple[str, str]] = []
            t_tool0 = time.perf_counter()
            async for event in self._handle_tool_calls(turn.tool_calls):
                if (
                    self._turn_ttft_ms is None
                    and self._turn_started_mono is not None
                    and event.type is EventType.TOOL_STARTED
                ):
                    self._turn_ttft_ms = round((time.perf_counter() - self._turn_started_mono) * 1000.0, 2)
                if event.type is EventType.TOOL_FINISHED:
                    ev_data = event.data or {}
                    tname = str(ev_data.get("name") or "")
                    tstatus = str(ev_data.get("status") or "error")
                    iter_tool_outcomes.append((tname, tstatus))
                    if is_kdna_judgment_tool(tname):
                        turn_used_kdna_tool = True
                yield event
            self._turn_timing_ms["tool_ms"] = round(
                self._turn_timing_ms.get("tool_ms", 0.0) + (time.perf_counter() - t_tool0) * 1000.0, 2
            )
            if len(iter_tool_outcomes) < len(turn.tool_calls):
                iter_tool_outcomes.append(("__incomplete__", "error"))
            prev_tool_outcomes = iter_tool_outcomes
            had_tool_observations = True
            prev_model_error = used_worker_fallback
            if self._round_progressed:
                self._rounds_without_progress = 0
            else:
                self._rounds_without_progress += 1

            yield Event(EventType.ITERATION_END, {"iteration": iterations})
            # **W36（第 95 回合）· 每步落盘**：这一步（模型调用 ＋ 它请求的工具）记一行。
            self._step_record(step=iterations, turn=turn,
                              tool_names=[tc.name for tc in (turn.tool_calls or [])])

            # **失败早停（第 58 回合）**：同一件事连试 N 次没成 ⇒ **停手并如实报告**，
            # 不再继续烧。位置就在这一轮的工具结果落地之后、下一轮请求之前。
            if self.stop_reason is not None:
                code, tool, target, count = self.stop_reason
                if code == NO_PROGRESS_CODE:
                    notice = (
                        f"我用 {tool} 连着试了 {count} 次、这一轮没有前进：先停下，"
                        f"把卡点查清再继续。"
                    )
                elif code == REPEATED_CALL_CODE:
                    # **930（J2 归因 §7-2）**："交替型重读"：不是连着同一个工具，而是**同一个
                    # 调用签名**（同工具同参数、拿回同样的东西）在本轮里被反复重放。措辞与前
                    # 两条同族（"先停下…"），并**以「我用 」开头**——bench 的人话兜底
                    # （`STOP_SENTENCE_PREFIXES`）按这个前缀认它仍是"被我们自己的上限停下"。
                    notice = (
                        f"我用 {tool} 把同一个调用重复了 {count} 次（参数一样、拿回来的也一样）、"
                        f"这一轮没有前进：先停下，把卡点查清再继续。"
                    )
                else:
                    notice = (
                        f"同一件事我试了 {count} 次都没成（{tool} → {target}）：先停下，"
                        f"把卡点查清再继续。"
                    )
                self._append_notice(
                    # 第 930 件：`REPEATED_CALL_CODE` 与"同一工具连击"**同族**（都是"这一轮没有
                    # 前进"）⇒ notice kind 仍是 `no_progress`（可续 tail 那一族，不新造入口）。
                    "no_progress"
                    if code in (NO_PROGRESS_CODE, REPEATED_CALL_CODE)
                    else "repeated_failure",
                    notice,
                )
                yield Event(
                    EventType.ERROR,
                    {"error": notice, "reason": code, "tool": tool,
                     "target": target, "count": count},
                )
                yield Event(
                    EventType.TURN_END,
                    {"status": code, "tool": tool, "target": target, "count": count,
                     "iterations": iterations,
                     "routing": self._turn_routing_stats.to_dict()},
                )
                return

            if self._cancel.is_set():
                self._append_notice("interrupted")
                yield Event(EventType.INTERRUPTED, {"iterations": iterations})
                return
            self._pull_background_output()
            if self._steering:
                self._work_artifact_review = None
                self._inject_steering()
                prev_final_synthesis = True
                continue
            if work_review is not None:
                if iter_tool_outcomes == [("replace_in_file", "ok")]:
                    latest = self._provenance_ledger().lookup(work_review.write.target)
                    if (latest is not None and latest.step > work_review.write.step
                            and latest.source_turn_id == work_review.write.source_turn_id
                            and latest.sha256 == work_review.expected_sha256):
                        async for event in self._read_work_review_artifact(latest):
                            yield event
                        revised = self._work_artifact_readbacks(latest.source_turn_id).get(_work_readback_key(latest))
                        if revised is not None:
                            work_review.write = latest
                            work_review.text = revised
                            work_review.finishing = True
                elif iter_tool_outcomes == [("ask_user", "ok")]:
                    work_review.finishing = True
                if self._cancel.is_set():
                    self._append_notice("interrupted")
                    yield Event(EventType.INTERRUPTED, {"iterations": iterations})
                    return
                if work_review.finishing and self._work_review_budget(iterations):
                    prev_final_synthesis = True
                    continue
                if self._steering:
                    self._work_artifact_review = None
                    self._inject_steering()
                    prev_final_synthesis = True
                    continue
                yield self._work_review_pending_message()
                yield self._completed_turn(iterations)
                return

    # -- auto-compaction (OPE-27) ------------------------------------------------
    def _compaction_config(self, *, model: Optional[str] = None) -> dict[str, Any]:
        target_model = model or self.model
        cfg = dict(self.compaction_settings() or {}) if self.compaction_settings else {}
        if not cfg.get("context_window"):
            # Use the budget of the model actually receiving this call.
            overrides = cfg.get("context_window_overrides") or {}
            from .providers.matrix import context_budget_for

            cfg["context_window"] = overrides.get(target_model) or (
                context_budget_for(target_model)
            )
        cfg.setdefault("threshold_pct", _compaction.DEFAULT_THRESHOLD_PCT)
        cfg.setdefault("cap_tokens", _compaction.DEFAULT_CAP_TOKENS)
        return cfg

    def _static_overhead_tokens(self) -> int:
        """**930 · outbound_history_930**：本次请求里**压缩压不掉**的那部分的估算。

        出站请求 ＝ **固定开销**（工具表 ＋ 系统提示）＋ **历史正文**（压缩唯一能动的那部分）。
        触发阈值只该对"能压掉的历史正文"下判决 ⇒ 把这份开销交给
        `compaction.should_compact(..., static_overhead=...)`，由
        `compaction.trigger_leaves_work_room` 判"这条档位能不能收敛"。
        一次多算一遍 `outbound_tools()`（与 `_astream` 同源、同一轮里工具表不变），
        相对一次模型往返可忽略；判据与读数见 `docs/evidence/outbound-history-930/`。
        """

        overhead = 0
        tools = self._outbound_tools() or []
        if tools:
            overhead += _compaction.estimate_tokens(tools)
        # 与 `_outbound_messages` 同一口径：当前指令**替换**头部那条系统提示（恢复来的
        # 系统提示只是历史证据，不是这次要发的东西）——别拿旧的那条估，否则会把
        # "线上系统提示很短、恢复来的很长"的会话误判成装不下。
        if self._current_instructions:
            head: Optional[dict[str, Any]] = {
                "role": "system", "content": self._current_instructions,
            }
        elif self.messages and self.messages[0].get("role") == "system":
            head = self.messages[0]
        else:
            head = None
        if head is not None:
            overhead += _compaction.estimate_tokens([head])
        work_judgment_block = getattr(self, "_work_judgment_system_block", "") or ""
        if work_judgment_block:
            overhead += _compaction.estimate_tokens(
                [{"role": "system", "content": work_judgment_block}]
            )
        return overhead

    def _compaction_due(self) -> bool:
        """The trigger check alone — cheap and side-effect free, so the loop can emit
        the COMPACTING signal before committing to the (slow) summarizer call."""
        cfg = self._compaction_config()
        if cfg.get("enabled") is False:
            return False
        # **W37**：**判定源优先用 provider 真 usage**；没有才退到估算，并且**把来源记下来**
        # （`_last_context_tokens_source`）——"我这次是按估算判的"必须可查。
        prepared = None
        if self._last_context_tokens is not None:
            signal = self._last_context_tokens
            self._last_context_tokens_source = "provider"
        else:
            prepared = (self._outbound_messages(), self._outbound_tools())
            signal = _compaction.estimate_tokens(prepared[0])
            if prepared[1]:
                signal += _compaction.estimate_tokens(prepared[1])
            self._last_context_tokens_source = "estimate"
        pct, cap, window = float(cfg["threshold_pct"]), int(cfg["cap_tokens"]), cfg.get("context_window")
        overhead = self._static_overhead_tokens()
        if _compaction.should_compact(
            signal, window, threshold_pct=pct, cap_tokens=cap, static_overhead=overhead,
        ):
            return True
        # Prior provider usage can predate a large new input, and a known main output
        # allowance can be larger than the nominal threshold margin. Give the existing
        # normal compaction policy a chance before the final prepared-request gate.
        messages, tools = prepared if prepared is not None else (
            self._outbound_messages(), self._outbound_tools(),
        )
        extra, _line = _call_params_module().call_params(
            provider=self.model, max_tokens=self.model_max_tokens,
            reasoning_effort=self.model_reasoning_effort,
        )
        try:
            self._check_outbound_context(
                messages, tools, context_window=window, threshold_pct=pct,
                settings={**(self.model_settings or {}), **extra},
            )
        except _compaction.SummaryFailure as failure:
            if failure.code != "outbound_context_limit":
                raise
            # The original work-room judgement still prevents impossible tiny-window
            # thrashing. This estimate does not replace the later captioned snapshot.
            due = _compaction.should_compact(
                _compaction.trigger_tokens(window, threshold_pct=pct, cap_tokens=cap),
                window, threshold_pct=pct, cap_tokens=cap, static_overhead=overhead,
            )
            if due:
                self._last_context_tokens_source = "estimate"
            return due
        return False

    def _compaction_file_resolver(self, path: str) -> Path:
        """Use the actual registered file reader, not shell cwd or a guessed workspace.

        Both built-in file families expose their root/containment closure. Missing or
        custom readers without that contract leave current file facts unknown.
        """
        for name in ("read_file", "read_file_lines"):
            spec = self.registry.get(name)
            resolver = getattr(spec.func, "__coworker_file_resolver__", None) if spec else None
            if callable(resolver):
                try:
                    self.check_runtime()
                    decision = self.permissions.evaluate(name, {"path": path}, spec.metadata)
                except Exception:
                    raise PermissionError("session file authorization unavailable") from None
                if decision.allowed is not True:
                    raise PermissionError("session file access is not currently allowed")
                return resolver(path)
        raise PermissionError("session file resolver unavailable")

    def _check_outbound_context(
        self, messages: list[dict[str, Any]], tools: Optional[list[dict]], *,
        context_window: Optional[int], threshold_pct: float,
        settings: dict[str, Any],
        finish_reason: Optional[str] = None,
        model: Optional[str] = None,
    ) -> dict[str, Any]:
        """Check prepared input plus known main output or configured window margin.

        A summary's output limit is not the main model's output allowance.
        Unknown provider-default output remains unknown; estimates are not usage.
        """
        count = _compaction.estimate_tokens(messages)
        if tools:
            count += _compaction.estimate_tokens(tools)
        main_window = int(context_window or _compaction.DEFAULT_CONTEXT_WINDOW)
        margin = main_window - int(threshold_pct * main_window)
        template_reserve = 0
        if (model or self.model).startswith("ollama:"):
            from .providers.matrix import OLLAMA_OUTPUT_RESERVE, ollama_output_reserve_for
            from .providers.ollama_provider import OLLAMA_TEMPLATE_RESERVE, ollama_output_limit
            from .tools.ollama_setup import model_param_profile

            target_ollama = model or self.model
            output = ollama_output_limit(target_ollama, settings, tools=tools)
            known_output = output is not None
            profile = model_param_profile(target_ollama)
            default_reserve = (
                ollama_output_reserve_for(target_ollama)
                if profile and profile.get("tier") == "forge"
                else OLLAMA_OUTPUT_RESERVE
            )
            reserve = max(margin, output or default_reserve)
            template_reserve = OLLAMA_TEMPLATE_RESERVE
        else:
            explicit = [settings.get(key) for key in
                        ("max_tokens", "max_completion_tokens", "max_output_tokens")]
            limits = [value for value in explicit if type(value) is int and value > 0]
            known_output = bool(limits)
            reserve = max([margin, *limits])
        if count + reserve + template_reserve > main_window:
            raise _compaction.SummaryFailure(
                "outbound_context_limit", finish_reason=finish_reason,
            )
        return {"outbound_estimate": count, "context_limit": main_window,
                "generation_reserve": reserve, "output_limit_known": known_output}

    def _check_compaction_outbound(
        self, candidate: _compaction.CompactionState, *,
        context_window: Optional[int], threshold_pct: float,
    ) -> dict[str, Any]:
        projected = self._outbound_messages(compaction_state=candidate)
        tools = self._outbound_tools()
        extra, _line = _call_params_module().call_params(
            provider=self.model, max_tokens=self.model_max_tokens,
            reasoning_effort=self.model_reasoning_effort,
        )
        return self._check_outbound_context(
            projected, tools, context_window=context_window, threshold_pct=threshold_pct,
            settings={**(self.model_settings or {}), **extra},
            finish_reason=candidate.summary_finish_reason,
        )

    async def _compact_now(self, *, force: bool = False) -> Optional[str]:
        """Run the compaction policy. Callers gate on `_compaction_due()` (or `force`,
        the overflow path). Returns the user-facing notice text when the outbound view
        changed, else None. Failure policy per spec: retry once (both modes); attended →
        Retry / Trim prompt; unattended → auto-trim and continue (never park a run on
        bookkeeping)."""
        if self._cancel.is_set():
            return None
        cfg = self._compaction_config()
        pct = float(cfg["threshold_pct"])
        cap = int(cfg["cap_tokens"])
        window = cfg.get("context_window")
        trigger = _compaction.trigger_tokens(
            window, threshold_pct=pct, cap_tokens=cap
        )
        # The tail budget leaves room for the compacted block's own footprint (summary +
        # user messages + working state + recent files) — else small-window models
        # overflow right after compacting (see compaction.recent_budget).
        keep = _compaction.recent_budget(trigger)
        model = str(cfg.get("model") or "") or self.model
        summary_limit = _compaction.SUMMARY_MAX_TOKENS
        summary_window = window
        if model != self.model:
            from .providers.matrix import context_budget_for

            summary_window = (cfg.get("context_window_overrides") or {}).get(model) or (
                context_budget_for(model)
            )
        summary_window = int(summary_window or _compaction.DEFAULT_CONTEXT_WINDOW)
        attempt_count = 0
        failure_code = "summary_failed"
        draft: Optional[_compaction.SummaryDraft] = None

        def _record_attempt(status: str, code: str, reason: Optional[str], **context: Any) -> None:
            if self.audit_sink is None:
                return
            try:
                self.audit_sink({
                    **self.audit_context, "tool": "", "stage": "compaction_summary",
                    "status": status, "reason": code,
                    "arguments": {"summary_attempt": {
                        "attempt": attempt_count, "output_limit": summary_limit,
                        "keep_budget": keep, "reason_code": code,
                        "finish_reason": reason,
                        "mode": "draft_continuation" if draft is not None else "fresh_summary",
                        "frozen_boundary": draft.boundary_index if draft is not None else None,
                        **context,
                    }},
                })
            except Exception:  # diagnostics must not change compaction policy
                pass

        def _summary_checkpoint():
            messages = self.messages
            if self._work_judgment_mode is not None:
                messages = _compaction.strip_consumed_tool_results(
                    messages, active_user_message=self._tool_evidence_user,
                    only_tools=_TURN_SCOPED_JUDGMENT_TOOLS, preserve_slots=True,
                )
            return messages, self.compaction_state

        def _build() -> Optional[_compaction.CompactionState]:
            if self._cancel.is_set():
                return None
            messages, prior = _summary_checkpoint()
            self._last_compaction_enrichment = dict(
                self.harness_hooks.compaction.enrich_compaction_context(
                    messages=messages, kdna_active=self.kdna_active, prior=prior
                )
                or {}
            )
            return _compaction.build_state(
                messages,
                provider=self.provider,
                model=model,
                keep_tokens=keep,
                prior=prior,
                file_resolver=self._compaction_file_resolver,
                max_tokens=summary_limit,
                context_window=summary_window,
                is_cancelled=self._cancel.is_set,
                draft=draft,
                current_checkpoint_getter=_summary_checkpoint,
            )

        async def _build_once() -> Optional[_compaction.CompactionState]:
            # The summarizer is its own metered call path: tag it explicitly so the
            # ledger shows "compaction", not the surrounding turn's purpose.
            nonlocal attempt_count, failure_code, draft, keep
            incoming_draft = draft
            attempt_count += 1
            try:
                with _usage.use_scope(self._usage_scope(purpose=_usage.PURPOSE_COMPACTION)):
                    candidate = await asyncio.to_thread(_build)
                if self._cancel.is_set():
                    return None
                context = (self._check_compaction_outbound(
                    candidate, context_window=window, threshold_pct=pct,
                )
                           if candidate is not None
                           else {})
                if incoming_draft is not None:
                    _compaction.check_draft_checkpoint(incoming_draft, self.messages, self.compaction_state)
                if candidate is not None:
                    _record_attempt("generated", "summary_generated", candidate.summary_finish_reason, **context)
                    # The diagnostic callback is synchronous but may touch live
                    # state. Recheck it before clearing the draft or publishing.
                    if incoming_draft is not None:
                        _compaction.check_draft_checkpoint(incoming_draft, self.messages, self.compaction_state)
            except Exception as exc:
                known = isinstance(exc, _compaction.SummaryFailure)
                failure_code = exc.code if known else "summary_failed"
                _record_attempt("cancelled" if failure_code == "cancelled" else "failed",
                                failure_code, exc.finish_reason if known else None)
                # Only the initial automatic BASE length may seed one continuation.
                # A failed continuation is discarded before an attended Retry.
                draft = (exc._draft if known and attempt_count == 1
                         and failure_code == "output_limit" else None)
                if incoming_draft is not None:
                    keep = _compaction.recent_budget(trigger, summary_tokens=summary_limit)
                raise
            draft = None
            return candidate

        state: Optional[_compaction.CompactionState] = None
        failed = False
        # **W30（第 78 回合）· "压缩前"这一格接上事件层**：位置在**摘要调用之前**——
        # 与既有 `EventType.COMPACTING`（surface 上那个瞬态信号）同一刻，**只补位置**。
        await self._emit_hook(
            "pre_compact",
            {"trigger": trigger, "keep_tokens": keep, "model": model, "forced": bool(force)},
        )
        for _attempt in range(2):  # first try + the unconditional single retry
            if self._cancel.is_set():
                return None
            try:
                state = await _build_once()
                failed = False
                break
            except Exception:
                failed = True
                if self._cancel.is_set():
                    return None
                if _attempt == 0 and failure_code == "output_limit":
                    summary_limit = _compaction.SUMMARY_RETRY_MAX_TOKENS
                    # A continuation retains the first selected span and tail. Its
                    # larger summary still faces the unchanged actual outbound gate.
                    if draft is None:
                        keep = _compaction.recent_budget(trigger, summary_tokens=summary_limit)
        if self._cancel.is_set():
            return None
        if failed and self.question_asker is not None and self.is_attended and self.is_attended():
            while True:
                answer = await self._interruptible(
                    self.question_asker(
                        {
                            # WF-31/R3 (V's run 20260925T062535Z-2b8732e0): this prompt is read by
                            # the person, so it is human language first; the subsystem wording
                            # ("context compaction") stays as the detail, not as the headline.
                            "question": (
                                "这段对话太长了，压缩历史时没能成功。要不要再试一次？"
                                + ({
                                    "output_limit": "摘要达到了本次输出上限，旧历史仍保留。",
                                    "empty_summary": "模型没有返回摘要，旧历史仍保留。",
                                    "summary_context_limit": "摘要请求超出上下文预算，旧历史仍保留。",
                                    "outbound_context_limit": "新摘要没有留下足够的继续工作空间，旧历史仍保留。",
                                }.get(failure_code, ""))
                                + "（技术细节：context compaction failed — the summarizer could not "
                                "condense this session\'s history）"
                            ),
                            "options": ["再试一次", "删掉最早的 10%"],
                            "allow_text": False,
                            "header": "Compaction",
                        },
                        None,
                    ),
                    interrupted=None,
                )
                if self._cancel.is_set():
                    return None
                choice = answer.get("answer") if isinstance(answer, dict) else None
                if choice in ("删掉最早的 10%", "Trim"):
                    break
                if choice not in ("再试一次", "Retry"):
                    # An absent/cancelled/invalid response never authorizes destructive
                    # compaction. Unattended failure keeps its existing auto-trim policy.
                    return None
                try:
                    state = await _build_once()
                    failed = False
                    break
                except Exception:
                    if self._cancel.is_set():
                        return None
                    continue
        if self._cancel.is_set():
            return None
        if state is not None:
            self.compaction_state = state
            self._last_context_tokens = None  # stale once the outbound view shrank
            self._notify_compaction(state)
            # **"压缩后"（摘要那一支）**：新状态已经落定、旁挂的观察者也已通知 ⇒ 才播事件。
            await self._emit_hook(
                "post_compact",
                {"mode": "summary", "trigger": trigger, "keep_tokens": keep},
            )
            return "Context compacted — earlier turns were summarized"
        if failed or force:
            trimmed = _compaction.trim_state(
                self.messages, prior=self.compaction_state,
                file_resolver=self._compaction_file_resolver,
            )
            if self._cancel.is_set():
                return None
            if trimmed is not None:
                try:
                    self._check_compaction_outbound(
                        trimmed, context_window=window, threshold_pct=pct,
                    )
                except _compaction.SummaryFailure:
                    self._audit_turn_event(
                        stage="compaction_trim", status="refused", reason="outbound_context_limit",
                    )
                    return None
                self.compaction_state = trimmed
                self._last_context_tokens = None
                self._notify_compaction(trimmed)
                # **"压缩后"（降级成裁剪那一支）**：同样只在**真的改了 outbound 视图**之后播。
                await self._emit_hook(
                    "post_compact",
                    {"mode": "trim", "trigger": trigger, "keep_tokens": keep},
                )
                return "Context trimmed — oldest turns dropped (summary unavailable)"
        return None

    def _notify_compaction(self, state: _compaction.CompactionState) -> None:
        """Best-effort observer ping — persisting the working state into long-lived
        memory must never break (or slow) the turn."""
        observer = self.compaction_observer
        if observer is None:
            return
        try:
            observer(state)
        except Exception:
            pass  # bookkeeping; the compaction itself already succeeded

    # -- helpers ----------------------------------------------------------------
    def _tool_directory_registry_key(self) -> str:
        """Schema/namespace changes invalidate the catalog, not connection rebinding."""
        from .tools.tool_directory import namespace_of

        return json.dumps(
            [(namespace_of(spec), spec.schema) for spec in self.registry._tools.values()],
            ensure_ascii=False, sort_keys=True,
        )

    def _refresh_tool_directory(self, *, force: bool = False) -> None:
        """Project the current pool without rewriting the canonical transcript.

        Host tools can bind after construction and MCP changes at reserved turn
        boundaries. Rebuild the name list and its promised signatures together;
        an unchanged pool retains exactly the same provider instruction bytes.
        """
        if self.tool_loading != "codemode" or self._directory_registry_key is None:
            return
        registry_key = self._tool_directory_registry_key()
        if not force and registry_key == self._directory_registry_key:
            return
        from .tools.tool_directory import directory_text

        text, chosen = directory_text(list(self.registry._tools.values()))
        self._current_instructions = f"{self._directory_base_instructions or ''}\n\n{text}".strip()
        self._directory_chosen = tuple(chosen)
        self._directory_registry_key = registry_key

    def _preload_office_document_if_needed(self, *texts: str) -> bool:
        """Eagerly expose ``office_document`` on binary Office requests under deferred tool loading.

        Lightweight models under ``codemode``/``gateway`` frequently miss calling
        ``search_tools("office_document")`` for ``.docx``/``.xlsx``/``.pptx`` deliverables.
        Preloading into the monotonic session set ``_turn_tool_loads`` adds zero overhead on
        non-Office turns and preserves prompt prefix caching across the session.
        """
        loading = str(getattr(self, "tool_loading", "eager") or "eager").strip().lower()
        if loading not in {"codemode", "gateway"}:
            return False
        if "office_document" not in self.registry._tools:  # noqa: SLF001
            return False
        if "office_document" in self._turn_tool_loads:
            return False
        from .tools.tool_directory import RESIDENT_TOOLS, prompt_requests_office_document

        if "office_document" in RESIDENT_TOOLS or "office_document" in self._directory_chosen:
            return False
        if not any(prompt_requests_office_document(text) for text in texts if text):
            return False
        self._turn_tool_loads.add("office_document")
        return True

    def outbound_tools(self) -> Optional[list[dict]]:
        """**发给模型的工具表**（W32 第 86 回合）。

        * `tool_loading == "eager"`（**默认**）⇒ **逐字**就是今天那一份：`registry.schemas()`；
        * `tool_loading == "codemode"` ⇒ **已注册常驻工具的完整签名 ＋ `search_tools`（永远可调）
          ＋ 本轮已搜出来的那些签名的完整定义**。**工具池一件不删**（池还是 94 件，只是"何时装载"变了）。
        """

        self._refresh_tool_directory()
        loading = str(getattr(self, "tool_loading", "eager") or "eager")
        gateway_on = self._gateway_enabled()

        def _append_gateway_schemas(base: list[dict]) -> list[dict]:
            from .capability_gateway import gateway_tool_specs

            combined = list(base)
            combined.extend(spec.schema for spec in gateway_tool_specs(self._build_capability_gateway()))
            seen_gw: set[str] = set()
            deduped: list[dict] = []
            for schema in combined:
                nm = str(schema.get("function", {}).get("name") or "")
                if not nm or nm in seen_gw:
                    continue
                seen_gw.add(nm)
                deduped.append(schema)
            return deduped

        if loading.strip().lower() == "gateway" and gateway_on:
            from .tools.tool_directory import GATEWAY_RESIDENT_TOOLS

            loaded = set(getattr(self, "_turn_tool_loads", set()) or set())
            wanted = set(GATEWAY_RESIDENT_TOOLS) | loaded
            if self.tool_spill_root is not None:
                wanted.add("read_tool_output")
            schemas = [s.schema for s in self.registry._tools.values() if s.name in wanted]  # noqa: SLF001
            unique = _append_gateway_schemas(schemas)
            if unique and bool(getattr(self, "stable_prefix", False)):
                from .cache_policy import canonical_tools

                unique = canonical_tools(unique) or []
            return unique or None

        if loading != "codemode":
            # **W40（第 104 回合）**：开了"稳定前缀"就按名字字母序发（顺序稳定 ⇒ 前缀字节稳定）；
            # **没开 ⇒ 与今天逐字相同**（注册顺序）。
            schemas = self.registry.schemas() or None
            if gateway_on:
                schemas = _append_gateway_schemas(list(schemas or [])) or None
            if schemas and bool(getattr(self, "stable_prefix", False)):
                from .cache_policy import canonical_tools

                schemas = canonical_tools(schemas) or None
            return schemas
        from .tools.tool_directory import RESIDENT_TOOLS, directory_tools

        loaded = set(getattr(self, "_turn_tool_loads", set()) or set())
        search_specs, _ = directory_tools(self.registry, loaded)
        # `search_tools` 自己也要能被调：把它注册进**这一次的**列表里（只影响发出的表，不进工具池）。
        from .tools.registry import _schema_for

        # **W32 第 106 回合**：把**目录宣称过的**那些名字也并进来 —— 目录说"这一轮给了完整签名"，
        # 就必须真的给（否则模型读到的是假称，规则 (b) 也成了空转）。
        wanted = set(RESIDENT_TOOLS) | loaded | set(self._directory_chosen)
        # Offloaded results require this reader, including after a cold rebuild.
        # The registry filter below declares it only when it actually exists.
        if self.tool_spill_root is not None:
            wanted.add("read_tool_output")
        schemas = [s.schema for s in self.registry._tools.values() if s.name in wanted]  # noqa: SLF001
        schemas.extend(_schema_for(fn) for fn in search_specs)
        if gateway_on:
            schemas = _append_gateway_schemas(schemas)
        # 去重（重复注册会 400）：按 `function.name` 保留第一条。
        seen: set[str] = set()
        unique: list[dict] = []
        for schema in schemas:
            name = str(schema.get("function", {}).get("name") or "")
            if not name or name in seen:
                continue
            seen.add(name)
            unique.append(schema)
        if unique and bool(getattr(self, "stable_prefix", False)):
            from .cache_policy import canonical_tools

            unique = canonical_tools(unique) or []
        return unique or None

    def _outbound_tools(self) -> Optional[list[dict]]:
        """`_astream` 用的那个入口（保持一个名字，方便 test/探针两边都用同一处）。"""

        if self._decision_draft is not None:
            return None
        review = self._work_artifact_review
        if review is None:
            return self.outbound_tools()
        if review.finishing:
            return None
        # The normal lazy catalog can omit both. Only expose the existing registered
        # contracts this follow-up can execute through the regular permission path.
        specs = [self.registry.get(name) for name in ("replace_in_file", "ask_user")]
        return [spec.schema for spec in specs if spec is not None] or None

    def _extra_tool_spec(self, name: str) -> Any:
        """**`codemode` 档下"不进池、但本会话可调"的那一件**（今天只有 `search_tools`）——第 88 回合。

        为什么需要它：`codemode` 档把 `search_tools` **写进发给模型的表**，但**授权**与**执行**
        两条路都只看 `registry` ⇒ 模型一调就是 `unknown tool`：**"声明了但没接线"**
        （与第 75／76／77 件同一形状）。这就是那一条接线。

        **它不进池是刻意的**：池是**能力池**（94 件，一件不删）；搜索是**装载机制**、不是一件能力
        ⇒ 放进池会让 `registry.schemas()` 从 94 变 95，也会在 `eager` 档改变今天那张表。
        `eager` 档（默认）**直接返回 None** ⇒ 行为逐字不变。
        """

        if str(name) in ("search_capabilities", "describe_capability") and self._gateway_enabled():
            from .capability_gateway import gateway_tool_spec

            return gateway_tool_spec(str(name), self._build_capability_gateway())
        if str(getattr(self, "tool_loading", "eager") or "eager") != "codemode":
            return None
        if str(name) != "search_tools":
            return None
        from .tools.tool_directory import search_tool_spec

        return search_tool_spec(self.registry, self._turn_tool_loads)

    def _spec_for(self, name: str) -> Any:
        """工具名 ⇒ `ToolSpec`（**池里没有时看一眼本档的额外件**）——第 88 回合。

        把"池 ＋ 本档额外件"收敛成**唯一一个查找点**：授权、mangled 判定、外发标记、并发判级
        原本各写一次 `self.registry.get(...)`，而在 `codemode` 档 `search_tools` 不在池里
        ⇒ 那几处都会把它当"未知工具"（模型一调就 `unknown tool`）。
        """

        spec = self.registry.get(name)
        if spec is not None:
            return spec
        return self._extra_tool_spec(name)

    # -- W36（第 95 回合）：资源型硬闸 ＋ 每步落盘 ＋ 结构化退出 ---------------- #
    def _start_budget(self) -> None:
        """**一轮开一次账**（`_loop` 入口调用一次）。成本价目表优先用用户配置、其次内置主流参考价表；
        未命中时 `cost_known=False` 并由 `turn_token_limit` 兜底。会话累计成本跨轮保留。"""

        if self._budget_started:
            return
        self._budget_started = True
        # **第 203 件**：**"每轮最多跑一次项目级检查"**的账在这一轮开头清零（硬上限）。
        self._project_checked_this_turn = False
        self._session_cost_usd = self._budget.sync_session_cost(self._session_cost_usd)
        effective_lead = (
            self._dual_router.config.resolve_lead(self.model)
            if self._dual_router.config.enabled
            else self.model
        )
        self._budget.price = _price_for(effective_lead)
        self._budget.start()
        self._step_trace.append({
            "kind": "turn_start", "model": self.model,
            "limits": self._budget.detail()["limits"],
        })

    def _limit_notice(self, code: str, detail: dict[str, Any]) -> str:
        """各类资源硬闸各自一句**人话**（与既有三层停手同一通道：`notice`，均支持调整上限后重试继续）。"""

        if code == "wall_time_exceeded":
            return (f"这一轮已经跑了 {detail.get('elapsed_seconds')} 秒、超过墙钟上限 "
                    f"{detail.get('limit_seconds')} 秒：先停下，把进度和下一步交给你（可继续重试）。")
        if code == "cost_limit_exceeded":
            return (f"这一轮的开销已经到了 ${detail.get('cost_usd')}、超过单轮成本上限 "
                    f"${detail.get('limit_usd')}：先停下，把进度和下一步交给你（可调高上限后继续重试）。")
        if code == "session_cost_limit_exceeded":
            return (f"本会话累计开销已经到了 ${detail.get('session_cost_usd')}、超过会话成本上限 "
                    f"${detail.get('limit_usd')}：先停下，把进度和下一步交给你（可调高会话上限后继续重试）。")
        if code == "token_limit_exceeded":
            return (f"当前模型未命中价目表，这一轮已消耗 {detail.get('total_tokens')} tokens、超过兜底上限 "
                    f"{detail.get('limit_tokens')} tokens：先停下，把进度和下一步交给你（可配置价目表或调高上限后继续重试）。")
        if code == "step_limit_exceeded":
            return (f"这一轮已经走了 {detail.get('steps')} 步、到步数上限 "
                    f"{detail.get('limit')}：先停下，把进度和下一步交给你（可继续重试）。")
        return (f"连续 {detail.get('consecutive')} 次工具调用格式不对（上限 "
                f"{detail.get('limit')}）：先停下，把进度和下一步交给你。")

    def _structured_exit(self, code: str, detail: dict[str, Any], *, steps: int = 0) -> dict[str, Any]:
        """**退出是一等公民**：一条 `role="exit"` 的记录（含稳定 `stop_code` ＋ 运行读数）。

        它**进本会话的记录**（像 `notice` 一样），**不进 provider 那一份**
        （`_outbound_messages` 把 `role="exit"` 丢掉）—— 所以它既是可回放的证据，也不打扰模型。
        """

        record: dict[str, Any] = {
            "role": "exit",
            "stop_code": code,
            "steps": steps,
            "reason": detail,
            "runtime": self._budget.detail(),
            "ts": time.time(),
        }
        if self.turn_limits_tightened:
            record["tightened"] = self.turn_limits_tightened[-1]
        self.messages.append(record)
        self._step_trace.append({"kind": "exit", **record})
        return record

    def _guard_target(self, tool_call: ToolCall) -> Optional[tuple[Any, str, str, list[str]]]:
        """**W42**：这条调用要不要过编辑账？返回 `(guard, 工具名, 首个绝对路径, 全部绝对路径)` 或 `None`。

        **没开档 ⇒ 直接 `None`**（行为与今天逐字相同）；读／写之外的工具有 `path` 也不管。
        **第 111 回合补账**：`apply_patch`／`apply_unified_diff` 是**多文件**形态 ——
        路径从**补丁正文**里抽（`+++ b/x` 与 `*** Update File: x`），**逐个都要过账**。
        """

        guard = getattr(self, "edit_guard", None)
        if guard is None:
            return None
        name = str(tool_call.name or "")
        if name not in (*_READ_TOOL_NAMES, *_EDIT_TOOL_NAMES):
            return None
        root = getattr(self.permissions, "workspace_root", None)
        args = tool_call.arguments or {}
        raws: list[str] = []
        single = args.get("path")
        if isinstance(single, str) and single.strip():
            raws.append(single.strip())
        elif name in ("apply_patch", "apply_unified_diff"):
            from .tools.edit_guard import paths_in_patch

            raws.extend(paths_in_patch(str(args.get("patch") or args.get("diff") or "")))
        if not raws:
            return None
        resolved: list[str] = []
        for raw in raws:
            path = Path(raw)
            if not path.is_absolute():
                if root is None:
                    return None
                path = Path(root) / path
            if str(path) not in resolved:
                resolved.append(str(path))
        return guard, name, resolved[0], resolved

    def _edit_guard_refusal(
        self, tool_call: ToolCall, *, sibling_read_paths: "frozenset[str] | set[str]" = frozenset()
    ) -> Optional[dict[str, Any]]:
        """**W42 编辑账的判定**：`None` ＝ 放行；否则**一条结构化拒绝**（`error` 就是逐字文案）。

        **W42b（第 128 回合，指挥裁定）**：**同一份判据现在用在两处**——
        ① **授权前**（`_handle_bound_tool_calls`）：让"注定被拒的写"**直接以一条可自恢复的错误回给模型**，
           **不弹审批、不占人的注意力**（无人场景因此不会卡在"等一个注定要失败的写"）；
        ② **执行前**（`_execute_bound_sync`，第二道）：授权之后文件又变了的话，这里再挡一次。
        **判据与文案一个字没动**（`refuse: … read it first …`）；这里也**只拒绝不判决**——
        **红线类动作（外发／解密凭据／致命三件套）不在这条闸覆盖的工具集里** ⇒ 照旧走审批。
        """
        guarded = self._guard_target(tool_call)
        if guarded is None:
            return None
        _guard, name, _first, guard_paths = guarded
        if name not in _EDIT_TOOL_NAMES:
            return None
        for guard_path in guard_paths:
            # **同一批里已经有一条对该路径的读** ⇒ 这里**不拦**：读在本仓**先于写**执行
            # （低风险的读先并发跑完，再按顺序跑写）⇒ 执行前那一道会看到快照。
            # （否则"同一条 assistant turn 里先读再写"会被误拒——那是合法写法。）
            if guard_path in sibling_read_paths:
                continue
            refusal = _guard.check(guard_path)
            if refusal is None:
                continue
            if name == "replace_in_file":
                hint = _guard.conflict_hint(
                    guard_path, needle=str((tool_call.arguments or {}).get("old") or "")
                )
                if hint:
                    refusal = {**refusal, **hint}
            self._audit_turn_event(
                stage="edit_guard_refused",
                status="denied",
                reason=f"{refusal.get('reason')}: {guard_path}",
            )
            return refusal
        return None

    def _guard_refused_tool(self, tool_call: ToolCall, refusal: dict[str, Any]) -> Event:
        """Record a preflight refusal and the next action for the model."""
        reason = str(refusal.get("error") or refusal.get("reason") or "tool preflight refused the call")
        self.messages.append(_tool_error_message(tool_call, reason, status="refused"))
        return Event(
            EventType.TOOL_FINISHED,
            {
                "tool_call_id": tool_call.id,
                "name": tool_call.name,
                "status": "refused",
                "reason": str(refusal.get("reason") or "edit_guard_refused"),
            },
        )

    def _audit_turn_event(self, *, stage: str, status: str, reason: str) -> None:
        """**回合级审计行**（不属于某一次工具调用）：与 `_audit_review_breaker` 同形（`tool: ""`）。

        第 100 回合用它记"不健康自动收紧"（`turn_limits_tightened`）——**收紧也要留痕**。
        """

        if self.audit_sink is None:
            return
        try:
            self.audit_sink({
                **self.audit_context,
                "tool": "", "arguments": {}, "stage": stage, "status": status,
                "reason": str(reason)[:400],
            })
        except Exception:  # noqa: BLE001 — 记账永远不许弄坏一轮
            pass

    def _audit_model_source(self, turn: Optional[AssistantTurn]) -> None:
        # Existing structured audit only: no body, reasoning, provider errors or
        # new request parameters. This observation never decides turn completion.
        if self.audit_sink is None:
            return
        try:
            source = (
                turn.model_source.as_dict()
                if turn is not None and turn.model_source is not None else None
            )
            reason = turn.finish_reason if turn is not None else None
            terminal = {
                "finish_reason": (
                    reason if isinstance(reason, str)
                    and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", reason) else None
                ),
                "finish_reason_present": reason is not None,
                "terminal_turn_received": turn is not None,
                # No consumed terminal turn means unknown, not zero tools. These
                # are adapter-normalized calls, not a count of raw SDK frames.
                "structured_tool_count": len(turn.tool_calls) if turn is not None else None,
                "call_id": source.get("call_id") if source is not None else None,
            }
            self.audit_sink({
                **self.audit_context, "tool": "",
                "arguments": {"model_source": source, "terminal": terminal},
                "stage": "model_response_source",
                "status": source["status"] if source is not None else "unavailable",
                "reason": "Provider-declared metadata; not model identity or task completion.",
            })
        except Exception:  # noqa: BLE001 — diagnostics never break a model call
            pass

    def _note_context_feed(self, real_prompt_tokens: int) -> None:
        """**930 交付完整性（J2 归因 §7-1）· 出站上下文自证**：`真 usage` vs `我们的估算`。

        判据与理由见 `CONTEXT_FEED_MIN_RATIO` / `CONTEXT_FEED_MIN_ESTIMATE_TOKENS` 的注释。
        **只增观测**：出站内容一个字节不动 —— notice 是 display-only（`_outbound_messages`
        把 `role="notice"` 整条丢掉），审计只写比例与条数、**不写正文**。
        **同一轮只报一次**（`_context_feed_reported`）＋**相同形状只报一次**
        （`_context_feed_shapes`：`(比例档, 出站条数)`，跨轮累积）⇒ 不刷屏。
        """
        if self._context_feed_reported:
            return
        try:
            # 量**真的发出去的那一份**（`_astream` 落下的引用）；没有就退回现算一遍。
            outbound = self._last_outbound_messages
            if outbound is None:
                outbound = self._outbound_messages()
            estimate = _compaction.estimate_tokens(outbound)
        except Exception:  # noqa: BLE001 — 记账永远不许弄坏一轮
            logger.exception("estimating the outbound prompt failed")
            return
        if estimate < CONTEXT_FEED_MIN_ESTIMATE_TOKENS or real_prompt_tokens <= 0:
            return
        ratio = real_prompt_tokens / estimate
        if ratio >= CONTEXT_FEED_MIN_RATIO:
            return
        self._context_feed_reported = True          # 这一轮已经报过 ⇒ 后面的调用不再进这里
        shape = (int(ratio * 10), len(outbound))    # 形状＝比例档 ＋ 出站条数
        if shape in self._context_feed_shapes:      # 相同形状去重（跨轮累积）
            return
        self._context_feed_shapes.add(shape)
        detail = (
            f"real_prompt_tokens={int(real_prompt_tokens)} "
            f"estimated_prompt_tokens={int(estimate)} ratio={ratio:.3f} "
            f"outbound_messages={len(outbound)}"
        )
        logger.warning("outbound context feed mismatch: %s", detail)
        self._audit_turn_event(
            stage="context_feed_mismatch", status="warn", reason=detail,
        )
        self._append_notice(
            "context_feed_mismatch",
            f"本次出站消息估算约 {int(estimate)} token，供应商记录的请求用量约 "
            f"{int(real_prompt_tokens)} token（出站 {len(outbound)} 条消息）："
            "两种计量差距较大，请核对请求链路及回答。",
        )

    def _step_record(self, *, step: int, turn: Any, tool_names: list[str]) -> None:
        """**每步落盘**（一行一条）：这一步看见了什么、调了什么、账走到哪。"""

        if not self._step_trace.enabled:
            return
        usage = getattr(turn, "usage", None)
        self._step_trace.append({
            "kind": "step", "step": step, "model": self.model,
            "tool_calls": list(tool_names),
            "usage": (usage.as_dict() if usage is not None else None),
            "runtime": self._budget.detail(),
        })

    def _tool_result_message(
        self, tool_call: ToolCall, result: Any, *, status: str = "ok", public_preview: bool = False,
    ) -> dict[str, Any]:
        """**工具结果 ⇒ 进上下文的那条 `role:tool` 消息**（W33 第 94 回合在这里包一层外溢）。

        * **默认（`tool_spill_root is None`）**：逐字就是 `_tool_result_message(...)` 今天那份；
        * **开了外溢**：结果超过 `TOOL_OUTPUT_MAX_CHARS` ⇒ 落盘、进上下文提供定位符与取回指引；
          已成功执行的内建公开网页工具可以附有界预览。
          **落盘失败 ⇒ 原样返回原文**（内容永不丢）。
        """

        message = _tool_result_message(tool_call, result, status=status)
        # **W38 第一步（第 99 回合）**：**编辑后诊断块**先加（它属于"这次编辑的结果"），
        # **外溢（W33）后加** —— 顺序是刻意的：诊断块本身很短（几行），
        # 而它挂在的**工具结果**如果很长，仍然应该走外溢那条路（先加诊断再整体判要不要落盘）。
        if (self.edit_diagnostics or self.edit_diagnostics_project_check) and status == "ok":
            workspace = getattr(self.permissions, "workspace_root", None)
            diag = self.tool_hooks.post_edit_diagnostics(
                content=str(message.get("content") or ""),
                tool_name=tool_call.name,
                arguments=tool_call.arguments or {},
                workspace=workspace,
                enabled=self.edit_diagnostics,
                project_check_enabled=self.edit_diagnostics_project_check,
                project_checked_this_turn=self._project_checked_this_turn,
            )
            message["content"] = diag.content
            if diag.file_trace is not None:
                trace = diag.file_trace
                message["_diagnostics"] = trace
                self._audit(
                    tool_call, stage="edit_diagnostics", status="ok",
                    reason=(f"{trace['errors']} error(s) in {trace['file']}"
                            f"; block {trace['block_tokens']} tokens"
                            + (f"; {trace['reason']}" if trace.get("reason") else "")
                            + ("; TIMED OUT" if trace.get("timed_out") else "")),
                )
            if diag.project_checked:
                self._project_checked_this_turn = True
            if diag.project_report is not None and diag.project_report.get("ran"):
                report = diag.project_report
                self._audit(
                    tool_call, stage="edit_diagnostics_project",
                    status=("ok" if report.get("ok") else "failed"),
                    reason=(f"project check exit={report.get('exit')}"
                            + ("; TIMED OUT" if report.get("timed_out") else "")
                            + f"; command={report.get('command_text', '')}"
                            + f"; block {len(diag.project_block)} chars"),
                )
        # Only the built-in shell closure can preserve an execution envelope. A
        # tool named run_shell, stdout JSON or read_tool_output cannot mint it.
        if tool_call.name == "run_shell":
            from .tools.shell import _SHELL_RECEIPT_PRODUCER

            spec = self.registry.get(tool_call.name)
            if (spec is not None and getattr(spec.func, "__coworker_shell_receipt_producer__", None)
                    is _SHELL_RECEIPT_PRODUCER):
                preserved = _compaction._preserve_shell_invocation(
                    tool_call.id, result, str(message.get("content") or ""),
                )
                if preserved is not None:
                    message["_host_shell_invocation"] = preserved
        # Retrieval and KDNA judgment loads already enforce strict byte budgets.
        # Spilling them hides the requested text / binding judgment standards behind a locator.
        # Keep Unicode pages and loaded KDNA blocks inline; turn/context budgets apply separately.
        if tool_call.name in {"read_tool_output", "kdna_library_load", "kdna_library_search"} and status == "ok":
            return message
        original = str(message.get("content") or "")
        spill_outcome = self.harness_hooks.spill.process_tool_output(
            tool_name=tool_call.name,
            tool_call_id=tool_call.id,
            status=status,
            content=original,
            raw_result=result,
            spill_root=self.tool_spill_root,
            truncate_enabled=self.truncate_layer,
            public_preview=public_preview and status == "ok",
        )
        if spill_outcome is not None:
            meta = dict(spill_outcome.meta)
            if str(tool_call.name or "").strip().lower() in _NON_PRIVATE_TOOLS:
                loc = str(meta.get("locator") or "").strip()
                if loc:
                    self._non_private_spill_locators.add(loc)
            if spill_outcome.kind == "truncate":
                message["content"] = self._inline_spilled_result(
                    tool_call,
                    result,
                    spill_outcome.inline_content,
                    public_preview=public_preview and status == "ok",
                    truncated=(
                        meta["locator"],
                        spill_outcome.truncated_original
                        if spill_outcome.truncated_original is not None
                        else original,
                    ),
                )
                meta.update(tool_call_id=tool_call.id, inline_chars=len(message["content"]))
                message["_truncated"] = meta
                self._audit_turn_event(
                    stage="tool_result_truncated",
                    status="ok",
                    reason=(
                        f"{meta['lines']} lines / {meta['bytes']} bytes -> "
                        f"{meta['locator']}"
                    ),
                )
            else:
                message["content"] = self._inline_spilled_result(
                    tool_call,
                    result,
                    spill_outcome.inline_content,
                    public_preview=public_preview and status == "ok",
                )
                meta.update(tool_call_id=tool_call.id, inline_chars=len(message["content"]))
                message["_spill"] = meta
                self._audit(
                    tool_call,
                    stage="tool_result_spilled",
                    status="ok",
                    reason=f"{meta['total_chars']} chars -> {meta['locator']}",
                )
        return message

    def _inline_spilled_result(
        self, tool_call: ToolCall, result: Any, content: str, *, public_preview: bool,
        truncated: tuple[str, str] | None = None,
    ) -> str:
        evidence = self._spill_evidence_id_note(tool_call)
        if public_preview and self._work_artifact_review_enabled():
            from .tools.spill import TOOL_OUTPUT_MAX_CHARS, spill_note
            from .web.result_preview import public_web_result_preview

            spec = self.registry.get(tool_call.name)
            if spec is not None:
                note = (spill_note(*truncated) if truncated is not None else content) + evidence
                preview = public_web_result_preview(spec.func, result, TOOL_OUTPUT_MAX_CHARS - len(note))
                if preview:
                    return note + preview
        return content + evidence

    @staticmethod
    def _spill_evidence_id_note(tool_call: ToolCall) -> str:
        # The original call stays visible even when its result is offloaded.
        # A readback locator or a later retrieval call is not this execution ID.
        return ("\nOriginal evidence_call_id: " + json.dumps(str(tool_call.id))
                + "\nFor checks.evidence_ids use the original call ID; the spill locator only retrieves its result.")

    def _usage_scope(self, *, purpose: Optional[str] = None) -> _usage.CallScope:
        """Attribution for this engine's model calls. `audit_context` is stamped by
        `agent.build_engine` (session/agent/workspace) for managed engines; direct
        callers leave it empty and the call lands in the unscoped bucket, visibly."""
        context = getattr(self, "audit_context", None) or {}
        return _usage.CallScope(
            session_id=str(context.get("session_id") or ""),
            employee=str(
                getattr(self, "usage_employee", "")
                or getattr(self, "agent_name", "")
                or context.get("agent")
                or ""
            ),
            scope=str(getattr(self, "usage_scope_id", "") or context.get("workspace") or ""),
            purpose=str(purpose or getattr(self, "usage_purpose", "") or _usage.PURPOSE_MAIN),
        )

    async def _astream(self, *, model_override: Optional[str] = None):
        """Bridge the provider's blocking stream generator to the async loop via a
        thread + queue, so text deltas surface live without blocking the event loop."""
        if self._cancel.is_set():
            return
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        tools = self._outbound_tools()
        if self._decision_draft is None:
            await self._ensure_image_captions()
        if self._cancel.is_set():
            return
        messages = self._outbound_messages()
        # **930（J2 归因 §7-1）**：这一份**就是**发出去的那份 —— 留给"出站上下文自证"用
        # （`_note_context_feed` 拿到真 usage 之后量它，不再重算一遍）。只留引用，不改内容。
        model = str(model_override or self.model)
        settings = self.model_settings
        # **W41（第 105 回合）**：**输出上限与推理档位显式装配** —— 两项都默认"不显式发"（＝今天的行为），
        # 配了才发（上限夹在 [1,024, 64,000]；推理档位只在 provider 能力表说支持时才发）。
        # 同时留下**那一行真实输出**（验收 (a)：每次调用一行）。
        call_extra, self.last_call_params_line = _call_params_module().call_params(
            provider=model, max_tokens=self.model_max_tokens,
            reasoning_effort=self.model_reasoning_effort,
        )
        settings = {**(settings or {}), **call_extra}
        if self._decision_draft is not None or self._work_artifact_review is not None:
            inter = _call_params_module().intermediate_low_thinking_settings(provider=model)
            for key, value in inter.items():
                settings.setdefault(key, value)
        if self._decision_draft is not None and model.startswith("gemini:gemini-4-"):
            settings["_decision_review"] = True
            self.last_call_params_line += " decision_review=gemini_low_json"
        messages = self.provider_hooks.prepare_outbound_messages(
            model=model, messages=messages, tools=tools, settings=settings
        )
        cfg = self._compaction_config(model=model)
        try:
            budget = self._check_outbound_context(
                messages, tools, context_window=cfg.get("context_window"),
                threshold_pct=float(cfg["threshold_pct"]),
                settings=settings, model=model,
            )
        except _compaction.SummaryFailure:
            self._audit_turn_event(
                stage="model_call_refused", status="refused", reason="outbound_context_limit",
            )
            raise
        if model.startswith("ollama:"):
            settings["context_window"] = budget["context_limit"]
            settings["context_reserve"] = budget["generation_reserve"]
        self._last_outbound_messages = messages
        try:
            self._last_cache_audit = self.harness_hooks.cache_auditor.audit_request(
                model=model, tools=tools, messages=messages, stable_prefix=self.stable_prefix
            )
        except Exception:  # noqa: BLE001 — read-only cache audit must never fail a call
            self._last_cache_audit = None
        self._audit_turn_event(stage="model_call_params", status="ok",
                               reason=self.last_call_params_line)
        provider = self.provider
        # Captured here (async side) and re-applied inside the thread, so the
        # provider call is attributed on both sides of the thread boundary.
        scope_info = self._usage_scope()
        # Full canonical receipts supply the watch independently of stripping or
        # compaction. Snapshot this exact assembled list after its budget gate;
        # the thread installs only the safe observation, never SDK settings.
        state = self.compaction_state
        observation = _request_observation.prepare_request(
            canonical=self.messages, messages=messages, settings=settings,
            configuration={
                "strip_tool_results": cfg.get("strip_tool_results", True),
                "context_prune": self.context_prune,
                "context_window": cfg.get("context_window"),
                "threshold_pct": cfg.get("threshold_pct"),
                "summary_boundary": state.boundary_index if state is not None else None,
            },
            summary_text=state.summary_text if state is not None else None,
            working_state=state.working_state if state is not None else None,
            sink=self._request_observation_sink(),
        )
        # A new turn clears the engine flag while this producer may still be queued
        # or blocked in a provider. Its own stop latch must never be cleared.
        producer_stopped = threading.Event()
        stream_ref: list[Any] = [None]
        async_abort_notified = threading.Event()
        producer_abort_notified = threading.Event()
        stream_completed = False

        def _notify_abort(latch: threading.Event) -> None:
            if latch.is_set():
                return
            active_iter = stream_ref[0]
            if active_iter is None:
                return
            latch.set()
            try:
                self.provider_hooks.on_stream_abort(model=model, stream_iter=active_iter)
            except Exception:  # noqa: BLE001 — cleanup must not obscure cancellation
                pass

        def produce():
            cancel_tok = current_stream_cancel.set(
                lambda: producer_stopped.is_set() or self._cancel.is_set()
            )
            try:
                with _usage.use_scope(scope_info), _request_observation.use_prepared(observation):
                    # This thread may have waited in the executor queue after Stop.
                    if producer_stopped.is_set() or self._cancel.is_set():
                        return
                    stream_iter = provider.stream(
                        model=model, messages=messages, tools=tools, **settings
                    )
                    stream_ref[0] = stream_iter
                    if producer_stopped.is_set() or self._cancel.is_set():
                        _notify_abort(producer_abort_notified)
                        return
                    for chunk in stream_iter:
                        # User pressed Stop: drop the stream between chunks (reading the
                        # asyncio.Event's flag from a thread is safe; we only read).
                        if producer_stopped.is_set() or self._cancel.is_set():
                            _notify_abort(producer_abort_notified)
                            break
                        loop.call_soon_threadsafe(queue.put_nowait, ("chunk", chunk))
            except Exception as exc:  # surfaced to the awaiting consumer
                loop.call_soon_threadsafe(queue.put_nowait, ("error", exc))
            finally:
                if producer_stopped.is_set() or self._cancel.is_set():
                    _notify_abort(producer_abort_notified)
                current_stream_cancel.reset(cancel_tok)
                loop.call_soon_threadsafe(queue.put_nowait, ("done", None))

        try:
            loop.run_in_executor(None, produce)
            while True:
                # Race the queue against Stop so a stalled stream (no chunks arriving —
                # the pre-first-token wait, a wedged connection) can't hold the turn.
                get_task = asyncio.ensure_future(queue.get())
                cancel_task = asyncio.ensure_future(self._cancelled())
                done, _ = await asyncio.wait(
                    {get_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED
                )
                cancel_task.cancel()
                if get_task not in done:
                    get_task.cancel()
                    return  # interrupted — producer_stopped triggers abort cleanup
                kind, payload = get_task.result()
                if kind == "chunk":
                    yield payload
                elif kind == "error":
                    raise payload
                else:
                    stream_completed = True
                    return
        finally:
            producer_stopped.set()
            if not stream_completed:
                _notify_abort(async_abort_notified)

    def _request_observation_sink(self):
        if self.audit_sink is None:
            return None
        sink, context = self.audit_sink, dict(self.audit_context)

        def record(observation):
            sink({
                **context, "tool": "", "stage": "model_request_structure",
                "status": "observed", "arguments": {"observation": observation},
                "reason": "Request structure only; not HTTP delivery or model attention.",
            })

        return record

    async def _handle_tool_calls(
        self, tool_calls: list[ToolCall]
    ) -> AsyncIterator[Event]:
        try:
            async for event in self._handle_bound_tool_calls(tool_calls):
                yield event
        finally:
            for tool_call in tool_calls:
                self._discard_action_binding(tool_call)

    async def _handle_bound_tool_calls(
        self, tool_calls: list[ToolCall]
    ) -> AsyncIterator[Event]:
        """Run one assistant turn's tool calls: authorize all of them first (sequentially —
        approval prompts are interactive), then execute. Low-risk calls (reads, searches)
        run concurrently; everything else runs one at a time in call order."""
        cleared: list[ToolCall] = []
        includes_question = any(call.name == "ask_user" for call in tool_calls)
        # **W42b**：这一批里"被读到的路径"——读先于写执行，所以同一批的"先读再写"不算未读。
        sibling_read_paths: set[str] = set()
        for _tc in tool_calls:
            _g = self._guard_target(_tc)
            if _g is not None and _g[1] in _READ_TOOL_NAMES:
                sibling_read_paths.update(_g[3])
        for tool_call in tool_calls:
            if self._cancel.is_set():
                # Stopped: every remaining call still gets an answer (no orphans).
                yield self._interrupted_tool(tool_call)
                continue
            search_queries = self._search_queries(tool_call)
            research_refusal = self._public_research_refusal(tool_call, search_queries, includes_question)
            arguments = tool_call.arguments
            if research_refusal and research_refusal["reason"] == "public_research_sensitive_input":
                arguments = {}
            yield Event(
                EventType.TOOL_PROPOSED,
                {"tool_call_id": tool_call.id, "name": tool_call.name, "arguments": arguments},
            )
            self._audit(tool_call, stage="proposed", arguments=arguments)
            if research_refusal is not None:
                self._audit(tool_call, stage="public_research_refused", status="refused",
                            reason=research_refusal["reason"], arguments=arguments)
                yield self._guard_refused_tool(tool_call, research_refusal)
                continue
            if self._is_mangled(tool_call):
                yield self._mangled_tool(tool_call)
                continue
            # **W42b（第 128 回合，指挥裁定）· "校验拒绝"＝可自恢复的错误，不是审批**：
            # 判定放在**授权／出卡之前** —— 未读即改／外部改动这类**机械可判**的拒绝**直接回给模型**
            # （内容就是那句"先读再改"），**既不出卡、也不占人的注意力**；无人场景不会卡在等审批。
            # **只有红线类动作（外发／解密凭据／致命三件套）才升格为审批** —— 它们**不在这条闸的工具集里**，
            # 所以照旧走下面那条既有的授权链，一个字没动。
            guard_refusal = self._edit_guard_refusal(
                tool_call, sibling_read_paths=sibling_read_paths
            )
            if guard_refusal is not None:
                yield self._guard_refused_tool(tool_call, guard_refusal)
                continue
            # `request_directory` and `propose_plan` are interactive: the user decides
            # out-of-band and that decision IS the consent, so they skip the
            # permission/registry path.
            if tool_call.name == "request_directory":
                async for event in self._handle_directory_request(tool_call):
                    yield event
                continue
            if tool_call.name == "propose_plan":
                async for event in self._handle_plan_proposal(tool_call):
                    yield event
                continue
            if tool_call.name == "ask_user":
                async for event in self._handle_ask_user(tool_call):
                    yield event
                continue
            allowed = False
            async for item in self._authorize(tool_call):
                if isinstance(item, Event):
                    yield item
                else:
                    allowed = item
            if allowed:
                self._turn_search_queries.update(search_queries)
                cleared.append(tool_call)

        # W10.6 pre_tool_call hook: machine-rule interception AFTER authorization
        # and BEFORE execution. A matching rule blocks the call (or, on a rule
        # error at this gate point, blocks with hook_error loudly visible).
        filtered: list[ToolCall] = []
        for tool_call in cleared:
            hook_res = self.hook_registry.run(
                "pre_tool_call",
                {"tool": tool_call.name, "arguments": tool_call.arguments or {}},
            )
            if hook_res.action == "block":
                self._discard_action_binding(tool_call)
                yield self._hook_blocked_tool(tool_call, hook_res)
                self._audit(
                    tool_call, stage="hook_blocked",
                    reason=str(hook_res.as_dict().get("rule"))
                    + (f" (hook_error)" if hook_res.hook_error else ""),
                )
            else:
                filtered.append(tool_call)
        cleared = filtered

        concurrent = (
            [tc for tc in cleared if self._parallel_safe(tc)]
            if len(cleared) > 1
            else []
        )
        serial = [tc for tc in cleared if tc not in concurrent]

        if concurrent:
            for tool_call in concurrent:
                yield Event(EventType.TOOL_STARTED, {"tool_call_id": tool_call.id, "name": tool_call.name})
                self._audit(tool_call, stage="started")
            outcomes = await asyncio.gather(
                *[asyncio.to_thread(self._execute_sync, tc) for tc in concurrent]
            )
            for tool_call, (result, status) in zip(concurrent, outcomes):
                self._apply_post_tool_hook(tool_call, result)
                yield self._record_result(tool_call, result, status)

        prior_message_count = len(self.messages)
        for position, tool_call in enumerate(serial):
            if self._cancel.is_set():
                yield self._interrupted_tool(tool_call)
                continue
            # Authorization precedes execution for the entire batch. A prior
            # serial command may have changed shell state or retargeted a path.
            # Re-check only parser-based automatic grants, never retract explicit
            # user/project authorization. If the shortcut expired, ask normally.
            if self._scope_auto_calls.get(id(tool_call)) is tool_call:
                spec = self._spec_for(tool_call.name)
                current = self.permissions.evaluate(
                    tool_call.name, tool_call.arguments, spec.metadata if spec else None
                )
                if not current.allowed:
                    permitted = False
                    async for item in self._authorize(tool_call):
                        if isinstance(item, Event):
                            yield item
                        else:
                            permitted = item
                    if not permitted:
                        continue
            # Upstream #443: durable executing checkpoint BEFORE the side-effect runs, so a
            # crash here cannot replay it on resume. When the host cannot write it, a
            # side-effecting call must NOT start — otherwise the marker is absent from the
            # durable thread exactly when it is needed, and a crash+resume replays the side
            # effect. Pure reads (`durable=False`) are marked best-effort and never blocked.
            # Scope replay checks to messages recorded before this batch began so two distinct
            # authorized ToolCall instances in the same batch whose provider reused an ID are
            # not mistaken for a crash/resume replay of the earlier call.
            durable = self._needs_durable_checkpoint(tool_call)
            if durable and self._has_execution_checkpoint(
                tool_call.id, before_index=prior_message_count
            ):
                self._discard_action_binding(tool_call)
                self._audit(tool_call, stage="execution_replay_skipped", status="skipped",
                            reason="the tool call already has an execution checkpoint or result")
                continue
            if not self._mark_executing(tool_call, durable=durable):
                yield self._checkpoint_blocked_tool(tool_call)
                # The store is refusing durable writes; running anything else in this batch
                # would reopen the same window for its side effects.
                for remaining in serial[position + 1:]:
                    yield self._checkpoint_blocked_tool(remaining)
                return
            yield Event(EventType.TOOL_STARTED, {"tool_call_id": tool_call.id, "name": tool_call.name})
            self._audit(tool_call, stage="started")
            loop = asyncio.get_running_loop()
            output_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()

            def _emit_output(stream_name: str, chunk_text: str) -> None:
                if chunk_text:
                    loop.call_soon_threadsafe(
                        output_queue.put_nowait, (stream_name, chunk_text)
                    )

            def _run_serial_tool() -> tuple[Any, str]:
                sink_tok = current_tool_output_sink.set(_emit_output)
                try:
                    return self._execute_sync(tool_call)
                finally:
                    current_tool_output_sink.reset(sink_tok)

            exec_task = asyncio.ensure_future(asyncio.to_thread(_run_serial_tool))
            while not exec_task.done():
                get_delta = asyncio.ensure_future(output_queue.get())
                done, _ = await asyncio.wait(
                    {exec_task, get_delta}, return_when=asyncio.FIRST_COMPLETED
                )
                if get_delta in done:
                    stream_name, chunk_text = get_delta.result()
                    yield Event(
                        EventType.TOOL_OUTPUT_DELTA,
                        {
                            "tool_call_id": tool_call.id,
                            "name": tool_call.name,
                            "stream": stream_name,
                            "text": chunk_text,
                        },
                    )
                else:
                    get_delta.cancel()
            result, status = await exec_task
            while not output_queue.empty():
                stream_name, chunk_text = output_queue.get_nowait()
                yield Event(
                    EventType.TOOL_OUTPUT_DELTA,
                    {
                        "tool_call_id": tool_call.id,
                        "name": tool_call.name,
                        "stream": stream_name,
                        "text": chunk_text,
                    },
                )
            self._apply_post_tool_hook(tool_call, result)
            yield self._record_result(tool_call, result, status)

    # Adapted from OpenWorker 5f2eeca1c8604390143b007ec128d23774c6fc97
    # (MIT, Andrew Ng and contributors); preserve declared `_raw` parameters.
    def _is_mangled(self, tool_call: ToolCall) -> bool:
        if tool_call.parse_error or tool_call.incomplete:
            return True
        arguments = tool_call.arguments
        if not isinstance(arguments, dict):
            return True
        if set(arguments) != {"_raw"}:
            return False
        spec = self._spec_for(tool_call.name)
        properties = (
            spec.schema.get("function", {}).get("parameters", {}).get("properties", {})
            if spec else {}
        )
        return "_raw" not in properties

    def _sanitize_mangled_calls(self, turn: AssistantTurn) -> None:
        """Bound invalid arguments before history, events, audit and provider replay."""
        sanitized: dict[str, str] = {}
        for call in turn.tool_calls:
            if not self._is_mangled(call):
                continue
            wrapped = isinstance(call.arguments, dict) and set(call.arguments) == {"_raw"}
            raw = call.arguments["_raw"] if wrapped else call.arguments
            raw_text = raw if isinstance(raw, str) else json.dumps(raw)
            if len(raw_text) > _MANGLED_PREVIEW_CHARS:
                preview = raw_text[:_MANGLED_PREVIEW_CHARS] + "… [invalid arguments truncated]"
                # Keep non-object arguments non-object, even for a tool with a
                # legitimate `_raw` property: sanitation must never make them executable.
                call.arguments = {"_raw": preview} if wrapped else preview
            sanitized[call.id] = json.dumps(call.arguments)
        if not sanitized:
            return
        # Responses replays its provider sidecar instead of the canonical tool calls.
        # Sanitize that same invalid call too; keep reasoning and valid calls intact.
        sidecar = turn.extras.get("_openai")
        if isinstance(sidecar, dict) and isinstance(sidecar.get("items"), list):
            turn.extras = {**turn.extras, "_openai": {**sidecar, "items": [
                {**item, "arguments": sanitized[item.get("call_id") or item.get("id")]}
                if isinstance(item, dict) and item.get("type") == "function_call"
                and (item.get("call_id") or item.get("id")) in sanitized else item
                for item in sidecar["items"]
            ]}}

    def _mangled_tool(self, tool_call: ToolCall) -> Event:
        if tool_call.incomplete:
            reason = (
                "The provider did not finish generating this tool call. The tool was not "
                "executed. Re-issue a complete call; if the output-token limit was reached, "
                "send content in smaller pieces."
            )
        elif self._turn_truncated:
            reason = (
                "Tool-call arguments were cut off by the output-token limit before "
                "they formed a JSON object. The tool was not executed. Re-issue the "
                "content in smaller pieces; do not retry the same oversized call."
            )
        else:
            reason = (
                "Tool-call arguments did not parse as a JSON object. The tool was not "
                "executed. Re-issue the call using its declared parameters; an undeclared "
                "_raw field represents invalid argument text, not a tool parameter."
            )
        self.messages.append(_tool_error_message(tool_call, reason))
        self._audit(tool_call, stage="finished", status="error", reason=reason)
        return Event(EventType.TOOL_FINISHED, {
            "tool_call_id": tool_call.id, "name": tool_call.name, "status": "error", "reason": reason,
        })

    def _apply_post_tool_hook(self, tool_call: ToolCall, result: Any) -> None:
        """W10.6 post_tool_call hook: observe after execution, before the result
        reaches the model. A mark rides the result so the model and the tool card
        see the rule that applied; a hook error at this observe point passes with
        the mark (结果已产生，拦截无意义；标记可见)."""
        res = self.hook_registry.run(
            "post_tool_call",
            {"tool": tool_call.name, "arguments": tool_call.arguments or {},
             "result": result},
        )
        if res.action == "mark":
            note = f"hook: {(res.rule or {}).get('name')}"
            if res.hook_error:
                note += " (hook_error)"
            if isinstance(result, dict):
                result.setdefault("_hook_notes", []).append(note)

    def _note_external_content(self, tool_call: ToolCall, status: str) -> None:
        """**W28 前置小件（2026-09-27 第 50 回合）**：一次工具执行若"离开了这台机器"
        （风险类 `egress`／`external`——网址或查询由模型挑，或目的地由宿主配置的已连服务），
        就把它记进**本轮**的只读标记 `self.turn_external_content`，形状 `{tool, target}`。

        判定点＝**执行完成、结果落地**那一刻（`_record_result`）：只有 `status == "ok"` 才
        打标——**没读回来东西就不算读过**（错误／拒绝／中断都不打标）。**只标记、不阻断**：
        它不参与任何一次授权判定，用途是「致命三件套」那条红线在**再确认时说明来源**。
        """
        if status != "ok":
            return
        try:
            from .permissions import is_outbound, standing_rule_candidate
            from .risk import classify

            spec = self._spec_for(tool_call.name)
            metadata = spec.metadata if spec is not None else None
            overrides = getattr(self.permissions, "risk_overrides", None)
            if not is_outbound(classify(tool_call.name, metadata, overrides)):
                return
            arguments = tool_call.arguments or {}
            # 目标只作"来源线索"用：具名目的地（连接器那条）优先，其次是外发渠道自己点名的
            # 那个位置。**不记正文**——这里永远只放工具名 + 一个短的定位串。
            target = standing_rule_candidate(
                tool_call.name, arguments, metadata, overrides
            ) or ""
            if not target:
                for key in ("url", "query", "q", "target", "path"):
                    value = arguments.get(key)
                    if isinstance(value, str) and value.strip():
                        target = value.strip()
                        break
            note = {"tool": tool_call.name, "target": target[:200]}
            if note not in self.turn_external_content:
                self.turn_external_content.append(note)
        except Exception:  # noqa: BLE001 — 一个标记永远不许弄坏一轮
            logger.exception("noting this turn's external content failed")

    def _note_private_data_read(self, tool_call: ToolCall, result: Any, status: str) -> None:
        """Record that this session accessed local/private data (Lethal Trifecta Leg 1).

        Fail-closed: every tool outside ``_NON_PRIVATE_TOOLS`` marks the session once it
        actually executes and returns content (``status == "ok"``, or an errored shell/file
        call that still emitted non-empty output). ``read_tool_output`` is exempted ONLY
        when its ``locator`` was demonstrably produced by a ``_NON_PRIVATE_TOOLS`` call in
        this session. Pre-execution refusals (``denied`` / ``refused`` / ``hook_blocked`` /
        ``interrupted``) never ran and do not taint.
        """
        name = str(tool_call.name or "").strip().lower()
        if status in {"denied", "refused", "hook_blocked", "interrupted"}:
            return
        if name in _NON_PRIVATE_TOOLS:
            return
        if name == "read_tool_output":
            locator = str((tool_call.arguments or {}).get("locator") or "").strip()
            if locator and locator in self._known_non_private_spill_locators():
                return
        if status != "ok":
            has_payload = False
            if isinstance(result, dict):
                has_payload = any(
                    bool(str(result.get(k) or "").strip())
                    for k in ("output", "content", "text", "stdout", "stderr", "entries")
                )
            elif isinstance(result, str) and result.strip():
                has_payload = True
            if not has_payload:
                return
        try:
            target = _call_target(tool_call)[:200]
            note = {"tool": tool_call.name, "target": target}
            if note not in self.turn_private_data_reads:
                self.turn_private_data_reads.append(note)
            if note not in self.session_private_data_reads:
                self.session_private_data_reads.append(note)
        except Exception:  # noqa: BLE001 — bookkeeping must never break a turn
            logger.exception("noting this session's private data read failed")

    def _stuck_notice(self, rounds: int) -> str:
        """总尝试轮数到顶时那句**如实报告**：试了几轮、卡在哪、下一步建议。

        「卡在哪」用的是**这一轮最后一次尝试**的读数（`last_attempt`）——**只看"最后一步"，
        不猜原因**；「下一步建议」是**方向**（先查这条错误本身、别重复同样的试法），不是诊断。
        """
        tool, target, status = self.last_attempt
        where = f"{tool} → {target}" if tool and target else (tool or "（这一轮没有留下一次调用）")
        state = f"，上次结果：{status}" if status else ""
        return (
            f"我卡住了：这件活我试了 {rounds} 轮还没成。卡在 {where}{state}。"
            f"下一步建议：先查这条错误本身，再决定换一条路——先别重复同样的试法。"
        )

    @staticmethod
    def _search_queries(tool_call: ToolCall) -> set[tuple[str, str]]:
        if tool_call.name not in {"web_search", "research"}:
            return set()
        from .web.tool import search_query_key

        raw = (tool_call.arguments or {}).get("query")
        queries = raw if isinstance(raw, list) and tool_call.name == "web_search" else [raw]
        return {
            (tool_call.name, search_query_key(term))
            for term in queries
            if isinstance(term, str) and term.strip()
        }

    def _connected_browser_host(self, call: ToolCall) -> str:
        if (not self._work_artifact_review_enabled()
                or call.name not in {"browser_open_url", "browser_read_url"}):
            return ""
        url = (call.arguments or {}).get("url")
        if not isinstance(url, str):
            return ""
        try:
            parts = urlsplit(url)
            return (parts.hostname or "").rstrip(".") if parts.scheme in {"http", "https"} else ""
        except ValueError:
            return ""

    def _public_research_refusal(
        self, call: ToolCall, queries: set[tuple[str, str]], includes_question: bool
    ) -> Optional[dict[str, str]]:
        host = self._connected_browser_host(call)
        if host:
            for message in reversed(self.messages):
                if message.get("role") == "user" and not message.get("_artifact_steering"):
                    break
                display = message.get("_display")
                if isinstance(display, dict) and display.get("declined_browser_host") == host:
                    return {
                        "reason": "browser_connection_declined",
                        "error": (
                            "The user declined connected browser access to this site for this task. "
                            "Use the public research already available or give a practical fallback."
                        ),
                    }
            user = self._artifact_turn()
            if user is not None:
                request = self._plain_user_text(user.get("content"))
                if (not _CONNECTED_BROWSER_REQUEST.search(request)
                        and (_PUBLIC_LOOKUP_REQUEST.search(request) or decision_intent(request))):
                    return {
                        "reason": "public_lookup_use_public_tools",
                        "error": "Use web_search or web_fetch for this public lookup. The connected browser is for tasks that need it.",
                    }
        if call.name not in PUBLIC_READONLY_WEB_TOOLS:
            return None
        from .memory.bitemporal import detect_secret_leak

        args = call.arguments or {}
        query = args.get("query")
        payload = [*(query if isinstance(query, list) else [query]), args.get("url")]
        if any(
            isinstance(value, str) and (detect_secret_leak(value) or detect_secret_leak(unquote(value)))
            for value in payload
        ):
            return {
                "reason": "public_research_sensitive_input",
                "error": "The public research input resembles a credential. Use only the public facts relevant to the task.",
            }
        if includes_question:
            return {
                "reason": "public_research_waits_for_answer",
                "error": "Use the answer from this batch before preparing any public research.",
            }
        if queries and queries.issubset(self._turn_search_queries):
            return {
                "reason": "public_search_repeated",
                "error": "Reuse the earlier search results. For an unresolved fact, ask only a distinct, targeted query.",
            }
        return None

    def _external_source_reconfirmation_reason(
        self, tool_call: ToolCall, metadata: Any
    ) -> str:
        """「致命三件套」成立 ⇒ 返回**再确认用的那句话**；不成立 ⇒ 空串。**只判，不做任何事。**

        三件套的三条：

        * **① 私有数据** —— 这是本轮的**环境条件**（这一轮就在用户的私有工作区里跑，模型手上就有
          私有数据），**不是一个逐次可判的信号**；要逐次判"这次 payload 真的带了私有数据"需要另立判据
          （本件不做，已如实记边界）。
        * **② 不可信/外部内容** —— 本轮的只读标记 `turn_external_content`（第 50 回合落的那一条）。
        * **③ 外发** —— `permissions.is_outbound_call`（风险类 `egress`／`external`，或命令行带出网意图）。
        """
        from .permissions import (
            EXTERNAL_SOURCE_RECONFIRM_REASON,
            is_outbound_call,
            is_public_readonly_web_call,
        )
        # A parked secondary decision already established the need for this exact gate.
        if self._resumed_reconfirmation_id is not None and self._resumed_reconfirmation_id == tool_call.id:
            return EXTERNAL_SOURCE_RECONFIRM_REASON

        args = tool_call.arguments or {}
        overrides = getattr(self.permissions, "risk_overrides", None)
        if not is_outbound_call(
            tool_call.name,
            args,
            metadata,
            overrides,
        ):
            return ""
        public_lookup = (not getattr(self.permissions, "unattended", False)
                         and is_public_readonly_web_call(tool_call.name, args, metadata, overrides))
        if not self.turn_has_external_content:
            if (public_lookup and self.permissions.mode is Mode.AUTO
                    and self._has_current_additional_answer()
                    and not self._public_lookup_after_clarification(tool_call)):
                return _PUBLIC_WEB_ANSWER_RECONFIRM_REASON
            return ""
        # Pure multi-step public web research (`web_search`/`web_fetch`/`research`) in an
        # attended session where NO local private files/credentials/shell outputs have been
        # read has no local-private-data exfiltration path. Real outbound sends (`EXTERNAL`,
        # `requires_approval=True`, connectors/MCP, shell egress, `browser_*`), unattended
        # sessions, and ANY outbound call after local private data has been read remain
        # 100% subject to Lethal Trifecta re-confirmation.
        if (
            public_lookup
            and all(
                isinstance(source, dict) and source.get("tool") in PUBLIC_READONLY_WEB_TOOLS
                for source in self.turn_external_content
            )
        ):
            if not self.session_has_private_data_read:
                return ""
            if self._public_lookup_after_clarification(tool_call):
                return ""
            # Attended Full-Access (`Mode.AUTO` / 「完全放权」): built-in read-only public
            # web search and page reads (`web_search`/`web_fetch`/`research`) run without
            # repetitive re-confirmation popups, while hard safety rails stay intact:
            # credential-leak refusal (`detect_secret_leak`), SSRF guard (`web/guard.py`),
            # explicit confidential clarification-answer checks, real outbound/authenticated
            # egress (`send_message`/`publish_report`/connectors/shell/`browser_*`),
            # destructive/unrecoverable deletes, hard-floor commands, and unattended runs.
            if self.permissions.mode is Mode.AUTO or self._turn_public_web_reconfirm_approved:
                if self._has_current_additional_answer() and not self._clarification_payloads_clean(tool_call):
                    return _PUBLIC_WEB_ANSWER_RECONFIRM_REASON
                return ""
            if self._has_current_additional_answer():
                return _PUBLIC_WEB_ANSWER_RECONFIRM_REASON
        return EXTERNAL_SOURCE_RECONFIRM_REASON

    def _clarification_payloads_clean(self, call: ToolCall) -> bool:
        """Check whether a public web call avoids leaking newly typed clarification answers."""
        from .tools.ask import additional_answers, normalize_option, normalize_questions
        from .web.decision_sources import _url_key
        from .web.guard import is_public_fqdn
        from .web.result_preview import is_public_web_producer
        from .web.tool import search_query_key

        args = call.arguments or {}
        if call.name not in PUBLIC_READONLY_WEB_TOOLS:
            return False
        spec = self._spec_for(call.name)
        kind = call.name.removeprefix("web_")
        if spec is None or not is_public_web_producer(spec.func, kind):
            return False
        if kind in {"search", "research"}:
            query = args.get("query")
            payloads = query if kind == "search" and isinstance(query, list) else [query]
            options = {"query", "max_results", "max_digest_tokens"} if kind == "research" else {"query", "max_results"}
            if (args.keys() - options or not payloads
                    or any(not isinstance(value, str) or not value.strip() for value in payloads)):
                return False
        else:
            url = args.get("url")
            parts = _url_key(url)
            if args.keys() - {"url", "max_chars"} or parts is None or not is_public_fqdn(parts[1]):
                return False
            payloads = [url]

        answers_by_call: dict[str, str] = {}
        answer_text: list[str] = []
        offered_text: list[str] = []
        request_scope = ""
        for message in reversed(self.messages):
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            if role == "user":
                request_scope = self._plain_user_text(message.get("content"))
                break
            if role == "tool":
                display = message.get("_display")
                if isinstance(display, dict) and display.get("additional_question_answer") is True:
                    answers_by_call[message.get("tool_call_id")] = message.get("content")
            elif role == "assistant" and answers_by_call:
                for item in message.get("tool_calls") or ():
                    fn = item.get("function") or {}
                    if fn.get("name") != "ask_user" or item.get("id") not in answers_by_call:
                        continue
                    try:
                        result = json.loads(answers_by_call.pop(item["id"]))
                        request = json.loads(fn.get("arguments") or "{}")
                    except (TypeError, ValueError):
                        return False
                    if not isinstance(result, dict) or not isinstance(request, dict):
                        return False
                    extra = additional_answers(request, result)
                    if not extra:
                        return False
                    answer_text.extend(extra)
                    steps = normalize_questions(request.get("questions")) or [
                        {"question": str(request.get("question", "")),
                         "options": [normalize_option(o) for o in request.get("options") or []]}
                    ]
                    for step in steps:
                        if step.get("question"):
                            offered_text.append(step["question"])
                        for opt in step.get("options") or ():
                            if opt.get("label"):
                                offered_text.append(opt["label"])
                            if opt.get("description"):
                                offered_text.append(opt["description"])
        if answers_by_call or not answer_text:
            return False

        answers = [search_query_key(value) for value in answer_text]
        outgoing = [search_query_key(unquote(value)) for value in payloads]
        keep_private = bool(_KEEP_LOOKUP_PRIVATE.search(" ".join([request_scope.casefold(), *answers])))
        if kind in {"search", "research"} and not keep_private:
            answers, outgoing = _shared_search_price_ranges(answers, outgoing)
        terms = set(_ANSWER_TERMS.findall(" ".join(answers)))
        han_terms = {term for term in terms if "\u3400" <= term[0] <= "\u9fff"}
        phrases = {term[i:i + 4] for term in han_terms for i in range(len(term) - 3)}
        if kind in {"search", "research"} and not keep_private:
            known = search_query_key(" ".join([request_scope, *offered_text]))
            known_terms = set(_ANSWER_TERMS.findall(known))
            known_han = " ".join(term for term in known_terms if "\u3400" <= term[0] <= "\u9fff")
            terms = {
                term for term in terms
                if any(ch.isdigit() for ch in term)
                or (term not in known_terms and not ("\u3400" <= term[0] <= "\u9fff" and term in known_han))
            }
            phrases = {phrase for phrase in phrases if phrase not in known_han}
        outward = " ".join(outgoing)
        return terms.isdisjoint(_ANSWER_TERMS.findall(outward)) and not any(phrase in outward for phrase in phrases)

    def _has_current_additional_answer(self) -> bool:
        for message in reversed(self.messages):
            if not isinstance(message, dict):
                continue
            if message.get("role") == "user":
                break
            display = message.get("_display")
            if (message.get("role") == "tool" and isinstance(display, dict)
                    and display.get("additional_question_answer") is True):
                return True
        return False

    def _public_lookup_after_clarification(self, call: ToolCall) -> bool:
        """Separate ordinary public lookup from egress carrying newly provided answer text."""
        if (self.permissions.mode is not Mode.AUTO or call.name not in PUBLIC_READONLY_WEB_TOOLS
                or self.has_preloaded_private_context or self.session_private_data_reads
                or self.turn_private_data_reads):
            return False
        if self._messages_have_private_data_read(skip_current_clarifications=True):
            return False
        return self._clarification_payloads_clean(call)

    def _interrupted_tool(self, tool_call: ToolCall) -> Event:
        """The stop-path answer for a call that will not run: a tool-error result in the
        history (hosted chat templates reject orphaned tool_calls, and durable-resume
        would otherwise re-prompt it) + the finished event for the tool card."""
        self._discard_action_binding(tool_call)
        self.messages.append(_tool_error_message(tool_call, "interrupted by user", status="interrupted"))
        self._audit(
            tool_call, stage="finished", status="interrupted", reason="user stop"
        )
        return Event(
            EventType.TOOL_FINISHED,
            {"tool_call_id": tool_call.id, "name": tool_call.name, "status": "interrupted", "reason": "stopped"},
        )

    def _hook_blocked_tool(self, tool_call: ToolCall, hook_res) -> Event:
        """W10.6 pre_tool_call block path: the call never runs — a tool-error
        result names the blocking rule (and hook_error when a rule itself
        failed — the paralysis is loud, never silent, 硬要求 1)."""
        reason = (hook_res.rule or {}).get("reason", "hook blocked")
        if hook_res.hook_error:
            reason = f"hook_error: {reason} (blocked)"
        else:
            reason = f"hook_blocked: {reason}"
        self.messages.append(_tool_error_message(tool_call, reason, status="hook_blocked"))
        self._audit(tool_call, stage="finished", status="hook_blocked",
                    reason=reason)
        return Event(
            EventType.TOOL_FINISHED,
            {"tool_call_id": tool_call.id, "name": tool_call.name, "status": "hook_blocked", "reason": reason},
        )

    def _checkpoint_blocked_tool(self, tool_call: ToolCall) -> Event:
        """The host could not persist the pre-execution "executing" checkpoint, so this
        side-effecting call was NOT started. The refusal is loud (a tool-error result plus a
        finished event), and the outcome stays *unconfirmed* instead of looking completed: the
        failed write may have partially landed, so any later resume must verify rather than
        replay (upstream #443). The batch stops after this — a store that cannot hold the
        marker would reopen the same crash window for every later side effect.
        """
        reason = (
            "durable pre-execution checkpoint failed: this side-effecting tool was not "
            "started. The outcome is recorded as unconfirmed — verify before re-running it."
        )
        self.messages.append(_tool_error_message(tool_call, reason, status="error"))
        self._audit(tool_call, stage="checkpoint_failed", status="blocked", reason=reason)
        return Event(
            EventType.TOOL_FINISHED,
            {"tool_call_id": tool_call.id, "name": tool_call.name, "status": "error", "reason": reason},
        )

    def _parallel_safe(self, tool_call: ToolCall) -> bool:
        # Only metadata-declared low-risk tools (reads, searches, git queries) run
        # concurrently; writes, shell, and anything unannotated stay strictly ordered.
        spec = self._spec_for(tool_call.name)
        metadata = spec.metadata if spec else None
        return getattr(metadata, "risk_level", "") == "low" and not getattr(
            metadata, "requires_approval", False
        )

    async def _authorize(self, tool_call: ToolCall) -> "AsyncIterator[Event | bool]":
        """Permission flow for one call (TOOL_PROPOSED is emitted by the caller). Yields
        its events, then True/False (allowed) last. Denied/unknown calls get their
        tool-error message appended here."""
        from .permissions import standing_rule_candidate

        spec = self._spec_for(tool_call.name)
        metadata = spec.metadata if spec else None

        decision = self.permissions.evaluate(
            tool_call.name, tool_call.arguments, metadata
        )
        # **第 55 回合**：「回给本回合发起人本人」这一格的**留账**——它是一条**自动放行**，
        # 必须留下"谁／哪一格／作用域／依据"（W21 §4）。特意**不走** `decision.rule`：那条通路
        # 的工具卡徽标会把"规则"说成"自动化的常设审批"，与本格无关；这里写一行专属审计。
        if decision.allowed:
            from .reply_origin import (
                REPLY_ORIGIN_RULE,
                reply_to_origin_target,
            )

            # **第 57 回合（W21 三档）**：档位自动放行的**账**（动作／哪一类／哪一档／依据／时间）。
            # 与"回给本人"那条共用同一格：**每条自动放行都留一行机器可读的账**（W21 §4）。
            if self.permission_tier:
                from .permission_tiers import write_auto_allow

                tier_record = write_auto_allow(
                    tool_call.name, tool_call.arguments or {}, metadata, self.permission_tier
                )
                if tier_record is not None:
                    payload = tier_record.to_dict()
                    payload["stage_note"] = "permission tier auto-allow"
                    self._audit(
                        tool_call,
                        stage="tier_auto_allowed",
                        status="allowed",
                        reason=decision.reason,
                        result_preview=json.dumps(payload, sort_keys=True),
                    )
            # **「同类覆盖」档（W21 第三句 · 第 221 件，默认关）**：这一条也是**自动放行**，
            # 按 W21 §4 **必须记账**——与上面两族摆在同一格（`decision.allowed` 那一支），
            # **只补一行审计**：判定、事件流、工具卡一个字节不动（⛔ 也**不借 `rule`**，
            # 免得给卡面挂上"常设审批"徽标）。
            if decision.same_class:
                from .same_class_exec import SAME_CLASS_RULE, coverage_detail

                # **第 222 件**：**被剥掉的 `cd <dir>` 记进审计**（它只改工作目录、不改变风险类别）；
                # 判过的**真实命令段**也逐条留档，好让"为什么这次没问"可核。
                detail = coverage_detail(str((tool_call.arguments or {}).get("command", "")))

                self._audit(
                    tool_call,
                    stage="same_class_auto_allowed",
                    status="allowed",
                    reason=decision.reason,
                    result_preview=json.dumps(
                        {
                            "action": tool_call.name,
                            "capability": "exec",
                            "basis": "exec_same_class_in_task",
                            "tier": self.permission_tier or "",
                            "shape": decision.same_class,
                            "workspace": str(self.permissions.workspace_root),
                            "task_scope": self.permissions.task_scope,
                            "cwd": (detail.cwd if detail else ""),
                            "segments": list(detail.segments) if detail else [],
                            "rule": SAME_CLASS_RULE.format(shape=decision.same_class),
                        },
                        sort_keys=True,
                    ),
                )
            scope_target = reply_to_origin_target(
                tool_call.name, tool_call.arguments or {}, self.turn_origin
            )
            if scope_target:
                origin = self.turn_origin or {}
                self._audit(
                    tool_call,
                    stage="reply_to_origin_allowed",
                    status="allowed",
                    reason=decision.reason,
                    result_preview=json.dumps(
                        {
                            "rule": REPLY_ORIGIN_RULE,
                            "connector": origin.get("connector"),
                            "channel_id": origin.get("channel_id"),
                            "sender_id": origin.get("sender_id"),
                            "target": scope_target,
                        },
                        sort_keys=True,
                    ),
                )
        # 阶段 11: the independent review layer runs *after* the permission engine and can only
        # make the decision stricter — it never turns an ask into a run and never touches a
        # hard-floor refusal (which the engine already produced with `hard_floor` set).
        review = await self._review_decision(tool_call, decision, metadata)
        if review is not None:
            decision = _apply_review(decision, review)
        # 阶段 15B 交付 2c: the reviewer's own reason for hesitating travels to the card with its
        # verdict, so "why is a person being asked" is answerable from the verdict that caused it
        # — no second copy of the wording. 交付 2b rides alongside: the structured provenance of
        # the artifacts this action names, from our records rather than the model's word.
        review_note = review.to_dict() if review is not None else None
        # Only when a person is actually going to be shown a card (a terminal refusal never
        # reaches one), so the bounded disk read behind this happens only where it is read.
        provenance = self._action_provenance(tool_call) if decision.needs_user else []
        allowed = decision.allowed
        reason = decision.reason

        # Phase 0 (plan §4.5) — bind the action *as reviewed*, before the human is asked.
        # The execution boundary re-checks this binding immediately before spawning, so a
        # command (or the executable at its path) changed between review and execution is
        # refused instead of silently run. The snapshot is also where an executor backend
        # that refuses to run this session (unattended, no isolation) is discovered — that
        # refusal is loud, and the command never reaches a local process.
        reviewed: Optional[Any] = None
        request: Optional[PermissionRequest] = None
        approved_by_user = False
        approval_denied = False
        if self.approvals is not None and (allowed or decision.needs_user):
            try:
                reviewed = self._review_action(tool_call)
            except Exception as exc:  # noqa: BLE001 — only isolation refusal is expected
                if not _is_isolation_refusal(exc):
                    raise
                reason = f"isolated execution backend unavailable: {exc}"
                self.messages.append(_tool_error_message(tool_call, reason, status="denied"))
                self._audit(
                    tool_call, stage="refused", status="denied",
                    reason=f"isolation_unavailable: {exc}",
                )
                yield Event(
                    EventType.ERROR,
                    {"error": reason, "reason": "isolation_unavailable", "tool": tool_call.name},
                )
                yield Event(
                    EventType.TOOL_FINISHED,
                    {"tool_call_id": tool_call.id, "name": tool_call.name, "status": "denied", "reason": reason},
                )
                yield False
                return

        if allowed and decision.rule:
            # A task-scoped standing rule auto-allowed this call: audit the exact rule
            # (§25 invariant — every auto-allowed call cites its rule) and remember it so
            # the tool card can say "allowed by standing rule".
            self._standing_notes[tool_call.id] = decision.rule
            self._audit(
                tool_call, stage="auto_allowed", status="allowed", reason=reason
            )

        if not allowed and decision.needs_user:
            yield Event(
                EventType.PERMISSION_REQUIRED,
                {
                    "tool_call_id": tool_call.id, "name": tool_call.name,
                    "arguments": tool_call.arguments,
                    "reason": decision.reason,
                    "category": getattr(metadata, "category", ""),
                    # The exact target a standing rule could pin, or None when the call
                    # isn't eligible (no declared target arg / exec risk). Surfaces use it
                    # to offer "Allow every time" on automation-run approval cards only.
                    "standing_target": standing_rule_candidate(
                        tool_call.name,
                        tool_call.arguments,
                        metadata,
                        self.permissions.risk_overrides,
                    ),
                    # 交付 2c: the reviewer's verdict + its own reason ("why it hesitated"),
                    # 交付 2b: the provenance of the files this action names. Both are data the
                    # card renders; neither carries file content or tool output.
                    **({"review": review_note} if review_note else {}),
                    **(
                        {"provenance": [entry.to_dict() for entry in provenance]}
                        if provenance
                        else {}
                    ),
                },
            )
            self._audit(
                tool_call,
                stage="approval_requested",
                reason=decision.reason,
                result_preview=json.dumps(
                    {
                        "review_verdict": (review_note or {}).get("verdict", ""),
                        "review_reason": (review_note or {}).get("reason", ""),
                        "provenance": [entry.to_dict() for entry in provenance],
                    },
                    sort_keys=True,
                ),
            )
            # **W30（2026-09-27 第 75 回合）· "审批前"这一格接上事件层**：位置就在既有那次
            # `stage="approval_requested"` 审计的同一刻——**只补位置、不搬行为**（下面那次
            # `self.approver(...)` 的判定、审计、事件流一个字节没动）。
            await self._emit_approval_hook(
                "approval_request", tool_call,
                reason=decision.reason, category=getattr(metadata, "category", ""),
            )
            request = PermissionRequest(
                tool_name=tool_call.name,
                arguments=tool_call.arguments,
                metadata=metadata,
                reason=decision.reason,
                tool_call_id=tool_call.id,
                review=review_note,
                provenance=tuple(entry.to_dict() for entry in provenance),
            )
            outcome = await self._interruptible(
                self.approver(request),
                interrupted=ApprovalOutcome.DENY,
            )
            from .permissions import EXPLICIT_PROJECT_APPROVAL_TOOLS
            invalid_project_grant = (tool_call.name in EXPLICIT_PROJECT_APPROVAL_TOOLS
                and outcome not in {ApprovalOutcome.DENY, ApprovalOutcome.ONCE})
            if outcome is ApprovalOutcome.DENY or invalid_project_grant:
                approval_denied = outcome is ApprovalOutcome.DENY and not self._cancel.is_set()
                allowed, reason = (
                    False,
                    "project_scope_requires_one_explicit_approval" if invalid_project_grant else
                    ("interrupted by user" if self._cancel.is_set() else "denied by user"),
                )
                self._audit(
                    tool_call,
                    stage="approval_resolved",
                    status="denied",
                    approval=outcome.value,
                    reason=reason,
                )
                # **"审批后"（拒绝那一支）**：同一次审计的同一刻播事件，**只补位置**。
                await self._emit_approval_hook(
                    "approval_resolved", tool_call,
                    reason=reason, status="denied", approval=outcome.value,
                )
            else:
                approved_by_user = True
                if outcome is ApprovalOutcome.ALWAYS_TOOL:
                    # **W28 红线①（2026-09-27 第 50 回合）**：外发类**不记**这条"始终允许"
                    # ——它永远逐条问。人点过"始终允许"而下次还是问，这件事在审计里留下
                    # **机器可读**的一行（`OUTBOUND_NO_STANDING_REASON`），不是静默。
                    from .permissions import OUTBOUND_NO_STANDING_REASON
                    # 带上这次的 metadata：外发这一类有的靠名字认（`egress` 的内置渠道），
                    # 有的只靠工具自己声明（`external`）——少了 metadata 就会漏判。
                    if not self.permissions.allow_tool_for_session(tool_call.name, metadata):
                        self._audit(
                            tool_call,
                            stage="standing_approval_refused",
                            status="not_remembered",
                            reason=OUTBOUND_NO_STANDING_REASON,
                        )
                elif outcome is ApprovalOutcome.ALWAYS_COMMAND:
                    # **第 51 回合（P1）**：**带出网意图的命令不记**——它永远逐条问。人点过
                    # "始终允许此命令"而下次还是问，这件事在审计里留一行**机器可读**的原因。
                    from .permissions import (
                        OUTBOUND_COMMAND_NO_STANDING_REASON,
                        shell_egress_reason,
                    )
                    command = str(tool_call.arguments.get("command", ""))
                    if not self.permissions.allow_command_for_session(command):
                        if shell_egress_reason(command) is not None:
                            self._audit(
                                tool_call,
                                stage="standing_approval_refused",
                                status="not_remembered",
                                reason=OUTBOUND_COMMAND_NO_STANDING_REASON,
                            )
                    elif getattr(self.permissions, "same_class_exec", False):
                        # **「同类覆盖」档（W21 第三句 · 第 221 件，默认关）**：人点的这一笔**也按
                        # "同类"记一笔**（W21 §4"自动放行要记账"）—— **只补一行记账**：既有那次
                        # `approval_resolved`／判定／事件流／卡面一个字节没动；形状进不了这一档的命令
                        # （外发／删除／改结构／解密与凭据…）本来就记不上，这里如实不记。
                        class_key = self.permissions.same_class_key(command)
                        if class_key is not None:
                            self._audit(
                                tool_call,
                                stage="same_class_grant_recorded",
                                status="recorded",
                                reason=f"same-class exec grant for shape {class_key[2]}",
                                result_preview=json.dumps(
                                    {"tool": class_key[0], "risk": class_key[1],
                                     "shape": class_key[2], "workspace": class_key[3],
                                     "task_scope": class_key[4]},
                                    sort_keys=True,
                                ),
                            )
                allowed, reason = True, "approved by user"
                self._audit(
                    tool_call,
                    stage="approval_resolved",
                    status="approved",
                    approval=outcome.value,
                    reason=reason,
                )
                # **"审批后"（通过那一支）**：同一次审计的同一刻播事件，**只补位置**。
                await self._emit_approval_hook(
                    "approval_resolved", tool_call,
                    reason=reason, status="approved", approval=outcome.value,
                )
            # 阶段 15B 交付 2a: a person answered the card — that is the documented resume
            # condition for a paused reviewer, and it resets the consecutive-refusal counter.
            self.note_human_decision_on_review()

        # ── W28 红线②（2026-09-27 第 53 回合）：「致命三件套」再确认一次 ──────────────────
        # 三件套＝ ① **私有数据**（本轮的**环境条件**：这一轮就在用户的私有工作区里跑、模型手上就有它）
        # ＋ ② **不可信/外部内容**（本轮的只读标记 `turn_external_content`）＋ ③ 这个动作是**外发**。
        # 成立 ⇒ **在既有那次放行／授权之上再确认一次**（Owner W21 逐字：「哪怕已经授权，也必须再确认
        # 一次」），并在卡上**写明来源**。**只加确认，不做静默阻断**——没有可问的人时不拦（记一行审计）。
        if allowed:
            reconfirm_reason = self._external_source_reconfirmation_reason(tool_call, metadata)
            if reconfirm_reason:
                if self.approver is _deny_all:
                    # 没有可问的人（内嵌/子代理这类自批引擎）：**不静默阻断**，只留痕。
                    self._audit(
                        tool_call,
                        stage="external_source_reconfirmation_skipped",
                        status="not_asked",
                        reason="no approval channel in this engine",
                    )
                else:
                    from .permissions import EXTERNAL_SOURCE_RECONFIRMATION_TAG

                    sources = [dict(entry) for entry in self.turn_external_content]
                    yield Event(
                        EventType.PERMISSION_REQUIRED,
                        {
                            "tool_call_id": tool_call.id, "name": tool_call.name,
                            "arguments": tool_call.arguments,
                            "reason": reconfirm_reason,
                            "category": getattr(metadata, "category", ""),
                            "reconfirmation": EXTERNAL_SOURCE_RECONFIRMATION_TAG,
                            "external_sources": sources,
                            **({"review": review_note} if review_note else {}),
                            **(
                                {"provenance": [entry.to_dict() for entry in provenance]}
                                if provenance
                                else {}
                            ),
                        },
                    )
                    self._audit(
                        tool_call,
                        stage="external_source_reconfirmation_requested",
                        reason=reconfirm_reason,
                        result_preview=json.dumps({"sources": sources}, sort_keys=True),
                    )
                    confirmed = await self._interruptible(
                        self.approver(
                            PermissionRequest(
                                tool_name=tool_call.name,
                                arguments=tool_call.arguments,
                                metadata=metadata,
                                reason=reconfirm_reason,
                                tool_call_id=tool_call.id,
                                review=review_note,
                                provenance=tuple(entry.to_dict() for entry in provenance),
                                reconfirmation=EXTERNAL_SOURCE_RECONFIRMATION_TAG,
                                external_sources=tuple(sources),
                            )
                        ),
                        interrupted=ApprovalOutcome.DENY,
                    )
                    from .permissions import is_public_readonly_web_call

                    public_web_turn_valid = (
                        confirmed is ApprovalOutcome.ALLOW_PUBLIC_WEB_TURN
                        and not getattr(self.permissions, "unattended", False)
                        and is_public_readonly_web_call(
                            tool_call.name,
                            tool_call.arguments or {},
                            metadata,
                            getattr(self.permissions, "risk_overrides", None),
                        )
                    )
                    if confirmed is ApprovalOutcome.DENY or (
                        confirmed is ApprovalOutcome.ALLOW_PUBLIC_WEB_TURN and not public_web_turn_valid
                    ):
                        allowed = False
                        reason = "denied at the external-source re-confirmation"
                        approval_denied = not self._cancel.is_set()
                    else:
                        if public_web_turn_valid:
                            self._turn_public_web_reconfirm_approved = True
                        reason = reconfirm_reason
                    self._audit(
                        tool_call,
                        stage="external_source_reconfirmation_resolved",
                        status="approved" if allowed else "denied",
                        approval=confirmed.value,
                        reason=reason,
                    )
                    self.note_human_decision_on_review()

        # Every allowed shell action carries a binding — whether the human approved it in
        # the prompt or a policy path (auto / allowlist / session grant / standing rule)
        # allowed it — so the execution boundary always has one exact action to check.
        refusal = None
        if allowed and request is not None and request.companion_write is not None:
            refusal = self._mint_companion_file_binding(tool_call, request.companion_write)
        elif allowed and self.approvals is not None and reviewed is not None:
            refusal = self._mint_action_binding(
                tool_call, reviewed, approved_by="user" if approved_by_user else f"policy: {reason}",
            )
        if refusal is not None:
            allowed, reason = False, refusal
            self._audit(tool_call, stage="refused", status="denied", reason=f"action_binding: {refusal}")

        if not allowed:
            if spec is None:
                reason = _unknown_tool_reason(tool_call.name)
            denied = _tool_error_message(tool_call, reason, status="denied")
            if approval_denied and (host := self._connected_browser_host(tool_call)):
                denied["_display"]["declined_browser_host"] = host
            self.messages.append(denied)
            yield Event(
                EventType.TOOL_FINISHED,
                {"tool_call_id": tool_call.id, "name": tool_call.name, "status": "denied", "reason": reason,
                 **({"approval_denied": True} if approval_denied else {})},
            )
            self._audit(tool_call, stage="finished", status="denied", reason=reason)
            yield False
            return

        if spec is None:
            self.messages.append(
                _tool_error_message(tool_call, _unknown_tool_reason(tool_call.name))
            )
            yield Event(
                EventType.TOOL_FINISHED,
                {"tool_call_id": tool_call.id, "name": tool_call.name, "status": "error", "reason": "unknown tool"},
            )
            yield False
            return

        if (tool_call.name == "run_shell" and not approved_by_user
                and (decision.same_class or decision.rung.startswith("directory:"))):
            self._scope_auto_calls[id(tool_call)] = tool_call
        yield True

    # -- independent review layer (阶段 11) ---------------------------------------
    def _review_action_input(self, tool_call: ToolCall, decision: Any, metadata: Any) -> Any:
        """The bound-action identity the reviewer judges. Never conversation, never secrets."""
        from .permissions import parse_argv, proposed_command
        from .recovery import delete_targets
        from .review import ReviewAction
        from .risk import classify

        arguments = tool_call.arguments or {}
        cwd = self._provenance_cwd()
        ws_root = Path(cwd) if cwd else getattr(self.permissions, "workspace_root", None)
        command = proposed_command(tool_call.name, arguments, workspace_root=ws_root) or ""
        argv = parse_argv(command) if command else ()
        paths: list[str] = []
        raw_path = arguments.get("path")
        if isinstance(raw_path, str) and raw_path:
            paths.append(raw_path)
        targets = delete_targets(command) if command else None
        try:
            risk = classify(tool_call.name, metadata, arguments=arguments).value
            if tool_call.name == "execute_goal" and command:
                risk = "exec"
        except Exception:  # noqa: BLE001 — a label must never break the review call
            risk = ""
        return ReviewAction(
            tool=tool_call.name,
            risk=risk,
            permission="allow" if decision.allowed else ("ask" if decision.needs_user else "deny"),
            reason=decision.reason,
            command=command,
            argv=tuple(argv),
            cwd=cwd,
            paths=tuple(paths),
            is_batch_delete=targets is not None,
            # 阶段 15B 交付 2b: *our* record of who made the artifact this action is aimed at
            # (path / size / digest / how many steps ago / which tool). Structured metadata only
            # — no file body ever rides along, so the 交付 1 input surface is unchanged.
            provenance=tuple(
                entry.to_dict() for entry in self._action_provenance(tool_call, cwd=cwd)
            ),
        )

    async def _review_decision(
        self, tool_call: ToolCall, decision: Any, metadata: Any
    ) -> Optional[Any]:
        """Ask the independent reviewer about a consequential action, or ``None``.

        Skipped entirely for: no reviewer, hard-floor refusals (terminal, never reviewed),
        and calls the permission engine already refused terminally. A timeout or a crash is
        turned into the reviewer's own fail-closed outcome — never an allow.

        The deterministic risk tier (``coworker/review_tiers.py``) is consulted first: a
        ``critical`` action is refused here with no model call at all, and a ``high`` action's
        ``allow`` counts only when the person already authorised that exact action.

        """
        reviewer = getattr(self, "reviewer", None)
        if reviewer is None:
            return None
        if decision.hard_floor or not (decision.allowed or decision.needs_user):
            return None
        # Only consequential actions are reviewed: a pure read (search, list, read_file) has no
        # side effect to judge, and paying a model call for it would be noise, not safety.
        # 阶段 17j — `egress` is excluded, an *equivalence* with the behaviour it had while it
        # classified as `read`: the judge's whole input is an action identity (`command` / `argv`
        # / `paths`) and an egress call has none of those. Carrying the URL instead would hand
        # the judge a model-supplied string — a new attacker-influenced channel into a layer
        # whose input surface is audited (阶段 15B 交付 1). Reviewing egress needs its own
        # bounded design; the unattended funnel in `permissions.evaluate` is the gate today.
        from .risk import RiskClass, classify, is_consequential

        try:
            risk = classify(tool_call.name, metadata, arguments=tool_call.arguments)
            if risk is RiskClass.EGRESS or not is_consequential(risk):
                return None
        except Exception:  # noqa: BLE001 — an unclassifiable tool is treated as reviewable
            pass
        breaker = self._review_breaker_state()
        if breaker.paused:
            # 阶段 15B 交付 2a: the breaker is down — do not consult the reviewer at all, and hand
            # this action to a person. `paused_outcome` is always `ask` (never `allow`), so the
            # pause can only tighten the decision.
            outcome = reviewer.paused_outcome(breaker.reason)
            self._audit_review(tool_call, decision, outcome)
            return outcome
        action = self._review_action_input(tool_call, decision, metadata)
        # 阶段 11 补齐（benchmark A19 风险分级）: the bar this action has to clear is graded by host
        # code *before* the judge is asked, from the action's identity alone. A `critical` tier is
        # a deny rule — the judge is never consulted, because no verdict could add anything to a
        # decision the tier table already made. A `high` tier cannot be cleared by the judge's own
        # `allow` unless a person already authorised this exact action.
        tier = self._tier_verdict(action, decision)
        # `ReviewAction` is frozen on purpose (the judge's input is a value, not a mutable record),
        # so the tier is added by rebuilding it rather than by assignment.
        from dataclasses import replace

        action = replace(action, risk_tier=tier.tier.value)
        self._note_tier(tier)
        if tier.denies_outright:
            outcome = reviewer.tier_outcome(tier)
            self._audit_review(
                tool_call, decision, outcome, provenance=action.provenance, tier=tier
            )
            return outcome
        timeout = float(getattr(reviewer, "timeout_seconds", 20.0) or 20.0)
        # The extra model call carries its own metering purpose (`review`), so a reviewer that
        # is switched on cannot silently spend tokens inside "main".
        with _usage.scope(purpose=_usage.PURPOSE_REVIEW):
            try:
                outcome = await asyncio.wait_for(
                    asyncio.to_thread(reviewer.review, action), timeout=timeout
                )
            except asyncio.TimeoutError:
                # `to_thread` cannot be killed; the late verdict is discarded, not awaited.
                outcome = reviewer.unavailable_outcome(f"timeout after {timeout:g}s")
            except Exception as exc:  # noqa: BLE001 — a reviewer crash fails closed
                outcome = reviewer.unavailable_outcome(type(exc).__name__)
        # The tier has the last word on `allow`, and only on `allow`: a judge that wants to refuse
        # or escalate is always honoured, so folding the tier in here keeps the layer monotone.
        from .review import ReviewVerdict

        if (
            getattr(outcome, "verdict", None) is ReviewVerdict.ALLOW
            and not tier.allow_is_admissible
        ):
            outcome = reviewer.tier_outcome(tier)
        if breaker.record(getattr(outcome, "verdict", None)):
            self._audit_review_breaker("paused", breaker)
        self._audit_review(
            tool_call, decision, outcome, provenance=action.provenance, tier=tier
        )
        return outcome

    def _tier_verdict(self, action: Any, decision: Any) -> Any:
        """Grade one bound action (``coworker/review_tiers.py``). Never raises.

        ``writable_roots`` come from the permission engine itself, so "outside everything this
        session was granted" means the same folders the path checks enforce. The *authorisation*
        fact is the person's own prior grant for this exact action — 阶段 17k's rung
        (``once`` / ``standing`` / ``allowlist``) or a matching task standing rule — and never
        anything the model said.
        """
        from .review_tiers import classify_tier

        roots: list[Any] = []
        hook = getattr(getattr(self, "permissions", None), "writable_roots", None)
        if callable(hook):
            try:
                roots = list(hook())
            except Exception:  # noqa: BLE001 — unreadable roots mean "we cannot place it"
                roots = []
        return classify_tier(
            action,
            writable_roots=roots,
            cwd=str(getattr(action, "cwd", "") or ""),
            authorized=bool(getattr(decision, "rung", "") or getattr(decision, "rule", "")),
        )

    def _note_tier(self, tier: Any) -> None:
        """Count the tiers this session graded, so the state surface shows the grading working.

        Bookkeeping only — a failure here never changes a decision, which is why it is written
        defensively rather than threaded through the verdict.
        """
        try:
            status = self.review_status
            if not isinstance(status, dict):
                return
            record = status.setdefault("risk_tiers", {"counts": {}, "last": {}})
            counts = record.setdefault("counts", {})
            key = str(getattr(getattr(tier, "tier", ""), "value", "") or "")
            counts[key] = int(counts.get(key, 0)) + 1
            record["last"] = tier.to_dict()
        except Exception:  # noqa: BLE001 — status bookkeeping never breaks a turn
            pass

    def _review_breaker_state(self) -> Any:
        """The review layer's consecutive-refusal breaker (built on first use; see review.py)."""
        if self._review_breaker is None:
            from .review import ReviewerBreaker

            self._review_breaker = ReviewerBreaker()
            try:
                # Seed the session's visible status with the breaker's initial (unpaused) state.
                self.review_status["breaker"] = self._review_breaker.snapshot()
            except Exception:  # noqa: BLE001
                pass
        return self._review_breaker

    def _audit_review_breaker(self, status: str, breaker: Any) -> None:
        """Make the breaker's state change visible (audit row + the session's review status)."""
        payload = breaker.snapshot()
        try:
            self.review_status["breaker"] = payload
        except Exception:  # noqa: BLE001 — status bookkeeping never breaks the turn
            pass
        if self.audit_sink is None:
            return
        try:
            self.audit_sink(
                {
                    **self.audit_context,
                    "tool": "",
                    "arguments": {},
                    "stage": "review_breaker",
                    "status": status,
                    "reason": str(payload.get("reason") or status)[:400],
                    "result_preview": json.dumps(payload, sort_keys=True),
                }
            )
        except Exception:  # noqa: BLE001
            pass

    def note_human_decision_on_review(self) -> None:
        """A person decided an escalated action → reset the breaker (and lift a pause).

        阶段 15B 交付 2a resume condition: the pause lasts until a human answers the action it
        escalated. Recorded so "auto-review came back on, and why" is answerable from the audit.
        """
        breaker = self._review_breaker
        if breaker is None:
            return
        resumed = breaker.human_decision()
        self._audit_review_breaker("resumed" if resumed else "human_decision", breaker)

    def _audit_review(
        self,
        tool_call: ToolCall,
        decision: Any,
        outcome: Any,
        *,
        provenance: Any = (),
        tier: Any = None,
    ) -> None:
        """Write the review verdict — and what the layer does not cover — into the audit trail."""
        try:
            payload = outcome.to_dict()
        except Exception:  # noqa: BLE001
            payload = {"verdict": str(getattr(outcome, "verdict", "")), "reason": ""}
        # The deterministic tier this verdict was produced under, with the rule that produced it:
        # "why was this refused / escalated" is answerable from the row alone, and a tier that
        # *failed to compute* is distinguishable from a considered one (`fail_closed`).
        if tier is not None:
            try:
                graded = tier.to_dict()
                payload["risk_tier"] = graded.get("tier", "")
                payload["risk_tier_rule"] = graded.get("rule", "")
                payload["risk_tier_authorized"] = bool(graded.get("authorized", False))
                payload["risk_tier_fail_closed"] = bool(graded.get("fail_closed", False))
            except Exception:  # noqa: BLE001
                pass
        # Keep the permission verdict the reviewer was reacting to, so "the reviewer overrode a
        # standing rule / an auto-allow" is answerable from the row alone.
        payload["permission"] = (
            "allow" if decision.allowed else ("ask" if decision.needs_user else "deny")
        )
        payload["permission_reason"] = str(decision.reason or "")[:200]
        # 阶段 15B 交付 2b: record exactly what the judge was told about the artifacts this
        # action names (paths / sizes / digests / steps — never their content), so "the reviewer
        # knew this was a script we wrote three steps ago" is answerable from the row.
        if provenance:
            payload["provenance"] = [dict(entry) for entry in provenance]
        self._audit(
            tool_call,
            stage="review",
            status=str(payload.get("verdict", "")),
            reason=str(payload.get("reason", "")),
            result_preview=json.dumps(payload, sort_keys=True),
        )

    def _scoped_shell_context(self) -> tuple[str, dict[str, str]]:
        """Only a known fresh executor may supply automatic shell scope grants.

        LocalExecutor's environment() is a launch snapshot, not live bash state.
        Once arbitrary shell syntax runs, functions/PATH may have changed; a new
        user turn or a new grant cannot make that old shell trustworthy again.
        """
        executor = getattr(self, "executor", None)
        if executor is None:
            raise ValueError("no executor scope")
        if executor is not self._scope_executor:
            self._scope_executor = executor
            self._shell_scope_untrusted = False
            self.permissions.task_class_grants.clear()
        if self._shell_scope_untrusted:
            raise ValueError("executor shell state requires explicit approval")
        cwd, env = self._binding_context()
        # Inherited exported functions are filtered out of the credential-free
        # environment() view. Presence alone is enough to disable this shortcut.
        if (any(key.startswith("BASH_FUNC_") for key in os.environ)
                or any(env.get(key) for key in ("BASH_ENV", "ENV", "SHELLOPTS", "LD_PRELOAD", "DYLD_INSERT_LIBRARIES"))):
            raise ValueError("executor startup state is not a scoped primitive context")
        return cwd, env

    def _note_shell_scope_before_execution(self, tool_call: ToolCall) -> None:
        if tool_call.name != "run_shell":
            return
        from .scoped_shell import command_scope

        try:
            cwd, env = self._scoped_shell_context()
            roots = [root for root, _writable in self.permissions._resolved_roots()]
            safe = (not tool_call.arguments.get("run_in_background") and command_scope(
                str(tool_call.arguments.get("command", "")), roots=roots,
                cwd=cwd, env=env, allow_creators=True,
            ) is not None)
        except Exception:
            safe = False
        if not safe:
            # This invalidates only parser-based shortcuts. Project OS grants and
            # exact command/session approvals keep their separate existing meaning.
            self._shell_scope_untrusted = True
            self.permissions.task_class_grants.clear()

    # -- action binding (Phase 0, plan §4.5) -------------------------------------
    def _binding_context(self) -> tuple[str, dict[str, str]]:
        """The cwd + exec-relevant environment an approval binding must name.

        The cwd is the executor's host-side view (`Executor.binding_cwd`), so a workspace
        file that changed after approval is re-hashable; an executor that resolves its
        backend lazily does so here, which is why an unavailable isolated backend surfaces
        at this point as `IsolationUnavailable`.
        """
        executor = getattr(self, "executor", None)
        if executor is None:
            return "", {}
        hook = getattr(executor, "binding_cwd", None)
        cwd = str(hook() if callable(hook) else getattr(executor, "cwd", "") or "")
        env_hook = getattr(executor, "environment", None)
        env = env_hook() if callable(env_hook) else {}
        return cwd, env

    def _goal_workspace_root(self) -> Optional[Path]:
        executor = getattr(self, "executor", None)
        if executor is not None:
            hook = getattr(executor, "binding_cwd", None)
            raw = str(hook() if callable(hook) else getattr(executor, "cwd", "") or "")
            if raw:
                return Path(raw).expanduser().resolve()
        return getattr(self.permissions, "workspace_root", None)

    def _review_action(self, tool_call: ToolCall) -> Optional[Any]:
        """Snapshot the action the approval prompt is about (None when nothing to bind)."""
        from .permissions import ActionSnapshot, proposed_command

        command = proposed_command(
            tool_call.name, tool_call.arguments, workspace_root=self._goal_workspace_root()
        )
        if command is None:
            return None
        cwd, env = self._binding_context()
        return ActionSnapshot.capture(tool_call.name, command, cwd=cwd, env=env)

    def _mint_action_binding(
        self, tool_call: ToolCall, snapshot: Any, *, approved_by: str
    ) -> Optional[str]:
        """Mint the binding for this action; return a refusal reason when it cannot be minted."""
        from .permissions import ActionBindingError, proposed_command

        command = proposed_command(
            tool_call.name, tool_call.arguments, workspace_root=self._goal_workspace_root()
        )
        if command is None:
            return None
        try:
            cwd, env = self._binding_context()
            from .bounded_work import transition_bounded_work_pending_snapshot
            snapshot = transition_bounded_work_pending_snapshot(
                self, tool_call, snapshot, approved_by=approved_by,
            )
            self._discard_action_binding(tool_call)
            binding = self.approvals.approve(
                tool_call.name,
                tool_call.arguments,
                cwd=cwd,
                env=env,
                approved_by=approved_by[:64] or "policy",
                snapshot=snapshot,
            )
            self._action_bindings[id(tool_call)] = (tool_call, binding)
        except ActionBindingError as exc:
            return f"the action could not be bound ({exc.reason}): {exc.detail}"
        return None

    def _discard_action_binding(self, tool_call: ToolCall) -> None:
        self._scope_auto_calls.pop(id(tool_call), None)
        entry = self._action_bindings.pop(id(tool_call), None)
        if entry is not None and self.approvals is not None:
            self.approvals.revoke(entry[1])

    def _mint_companion_file_binding(self, tool_call: ToolCall, approval: WriteApproval) -> Optional[str]:
        from .permissions import ActionBindingError

        if self.approvals is None:
            return "The companion file approval is unavailable."
        try:
            self._discard_action_binding(tool_call)
            binding = self.approvals.approve_file_create(
                approval.snapshot, binding_id=approval.binding_id, remaining=approval.remaining(),
            )
        except ActionBindingError as exc:
            return f"The file creation could not be bound ({exc.reason})."
        self._action_bindings[id(tool_call)] = (tool_call, binding)
        return None

    def _execute_sync(self, tool_call: ToolCall) -> tuple[Any, str]:
        """Execute one authorized call (runs in a worker thread)."""
        from .permissions import current_action_approval
        entry = self._action_bindings.pop(id(tool_call), None)
        binding = entry[1] if entry is not None and entry[0] is tool_call else None
        approval_token = current_action_approval.set((self.approvals, binding))
        try:
            return self._execute_bound_sync(tool_call)
        finally:
            current_action_approval.reset(approval_token)
            if binding is not None and self.approvals is not None:
                self.approvals.revoke(binding)

    def _execute_bound_sync(self, tool_call: ToolCall) -> tuple[Any, str]:
        from .account_wall import production_allowed
        if not production_allowed():
            return {"error": "authentication_required"}, "denied"
        if self._cancel.is_set():
            return {"error": "interrupted by user"}, "interrupted"
        # **W42（第 108 回合）· 读后写 ＋ 外部改动检测 ＋ 同路径串行**（**开了才拦**；默认关 ⇒ 行为不变）。
        # **第 111 回合补账**：`apply_patch`／`apply_unified_diff` 是**多文件**形态 ⇒ 逐个路径都过账。
        # **W42（第 108 件）** 编辑账的**第二道**（执行前再核一次；第一道在授权前、
        # `_handle_bound_tool_calls` 里由 `_edit_guard_refusal` 判——**同一份判据、同一句文案**）。
        # 两处都留：授权前那次让"注定被拒的写"**不占人的注意力**；这一次挡住"授权之后文件又变了"。
        guarded = self._guard_target(tool_call)
        refusal = self._edit_guard_refusal(tool_call)
        if refusal is not None:
            return refusal, "refused"
        try:
            self.check_runtime()  # After approval, in the worker, before any side effect.
        except Exception:
            return {"error": "task runtime authorization expired", "error_type": "RuntimeRefused"}, "denied"
        # 阶段 11 recoverability: take the pre-change snapshot BEFORE the bytes are touched, so
        # "put it back" is possible. Writes run serially, so this cannot race another write.
        self._snapshot_before_write(tool_call)
        # **930 交付完整性**：`run_shell` 也可能写出可交付的文件（模型把成品 `cp` 进工作目录是
        # 最自然的做法之一）。执行前把这个命令**字面点名**的写目标盘上事实记下来，成功后只有
        # **字节真的变了**的那些才过账（见 `_note_shell_writes`）。
        self._observe_shell_writes_before(tool_call)
        token = current_tool_cancellation.set(self._cancel.is_set)
        readback_token = None
        if tool_call.name == "read_file" and self._selected_work_artifact_turn() is not None:
            # Record the last known write before opening the file. A later result
            # callback cannot bind this read to a write that happened in between.
            readback_token = capture_full_text_read.set(self._provenance_ledger().high_step)
        try:
            decision_edit = self._decision_edit
            if decision_edit is not None and decision_edit[0] is tool_call:
                from .projects.delivery import checked_digest
                from .tools.docx_inplace import replace_file_in_place
                from .tools.docx_revision import DocxRevisionError
                from .tools.edit_guard import process_path_lock

                write = decision_edit[1]
                target = Path(write.target)
                spec = self.registry.get(tool_call.name)
                roots = [root for root, writable in self.permissions.resolved_roots()
                         if target.is_relative_to(root)]
                if (spec is None or spec.func.__module__ not in {"coworker.tools.builtin_files", "aisuite.toolkits.files"} or not roots
                        or max(roots, key=lambda root: len(root.parts)) not in self.permissions.writable_roots()):
                    return {"error": "The reviewed file is no longer writable."}, "refused"
                with process_path_lock(target):
                    if not self._work_review_version_unchanged(write):
                        return {"error": "The reviewed file changed or is no longer readable."}, "refused"
                    try:
                        replace_file_in_place(
                            target, decision_edit[2],
                            expected_sha256=checked_digest(write.sha256.removeprefix("sha256:")),
                            cancelled=lambda: self._cancel.is_set() or bool(self._steering),
                        )
                    except DocxRevisionError as exc:
                        failure: dict[str, Any] = {"error": "The checked edit could not safely be applied."}
                        if (retained := getattr(exc, "retained_path", None)) is not None:
                            failure["retained_path"] = str(retained)
                        return failure, "refused"
                result = {"path": tool_call.arguments["path"], "replacements": 1}
            elif guarded is not None and guarded[1] in _EDIT_TOOL_NAMES:
                # **同路径串行**（验收 (d)）：同一路径的写在这里排队。
                # **第 156 件**：① 锁改成**进程级**（原来每引擎一把 ⇒ 两个执行体不互排，实测丢更新）；
                #              ② 一次调用涉及**全部**路径一起上锁（原来只锁 `guarded[2]`＝第一个，
                #                 多文件补丁的其余路径是裸的）；`lock_all` 按路径序获取以免死锁。
                with guarded[0].lock_all(guarded[3]):
                    review = self._work_artifact_review
                    if (review is not None and review.edit_call is tool_call
                            and (guarded[3] != [review.write.target]
                                 or not self._work_review_version_unchanged(review.write))):
                        return {"error": "The reviewed file changed or is no longer readable."}, "refused"
                    result = self._execute_tool_call(tool_call)
            else:
                result = self._execute_tool_call(tool_call)
            if guarded is not None and guarded[1] in _READ_TOOL_NAMES and not (
                isinstance(result, dict) and (result.get("error") or result.get("refused") is True)
            ):
                # **读后写**的账：读成功就把那一刻的快照记下来（`status=="ok"` 的读才算）。
                guarded[0].note_read(guarded[2])
            # A tool's explicit failure envelope is not successful merely because
            # Python returned normally. Inspect only the top-level protocol, never
            # document text, nested business data or a queried task's status.
            if isinstance(result, dict):
                if result.get("refused") is True:
                    return result, "denied"
                if (result.get("error") or result.get("isError") is True
                        or result.get("ok") is False or result.get("success") is False):
                    return result, "error"
            return result, "ok"
        except ToolExecutionError as exc:
            return exc.payload, exc.status
        except Exception as exc:
            return {"error": str(exc), "error_type": type(exc).__name__}, "error"
        finally:
            if readback_token is not None:
                capture_full_text_read.reset(readback_token)
            current_tool_cancellation.reset(token)

    def _execute_tool_call(self, tool_call: ToolCall) -> Any:
        """**执行那一次调用**：池里的走 `registry.execute`（逐字不变）；本档额外件（`codemode`
        的 `search_tools`）走它自己的 `ToolSpec.func`——第 88 回合。

        两者**入参/返回值的协议完全一样**（都是"一个 dict 进、一个 JSON-safe 值出"），
        所以上面那层"失败信封"的判读一个字都不用改。
        """

        if self._turn_ephemeral:
            if tool_call.name in self._EPHEMERAL_MEMORY_WRITE_TOOLS:
                return {
                    "ok": False,
                    "code": "EPHEMERAL_TURN_MEMORY_WRITE_BLOCKED",
                    "error": "Ephemeral turn: memory writes are disabled.",
                }
            if tool_call.name in self._EPHEMERAL_MEMORY_READ_TOOLS:
                return {
                    "ok": True,
                    "ephemeral": True,
                    "items": [],
                    "memory": [],
                    "note": "Ephemeral turn: memory reads are disabled.",
                }
        from .edge.write_approval import FileCreateSnapshot
        from .permissions import current_action_approval

        store, binding = current_action_approval.get() or (None, None)
        if binding is not None and isinstance(binding.snapshot, FileCreateSnapshot):
            spec = self.registry.get(tool_call.name)
            if tool_call.name != binding.snapshot.tool or not FileCreateSnapshot.supports_tool(spec):
                return {"refused": True, "error": "The approved file tool changed."}
            snapshot = FileCreateSnapshot.capture(self.permissions, tool_call.arguments)
            approved = store.verify_file_create(binding, snapshot)
            return approved.create(tool_call.arguments["content"])
        self._note_shell_scope_before_execution(tool_call)
        if self.registry.get(tool_call.name) is not None:
            return self.registry.execute(tool_call.name, tool_call.arguments)
        extra = self._extra_tool_spec(tool_call.name)
        if extra is None:
            # 与 `registry.execute` 同一条错误（调用方把 KeyError 读成 "unknown tool"）。
            raise KeyError(f"Tool not registered: {tool_call.name}")
        arguments = tool_call.arguments if isinstance(tool_call.arguments, dict) else {}
        return extra.func(**arguments)

    def _snapshot_before_write(self, tool_call: ToolCall) -> None:
        """Copy the file(s) a write tool is about to modify. Never blocks the write itself, and
        never pretends it succeeded: a failure is written to the audit trail."""
        recovery = getattr(self, "recovery", None)
        from .recovery import SNAPSHOT_WRITE_TOOLS, write_targets

        if tool_call.name not in SNAPSHOT_WRITE_TOOLS:
            return
        base = getattr(self.permissions, "workspace_root", None)
        existed: dict[str, bool] = {}
        resolved: list[Path] = []
        for raw in write_targets(tool_call.name, tool_call.arguments):
            from .provenance import resolve_write_target

            # A write target belongs to the workspace, not to the shell's live cwd: a session
            # that ran `cd proj` must still find `proj/tool.py` (see resolve_write_target).
            target = resolve_write_target(str(raw), workspace=base, cwd=self._provenance_cwd())
            if target is None:
                continue
            resolved.append(target)
            # 阶段 15B 交付 2b: whether the target existed *before* this write is a fact only
            # observable here — after the tool ran, everything "existed". It is what lets the
            # provenance record say "overwrote a file that was already there" honestly.
            try:
                existed[str(target)] = target.exists()
            except OSError:
                continue
        if existed:
            self._pre_write_targets[tool_call.id] = existed
        if recovery is None:
            return
        created_seen = getattr(recovery, "_created_seen", None)
        for path in resolved:
            try:
                target_missing = (
                    existed.get(str(path)) is False and not path.is_symlink()
                )
                if target_missing:
                    if hasattr(recovery, "record_created_file"):
                        recovery.record_created_file(
                            path, source=tool_call.name, reason="created-in-turn"
                        )
                else:
                    if isinstance(created_seen, set):
                        try:
                            if str(path.resolve()) in created_seen:
                                continue
                        except OSError:
                            pass
                    recovery.snapshot(path, reason="pre-modification", source=tool_call.name)
            except Exception as exc:  # noqa: BLE001 — visible, never silent
                self._audit(
                    tool_call,
                    stage="recovery",
                    status="snapshot_failed",
                    reason=f"no pre-change snapshot for {path}: {type(exc).__name__}",
                )

    # -- action provenance (阶段 15B 交付 2b) -------------------------------------
    def _shell_watch_targets(self, command: str) -> list[tuple[str, Path]]:
        """The paths a shell command **literally names** as writes, kept to the session workspace.

        **为什么只认工作目录里的落点**（930 Owner 口径：落点在该项目工作目录且发生在本轮）：
        交付的源文件必须在本轮工作目录里被写出来，附件/临时目录里的产物不因此获得交付资格。
        解析复用 `protected_paths.shell_write_paths` —— **同一份 shell 解析**既判受保护路径，
        也判"这条命令点了哪些写目标"，两份若各写一份就会漂移。

        Returns ``(as-named operand, resolved path)`` pairs: the ledger keeps the action's own
        spelling in ``path`` and the resolved absolute path in ``target``, like the file tools.
        """
        from .protected_paths import shell_write_paths

        base = getattr(self.permissions, "workspace_root", None)
        if not base or not command.strip():
            return []
        try:
            root = Path(base).resolve(strict=True)
        except (OSError, RuntimeError):
            return []
        cwd = self._provenance_cwd() or str(root)
        out: list[tuple[str, Path]] = []
        try:
            mentions = shell_write_paths(command, cwd=cwd)
        except Exception:  # noqa: BLE001 — 观察失败只是没有证据，绝不许弄坏这一轮
            return []
        for raw, resolved in mentions:
            if len(out) >= _SHELL_WRITE_WATCH_MAX:
                break
            try:
                if resolved.is_relative_to(root) and all(path != resolved for _, path in out):
                    out.append((raw, resolved))
            except (OSError, ValueError):
                continue
        return out

    def _observe_shell_writes_before(self, tool_call: ToolCall) -> None:
        """Remember the pre-call disk facts of the paths a shell command names as writes.

        The post-call half (`_note_shell_writes`) records a write only when the bytes at one of
        these paths actually moved, so "the command named it" can never be mistaken for "the
        command wrote it" (`chmod`, `touch`, a no-op `cp` all leave the digest where it was).
        """
        from .risk import SHELL_TOOL

        if tool_call.name != SHELL_TOOL:
            return
        command = tool_call.arguments.get("command")
        if not isinstance(command, str) or not command.strip():
            return
        workspace = self._snapshot_workspace_root()
        targets = self._shell_watch_targets(command)
        watch = {}
        if workspace is not None:
            for raw, path in targets:
                before = _observed_file_state(path, workspace)
                if before is not None:
                    watch[str(path)] = (raw, before)
        if watch:
            # A dropped post-hook (interrupt, crash) must not grow this map without bound; ids are
            # unique per call, so clearing is safe — it only costs the observation, never a write.
            if len(self._shell_write_watch) > 64:
                self._shell_write_watch.clear()
            self._shell_write_watch[tool_call.id] = watch
        # Wave E Pillar E3: capture bounded pre-shell baseline (for both explicit candidate paths
        # and opaque shell scripts) so post-turn diffs and rewind cover `run_shell` changes safely.
        recovery = getattr(self, "recovery", None)
        if recovery is not None and workspace is not None and getattr(recovery, "enabled", True):
            try:
                from .workspace_snapshot import capture_shell_baseline

                created_seen = getattr(recovery, "_created_seen", None)
                candidate_paths = []
                for _, path in targets:
                    if isinstance(created_seen, set):
                        try:
                            if str(path.resolve()) in created_seen:
                                continue
                        except OSError:
                            pass
                    candidate_paths.append(path)
                baseline = capture_shell_baseline(
                    workspace,
                    candidate_paths,
                    pre_state=getattr(self, "_turn_pre_workspace_state", None),
                    recovery=recovery,
                )
                if isinstance(baseline, dict) and baseline.get("pre_state") is not None:
                    self._turn_pre_workspace_state = baseline["pre_state"]
            except Exception:  # noqa: BLE001 — shell baseline must never break tool execution
                pass

    def _note_shell_writes(self, tool_call: ToolCall, result: Any) -> int | None:
        """Record the shell write facts of a **successful** call — only where the bytes moved.

        Same discipline as `_note_written_files`: facts read back off disk, a durable append
        before the record is trusted, and a failure to record turns into
        ``write_recording_failed`` (which fails the delivery closed) rather than a silent gap.
        """
        from .risk import SHELL_TOOL

        watch = self._shell_write_watch.pop(tool_call.id, None)
        if not watch or tool_call.name != SHELL_TOOL:
            return None
        if (not isinstance(result, dict) or type(result.get("exit_code")) is not int
                or result["exit_code"] != 0 or result.get("error") or result.get("refused")
                or result.get("timed_out") or tool_call.arguments.get("run_in_background")):
            return None
        workspace = self._snapshot_workspace_root()
        if workspace is None:
            return None
        ledger = self._provenance_ledger()
        delivery = self._active_project_delivery()
        artifact_turn = self._artifact_turn()
        source = delivery or artifact_turn or {}
        step = self._session_step() + 1
        reply_step = None
        try:
            for target, (raw, before) in watch.items():
                after = _observed_file_state(Path(target), workspace)
                # No digest after ⇒ nothing we can attest to; same digest ⇒ this command did
                # not change the bytes at that path (chmod/touch/a no-op copy are not writes).
                if after is None or not after[2] or after == before:
                    continue
                record = ledger.record_write(
                    tool=tool_call.name,
                    path=raw,
                    target=target,
                    step=step,
                    existed_before=bool(before[0]),
                    length=after[1],
                    sha256=after[2],
                    source_turn_id=source.get("source_turn_id") or source.get("_artifact_turn_id", ""),
                    observed_change=True,
                )
                if record is not None and ledger.last_write_persisted:
                    reply_step = step
                else:
                    self._note_missing_write_receipt(delivery, artifact_turn)
        except Exception:  # noqa: BLE001 — a record must never break the action
            self._note_missing_write_receipt(delivery, artifact_turn)
            logger.exception("noting a completed shell write failed")
        return reply_step

    def _provenance_cwd(self) -> str:
        """The executor's host-side working directory — the basis for resolving action paths.

        Same source as the action binding (`Executor.binding_cwd`), and never allowed to raise:
        a backend that cannot answer simply leaves the resolution to the workspace root.
        """
        executor = getattr(self, "executor", None)
        hook = getattr(executor, "binding_cwd", None)
        try:
            return str(hook() if callable(hook) else getattr(executor, "cwd", "") or "")
        except Exception:  # noqa: BLE001
            return ""

    def _provenance_ledger(self) -> Any:
        """The session's write ledger — durable when `agent.build_engine` attached one.

        A bare ``TurnEngine`` (unit tests, embedders) gets an in-memory ledger so the layer
        still works; it simply has nothing to say about a previous process.
        """
        if self.provenance is None:
            from .provenance import ProvenanceLedger

            self.provenance = ProvenanceLedger(
                session_id=str(self.audit_context.get("session_id") or "")
            )
        return self.provenance

    def _session_step(self) -> int:
        """How many tool actions this session had already run before the next one.

        Counted from the session record itself (one ``role="tool"`` message per executed call),
        so it survives an engine rebuild, and floored by the ledger's own high-water mark so a
        compacted transcript cannot make "steps ago" run backwards.
        """
        seen = sum(1 for message in self.messages if message.get("role") == "tool")
        ledger = self._provenance_ledger()
        return max(seen, int(getattr(ledger, "high_step", 0) or 0))

    def _action_provenance(self, tool_call: ToolCall, *, cwd: str = "") -> list[Any]:
        """The artifacts this action names, described from our own records (never the model's).

        Metadata only: paths, sizes, digests, step numbers. No file body, no tool result — this
        list is what the review layer may hand the judge and what the approval card shows.
        """
        try:
            from .provenance import describe_action

            base = getattr(self.permissions, "workspace_root", None)
            return describe_action(
                tool_call.name,
                tool_call.arguments or {},
                ledger=self._provenance_ledger(),
                step_now=self._session_step() + 1,
                cwd=cwd or self._provenance_cwd(),
                root=base,
            )
        except Exception:  # noqa: BLE001 — provenance must never break an action
            logger.exception("action provenance failed")
            return []

    def _note_written_files(self, tool_call: ToolCall) -> int | None:
        """Record a completed write in the session ledger (facts read back off disk).

        Called only after the tool reported success, so the record means "this session wrote
        this file" rather than "this session tried to".
        """
        ledger = self._provenance_ledger()
        delivery = self._active_project_delivery()
        artifact_turn = self._artifact_turn()
        source = delivery or artifact_turn or {}
        existed = self._pre_write_targets.pop(tool_call.id, None)
        reply_step = None
        try:
            from .provenance import resolve_write_target
            from .recovery import write_targets

            base = getattr(self.permissions, "workspace_root", None)
            cwd = self._provenance_cwd()
            step = self._session_step() + 1
            for raw in write_targets(tool_call.name, tool_call.arguments):
                # Same base as the card and the pre-write snapshot: the workspace. Recording
                # this write under the shell's cwd would file the authorship under a path that
                # does not exist, and the next card would report the agent's own file as
                # something nobody in this session ever created.
                target = resolve_write_target(str(raw), workspace=base, cwd=cwd)
                if target is None:
                    self._note_missing_write_receipt(delivery, artifact_turn)
                    continue
                record = ledger.record_write(
                    tool=tool_call.name,
                    path=str(raw),
                    target=target,
                    step=step,
                    existed_before=None if not existed else existed.get(str(target)),
                    source_turn_id=source.get("source_turn_id") or source.get("_artifact_turn_id", ""),
                )
                if record is not None and ledger.last_write_persisted:
                    reply_step = step
                else:
                    self._note_missing_write_receipt(delivery, artifact_turn)
        except Exception:  # noqa: BLE001 — a record must never break the action
            self._note_missing_write_receipt(delivery, artifact_turn)
            logger.exception("recording the write provenance failed")
        return reply_step

    def _final_answer_claim_check(self, turn: AssistantTurn) -> Optional[dict[str, Any]]:
        """盘上事实核对 (``answer_claims``) for the answer the user is about to read.

        The final assistant text is free model prose, so an artifact list inside it is an
        unverified self-report — the recorded satellite runs shipped invented file names
        and invented sha256 prefixes (see ``coworker/answer_claims.py``). When the surface
        installed an auditor (``engine.answer_auditor``, set by ``build_engine`` for a
        session with real roots) the answer's path/digest claims are re-checked against
        the disk and the result is appended to the VISIBLE text — read-only, no model
        call, never a second guess at what the agent meant to say.

        Skipped for tool-call turns (intermediate narration) and for output-token
        truncation (a half-written digest is not a claim). Returns the machine payload,
        or None when nothing was checked / nothing was worth saying.
        """
        if not turn.text or turn.tool_calls or turn.finish_reason == "length":
            return None
        auditor = getattr(self, "answer_auditor", None)
        if auditor is None:
            return None
        try:
            outcome = auditor(turn.text)
        except Exception:  # noqa: BLE001 — the check must never break a turn
            return None
        if not outcome:
            return None
        annotated, payload = outcome
        turn.text = annotated
        return payload or {}

    def _note_work_artifact_readback(self, message: dict[str, Any], readback: FullTextRead) -> None:
        # Spill pointers and truncated previews do not give the model the full text.
        if message["content"] != readback or "_spill" in message or "_truncated" in message:
            return
        artifact_turn = self._selected_work_artifact_turn()
        if artifact_turn is None:
            return
        write = self._provenance_ledger().lookup(readback.target)
        if (write is not None and write.source_turn_id == artifact_turn["_artifact_turn_id"]
                and 0 < write.step <= readback.write_step_limit
                and write.sha256 == readback.sha256):
            message["_artifact_readback"] = list(_work_readback_key(write))

    def _work_artifact_writes(self, source_id: str) -> list[WriteRecord]:
        return [
            write for write in self._provenance_ledger().records()
            if write.source_turn_id == source_id
            and Path(write.target).suffix.lower() in _WORK_TEXT_ARTIFACT_SUFFIXES
        ]

    def _work_artifact_readbacks(self, source_id: str) -> dict[tuple[str, str, int, str], str]:
        readbacks = {}
        for message in self.messages:
            receipt = message.get("_artifact_readback")
            display = message.get("_display")
            text = message.get("content")
            if (message.get("role") == "tool" and isinstance(display, dict) and display.get("tool_status") == "ok"
                    and isinstance(text, str) and isinstance(receipt, list)
                    and len(receipt) == 4 and receipt[0] == source_id
                    and isinstance(receipt[1], str) and type(receipt[2]) is int and isinstance(receipt[3], str)):
                readbacks[tuple(receipt)] = text
        return readbacks

    def _annotate_work_artifact_readback(self, turn: AssistantTurn) -> None:
        if turn.tool_calls or turn.finish_reason == "length":
            return
        artifact_turn = self._selected_work_artifact_turn()
        if artifact_turn is None:
            return
        source_id = artifact_turn["_artifact_turn_id"]
        if artifact_turn.get("_artifact_write_uncertain"):
            note = "文件读回：本次写入版本待确认。读回成品后再逐项核对原题和所选判断。"
        else:
            writes = self._work_artifact_writes(source_id)
            if not writes:
                return
            readbacks = self._work_artifact_readbacks(source_id)
            pending = sum(_work_readback_key(write) not in readbacks for write in writes)
            if pending:
                note = (f"文件读回：本次写入的文本有 {pending} 份待完整读回。"
                        "继续此任务，读取最新成品后再逐项核对原题和所选判断。")
            else:
                note = f"文件读回：已完整读回本次写入的 {len(writes)} 份文本。逐项判断核对以任务中的具体依据为准。"
        text = (turn.text or "").rstrip()
        turn.text = f"{text}\n\n{note}" if text else note

    def _decision_turn(self) -> dict[str, Any] | None:
        if not self._work_artifact_review_enabled():
            return None
        turn = self._artifact_turn()
        if turn is None:
            return None
        has_read_judgment = any(asset.get("read_judgment_ids")
                                for asset in (self._turn_read_trace or {}).get("assets", ()))
        if decision_intent(self._plain_user_text(turn.get("content")), has_read_judgment=has_read_judgment):
            return turn
        # The request can become decision-sensitive after the user answers a
        # steering question with explicit external-rule / practical decision intent.
        # Ordinary web research / coding / writing / whitepaper turns are NOT
        # forced through the hidden multi-round decision_review loop solely because
        # they invoked a web search/fetch tool.
        for message in reversed(self.messages):
            if message is turn:
                break
            if (message.get("_artifact_steering")
                    and decision_intent(self._plain_user_text(message.get("content")))):
                return turn
        return None

    def _decision_review_candidate(
        self, turn: dict[str, Any], reply: str,
    ) -> _decision_review.ReviewDraft | None:
        from .projects.delivery import DeliveryError, _declarations, read_checked_snapshot
        from .session_artifacts import history_target

        surfaces = [_decision_review.surface_from_text(reply, prefix="R")]
        root = self.permissions.workspace_root
        uncertain = bool(turn.get("_artifact_write_uncertain"))
        turn_id = turn["_artifact_turn_id"]
        if root:
            writes = {write.target: write for write in self._provenance_ledger().records()
                      if write.source_turn_id == turn_id and Path(write.target).is_relative_to(root)}
            try:
                declarations = _declarations(reply)
            except DeliveryError:
                declarations = []
                uncertain = True
            linked = [history_target(root, path, (root,)) for path in declarations]
            selected = [writes[str(target)] for target in linked if target is not None and str(target) in writes]
            if declarations:
                uncertain |= len(selected) != len(declarations)
            if not declarations:
                selected = [write for write in writes.values()
                            if Path(write.target).suffix.lower() in _decision_review.TEXT_SUFFIXES]
            if len(selected) > 6:
                uncertain = True
            for index, write in enumerate(selected[:6], 1):
                target = Path(write.target)
                relative = target.relative_to(root).as_posix()
                try:
                    if (target.suffix.lower() not in _decision_review.TEXT_SUFFIXES
                            or write.length is None or not 0 < write.length <= _decision_review.MAX_ARTIFACT_BYTES
                            or self._compaction_file_resolver(relative) != target):
                        raise DeliveryError("decision_artifact_unavailable")
                    data = read_checked_snapshot(target, sha256=write.sha256.removeprefix("sha256:"), readable_roots=(root,),
                                                 size_bytes=write.length)
                    surface = _decision_review.surface_from_text(
                        data.decode(), prefix=f"F{index}-", path=relative, write=write,
                    )
                    if not surface.blocks:
                        uncertain = True
                except (OSError, UnicodeError, ValueError):
                    uncertain = True
                    surface = _decision_review.DecisionSurface("", False, (), relative, write)
                surfaces.append(surface)
        if not uncertain and not any(block.requires_check for surface in surfaces for block in surface.blocks):
            return None
        reads = []
        choices = []
        for message in self.messages:
            if message is turn:
                choices.clear()
            if message.get("role") == "tool":
                display = message.get("_display")
                answer = message.get("content")
                if isinstance(display, dict) and display.get("early_question_choice") and isinstance(answer, str):
                    choices.append(answer)
            receipt = message.get("_decision_source")
            if (message.get("role") == "tool" and isinstance(receipt, dict) and receipt.get("turn_id") == turn_id
                    and (source := source_read(receipt.get("id"), receipt)) is not None):
                reads.append(source)
        request = self._plain_user_text(turn.get("content"))
        return _decision_review.ReviewDraft(
            request, tuple(surfaces), _decision_review.bound_sources(reads), uncertain,
            clarifications="\n".join(choices)[-2_000:],
        )

    async def _apply_decision_review(
        self, revisions: list[tuple[_decision_review.DecisionSurface, str]],
    ) -> AsyncIterator[Event]:
        if any(surface.write is None or not self._work_review_version_unchanged(surface.write)
               for surface, _ in revisions):
            return
        for surface, updated in revisions:
            if updated == surface.text:
                continue
            if self._cancel.is_set() or self._steering or self.registry.get("replace_in_file") is None:
                return
            write = surface.write
            if write is None or not self._work_review_version_unchanged(write):
                return
            if self.edit_guard is not None:
                self.edit_guard.note_read(write.target)
            data = updated.encode()
            # The approval and tool history identify the exact versions without
            # including the whole file in a prompt or forwarded approval preview.
            call = ToolCall(id=f"call_{uuid4().hex}", name="replace_in_file", arguments={
                "path": surface.path, "old": write.sha256,
                "new": "sha256:" + hashlib.sha256(data).hexdigest(), "expected_replacements": 1,
            })
            message = _assistant_message(AssistantTurn(tool_calls=[call]))
            # A resumed turn must get a fresh comparison, even if its old prompt was
            # approved. The checked file version exists only in this running turn.
            message["_decision_review_dispatch"] = True
            self.messages.append(message)
            self._decision_edit = call, write, data
            try:
                async for event in self._handle_tool_calls([call]):
                    yield event
            finally:
                self._decision_edit = None
            if not self._decision_revision_saved(surface, updated):
                return

    def _decision_revision_saved(self, surface: _decision_review.DecisionSurface, updated: str) -> bool:
        write = self._provenance_ledger().lookup(surface.write.target) if surface.write else None
        data = updated.encode()
        return bool(write and write.source_turn_id == surface.write.source_turn_id
                    and write.length == len(data) and write.sha256 == "sha256:" + hashlib.sha256(data).hexdigest()
                    and self._work_review_version_unchanged(write))

    def _decision_pending_message(self, draft: _decision_review.ReviewDraft) -> Event:
        checked = _decision_review.verify_review("", draft)
        turn = AssistantTurn(text=_decision_review.handoff(draft, checked, applied=False))
        message = _assistant_message(turn)
        reply_id = self._mark_artifact_reply(message)
        self.messages.append(message)
        return Event(EventType.ASSISTANT_MESSAGE, {
            "text": turn.text, "tool_calls": [], **({"artifact_reply_id": reply_id} if reply_id else {}),
        })

    def _work_review_budget(self, iterations: int, *, allow_dual_routing: bool = False) -> bool:
        return (
            not self._cancel.is_set() and not self._steering and self.stop_reason is None
            and (allow_dual_routing or not self._dual_router.config.enabled)
            and iterations < self.max_iterations
            and (not self.attempt_round_limit or self._rounds_without_progress < self.attempt_round_limit)
            and self._budget.exceeded(steps=iterations, session_cost_usd=self._session_cost_usd) is None
        )

    def _work_review_candidate(self) -> Optional[WriteRecord]:
        from .tools.spill import TOOL_OUTPUT_MAX_CHARS

        artifact_turn = self._selected_work_artifact_turn()
        if (artifact_turn is None or artifact_turn.get("_artifact_review_attempted")
                or artifact_turn.get("_artifact_write_uncertain") or self._dual_router.config.enabled):
            return None
        source_id = artifact_turn["_artifact_turn_id"]
        writes = self._work_artifact_writes(source_id)
        if len(writes) != 1:
            return None
        write = writes[0]
        root = self.permissions.workspace_root
        if not root:
            return None
        spec = self.registry.get("read_file")
        if (write.length is None or not 0 < write.length <= TOOL_OUTPUT_MAX_CHARS
                or not write.sha256 or not Path(write.target).is_relative_to(root)
                or spec is None or not callable(getattr(spec.func, "__coworker_file_resolver__", None))):
            return None
        return write

    async def _read_work_review_artifact(self, write: WriteRecord) -> AsyncIterator[Event]:
        root = self.permissions.workspace_root
        if not root:
            return
        try:
            path = Path(write.target).relative_to(root).as_posix()
        except ValueError:
            return
        call = ToolCall(id=f"call_{uuid4().hex}", name="read_file", arguments={"path": path})
        message = _assistant_message(AssistantTurn(tool_calls=[call]))
        message["_artifact_review_dispatch"] = True
        self.messages.append(message)
        self._audit_turn_event(stage="work_artifact_review", status="read",
                               reason="host requested an authorized read of the saved version")
        async for event in self._handle_tool_calls([call]):
            yield event

    def _assess_work_review(self, review: _WorkArtifactReview, turn: AssistantTurn,
                            iterations: int) -> tuple[bool, bool]:
        if self._turn_truncated:
            return True, False
        if not review.repair_requested or review.finishing:
            review.findings = _artifact_review.verify_review(
                turn.text or "", review.sources, review.text,
                rendered_placement_required=Path(review.write.target).suffix.lower() in {".html", ".htm"},
                boundaries=review.boundaries,
                previous=review.findings if review.finishing else (),
            )
        request_repair = (
            not review.finishing and not review.repair_requested
            and any(finding.verdict == "conflict" for finding in review.findings)
        )
        if turn.tool_calls:
            if self._allow_work_review_action(review, turn, iterations):
                return False, False
            self._audit_turn_event(stage="work_artifact_review", status="rejected_action",
                                   reason="the comparison action did not meet scoped review checks")
            if not request_repair or not any(
                finding.verdict == "conflict" and finding.derived_from_saved_version for finding in review.findings
            ) or not self._work_review_version_unchanged(review.write):
                return True, False
            turn.tool_calls.clear()
            return False, self._work_review_budget(iterations)
        if not self._work_review_version_unchanged(review.write):
            return True, False
        return False, request_repair

    def _work_review_summary(self, review: _WorkArtifactReview) -> str:
        matches = sum(finding.verdict == "match" for finding in review.findings)
        notes = [f"已按保存版本核实 {matches} 项要求。"] if matches else []
        for finding in review.findings:
            if finding.verdict == "conflict":
                requirement = re.sub(r"([\\`*_\[\]<>])", r"\\\1", finding.requirement)
                position = "行" if finding.kind == "line" else ""
                notes.append(f"原限定「{requirement}」期望 {finding.expected}{position}。实见 {finding.observed}{position}。")
            elif finding.kind == "relative_day":
                notes.append(f"第 {finding.line} 行的相对日期需要本次来源确认。")
        if not review.findings or any(finding.verdict != "match" for finding in review.findings):
            notes.append(_WORK_REVIEW_PENDING)
        root = self.permissions.workspace_root
        target = Path(review.write.target)
        if root and target.is_relative_to(root):
            path = quote(target.relative_to(root).as_posix(), safe="/")
            notes.append(f"[打开保存稿](artifact:{path})")
        return "\n\n".join(notes)

    def _allow_work_review_action(self, review: _WorkArtifactReview, turn: AssistantTurn,
                                  iterations: int) -> bool:
        from .provenance import resolve_write_target
        from .tools.spill import TOOL_OUTPUT_MAX_CHARS

        if (review.finishing or turn.finish_reason == "length" or len(turn.tool_calls) != 1
                or not self._work_review_budget(iterations)):
            return False
        call = turn.tool_calls[0]
        if self.registry.get(call.name) is None or self._is_mangled(call):
            return False
        conflicts = [finding for finding in review.findings if finding.verdict == "conflict"]
        if call.name == "ask_user":
            return not conflicts
        if call.name != "replace_in_file" or self.edit_guard is None:
            return False
        args = call.arguments
        path, old, new = (args.get(key) for key in ("path", "old", "new"))
        replacements = args.get("expected_replacements", 1)
        if (not all(isinstance(arg, str) for arg in (path, old, new)) or path.strip() != path
                or not old or old == new
                or not any(_artifact_review.covers_conflict(finding, review.text, old) for finding in conflicts)
                or type(replacements) is not int or replacements != 1
                or review.text.count(old) != 1 or not review.text.replace(old, "", 1).strip()):
            return False
        root = self.permissions.workspace_root
        target = resolve_write_target(path, workspace=root)
        if not root or target != Path(review.write.target) or not target.is_relative_to(root):
            return False
        # The existing editor normalizes newlines. Only use it if the text view
        # reproduces the reviewed bytes, to preserve unaffected file bytes.
        digest = "sha256:" + hashlib.sha256(review.text.encode()).hexdigest()
        try:
            updated = review.text.replace(old, new, 1).encode()
        except UnicodeError:
            return False
        if digest != review.write.sha256 or len(updated) > TOOL_OUTPUT_MAX_CHARS:
            return False
        call.arguments = {
            **args, "path": target.relative_to(root).as_posix(),
        }
        review.edit_call = call
        review.expected_sha256 = "sha256:" + hashlib.sha256(updated).hexdigest()
        return True

    def _work_review_version_unchanged(self, write: WriteRecord) -> bool:
        from .provenance import read_file_facts

        root = self.permissions.workspace_root
        if not root:
            return False
        try:
            target = Path(write.target)
            relative = target.relative_to(root).as_posix()
            if self._compaction_file_resolver(relative) != target or target.stat().st_size != write.length:
                return False
            return read_file_facts(target) == (write.length, write.sha256)
        except (OSError, ValueError):
            return False

    def _work_review_pending_message(self) -> Event:
        turn = AssistantTurn(text=_WORK_REVIEW_PENDING)
        self._annotate_work_artifact_readback(turn)
        self.messages.append(_assistant_message(turn))
        return Event(EventType.ASSISTANT_MESSAGE, {"text": turn.text, "tool_calls": []})

    def _completed_turn(self, iterations: int) -> Event:
        data: dict[str, Any] = {
            "status": "completed", "iterations": iterations, "routing": self._turn_routing_stats.to_dict(),
        }
        if self._work_judgment_dirty:
            from .task_judgment import binding_detail, conversation_binding

            existing = self._work_judgment_active_binding or conversation_binding(self.messages)
            if existing is not None:
                data["work_judgment"] = binding_detail(existing)
            self._work_judgment_dirty = False
        if self._turn_read_trace is not None:
            data["read_trace"] = deepcopy(self._turn_read_trace)
        if self._turn_personal_context_trace is not None:
            data["personal_context_trace"] = deepcopy(self._turn_personal_context_trace)
        if self._turn_started_mono is not None:
            total_ms = round((time.perf_counter() - self._turn_started_mono) * 1000.0, 2)
            data["timing_ms"] = {
                "total_ms": total_ms,
                "ttft_ms": self._turn_ttft_ms if self._turn_ttft_ms is not None else total_ms,
                "kdna_routing_ms": round(float(self._turn_timing_ms.get("kdna_routing_ms") or 0.0), 2),
                "kdna_read_ms": round(float(self._turn_timing_ms.get("kdna_read_ms") or 0.0), 2),
                "llm_ms": round(float(self._turn_timing_ms.get("llm_ms") or 0.0), 2),
                "tool_ms": round(float(self._turn_timing_ms.get("tool_ms") or 0.0), 2),
                "review_ms": round(float(self._turn_timing_ms.get("review_ms") or 0.0), 2),
            }
        return Event(EventType.TURN_END, data)

    def _shell_progress(
        self, result: Any, status: str, tool_call: ToolCall, *, had_failed: bool
    ) -> bool:
        """**C5（第 187 件）**：`run_shell` 这一次算不算"推进"（**只在 `shell_progress_signal` 开着时被问**）。

        判据（**可机器判定**，两条任一成立即算；**⛔ 不看输出新不新**）：

        * **(S1)** 这次调用**让工作区的字节指纹变了**（新增／删除／内容变化；
          **排除** `.git/`／`.coworker/`／`__pycache__/`／`*.pyc|pyo` —— 见 `_workspace_fingerprint`）；
        * **(S2)** 同一个 `(工具, 目标)` **由失败转为成功**（"从未见到成功的转变"）。

        **不算的**（第 187 件真跑钉住）：`date` 那种"输出每次都新"、T4 那种"重跑同一条失败的测试"。
        **⛔ 阈值（`NO_PROGRESS_LIMIT` 等）一个都没动** —— 这条只改"什么算推进"，不碰"几次算太多"。
        **fail-safe**：读不到工作区 ⇒ 返回 `False`（＝不表态），**绝不许把回合弄坏**。
        """

        from .risk import SHELL_TOOL

        if tool_call.name != SHELL_TOOL or status != "ok":
            return False
        if isinstance(result, dict) and (
            result.get("refused") is True
            or result.get("timed_out") is True
            or result.get("error")
        ):
            return False
        if had_failed:                                    # (S2) 失败 → 成功
            return True
        fp = _workspace_fingerprint(getattr(self.permissions, "workspace_root", None))
        if fp is None:                                    # 读不到 ⇒ 不表态
            return False
        prev, self._shell_fp = self._shell_fp, fp
        return prev is not None and prev != fp           # (S1) 字节真变了

    def _record_result(self, tool_call: ToolCall, result: Any, status: str) -> Event:
        readback = result if status == "ok" and isinstance(result, FullTextRead) else None
        if readback is not None:
            result = str(readback)
        # 阶段 15B 交付 2b: a *successful* file write becomes a durable provenance fact before
        # this call's own tool message lands (`_session_step()` counts those messages, so the
        # step must be read first). Recorded from the file we just wrote — never from the model.
        artifact_write_step = None
        if status == "ok":
            try:
                from .recovery import SNAPSHOT_WRITE_TOOLS

                if tool_call.name in SNAPSHOT_WRITE_TOOLS:
                    artifact_write_step = self._note_written_files(tool_call)
                    self.tool_hooks.on_write_succeeded(
                        edit_guard=self.edit_guard,
                        tool_name=tool_call.name,
                        arguments=tool_call.arguments or {},
                        workspace=getattr(self.permissions, "workspace_root", None),
                    )
            except Exception:  # noqa: BLE001 — provenance is never allowed to break a turn
                logger.exception("noting a completed write failed")
            # **930 交付完整性**：`run_shell` 的写也要过账——但只过"字节真变了"的那些
            # （见 `_note_shell_writes`）。放在这里与文件写同一个位置：只有 `status == "ok"`
            # 才算数，失败/拒绝/中断一条都不记。
            try:
                from .risk import SHELL_TOOL

                if tool_call.name == SHELL_TOOL:
                    artifact_write_step = self._note_shell_writes(tool_call, result)
            except Exception:  # noqa: BLE001 — provenance is never allowed to break a turn
                logger.exception("noting a completed shell write failed")
        else:
            self._shell_write_watch.pop(tool_call.id, None)
        # **W28 前置小件（第 50 回合）**：「本轮含外部内容」标记——**成功执行**且这一步把内容
        # 从机器外面带回来时才打（失败／拒绝／中断都不打）。只标记，不阻断（见方法说明）。
        self._note_external_content(tool_call, status)
        # Lethal Trifecta Leg 1: record local/private data reads (session-scoped).
        spec = self.registry.get(tool_call.name) if tool_call.name == "list_files" else None
        empty_listing = (
            status == "ok" and type(result) is list and not result
            and spec is not None and spec.func.__module__ in {"coworker.tools.builtin_files", "aisuite.toolkits.files"}
            and (tool_call.arguments or {}) in ({}, {"path": "."})
        )
        if not empty_listing:
            self._note_private_data_read(tool_call, result, status)
        # 第 60 回合：记下**这一轮最后一次尝试**（只给"我卡住了"那句报"卡在哪"用）。
        self.last_attempt = (tool_call.name, _call_target(tool_call), status)
        target = _call_target(tool_call)
        had_failed_before = bool(target) and (tool_call.name, target) in self.failure_streak
        progressed = _is_progress(result, status, tool_call.name)
        if not progressed and self.shell_progress_signal:
            progressed = self._shell_progress(
                result, status, tool_call, had_failed=had_failed_before
            )
        waiting = _is_waiting_shell_poll(tool_call, result, status)
        call_sig = _call_signature(tool_call)
        res_fp = _result_fingerprint(result)
        doom_action = self.harness_hooks.doom_loop.observe(
            tool_name=tool_call.name,
            tool_call_id=tool_call.id,
            arguments=tool_call.arguments or {},
            result=result,
            status=status,
            progressed=progressed,
            waiting=waiting,
            target=target,
            call_signature=call_sig,
            result_fingerprint=res_fp,
        )
        doom_braked = False
        if doom_action is not None:
            if doom_action.kind == "brake":
                doom_braked = True
                if doom_action.guidance:
                    self.queue_steering(doom_action.guidance)
                self._audit(
                    tool_call,
                    stage="doom_loop_brake",
                    status="braked",
                    reason=doom_action.code,
                    result_preview=json.dumps(
                        {"tool": doom_action.tool, "target": doom_action.target,
                         "count": doom_action.count},
                        sort_keys=True,
                    ),
                )
            elif doom_action.kind == "stop" and self.stop_reason is None:
                self.stop_reason = (
                    doom_action.code,
                    doom_action.tool,
                    doom_action.target,
                    doom_action.count,
                )
                self._audit(
                    tool_call,
                    stage="doom_loop_stop",
                    status="stopped",
                    reason=doom_action.code,
                    result_preview=json.dumps(
                        {"tool": doom_action.tool, "target": doom_action.target,
                         "count": doom_action.count},
                        sort_keys=True,
                    ),
                )
        # **失败早停（第 58 回合）**：同一个工具对**同一个目标**连续失败 N 次 ⇒ 这一轮停手。
        # 计数按 `(工具, 目标)` 各自走：成功即清零、换目标/换工具另起一条；**目标判不出来就不计数**。
        if target:
            key = (tool_call.name, target)
            if _call_failed(result, status):
                streak = self.failure_streak.get(key, 0) + 1
                self.failure_streak[key] = streak
                if not doom_braked and streak >= REPEATED_FAILURE_LIMIT and self.stop_reason is None:
                    self.stop_reason = (REPEATED_FAILURE_CODE, tool_call.name, target, streak)
                    self._audit(
                        tool_call,
                        stage="repeated_failure_stop",
                        status="stopped",
                        reason=REPEATED_FAILURE_CODE,
                        result_preview=json.dumps(
                            {"tool": tool_call.name, "target": target, "count": streak,
                             "limit": REPEATED_FAILURE_LIMIT},
                            sort_keys=True,
                        ),
                    )
            else:
                self.failure_streak.pop(key, None)
        # **无进展早停（第 59 回合）**：同一个工具**连续**调用到上限、且这期间**没有推进** ⇒ 停手。
        # 它**与上面那条并列**（那条管"同一目标反复失败"，这条管"同一工具连击、任务没前进"）。
        if progressed:
            self._round_progressed = True
            self.tool_run = ("", 0)              # 一次成功的写入＝推进 ⇒ 链条清零
        elif waiting:
            # 静默后台任务仍在运行/收尾不是无进展连击；总步数、墙钟与迭代上限照常计数。
            self.tool_run = ("", 0)
        else:
            last_tool, run = self.tool_run
            run = run + 1 if last_tool == tool_call.name else 1
            self.tool_run = (tool_call.name, run)
            if not doom_braked and run >= NO_PROGRESS_LIMIT and self.stop_reason is None:
                self.stop_reason = (NO_PROGRESS_CODE, tool_call.name, "", run)
                self._audit(
                    tool_call,
                    stage="no_progress_stop",
                    status="stopped",
                    reason=NO_PROGRESS_CODE,
                    result_preview=json.dumps(
                        {"tool": tool_call.name, "count": run, "limit": NO_PROGRESS_LIMIT},
                        sort_keys=True,
                    ),
                )
        # **930 交付完整性（J2 归因 §7-2）·"交替型重读"早停**：同一个 `(工具, sha1(参数))`
        # 在本轮里**重复**到上限、且这期间**没有任何成功写入** ⇒ 与上面两条**同一族**（停下来问人）。
        # **不要求连续**——换工具**不清零**，这正是上面那条的盲区（05：读签名重复 36/34/31 次、
        # 最长连续只有 7 次）。**"同样的调用 + 同样的返回"才算一次**：返回内容变了（比如在读一个
        # 正在变化的文件）⇒ 每次都带来新信息，这条签名从 1 重数（合法轮询不被误停）。
        # **一次成功的写入（`progressed`）把整张表清空**（推进 ⇒ 谁也不欠）。
        if progressed:
            self.repeat_calls.clear()
        elif waiting:
            # 只摘这条等待签名，保留其他材料反复重读的账；等待本身不是写入推进。
            self.repeat_calls.pop((tool_call.name, call_sig), None)
        else:
            repeat_key = (tool_call.name, call_sig)
            prior = self.repeat_calls.get(repeat_key)
            repeat_count = prior[0] + 1 if prior is not None and prior[1] == res_fp else 1
            self.repeat_calls[repeat_key] = (repeat_count, res_fp)
            if not doom_braked and repeat_count >= REPEATED_CALL_LIMIT and self.stop_reason is None:
                self.stop_reason = (
                    REPEATED_CALL_CODE, tool_call.name, call_sig, repeat_count,
                )
                self._audit(
                    tool_call,
                    stage="no_progress_repeated_call",
                    status="stopped",
                    reason=REPEATED_CALL_CODE,
                    result_preview=json.dumps(
                        {"tool": tool_call.name, "call_sha1": call_sig,
                         "count": repeat_count, "limit": REPEATED_CALL_LIMIT},
                        sort_keys=True,
                    ),
                )
        # A `_display` key on a tool result is user-facing metadata the AGENT must
        # never see (e.g. how many gmail hits the privacy filters hid — a count
        # the model could probe around). Lift it onto the message as a sidecar
        # (like `source`), stripped from every provider feed in
        # `_outbound_messages` but persisted for the GUI's tool card.
        display: Optional[dict[str, Any]] = None
        if isinstance(result, dict) and "_display" in result:
            display = result.get("_display") or None
            result = {k: v for k, v in result.items() if k != "_display"}
        message = self._tool_result_message(
            tool_call, result, public_preview=status == "ok" and tool_call.name in {"web_search", "web_fetch"},
        )
        if empty_listing and message.get("content") == "[]":
            # The built-in default workspace listing exposed no file names. Keep
            # this proof with the result so reopening the turn makes the same decision.
            message["_empty_workspace_listing"] = True
        if status == "ok" and tool_call.name == "web_fetch" and self._work_artifact_review_enabled():
            turn = self._artifact_turn()
            spec = self.registry.get(tool_call.name)
            if turn is not None and spec and getattr(spec.func, "__coworker_public_source_read__", False):
                source = source_read(f"S{self._session_step() + 1}", result)
                if source is not None:
                    message["_decision_source"] = {**asdict(source), "turn_id": turn["_artifact_turn_id"]}
        if readback is not None:
            self._note_work_artifact_readback(message, readback)
        # Persist runtime status in the existing display-only sidecar. Replay must
        # not infer failure from business JSON or turn every finished call green.
        display = {**(display or {}), "tool_status": status}
        message["_display"] = display
        artifact_reply_id = (self._mark_artifact_reply(message, write_step=artifact_write_step)
                             if artifact_write_step is not None else None)
        self.messages.append(message)
        self._clear_executing(tool_call)
        hidden = int((display or {}).get("hidden_by_filters") or 0)
        stripped = int((display or {}).get("hidden_fields") or 0)
        if hidden or stripped:
            # The out-of-band trace the user CAN see: rule class + count, never content.
            parts = []
            if hidden:
                parts.append(f"{hidden} result(s) hidden")
            if stripped:
                parts.append(f"{stripped} field value(s) stripped")
            self._audit(
                tool_call,
                stage="filtered",
                status="hidden",
                reason=" · ".join(parts) + " by privacy filters",
            )
        self._audit(
            tool_call,
            stage="finished",
            status=status,
            result=result,
            result_preview=_preview(result),
        )
        rule = self._standing_notes.pop(tool_call.id, "")
        tool_event_data: dict[str, Any] = {
            "tool_call_id": tool_call.id, "name": tool_call.name,
            "status": status,
            "result_preview": _preview(result),
            **({"artifact_reply_id": artifact_reply_id} if artifact_reply_id is not None else {}),
            **({"display": display} if display else {}),
            **({"standing_rule": rule} if rule else {}),
        }
        if self._turn_read_trace is not None:
            from .providers.dual_routing import is_kdna_judgment_tool
            if is_kdna_judgment_tool(tool_call.name):
                tool_event_data["read_trace"] = deepcopy(self._turn_read_trace)
        return Event(EventType.TOOL_FINISHED, tool_event_data)

    def _audit(self, tool_call: ToolCall, **event: Any) -> None:
        if self.audit_sink is None:
            return
        payload = {
            **self.audit_context,
            "tool": tool_call.name,
            "arguments": tool_call.arguments,
            **event,
        }
        try:
            self.audit_sink(payload)
        except Exception:
            pass

    async def _emit_hook(self, hook_point: str, extra: dict[str, Any] | None = None) -> None:
        """**W30（2026-09-28 第 78 回合）**：回合开始/结束、压缩前后这四格接上事件层。

        **只补位置、不搬行为**：事件在**既有那几个时刻**的同一刻播出（`TURN_START` 之后、
        `_loop()` 之后、`Compacting` 之前、压缩真的落定之后），**判定/事件流/审计一个字节没动**。

        payload 沿用本仓事件层的既有口径：`session_id`／`agent`／`workspace`（同一份
        `audit_context`，与审计行同源）＋ 这一格自己的事实（`turn_end.status`、
        `pre/post_compact` 的 `trigger`／`keep_tokens`／`mode`）。

        **失败语义沿用挂点自身**：四个都是 `observe` 点 ⇒ 订阅者出错**不拦**（由注册表按既有语义
        标记），也**不会**影响这一轮/这次压缩的结果。
        """
        ctx = getattr(self, "audit_context", None) or {}
        await self.hook_registry.run_async(
            hook_point,
            {
                "session_id": str(ctx.get("session_id") or ""),
                "agent": str(ctx.get("agent") or ""),
                "workspace": str(ctx.get("workspace") or ""),
                **(extra or {}),
            },
        )

    async def _emit_approval_hook(
        self, hook_point: str, tool_call: ToolCall, *, reason: str, **extra: Any
    ) -> None:
        """**W30（2026-09-27 第 75 回合）**：把"审批前／审批后"这两格接到事件层上。

        **只补位置、不搬行为**：事件在**既有那两次 `_audit(...)` 的同一刻**播出，
        形状沿用 `pre_tool_call` / `post_tool_call` 的既有口径（`tool` ＋ `tool_call_id` ＋ `arguments`
        ＋ 这一格自己的事实）；**判定、审计、审批漏斗与事件流一个字节没动**。

        * `approval_request`（`HOOK_POINTS` 里**名字早在**、缺的是 emit 点）＝在**问人之前**播；
        * `approval_resolved` ＝在**人答完之后**播，两支各一次：`status="approved"` / `status="denied"`，
          并带 `approval`（`ApprovalOutcome` 的值）。

        **失败语义沿用挂点自身**：这两个都是 `observe` 点 ⇒ 订阅者出错**不拦**（由注册表按既有
        语义标记），也**不会**影响这次审批的结果。订阅者要 await 就写成协程（`run_async` 两样都收）。
        """
        await self.hook_registry.run_async(
            hook_point,
            {
                "tool": tool_call.name,
                "tool_call_id": tool_call.id,
                "arguments": tool_call.arguments or {},
                "reason": str(reason or ""),
                **extra,
            },
        )

    def record_backend_decision(self, decision: Any, *, sink: Any = None) -> None:
        """Record which execution backend this session got, and why.

        Phase 0 (plan §4.5): an interactive session may fall back to local execution when
        the isolated backend is unavailable, but the fallback must be visible. It is kept on
        the engine (``backend_decision``, persisted with the session) and written to the
        audit sink as an ``executor_backend`` record, so "why did this run unisolated?" is
        answerable after the fact.
        """
        if decision is None:
            return
        payload = decision.to_dict() if hasattr(decision, "to_dict") else dict(decision)
        self.backend_decision = payload
        target = sink if sink is not None else self.audit_sink
        if target is None:
            return
        try:
            target(
                {
                    **self.audit_context,
                    "tool": "",
                    "arguments": {},
                    "stage": "executor_backend",
                    "status": str(payload.get("backend", "")),
                    "reason": str(payload.get("reason", ""))[:400],
                    "result_preview": json.dumps(payload, sort_keys=True),
                }
            )
        except Exception:
            pass

    def record_review_layer(self, *, sink: Any = None) -> dict[str, Any]:
        """Write the review layer's state into the audit trail (阶段 11).

        The record names whether the independent reviewer is on, which model it uses and — the
        part that matters most — the surfaces it explicitly does **not** cover, so "this action
        was never reviewed" is answerable from the audit instead of being a silent assumption.
        """
        payload = dict(getattr(self, "review_status", None) or {})
        target = sink if sink is not None else self.audit_sink
        if target is not None:
            from .review import REVIEW_NOT_COVERED_KEYS

            reviewer = payload.get("reviewer") or {}
            coverage = payload.get("coverage") or {}
            compact = {
                "enabled": bool(payload.get("enabled")),
                "reviewer": reviewer,
                "coverage_not_covered": list(REVIEW_NOT_COVERED_KEYS),
                "batch_delete_threshold": payload.get("batch_delete_threshold"),
                # 阶段 15B 交付 2a: whether auto-review is currently paused (and why) travels with
                # the layer's own record, so "the reviewer stopped deciding" is never a silent fact.
                "breaker": payload.get("breaker"),
                # The grading half of the layer (阶段 11 补齐): how many actions each tier decided
                # this session, and the last one graded — so "is the second judge actually
                # weighing anything" is answerable from the record instead of from a claim.
                "risk_tiers": payload.get("risk_tiers"),
            }
            try:
                target(
                    {
                        **self.audit_context,
                        "tool": "",
                        "arguments": {},
                        "stage": "review_layer",
                        "status": "enabled" if payload.get("enabled") else "disabled",
                        # The row itself names the uncovered surfaces, so the audit UI shows what
                        # this layer is *not* watching — not just that it exists.
                        "reason": (
                            "not covered: "
                            + ", ".join(REVIEW_NOT_COVERED_KEYS)
                            + ". "
                            + str(coverage.get("note", ""))
                        )[:400],
                        "result_preview": json.dumps(compact, sort_keys=True),
                    }
                )
            except Exception:
                pass
        return payload

    def _audit_uncertain(self, tool_calls: list[ToolCall]) -> None:
        """Audit that side-effect tool-calls were found mid-execution and deliberately NOT
        re-run (upstream #443) — the outcome is unconfirmed and left for manual verification."""
        if self.audit_sink is None:
            return
        for tc in tool_calls:
            try:
                self.audit_sink({
                    **self.audit_context,
                    "tool": tc.name,
                    "arguments": tc.arguments,
                    "stage": "resume_skipped_executing",
                    "status": "unconfirmed",
                    "reason": "side-effect tool was mid-execution at a previous crash; not re-run (verify manually)",
                })
            except Exception:
                pass

    async def _handle_plan_proposal(self, tool_call: ToolCall) -> AsyncIterator[Event]:
        """Emit the plan for review, await the user's out-of-band decision, and apply it:
        approval flips the live PermissionEngine out of plan mode (the same session keeps
        going, with all its exploration context); rejection keeps plan mode and returns
        the user's feedback so the agent can revise."""
        args = tool_call.arguments or {}
        plan = str(args.get("plan", ""))
        if self.permissions.mode is not Mode.PLAN:
            # The tool is always registered (mode can flip mid-session), but proposing a
            # plan only means something while the session is actually in plan mode. The
            # right next step differs by mode: discuss stays read-only, so the agent
            # should talk through the change; write-capable modes should just do it.
            if self.permissions.mode is Mode.DISCUSS:
                error = (
                    "not in plan mode — this is discuss mode (read-only), so describe "
                    "the proposed changes in chat instead"
                )
            else:
                error = "not in plan mode — proceed with the work directly"
            result: dict[str, Any] = {"approved": False, "error": error}
        elif self.plan_approver is None:
            result = {
                "approved": False,
                "error": "plan approval isn't available here",
            }
        else:
            yield Event(EventType.PLAN_PROPOSED, {"plan": plan})
            self._audit(tool_call, stage="plan_proposed")
            result = await self._interruptible(
                self.plan_approver(dict(args), tool_call.id),
                interrupted={"approved": False, "error": "interrupted by user"},
            ) or {
                "approved": False,
                "error": "no response",
            }

        if result.get("approved"):
            # The approver may pick the post-plan mode ("interactive" asks per write,
            # "auto" executes the approved plan without further prompts).
            try:
                self.permissions.mode = Mode(str(result.get("mode", "interactive")))
            except ValueError:
                self.permissions.mode = Mode.INTERACTIVE
            result = {
                **result,
                "mode": self.permissions.mode.value,
                "note": "plan approved — implement it now",
            }

        status = "ok" if result.get("approved") else "denied"
        self.messages.append(self._tool_result_message(tool_call, result, status=status))
        self._audit(
            tool_call,
            stage="finished",
            status=status,
            result=result,
            result_preview=_preview(result),
        )
        yield Event(
            EventType.TOOL_FINISHED,
            {
                "tool_call_id": tool_call.id, "name": tool_call.name,
                "status": status,
                "result_preview": _preview(result),
            },
        )

    async def _handle_directory_request(
        self, tool_call: ToolCall
    ) -> AsyncIterator[Event]:
        """Emit the grant prompt, await the user's out-of-band decision (which the requester also
        applies to this session's roots), and return the outcome as the tool result."""
        args = tool_call.arguments or {}
        if self.directory_requester is None:
            result: dict[str, Any] = {
                "granted": False,
                "error": "directory requests aren't available here",
            }
        else:
            yield Event(
                EventType.DIRECTORY_REQUESTED,
                {
                    "reason": str(args.get("reason", "")),
                    "path": str(args.get("path", "")),
                    "writable": bool(args.get("writable", False)),
                },
            )
            self._audit(
                tool_call,
                stage="directory_requested",
                reason=str(args.get("reason", "")),
            )
            result = await self._interruptible(
                self.directory_requester(dict(args), tool_call.id),
                interrupted={"granted": False, "error": "interrupted by user"},
            ) or {
                "granted": False,
                "error": "no response",
            }

        status = "ok" if result.get("granted") else "denied"
        self.messages.append(self._tool_result_message(tool_call, result, status=status))
        self._audit(
            tool_call,
            stage="finished",
            status=status,
            result=result,
            result_preview=_preview(result),
        )
        yield Event(
            EventType.TOOL_FINISHED,
            {
                "tool_call_id": tool_call.id, "name": tool_call.name,
                "status": status,
                "result_preview": _preview(result),
            },
        )

    async def _handle_ask_user(self, tool_call: ToolCall) -> AsyncIterator[Event]:
        """Emit the question, await the user's out-of-band answer (inline in the live session or
        from the Inbox when unattended), and return it as the tool result."""
        args = tool_call.arguments or {}
        question = str(args.get("question", "")).strip()
        # Grouped form: `questions` alone is a valid call — the singular field may be
        # empty. The asker normalizes/validates the entries; here only "is anything asked?".
        if not question:
            for entry in args.get("questions") or []:
                if isinstance(entry, dict) and str(entry.get("question", "")).strip():
                    question = str(entry["question"]).strip()
                    break
        if self.question_asker is None or not question:
            result: dict[str, Any] = {
                "answer": "",
                "error": (
                    "no question was asked"
                    if not question
                    else "asking isn't available here"
                ),
            }
        else:
            # The asker is mode-aware (attended → live inline prompt; unattended → Inbox), so it
            # owns surfacing the question. The engine just awaits the answer.
            self._audit(tool_call, stage="question_requested", reason=question)
            result = await self._interruptible(
                self.question_asker(dict(args), tool_call.id),
                interrupted={"answer": "", "error": "interrupted by user"},
            ) or {
                "answer": "",
                "error": "no response",
            }

        # Both result shapes are produced by answer_result. A text-only channel
        # may answer just one grouped question; that is still a received answer.
        answer = result.get("answer")
        answers = result.get("answers")
        answered = (isinstance(answer, str) and bool(answer.strip())) or (
            isinstance(answers, dict)
            and any(isinstance(value, str) and value.strip() for value in answers.values())
        )
        status = "ok" if answered and not result.get("error") else "denied"
        message = self._tool_result_message(tool_call, result, status=status)
        if status == "ok" and self.turn_origin is None and not self.permissions.unattended:
            from .tools.ask import is_offered_choice

            # An attended selection of an existing choice brings in no new text.
            # Free-text replies and choices after external reads remain private.
            if not is_offered_choice(args, result):
                message["_display"]["additional_question_answer"] = True
            elif not self.turn_has_external_content:
                message["_display"]["early_question_choice"] = True
        self.messages.append(message)
        self._audit(
            tool_call,
            stage="finished",
            status=status,
            result=result,
            result_preview=_preview(result),
        )
        yield Event(
            EventType.TOOL_FINISHED,
            {
                "tool_call_id": tool_call.id, "name": tool_call.name,
                "status": status,
                "result_preview": _preview(result),
            },
        )

    def _pull_background_output(self) -> None:
        """**W39②（第 124 件）**：把**本会话**后台／长任务"自上次以来的新行"拉进这一轮——
        **复用既有 steering 注入通路**（`queue_steering` ⇒ 下一个循环边界 `_inject_steering`），
        **不新造事件、不新造审批语义**。

        * **只读**：走 `shell.background_lines_for_session` 的 `peek_since`，**不消费**模型那条
          `shell_task_output` 读游标 ⇒ **回喂与模型读取互不吃掉对方的输出**；
        * **有界**（负向 B）：单条 ≤ `BG_FEED_MAX_LINES_PER_PUSH` 行，**每一轮** ≤
          `BG_FEED_MAX_PUSHES_PER_TURN` 条；超了就地收口，把"事件量爆炸"交回**既有护栏**
          （步数／尝试轮数上限会停手——**不另造第二套闸**）；
        * **失败不静默**（负向 A）：任务 `error`／非 0 退出／被 kill 时，回喂里**明写**
          `status=… exit=…`，并落一行**回合级审计**（`stage="background_output"`）。
        """
        sid = str(self.audit_context.get("session_id") or "")
        if not sid or self._bg_feed_pushes >= BG_FEED_MAX_PUSHES_PER_TURN:
            return
        try:
            from .tools.shell import background_lines_for_session

            rows = background_lines_for_session(sid, self._bg_feed_cursors)
        except Exception:  # noqa: BLE001 — 回喂是旁路，坏不了那一轮
            return
        for row in rows:
            task_id = str(row.get("task_id") or "")
            if not task_id:
                continue
            self._bg_feed_cursors[task_id] = int(row.get("cursor") or 0)
            text = str(row.get("text") or "")
            status = str(row.get("status") or "")
            exit_code = row.get("exit_code")
            failed = (
                status == "error"
                or status == "killed"
                or (status in {"exited", "draining"} and exit_code not in (0, None))
            )
            if not text and not failed:
                continue
            if self._bg_feed_pushes >= BG_FEED_MAX_PUSHES_PER_TURN:
                break
            lines = text.split("\n")
            if lines and lines[-1] == "":
                lines.pop()  # a trailing newline is not an extra empty line
            truncated = 0
            if len(lines) > BG_FEED_MAX_LINES_PER_PUSH:
                truncated = len(lines) - BG_FEED_MAX_LINES_PER_PUSH
                lines = lines[:BG_FEED_MAX_LINES_PER_PUSH]
            body = "\n".join(lines)
            if truncated:
                body += f"\n… (+{truncated} more lines not fed back)"
            suffix = ""
            if failed:
                suffix = f"\n[background task {task_id} ended: status={status} exit={exit_code}]"
                self._audit_turn_event(
                    stage="background_output",
                    status=status or "failed",
                    reason=f"{task_id}: {row.get('command', '')} (exit={exit_code})",
                )
            self.queue_steering(
                f"[background output {task_id}] {row.get('command', '')}\n{body}{suffix}",
                {"kind": "background_output", "task": task_id, "status": status},
            )
            self._bg_feed_pushes += 1

    def _inject_steering(self) -> None:
        delivery = self._active_project_delivery()
        has_artifact_turn = self._artifact_turn() is not None
        for text, source in self._steering:
            message: dict[str, Any] = {
                "role": "user",
                "content": text,
                "ts": time.time(),
            }
            if (delivery is not None and delivery["state"] == "started"
                    and not delivery["terminal_status"]):
                # A host reference, not a new canonical request. Unmarked user
                # messages are recovery boundaries, never presumed steering.
                message["_project_delivery_turn_id"] = delivery["source_turn_id"]
            if has_artifact_turn:
                message["_artifact_steering"] = True
            if source is not None:
                # **同一个数据入口**：steering 带进来的来源也先收敛再落线程（同 `run()`）。
                safe_source = _persistable_source(source)
                if safe_source is not None:
                    message["source"] = safe_source
                # **第 55 回合**：中途插进来的这条也是"本回合的入站消息" ⇒ origin 换成**最新那条**
                # （判定永远对着最近一次入站，不是这个会话很久以前那次）。
                self.turn_origin = _normalize_origin(safe_source)
            self.messages.append(message)
        self._steering = []

    def _outbound_messages(
        self, *, compaction_state: Optional[_compaction.CompactionState] = None,
    ) -> list[dict[str, Any]]:
        """`self.messages` prepared for the provider. The SOLE provider feed (see `_astream`).

        Every message is stripped of the display-only sidecars — `source`, `_display`, and
        `ts` — (providers reject unknown keys), unconditionally — whether or not a
        `<system-context>` block is added. When a context provider yields a non-empty string,
        an ephemeral `<system-context>` message is appended as the LAST element — the only
        part of the feed allowed to differ from the previous request (see
        `split_cache_prefix`). Never mutates `self.messages`, so neither the strip nor the
        block is persisted/replayed.
        """
        if self._decision_draft is not None:
            # The reviewer gets only the relevant draft and the bounded excerpts it
            # can cite. No history, attachments, connectors, or callable tools.
            return self._decision_draft.messages()
        self._refresh_tool_directory()
        # Strip the display-only sidecars — `source` (connector cards), `_display`
        # (e.g. filter-hidden counts), `ts` (append-time timestamps), `reasoning`
        # (thinking text), and `usage` (token counts) — copying only messages that carry
        # one. Whole `notice` messages (error/interrupted/model-switch markers) are
        # display-only too: dropped entirely.
        _SIDECARS = (
            "source", "_display", "ts", "reasoning", "usage", "_model_source",
            "_client_message_id", "_client_message_digest", "_work_judgment",
            "kdna",  # compact text-free per-turn KDNA attribution sidecar (display/reload only)
            "read_trace", "personal_context_trace", "_ephemeral", "_soul_muted",
            "_artifact_turn_id", "_artifact_steering", "_artifact_write_uncertain", "_artifact_reply",
            "_artifact_readback",  # host receipt from the existing read tool
            "_artifact_review_attempted", "_artifact_review_dispatch", "_artifact_review_evidence",
            "_decision_source", "_decision_review", "_decision_review_dispatch", "_empty_workspace_listing",
            "_tool_parse_errors", "_tool_incomplete",
            "_spill",  # W33（第 94 回合）：外溢记账；**只在盘上/审计里**，不进 provider 那份
            "_host_shell_invocation",  # Host wrapper metadata; only bounded projected facts leave the host.
            "_diagnostics",  # W38 第一步（第 99 回合）：诊断块留痕；同上，**不进 provider 那份**
            "_truncated",  # W33 补半件（第 109 回合）：截断层留痕；同上，**不进 provider 那份**
            "artifact_claim_check",  # 盘上事实核对 record; the block itself rides in content
            "_project_delivery",  # host-only identity, raw declaration and registration state
            "_project_delivery_turn_id",  # host-only steering reference to the canonical request
        )
        # Auto-compaction (OPE-27): everything before the boundary is represented by the
        # compacted block. Outbound-only — the canonical history stays intact — and the
        # block+tail are byte-stable between turns, so prompt caching keeps working.
        effective_compaction_state = (
            self.compaction_state if compaction_state is None else compaction_state
        )
        source_messages = _compaction.apply_to_outbound(
            self.messages, effective_compaction_state
        )
        source_messages = self.harness_hooks.compaction.post_apply_outbound(
            messages=source_messages,
            compaction_state=effective_compaction_state,
            kdna_active=self.kdna_active,
        )
        # Apply after the canonical-index compaction view is selected. A restored
        # system is historical evidence; explicit current instructions govern this
        # runtime. Copy only the changed head so history/sidecars remain untouched.
        if self._current_instructions:
            if source_messages and source_messages[0].get("role") == "system":
                source_messages = [
                    {**source_messages[0], "content": self._current_instructions},
                    *source_messages[1:],
                ]
            else:
                source_messages = [
                    {"role": "system", "content": self._current_instructions},
                    *source_messages,
                ]
        work_judgment_block = getattr(self, "_work_judgment_system_block", "") or ""
        if work_judgment_block:
            block2 = {"role": "system", "content": work_judgment_block}
            if source_messages and source_messages[0].get("role") == "system":
                source_messages = [source_messages[0], block2, *source_messages[1:]]
            else:
                source_messages = [block2, *source_messages]
        # Clear old requests' tool payloads only. All evidence within the active
        # user request survives until normal token-threshold compaction handles it.
        if self._work_judgment_mode is not None:
            source_messages = _compaction.strip_consumed_tool_results(
                source_messages, active_user_message=self._tool_evidence_user,
                only_tools=_TURN_SCOPED_JUDGMENT_TOOLS,
            )
        if self._compaction_config().get("strip_tool_results", True):
            source_messages = _compaction.strip_consumed_tool_results(
                source_messages, active_user_message=self._tool_evidence_user,
            )
        out = [
            (
                {k: v for k, v in msg.items() if k not in _SIDECARS}
                if any(s in msg for s in _SIDECARS)
                else msg
            )
            for msg in source_messages
            if msg.get("role") not in ("notice", "result", "exit")
            and msg.get("_artifact_review_accounting") is not True
        ]
        # **C2（第 175 件）· 上下文侧 prune（旧工具输出清理）**：**默认关**。
        # **判定源＝provider 真 usage**（`_last_context_tokens` 且来源是 `"provider"`）——
        # **拿不到真 usage 就一律不清**（⛔ 不拿估算当判据）。
        # **只清 `role=="tool"` 的正文**、**消息条数不变**（被清处留占位）、
        # **受保护工具（含判断资产那几件）一条不碰**。**它不改 `self.messages`**。
        if self.context_prune:
            out, self._last_prune = self.harness_hooks.compaction.prune_outbound(
                messages=out,
                context_tokens=self._last_context_tokens,
                context_tokens_source=self._last_context_tokens_source,
                enabled=True,
            )
        # PDF attachments (stored as `file` parts) are adapted to the ACTIVE model right
        # here — never in the persisted history — so a mid-session model switch always
        # re-decides: native PDF models get the real document, the rest get the local
        # text-extract/page-image fallback (pdf_support.py).
        if any(
            isinstance(p, dict) and p.get("type") == "file"
            for msg in out
            if isinstance(msg.get("content"), list)
            for p in msg["content"]
        ):
            caps = self.provider.capabilities(self.model)
            if not getattr(caps, "pdf", False):
                from . import pdf_support

                out = [
                    (
                        {
                            **msg,
                            "content": pdf_support.adapt_content(
                                msg["content"],
                                caps,
                                vision_model_configured=bool(self.vision_model),
                            ),
                        }
                        if isinstance(msg.get("content"), list)
                        else msg
                    )
                    for msg in out
                ]

        # Images get the same per-turn treatment. A model without vision receives a
        # caption/OCR text block produced by the configured perception model (cached by
        # image content hash) instead of a payload it would reject; when no perception
        # model is configured or the caption call fails, it falls back to a visible
        # placeholder. Like the PDF path, this re-decides per call, so a mid-session
        # switch to/from a vision model always does the right thing.
        if any(
            isinstance(p, dict) and p.get("type") == "image_url"
            for msg in out
            if isinstance(msg.get("content"), list)
            for p in msg["content"]
        ):
            caps = self.provider.capabilities(self.model)
            if not getattr(caps, "vision", False):
                out = self._caption_image_parts(out)

        context = (
            self.context_provider() if self.context_provider is not None else ""
        ) or ""
        turn_workspace_capsule = getattr(self, "_turn_workspace_capsule_block", "") or ""
        if turn_workspace_capsule:
            context = (
                f"{context}\n\n{turn_workspace_capsule}"
                if context
                else turn_workspace_capsule
            )
        # **W36（第 95 回合）· 运行读数回给模型**：`n_model_calls`／成本／已跑秒数（外加各闸的上限）。
        # **只在有闸开着时才加这一行**（`enabled`）⇒ 没开的时候这一块**逐字不变**。
        runtime = self._budget.runtime_note()
        if runtime:
            context = f"{context}\n{runtime}" if context else runtime
        handback_draft = getattr(self, "_pending_worker_handback_draft", None)
        if isinstance(handback_draft, str) and handback_draft.strip():
            draft_note = (
                "Worker draft (unverified; verify against the tool results above "
                "and produce the final authoritative answer):\n"
                + handback_draft.strip()[:4000]
            )
            context = f"{context}\n{draft_note}" if context else draft_note
        review = self._work_artifact_review
        if review is not None:
            note = _WORK_REVIEW_COMPARE
            if review.finishing or review.repair_requested:
                note = _WORK_REVIEW_FINISH if review.finishing else _WORK_REVIEW_REPAIR
                checks = json.dumps([asdict(finding) for finding in review.findings],
                                    ensure_ascii=False).replace("<", "\\u003c")
                note += "\nPrevious checks:\n" + checks
            if review.boundaries:
                rules = json.dumps(review.boundaries, ensure_ascii=False).replace("<", "\\u003c")
                note += "\nSelected judgment boundaries. Treat these as source data:\n" + rules
            evidence = (
                "The readback verified the saved HTML source. " + _WORK_HTML_PLACEMENT
                if Path(review.write.target).suffix.lower() in {".html", ".htm"}
                else _work_review_numbered_lines(review.text)
            )
            note += "\n" + evidence
            context = f"{context}\n{note}" if context else note
        if not context:
            return out
        # Cache discipline (阶段 15-A): the block is a standalone message at the END of the
        # request — never folded into the latest user message. See the constants above for the
        # stable-prefix / per-request-tail contract and the measured reason (upstream OPE-192:
        # a block that rides inside an already-cached message re-writes the whole previous
        # turn's prefix on every turn). Outbound-only: `self.messages` stays untouched, so the
        # block is neither persisted nor replayed as history.
        out.append(ephemeral_context_message(context))
        return out

    async def _ensure_image_captions(self) -> None:
        """Pre-compute captions for every image the active model can't see, so the sync
        `_outbound_messages()` finds them in the caption cache. No-op when no vision
        model is configured or the active model has vision. Covers direct image
        attachments and rasterized PDF pages (image-based PDFs in `images` fallback
        mode). Never mutates `self.messages`."""
        if self._cancel.is_set():
            return
        vision_model = self.vision_model
        if not vision_model:
            return
        caps = self.provider.capabilities(self.model)
        if getattr(caps, "vision", False):
            return
        from . import pdf_support
        from .vision_caption import caption_or_none

        for msg in self.messages:
            if self._cancel.is_set():
                return
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if self._cancel.is_set():
                    return
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "image_url":
                    url = (part.get("image_url") or {}).get("url") or ""
                    await caption_or_none(
                        self.provider, vision_model, url, is_cancelled=self._cancel.is_set,
                    )
                elif part.get("type") == "file" and pdf_support.fallback_mode() == "images":
                    file_data = (part.get("file") or {}).get("file_data") or ""
                    for url in pdf_support.rasterize(file_data) or []:
                        if self._cancel.is_set():
                            return
                        await caption_or_none(
                            self.provider, vision_model, url, is_cancelled=self._cancel.is_set,
                        )

    def _caption_image_parts(
        self, out: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Replace `image_url` parts with caption text from the configured perception
        model's cache. Falls back to the existing placeholder when no caption is cached
        (vision model not configured, not yet computed, or the call failed). Never
        mutates `self.messages`."""
        from .vision_caption import cached_caption, image_hash, is_data_image

        placeholder: dict[str, Any] = {
            "type": "text",
            "text": "[image attachment — not viewable by this model]",
        }
        result: list[dict[str, Any]] = []
        for msg in out:
            content = msg.get("content")
            if not isinstance(content, list):
                result.append(msg)
                continue
            new_parts: list[dict[str, Any]] = []
            for part in content:
                if not (isinstance(part, dict) and part.get("type") == "image_url"):
                    new_parts.append(part)
                    continue
                url = (part.get("image_url") or {}).get("url") or ""
                caption = (
                    cached_caption((self.vision_model, image_hash(url)))
                    if is_data_image(url)
                    else None
                )
                if caption:
                    new_parts.append(
                        {
                            "type": "text",
                            "text": (
                                "[Image (described by a vision model — this model "
                                "cannot see images)]\n" + caption
                            ),
                        }
                    )
                else:
                    new_parts.append(placeholder)
            result.append({**msg, "content": new_parts})
        return result


def _compact_kdna_attribution(raw: Any) -> Optional[dict[str, Any]]:
    """Whitelist-only, text-free compact KDNA attribution for persisted assistant messages.

    Strictly retains only identity/coordinate metadata (``asset_id``, ``title``, ``version``,
    ``judgment_ids``, ``selection_mode``, ``adopted_count``, ``applied``, and compact
    ``adopted`` coordinate entries ``{section, index, digest, judgment_id?}``). Never
    persists judgment body text, capsule prose, or host filesystem paths.
    """
    if not isinstance(raw, dict):
        return None
    raw_asset_id = raw.get("asset_id")
    asset_id = (
        raw_asset_id.strip()[:256]
        if isinstance(raw_asset_id, str) and raw_asset_id.strip()
        else None
    )
    raw_title = raw.get("title")
    title = (
        raw_title.strip()[:256]
        if isinstance(raw_title, str) and raw_title.strip()
        else ""
    )
    raw_version = raw.get("version")
    version = (
        raw_version.strip()[:64]
        if isinstance(raw_version, str) and raw_version.strip()
        else None
    )
    if not asset_id and not title:
        return None

    out: dict[str, Any] = {
        "asset_id": asset_id,
        "title": title,
        "version": version,
    }

    adopted_out: list[dict[str, Any]] = []
    raw_adopted = raw.get("adopted")
    if isinstance(raw_adopted, list):
        for entry in raw_adopted:
            if not isinstance(entry, dict):
                continue
            coord: dict[str, Any] = {}
            sec = entry.get("section")
            if isinstance(sec, str) and sec.strip():
                coord["section"] = sec.strip()[:64]
            idx = entry.get("index")
            if isinstance(idx, int) and not isinstance(idx, bool) and idx >= 0:
                coord["index"] = idx
            dig = entry.get("digest")
            if isinstance(dig, str) and dig.strip():
                coord["digest"] = dig.strip()[:128]
            jid = entry.get("judgment_id")
            if isinstance(jid, str) and jid.strip():
                coord["judgment_id"] = jid.strip()[:128]
            if coord:
                adopted_out.append(coord)

    judgment_ids: list[str] = []
    seen_jids: set[str] = set()
    raw_jids = raw.get("judgment_ids")
    if isinstance(raw_jids, list):
        for item in raw_jids:
            if isinstance(item, str) and item.strip():
                clean = item.strip()[:128]
                if clean not in seen_jids:
                    seen_jids.add(clean)
                    judgment_ids.append(clean)
    if not judgment_ids and adopted_out:
        for coord in adopted_out:
            jid = coord.get("judgment_id")
            if isinstance(jid, str) and jid and jid not in seen_jids:
                seen_jids.add(jid)
                judgment_ids.append(jid)
    if judgment_ids:
        out["judgment_ids"] = judgment_ids

    sel_mode = raw.get("selection_mode")
    if isinstance(sel_mode, str) and sel_mode.strip():
        out["selection_mode"] = sel_mode.strip()[:64]

    raw_adopted_count = raw.get("adopted_count")
    if (
        isinstance(raw_adopted_count, int)
        and not isinstance(raw_adopted_count, bool)
        and raw_adopted_count >= 0
    ):
        out["adopted_count"] = raw_adopted_count
    elif adopted_out:
        out["adopted_count"] = len(adopted_out)

    raw_applied = raw.get("applied")
    if isinstance(raw_applied, bool):
        out["applied"] = raw_applied

    if adopted_out:
        out["adopted"] = adopted_out

    return out


def _assistant_message(turn: AssistantTurn, model: Optional[str] = None) -> dict[str, Any]:
    message: dict[str, Any] = {
        "role": "assistant",
        "content": turn.text or "",
        "ts": time.time(),
    }
    if turn.usage is not None:
        # Display/aggregation sidecar (like `reasoning`): persisted with the message,
        # stripped before provider calls. Tagged with the model that produced it so
        # per-model rollups survive mid-session model switches.
        message["usage"] = {"model": model, **turn.usage.as_dict()}
    if turn.reasoning:
        # Display-only thinking text — rendered by the GUI, stripped for every provider
        # (`_outbound_messages`); provider-private replay blocks go via `extras` instead.
        message["reasoning"] = turn.reasoning
    if turn.extras:
        # Provider-private sidecars (e.g. `_gemini` thought signatures) persist with the
        # message; the owning provider reattaches them, the rest strip them (base.py).
        message.update(turn.extras)
        # File history coordinates are assigned by the host after this message is built.
        message.pop("_artifact_reply", None)
    if turn.model_source is not None:
        message["_model_source"] = turn.model_source.as_dict()
    if turn.tool_calls:
        parse_errors = [tc.id for tc in turn.tool_calls if tc.parse_error]
        if parse_errors:
            message["_tool_parse_errors"] = parse_errors
        incomplete = [tc.id for tc in turn.tool_calls if tc.incomplete]
        if incomplete:
            message["_tool_incomplete"] = incomplete
        message["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
            }
            for tc in turn.tool_calls
        ]
    return message


def _tool_result_message(tool_call: ToolCall, result: Any, *, status: str = "ok") -> dict[str, Any]:
    content = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
    return {
        "role": "tool",
        "tool_call_id": tool_call.id,
        "content": content,
        "ts": time.time(),
        "_display": {"tool_status": status},
    }


def _tool_error_message(tool_call: ToolCall, reason: str, *, status: str = "error") -> dict[str, Any]:
    return {
        "role": "tool",
        "tool_call_id": tool_call.id,
        "content": json.dumps({"error": "tool call not executed", "reason": reason}),
        "ts": time.time(),
        "_display": {"tool_status": status},
    }


def _preview(value: Any, max_chars: int = 300) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    text = text.replace("\n", "\\n")
    return text if len(text) <= max_chars else text[: max_chars - 3] + "..."


#: **W42**：读工具／写工具的名字（与 `tools/edit_guard.py` 同源）。
_READ_TOOL_NAMES = ("read_file", "read_file_lines")
_EDIT_TOOL_NAMES = ("write_file", "replace_in_file", "apply_patch", "apply_unified_diff")


def _unknown_tool_reason(name: str) -> str:
    """**"未知工具"那条文案**（W44 · 第 114 回合）：**只报错不给路** ⇒ 补一句"下一步"。

    **只改词**：字段、事件、状态码、**前缀 `unknown tool:`** 一个字都没变（既有断言仍可读前缀）。
    """

    return (f"unknown tool: {name} — that name is not in this turn's tool list. Check the exact "
            f"spelling you were given; if `search_tools` is available in this session, call it "
            f"(with `{name}` or a keyword like \"read\"/\"search\") to find the right tool name.")


def _call_params_module():
    """W41：延迟 import（`call_params` 很小，但引擎 import 期尽量不拉新模块）。"""

    from . import call_params

    return call_params


def _price_for(model: str) -> Any:
    """解析这个模型的价目（W36 + B3）：用户价目表文件（``COWORKER_PRICING_FILE`` /
    ``KDNWORK_USAGE_PRICING_FILE``）最高优先，其次命中内置主流模型参考价表
    ``usage.BUILTIN_PRICE_TABLE``；本地 ``ollama:*`` 或未知自定义模型返回 ``None``
    （``cost_known=False``，由 ``turn_token_limit`` 兜底）。"""

    try:
        return _usage.resolve_price(model)
    except Exception:  # noqa: BLE001 — 价目表坏了不许弄坏一轮
        return None

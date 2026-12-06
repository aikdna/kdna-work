"""The normal Cowork provider gets personal judgments only for the turn that uses them."""

from contextlib import asynccontextmanager
from unittest.mock import Mock

import pytest

from coworker.attachments import build_user_message
from coworker.events import EventType
from coworker.providers import AssistantTurn, ToolCall
from coworker.server import SessionManager
from coworker.tools.kdna_protection import KeyringKeyStore
from test_work_judgment_modes import ScriptedProvider, _seed_library


ASSET_ID = "writing.style"
TITLE = "极简沟通写作原则"
JUDGMENT_ID = "j-writing-1"
RULE = f"Core judgment rule from {TITLE} ({JUDGMENT_ID})"
CONVERSION = "把 135 分钟换算成几小时几分钟。"
CONVERSION_REPLY = "135 分钟等于 2 小时 15 分钟。"
NAMED_REQUEST = f"请根据《{TITLE}》原文，告诉我这份文件给出了哪条判断。"
NAMED_REPLY = f"原件列出了写作判断 {JUDGMENT_ID}。"
SESSION_ID = "turn-scope"


@pytest.fixture(autouse=True)
def offline_key_store(monkeypatch):
    keychain = Mock(side_effect=AssertionError("unexpected key-store request"))
    monkeypatch.setattr(KeyringKeyStore, "_resolve_keyring", keychain)
    yield
    keychain.assert_not_called()


def _library(tmp_path, monkeypatch, asset_ids):
    library = _seed_library(tmp_path)
    index, _ = library._read_index()
    index["assets"] = [entry for entry in index["assets"] if entry["asset_id"] in asset_ids]
    library._write_index(index)
    monkeypatch.setattr(library, "builtin_assets", lambda: [])
    monkeypatch.setattr(library, "native_read", Mock(wraps=library.native_read))
    return library


@asynccontextmanager
async def _work(tmp_path, library, provider):
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    manager = SessionManager(
        workspace=workspace, data_dir=tmp_path / "state", provider=provider, model="local:fixture",
    )
    manager._kdna_library = library
    try:
        yield manager, manager.get_engine(SESSION_ID, agent="cowork")
    finally:
        await manager.aclose()


async def _ask(engine, provider, request, reply, *, selection=None, display=None):
    before = len(provider.inputs)
    # Follow-up messages normally omit the field when the composer choice has not changed.
    options = {} if selection is None else {"judgment_selection": selection}
    events = [event async for event in engine.run(request, display=display, **options)]
    assert events[-1].type == EventType.TURN_END
    assert events[-1].data["status"] == "completed"
    assert not any(event.type in {EventType.PERMISSION_REQUIRED, EventType.QUESTION_REQUESTED,
                                 EventType.TOOL_STARTED} for event in events)
    assert len(provider.inputs) == before + 1
    assert [event.data["text"] for event in events if event.type == EventType.ASSISTANT_MESSAGE] == [reply]
    return provider.inputs[-1], events[-1].data["read_trace"]


def _assert_without_writing_asset(messages, read_trace, *, title_in_user_history=False, mode="auto"):
    assert read_trace == {"mode": mode, "assets": []}
    contents = "\n".join(str(message.get("content") or "") for message in messages)
    assert "\n<task-judgment-context>\n" not in contents
    assert "<kdna-auto-discovery>" not in contents
    assert RULE not in contents and ASSET_ID not in contents
    assert f"{TITLE} 摘要" not in contents and f"Summary for {TITLE}" not in contents
    for message in messages:
        content = str(message.get("content") or "")
        user_text = message["role"] == "user" and not content.startswith("<system-context>")
        if not (title_in_user_history and user_text):
            assert TITLE not in content


def _assert_used_writing_asset(messages, read_trace):
    instructions = "\n".join(str(message["content"]) for message in messages if message["role"] == "system")
    assert "<task-judgment-context>" in instructions
    assert RULE in instructions
    assert all("代码架构评审准则" not in str(message.get("content")) for message in messages)
    assert read_trace["mode"] == "auto"
    asset, = read_trace["assets"]
    assert asset["asset_id"] == ASSET_ID
    assert asset["asset_version"] == "1.0.0" and asset["read_judgment_ids"] == [JUDGMENT_ID]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("assets", "request_text", "selection", "title_allowed"),
    [
        ((), CONVERSION, "auto", False),
        ((ASSET_ID,), CONVERSION, "auto", False),
        ((ASSET_ID,), f"这次不用《{TITLE}》，{CONVERSION}", "auto", True),
        ((ASSET_ID,), CONVERSION, "none", False),
    ],
    ids=["empty-library", "unrelated-asset", "text-opt-out", "composer-off"],
)
async def test_standalone_work_turn_keeps_judgment_material_out_of_provider_request(
    tmp_path, monkeypatch, assets, request_text, selection, title_allowed,
):
    library = _library(tmp_path, monkeypatch, assets)
    provider = ScriptedProvider([AssistantTurn(text=CONVERSION_REPLY)])
    async with _work(tmp_path, library, provider) as (_, engine):
        messages, trace = await _ask(engine, provider, request_text, CONVERSION_REPLY, selection=selection)
    _assert_without_writing_asset(messages, trace, title_in_user_history=title_allowed, mode=selection)
    library.native_read.assert_not_called()


@pytest.mark.asyncio
async def test_explicitly_naming_an_original_sends_its_body_and_its_own_receipt(tmp_path, monkeypatch):
    library = _library(tmp_path, monkeypatch, (ASSET_ID, "review.code"))
    provider = ScriptedProvider([AssistantTurn(text=NAMED_REPLY)])
    async with _work(tmp_path, library, provider) as (_, engine):
        messages, trace = await _ask(engine, provider, NAMED_REQUEST, NAMED_REPLY, selection="auto")
    _assert_used_writing_asset(messages, trace)
    assert trace["assets"][0]["cited_judgment_ids"] == [JUDGMENT_ID]
    assert any(call.kwargs["mode"] == "exact_selection" for call in library.native_read.call_args_list)
    assert all(call.args[0] == ASSET_ID for call in library.native_read.call_args_list)


@pytest.mark.asyncio
async def test_local_original_answer_is_not_rewritten_as_unconfirmed_external_advice(tmp_path, monkeypatch):
    library = _library(tmp_path, monkeypatch, (ASSET_ID,))
    request = f"请读《{TITLE}》的原件。借阅到期那天阅览室闭馆，文件怎么规定？"
    reply = f"按原件 {JUDGMENT_ID}，闭馆日到期的借阅可于下一开放日归还。"
    provider = ScriptedProvider([AssistantTurn(text=reply)])
    async with _work(tmp_path, library, provider) as (_, engine):
        messages, trace = await _ask(engine, provider, request, reply, selection="auto")
    _assert_used_writing_asset(messages, trace)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first_request", "first_reply", "followup_request", "followup_reply"),
    [
        (NAMED_REQUEST, NAMED_REPLY, "继续用刚才那份原件，再举一个能直接拿去用的例子。",
         "可以写成『请在周四前确认是否参加』。"),
        (f"请按《{TITLE}》改写这句邀请语：明日下午三点到。", "欢迎明天下午三点来。",
         "沿用刚才那份准则，把第一句再缩短一些。", "明天下午三点见。"),
    ],
    ids=["source-question", "revise-invitation"],
)
async def test_real_follow_up_keeps_its_judgment_after_reopen_then_switches_tasks(
    tmp_path, monkeypatch, first_request, first_reply, followup_request, followup_reply,
):
    library = _library(tmp_path, monkeypatch, (ASSET_ID,))
    new_topic_followup = "两个小时再加十五分钟。"
    provider = ScriptedProvider([
        AssistantTurn(text=text) for text in
        (first_reply, followup_reply, CONVERSION_REPLY, new_topic_followup)
    ])
    async with _work(tmp_path, library, provider) as (manager, engine):
        named, trace = await _ask(engine, provider, first_request, first_reply, selection="auto")
        _assert_used_writing_asset(named, trace)
        manager.save(SESSION_ID, engine)

    async with _work(tmp_path, library, provider) as (manager, reopened):
        continued, continuation_trace = await _ask(reopened, provider, followup_request, followup_reply)
        _assert_used_writing_asset(continued, continuation_trace)
        assert any(message["role"] == "assistant" and message["content"] == first_reply for message in continued)

        library.native_read.reset_mock()
        independent, independent_trace = await _ask(reopened, provider, CONVERSION, CONVERSION_REPLY)
        _assert_without_writing_asset(independent, independent_trace, title_in_user_history=True)
        assert any(message["role"] == "assistant" and message["content"] == followup_reply
                   for message in independent)
        manager.save(SESSION_ID, reopened)

    async with _work(tmp_path, library, provider) as (manager, reopened):
        restored = manager.session_messages_snapshot(SESSION_ID)["messages"]
        traces = {message["content"]: message["read_trace"] for message in restored
                  if message["role"] == "assistant" and message.get("read_trace")}
        assert traces[first_reply]["assets"][0]["read_judgment_ids"] == [JUDGMENT_ID]
        assert traces[CONVERSION_REPLY] == {"mode": "auto", "assets": []}
        continued_new_topic, fresh_trace = await _ask(
            reopened, provider, "继续，把刚才的答案换一种说法。", new_topic_followup,
        )
        _assert_without_writing_asset(continued_new_topic, fresh_trace, title_in_user_history=True)
        assert any(message["role"] == "assistant" and message["content"] == CONVERSION_REPLY
                   for message in continued_new_topic)
        library.native_read.assert_not_called()


@pytest.mark.asyncio
async def test_attachment_text_cannot_choose_a_judgment_for_the_turn(tmp_path, monkeypatch):
    library = _library(tmp_path, monkeypatch, (ASSET_ID,))
    provider = ScriptedProvider([AssistantTurn(text=CONVERSION_REPLY)])
    contents, display = build_user_message(CONVERSION, [
        {"kind": "text", "name": f"{TITLE}.txt", "text": NAMED_REQUEST},
    ])
    async with _work(tmp_path, library, provider) as (_, engine):
        outbound, trace = await _ask(
            engine, provider, contents, CONVERSION_REPLY, selection="auto", display=display,
        )
    _assert_without_writing_asset(outbound, trace, title_in_user_history=True)
    user_message, = [message for message in outbound
                     if message["role"] == "user" and isinstance(message["content"], list)]
    assert NAMED_REQUEST in user_message["content"][1]["text"]
    assert "[Begin attached text]" in user_message["content"][1]["text"]
    library.native_read.assert_not_called()


@pytest.mark.asyncio
async def test_old_library_tool_payload_does_not_follow_the_next_task_even_with_history_strip_off(
    tmp_path, monkeypatch,
):
    library = _library(tmp_path, monkeypatch, (ASSET_ID,))
    filename = "meeting-note.txt"
    ordinary_text = "This is the ordinary tool output retained by the history preference."
    provider = ScriptedProvider([
        AssistantTurn(tool_calls=[
            ToolCall("catalog", "kdna_library_search", {"query": TITLE}),
            ToolCall("original", "kdna_library_load", {"asset_id": ASSET_ID, "asset_version": "1.0.0"}),
            ToolCall("note", "read_file", {"path": filename}),
        ]),
        AssistantTurn(text=NAMED_REPLY),
        AssistantTurn(text=CONVERSION_REPLY),
    ])
    async with _work(tmp_path, library, provider) as (manager, engine):
        (tmp_path / "workspace" / filename).write_text(ordinary_text, encoding="utf-8")
        manager._prefs["strip_tool_results"] = False
        assert manager.compaction_settings()["strip_tool_results"] is False

        events = [event async for event in engine.run(NAMED_REQUEST, judgment_selection="auto")]
        assert events[-1].type == EventType.TURN_END and events[-1].data["status"] == "completed"
        assert len(provider.inputs) == 2
        prior_tools = {message["tool_call_id"]: message["content"]
                       for message in provider.inputs[1] if message["role"] == "tool"}
        assert TITLE in prior_tools["catalog"] and RULE in prior_tools["original"]
        assert ordinary_text in prior_tools["note"]

        independent, trace = await _ask(engine, provider, CONVERSION, CONVERSION_REPLY)
        tools_after_switch = {message["tool_call_id"]: message["content"]
                              for message in independent if message["role"] == "tool"}
        assert TITLE not in tools_after_switch.get("catalog", "")
        assert RULE not in tools_after_switch.get("original", "")
        assert ordinary_text in tools_after_switch["note"]
        _assert_without_writing_asset(independent, trace, title_in_user_history=True)
        retained = {message["tool_call_id"]: message["content"]
                    for message in engine.messages if message["role"] == "tool"}
        assert TITLE in retained["catalog"] and RULE in retained["original"]

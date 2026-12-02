"""OPE-51 — ask_user upgrades: rich options ({label, description, recommended, preview}),
grouped questions (one call, a stepper, one round-trip), and the {answer}/{answers} result
shapes. Back-compat is load-bearing: plain-string options and old persisted items must be
untouched by all of it."""

import asyncio
import json

import pytest

from coworker.engine import TurnEngine
from coworker.events import EventType
from coworker.inbox import InboxItem, InboxStore
from coworker.interactions import buttons_for, decode
from coworker.permissions import PermissionEngine
from coworker.providers import ToolCall
from coworker.server.manager import SessionManager
from coworker.tools import ToolRegistry
from coworker.tools.ask import (
    MAX_GROUPED_QUESTIONS,
    answer_result,
    ask_user_tool,
    normalize_option,
    normalize_questions,
    option_label,
    question_item_fields,
)

from test_durable_resume import ScriptedProvider, _run_until_pending, _text, _tool


# -- schema -------------------------------------------------------------------


def test_schema_advertises_rich_options_and_grouped_questions():
    fn = ask_user_tool().__coworker_schema__["function"]
    assert fn["name"] == "ask_user"
    props = fn["parameters"]["properties"]
    # options: string-or-object union, object requires `label`
    variants = props["options"]["items"]["anyOf"]
    assert {"type": "string"} in variants
    obj = next(v for v in variants if v.get("type") == "object")
    assert obj["required"] == ["label"]
    assert set(obj["properties"]) == {"label", "description", "recommended", "preview"}
    # grouped: capped, each entry requires `question`
    grouped = props["questions"]
    assert grouped["maxItems"] == MAX_GROUPED_QUESTIONS
    assert grouped["items"]["required"] == ["question"]


# -- normalization helpers ----------------------------------------------------


def test_normalize_option_and_label():
    assert normalize_option("Bar") == {
        "label": "Bar",
        "description": "",
        "recommended": False,
        "preview": "",
    }
    rich = normalize_option({"label": "Line", "recommended": True, "preview": "p"})
    assert rich["recommended"] is True and rich["preview"] == "p"
    assert option_label("Bar") == "Bar" and option_label({"label": "Line"}) == "Line"


def test_normalize_questions_caps_and_drops_blanks():
    entries = [{"question": f"Q{i}?"} for i in range(MAX_GROUPED_QUESTIONS + 2)]
    assert len(normalize_questions(entries)) == MAX_GROUPED_QUESTIONS
    assert normalize_questions([{"question": "  "}, "junk", {"header": "h"}]) == []


def test_question_item_fields_plain_strings_pass_through():
    fields = question_item_fields({"question": "Env?", "options": ["staging", "prod"]})
    assert fields["title"] == "Env?"
    assert fields["options"] == ["staging", "prod"]  # simple asks stay today's pills
    assert fields["questions"] == []


def test_question_item_fields_rich_options_canonicalized():
    fields = question_item_fields(
        {"question": "Env?", "options": [{"label": "staging", "recommended": True}]}
    )
    assert fields["options"] == [
        {"label": "staging", "description": "", "recommended": True, "preview": ""}
    ]


def test_question_item_fields_grouped_surfaces_first_question():
    fields = question_item_fields(
        {
            "questions": [
                {"question": "Chart style?", "header": "Chart", "options": ["Bar"]},
                {"question": "Colors?", "multi": True},
            ]
        }
    )
    assert fields["title"] == "Chart style?" and fields["header"] == "Chart"
    assert fields["options"][0]["label"] == "Bar"
    assert len(fields["questions"]) == 2 and fields["questions"][1]["multi"] is True


def test_question_item_fields_nothing_asked():
    assert question_item_fields({}) is None
    assert question_item_fields({"question": "  "}) is None
    assert question_item_fields({"questions": [{"question": ""}]}) is None


# -- result shaping -----------------------------------------------------------


def test_answer_result_shapes():
    assert answer_result([], "staging") == {"answer": "staging"}
    assert answer_result([], None) == {"answer": ""}
    grouped = [{"question": "Chart style?", "header": "Chart"}, {"question": "Colors?"}]
    res = answer_result(grouped, json.dumps({"Chart": "Bar", "Colors?": "Blue"}))
    assert res == {"answers": {"Chart": "Bar", "Colors?": "Blue"}}
    # a text-only surface answered with a bare string → attributed to the first question
    assert answer_result(grouped, "Bar") == {"answers": {"Chart": "Bar"}}
    assert answer_result(grouped, "") == {"answer": ""}  # engine reads this as denied


# -- inbox persistence + back-compat ------------------------------------------


def test_inbox_round_trips_grouped_questions(tmp_path):
    store = InboxStore(tmp_path / "inbox.json")
    fields = question_item_fields(
        {
            "questions": [
                {
                    "question": "Format?",
                    "header": "Format",
                    "options": [{"label": "Table", "preview": "| a | b |"}],
                },
                {"question": "Where to?"},
            ]
        }
    )
    item = store.add_question("s1", **fields)
    reloaded = InboxStore(tmp_path / "inbox.json").get(item.id)
    assert reloaded.header == "Format"
    assert reloaded.questions == item.questions
    assert reloaded.options[0]["preview"] == "| a | b |"


def test_old_persisted_items_still_load():
    # Items written before OPE-51 carry no header/questions keys and string options.
    old = InboxItem(
        id="x", session_id="s", kind="question", title="Env?", options=["staging"]
    )
    assert old.header == "" and old.questions == []


# -- channel buttons ----------------------------------------------------------


def test_buttons_use_rich_option_labels(tmp_path):
    store = InboxStore(tmp_path / "inbox.json")
    item = store.add_question(
        "s1",
        "Env?",
        options=["staging", {"label": "prod", "description": "the real one"}],
    )
    btns = buttons_for(item)
    assert [b.label for b in btns] == ["staging", "prod"]
    assert decode(btns[1].value) == (item.id, "prod")  # resolution IS the label


def test_grouped_questions_get_no_buttons(tmp_path):
    store = InboxStore(tmp_path / "inbox.json")
    fields = question_item_fields(
        {"questions": [{"question": "A?", "options": ["x"]}, {"question": "B?"}]}
    )
    item = store.add_question("s1", **fields)
    assert buttons_for(item) == []  # one button row can't answer 2+ questions


# -- full stack: grouped call → Inbox item → JSON resolution → {answers} ------


def test_grouped_ask_round_trip_through_manager(tmp_path):
    mgr = SessionManager(
        workspace=tmp_path,
        provider=ScriptedProvider(
            [
                _tool(
                    "ask_user",
                    {
                        "questions": [
                            {
                                "question": "Chart style?",
                                "header": "Chart",
                                "options": [
                                    {"label": "Bar", "recommended": True},
                                    "Line",
                                ],
                            },
                            {"question": "Which distribution?", "header": "Distribution"},
                        ]
                    },
                    "call_g",
                ),
                _text("Bar it is, stacked."),
            ]
        ),
    )
    sid = "grouped-q"

    async def scenario():
        engine = mgr.get_engine(sid, agent="cowork", workspace=str(tmp_path))
        item = await _run_until_pending(mgr, sid, engine)
        assert item.kind == "question" and item.tool_call_id == "call_g"
        assert item.title == "Chart style?" and len(item.questions) == 2
        await mgr.resolve_inbox(
            item.id, json.dumps({"Chart": "Bar", "Distribution": "Stacked"})
        )

    asyncio.run(scenario())
    # The tool result the model saw carries the parsed answers map.
    rec = mgr.session_store.load(sid)
    tool_msgs = [m for m in rec.messages if m.get("role") == "tool"]
    assert tool_msgs, "no tool result was recorded"
    payload = json.loads(tool_msgs[-1]["content"])
    assert payload == {"answers": {"Chart": "Bar", "Distribution": "Stacked"}}
    assert mgr.inbox.pending(sid) == []


# -- successful answers must not be presented/audited as a refused question ----


@pytest.mark.parametrize("result,status", [
    ({"answer": "保险费确认80元。"}, "ok"),
    ({"answers": {"保险费金额": "保险费确认80元。"}}, "ok"),
    # Text-only channels legitimately answer only the first grouped question.
    ({"answers": {"保险费金额": "80", "其他费用": ""}}, "ok"),
    ({"answer": ""}, "denied"),
    ({"answer": "  "}, "denied"),
    ({"answers": {}}, "denied"),
    ({"answers": {"保险费金额": ""}}, "denied"),
    ({"answers": {"保险费金额": "  "}}, "denied"),
    ({"answers": ["80"]}, "denied"),
    ({"answer": "80", "error": "interrupted by user"}, "denied"),
    ({"answers": {"保险费金额": "80"}, "error": "no response"}, "denied"),
    ({"answer": "", "error": "interrupted by user"}, "denied"),
])
def test_ask_result_status_matches_event_audit_and_unchanged_history(tmp_path, result, status):
    audit = []

    async def answer(args, call_id):
        assert call_id == "insurance-question"
        return result

    engine = TurnEngine(
        provider=ScriptedProvider([]), registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=tmp_path), model="offline-fixture",
        question_asker=answer, audit_sink=audit.append,
    )
    args = {"questions": [
        {"header": "保险费金额", "question": "保险费是多少？"},
        {"header": "其他费用", "question": "还有其他费用吗？"},
    ]} if "answers" in result else {"question": "保险费是多少？"}
    tool_call = ToolCall("insurance-question", "ask_user", args)
    mode_before = engine.permissions.mode

    async def collect():
        return [event async for event in engine._handle_ask_user(tool_call)]

    events = asyncio.run(collect())
    finished = [event for event in events if event.type == EventType.TOOL_FINISHED]
    assert len(finished) == 1 and finished[0].data["status"] == status
    records = [entry for entry in audit if entry["stage"] == "finished"]
    assert len(records) == 1 and records[0]["status"] == status
    assert records[0]["result"] == result
    assert len(engine.messages) == 1
    assert engine.messages[0]["tool_call_id"] == tool_call.id
    assert json.loads(engine.messages[0]["content"]) == result
    assert engine.permissions.mode == mode_before
    assert engine.permissions.session_allow_tools == set()
    assert engine.permissions.session_allow_commands == set()


def test_grouped_text_channel_partial_answer_is_success(tmp_path):
    grouped = [{"header": "Amount", "question": "How much?"}, {"question": "When?"}]
    result = answer_result(grouped, "80")
    assert result == {"answers": {"Amount": "80"}}
    test_ask_result_status_matches_event_audit_and_unchanged_history(tmp_path, result, "ok")

"""Small Unicode tool output must not spill because JSON escaped its characters.

The 0436 natural revision run repeatedly spilled shell pages of 959/908/563
characters. Test the real message/spill/retrieval/outbound paths without a model,
shell process, service, or larger output limits.
"""

from __future__ import annotations

from copy import deepcopy
import json

import pytest

from coworker import engine as engine_module
from coworker.engine import TurnEngine
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import ModelCapabilities, ProviderClient, ToolCall
from coworker.tools import ToolRegistry
from coworker.tools.spill import (
    SPILL_READ_MAX_CHARS,
    TOOL_OUTPUT_MAX_CHARS,
    spill_tools,
)


class _NoModel(ProviderClient):
    def complete(self, **_kwargs):
        raise AssertionError("these serialization checks must not call a model")

    def capabilities(self, _model):
        return ModelCapabilities()


@pytest.fixture
def engine(tmp_path):
    root = tmp_path / "spill"
    registry = ToolRegistry()
    registry.register_all(spill_tools(root))
    return TurnEngine(
        provider=_NoModel(), registry=registry,
        permissions=PermissionEngine(workspace_root=tmp_path, mode=Mode.AUTO),
        model="unused", tool_spill_root=root, truncate_layer=True,
    )


def _shell_result(output):
    return {
        "command": "sed -n '1,40p' report.md", "cwd": "/workspace",
        "exit_code": 0, "output": output, "timed_out": False, "truncated": False,
    }


def _call(name="run_shell", call_id="shell-1"):
    return ToolCall(call_id, name, {})


def _small_output(seed):
    return (seed * (959 // len(seed) + 1))[:959]


def _assert_inline(message, result):
    assert "_spill" not in message
    assert "_truncated" not in message
    assert json.loads(message["content"]) == result


@pytest.mark.parametrize("seed", [
    "报销口径摘要设备培训日常额度", "経費精算設備研修日常予算",
    "경비정산장비교육일상예산", "中文日本語한국어🙂é\u0301金额",
])
def test_small_multilingual_shell_result_stays_inline(engine, seed):
    result = _shell_result(_small_output(seed))
    # This is the same small output that the old serializer would turn into a
    # locator-only reply. It exceeds the old threshold solely due to escaping.
    assert len(result["output"]) == 959
    assert len(json.dumps(result)) > TOOL_OUTPUT_MAX_CHARS
    assert len(json.dumps(result, ensure_ascii=False)) < TOOL_OUTPUT_MAX_CHARS

    message = engine._tool_result_message(_call(), result)

    _assert_inline(message, result)
    assert result["output"] in message["content"]
    assert not list(engine.tool_spill_root.glob("*.txt"))


def test_negative_old_serializer_fails_the_same_inline_contract(engine, monkeypatch):
    result = _shell_result(_small_output("报销设备培训金额"))
    serializer = engine_module._tool_result_message

    def legacy(tool_call, result, *, status="ok"):
        message = serializer(tool_call, result, status=status)
        message["content"] = result if isinstance(result, str) else json.dumps(result, default=str)
        return message

    monkeypatch.setattr(engine_module, "_tool_result_message", legacy)
    message = engine._tool_result_message(_call(), result)

    # Exercise the old path through the actual engine, then prove it cannot meet
    # the exact acceptance assertion used by the positive cases above.
    with pytest.raises(AssertionError):
        _assert_inline(message, result)
    assert message["_spill"]["total_chars"] > TOOL_OUTPUT_MAX_CHARS
    assert "read_tool_output(locator=" in message["content"]


def test_small_ascii_dictionary_serialization_is_byte_identical(engine):
    result = _shell_result('ASCII quote=" literal=\\u4e2d newline=\n tab=\t')
    message = engine._tool_result_message(_call(), result)

    _assert_inline(message, result)
    assert message["content"] == json.dumps(result, default=str)


@pytest.mark.parametrize("result", [
    "报销摘要🙂e\u0301\n", "ASCII literal \\u4e2d and quotes \"\n",
])
def test_plain_string_results_remain_exact(engine, result):
    message = engine._tool_result_message(_call(), result)

    assert message["content"] == result
    assert "_spill" not in message


@pytest.mark.parametrize("output", ["A" * 6000, "报销🙂" * 2000])
def test_genuinely_large_results_still_spill_and_retrieve_inline(engine, output):
    result = _shell_result(output)
    message = engine._tool_result_message(_call(), result)
    meta = message["_spill"]
    assert meta["total_chars"] > TOOL_OUTPUT_MAX_CHARS
    assert output not in message["content"]
    assert "read_tool_output(locator=" in message["content"]

    page = engine.registry.execute("read_tool_output", {"locator": meta["locator"]})
    assert json.loads(page["text"]) == result
    assert page["start"] == 0 and page["end"] == page["total_chars"]
    assert not page["has_more"] and page["next_start"] is None
    assert len(page["text"]) > TOOL_OUTPUT_MAX_CHARS

    retrieval = engine._tool_result_message(_call("read_tool_output", "read-1"), page)
    _assert_inline(retrieval, page)
    assert json.loads(json.loads(retrieval["content"])["text"]) == result
    assert len(list(engine.tool_spill_root.glob("*.txt"))) == 1


def test_retrieval_page_cap_and_continuation_are_not_widened(engine):
    result = _shell_result("A" * (SPILL_READ_MAX_CHARS + 5000))
    message = engine._tool_result_message(_call(), result)
    locator = message["_spill"]["locator"]
    first = engine.registry.execute("read_tool_output", {"locator": locator, "max_chars": 1_000_000})
    assert SPILL_READ_MAX_CHARS == 20_000
    assert TOOL_OUTPUT_MAX_CHARS == 2_000
    assert len(first["text"]) == SPILL_READ_MAX_CHARS
    assert first["end"] == first["next_start"] == SPILL_READ_MAX_CHARS
    assert first["has_more"]
    _assert_inline(engine._tool_result_message(_call("read_tool_output", "page-1"), first), first)

    second = engine.registry.execute("read_tool_output", {
        "locator": locator, "start": first["next_start"], "max_chars": 1_000_000,
    })
    assert not second["has_more"] and second["next_start"] is None
    assert json.loads(first["text"] + second["text"]) == result


def test_outbound_strips_host_sidecars_and_preserves_exact_unicode_result(engine):
    result = _shell_result("报销摘要：設備・한국어🙂e\u0301\nLiteral escape: \\u4e2d\t\"财务\"")
    call = _call()
    message = engine._tool_result_message(call, result)
    message.update({
        "source": {"private": "host-only-source"},
        "reasoning": "host-only-reasoning", "usage": {"input": 7},
        "_spill": {"private": "host-only-spill"},
        "_truncated": {"private": "host-only-truncated"},
        "_diagnostics": {"private": "host-only-diagnostics"},
    })
    original = deepcopy(message)
    user = {"role": "user", "content": "Summarize the current result."}
    engine.messages = [user, {
        "role": "assistant", "content": "", "tool_calls": [{
            "id": call.id, "type": "function", "function": {"name": call.name, "arguments": "{}"},
        }],
    }, message]
    engine._tool_evidence_user = user

    outbound = engine._outbound_messages()
    sent = next(m for m in outbound if m.get("tool_call_id") == call.id)

    assert set(sent) == {"role", "tool_call_id", "content"}
    assert sent["content"] == original["content"]
    assert json.loads(sent["content"]) == result
    assert "报销摘要：設備・한국어🙂e\u0301" in sent["content"]
    assert not any("host-only" in str(value) for value in sent.values())
    assert message == original

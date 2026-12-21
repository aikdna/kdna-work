"""Regression tests for ``agent._files_in_chat`` tool-call parsing."""

from __future__ import annotations

from types import SimpleNamespace

from coworker.agent import _files_in_chat


def test_files_in_chat_reads_json_tool_call_paths() -> None:
    engine = SimpleNamespace(
        messages=[
            {"role": "assistant", "tool_calls": [{"function": {"arguments": '{"path": "old.py"}'}}]},
            {"role": "user", "content": "look at these files"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": "read_file", "arguments": '{"path": "src/a.py"}'}},
                    {"function": {"name": "read_file", "arguments": "not-json"}},
                    {"function": {"name": "read_file", "arguments": '{"path": "  src/b.py  "}'}},
                    {"function": {"name": "read_file", "arguments": {"path": "src/c.py"}}},
                ],
            },
        ]
    )

    assert _files_in_chat(engine) == {"src/a.py", "src/b.py", "src/c.py"}


def test_files_in_chat_without_engine_is_empty() -> None:
    assert _files_in_chat(None) == set()

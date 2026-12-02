"""Natural multiword queries and multiple exact names must discover usable tools."""
from coworker.tools import ToolRegistry
from coworker.tools.spill import spill_tools
from coworker.tools.tool_directory import search_function


def registry(tmp_path):
    result = ToolRegistry()
    result.register_all(spill_tools(tmp_path))
    def read_file_lines(path: str, start_line: int = 1, max_lines: int = 100) -> dict:
        """Read file lines with a starting offset and a line limit."""
        return {}
    def write_file(path: str, content: str) -> dict:
        """Write text to a file."""
        return {}
    def inspect_tool(path: str) -> dict:
        """Inspect one tool's output."""
        return {}
    result.register(read_file_lines)
    result.register(write_file)
    result.register(inspect_tool)
    return result


def test_multiple_exact_names_load_both_tools_without_unrelated_matches(tmp_path):
    reg = registry(tmp_path)
    loaded = set()
    result = search_function(reg, loaded)("read_file_lines read_tool_output")
    assert {hit["name"] for hit in result["tools"]} == {"read_file_lines", "read_tool_output"}
    assert loaded == {"read_file_lines", "read_tool_output"}
    for hit in result["tools"]:
        assert hit["schema"] == reg.get(hit["name"]).schema


def test_natural_words_rank_the_relevant_existing_tools_first(tmp_path):
    loaded = set()
    search = search_function(registry(tmp_path), loaded)
    assert search("read file lines offset limit")["tools"][0]["name"] == "read_file_lines"
    assert [hit["name"] for hit in search("spill tool output retrieve")["tools"]] == ["read_tool_output"]
    assert "inspect_tool" not in loaded


def test_exact_name_unknown_and_empty_queries_preserve_contract(tmp_path):
    reg = registry(tmp_path)
    search = search_function(reg, set())
    assert [hit["name"] for hit in search("read_tool_output")["tools"]] == ["read_tool_output"]
    assert search("zzzzzzunknown")["count"] == 0
    assert {hit["name"] for hit in search("")["tools"]} == set(reg._tools)

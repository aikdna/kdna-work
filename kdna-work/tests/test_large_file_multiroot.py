"""01 线 · Cowork 多根大文件分页读取（阶段二，2026-09-30）。

**改前真红**（同一批用例、同一合成材料，改前读数为 `ValueError: File exceeds
max_read_bytes (200000)`）：

* `read_file_lines` 只请求两行，仍因**整文件**超过 200000 字节被拒（`test_page_*`）；
* `read_file` 同样被整文件门槛拒（`test_read_file_pages_*`）；
* 超长单行没有任何"取余文"的坐标（`test_a_single_line_*`）。

**同时保留的正向控制**（改前改后都必须成立）：越权邻居目录/符号链接被拒、运行期撤回根后
再调用被拒、只读根可读不可写、小文件原语义（`read_file` 仍返回原文字符串）、空文件、
起点越界、正好等于旧门槛的文件仍可一次读回。

所有读取都走**实际注册的工具**（`catalog.expand(["files"], …)` → `ToolRegistry.execute`），
不经 shell、不经模型。
"""

from __future__ import annotations

import builtins
import json
import re

import pytest

from coworker.agents.base import AgentContext
from coworker.catalog import expand
from coworker.engine import TurnEngine
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.roots import RootDir
from coworker.tools import ToolRegistry
from coworker.tools.spill import spill_tools

FACT_HEAD = "头部事实-阿尔法-甲"
FACT_MID = "中部事实-贝塔-乙"
FACT_TAIL = "尾部事实-伽马-丙"

#: The bounded-reading contract numbers this file asserts. They are repeated here (instead of
#: imported) so the whole file can be collected and run against the **pre-fix** baseline — where
#: `coworker.tools.multiroot_files` does not exist yet and `expand(["files"])` still builds
#: aisuite's whole-file-gated reader. `test_the_contract_numbers_are_published_by_the_reader`
#: is the one test that pins the module to these numbers.
LINE_PAGE_BYTES = 200_000
CHUNK_BYTES = 64 * 1024
SCAN_BUDGET_BYTES = 8 * 1024 * 1024


def test_the_contract_numbers_are_published_by_the_reader():
    from coworker.tools import files as reader

    assert reader.LINE_PAGE_BYTES == LINE_PAGE_BYTES
    assert reader.SCAN_BUDGET_BYTES == SCAN_BUDGET_BYTES
    assert reader.CHUNK_BYTES == CHUNK_BYTES


# -- synthetic material ---------------------------------------------------------


def _build_zh_csv(path, *, target_bytes: int = 520_000) -> list[str]:
    """A >200KB Chinese CSV with distinct facts at head / middle / tail.

    The last line is deliberately **unterminated** (no trailing newline) so the page
    walker has to get the file end right, not just the line count.
    """
    filler = "这是一段用于撑大文件的中文填充内容-确保单页放不下-持续追加材料"
    per_line = len((f"0000,填充,{filler}\n").encode("utf-8"))
    count = max(8, (target_bytes - 200) // per_line)
    half = count // 2
    lines = ["编号,字段,说明", f"1,头部,{FACT_HEAD}"]
    lines += [f"{i:04d},填充,{filler}" for i in range(half)]
    lines.append(f"2,中部,{FACT_MID}")
    lines += [f"{i:04d},填充,{filler}" for i in range(half)]
    lines.append(f"3,尾部,{FACT_TAIL}")
    path.write_text("\n".join(lines), encoding="utf-8")
    assert path.stat().st_size > 200_000, "the fixture must exceed the old whole-file gate"
    return lines


def _fact_line(lines: list[str], fact: str) -> int:
    return next(i for i, line in enumerate(lines, 1) if fact in line)


def _registry(scratch, roots=None) -> ToolRegistry:
    context = AgentContext(workspace=scratch, roots=roots)
    registry = ToolRegistry()
    registry.register_all(expand(["files"], context))
    return registry


def _read_all_lines(registry: ToolRegistry, path: str, *, max_lines: int = 100):
    """Walk the line reader to EOF following only its own continuation coordinates."""
    done: list[tuple[int, str]] = []
    start_line, start_char = 1, 0
    for _ in range(4000):
        page = registry.execute(
            "read_file_lines",
            {"path": path, "start_line": start_line, "start_char": start_char,
             "max_lines": max_lines},
        )
        assert "error" not in page, page
        assert len(page["content"].encode("utf-8")) <= LINE_PAGE_BYTES, page["end_line"]
        text = page["content"]
        if text:
            pieces = text.split("\n")
            first = page["start_line"]
            for offset, piece in enumerate(pieces):
                line_no = first + offset
                if done and done[-1][0] == line_no and page.get("line_truncated"):
                    done[-1] = (line_no, done[-1][1] + piece)
                else:
                    done.append((line_no, piece))
        if not page["has_more"]:
            return done, page
        assert page["next_start_line"] is not None, page
        assert (page["next_start_line"], page.get("next_start_char") or 0) != (
            start_line,
            start_char,
        ), "a page with has_more must move the cursor"
        start_line = page["next_start_line"]
        start_char = page.get("next_start_char") or 0
    raise AssertionError("paging did not terminate")


# -- RED: the old whole-file gate -------------------------------------------------


def test_page_head_middle_tail_of_a_file_over_the_old_gate(tmp_path):
    """改前：`ValueError: File exceeds max_read_bytes (200000)`，两行都读不到。"""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    lines = _build_zh_csv(scratch / "材料.csv")
    registry = _registry(scratch)

    head = registry.execute("read_file_lines", {"path": "材料.csv"})
    assert "error" not in head, head
    assert FACT_HEAD in head["content"]
    assert head["total_lines"] == len(lines)
    assert head["total_lines_exact"] is True

    mid_line = _fact_line(lines, FACT_MID)
    mid = registry.execute(
        "read_file_lines", {"path": "材料.csv", "start_line": mid_line, "max_lines": 1}
    )
    assert FACT_MID in mid["content"]
    assert mid["end_line"] == mid_line

    tail_line = _fact_line(lines, FACT_TAIL)
    tail = registry.execute(
        "read_file_lines", {"path": "材料.csv", "start_line": tail_line, "max_lines": 5}
    )
    assert FACT_TAIL in tail["content"]
    assert tail["end_line"] == tail_line, "the unterminated last line must be reachable"
    assert tail["has_more"] is False


def test_paging_rebuilds_the_whole_file_with_no_gap_and_no_duplicate(tmp_path):
    """改前：第一次调用就 raise；'逐页重建'无从谈起。"""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    lines = _build_zh_csv(scratch / "材料.csv")
    registry = _registry(scratch)

    rebuilt, last = _read_all_lines(registry, "材料.csv")

    assert [text for _, text in rebuilt] == lines
    assert [no for no, _ in rebuilt] == list(range(1, len(lines) + 1))
    assert last["has_more"] is False


def test_read_file_pages_a_large_file_instead_of_refusing_it(tmp_path):
    """改前：`read_file` 与 `read_file_lines` 同样被整文件门槛拒绝。"""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    lines = _build_zh_csv(scratch / "材料.csv")
    source = (scratch / "材料.csv").read_text(encoding="utf-8")
    registry = _registry(scratch)

    pieces, start_byte, pages = [], 0, 0
    while True:
        page = registry.execute("read_file", {"path": "材料.csv", "start_byte": start_byte})
        assert "error" not in page, page
        pages += 1
        assert len(page["content"]) <= LINE_PAGE_BYTES
        assert page["start_byte"] == start_byte
        pieces.append(page["content"])
        if not page["has_more"]:
            break
        assert page["next_byte"] > start_byte, page
        start_byte = page["next_byte"]
    assert pages > 1, "a 500KB file cannot arrive in one 200000-byte page"
    assert "".join(pieces) == source
    assert len(lines) == source.count("\n") + 1


def test_a_single_line_far_larger_than_one_page_is_readable_with_a_cursor(tmp_path):
    """改前：整文件门槛拒绝；改后：给出**可续的字符游标**，拼回逐字一致。"""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    body = "甲" * 10 + "长行事实-乙" + "乙" * 300_000
    (scratch / "一行.txt").write_text(body, encoding="utf-8")
    assert (scratch / "一行.txt").stat().st_size > 200_000
    registry = _registry(scratch)

    page = registry.execute("read_file_lines", {"path": "一行.txt"})
    assert "error" not in page, page
    assert page["start_line"] == 1 and page["end_line"] == 1
    assert page["line_truncated"] is True
    assert page["has_more"] is True
    assert page["next_start_line"] == 1
    assert page["next_start_char"] == len(page["content"])
    assert len(page["content"].encode("utf-8")) <= LINE_PAGE_BYTES
    assert len(page["content"].encode("utf-8")) > LINE_PAGE_BYTES - 3, "the page must be filled"

    pieces, cursor = [page["content"]], page["next_start_char"]
    for _ in range(20):
        page = registry.execute(
            "read_file_lines",
            {"path": "一行.txt", "start_line": 1, "start_char": cursor, "max_lines": 1},
        )
        assert "error" not in page, page
        assert page["line_truncated"] is True or page["has_more"] is False
        pieces.append(page["content"])
        if not page["has_more"]:
            break
        assert page["next_start_char"] > cursor
        cursor = page["next_start_char"]
    else:
        raise AssertionError("the long line never finished")
    assert "".join(pieces) == body
    assert "长行事实-乙" in "".join(pieces)


def test_a_page_never_splits_a_utf8_character(tmp_path):
    """改前：门槛拒绝；改后：200000 字节页界落在 3 字节汉字中间也不许切坏。"""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    body = "材料" * 90_000  # 270000 bytes, no newline anywhere
    (scratch / "无换行.txt").write_text(body, encoding="utf-8")
    registry = _registry(scratch)

    pieces, start_byte = [], 0
    for _ in range(10):
        page = registry.execute("read_file", {"path": "无换行.txt", "start_byte": start_byte})
        assert "error" not in page, page
        piece = page["content"]
        assert "\ufffd" not in piece, "a page must stop on a character boundary, not mid-character"
        assert piece.encode("utf-8").decode("utf-8") == piece
        pieces.append(piece)
        if not page["has_more"]:
            break
        start_byte = page["next_byte"]
    assert "".join(pieces) == body


def test_a_byte_cursor_inside_a_character_resumes_at_the_next_one(tmp_path):
    """游标落在多字节字符中间（模型手抖或旧坐标）⇒ 从**下一个字符**接着读，不许报错、不许吐乱码。"""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    body = "甲乙丙丁戊己庚辛壬癸" * 30_000  # 300000 bytes, 3 bytes per character
    (scratch / "中文.txt").write_text(body, encoding="utf-8")
    registry = _registry(scratch)

    page = registry.execute("read_file", {"path": "中文.txt", "start_byte": 1})
    assert "error" not in page, page
    assert "\ufffd" not in page["content"]
    assert page["content"].startswith("乙")
    assert body[1:] == page["content"] or body[1:].startswith(page["content"])


def test_a_character_cursor_past_the_end_of_a_line_returns_instead_of_spinning(tmp_path):
    """游标越过行尾（短行 ＋ 一个过大的 `start_char`）⇒ 该行剩余读作空、继续往下，
    不许原地打转。基线（改前）在那里直接 `KeyError: 'has_more'`（没有续读坐标这套契约）；
    而本线实现的第一版在"零宽窗口里游标不动"那一格会**死循环**，这条用例就是那次钉住的负控。"""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "小.txt").write_text("一\n二\n三\n", encoding="utf-8")
    registry = _registry(scratch)

    past = registry.execute("read_file_lines", {"path": "小.txt", "start_char": 99, "max_lines": 1})
    assert past["content"] == "" and past["end_line"] == 1
    assert past["has_more"] is True and past["next_start_line"] == 2
    nxt = registry.execute("read_file_lines", {"path": "小.txt", "start_line": 2, "max_lines": 1})
    assert nxt["content"] == "二" and nxt["has_more"] is True


def test_one_page_read_does_not_slurp_a_file_far_bigger_than_the_scan_budget(tmp_path):
    """有界性读数：超出扫描预算的文件，读两行不能把整份读进来（也不许整份驻留内存）。"""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    big = scratch / "巨型.csv"
    line = ("这是一段用于撑大文件的中文填充内容-确保单页放不下-持续追加材料\n").encode("utf-8")
    with open(big, "wb") as fh:
        fh.write("编号,字段,说明\n".encode("utf-8"))
        for _ in range(int(24 * 1024 * 1024 // len(line)) + 1):
            fh.write(line)
    size = big.stat().st_size
    assert size > 3 * SCAN_BUDGET_BYTES
    registry = _registry(scratch)

    reads: list[int] = []
    real_open = builtins.open

    def counting_open(*args, **kwargs):
        handle = real_open(*args, **kwargs)
        if args and str(args[0]).endswith("巨型.csv"):
            real_read = handle.read

            def read(size=-1):
                data = real_read(size)
                reads.append(len(data))
                return data

            handle.read = read
        return handle

    builtins.open = counting_open
    try:
        page = registry.execute("read_file_lines", {"path": "巨型.csv", "max_lines": 2})
    finally:
        builtins.open = real_open

    assert "error" not in page, page
    assert page["total_lines"] is None and page["total_lines_exact"] is False
    assert page["has_more"] is True
    assert sum(reads) <= SCAN_BUDGET_BYTES + CHUNK_BYTES * 2, sum(reads)
    assert max(reads) <= CHUNK_BYTES, max(reads)


# -- positive controls that must hold before AND after -----------------------------


def _historical(page: dict) -> dict:
    """The five keys the multi-root line reader has always returned, and nothing else."""
    return {key: page[key] for key in
            ("path", "start_line", "end_line", "total_lines", "content")}


def test_small_files_keep_the_old_semantics(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "小.txt").write_text("第一行\n第二行\n", encoding="utf-8")
    registry = _registry(scratch)

    assert registry.execute("read_file", {"path": "小.txt"}) == "第一行\n第二行\n"
    page = registry.execute("read_file_lines", {"path": "小.txt", "start_line": 1, "max_lines": 5})
    assert _historical(page) == {
        "path": "小.txt",
        "start_line": 1,
        "end_line": 2,
        "total_lines": 2,
        "content": "第一行\n第二行",
    }
    assert registry.execute(
        "read_file_lines", {"path": "小.txt", "start_line": 2, "max_lines": 5}
    )["content"] == "第二行"


def test_empty_file_and_out_of_range_start_are_explicit(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "空.txt").write_text("", encoding="utf-8")
    (scratch / "小.txt").write_text("一\n二\n三\n", encoding="utf-8")
    registry = _registry(scratch)

    empty = registry.execute("read_file_lines", {"path": "空.txt"})
    assert empty["content"] == "" and empty["total_lines"] == 0

    beyond = registry.execute("read_file_lines", {"path": "小.txt", "start_line": 99})
    assert beyond["content"] == "" and beyond["end_line"] == 98
    assert beyond["total_lines"] == 3


def test_small_and_finished_pages_say_plainly_that_there_is_no_more(tmp_path):
    """改后新增的续读坐标：读到最后必须是**明说结束**，不是靠模型猜。"""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "小.txt").write_text("第一行\n第二行\n", encoding="utf-8")
    (scratch / "空.txt").write_text("", encoding="utf-8")
    registry = _registry(scratch)

    page = registry.execute("read_file_lines", {"path": "小.txt", "max_lines": 5})
    assert page["has_more"] is False and page["next_start_line"] is None
    assert page["line_truncated"] is False and page["next_start_char"] is None
    assert page["total_lines_exact"] is True
    assert registry.execute("read_file_lines", {"path": "空.txt"})["has_more"] is False
    beyond = registry.execute("read_file_lines", {"path": "小.txt", "start_line": 99})
    assert beyond["has_more"] is False and beyond["next_start_line"] is None


def test_a_file_exactly_on_the_old_gate_is_one_page(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "正好.txt").write_text("a" * 200_000, encoding="utf-8")
    registry = _registry(scratch)

    page = registry.execute("read_file", {"path": "正好.txt"})
    assert isinstance(page, str) and len(page) == 200_000


def test_an_unauthorized_neighbour_directory_is_refused(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    outside = tmp_path / "neighbour"
    outside.mkdir()
    (outside / "secret.txt").write_text("邻居的秘密\n" * 100, encoding="utf-8")
    registry = _registry(scratch, roots=[RootDir(path=scratch, writable=True)])

    with pytest.raises(PermissionError):
        registry.execute("read_file", {"path": str(outside / "secret.txt")})
    with pytest.raises(PermissionError):
        registry.execute("read_file_lines", {"path": str(outside / "secret.txt")})


def test_a_symlink_pointing_outside_every_root_is_refused(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    outside = tmp_path / "neighbour"
    outside.mkdir()
    (outside / "secret.txt").write_text("邻居的秘密\n", encoding="utf-8")
    (scratch / "link.txt").symlink_to(outside / "secret.txt")
    registry = _registry(scratch, roots=[RootDir(path=scratch, writable=True)])

    with pytest.raises(PermissionError):
        registry.execute("read_file", {"path": "link.txt"})
    with pytest.raises(PermissionError):
        registry.execute("read_file_lines", {"path": "link.txt"})


def test_a_root_withdrawn_at_runtime_is_refused_on_the_next_call(tmp_path):
    scratch = tmp_path / "scratch"
    extra = tmp_path / "extra"
    for directory in (scratch, extra):
        directory.mkdir()
    (extra / "notes.txt").write_text("工作笔记\n", encoding="utf-8")
    roots = [RootDir(path=scratch, writable=True), RootDir(path=extra, writable=False)]
    registry = _registry(scratch, roots=roots)
    assert registry.execute("read_file", {"path": str(extra / "notes.txt")}) == "工作笔记\n"

    roots.pop()  # the user withdraws the folder mid-session
    with pytest.raises(PermissionError):
        registry.execute("read_file", {"path": str(extra / "notes.txt")})


def test_a_read_only_root_is_readable_but_not_writable(tmp_path):
    scratch = tmp_path / "scratch"
    readonly = tmp_path / "readonly"
    for directory in (scratch, readonly):
        directory.mkdir()
    (readonly / "数据.txt").write_text("只读材料\n", encoding="utf-8")
    registry = _registry(
        scratch,
        roots=[RootDir(path=scratch, writable=True), RootDir(path=readonly, writable=False)],
    )

    assert registry.execute("read_file", {"path": str(readonly / "数据.txt")}) == "只读材料\n"
    with pytest.raises(PermissionError):
        registry.execute(
            "write_file", {"path": str(readonly / "新.txt"), "content": "不许写"}
        )


def test_two_authorized_roots_are_both_readable(tmp_path):
    scratch = tmp_path / "scratch"
    second = tmp_path / "second"
    for directory in (scratch, second):
        directory.mkdir()
    _build_zh_csv(second / "第二根.csv")
    registry = _registry(
        scratch,
        roots=[RootDir(path=scratch, writable=True), RootDir(path=second, writable=False)],
    )

    page = registry.execute("read_file_lines", {"path": str(second / "第二根.csv")})
    assert FACT_HEAD in page["content"]
    assert page["path"] == str(second / "第二根.csv")


# -- the reader result must survive the spill / retrieval seam --------------------


class PagingProvider(ProviderClient):
    """Follows only the reader's own coordinates, then retrieves a spilled page.

    Each read asks for a full page (``max_lines`` = the reader's cap), so the result is larger
    than the spill threshold and comes back to the model as a locator — exactly the seam a real
    turn goes through.
    """

    def __init__(self, path: str, mid_line: int, tail_line: int):
        self.path, self.mid_line, self.tail_line = path, mid_line, tail_line
        self.calls = 0
        self.received: list = []
        self.locators: list[str] = []

    def capabilities(self, model):
        return ModelCapabilities()

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        results = [m for m in messages if m.get("role") == "tool"]
        if self.calls == 1:
            return AssistantTurn(
                tool_calls=[ToolCall(id="head", name="read_file_lines",
                                     arguments={"path": self.path, "max_lines": 2000})],
                finish_reason="tool_calls",
            )
        if self.calls == 2:
            return AssistantTurn(
                tool_calls=[ToolCall(id="mid", name="read_file_lines",
                                     arguments={"path": self.path,
                                                "start_line": self.mid_line,
                                                "max_lines": 2000})],
                finish_reason="tool_calls",
            )
        if self.calls == 3:
            return AssistantTurn(
                tool_calls=[ToolCall(id="tail", name="read_file_lines",
                                     arguments={"path": self.path,
                                                "start_line": self.tail_line,
                                                "max_lines": 2000})],
                finish_reason="tool_calls",
            )
        if self.calls == 4:
            # Every page that the engine spilled gets retrieved exactly as instructed; a page
            # small enough to come back inline is simply read in place.
            calls = []
            for index, message in enumerate(results):
                locator = self._locator(message["content"])
                if locator is None:
                    continue
                self.locators.append(locator)
                calls.append(ToolCall(id=f"retrieve{index}", name="read_tool_output",
                                      arguments={"locator": locator}))
            return AssistantTurn(tool_calls=calls, finish_reason="tool_calls")
        self.received = results
        return AssistantTurn(text="scripted stop", finish_reason="stop")

    @staticmethod
    def _locator(content) -> str | None:
        # The engine's truncate layer keeps the result's first lines inline and appends the
        # locator instruction, so read the locator the way the model is told to.
        match = re.search(r"spill:[0-9a-f]{16}", str(content))
        return match.group(0) if match else None


def test_reader_pages_reach_the_provider_through_the_retrieval_seam(tmp_path):
    """离线 provider 捕获：正文经真实 spill/取回接缝后，模型真的看得到（非 helper 返回值）。"""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    lines = _build_zh_csv(scratch / "材料.csv")
    roots = [RootDir(path=scratch, writable=True)]
    registry = ToolRegistry()
    registry.register_all(expand(["files"], AgentContext(workspace=scratch, roots=roots)))
    registry.register_all(spill_tools(tmp_path / "spill"))
    provider = PagingProvider(
        "材料.csv", _fact_line(lines, FACT_MID), _fact_line(lines, FACT_TAIL)
    )
    engine = TurnEngine(
        provider=provider,
        registry=registry,
        permissions=PermissionEngine(workspace_root=scratch),
        model="scripted",
        tool_spill_root=tmp_path / "spill",
        truncate_layer=True,
        max_iterations=8,
    )
    engine.compaction_settings = lambda: {"enabled": False}

    import asyncio

    async def drive():
        return [event async for event in engine.run("读材料.csv 的头、中、尾各一处事实")]

    events = asyncio.run(drive())
    errors = [event.data for event in events if event.type.value == 'error']
    assert not errors, errors

    seen = _visible("\n".join(str(m["content"]) for m in provider.received))
    assert FACT_HEAD in seen
    assert FACT_MID in seen
    assert FACT_TAIL in seen
    assert len(provider.locators) >= 2, "the large pages must have gone through the spill seam"
    retrieved = [json.loads(m['content']) for m in provider.received
                 if str(m.get('tool_call_id', '')).startswith('retrieve')]
    assert len(retrieved) >= 2
    assert any(FACT_HEAD in page['text'] for page in retrieved)
    assert any(FACT_MID in page['text'] for page in retrieved)


def _visible(text: str) -> str:
    """读模型真正拿到的字节：工具结果的 JSON 转义不改变字符本身，这里把它们还原回来，
    好让断言说的是"事实在不在"，而不是"它有没有被转义"。"""
    return re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), text)

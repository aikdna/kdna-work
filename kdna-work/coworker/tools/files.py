"""The file readers: Code's numbered single-root ``read_file`` and Cowork's bounded multi-root
``read_file`` / ``read_file_lines``.

**Code face (`file_tools`)** — the toolkit's `read_file` returns raw text (the agent can't cite
path:line without counting) and raises outright on large files (the agent errors and guesses).
This one returns `cat -n`-style numbered lines, windows big files instead of failing, and tells
the agent how to continue reading. Read-only, workspace-scoped.

**Cowork face (`multiroot_file_tools`)** — the toolkit's *multi-root* `read_file` /
`read_file_lines` gate on the **whole file's** size (200000 bytes), so "read two lines" failed on
any bigger file. Ours keeps the same two names and the same small-file payload shape, but treats
200000 bytes as a **page** limit: a larger file is paged with exact continuation coordinates
(`next_byte` / `next_start_line` / `next_start_char` for one very long line), bounded memory, and
the live roots list re-resolved on every call. See the section at the bottom of this module.
"""

from __future__ import annotations

import codecs
import hashlib
import re
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Iterable, Optional

from coworker.tools import schema as ai

_DEFAULT_MAX_LINES = 2000
_MAX_LINE_CHARS = 500

_SCHEMA = {
    "type": "function",
    "function": {
        "name": "read_file",
        "description": (
            "Read a text file, returning numbered lines ('   12\\ttext') so code can be "
            "referenced as path:line. Large files are windowed: pass start_line to continue "
            "where the previous read stopped. Read-only."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "File path, relative to the workspace.",
                },
                "start_line": {
                    "type": "integer",
                    "description": "First line to read, 1-based (default 1).",
                },
                "max_lines": {
                    "type": "integer",
                    "description": f"How many lines (default {_DEFAULT_MAX_LINES}).",
                },
            },
            "required": ["path"],
        },
    },
}


def file_tools(workspace: str) -> list:
    root = Path(workspace).resolve()

    def resolve_file(path: str) -> Path:
        target = (root / path).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            raise PermissionError("path escapes the workspace") from None
        return target

    def read_file(
        path: str,
        start_line: int = 1,
        max_lines: int = _DEFAULT_MAX_LINES,
    ) -> dict[str, Any]:
        start = start_line if isinstance(start_line, int) and start_line > 0 else 1
        n = (
            max_lines
            if isinstance(max_lines, int) and max_lines > 0
            else _DEFAULT_MAX_LINES
        )
        n = min(n, _DEFAULT_MAX_LINES)
        try:
            target = resolve_file(path)
        except PermissionError:
            # **W44（第 114 回合）**：只报错不给路 ⇒ 补一句"下一步"（**只改词，行为/形状不变**）：
            # 说清**哪个路径**越界了、以及**两条**可走的路（相对路径／先申请目录授权）。
            return {"error": f"path escapes the workspace: {path} — read a path inside the "
                             "workspace root (relative paths resolve against it); if the file "
                             "lives elsewhere, call request_directory first to get access."}
        if not target.is_file():
            return {"error": f"not a file: {path}"}

        selected: list[str] = []
        total = 0
        try:
            with open(target, "r", encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh, 1):
                    total = i
                    if i < start or len(selected) >= n:
                        continue
                    text = line.rstrip("\n")
                    if len(text) > _MAX_LINE_CHARS:
                        text = text[:_MAX_LINE_CHARS] + "… (line truncated)"
                    selected.append(f"{i:>6}\t{text}")
        except OSError as exc:
            return {"error": f"read failed: {exc}"}

        end = start + len(selected) - 1 if selected else start - 1
        result: dict[str, Any] = {
            "path": str(target.relative_to(root)),
            "start_line": start,
            "end_line": end,
            "total_lines": total,
            "content": "\n".join(selected),
        }
        if end < total:
            result["note"] = (
                f"showing lines {start}-{end} of {total}; "
                f"call again with start_line={end + 1} to continue"
            )
        return result

    read_file.__name__ = "read_file"
    read_file.__doc__ = _SCHEMA["function"]["description"]
    read_file.__aisuite_tool_metadata__ = ai.ToolMetadata(
        name="read_file",
        category="filesystem",
        risk_level="low",
        capabilities=["read"],
        requires_approval=False,
    )
    read_file.__coworker_schema__ = _SCHEMA
    # Internal mechanical snapshots must use the very same root and containment check.
    read_file.__coworker_file_resolver__ = resolve_file
    return [read_file]


# =====================================================================================
# Cowork (multi-root) reading — bounded pages over the session's live roots list
# =====================================================================================

#: 历史门槛 200000 字节；现在是**单页**上限，不再是"整文件"上限。
LINE_PAGE_BYTES = 200_000
FILE_PAGE_BYTES = 200_000
#: 单次磁盘读取块（内存里最多再持有一页正文 ＋ 一个块）。
CHUNK_BYTES = 64 * 1024
#: 为给出精确 `total_lines` 容许的单次扫描量；更大的文件不再声称总数。
SCAN_BUDGET_BYTES = 8 * 1024 * 1024
#: `max_lines` 的默认值（与 aisuite 旧多根 reader 逐字相同）与硬上限（与上面的 `read_file` 同口径）。
DEFAULT_MAX_LINES = 100
MAX_LINES = 2_000

_ENCODING = "utf-8"
#: 认的行分隔（与历史 `str.splitlines()` 对普通文本文件的三种形态一致）。
_BREAK = re.compile(r"\r\n|\r|\n")

# The engine opts in when it needs evidence of the actual bytes returned by a read.
# Keeping the evidence with the result avoids reopening or re-resolving the path.
capture_full_text_read: ContextVar[Optional[int]] = ContextVar("capture_full_text_read", default=None)


class FullTextRead(str):
    def __new__(cls, text: str, *, target: Path, raw: bytes, write_step_limit: int):
        result = super().__new__(cls, text)
        result.target = str(target)
        result.sha256 = "sha256:" + hashlib.sha256(raw).hexdigest()
        result.write_step_limit = write_step_limit
        return result


_MULTIROOT_READ_FILE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "read_file",
        "description": (
            "Read a UTF-8 text file under the session's directories. Files that fit in one "
            "page come back as their exact text; a larger file comes back as one bounded page "
            "with `start_byte`/`end_byte`/`has_more`/`next_byte` — call again with "
            "`start_byte=next_byte` to continue. Read-only."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": (
                        "File path. Relative paths resolve against the primary directory; "
                        "an absolute path must be inside one of the session's directories."
                    ),
                },
                "start_byte": {
                    "type": "integer",
                    "description": (
                        "Byte offset to start at (default 0). Use the `next_byte` of the "
                        "previous page to continue."
                    ),
                },
            },
            "required": ["path"],
        },
    },
}

_MULTIROOT_READ_FILE_LINES_SCHEMA = {
    "type": "function",
    "function": {
        "name": "read_file_lines",
        "description": (
            "Read a line range from a UTF-8 text file under the session's directories. Large "
            "files are paged instead of refused: the result reports the lines it actually "
            "covered (`start_line`/`end_line`), the file's `total_lines` when it was counted, "
            "`has_more`, and the exact coordinate to continue with (`next_start_line`, plus "
            "`next_start_char` when one very long line was cut). Read-only."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": (
                        "File path. Relative paths resolve against the primary directory; "
                        "an absolute path must be inside one of the session's directories."
                    ),
                },
                "start_line": {
                    "type": "integer",
                    "description": "First line to read, 1-based (default 1).",
                },
                "max_lines": {
                    "type": "integer",
                    "description": (
                        f"How many lines to read (default {DEFAULT_MAX_LINES}, at most "
                        f"{MAX_LINES}). One page also stops at {LINE_PAGE_BYTES} bytes."
                    ),
                },
                "start_char": {
                    "type": "integer",
                    "description": (
                        "Character offset inside `start_line` (default 0). Use the "
                        "`next_start_char` of the previous page when a single line was too "
                        "long for one page."
                    ),
                },
            },
            "required": ["path"],
        },
    },
}


def _root_pairs(roots: Optional[Iterable[Any]]) -> list[tuple[Path, bool]]:
    """Live ``[(resolved path, writable)]`` snapshot. Accepts dicts, str/Path and RootDir-like
    objects — the same shapes the session's shared roots list carries — and is read again on
    **every** call, so a folder added or withdrawn mid-session takes effect immediately."""
    out: list[tuple[Path, bool]] = []
    for entry in roots or []:
        if isinstance(entry, dict):
            path, writable = entry.get("path"), bool(entry.get("writable", False))
        elif isinstance(entry, (str, Path)):
            path, writable = entry, False
        else:  # duck-typed RootDir
            path = getattr(entry, "path", None)
            writable = bool(getattr(entry, "writable", False))
        if path is None:
            continue
        out.append((Path(path).expanduser().resolve(), writable))
    return out


def _resolve_rooted(pairs: list[tuple[Path, bool]], path: str) -> Path:
    """Absolute, symlink-resolved path that must land inside one of the current roots."""
    if not pairs:
        raise PermissionError(f"Path escapes allowed roots: {path}")
    raw = Path(path).expanduser()
    primary = pairs[0][0]
    candidate = raw.resolve() if raw.is_absolute() else (primary / raw).resolve()
    for root, _writable in pairs:
        try:
            candidate.relative_to(root)
        except ValueError:
            continue
        return candidate
    raise PermissionError(f"Path escapes allowed roots: {path}")


def _display_rooted(candidate: Path, primary: Path) -> str:
    """Relative to the primary root; files in another root show their absolute path (the same
    round-trippable display the aisuite toolkit used)."""
    try:
        return candidate.relative_to(primary).as_posix()
    except ValueError:
        return str(candidate)


def _rooted_file(pairs: list[tuple[Path, bool]], path: str) -> Path:
    target = _resolve_rooted(pairs, path)
    if not target.exists():
        raise ValueError(f"File does not exist: {path}")
    if not target.is_file():
        raise ValueError(f"Path is not a file: {path}")
    return target


class _Stream:
    """Bounded reads + incremental UTF-8 decode. ``buffer[pos:]`` is decoded-but-unconsumed
    text; at most one chunk is read at a time, so a huge line can never be slurped."""

    def __init__(self, handle, *, chunk_bytes: int = CHUNK_BYTES) -> None:
        self._handle = handle
        self._chunk_bytes = chunk_bytes
        self._decoder = codecs.getincrementaldecoder(_ENCODING)(errors="strict")
        self.buffer = ""
        self.pos = 0
        self.eof = False
        self.bytes_read = 0
        self.chunks = 0
        self.max_chunk = 0

    def refill(self) -> None:
        if self.pos:
            self.buffer = self.buffer[self.pos:]
            self.pos = 0
        if self.eof:
            return
        chunk = self._handle.read(self._chunk_bytes)
        if not chunk:
            self.eof = True
            tail = self._decoder.decode(b"", final=True)
            if tail:
                self.buffer += tail
            return
        self.bytes_read += len(chunk)
        self.chunks += 1
        self.max_chunk = max(self.max_chunk, len(chunk))
        self.buffer += self._decoder.decode(chunk, final=False)

    def drop(self) -> None:
        """Throw the whole unconsumed window away (used while skipping lines)."""
        self.buffer = ""
        self.pos = 0

    def fill(self) -> bool:
        """Make sure unconsumed text is available. False only at EOF with an empty window."""
        while self.pos >= len(self.buffer):
            if self.eof:
                return False
            self.refill()
        return True


def _skip_to_line(stream: _Stream, target_line: int) -> int:
    """Drop every line before ``target_line`` **without retaining its text**; return the count
    of finished lines. A gigantic skipped line costs a few counters, not memory."""
    line_no = 0
    while line_no < target_line:
        if not stream.fill():
            break
        text = stream.buffer
        breaks = _BREAK.findall(text, stream.pos)
        if not breaks:
            stream.drop()
            continue
        if line_no + len(breaks) < target_line:
            line_no += len(breaks)
            stream.drop()
            continue
        for _ in range(target_line - line_no):
            match = _BREAK.search(stream.buffer, stream.pos)
            assert match is not None  # counted above, over the same window
            stream.pos = match.end()
        line_no = target_line
    return line_no


def _count_lines(target: Path) -> int:
    """Exact line count, streaming with bounded memory. Called only inside the scan budget."""
    breaks = 0
    tail_nonempty = False
    with open(target, "rb") as handle:
        decoder = codecs.getincrementaldecoder(_ENCODING)(errors="strict")
        while True:
            chunk = handle.read(CHUNK_BYTES)
            text = decoder.decode(chunk, final=not chunk)
            if text:
                found = list(_BREAK.finditer(text))
                if found:
                    breaks += len(found)
                    tail_nonempty = bool(text[found[-1].end():])
                else:
                    tail_nonempty = True
            if not chunk:
                break
    return breaks + (1 if tail_nonempty else 0)


def _read_byte_page(target: Path, start: int, limit: int) -> tuple[str, int]:
    """One raw-text page from ``start``: at most ``limit`` bytes, and both ends land on a
    character boundary (a cursor that points inside a multi-byte character resumes at the next
    character instead of failing)."""
    with open(target, "rb") as handle:
        handle.seek(start)
        raw = handle.read(limit + 4)
    if not raw:
        return "", start
    for skip in range(4):
        window = raw[skip:]
        if not window:
            return "", start + skip
        cut_limit = len(window) if len(window) <= limit else limit
        for cut in range(cut_limit, max(-1, cut_limit - 4), -1):
            try:
                return window[:cut].decode(_ENCODING), start + skip + cut
            except UnicodeDecodeError:
                continue
    raise ValueError(
        f"read_file reads UTF-8 text only: {target.name} is not valid UTF-8 at byte {start}"
    )


def _fit_chars(text: str, byte_budget: int) -> int:
    """How many leading characters of ``text`` fit in ``byte_budget`` UTF-8 bytes (never splits
    a character — a character is kept whole or not at all)."""
    if byte_budget <= 0 or not text:
        return 0
    if len(text) <= byte_budget and len(text.encode(_ENCODING)) <= byte_budget:
        return len(text)
    low, high = 0, min(len(text), byte_budget)
    while low < high:
        middle = (low + high + 1) // 2
        if len(text[:middle].encode(_ENCODING)) <= byte_budget:
            low = middle
        else:
            high = middle - 1
    return low


def multiroot_file_tools(roots: Optional[Iterable[Any]]) -> list:
    """Bounded, multi-root ``read_file`` / ``read_file_lines`` over a **live** roots list.

    与 `catalog._files()` 原先用的 aisuite 多根 reader 同名同参：小文件逐字沿用旧语义
    （`read_file` 返回整份原文 `str`；`read_file_lines` 返回
    `path/start_line/end_line/total_lines/content`），大文件改成**分页＋续读坐标**。
    """

    def resolve_file(path: str) -> Path:
        return _resolve_rooted(_root_pairs(roots), path)

    def read_file(path: str, start_byte: int = 0) -> Any:
        """Read a UTF-8 text file under the session's directories (bounded pages)."""
        pairs = _root_pairs(roots)
        target = _rooted_file(pairs, path)
        size = target.stat().st_size
        try:
            start = max(0, min(int(start_byte or 0), size))
        except (TypeError, ValueError):
            raise ValueError("start_byte must be an integer")
        if start == 0 and size <= FILE_PAGE_BYTES:
            # 旧语义：放得下一页就整份原文给回（str），一个字节都不改。
            write_step_limit = capture_full_text_read.get()
            if write_step_limit is None:
                return target.read_text(encoding=_ENCODING)
            with target.open("rb") as handle:
                raw = handle.read(FILE_PAGE_BYTES + 1)
            if len(raw) <= FILE_PAGE_BYTES:
                text = _BREAK.sub("\n", raw.decode(_ENCODING))
                return FullTextRead(text, target=target, raw=raw, write_step_limit=write_step_limit)
            # The file grew after stat. Keep the normal paged result without a receipt.
            size = max(target.stat().st_size, len(raw))
        content, end = _read_byte_page(target, start, FILE_PAGE_BYTES)
        has_more = end < size
        result: dict[str, Any] = {
            "path": _display_rooted(target, pairs[0][0]),
            "start_byte": start,
            "end_byte": end,
            "total_bytes": size,
            "content": content,
            "has_more": has_more,
            "next_byte": end if has_more else None,
        }
        if has_more:
            result["note"] = (
                f"showed bytes {start}-{end} of {size} (one page is {FILE_PAGE_BYTES} bytes); "
                f"call read_file again with start_byte={end} to continue"
            )
        return result

    def read_file_lines(
        path: str,
        start_line: int = 1,
        max_lines: int = DEFAULT_MAX_LINES,
        start_char: int = 0,
    ) -> dict[str, Any]:
        """Read a line range from a UTF-8 text file under the session's directories."""
        if not isinstance(start_line, int) or start_line < 1:
            raise ValueError("start_line must be >= 1")
        if not isinstance(max_lines, int) or max_lines < 1:
            raise ValueError("max_lines must be >= 1")
        if not isinstance(start_char, int) or start_char < 0:
            raise ValueError("start_char must be >= 0")
        want = min(max_lines, MAX_LINES)
        pairs = _root_pairs(roots)
        target = _rooted_file(pairs, path)
        size = target.stat().st_size

        page: list[str] = []
        truncated = False
        next_line: Optional[int] = None
        next_char: Optional[int] = None
        finished = False
        bytes_used = 0

        with open(target, "rb") as handle:
            stream = _Stream(handle)
            line_no = _skip_to_line(stream, start_line - 1)
            while len(page) < want:
                if not stream.fill():
                    finished = True
                    break
                this_line = line_no + 1
                skip = start_char if this_line == start_line else 0
                piece: list[str] = []
                taken = 0
                while True:
                    text = stream.buffer
                    pos = stream.pos
                    if pos >= len(text):
                        if not stream.fill():
                            break  # EOF terminates the last line
                        continue
                    match = _BREAK.search(text, pos)
                    stop = match.start() if match else len(text)
                    available = text[pos:stop]
                    if skip:
                        drop = min(skip, len(available))
                        stream.pos = pos + drop
                        skip -= drop
                        if skip and match is not None:
                            # 游标落在这一行的行尾/行尾之后 ⇒ 该行剩余为空，别再往后跳
                            # （过零宽度窗口而不清游标会把这里转成死循环）。
                            skip = 0
                        if skip:
                            continue
                        pos = stream.pos
                        available = text[pos:stop]
                    take = _fit_chars(available, LINE_PAGE_BYTES - bytes_used)
                    if take:
                        piece.append(available[:take])
                        bytes_used += len(available[:take].encode(_ENCODING))
                        taken += take
                        stream.pos = pos + take
                    if take < len(available):
                        # 一页装不下这一行 ⇒ 给**可续的字符游标**，不静默截断。
                        truncated = True
                        next_line = this_line
                        next_char = (start_char if this_line == start_line else 0) + taken
                        break
                    if match is None:
                        continue
                    stream.pos = match.end()
                    break
                page.append("".join(piece))
                if truncated:
                    break
                line_no = this_line

            if truncated:
                has_more = True
            elif finished:
                has_more = False
            else:
                has_more = stream.fill()
                next_line = line_no + 1 if has_more else None

        if finished:
            total_lines: Optional[int] = line_no
            total_exact = True
        elif size <= SCAN_BUDGET_BYTES:
            total_lines = _count_lines(target)
            total_exact = True
        else:
            # 没扫到尾就不声称总数（既不编造，也不为它多读一份）。
            total_lines = None
            total_exact = False

        result: dict[str, Any] = {
            "path": _display_rooted(target, pairs[0][0]),
            "start_line": start_line,
            "end_line": start_line + len(page) - 1 if page else start_line - 1,
            "total_lines": total_lines,
            "total_lines_exact": total_exact,
            "content": "\n".join(page),
            "has_more": has_more,
            "next_start_line": next_line if has_more else None,
            "next_start_char": next_char if has_more else None,
            "line_truncated": truncated,
        }
        if truncated:
            result["note"] = (
                f"line {next_line} is longer than one page ({LINE_PAGE_BYTES} bytes); this page "
                f"holds its characters {next_char - taken}-{next_char}. Call read_file_lines "
                f"again with start_line={next_line} and start_char={next_char} to continue that "
                "line."
            )
        elif has_more:
            result["note"] = (
                f"showed lines {start_line}-{result['end_line']}"
                + (f" of {total_lines}" if total_lines is not None else "")
                + f"; call read_file_lines again with start_line={next_line} to continue"
            )
        return result

    read_file.__aisuite_tool_metadata__ = ai.ToolMetadata(
        name="read_file",
        category="filesystem",
        risk_level="low",
        capabilities=["read_file"],
        requires_approval=False,
    )
    read_file.__coworker_schema__ = _MULTIROOT_READ_FILE_SCHEMA
    read_file_lines.__aisuite_tool_metadata__ = ai.ToolMetadata(
        name="read_file_lines",
        category="filesystem",
        risk_level="low",
        capabilities=["read_file_lines"],
        requires_approval=False,
    )
    read_file_lines.__coworker_schema__ = _MULTIROOT_READ_FILE_LINES_SCHEMA
    read_file.__coworker_file_resolver__ = resolve_file
    read_file_lines.__coworker_file_resolver__ = resolve_file
    return [read_file, read_file_lines]

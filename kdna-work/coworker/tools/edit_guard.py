"""**W42 · 编辑可靠性**（第 108 回合，2026-09-28）——读后写校验 ＋ 外部改动检测 ＋ 最相近候选 ＋ 同路径串行。

**外部对照（顾问实读对面）**：它的 `edit` 有九级回退＋唯一性门＋相似度 0.65，**但失败只回四条固定文本、
不给最相近片段**；`write`／`apply_patch` **无锁、全仓无 mtime／哈希读后写校验**；
`edit.txt:3-4`／`write.txt:5` **声称"没读过就报错"，代码里没有任何已读检查**（`hasRead|readFiles|mustRead|wasRead` 0 命中）
⇒ **文档声称 ≠ 实现**。**我们这边今天同样是"没读过就能改、外部改过也照改"**（见 `edit_guard_census.py` 的两条复现）。

**这一版做四件事**（**只在编辑／写工具层，不碰判断层**）：

  * **① 读后写**：**这一会话里没读过的文件 ⇒ 第一次写被拒**（逐字文案见 `REFUSE_UNREAD`）。
    **第 126 回合（指挥裁定）加一格**：**只对"盘上已存在"的路径**要求——**新建路径（文件还不存在）放行**，
    因为**不存在的文件读不到**，对"新建"要求"先读"是死锁（第 125 件实测的那条）；**已存在路径那条一个字没动**；
  * **② 外部改动检测**：**读过之后盘上又变了（mtime／size／digest 任一不同）⇒ 写被拒**（`REFUSE_CONFLICT`）；
  * **③ 失败给最相近候选＋行号**：`closest_candidate()`（**不是**"只回四条固定文本"）；
  * **④ 同路径串行**：`lock_for(path)` —— 同一路径的写**串行**（引擎本来就把写串行化，这里把它**按路径显式化**）。
"""

from __future__ import annotations

import hashlib
import contextlib
import re
import threading
from pathlib import Path
from typing import Any, Optional

#: 会被记进"读过的账"的工具。
READ_TOOLS: tuple[str, ...] = ("read_file", "read_file_lines")
#: 会被拦/记账的写入类工具。
EDIT_TOOLS: tuple[str, ...] = ("write_file", "replace_in_file", "apply_patch", "apply_unified_diff")

#: **逐字文案**（验收 (a)(b) 都要逐字给）。
REFUSE_UNREAD = ("refuse: {path} has not been read in this session — read it first "
                 "(read_file / read_file_lines), then write")
REFUSE_CONFLICT = ("conflict: {path} changed on disk since you read it "
                   "(mtime {mtime_before} -> {mtime_now}, size {size_before} -> {size_now}) "
                   "— re-read it before writing")


def digest_of(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


def snapshot(path: Path) -> dict[str, Any]:
    """`{mtime, size, digest}` —— 两处任一不同就算"变了"。"""

    try:
        stat = path.stat()
    except OSError:
        return {"mtime": None, "size": None, "digest": ""}
    return {"mtime": round(stat.st_mtime, 6), "size": stat.st_size, "digest": digest_of(path)}


def closest_candidate(text: str, needle: str) -> Optional[tuple[int, str]]:
    """**最相近的那一行 ＋ 行号**（验收 (c)）。

    口径：先按**公共前缀长度**比（同缩进／同开头最容易写错），并列时取**行号最小**的那一条。
    找不到任何非空行 ⇒ `None`。
    """

    want = str(needle or "").strip()
    best: Optional[tuple[int, int, str]] = None       # (共同前缀长度, 行号, 行)
    for index, line in enumerate(str(text or "").splitlines(), start=1):
        if not line.strip():
            continue
        common = 0
        for a, b in zip(line.strip(), want):
            if a != b:
                break
            common += 1
        if best is None or common > best[0]:
            best = (common, index, line)
    if best is None:
        return None
    return best[1], best[2]


# ── 第 156 件 · 同路径并发写的锁：**进程级**（不是每引擎一把） ──────────────────────────
#
# **实测出来的缺口（本件先量的）**：锁原来挂在 `EditGuard` 实例上，而 `EditGuard` 是**每个引擎一个**
# （`TurnEngine.__init__` 里 `self.edit_guard = EditGuard()`）⇒
#   `g1.lock_for(p) is g2.lock_for(p)` ＝ **False** ⇒ **两个执行体（两个引擎/两条会话）写同一路径时
#   根本不互相排队**；实测"两线程各自 读→算→写 同一文件"**丢了更新**（最终 1，期望 2）。
# 于是把它改成**进程级**：同一个进程里**所有引擎共用同一把按路径的锁**。
#
# **边界（如实）**：这只覆盖**同一进程内的多个执行体**；**跨进程**（两个 Work 进程写同一工作区）
# 它管不了 —— 那一层由 **读后写校验 ＋ 外部改动检测**（本模块的 ①②）兜：真被改了，第二次写会被拒。
_PATH_LOCKS: dict[str, threading.Lock] = {}
_PATH_LOCKS_GUARD = threading.Lock()


def path_lock_key(path: str | Path) -> str:
    """锁的键：**解析成绝对路径**（`/a/./b` 与 `/a/b` 必须是同一把锁），解析不了就用原串。"""

    try:
        return str(Path(path).expanduser().resolve())
    except OSError:
        return str(path)


def process_path_lock(path: str | Path) -> threading.Lock:
    """**进程级**的按路径锁（同一进程内所有引擎共用）。"""

    key = path_lock_key(path)
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PATH_LOCKS[key] = lock
        return lock


class EditGuard:
    """**这一会话的编辑账**：读过哪些文件（快照）＋ 每条路径的写锁（**进程级**，见上）。"""

    def __init__(self) -> None:
        self._snapshots: dict[str, dict[str, Any]] = {}

    # -- 账 ----------------------------------------------------------------- #
    def note_read(self, path: str | Path) -> None:
        target = Path(path)
        if target.is_file():
            self._snapshots[str(target)] = snapshot(target)

    def forget(self, path: str | Path) -> None:
        self._snapshots.pop(str(path), None)

    def read_paths(self) -> list[str]:
        return sorted(self._snapshots)

    # -- 门 ----------------------------------------------------------------- #
    def check(self, path: str | Path) -> Optional[dict[str, Any]]:
        """`None` ＝ 放行；否则返回**一条结构化拒绝**（`error` 就是逐字文案）。"""

        target = Path(path)
        key = str(target)
        before = self._snapshots.get(key)
        if before is None:
            # **第 126 回合（指挥裁定）· "新路径"那一格**：**只对"盘上已存在"的路径**要求读后写。
            # **理由（逐字）**：**不存在的文件读不到** —— 对"新建文件"要求"先读"，就是把闸门变成**死锁**
            # （第 125 件实测：被拒后改走新路径、新路径**同样被拒** ⇒ 只能问人、那条活做不完）。
            # **"已存在路径必须读后写"这条一个字没动**：下面那支照旧拒（`unread_before_write`）。
            # 这条**不是放宽保护面**：新路径上**没有可被覆盖的既有内容**，本闸门要防的"覆盖没读过的内容"在这里不存在。
            if not target.exists():
                return None
            return {"error": REFUSE_UNREAD.format(path=key), "refused": True,
                    "reason": "unread_before_write", "path": key}
        now = snapshot(target)
        if (now["mtime"], now["size"], now["digest"]) != (before["mtime"], before["size"],
                                                          before["digest"]):
            return {"error": REFUSE_CONFLICT.format(path=key, mtime_before=before["mtime"],
                                                    mtime_now=now["mtime"],
                                                    size_before=before["size"],
                                                    size_now=now["size"]),
                    "refused": True, "reason": "changed_on_disk_since_read", "path": key}
        return None

    def lock_for(self, path: str | Path) -> threading.Lock:
        """**同一路径一把锁**（**进程级**）⇒ 并发写同路径**串行**（验收 (d)）。"""

        return process_path_lock(path)

    @contextlib.contextmanager
    def lock_all(self, paths: "list[str] | tuple[str, ...]"):
        """**一次调用涉及的所有路径一起上锁**（第 156 件；验收 (d) 的另一半）。

        为什么要一起上：`_guard_target()` 早就为多文件补丁抽出了**全部**路径，但引擎只锁了**第一个**
        （实测：3 文件补丁只有 `a.py` 上锁，`b.py`/`c.py` 裸露）。

        为什么按**排序后**的顺序获取：两个并发补丁若各自按不同顺序加锁会**互相等成死锁**；
        全进程统一"按路径字典序"获取 ⇒ 不会成环。
        """

        keys = sorted({path_lock_key(p) for p in (paths or []) if str(p or "")})
        locks = [process_path_lock(k) for k in keys]
        for lock in locks:
            lock.acquire()
        try:
            yield
        finally:
            for lock in reversed(locks):
                lock.release()

    def conflict_hint(self, path: str | Path, *, needle: str = "") -> dict[str, Any]:
        """失败时给**最相近候选＋行号**（验收 (c)）——把现在盘上的内容当候选池。"""

        target = Path(path)
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return {}
        found = closest_candidate(text, needle)
        if found is None:
            return {}
        line_no, line = found
        return {"closest_line": line_no, "closest_text": line[:200]}


_DIFF_HEADER_RE = re.compile(r"^(?:\+\+\+|---)\s+(?P<path>[^\t\n]+)", re.MULTILINE)
_PATCH_HEADER_RE = re.compile(r"^\*\*\*\s+(?:Update|Add|Delete)\s+File:\s*(?P<path>.+)$", re.MULTILINE)


def paths_in_patch(text: str) -> list[str]:
    """**多文件形态**（第 111 回合补账）：从 unified diff／patch 文本里抽出**被改到的路径**。

    两种形状都认：**`--- a/x` / `+++ b/x`**（unified diff）与 **`*** Update File: x`**（我们的 apply_patch 形态）。
    去重、去掉 `a/`、`b/` 前缀与 `/dev/null`，**保持出现顺序**（先出现的先查）。
    """

    found: list[str] = []
    for match in _DIFF_HEADER_RE.finditer(str(text or "")):
        raw = match.group("path").strip()
        if raw in ("/dev/null",):
            continue
        if raw.startswith(("a/", "b/")):
            raw = raw[2:]
        if raw and raw not in found:
            found.append(raw)
    for match in _PATCH_HEADER_RE.finditer(str(text or "")):
        raw = match.group("path").strip()
        if raw and raw not in found:
            found.append(raw)
    return found

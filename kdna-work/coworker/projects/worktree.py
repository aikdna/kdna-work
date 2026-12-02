"""任务级 worktree 隔离（阶段 17p，施工单 B8-B）。

**先写死两个机制各自的边界**（施工单 B 第 1 条，表在文档里，
``docs/task-worktree-isolation-1.md``；这里只用代码钉住可核的那几条）：

* **事后快照**（既有机制，``coworker.recovery``）：在**改动之前**把一个文件拷进状态目录，
  用于"改坏了能拿回那一份字节"。它管的**单位是文件**，对象在**同一个工作树里**，
  负责人是**发起改动的那次运行**（``RecoveryStore`` 自己回收，按 ``keep_n_runs`` /
  ``max_n_bytes`` 自动裁）。
* **任务级 worktree**（本模块）：在**任务开始之前**给这个任务开一个 git 工作树 +
  一条自己的分支，任务**在隔离区里干活**，主分支工作树**不被写**。它管的**单位是任务**，
  负责人是**把任务合回主分支的那一次显式动作**（:meth:`TaskWorktree.fork` /
  :meth:`TaskWorktree.rollback`），失败时的回收由 :meth:`TaskWorktree.remove` 负责
  （脏工作树拒删——与 ``subagents.runner`` 的清理决定同一条纪律）。

两者**不叠加成一条链**：快照管"这一份字节改坏了"，worktree 管"这整个任务跑偏了"。
回退到分叉点用的是 git（``branch -f`` + ``reset --hard`` 在工作树里），**不是**把快照
一份份铺回来——那两件事各有一条路，混起来就会出现"回退了但字节没回退"这种自相矛盾的读数。

**与 B1 对象模型的接口**（施工单 B 第 4 条，不另造任务概念）：隔离区是**一个任务的属性**
（``TaskRecord.isolation``，见 ``projects.store.set_task_isolation``），事件仍走 B4 的
五种一等事件（``project_id`` / ``task_id`` 都在 ``refs`` 里），产物仍进
``Project.artifacts``（``task_id`` 指向同一件任务）。本模块**不认识"项目"**，它只认
``(task_id, 主工作树)``——对象模型的接线在 ``projects.service`` 那一层。

失败的口径是**具名拒绝**（与 ``subagents.runner._resolve_workspace`` 的 fail-closed 一致）：
不是 git 仓 / 工作树建不出来 / 隔离区落在主工作树里 → ``{"ok": False, "error": ...}``，
**绝不悄悄退回共享工作树**。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from ..workspace_snapshot import (
    MAX_FILE_BYTES,
    SAFE_GIT_ENV,
    SAFE_GIT_FLAGS,
    bytes_sha256,
    file_sha256,
    has_symlink_component,
    is_binary_bytes,
    is_binary_file,
    safe_git,
    safe_read_bytes,
)
from .deliverable_views import compute_text_diff

#: 任务 id 由 ``projects.models`` 保证是 slug；再挡一次路径穿越（它会进目录名）。
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

#: 状态名。``TaskRecord.isolation["state"]`` 只取这几个值（契约门按这份清单核）。
STATE_READY = "ready"
STATE_ROLLED_BACK = "rolled_back"
STATE_REMOVED = "removed"
STATE_FAILED = "failed"
WORKTREE_STATES: tuple[str, ...] = (STATE_READY, STATE_ROLLED_BACK, STATE_REMOVED, STATE_FAILED)

_REQUIRED_ISOLATION_KEYS: frozenset[str] = frozenset(
    {"task_id", "main_workspace", "path", "branch", "base_commit", "state"}
)
_MAX_DIFF_FILES = 500


class WorktreeError(RuntimeError):
    """隔离区状态不合法（重复注册、找不到、脏工作树拒删……）。"""


def _unavailable_worktree_diff(
    reason: str,
    *,
    from_sha256: str = "",
    to_sha256: str = "",
) -> dict[str, Any]:
    messages = {
        "binary": ("二进制文件不支持文本行级对比", "Binary file; line diff unavailable"),
        "too_large": ("文件超过行级对比上限（2 MB）", "File exceeds line diff limit (2 MB)"),
        "unavailable": ("暂时无法读取文件内容进行对比", "File content unavailable for diff"),
    }
    zh, en = messages.get(reason, ("无法生成对比", "Diff unavailable"))
    return {
        "available": False,
        "reason": reason,
        "from_revision_id": "",
        "to_revision_id": "",
        "from_draft_number": 0,
        "to_draft_number": 0,
        "from_label_zh": "基线版本",
        "to_label_zh": "隔离分支",
        "from_label_en": "Base commit",
        "to_label_en": "Worktree branch",
        "from_sha256": from_sha256,
        "to_sha256": to_sha256,
        "added_lines": 0,
        "removed_lines": 0,
        "unchanged_lines": 0,
        "unified_diff": "",
        "hunks": [],
        "summary_zh": zh,
        "summary_en": en,
    }


_HOST_PATH_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s'\"(（:：=]))(?:"
    r"/(?:Users|home|private|var|tmp|opt|etc|srv|mnt|Volumes|root|Library|Applications)/[^\s'\"）)\]}:,;]+"
    r"|[A-Za-z]:\\[^\s'\"）)\]}:,;]+"
    r")"
)
_FORBIDDEN_BRANCH_CHARS = frozenset("~^:?*[\\")


def sanitize_worktree_error(text: str, *roots: str | Path) -> str:
    """Redact host absolute paths from worktree/git error messages before returning them."""
    clean = str(text or "")
    candidates: list[str] = []
    for root in roots:
        if not root:
            continue
        raw_s = str(root)
        if raw_s and raw_s != "/":
            candidates.append(raw_s)
        try:
            res_s = str(Path(root).expanduser().resolve(strict=False))
            if res_s and res_s != "/":
                candidates.append(res_s)
        except OSError:
            pass
    try:
        home_s = str(Path.home())
        if home_s and home_s != "/":
            candidates.append(home_s)
    except (OSError, RuntimeError):
        pass
    for prefix in sorted(set(candidates), key=len, reverse=True):
        if prefix in clean:
            clean = clean.replace(prefix, "<workspace>")
    clean = _HOST_PATH_RE.sub("<path>", clean)
    return clean


def _safe_ref_token(ref: str) -> str:
    if not isinstance(ref, str):
        return ""
    clean = ref.strip()
    if (
        not clean
        or clean != ref
        or clean.startswith("-")
        or "\x00" in clean
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in clean)
    ):
        return ""
    return clean


def _validate_branch_name(branch: Any, *, git_cwd: Optional[Path] = None) -> tuple[bool, str]:
    """Strictly validate a Git branch name (anti-NUL, anti-control/space, anti-option, check-ref-format)."""
    if not isinstance(branch, str):
        return False, "branch must be a string"
    if not branch or len(branch) > 200:
        return False, "branch length invalid"
    if "\x00" in branch:
        return False, "branch contains NUL"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in branch):
        return False, "branch contains control or whitespace character"
    if branch.startswith("-"):
        return False, "branch cannot start with '-'"
    if branch.startswith("/") or branch.endswith("/") or "//" in branch:
        return False, "branch has invalid slash placement"
    if ".." in branch or "@{" in branch or branch in {"@", "HEAD", "refs"} or branch.startswith("refs/"):
        return False, "branch contains forbidden sequence or refs/ prefix"
    if any(ch in _FORBIDDEN_BRANCH_CHARS for ch in branch):
        return False, "branch contains forbidden git ref character"
    for segment in branch.split("/"):
        if not segment or segment.startswith(".") or segment.endswith(".") or segment.endswith(".lock"):
            return False, "branch segment invalid"
    cwd = git_cwd if (git_cwd is not None and git_cwd.exists()) else Path.cwd()
    proc = TaskWorktree._safe_git(cwd, "check-ref-format", "--branch", branch, timeout=5.0)
    if proc.returncode != 0:
        return False, "git check-ref-format rejected branch"
    return True, ""


def _is_strictly_outside(candidate: Path, main_workspace: Path) -> bool:
    try:
        cand_res = candidate.resolve(strict=False)
        main_res = main_workspace.resolve(strict=False)
    except OSError:
        return False
    try:
        cand_res.relative_to(main_res)
        return False
    except ValueError:
        pass
    try:
        main_res.relative_to(cand_res)
        return False
    except ValueError:
        pass
    return True


@dataclass
class TaskWorktree:
    """一个任务在**它自己的** git 工作树里干活的那份坐标。

    ``path`` 是隔离区（工作树目录），``branch`` 是它自己的分支，``base_commit`` 是分叉点
    （主工作树当时的 ``HEAD``——"回退到分叉点"就是回到这个提交）。
    """

    task_id: str
    main_workspace: str
    path: str
    branch: str
    base_commit: str
    state: str = STATE_READY
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    forked_at_commit: str = ""
    rolled_back_at: float = 0.0
    removed_at: float = 0.0
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    # -- 读数 --------------------------------------------------------------
    def _extra_config_dirs(self) -> tuple[str, ...]:
        return (self.main_workspace,) if self.main_workspace else ()

    def head(self) -> str:
        """隔离区当前指向哪个提交（跑偏与回退都读它）。"""

        done = self._safe_git(
            self.path,
            "rev-parse",
            "HEAD",
            extra_config_dirs=self._extra_config_dirs(),
        )
        return done.stdout.strip() if done.returncode == 0 else ""

    def status(self) -> str:
        """隔离区里的 ``git status --porcelain`` 原文（"改了哪些字节"的原始读数）。"""

        done = self._safe_git(
            self.path,
            "status",
            "--porcelain",
            extra_config_dirs=self._extra_config_dirs(),
        )
        return done.stdout if done.returncode == 0 else f"(git status 失败: {done.stderr.strip()})"

    def changed_paths(self) -> list[str]:
        return [line[3:] for line in self.status().splitlines() if line.strip()]

    # -- 内部 --------------------------------------------------------------
    @staticmethod
    def _git(
        cwd: str | Path,
        *args: str,
        timeout: float = 15.0,
        extra_config_dirs: Iterable[str | Path] = (),
    ) -> subprocess.CompletedProcess:
        return TaskWorktree._safe_git(
            cwd,
            *args,
            text=True,
            timeout=timeout,
            extra_config_dirs=extra_config_dirs,
        )

    @staticmethod
    def _safe_git(
        cwd: str | Path,
        *args: str,
        text: bool = True,
        env: Optional[dict[str, str]] = None,
        timeout: float = 15.0,
        extra_config_dirs: Iterable[str | Path] = (),
    ) -> subprocess.CompletedProcess:
        """Execute git with isolated env, static safety flags, ``GIT_CONFIG_COUNT`` overrides, and timeout."""
        try:
            return safe_git(
                cwd,
                *args,
                timeout=timeout,
                text=text,
                env=env,
                extra_config_dirs=extra_config_dirs,
            )
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(
                args=["git", *args],
                returncode=124,
                stdout="" if text else b"",
                stderr="git command timed out" if text else b"git command timed out",
            )
        except OSError as exc:
            msg = str(exc)
            return subprocess.CompletedProcess(
                args=["git", *args],
                returncode=127,
                stdout="" if text else b"",
                stderr=msg if text else msg.encode("utf-8", errors="replace"),
            )


class WorktreeManager:
    """给任务开/取/回退隔离区。**一个任务一个隔离区**，注册表在内存里（进程内单写者）。

    注册表钉死两件事：① 同一个 ``task_id`` 不能开第二个（"两个任务共用一个隔离区"必须
    在**注册**这一步就被拒，而不是等它俩撞车）；② 隔离区路径必须在主工作树**之外**，
    且必须是**它自己**那条分支——否则"不污染主分支"就只是句口号。
    """

    def __init__(self, main_workspace: str | Path, *, base_dir: Optional[str | Path] = None) -> None:
        root = Path(main_workspace).expanduser().resolve()
        self.main_workspace = root
        # 默认把隔离区放在主工作树的**兄弟目录**（不在里面）——放在里面的工作树会被主
        # 工作树的 `git status` 看见，那正是"不污染主分支"要避免的读数。
        self.base_dir = Path(base_dir).expanduser().resolve() if base_dir else root.parent / f".{root.name}-worktrees"
        self._worktrees: dict[str, TaskWorktree] = {}

    # -- 读 ----------------------------------------------------------------
    def worktrees(self) -> dict[str, TaskWorktree]:
        return dict(self._worktrees)

    def resolve(self, task_id: str) -> Optional[TaskWorktree]:
        return self._worktrees.get(task_id)

    def rehydrate(self, record: Optional[dict[str, Any]]) -> Optional[TaskWorktree]:
        """Restore an in-memory ``TaskWorktree`` registration from a persisted ``TaskRecord.isolation`` dict.

        Fixes service-restart amnesia: after restart ``_worktrees`` starts empty, so
        ``fork``/``rollback``/``diff_vs_base``/``merge_preview``/``remove`` call ``rehydrate``
        with the persisted record before running. Fails closed (returns ``None``) if the record
        is malformed, removed, points inside ``main_workspace``, belongs to a different repo, or
        its directory no longer exists on disk.
        """
        if not isinstance(record, dict):
            return None
        if not _REQUIRED_ISOLATION_KEYS.issubset(record.keys()):
            return None

        task_id = str(record.get("task_id") or "").strip()
        if not _TASK_ID_RE.match(task_id):
            return None

        state = str(record.get("state") or "").strip()
        if state not in WORKTREE_STATES:
            return None
        if state == STATE_REMOVED:
            return None

        existing = self._worktrees.get(task_id)
        if existing is not None:
            return existing

        raw_branch = record.get("branch")
        branch_ok, _branch_err = _validate_branch_name(raw_branch, git_cwd=self.main_workspace)
        base_commit = _safe_ref_token(str(record.get("base_commit") or ""))
        if not branch_ok or not base_commit:
            return None
        branch = str(raw_branch)

        try:
            rec_main = Path(str(record.get("main_workspace") or "")).expanduser().resolve()
            wt_path = Path(str(record.get("path") or "")).expanduser().resolve()
        except OSError:
            return None

        if rec_main != self.main_workspace:
            return None
        if not _is_strictly_outside(wt_path, self.main_workspace):
            return None
        if not wt_path.is_dir() or not (wt_path / ".git").exists():
            return None

        def _float_field(name: str, default: float = 0.0) -> float:
            try:
                return float(record.get(name) or default)
            except (TypeError, ValueError):
                return default

        worktree = TaskWorktree(
            task_id=task_id,
            main_workspace=str(self.main_workspace),
            path=str(wt_path),
            branch=branch,
            base_commit=base_commit,
            state=state,
            created_at=_float_field("created_at", time.time()),
            updated_at=_float_field("updated_at", time.time()),
            forked_at_commit=str(record.get("forked_at_commit") or ""),
            rolled_back_at=_float_field("rolled_back_at", 0.0),
            removed_at=_float_field("removed_at", 0.0),
            notes=str(record.get("notes") or ""),
        )
        self._worktrees[task_id] = worktree
        return worktree

    def main_branch(self) -> str:
        done = TaskWorktree._git(self.main_workspace, "rev-parse", "--abbrev-ref", "HEAD", timeout=15.0)
        return done.stdout.strip() if done.returncode == 0 else ""

    def main_head(self) -> str:
        done = TaskWorktree._git(self.main_workspace, "rev-parse", "HEAD", timeout=15.0)
        return done.stdout.strip() if done.returncode == 0 else ""

    def main_status(self) -> str:
        done = TaskWorktree._git(self.main_workspace, "status", "--porcelain", timeout=15.0)
        return done.stdout if done.returncode == 0 else ""

    def list_worktrees(self) -> str:
        """``git worktree list`` 的原文——"隔离区真的是一棵独立工作树"的原始读数。"""

        done = TaskWorktree._git(self.main_workspace, "worktree", "list", timeout=15.0)
        return done.stdout if done.returncode == 0 else ""

    def branches(self) -> list[str]:
        done = TaskWorktree._git(
            self.main_workspace, "for-each-ref", "--format=%(refname:short)", "refs/heads", timeout=15.0
        )
        return [line for line in done.stdout.splitlines() if line.strip()]

    # -- 写 ----------------------------------------------------------------
    def create(
        self, task_id: str, *, branch: Optional[str] = None, recreate: bool = False
    ) -> dict[str, Any]:
        """给这个任务开隔离区。**fail-closed**：不是 git 仓 / 建不出来 → 具名拒绝。"""

        if not _TASK_ID_RE.match(task_id or ""):
            return {"ok": False, "error": f"工作树: 任务 id 不合法 {task_id!r}"}
        existing_was_removed = bool(recreate)
        if task_id in self._worktrees:
            existing = self._worktrees[task_id]
            if existing.state != STATE_REMOVED:
                return {
                    "ok": False,
                    "error": (
                        f"工作树: 任务 {task_id} 已经有隔离区了——"
                        f"一个任务一个隔离区；共用一个隔离区必须被拒（施工单 B 负向对照③）"
                    ),
                }
            self._worktrees.pop(task_id, None)
            existing_was_removed = True

        explicit_branch = branch is not None and branch != ""
        branch_name = branch if explicit_branch else f"task/{task_id}"
        branch_ok, _branch_reason = _validate_branch_name(branch_name, git_cwd=self.main_workspace)
        if not branch_ok:
            return {"ok": False, "error": "工作树: 分支名不合法"}
        assert isinstance(branch_name, str)

        probe = TaskWorktree._git(self.main_workspace, "rev-parse", "--git-dir", timeout=15.0)
        if probe.returncode != 0:
            return {
                "ok": False,
                "error": (
                    "工作树: 主工作树不是 git 仓——任务级隔离拒绝执行，"
                    "绝不悄悄退回共享工作树（fail-closed）"
                ),
            }

        resolved_main = self.main_workspace.resolve()
        candidate_base = self.base_dir.resolve(strict=False)
        path = self.base_dir / task_id
        candidate_path = path.resolve(strict=False)
        if not _is_strictly_outside(candidate_base, resolved_main) or not _is_strictly_outside(
            candidate_path, resolved_main
        ):
            return {
                "ok": False,
                "error": "工作树: 隔离区路径不合法，必须位于主工作区之外（fail-closed）",
            }

        if existing_was_removed and not explicit_branch:
            ref_check = TaskWorktree._git(
                self.main_workspace,
                "show-ref",
                "--verify",
                "--quiet",
                f"refs/heads/{branch_name}",
                timeout=10.0,
            )
            if ref_check.returncode == 0:
                branch_name = f"task/{task_id}-{uuid.uuid4().hex[:6]}"

        self.base_dir.mkdir(parents=True, exist_ok=True)
        add = TaskWorktree._git(
            self.main_workspace,
            "worktree",
            "add",
            "--no-checkout",
            "-b",
            branch_name,
            "--",
            str(path),
            timeout=30.0,
        )
        if add.returncode != 0:
            detail = sanitize_worktree_error(
                (add.stderr or add.stdout).strip()[:200],
                self.main_workspace,
                self.base_dir,
                path,
            )
            return {
                "ok": False,
                "error": f"工作树: 建不出隔离区（fail-closed）：{detail}",
            }
        try:
            checkout = TaskWorktree._safe_git(
                path,
                "reset",
                "--hard",
                text=True,
                timeout=30.0,
                extra_config_dirs=(self.main_workspace,),
            )
        except BaseException:
            self._cleanup_failed_create(path, branch_name)
            raise
        if checkout.returncode != 0:
            detail = sanitize_worktree_error(
                (checkout.stderr or checkout.stdout).strip()[:200],
                self.main_workspace,
                self.base_dir,
                path,
            )
            self._cleanup_failed_create(path, branch_name)
            return {
                "ok": False,
                "error": f"工作树: 签出隔离区工作树失败（fail-closed）：{detail}",
            }
        base_commit = self.main_head()
        worktree = TaskWorktree(
            task_id=task_id,
            main_workspace=str(self.main_workspace),
            path=str(path),
            branch=branch_name,
            base_commit=base_commit,
        )
        self._worktrees[task_id] = worktree
        return {"ok": True, "worktree": worktree}

    def _cleanup_failed_create(self, path: Path, branch_name: str) -> None:
        """Best-effort safe cleanup of worktree dir, metadata, and branch after step-2 checkout failure."""
        TaskWorktree._git(
            self.main_workspace,
            "worktree",
            "remove",
            "--force",
            "--",
            str(path),
            timeout=15.0,
        )
        if _is_strictly_outside(path, self.main_workspace):
            shutil.rmtree(path, ignore_errors=True)
        TaskWorktree._git(self.main_workspace, "worktree", "prune", timeout=15.0)
        branch_ok, _err = _validate_branch_name(branch_name, git_cwd=self.main_workspace)
        if branch_ok:
            TaskWorktree._git(
                self.main_workspace,
                "branch",
                "-D",
                "--",
                branch_name,
                timeout=15.0,
            )

    def run(self, task_id: str, command: list[str], *, env: Optional[dict[str, str]] = None) -> dict[str, Any]:
        """在**隔离区里**跑一条命令（任务实际干活的那条路）。"""

        worktree = self._worktrees.get(task_id)
        if worktree is None:
            return {"ok": False, "error": f"工作树: 任务 {task_id} 没有隔离区"}

        done = subprocess.run(
            command,
            cwd=worktree.path,
            capture_output=True,
            text=True,
            env={**os.environ, **(env or {})},
        )
        return {
            "ok": done.returncode == 0,
            "returncode": done.returncode,
            "stdout": done.stdout,
            "stderr": done.stderr,
            "cwd": worktree.path,
        }

    def _read_commit_blob(
        self, worktree_path: str, commit: str, rel_path: str
    ) -> tuple[Optional[bytes], str]:
        safe_commit = _safe_ref_token(commit)
        if not safe_commit or not rel_path or rel_path.startswith("-") or "\x00" in rel_path:
            return None, "unavailable"
        spec = f"{safe_commit}:{rel_path}"
        extra_dirs = (self.main_workspace,)
        size_proc = TaskWorktree._safe_git(
            worktree_path, "cat-file", "-s", spec, text=True, extra_config_dirs=extra_dirs
        )
        if size_proc.returncode != 0:
            return None, "unavailable"
        try:
            blob_size = int((size_proc.stdout or "").strip())
        except ValueError:
            return None, "unavailable"
        if blob_size > MAX_FILE_BYTES:
            return None, "too_large"
        blob_proc = TaskWorktree._safe_git(
            worktree_path, "cat-file", "-p", spec, text=False, extra_config_dirs=extra_dirs
        )
        if blob_proc.returncode != 0:
            return None, "unavailable"
        return blob_proc.stdout, ""

    def _collect_worktree_changes(self, worktree: TaskWorktree) -> tuple[list[tuple[str, str]], str]:
        """Return ``([(rel_path, status)], diff_stat)`` vs ``worktree.base_commit`` (filter-safe)."""
        safe_base = _safe_ref_token(worktree.base_commit)
        if not safe_base:
            return [], ""
        extra_dirs = (self.main_workspace,)
        name_status = TaskWorktree._safe_git(
            worktree.path,
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--name-status",
            "-z",
            safe_base,
            text=True,
            extra_config_dirs=extra_dirs,
        )
        entries_by_path: dict[str, str] = {}
        if name_status.returncode == 0 and name_status.stdout:
            tokens = [t for t in name_status.stdout.split("\x00") if t]
            idx = 0
            while idx + 1 < len(tokens):
                code = tokens[idx]
                rel = tokens[idx + 1]
                idx += 2
                head_char = code[:1].upper()
                if head_char == "A":
                    entries_by_path[rel] = "added"
                elif head_char == "D":
                    entries_by_path[rel] = "deleted"
                else:
                    entries_by_path[rel] = "modified"

        untracked = TaskWorktree._safe_git(
            worktree.path,
            "ls-files",
            "--others",
            "--exclude-standard",
            "-z",
            text=True,
            extra_config_dirs=extra_dirs,
        )
        if untracked.returncode == 0 and untracked.stdout:
            for rel in untracked.stdout.split("\x00"):
                if rel and rel not in entries_by_path:
                    entries_by_path[rel] = "added"

        stat_proc = TaskWorktree._safe_git(
            worktree.path,
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--stat",
            safe_base,
            text=True,
            extra_config_dirs=extra_dirs,
        )
        diff_stat = stat_proc.stdout if stat_proc.returncode == 0 else ""
        ordered = sorted(entries_by_path.items(), key=lambda pair: pair[0])
        return ordered, diff_stat

    def diff_vs_base(
        self,
        task_id: str,
        *,
        context_lines: int = 3,
        max_files: int = _MAX_DIFF_FILES,
    ) -> dict[str, Any]:
        """Compute filter-safe ``TextDiffView``-compatible line diffs relative to ``base_commit``."""
        worktree = self._worktrees.get(task_id)
        if worktree is None:
            return {"ok": False, "error": f"工作树: 任务 {task_id} 没有隔离区"}
        if worktree.state == STATE_REMOVED or not Path(worktree.path).is_dir():
            return {"ok": False, "error": f"工作树: 任务 {task_id} 的隔离区已移除或不存在"}

        bounded_context = max(0, min(int(context_lines), 20))
        bounded_files = max(1, int(max_files))
        wt_root = Path(worktree.path).resolve()
        all_changes, diff_stat = self._collect_worktree_changes(worktree)
        truncated = len(all_changes) > bounded_files
        selected = all_changes[:bounded_files]

        diff_files: list[dict[str, Any]] = []
        for rel_path, status in selected:
            before_bytes: Optional[bytes] = b""
            before_err = ""
            if status != "added":
                before_bytes, before_err = self._read_commit_blob(
                    worktree.path, worktree.base_commit, rel_path
                )

            after_bytes: Optional[bytes] = b""
            after_err = ""
            raw_candidate = wt_root / rel_path
            safe_wt_target = (
                bool(rel_path)
                and "\x00" not in rel_path
                and not Path(rel_path).is_absolute()
                and ".." not in Path(rel_path).parts
                and not has_symlink_component(wt_root, raw_candidate, check_final=True)
            )
            abs_candidate = raw_candidate.resolve(strict=False) if safe_wt_target else wt_root
            inside_wt = False
            if safe_wt_target:
                try:
                    abs_candidate.relative_to(wt_root)
                    inside_wt = True
                except ValueError:
                    inside_wt = False

            if status != "deleted":
                if inside_wt and not abs_candidate.is_symlink() and abs_candidate.is_file():
                    after_bytes, after_err = safe_read_bytes(
                        abs_candidate, max_file_bytes=MAX_FILE_BYTES, root=wt_root
                    )
                else:
                    after_bytes, after_err = None, "unavailable"

            before_size = len(before_bytes) if before_bytes is not None else 0
            after_size = len(after_bytes) if after_bytes is not None else (
                abs_candidate.lstat().st_size
                if (inside_wt and not abs_candidate.is_symlink() and abs_candidate.exists())
                else 0
            )
            before_sha = bytes_sha256(before_bytes) if (before_bytes is not None and status != "added") else ""
            after_sha = bytes_sha256(after_bytes) if (after_bytes is not None and status != "deleted") else ""

            too_large = before_err == "too_large" or after_err == "too_large"
            is_bin = too_large
            if not is_bin:
                b_bin, b_large = is_binary_file(
                    Path(rel_path),
                    size=before_size,
                    sample=before_bytes if before_bytes is not None else b"",
                )
                a_bin, a_large = is_binary_file(
                    Path(rel_path),
                    size=after_size,
                    sample=after_bytes if after_bytes is not None else b"",
                )
                too_large = too_large or b_large or a_large
                is_bin = b_bin or a_bin or too_large

            if too_large:
                diff_obj = _unavailable_worktree_diff(
                    "too_large", from_sha256=before_sha, to_sha256=after_sha
                )
            elif is_bin:
                diff_obj = _unavailable_worktree_diff(
                    "binary", from_sha256=before_sha, to_sha256=after_sha
                )
            elif before_bytes is None or after_bytes is None:
                diff_obj = _unavailable_worktree_diff(
                    "unavailable", from_sha256=before_sha, to_sha256=after_sha
                )
            else:
                try:
                    before_text = before_bytes.decode("utf-8")
                    after_text = after_bytes.decode("utf-8")
                except UnicodeDecodeError:
                    is_bin = True
                    diff_obj = _unavailable_worktree_diff(
                        "binary", from_sha256=before_sha, to_sha256=after_sha
                    )
                else:
                    diff_obj = compute_text_diff(
                        before_text,
                        after_text,
                        from_label_zh="基线版本",
                        to_label_zh="隔离分支",
                        from_label_en="Base commit",
                        to_label_en="Worktree branch",
                        from_sha256=before_sha,
                        to_sha256=after_sha,
                        context_lines=bounded_context,
                    )

            diff_files.append(
                {
                    "path": rel_path,
                    "rel_path": rel_path,
                    "status": status,
                    "change_kind": status,
                    "is_binary": is_bin,
                    "too_large": too_large,
                    "before_bytes": before_size,
                    "after_bytes": after_size,
                    "bytes_delta": after_size - before_size,
                    "before_sha256": before_sha,
                    "after_sha256": after_sha,
                    "added_lines": int(diff_obj.get("added_lines") or 0),
                    "removed_lines": int(diff_obj.get("removed_lines") or 0),
                    "diff": diff_obj,
                }
            )

        isolated_head = worktree.head()
        return {
            "ok": True,
            "readonly": True,
            "task_id": task_id,
            "branch": worktree.branch,
            "base_commit": worktree.base_commit,
            "isolated_head": isolated_head,
            "head_commit": isolated_head,
            "main_branch": self.main_branch(),
            "main_head": self.main_head(),
            "dirty": bool(worktree.status().strip()),
            "diff_stat": diff_stat,
            "truncated": truncated,
            "total_changed_files": len(all_changes),
            "files": diff_files,
            "summary": {
                "total_files": len(diff_files),
                "added": sum(1 for f in diff_files if f["status"] == "added"),
                "modified": sum(1 for f in diff_files if f["status"] == "modified"),
                "deleted": sum(1 for f in diff_files if f["status"] == "deleted"),
                "binary": sum(1 for f in diff_files if f["is_binary"]),
                "added_lines": sum(int(f["added_lines"]) for f in diff_files),
                "removed_lines": sum(int(f["removed_lines"]) for f in diff_files),
            },
        }

    def merge_preview(
        self,
        task_id: str,
        *,
        target_ref: Optional[str] = None,
    ) -> dict[str, Any]:
        """Read-only merge conflict preview via ``git merge-tree --write-tree``.

        Never touches the main working tree, main index, or worktree files. Handles both
        committed branches and dirty worktrees (using an ephemeral temporary ``GIT_INDEX_FILE``).
        """
        worktree = self._worktrees.get(task_id)
        if worktree is None:
            return {"ok": False, "error": f"工作树: 任务 {task_id} 没有隔离区"}
        if worktree.state == STATE_REMOVED or not Path(worktree.path).is_dir():
            return {"ok": False, "error": f"工作树: 任务 {task_id} 的隔离区已移除或不存在"}

        before_main_head = self.main_head()
        before_main_status = self.main_status()

        requested_ref = _safe_ref_token(target_ref) if target_ref else ""
        if target_ref and not requested_ref:
            return {"ok": False, "error": f"工作树: 目标引用不合法 {target_ref!r}"}
        effective_target_ref = requested_ref or before_main_head
        if not effective_target_ref:
            return {"ok": False, "error": "工作树: 主工作树缺少有效 HEAD 提交"}

        verify_target = TaskWorktree._safe_git(
            self.main_workspace, "rev-parse", "--verify", f"{effective_target_ref}^{{commit}}"
        )
        if verify_target.returncode != 0:
            return {
                "ok": False,
                "error": f"工作树: 找不到目标提交 {effective_target_ref!r}",
            }
        target_commit = verify_target.stdout.strip()

        isolated_head = worktree.head()
        dirty = bool(worktree.status().strip())
        all_changes, _stat = self._collect_worktree_changes(worktree)
        changed_files = [rel for rel, _st in all_changes]
        has_changes = bool(changed_files) or (isolated_head != worktree.base_commit)

        target_label = requested_ref or self.main_branch() or target_commit
        if not has_changes:
            return {
                "ok": True,
                "readonly": True,
                "task_id": task_id,
                "branch": worktree.branch,
                "base_commit": worktree.base_commit,
                "isolated_head": isolated_head,
                "target_ref": target_label,
                "target_branch": target_label,
                "target_commit": target_commit,
                "dirty_included": False,
                "has_changes": False,
                "clean": True,
                "can_merge": True,
                "has_conflicts": False,
                "merged_tree": "",
                "conflicts": [],
                "conflict_count": 0,
                "changed_files": [],
                "main_untouched": (
                    self.main_head() == before_main_head
                    and self.main_status() == before_main_status
                ),
            }

        safe_base = _safe_ref_token(worktree.base_commit)
        wt_extra_dirs = (self.main_workspace,)
        if dirty:
            # Build an ephemeral tree OID in an isolated temporary index file without modifying
            # the real worktree index, HEAD, or main checkout.
            with tempfile.TemporaryDirectory(prefix="kdna-wt-preview-") as tmpdir:
                tmp_index = Path(tmpdir) / "index"
                env = {"GIT_INDEX_FILE": str(tmp_index)}
                read_tree = TaskWorktree._safe_git(
                    worktree.path,
                    "read-tree",
                    "HEAD",
                    env=env,
                    timeout=15.0,
                    extra_config_dirs=wt_extra_dirs,
                )
                if read_tree.returncode != 0:
                    detail = sanitize_worktree_error(
                        read_tree.stderr.strip()[:200], self.main_workspace, worktree.path
                    )
                    return {
                        "ok": False,
                        "error": f"工作树: 构建合回预览索引失败：{detail}",
                    }
                stage = TaskWorktree._safe_git(
                    worktree.path,
                    "add",
                    "-A",
                    env=env,
                    timeout=15.0,
                    extra_config_dirs=wt_extra_dirs,
                )
                if stage.returncode != 0:
                    detail = sanitize_worktree_error(
                        stage.stderr.strip()[:200], self.main_workspace, worktree.path
                    )
                    return {
                        "ok": False,
                        "error": f"工作树: 暂存合回预览树失败：{detail}",
                    }
                write_tree = TaskWorktree._safe_git(
                    worktree.path,
                    "write-tree",
                    env=env,
                    timeout=15.0,
                    extra_config_dirs=wt_extra_dirs,
                )
                if write_tree.returncode != 0:
                    detail = sanitize_worktree_error(
                        write_tree.stderr.strip()[:200], self.main_workspace, worktree.path
                    )
                    return {
                        "ok": False,
                        "error": f"工作树: 生成合回预览树失败：{detail}",
                    }
                source_tree = write_tree.stdout.strip()
            merge_args = [
                "merge-tree",
                "--write-tree",
                "--name-only",
                "--no-messages",
                "-z",
                f"--merge-base={safe_base}",
                target_commit,
                source_tree,
            ]
        else:
            merge_args = [
                "merge-tree",
                "--write-tree",
                "--name-only",
                "--no-messages",
                "-z",
                target_commit,
                isolated_head,
            ]

        proc = TaskWorktree._safe_git(
            self.main_workspace,
            *merge_args,
            text=True,
            timeout=15.0,
            extra_config_dirs=(worktree.path,),
        )
        if proc.returncode not in (0, 1):
            detail = sanitize_worktree_error(
                (proc.stderr or proc.stdout).strip()[:200], self.main_workspace, worktree.path
            )
            return {
                "ok": False,
                "error": f"工作树: merge-tree 合回预览失败：{detail}",
            }

        parts = [part for part in (proc.stdout or "").split("\x00") if part]
        merged_tree = parts[0] if parts else ""
        conflicts = sorted(dict.fromkeys(parts[1:])) if proc.returncode == 1 else []
        clean = proc.returncode == 0 and len(conflicts) == 0

        return {
            "ok": True,
            "readonly": True,
            "task_id": task_id,
            "branch": worktree.branch,
            "base_commit": worktree.base_commit,
            "isolated_head": isolated_head,
            "target_ref": target_label,
            "target_branch": target_label,
            "target_commit": target_commit,
            "dirty_included": dirty,
            "has_changes": has_changes,
            "clean": clean,
            "can_merge": clean,
            "has_conflicts": not clean,
            "merged_tree": merged_tree,
            "conflicts": conflicts,
            "conflict_count": len(conflicts),
            "changed_files": changed_files,
            "main_untouched": (
                self.main_head() == before_main_head
                and self.main_status() == before_main_status
            ),
        }

    def fork(self, task_id: str, *, message: str = "", files: Optional[list[str]] = None) -> dict[str, Any]:
        """把隔离区的成果**显式分叉**成一份可带走的产物（= 合回主分支的那一步）。

        **合回主分支永远是显式动作**：``fork`` 只把隔离区里的改动提交成隔离区分支上的一个
        提交并给出 ``diff --stat`` 与文件字节的 sha256；它**不碰主工作树**。谁把它并进主分支
        （或者谁决定不并）是人的决定，不在这个函数里。
        """

        worktree = self._worktrees.get(task_id)
        if worktree is None:
            return {"ok": False, "error": f"工作树: 任务 {task_id} 没有隔离区"}
        # 先记下"改了哪些文件"再提交：提交之后 `git status` 就是干净的，事后读它必然为空
        # （第一版就是这么错的——`files` 永远是空的，产物也就一个都落不下来）。
        changed = worktree.changed_paths()
        if not changed:
            return {"ok": False, "error": f"工作树: 隔离区没有改动，分叉无意义（任务 {task_id}）"}

        wt_extra_dirs = (self.main_workspace,)
        add = TaskWorktree._git(worktree.path, "add", "-A", timeout=30.0, extra_config_dirs=wt_extra_dirs)
        if add.returncode != 0:
            detail = sanitize_worktree_error(add.stderr.strip()[:200], self.main_workspace, worktree.path)
            return {"ok": False, "error": f"工作树: git add 失败：{detail}"}
        commit_env: dict[str, str] = {}
        if not TaskWorktree._safe_git(
            worktree.path, "config", "--get", "user.name", timeout=5.0, extra_config_dirs=wt_extra_dirs
        ).stdout.strip():
            commit_env["GIT_AUTHOR_NAME"] = "KDNA Work"
            commit_env["GIT_COMMITTER_NAME"] = "KDNA Work"
        if not TaskWorktree._safe_git(
            worktree.path, "config", "--get", "user.email", timeout=5.0, extra_config_dirs=wt_extra_dirs
        ).stdout.strip():
            commit_env["GIT_AUTHOR_EMAIL"] = "kdna-work@local.invalid"
            commit_env["GIT_COMMITTER_EMAIL"] = "kdna-work@local.invalid"
        commit = TaskWorktree._safe_git(
            worktree.path,
            "commit",
            "-m",
            message or f"task {task_id}: fork",
            env=commit_env or None,
            timeout=30.0,
            extra_config_dirs=wt_extra_dirs,
        )
        if commit.returncode != 0:
            detail = sanitize_worktree_error(commit.stderr.strip()[:200], self.main_workspace, worktree.path)
            return {"ok": False, "error": f"工作树: git commit 失败：{detail}"}
        forked = worktree.head()
        stat = TaskWorktree._git(
            worktree.path,
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--stat",
            f"{worktree.base_commit}..{forked}",
            timeout=15.0,
            extra_config_dirs=wt_extra_dirs,
        ).stdout
        wt_root = Path(worktree.path).resolve()
        digests: dict[str, str] = {}
        for rel in files or changed:
            clean_rel = str(rel or "").strip()
            if not clean_rel or "\x00" in clean_rel:
                continue
            rel_path_obj = Path(clean_rel)
            if rel_path_obj.is_absolute() or ".." in rel_path_obj.parts:
                continue
            target = wt_root / rel_path_obj
            if target.is_symlink() or has_symlink_component(wt_root, target, check_final=True):
                continue
            try:
                resolved_target = target.resolve(strict=False)
                resolved_target.relative_to(wt_root)
            except (OSError, ValueError):
                continue
            if target.is_file():
                digest = file_sha256(target, root=wt_root)
                if digest:
                    digests[clean_rel] = digest
            elif target.is_dir():
                for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
                    dir_obj = Path(dirpath)
                    dirnames[:] = sorted(
                        d
                        for d in dirnames
                        if d != ".git" and not (dir_obj / d).is_symlink()
                    )
                    for fname in sorted(filenames):
                        child = dir_obj / fname
                        if child.is_symlink() or has_symlink_component(wt_root, child, check_final=True):
                            continue
                        try:
                            child.resolve(strict=False).relative_to(wt_root)
                        except (OSError, ValueError):
                            continue
                        digest = file_sha256(child, root=wt_root)
                        if digest:
                            rel_child = child.relative_to(wt_root).as_posix()
                            digests[rel_child] = digest
        worktree.forked_at_commit = forked
        worktree.updated_at = time.time()
        return {
            "ok": True,
            "task_id": task_id,
            "branch": worktree.branch,
            "base_commit": worktree.base_commit,
            "forked_at_commit": forked,
            "diff_stat": stat,
            "files": digests,
            "main_untouched": self.main_status() == "",
            "main_head": self.main_head(),
        }

    def rollback(self, task_id: str) -> dict[str, Any]:
        """跑偏之后**回退到分叉点**：隔离区分支指回 ``base_commit``，工作树硬重置。

        回退只发生在隔离区里——主分支的提交与工作树状态**在前后两个读数上逐字相同**
        （施工单 B 第 3 条要的就是这条）。
        """

        worktree = self._worktrees.get(task_id)
        if worktree is None:
            return {"ok": False, "error": f"工作树: 任务 {task_id} 没有隔离区"}
        before_main_head = self.main_head()
        before_main_status = self.main_status()
        before_isolated_head = worktree.head()

        wt_extra_dirs = (self.main_workspace,)
        reset = TaskWorktree._git(
            worktree.path,
            "reset",
            "--hard",
            worktree.base_commit,
            timeout=30.0,
            extra_config_dirs=wt_extra_dirs,
        )
        if reset.returncode != 0:
            detail = sanitize_worktree_error(reset.stderr.strip()[:200], self.main_workspace, worktree.path)
            return {"ok": False, "error": f"工作树: 回退失败：{detail}"}
        clean = TaskWorktree._git(
            worktree.path, "clean", "-fd", timeout=30.0, extra_config_dirs=wt_extra_dirs
        )
        if clean.returncode != 0:
            detail = sanitize_worktree_error(clean.stderr.strip()[:200], self.main_workspace, worktree.path)
            return {"ok": False, "error": f"工作树: 清理未跟踪文件失败：{detail}"}
        worktree.state = STATE_ROLLED_BACK
        worktree.rolled_back_at = time.time()
        worktree.updated_at = worktree.rolled_back_at
        return {
            "ok": True,
            "task_id": task_id,
            "branch": worktree.branch,
            "base_commit": worktree.base_commit,
            "isolated_head_before": before_isolated_head,
            "isolated_head_after": worktree.head(),
            "main_head_before": before_main_head,
            "main_head_after": self.main_head(),
            "main_status_before": before_main_status,
            "main_status_after": self.main_status(),
            "main_untouched": self.main_status() == before_main_status
            and self.main_head() == before_main_head,
        }

    def remove(
        self, task_id: str, *, keep_branch: bool = True, force: bool = False
    ) -> dict[str, Any]:
        """失败时的**回收**：把隔离区拆掉。脏工作树默认**拒删**，须显式传 ``force=True``。"""

        worktree = self._worktrees.get(task_id)
        if worktree is None:
            return {"ok": False, "error": f"工作树: 任务 {task_id} 没有隔离区"}
        dirty = worktree.status().strip()
        if dirty and not force:
            return {
                "ok": False,
                "error": (
                    f"工作树: 隔离区还有未提交的改动，拒删（回收是数据决定，不是顺手清理）："
                    f"{[line for line in dirty.splitlines() if line.strip()][:5]}"
                ),
            }
        remove_args = ["worktree", "remove"]
        if force:
            remove_args.append("--force")
        remove_args.extend(["--", worktree.path])
        remove_extra_dirs = (worktree.path,) if Path(worktree.path).is_dir() else ()
        remove = TaskWorktree._git(
            self.main_workspace,
            *remove_args,
            timeout=30.0,
            extra_config_dirs=remove_extra_dirs,
        )
        if remove.returncode != 0:
            detail = sanitize_worktree_error(remove.stderr.strip()[:200], self.main_workspace, worktree.path)
            return {"ok": False, "error": f"工作树: 回收失败：{detail}"}
        if not keep_branch:
            branch_ok, _err = _validate_branch_name(worktree.branch, git_cwd=self.main_workspace)
            if branch_ok:
                TaskWorktree._git(self.main_workspace, "branch", "-D", "--", worktree.branch, timeout=15.0)
        worktree.state = STATE_REMOVED
        worktree.removed_at = time.time()
        worktree.updated_at = worktree.removed_at
        shutil.rmtree(worktree.path, ignore_errors=True)
        return {
            "ok": True,
            "task_id": task_id,
            "removed": worktree.path,
            "branch_kept": keep_branch,
            "branch": worktree.branch,
            "forced": bool(force),
            "dirty_at_remove": bool(dirty),
        }

    # -- 读数：一步到位的"隔离区报告" --------------------------------------
    def report(self, task_id: str) -> dict[str, Any]:
        worktree = self._worktrees.get(task_id)
        if worktree is None:
            return {"ok": False, "error": f"工作树: 任务 {task_id} 没有隔离区"}
        return {
            "ok": True,
            "task_id": task_id,
            "worktree": worktree.to_dict(),
            "isolated_head": worktree.head(),
            "isolated_status": worktree.status(),
            "main_branch": self.main_branch(),
            "main_head": self.main_head(),
            "main_status": self.main_status(),
            "main_untouched": self.main_status() == "",
            "worktree_list": self.list_worktrees(),
        }


def isolation_view(records: list[dict[str, Any]]) -> dict[str, Any]:
    """任务的隔离区一次性读取（作战图读它，不另算一份）。"""

    active = [r for r in records if str(r.get("state")) == STATE_READY]
    return {
        "ok": True,
        "readonly": True,
        "counts": {
            "isolated": len(records),
            "active": len(active),
            "rolled_back": sum(1 for r in records if r.get("state") == STATE_ROLLED_BACK),
            "failed": sum(1 for r in records if r.get("state") == STATE_FAILED),
            "removed": sum(1 for r in records if r.get("state") == STATE_REMOVED),
        },
        "tasks": [dict(r) for r in records],
        "states": list(WORKTREE_STATES),
    }


def isolation_json(record: dict[str, Any]) -> str:
    """落进 ``TaskRecord.isolation`` 的那份 dict 的稳定序列化（契约门按它核）。"""

    return json.dumps(record, ensure_ascii=False, sort_keys=True)

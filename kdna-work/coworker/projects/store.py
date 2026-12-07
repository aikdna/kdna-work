"""项目存储 —— 一个项目一个文件，可检视、可同步、归档不删。

**路径/格式**（沿用 ``coworker.employees.store`` 的先例，理由也一样：状态是**可检视的**，
不是黑盒）::

    <state-dir>/projects/index.json          索引：{id, title, status, updated_at}
    <state-dir>/projects/<project_id>.json   一个项目一份，含成员/任职/任务/消息/产物

原子写（tmp + ``os.replace``）+ 0600 + 上一代留成 ``.bak``。**归档只改状态，从不删文件**——
§9.6 硬规则 1：换项目、退出项目、项目结束都**不删身份、不抹掉记录**，审计要留。

这个模块**不开 socket、不读凭据、不动会话存储**：它只拥有 ``projects/`` 这一个目录。
"""

from __future__ import annotations

import json
import hashlib
import os
import re
import shutil
import threading
import time
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from .models import PROJECT_ID_RE, Project, ProjectError, ProjectStatus, SCHEMA_VERSION

PROJECTS_DIRNAME = "projects"
INDEX_NAME = "index.json"


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:  # pragma: no cover - 平台差异
        return
    try:
        os.fsync(fd)
    except OSError:  # pragma: no cover
        pass
    finally:
        os.close(fd)


def _atomic_write(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        if path.exists():
            backup = path.with_name(f"{path.name}.bak")
            shutil.copy2(path, backup)
            os.chmod(backup, 0o600)
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class ProjectStore:
    """项目所在之处。线程安全的理由与其余状态一致：一个进程拥有 state 目录。"""

    def __init__(self, root: Optional[str | Path] = None, *, assistant_authorize=None) -> None:
        if root is None:
            from ..secrets import state_dir

            root = state_dir() / PROJECTS_DIRNAME
        self.root = Path(root)
        self._lock = threading.RLock()
        self._assistant_authorize = assistant_authorize
        self._admission = ContextVar(f"project_admission_{id(self)}", default=None)
        self._execution = ContextVar(f"project_execution_{id(self)}", default=None)

    def _origin_path(self, project_id: str) -> Path:
        return self.root / f".{project_id}.assistant-origin"

    @staticmethod
    def _origin_digest(origin) -> str:
        return hashlib.sha256(json.dumps(asdict(origin), sort_keys=True).encode()).hexdigest()

    def _check_origin(self, project: Project) -> None:
        marker = self._origin_path(project.id)
        origin = project.assistant_origin
        if origin is None and not marker.exists():
            return
        try:
            if origin is None or marker.read_text() != self._origin_digest(origin):
                raise ValueError("mismatched origin")
        except (OSError, ValueError) as exc:
            raise ProjectError("assistant_project_origin_unavailable") from exc
        execution = self._execution.get()
        if execution is not None and execution[0] == origin:
            execution[1]()
            return
        if self._assistant_authorize is None:
            raise ProjectError("assistant_project_unavailable")
        self._assistant_authorize(origin)

    def protected(self, project_id: str) -> bool:
        """Fail closed for execution even when the protected record is damaged."""
        if self._origin_path(project_id).exists():
            return True
        try:
            raw = json.loads(self.path_for(project_id).read_text())
        except FileNotFoundError:
            return False
        except (OSError, ValueError):
            return True
        return not isinstance(raw, dict) or "assistant_origin" in raw or "assistant_admission" in raw

    @contextmanager
    def _admit(self, origin, preflight, account_lock=None):
        """Private same-process write scope, never a background execution permit."""
        with self._lock, (account_lock or nullcontext()):
            preflight()
            token = self._admission.set((origin, preflight))
            try:
                yield
            finally:
                self._admission.reset(token)

    @contextmanager
    def _execute(self, origin, check, validate):
        """Internal run-owned scope. No lock is held across provider/approval waits."""
        check()
        token = self._execution.set((origin, check, validate))
        try:
            yield
        finally:
            self._execution.reset(token)

    # -- 路径 --------------------------------------------------------------
    def path_for(self, project_id: str) -> Path:
        # project_id 由模型保证是 `p<12 hex>`，所以拼接不会越出 root（不存在路径穿越）。
        if not isinstance(project_id, str) or not PROJECT_ID_RE.fullmatch(project_id):
            raise ProjectError("项目 id 不合法")
        return self.root / f"{project_id}.json"

    @property
    def index_path(self) -> Path:
        return self.root / INDEX_NAME

    # -- 读 ----------------------------------------------------------------
    def get(self, project_id: str) -> Project:
        path = self.path_for(project_id)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            if self._origin_path(project_id).exists():
                raise ProjectError("assistant_project_origin_unavailable") from exc
            raise ProjectError(f"项目不存在: {project_id}") from exc
        except (OSError, json.JSONDecodeError) as exc:
            if self._origin_path(project_id).exists():
                raise ProjectError("assistant_project_origin_unavailable") from exc
            raise ProjectError(
                f"项目文件不可读 {path}（{exc.__class__.__name__}）；"
                f"修好或删除它（上一代留在 {path.name}.bak）"
            ) from exc
        if not isinstance(raw, dict):
            raise ProjectError(f"项目文件结构不对 {path}：期望一个 JSON 对象")
        project = self._decode(raw)
        if project.id != project_id:
            raise ProjectError("project_id_mismatch")
        self._check_origin(project)
        return project

    def exists(self, project_id: str) -> bool:
        return self.path_for(project_id).exists()

    @staticmethod
    def _decode(raw: dict[str, Any]) -> Project:
        version = raw.get("schema_version", raw.get("version", SCHEMA_VERSION))
        # v8 也在可读集合里：schema 9 加的都是**带默认值的新字段**（修订号／暂停三件／可并行组）
        # ⇒ 老项目文件逐字读得回来（缺的字段走 dataclass 默认值），不触发迁移。
        if version not in {2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, SCHEMA_VERSION}:
            raise ProjectError(
                f"项目文件是 schema_version={version}，本代码只认 {SCHEMA_VERSION}；"
                "升级前先跑 scripts/check_project_contract.py"
            )
        payload = dict(raw)
        if "assistant_origin" in raw and not raw["assistant_origin"]:
            raise ProjectError("assistant_project_origin_invalid")
        payload.pop("version", None)
        payload["schema_version"] = SCHEMA_VERSION
        return Project.from_dict(payload)

    @contextmanager
    def execution_lock(self, project_id: str):
        """One executing task per project; OS lock survives no process death.

        Project JSON is one record, so task-level locks alone would allow two
        executors to overwrite each other's state. Never unlink this lock file.
        macOS/Linux use flock; Windows refuses rather than claiming a PID lock
        provides equivalent crash/reuse semantics (Windows execution unverified).
        """
        if not PROJECT_ID_RE.fullmatch(project_id or ""):
            raise ProjectError("项目 id 不合法")
        try:
            import fcntl
        except ImportError as exc:
            raise ProjectError("此平台尚无已验证的项目执行锁，拒绝启动任务") from exc
        self.root.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.root / f".{project_id}.run.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ProjectError("项目已有执行者；不并行改写同一项目任务状态") from exc
            yield
        finally:
            os.close(fd)

    @contextmanager
    def task_run_lock(self, project_id: str, task_id: str):
        """**同一件活只许一个执行者，跨进程**（W24 第 1 步 · 2026-09-27 第 45 回合）。

        为什么需要它（而不是继续用项目级长锁）：Owner 裁定"完全并行"之后，**同一项目的不同任务**
        必须能同时跑——但**同一件任务**仍然不许被两个进程各跑一遍（两个执行者会给同一件活写两次产物、
        互相覆盖 `runs`）。所以：**整轮**（模型回合期间）持的是**任务级** flock，
        而**项目那份 JSON** 的写由"短临界区 ＋ 修订号读校验 ＋ 重试"护（`execution_lock` 只护那一下）。

        锁文件按 (项目, 任务) 命名（另一个文件），**语义与 `execution_lock` 相同**：
        拿到不 ⇒ 拒（错误逐字「项目已有执行者；不并行改写同一项目任务状态」——调用方与用户看到的那句话不变），
        进程死掉内核自动放锁。
        """
        if not PROJECT_ID_RE.fullmatch(project_id or "") or not str(task_id or "").strip():
            raise ProjectError("项目 id 或任务 id 不合法")
        try:
            import fcntl
        except ImportError as exc:
            raise ProjectError("此平台尚无已验证的项目执行锁，拒绝启动任务") from exc
        self.root.mkdir(parents=True, exist_ok=True)
        safe_task = re.sub(r"[^A-Za-z0-9._-]", ".", str(task_id))[:80]
        fd = os.open(self.root / f".{project_id}.{safe_task}.run.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ProjectError("项目已有执行者；不并行改写同一项目任务状态") from exc
            yield
        finally:
            os.close(fd)

    def list(self, *, include_archived: bool = False) -> list[Project]:
        """按索引列项目。索引缺失/损坏时**回退到扫目录**，绝不因为索引坏了就说"没有项目"。"""
        with self._lock:
            ids = self._index_ids()
            if ids is None:
                ids = sorted(p.stem for p in self.root.glob("p*.json"))
            projects: list[Project] = []
            for project_id in ids:
                try:
                    project = self.get(project_id)
                except ProjectError:
                    continue
                # **W25（2026-09-27 第 68 回合）· 暂停 ≠ 归档**：`include_archived=False` 的意思是
                # "不要归档的"，**暂停的项目仍在**——否则按下暂停的那一刻，它就从面板上消失了，
                # 徽标也就没有对象可挂（而那正是 Owner 要看的形状）。
                if include_archived or project.status in (
                    ProjectStatus.ACTIVE.value, ProjectStatus.PAUSED.value,
                ):
                    projects.append(project)
            return sorted(
                projects,
                key=lambda p: (
                    0 if bool(getattr(p, "pinned", False)) else 1,
                    -(float(getattr(p, "pinned_at", 0.0) or 0.0)) if bool(getattr(p, "pinned", False)) else 0.0,
                    -(float(getattr(p, "updated_at", 0.0) or 0.0)),
                ),
            )

    def _index_ids(self) -> Optional[list[str]]:
        try:
            raw = json.loads(self.index_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return None
        items = raw.get("projects") if isinstance(raw, dict) else None
        if not isinstance(items, list):
            return None
        return [str(item.get("id")) for item in items if isinstance(item, dict) and item.get("id")]

    # -- 写 ----------------------------------------------------------------
    def save(self, project: Project, *, expect_revision: Optional[int] = None) -> Project:
        """落盘一份项目。**每次落盘把 `revision` +1**（由这里统一维护，调用方不自己加）。

        ``expect_revision``（W24 第 1 步 · 乐观并发）：调用方交上"我读到的那一版"；
        与盘上不一致 ⇒ **拒写**（`ProjectError("project_revision_conflict：…")`），
        **绝不静默覆盖别人的写**。传 ``None`` ＝ 既有行为（不校验）。
        """
        with self._lock:
            # Rehydrate before writing: mutated dataclasses do not rerun __post_init__.
            Project.from_dict(project.storage_dict())
            before = self.get(project.id) if self.exists(project.id) else None
            if expect_revision is not None and before is not None \
                    and int(getattr(before, "revision", 0) or 0) != int(expect_revision):
                raise ProjectError(
                    "project_revision_conflict：这份项目在别处被改过"
                    f"（盘上 r{int(getattr(before, 'revision', 0) or 0)}，你读到的是 r{int(expect_revision)}）"
                    "——不覆盖别人的写，请重读后再写"
                )
            if before and before.assistant_origin != project.assistant_origin:
                raise ProjectError("assistant_project_origin_immutable")
            protected = project.assistant_origin is not None or self._origin_path(project.id).exists()
            if protected:
                admission = self._admission.get()
                execution = self._execution.get()
                if execution is not None and execution[0] == project.assistant_origin:
                    execution[1]()
                    execution[2](before, project)
                elif admission is not None and admission[0] == project.assistant_origin:
                    admission[1]()
                    if any(t.status != "queued" or t.runs or t.report for t in project.tasks):
                        raise ProjectError("assistant_project_admission_not_execution")
                else:
                    raise ProjectError("assistant_project_read_only")
                self._check_origin(project)
            # **修订号只由 store 推进**（调用方给自己设的 revision 会被覆盖掉）。
            project.revision = int(getattr(before, "revision", 0) or 0) + 1
            project.updated_at = time.time()
            payload = project.storage_dict()
            payload["schema_version"] = SCHEMA_VERSION
            data = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False)
            _atomic_write(self.path_for(project.id), data)
            self._rewrite_index()
            return project

    def save_with_retry(
        self,
        project_id: str,
        mutate: "Callable[[Project], Any]",
        *,
        attempts: int = 8,
        base_delay: float = 0.02,
    ) -> Project:
        """**读—改—写 ＋ 冲突重试**（W24 第 1 步）。

        每次尝试都**重新读盘**（拿到最新 revision）→ 把项目交给 `mutate(project)` 就地改 → 带
        `expect_revision` 落盘。撞上 `project_revision_conflict` ⇒ 退避 `base_delay * 2^n` 秒后重试
        （默认 8 次；最坏 ~2.5s，实测 6 个写者并发也不丢写——见 `test_project_task_execution.py` 的 W24 用例）；
        `attempts` 次仍冲突 ⇒ **把冲突抛出去**（由调用方按既有约定转成稳定错误，**不静默丢写**）。

        ⚠️ 这把"读—改—写"压到了**一次调用**里，所以**临界区不再需要罩住整个模型回合**；
        但**它不能替代 `execution_lock`**：跨进程的写入者仍然靠那把 flock 互斥（见 `execution_lock`
        的 docstring），这里只是让"同一份 JSON 的两次写"不必再靠**长**持锁来避免互相覆盖。
        """
        import time as _time

        last: Optional[Exception] = None
        for attempt in range(max(1, int(attempts))):
            project = self.get(project_id)
            expect = int(getattr(project, "revision", 0) or 0)
            mutate(project)
            try:
                return self.save(project, expect_revision=expect)
            except ProjectError as exc:
                if "project_revision_conflict" not in str(exc):
                    raise
                last = exc
                if attempt + 1 < max(1, int(attempts)):
                    _time.sleep(base_delay * (2 ** attempt))
        raise last if last is not None else ProjectError("project_revision_conflict：写入未能完成")

    def create(self, project: Project) -> Project:
        with self._lock:
            if self.exists(project.id) or self._origin_path(project.id).exists():
                raise ProjectError(f"项目已存在: {project.id}")
            if project.assistant_origin is not None:
                admission = self._admission.get()
                if admission is None or admission[0] != project.assistant_origin:
                    raise ProjectError("assistant_project_admission_required")
                admission[1]()
                # Marker first: a partial write leaves a reserved, non-executable
                # ID. No automatic repair/adoption or replay of that request.
                _atomic_write(self._origin_path(project.id), self._origin_digest(project.assistant_origin))
            return self.save(project)

    def archive(self, project_id: str) -> Project:
        """归档**不删**：状态置 archived + 记时间，文件仍在原地可查。"""
        with self._lock:
            project = self.get(project_id)
            if project.status != ProjectStatus.ARCHIVED.value:
                project.status = ProjectStatus.ARCHIVED.value
                project.archived_at = time.time()
            return self.save(project)

    def delete(self, project_id: str) -> Project:
        """移除项目控制面记录（<state>/projects/<id>.json 与索引）；绝不触碰 project.workspace 文件。"""
        with self._lock:
            project = self.get(project_id)
            path = self.path_for(project_id)
            backup = path.with_name(f"{path.name}.bak")
            origin_marker = self._origin_path(project_id)
            path.unlink(missing_ok=True)
            backup.unlink(missing_ok=True)
            origin_marker.unlink(missing_ok=True)
            _fsync_dir(self.root)
            self._rewrite_index()
            return project

    def _rewrite_index(self) -> None:
        entries: list[dict[str, Any]] = []
        for path in sorted(self.root.glob("p*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(raw, dict):
                continue
            entries.append(
                {
                    "id": raw.get("id", path.stem),
                    "title": raw.get("title", ""),
                    "status": raw.get("status", ProjectStatus.ACTIVE.value),
                    "pinned": bool(raw.get("pinned", False)),
                    "pinned_at": float(raw.get("pinned_at", 0.0) or 0.0),
                    "updated_at": raw.get("updated_at", 0),
                }
            )
        entries.sort(
            key=lambda e: (
                0 if e.get("pinned") else 1,
                -(float(e.get("pinned_at") or 0.0)) if e.get("pinned") else 0.0,
                -(float(e.get("updated_at") or 0.0)),
            )
        )
        payload = {"version": SCHEMA_VERSION, "projects": entries}
        _atomic_write(self.index_path, json.dumps(payload, indent=2, ensure_ascii=False))

    # -- 花名册（"我的团队"次级视图） ---------------------------------------
    @staticmethod
    def roster(
        projects: Sequence[Project],
        *,
        key: str = "domain",
        exclude_resident_instances: bool = False,
    ) -> list[dict[str, Any]]:
        """把项目里的成员聚合成"我的团队"的行。

        **同类项目员工聚合成一行**（R23）：自动创建一旦开起来，逐条列会把界面淹掉。
        ``key="domain"`` 按领域聚合，``key="role"`` 按岗位聚合。

        ``exclude_resident_instances``（B3 新增，**默认 False = B1 的行为逐字不变**）：
        常驻员工在项目里干活走的是**分身**（``agent.resident_ref`` 非空）。分身归它指向的
        那个常驻员工（那个人本来就会出现在"我的团队"的常驻行里），不算"项目员工"，
        所以"我的团队"视图把它排除，避免同一个人在界面上出现两遍。
        """
        buckets: dict[tuple[str, str], dict[str, Any]] = {}
        for project in projects:
            for agent in project.agents:
                if exclude_resident_instances and (agent.resident_ref or ""):
                    continue
                # **F-14 收尾（第 34 回合）**：聚合行的**标签也是给眼睛看的角色词**——
                # 与 `/v1/projects/{id}` 的 `roles[].title`／名册的 `role_title` **同一处来源**（本项目岗位表）。
                # **绝不回落 `agent.role`（slug）**：`course-designer` 这类机器词不许出现在左栏「员工」区
                # （run96 实测 `team-row` 逐字 `course-designer ×1 1 个项目`）。取不到岗位词 ⇒ 退回名字。
                role_title = next((str(role.title or "") for role in project.roles if role.id == agent.role), "")
                if key == "domain":
                    label = agent.charter.domain or role_title or agent.name
                else:
                    label = role_title or agent.name
                bucket_key = (agent.tenure, label)
                row = buckets.setdefault(
                    bucket_key,
                    {
                        "key": f"{agent.tenure}:{label}",
                        "tenure": agent.tenure,
                        "label": label,
                        "count": 0,
                        "archived": 0,
                        "domains": [],
                        "projects": [],
                    },
                )
                row["count"] += 1
                row["archived"] += 1 if agent.archived else 0
                if agent.charter.domain and agent.charter.domain not in row["domains"]:
                    row["domains"].append(agent.charter.domain)
                if project.id not in row["projects"]:
                    row["projects"].append(project.id)
        return sorted(
            buckets.values(),
            key=lambda r: (r["tenure"] != "resident", -r["count"], r["label"]),
        )

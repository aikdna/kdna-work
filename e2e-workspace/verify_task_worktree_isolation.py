#!/usr/bin/env python3
"""B8-B(17p) 端到端证据 —— **任务级 worktree 隔离**。

判据（施工单原文）逐条落成**原始读数**：

1. **边界写死**：文档 ``docs/task-worktree-isolation-1.md`` 里那张表写清"事后快照管的"与
   "任务级 worktree 管的"各自是什么、谁负责合回、失败时谁回收。这份读数只核**可机核**的
   那几条：两条路的存储位置不同（快照在 ``<state>/recovery``，隔离区在主工作树**之外**的
   git 工作树），且隔离区的坐标能落进对象模型（``TaskRecord.isolation``）。
2. **不污染主分支要可证**：``git status`` / 当前分支 / ``git worktree list`` / ``HEAD``
   的**前后对照**——隔离区里写了文件、提交了，主工作树这四个读数逐字不变。
3. **分叉回退要可证**：跑偏（隔离区里提交一个坏提交）→ 回退到分叉点（隔离区 ``HEAD``
   回到 ``base_commit``）→ **主分支仍无损**（前后四个读数逐字相同）。
4. **与 B1 对象模型对齐**：隔离区是任务的属性（``TaskRecord.isolation``），事件仍走 B4 的
   五种一等事件（``refs.task_id``），分叉出来的文件进 ``Project.artifacts``（``task_id``
   指向同一件任务）——**不另造一套任务概念**。

**负向对照（施工单指定的 3 条）**：① 任务直接写主分支工作树 → 必红；② 回退后主分支有
改动 → 必红；③ 两个任务共用一个隔离区 → 必红。另有**真文件注入**：把 ``projects/worktree.py``
的对应判据逐个打坏 → 对应读数必须变红 → **按字节还原** + sha256 前后值。

跑：``python e2e-workspace/verify_task_worktree_isolation.py``；退出码 0 = 每一行 PASS。
它**不开端口、不读凭据、不碰 ``~/.kdnawork``**（所有 git 与状态都在临时目录里）。
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO / "kdna-work"))

_WORKTREE_PATH = _REPO / "kdna-work" / "coworker" / "projects" / "worktree.py"
_REPORT: list[dict[str, Any]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _REPORT.append({"ok": bool(ok), "name": name, "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  · {detail}" if detail else ""))


def _banner(text: str) -> None:
    print(f"\n{'─' * 72}\n{text}\n{'─' * 72}")


def _dump(label: str, payload: Any) -> None:
    text = json.dumps(payload, ensure_ascii=False, default=str)
    print(f"· {label}: {text if len(text) < 1400 else text[:1400] + '…'}")


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)


def _main_entry(listing: str) -> list[str]:
    """``git worktree list`` 里**主工作树**那一条记录（路径 / 提交 / 分支），去掉对齐空格。

    `git worktree list` 的输出会按最长路径对齐，所以多一个隔离区就会重排空格——比整行文本
    是在比对齐，不是在比"主工作树有没有被动过"。比字段才是那条判据。
    """

    lines = [line for line in listing.splitlines() if line.strip()]
    if not lines:
        return []
    return lines[0].split()


def _make_repo(root: Path) -> dict[str, str]:
    """一个有真实提交的 git 工作树（= "主分支"）。"""

    root.mkdir(parents=True, exist_ok=True)
    for args in (
        ("init", "-q", "-b", "main"),
        ("config", "user.email", "e2e@example.invalid"),
        ("config", "user.name", "e2e"),
    ):
        _git(root, *args)
    (root / "README.md").write_text("主分支：这一行必须一直在，且不被动过\n", encoding="utf-8")
    (root / "deck").mkdir(exist_ok=True)
    (root / "deck" / "outline.md").write_text("第 1 讲\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "initial")
    return {
        "branch": _git(root, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(),
        "head": _git(root, "rev-parse", "HEAD").stdout.strip(),
        "status": _git(root, "status", "--porcelain").stdout,
        "worktrees": _git(root, "worktree", "list").stdout,
    }


def run_probe() -> dict[str, Any]:
    """确定性读数：真 git 工作树 + 真对象模型。**不打桩**。"""

    from coworker.projects import (
        CreatedBy,
        InMemoryResidentRoster,
        ProjectService,
        ProjectStore,
        WorktreeManager,
        WorktreeError,
    )
    from coworker.projects.worktree import STATE_READY

    state = Path(tempfile.mkdtemp(prefix="kdna-b8b-state-"))
    sandbox = Path(tempfile.mkdtemp(prefix="kdna-b8b-sandbox-"))
    workspace = sandbox / "deck-workspace"
    baseline = _make_repo(workspace)

    out: dict[str, Any] = {"baseline": baseline, "workspace": str(workspace)}
    service = ProjectService(ProjectStore(state / "projects"), InMemoryResidentRoster(), owner="owner")
    project = service.start_project("课件项目", goal="写 6 讲课件", workspace=str(workspace))
    service.plan_roles(project.id, [{"id": "ppt", "title": "课件"}, {"id": "script", "title": "讲稿"}])
    worker = service.add_member(
        project.id, name="课件员", role_id="ppt", domain="课件",
        by=CreatedBy.AGENT.value, actor=project.coordinator_agent_id,
    )["agent"]
    other = service.add_member(
        project.id, name="讲稿员", role_id="script", domain="讲稿",
        by=CreatedBy.AGENT.value, actor=project.coordinator_agent_id,
    )["agent"]
    task = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=worker.id,
        title="写第 1 讲的课件页", criteria=["一页只讲一个点"],
    )["task"]
    second = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=other.id,
        title="写第 1 讲的讲稿", criteria=["每段不超过 3 句"],
    )["task"]

    # ── 正向：开隔离区 ──
    isolated = service.isolate_task(project.id, task_id=task.id)
    out["isolate"] = {"ok": isolated["ok"], "isolation": isolated["isolation"]}
    record = isolated["isolation"]
    worktree_path = Path(record["path"])
    out["isolation_outside_main"] = (
        not str(worktree_path.resolve()).startswith(str(workspace.resolve()) + os.sep)
    )

    # 任务在**隔离区里**干活：写一页课件 + 一个中途稿。
    (worktree_path / "deck" / "lesson-01.md").write_text(
        "第 1 讲：为什么先讲判据\n", encoding="utf-8"
    )
    (worktree_path / "deck" / "scratch.md").write_text("中途稿：待删\n", encoding="utf-8")

    # ── 读数 A：隔离区里改了字节，主工作树四个读数逐字不变 ──
    after_write = {
        "branch": _git(workspace, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(),
        "head": _git(workspace, "rev-parse", "HEAD").stdout.strip(),
        "status": _git(workspace, "status", "--porcelain").stdout,
        "worktrees": _git(workspace, "worktree", "list").stdout,
    }
    out["after_isolated_write"] = {
        "isolated_status": _git(worktree_path, "status", "--porcelain").stdout,
        "isolated_branch": _git(worktree_path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(),
        "main": after_write,
        "main_untouched": (
            after_write["branch"] == baseline["branch"]
            and after_write["head"] == baseline["head"]
            and after_write["status"] == baseline["status"]
        ),
        # `worktree list` 会多出一行**隔离区自己**——这正是"隔离区是一棵独立工作树"的证据。
        # 比的不是整行文本（`git worktree list` 会按最长路径对齐，加一行就会重排空格），
        # 而是**主工作树那一条记录本身**（路径 + 提交 + 它挂的分支）。
        "main_worktree_entry_unchanged": _main_entry(after_write["worktrees"])
        == _main_entry(baseline["worktrees"]),
        "worktree_entries": len(after_write["worktrees"].splitlines()),
    }
    out["other_methods_clean"] = not (workspace / "deck" / "lesson-01.md").exists()

    # ── 读数 B：分叉（把成果提交成隔离区分支上的一个提交） ──
    forked = service.fork_task_worktree(project.id, task.id, message="第 1 讲课件页")
    out["fork"] = {
        k: forked[k] for k in ("ok", "branch", "base_commit", "forked_at_commit",
                               "diff_stat", "files", "main_untouched", "main_head")
    }
    out["main_after_fork"] = {
        "branch": _git(workspace, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(),
        "head": _git(workspace, "rev-parse", "HEAD").stdout.strip(),
        "status": _git(workspace, "status", "--porcelain").stdout,
    }

    # ── 读数 C：跑偏 → 回退到分叉点 ──
    (worktree_path / "deck" / "lesson-01.md").unlink()
    (worktree_path / "deck" / "wrong.md").write_text("跑偏了：这一页不该删\n", encoding="utf-8")
    _git(worktree_path, "add", "-A")
    _git(worktree_path, "commit", "-q", "-m", "跑偏的提交")
    drifted = _git(worktree_path, "rev-parse", "HEAD").stdout.strip()
    rollback = service.rollback_task_worktree(project.id, task.id)
    out["rollback"] = {
        k: rollback[k] for k in (
            "ok", "base_commit", "isolated_head_before", "isolated_head_after",
            "main_head_before", "main_head_after", "main_status_before",
            "main_status_after", "main_untouched",
        )
    }
    out["rollback"]["drifted_commit"] = drifted
    out["rollback"]["isolated_status_after"] = _git(worktree_path, "status", "--porcelain").stdout
    # 回退到分叉点的**确切语义**：隔离区里只剩 base_commit 那份字节。
    # 分叉提交带进来的新页（lesson-01）与跑偏那一页（wrong）**都不该在**，而 base 里的
    # 那些文件必须逐字回来——这正是"回到分叉点"，不是"回到我上一个满意的提交"。
    out["rollback"]["isolated_extra_pages_gone"] = not any(
        (worktree_path / "deck" / name).exists()
        for name in ("lesson-01.md", "scratch.md", "wrong.md")
    )
    out["rollback"]["isolated_base_bytes_back"] = (
        (worktree_path / "deck" / "outline.md").read_text(encoding="utf-8") == "第 1 讲\n"
        and (worktree_path / "README.md").read_text(encoding="utf-8")
        == "主分支：这一行必须一直在，且不被动过\n"
    )
    out["rollback"]["isolated_clean"] = _git(worktree_path, "status", "--porcelain").stdout == ""
    out["main_after_rollback"] = {
        "branch": _git(workspace, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(),
        "head": _git(workspace, "rev-parse", "HEAD").stdout.strip(),
        "status": _git(workspace, "status", "--porcelain").stdout,
    }

    # ── 读数 D：对象模型对齐（任务属性 + 一等事件 + 产物） ──
    project_now = service.store.get(project.id)
    task_now = next(t for t in project_now.tasks if t.id == task.id)
    out["model"] = {
        "task_isolation_state": task_now.isolation.get("state"),
        "task_isolation_keys": sorted(task_now.isolation),
        "events_with_isolation": [
            {"seq": m.seq, "kind": m.kind, "task_id": (m.refs or {}).get("task_id", "")}
            for m in project_now.messages
            if "isolation" in (m.refs or {})
        ],
        "artifacts": [
            {"kind": a.kind, "task_id": a.task_id, "sha256": a.sha256[:12],
             "inside_isolation": str(a.path).startswith(str(worktree_path))}
            for a in project_now.artifacts
        ],
        "kinds": sorted({m.kind for m in project_now.messages}),
    }
    out["second_task_has_no_isolation"] = not next(
        t for t in project_now.tasks if t.id == second.id
    ).isolation
    out["view"] = service.isolation_state(project.id)

    # ── 负向③：两个任务共用一个隔离区 → 必红 ──
    # 两次都叫 `create(同一个 task_id)`——第一次已经注册过，第二次必须被**注册这一步**拒。
    # （上一版拿"新任务 + 复用一个已存在的分支名"当日志读数，那不是这条判据：那种情况是
    # git 拒的，不是注册表拒的——测试打错靶子也是缺陷。）
    # 第二次**必须换一条分支名**才会走到 git——否则它撞的是"分支名已存在"（git 拒的），
    # 而不是"注册表拒的"。靶子要打在那条判据上：同一个 task_id 的第二次注册。
    manager_same = service.worktree_manager(str(workspace))
    shared_second = manager_same.create(task.id, branch="task/shared-second")
    out["shared_isolation_attempt"] = {
        "ok": shared_second["ok"],
        "error": str(shared_second.get("error", ""))[:200],
    }
    out["shared_isolation_would_be_second_branch"] = "task/shared-second" in _git(
        workspace, "branch", "--list", "task/shared-second"
    ).stdout
    third = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=other.id,
        title="第三件活", criteria=["x"],
    )["task"]
    try:
        service.isolate_task(project.id, task_id=third.id, branch=record["branch"])
        out["same_branch_attempt"] = "allowed"
    except Exception as exc:  # noqa: BLE001 - 读数要的是"拒没拒"
        out["same_branch_attempt"] = str(exc)[:160]

    # ── fail-closed：不是 git 仓就必须拒（绝不悄悄退回共享工作树） ──
    plain = Path(tempfile.mkdtemp(prefix="kdna-b8b-plain-"))
    manager = WorktreeManager(plain)
    refused = manager.create("t-plain")
    out["not_a_repo"] = {
        "ok": refused["ok"],
        "error": str(refused.get("error", ""))[:160],
        # 这一格才是"fail-closed 那条判据"本身：拒绝的理由**必须是"不是 git 仓"**。
        # 把守卫摘掉之后也会"失败"，但那已经不是它了——所以负向对照要认这一格。
        "reason_is_its_own": "不是 git 仓" in str(refused.get("error", "")),
    }

    # ── 负向②的夹具：主分支被人动过之后，判据必须红 ──
    (workspace / "deck" / "main-dirty.md").write_text("主分支被直接改了\n", encoding="utf-8")
    out["main_dirty_probe"] = {
        "main_status": _git(workspace, "status", "--porcelain").stdout,
        "main_untouched_flag": service.worktree_manager(str(workspace)).report(task.id)[
            "main_untouched"
        ],
    }
    (workspace / "deck" / "main-dirty.md").unlink()
    out["main_clean_again"] = _git(workspace, "status", "--porcelain").stdout == ""
    return out


def _probe_subprocess() -> dict[str, Any]:
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--probe-json"],
        capture_output=True,
        text=True,
        env={**os.environ, "COWORKER_STATE_DIR": tempfile.mkdtemp(prefix="kdna-b8b-probe-")},
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"probe 子进程失败：{proc.stderr[-2000:]}")
    return json.loads(proc.stdout)


# ── 真文件注入：把 worktree.py 的三条判据逐个打坏 → 读数必红 → 按字节还原 ─────

_INJECTIONS: tuple[tuple[str, str, str], ...] = (
    (
        "① 不是 git 仓也放行（fail-closed 被摘掉）",
        "        if probe.returncode != 0:",
        "        if probe.returncode == 999:",
    ),
    (
        "② 主分支的改动不再算数（report 的 main_untouched 恒为真）",
        '            "main_status": self.main_status(),\n'
        '            "main_untouched": self.main_status() == "",\n',
        '            "main_status": self.main_status(),\n            "main_untouched": True,\n',
    ),
    (
        "③ 一个任务可以开两个隔离区（重复注册被放行）",
        "        if task_id in self._worktrees:",
        "        if False and task_id in self._worktrees:",
    ),
)


def _red_for(probe: dict[str, Any], key: str) -> bool:
    if key == "not_a_repo":
        return probe["not_a_repo"]["reason_is_its_own"] is False
    if key == "main_untouched":
        # 打坏之后，主分支脏着也照样报"没被动过"——判据失效。
        return probe["main_dirty_probe"]["main_untouched_flag"] is True and (
            probe["main_dirty_probe"]["main_status"].strip() != ""
        )
    if key == "duplicate":
        # 判据不是"第二次 create 有没有报错"（路径已存在时 git 自己也会报错），而是**注册表
        # 有没有拦住它**：注册表拦住了 → 一条多余的分支都不会出现。所以看的是那条分支。
        return probe["shared_isolation_would_be_second_branch"] is True
    raise KeyError(key)


def _projection(probe: dict[str, Any], what: str) -> Any:
    if what == "not_a_repo":
        return [probe["not_a_repo"]["reason_is_its_own"]]
    if what == "main_untouched":
        return [
            probe["main_dirty_probe"]["main_untouched_flag"],
            probe["main_clean_again"],
        ]
    if what == "duplicate":
        return [
            probe["shared_isolation_attempt"]["ok"],
            probe["shared_isolation_would_be_second_branch"],
        ]
    raise KeyError(what)


def run_injections(base: dict[str, Any]) -> None:
    original = _WORKTREE_PATH.read_bytes()
    before_sha = hashlib.sha256(original).hexdigest()
    print(f"· worktree.py 注入前 sha256: {before_sha}")
    targets = ("not_a_repo", "main_untouched", "duplicate")
    try:
        for (label, needle, replacement), key in zip(_INJECTIONS, targets):
            source = original.decode("utf-8")
            if needle not in source:
                check(f"注入对照：{label}", False, "锚点没找到——注入本身没打出去")
                continue
            _WORKTREE_PATH.write_bytes(source.replace(needle, replacement, 1).encode("utf-8"))
            try:
                damaged = _probe_subprocess()
                red = _red_for(damaged, key)
            except SystemExit as exc:
                red = True
                damaged = {"error": str(exc)[:200]}
            _WORKTREE_PATH.write_bytes(original)
            try:
                restored = _probe_subprocess()
                baseline_ok = _projection(restored, key) == _projection(base, key)
                detail = "还原后判据投影回到基线"
            except SystemExit as exc:
                baseline_ok, detail = False, f"还原后探针跑不起来：{exc}"[:160]
            check(
                f"注入对照：{label} → 对应读数必红，且按字节还原",
                red and baseline_ok,
                f"红={red}；{detail}",
            )
    finally:
        _WORKTREE_PATH.write_bytes(original)
    after_sha = hashlib.sha256(_WORKTREE_PATH.read_bytes()).hexdigest()
    print(f"· worktree.py 注入后 sha256: {after_sha}")
    check("注入对照：worktree.py 按字节还原", before_sha == after_sha, f"{before_sha[:12]}…{before_sha[-6:]}")


def main() -> int:  # noqa: C901
    _banner("1. 正向链路：任务在**它自己的**工作树里干活")
    probe = _probe_subprocess()
    _dump("主工作树基线（分支 / HEAD / status / worktree list）", probe["baseline"])
    _dump("隔离区坐标（落进 TaskRecord.isolation）", probe["isolate"])
    check(
        "隔离区是一棵独立的 git 工作树 + 一条自己的分支",
        probe["isolate"]["ok"] is True
        and probe["isolate"]["isolation"]["branch"].startswith("task/")
        and probe["isolate"]["isolation"]["base_commit"] == probe["baseline"]["head"],
        f"branch={probe['isolate']['isolation']['branch']}",
    )
    check(
        "隔离区在主工作树**之外**（否则「不污染主分支」就是假的）",
        probe["isolation_outside_main"] is True,
        probe["isolate"]["isolation"]["path"],
    )

    _banner("2. 不污染主分支：前后对照的原始读数（施工单硬读数）")
    _dump("隔离区里写了文件之后", probe["after_isolated_write"])
    check(
        "任务在隔离区里改了字节（隔离区自己的 status 不是空的）",
        "lesson-01.md" in probe["after_isolated_write"]["isolated_status"],
        probe["after_isolated_write"]["isolated_status"].replace("\n", " | "),
    )
    check(
        "主工作树**没有被动过**：分支 / HEAD / status 与基线逐字相同",
        probe["after_isolated_write"]["main_untouched"] is True
        and probe["after_isolated_write"]["main"]["status"] == ""
        and probe["after_isolated_write"]["main"]["head"] == probe["baseline"]["head"],
        f"status={probe['after_isolated_write']['main']['status']!r} "
        f"head={probe['after_isolated_write']['main']['head'][:12]}",
    )
    check(
        "主工作树那一条 `git worktree list` 记录也没变（多出来的是隔离区自己那一行）",
        probe["after_isolated_write"]["main_worktree_entry_unchanged"] is True
        and probe["after_isolated_write"]["worktree_entries"] == 2,
        f"worktree 条目 {probe['after_isolated_write']['worktree_entries']} 条",
    )
    check(
        "产物没有落在主工作树里（goes to isolation, not the main checkout）",
        probe["other_methods_clean"] is True,
    )

    _banner("3. 分叉：把隔离区的成果提交成一份可带走的提交（合回仍是显式动作）")
    _dump("分叉读数", probe["fork"])
    check(
        "分叉产生隔离区分支上的一个提交，并给出 diff --stat 与逐文件 sha256",
        probe["fork"]["ok"] is True
        and probe["fork"]["forked_at_commit"] != probe["fork"]["base_commit"]
        and len(probe["fork"]["files"]) >= 2
        and all(len(d) == 64 for d in probe["fork"]["files"].values()),
        f"forked={probe['fork']['forked_at_commit'][:12]} files={sorted(probe['fork']['files'])}",
    )
    check(
        "分叉**没有**把主工作树带上（主分支 HEAD / status 逐字不变）",
        probe["fork"]["main_untouched"] is True
        and probe["main_after_fork"]["head"] == probe["baseline"]["head"]
        and probe["main_after_fork"]["status"] == "",
        f"main_head={probe['main_after_fork']['head'][:12]}",
    )

    _banner("4. 分叉回退：跑偏 → 回到分叉点 → 主分支仍无损（施工单硬读数）")
    _dump("回退读数", probe["rollback"])
    check(
        "回退把隔离区拉回分叉点（隔离区 HEAD 从跑偏提交回到 base_commit）",
        probe["rollback"]["isolated_head_before"] == probe["rollback"]["drifted_commit"]
        and probe["rollback"]["isolated_head_after"] == probe["rollback"]["base_commit"]
        and probe["rollback"]["isolated_status_after"] == "",
        f"{probe['rollback']['drifted_commit'][:12]} → {probe['rollback']['base_commit'][:12]}",
    )
    check(
        "回退之后隔离区**就是分叉点那份字节**（base 的文件逐字回来，分叉/跑偏带进来的都不在）",
        probe["rollback"]["isolated_base_bytes_back"] is True
        and probe["rollback"]["isolated_extra_pages_gone"] is True
        and probe["rollback"]["isolated_clean"] is True,
        f"base 字节回来={probe['rollback']['isolated_base_bytes_back']} "
        f"多余页清掉={probe['rollback']['isolated_extra_pages_gone']}",
    )
    check(
        "回退之后主分支仍无损：HEAD / status 前后逐字相同",
        probe["rollback"]["main_untouched"] is True
        and probe["rollback"]["main_head_before"] == probe["baseline"]["head"]
        and probe["rollback"]["main_head_after"] == probe["baseline"]["head"]
        and probe["rollback"]["main_status_before"] == probe["rollback"]["main_status_after"] == "",
        f"main_head_before={probe['rollback']['main_head_before'][:12]} "
        f"main_head_after={probe['rollback']['main_head_after'][:12]}",
    )

    _banner("5. 与 B1 对象模型对齐（任务 / 产物 / 复查，不另造任务概念）")
    _dump("对象模型读数", probe["model"])
    check(
        "隔离区是**任务的属性**（TaskRecord.isolation），不是另一套任务概念",
        probe["model"]["task_isolation_state"] == "rolled_back"
        and "task_id" in probe["model"]["task_isolation_keys"]
        and "base_commit" in probe["model"]["task_isolation_keys"]
        and probe["second_task_has_no_isolation"] is True,
        f"state={probe['model']['task_isolation_state']}",
    )
    check(
        "事件仍走 B4 的五种一等事件，且都带 task_id（同一件任务）",
        all(e["task_id"] for e in probe["model"]["events_with_isolation"])
        and len(probe["model"]["events_with_isolation"]) >= 3
        and all(
            e["kind"] in {"ask", "answer", "dispatch", "report", "review"}
            for e in probe["model"]["events_with_isolation"]
        )
        and set(probe["model"]["kinds"]) <= {"ask", "answer", "dispatch", "report", "review"},
        json.dumps(probe["model"]["events_with_isolation"], ensure_ascii=False),
    )
    check(
        "分叉出来的文件进 Project.artifacts，task_id 指向同一件任务",
        bool(probe["model"]["artifacts"])
        and all(a["task_id"] == probe["isolate"]["isolation"]["task_id"] for a in probe["model"]["artifacts"]),
        json.dumps(probe["model"]["artifacts"], ensure_ascii=False),
    )
    check(
        "一次性读取：隔离区状态、坐标、计数都在一份读数里",
        probe["view"]["ok"] is True
        and probe["view"]["counts"]["isolated"] >= 1
        and "states" in probe["view"],
        json.dumps(probe["view"]["counts"], ensure_ascii=False),
    )

    _banner("6. 负向对照（施工单指定 3 条，逐条打真模块）")
    _dump("① 主分支被直接改动之后", probe["main_dirty_probe"])
    check(
        "① 负向：任务直接写主分支工作树 → 必红（main_untouched 变假，status 非空）",
        probe["main_dirty_probe"]["main_status"].strip() != ""
        and probe["main_dirty_probe"]["main_untouched_flag"] is False,
        probe["main_dirty_probe"]["main_status"].replace("\n", " | "),
    )
    check(
        "①b 反向读数：把主分支恢复干净之后 main_untouched 又为真（判据不是恒假）",
        probe["main_clean_again"] is True,
    )
    check(
        "③ 负向：两个任务共用一个隔离区 → 必红（重复注册被拒）",
        probe["shared_isolation_attempt"]["ok"] is False
        and "已经有隔离区了" in probe["shared_isolation_attempt"]["error"],
        probe["shared_isolation_attempt"]["error"],
    )
    check(
        "③a 那条被拒的第二次注册**真的没有**建出第二条分支/工作区",
        probe["shared_isolation_would_be_second_branch"] is False,
    )
    check(
        "③b 复用同一个分支/路径也建不起来（git 自己也会拒，读数里看得见）",
        probe["same_branch_attempt"] != "allowed",
        probe["same_branch_attempt"][:120],
    )
    _dump("fail-closed：主工作树不是 git 仓", probe["not_a_repo"])
    check(
        "不是 git 仓 → 具名拒绝（理由就是「不是 git 仓」），**绝不悄悄退回共享工作树**",
        probe["not_a_repo"]["ok"] is False and probe["not_a_repo"]["reason_is_its_own"] is True,
        probe["not_a_repo"]["error"],
    )

    _banner("7. 真文件注入（3 条：各自打坏 → 对应读数必红 → 按字节还原）")
    run_injections(probe)

    failures = [row for row in _REPORT if not row["ok"]]
    print(f"\n{'─' * 72}\n{len(_REPORT) - len(failures)}/{len(_REPORT)} 通过")
    return 1 if failures else 0


if __name__ == "__main__":
    if "--probe-json" in sys.argv:
        print(json.dumps(run_probe(), ensure_ascii=False, default=str))
        raise SystemExit(0)
    raise SystemExit(main())

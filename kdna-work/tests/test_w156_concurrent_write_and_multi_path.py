"""第 156 件 · **W42 剩余两格**。

① **同路径并发写的锁** —— 实测出来的缺口与所选语义：
   * 缺口一：锁原来挂在 `EditGuard`（**每引擎一个**）⇒ `g1.lock_for(p) is not g2.lock_for(p)`
     ⇒ **两个执行体不互排**；实测"两线程各自 读→算→写 同一文件"**丢更新**（最终 1，期望 2）。
   * 缺口二：引擎只锁 `_guard_target()` 的**第一个**路径 ⇒ **多文件补丁的其余路径是裸的**。
   * 本件改成 **进程级按路径锁** ＋ **一次调用的全部路径一起上锁**（按路径序获取，避免死锁）。
   * **所选语义 ＝「串行化写 ＋ 输的那个明确失败」**：锁把"写前再核 ＋ 写"变成原子的，输的那个
     被 `changed_on_disk_since_read` **明确拒绝**（不是静默丢更新）。
   * **边界（如实）**：这是**进程内**的锁；**跨进程**管不了 —— 那一层由读后写校验／外部改动检测兜。

② **`apply_patch` 多文件逐路径过账** —— 实测：**已经是逐路径**（3 路径 ⇒ 3 条账，各带自己的 sha256）。
   本件给它**钉一条测试**（防止悄悄退化成"只记一条"）。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from coworker.engine import TurnEngine
from coworker.permissions import Mode, PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient, ToolCall
from coworker.recovery import write_targets
from coworker.tools import ToolRegistry
from coworker.tools.edit_guard import EditGuard, path_lock_key

PATCH_3 = (
    "*** Begin Patch\n"
    "*** Update File: a.py\n@@\n-x\n+y\n"
    "*** Update File: b.py\n@@\n-x\n+y\n"
    "*** Update File: c.py\n@@\n-x\n+y\n"
    "*** End Patch\n"
)


class _QuietProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):  # noqa: ANN001, ANN003, ANN201
        return AssistantTurn(text="", finish_reason="stop")

    def capabilities(self, model):  # noqa: ANN001, ANN201
        return ModelCapabilities()


def _engine(workspace: Path, *, edit_guard: bool = True) -> TurnEngine:
    return TurnEngine(
        provider=_QuietProvider(),
        registry=ToolRegistry(),
        permissions=PermissionEngine(workspace_root=workspace, mode=Mode.AUTO),
        model="bench-model",
        messages=[],
        edit_guard=edit_guard,
    )


# ── ① 同路径并发写的锁 ──────────────────────────────────────────────────────────────
def test_same_path_lock_is_process_wide_not_per_engine(tmp_path):
    """正向：**两个执行体（各一个 guard）对同一路径拿到的是同一把锁**。"""
    a, b = EditGuard(), EditGuard()
    path = tmp_path / "x.py"
    assert a.lock_for(path) is b.lock_for(path)
    # 键要规范化：`./x.py` 与 `x.py` 必须是同一把锁
    assert path_lock_key(tmp_path / "." / "x.py") == path_lock_key(path)


def test_lock_all_covers_every_path_of_a_call(tmp_path):
    """正向：一次调用涉及的全部路径一起上锁（不是只锁第一个）。"""
    guard = EditGuard()
    first, second, third = (tmp_path / n for n in ("a.py", "b.py", "c.py"))
    entered = threading.Event()
    release = threading.Event()

    def holder():
        with guard.lock_all([str(first), str(second), str(third)]):
            entered.set()
            release.wait(timeout=5)

    thread = threading.Thread(target=holder)
    thread.start()
    assert entered.wait(timeout=5)
    # 补丁里的**第三个**路径也必须已经上锁（旧实现只锁第一个 ⇒ 这里会拿到）
    assert guard.lock_for(third).acquire(timeout=0.1) is False
    release.set()
    thread.join(timeout=5)
    assert guard.lock_for(third).acquire(timeout=5) is True   # 放掉之后能拿到
    guard.lock_for(third).release()


def test_two_executors_read_modify_write_no_silent_lost_update(tmp_path):
    """正向＋语义：两个执行体同时 读→算→写 同一文件 ⇒ **只有一个写生效，另一个明确失败**。"""
    target = tmp_path / "counter.txt"
    target.write_text("0\n", encoding="utf-8")
    outcome = {"wrote": 0, "refused": []}

    def writer(name: str) -> None:
        guard = EditGuard()                       # 两个执行体 = 两条会话，各一个 guard
        guard.note_read(target)                   # 读
        value = int(target.read_text(encoding="utf-8").strip())
        time.sleep(0.15)                          # 读完之后才算
        with guard.lock_all([str(target)]):       # 写（含"写前再核"）在同路径锁里
            refusal = guard.check(target)
            if refusal is not None:
                outcome["refused"].append((name, refusal["reason"]))
                return
            target.write_text(f"{value + 1}\n", encoding="utf-8")
            outcome["wrote"] += 1

    threads = [threading.Thread(target=writer, args=(name,)) for name in ("A", "B")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert outcome["wrote"] == 1, outcome
    assert [reason for _name, reason in outcome["refused"]] == ["changed_on_disk_since_read"], outcome
    assert target.read_text(encoding="utf-8").strip() == "1"   # 赢家的那一笔，**不是**静默相加成 2


def test_lock_alone_is_not_a_read_modify_write_fix(tmp_path):
    """边界（如实）：**锁只包住"写"**是不够的 —— 读在锁外发生时，仍可能"最后写的赢"。

    真正让输家**明确失败**的是写前那一次 `check()`（读后写／外部改动检测）。
    这条测试把边界钉住：**两层缺一不可**，别以后有人只留锁就以为万事大吉。
    """
    target = tmp_path / "counter2.txt"
    target.write_text("0\n", encoding="utf-8")

    def writer() -> None:
        guard = EditGuard()
        guard.note_read(target)
        value = int(target.read_text(encoding="utf-8").strip())
        time.sleep(0.15)
        with guard.lock_all([str(target)]):
            target.write_text(f"{value + 1}\n", encoding="utf-8")   # 故意**不**做写前 check

    threads = [threading.Thread(target=writer) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
    assert target.read_text(encoding="utf-8").strip() == "1"       # 两个都写了 1 ⇒ 丢了一次


def test_edit_guard_off_keeps_engine_behaviour_unchanged(tmp_path):
    """边界：`edit_guard=False`（一键关）时，锁这条路径**不参与**（`_guard_target` 返回 None）。"""
    engine = _engine(tmp_path, edit_guard=False)
    call = ToolCall(id="c0", name="apply_patch", arguments={"patch": PATCH_3})
    assert engine.edit_guard is None
    assert engine._guard_target(call) is None


# ── ② `apply_patch` 多文件逐路径过账 ────────────────────────────────────────────────
def test_multi_file_patch_is_accounted_per_path(tmp_path):
    """正向：一次三文件补丁 ⇒ **三条账**（关键：逐路径，不许只记一条）。"""
    engine = _engine(tmp_path)
    call = ToolCall(id="c1", name="apply_patch", arguments={"patch": PATCH_3})
    # 三个文件写**不同内容**：这样"每条账各自带摘要"才有意义（同内容同摘要不算证据）。
    for name in ("a.py", "b.py", "c.py"):
        (tmp_path / name).write_text(f"content of {name}\n", encoding="utf-8")
    engine._pre_write_targets[call.id] = {
        str(tmp_path / name): False for name in ("a.py", "b.py", "c.py")
    }
    engine._note_written_files(call)
    records = engine._provenance_ledger()._records
    assert sorted(Path(k).name for k in records) == ["a.py", "b.py", "c.py"]
    assert {record.tool for record in records.values()} == {"apply_patch"}
    assert all(record.sha256 for record in records.values())      # 每条账**各自**带摘要
    assert len({record.sha256 for record in records.values()}) == 3


def test_patch_paths_are_extracted_for_both_patch_shapes(tmp_path):
    """正向：两种补丁形态都抽得出**全部**路径（顺序保持、去重）。"""
    assert write_targets("apply_patch", {"patch": PATCH_3}) == ["a.py", "b.py", "c.py"]
    diff = (
        "--- a/one.py\n+++ b/one.py\n@@\n-x\n+y\n"
        "--- a/two.py\n+++ b/two.py\n@@\n-x\n+y\n"
    )
    assert write_targets("apply_unified_diff", {"diff": diff}) == ["one.py", "two.py"]


def test_unparsable_patch_records_nothing_and_does_not_raise(tmp_path):
    """负向：补丁抽不出路径 ⇒ 记 0 条、**不抛**（过账是安全网，不是写的前置条件）。"""
    engine = _engine(tmp_path)
    call = ToolCall(id="c2", name="apply_patch", arguments={"patch": "not a patch at all"})
    engine._note_written_files(call)                              # must not raise
    assert engine._provenance_ledger()._records == {}
    assert write_targets("apply_patch", {"patch": "not a patch at all"}) == []
    assert write_targets("apply_patch", {}) == []

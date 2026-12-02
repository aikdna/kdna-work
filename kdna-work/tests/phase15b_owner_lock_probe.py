#!/usr/bin/env python3
"""阶段 15B · 交付 0 探针：``owner.lock`` 的**心跳重写**和**所有权身份**是两件事。

CI（backend 第 11 步，全量 pytest + 退休归因门）曾红在这一条上：

    kdna-work/tests/test_standalone_service.py::test_standalone_is_single_owner_runs_task_and_serves_gui_attach
    AssertionError: attach client changed owner.lock

它有构造性抖动：``coworker/state_owner.py`` 的心跳线程每 ``HEARTBEAT_SECONDS``（5.0s）调一次
``refresh()`` -> ``_write_record()``，把 ``heartbeat_at`` 重新写进 ``owner.lock``；而该用例在
attach 窗口前后对 ``owner.lock`` 做**逐字节**快照比对。窗口只要跨过一次心跳就红 —— 本机单跑
绿、CI 上红。这个探针把该机制**确定性地**复现出来，并证明"按身份比对"能把它和"attach 客户端
真的动了状态"区分开。

跑法（是**脚本**，不是 pytest 用例；默认 `python_files` 不匹配这个文件名）::

    cd kdna-work && ../.venv/bin/python tests/phase15b_owner_lock_probe.py
    cd kdna-work && ../.venv/bin/python tests/phase15b_owner_lock_probe.py --json

口径:

  * 被测对象是真的：真 ``StateOwnerLock``、真心跳线程、真 ``_write_record``（生产默认 5.0s）。
  * 比对规则直接从**门禁自己的测试模块**里导入（``_state_witness`` / ``_state_touched_by_attach``
    / ``_snapshot``），所以探针测的就是用例的判据，不是它的一份手抄。
  * 状态目录是 ``mktemp``：不碰 Owner 的 ``~/.kdnawork``、dev 实例（``:1420``/``:8765``）与 soak。
  * 只读/只打印锁文件里的所有权字段（pid / 世代号 / 模式），不读任何凭据；本机路径不进结论。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional, Sequence

_KDNA_WORK = Path(__file__).resolve().parents[1]
_TESTS = Path(__file__).resolve().parent
for _p in (str(_KDNA_WORK), str(_TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


class _FakeAttach:
    """A deliberately *bad* attach: it rewrites owner.lock as if it had taken the state."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def take_ownership(self, *, pid: int, generation: str) -> dict[str, Any]:
        record = json.loads(self.path.read_text(encoding="utf-8"))
        record["pid"] = pid
        record["lock_id"] = generation
        self.path.write_text(json.dumps(record, indent=2), encoding="utf-8")
        return record


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="也打印机器可读的报告")
    parser.add_argument(
        "--wait", type=float, default=15.0, help="最多等多少秒去抓一次心跳重写"
    )
    args = parser.parse_args(argv)

    state = Path(tempfile.mkdtemp(prefix="kdna-phase15b-owner-"))
    os.environ["COWORKER_STATE_DIR"] = str(state)

    # The gate's own comparison rule, imported rather than restated.
    from test_standalone_service import (  # type: ignore[import-not-found]
        _snapshot,
        _state_touched_by_attach,
        _state_witness,
    )

    from coworker.state_owner import StateOwnerLock

    print("阶段 15B · 交付 0 探针：owner.lock 的心跳重写 vs 所有权身份（mktemp 状态目录）")
    lock = StateOwnerLock(state, mode="standalone")
    report: dict[str, Any] = {"state_dir_kind": "mktemp", "heartbeat_seconds": lock.heartbeat_seconds}
    try:
        record = lock.acquire()
        lock.start_heartbeat()
        lock_path = lock.path
        report["owner"] = {"pid": record.pid, "lock_id": record.lock_id, "mode": record.mode}

        before_witness = _state_witness(lock_path)
        before_bytes = _snapshot(lock_path)
        print(f"  心跳间隔 = {lock.heartbeat_seconds}s；已获取所有权（lock_id 世代号存在：{bool(record.lock_id)}）")

        deadline = time.time() + max(args.wait, lock.heartbeat_seconds + 2.0)
        beats = 0
        while time.time() < deadline:
            time.sleep(0.05)
            now = _snapshot(lock_path)
            if now != before_bytes:
                beats += 1
                break
        after_bytes = _snapshot(lock_path)
        after_witness = _state_witness(lock_path)
        report["beats_observed"] = beats
        report["bytes_changed"] = after_bytes != before_bytes
        report["identity_changed"] = after_witness != before_witness

        # Which fields moved? (heartbeat_at only, if the mechanism is what we think it is.)
        raw_before = json.loads(before_bytes[1].decode("utf-8"))
        raw_after = json.loads(after_bytes[1].decode("utf-8"))
        moved = sorted(k for k in set(raw_before) | set(raw_after) if raw_before.get(k) != raw_after.get(k))
        report["fields_that_moved"] = moved
        print(f"  [{'OK ' if report['bytes_changed'] else 'FAIL'}] 心跳真的重写了字节（观察到的拍数={beats}）")
        print(f"    变动的字段：{moved}")
        print(
            f"  [{'OK ' if not report['identity_changed'] else 'FAIL'}] 所有权身份未变"
            f"（pid/世代号/进程起点/模式）→ 按身份比对不受心跳影响"
        )

        # The CI red, reproduced from the *old* rule: a byte-exact comparison across a beat.
        old_rule_says_changed = after_bytes != before_bytes
        print(
            f"  [{'OK ' if old_rule_says_changed else 'FAIL'}] 旧的逐字节比对会把这次心跳报成"
            "『attach client changed owner.lock』（旧红场复现）"
        )
        report["old_byte_rule_would_be_red"] = old_rule_says_changed

        # Negative control: a real state mutation must still be caught.
        names = ["owner.lock", "service.json"]
        (state / "service.json").write_text('{"pid": 0}', encoding="utf-8")
        witnesses = {name: _state_witness(state / name) for name in names}
        fake = _FakeAttach(lock_path)
        fake.take_ownership(pid=record.pid + 1, generation="deadbeef")
        touched = _state_touched_by_attach(witnesses, state)
        report["negative_control_touched"] = touched
        caught = set(touched) == {"owner.lock"}
        print(
            f"  [{'OK ' if caught else 'FAIL'}] 负向对照：伪造的『坏 attach』（改 pid + 改世代号）"
            f"被抓住 → {touched}"
        )

        same_pid = _FakeAttach(lock_path)
        witnesses = {name: _state_witness(state / name) for name in names}
        same_pid.take_ownership(pid=record.pid, generation="cafebabe")
        touched_same_pid = _state_touched_by_attach(witnesses, state)
        report["negative_control_same_pid_touched"] = touched_same_pid
        caught_same_pid = touched_same_pid == ["owner.lock"]
        print(
            f"  [{'OK ' if caught_same_pid else 'FAIL'}] 负向对照：同 pid、换世代号也算换了主人 → "
            f"{touched_same_pid}"
        )

        ok = (
            report["bytes_changed"]
            and not report["identity_changed"]
            and moved == ["heartbeat_at"]
            and old_rule_says_changed
            and caught
            and caught_same_pid
        )
    finally:
        lock.release()
        report["released"] = True

    print(
        "\n" + ("PHASE15B OWNER-LOCK PROBE: PASS" if ok else "PHASE15B OWNER-LOCK PROBE: RED")
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

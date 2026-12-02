"""W-7 T3-A.5 — feedback-inbox 持久化（卫星无关、协议 schema 无关）.

§C 握手裁决（crossline-alignment §C 定案）：``park_item`` 保留为 Work 内「记住」
承诺的载体，**新增 schema 化 feedback-inbox 文件 = A2 校准包的唯一消费点**，运行时
落 ``<workspace>/.coworker/feedback-inbox/{item_id}.json``（与 ``goals/`` 同级，
file-first 一致），内容 = 完整 ``AssetDiff`` payload（阈值数值/statement/evidence/
dimension）+ 触发条件 + goal ref + 用户原话 + 时间戳。

本模块只做文件读写（原子写 + 状态同步）。park↔inbox 的事务语义（先后顺序与回滚）
在 ``land.park_threshold_feedback`` 内，不在此处——本模块不 import store，避免把
goals 状态机卷进文件层。

跨线合同：inbox 文件是卫星 A2 校准批的消费点，跨仓读取，格式必须带版本
（``inboxSchema``）。未定版的跨线格式必漂移——结构演进时 bump 版本，消费方按
版本校验后消费，不匹配则隔离，不静默 coerce。

崩溃窗口（诚实记录）：inbox 文件先于 ``park_item entry.destination`` 写入。若进程
在「inbox 写完 → destination 记下」之间死亡，会留下孤儿文件（文件在、
entry.destination=null）。该窗口可接受——孤儿文件不丢判断（A2 仍可消费），且可
按 ``item_id`` 反查 parking_lot 对账：entry 不存在或 destination 为空 = 孤儿，由
维护人补 destination 或归档。消费方（卫星批）以 inbox 文件为准，不依赖 destination
指针。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

# 与 GoalStore 的 ``<workspace>/.coworker/goals/`` 同级（core.py GOALS_DIR）。
INBOX_DIR = "feedback-inbox"

# 跨线格式版本（contract 字段 inboxSchema 的值）。结构演进 = 新版本号 + 消费方校验。
INBOX_SCHEMA = "feedback-inbox@0.1.0"


def inbox_dir(workspace: str | Path) -> Path:
    return Path(workspace) / ".coworker" / INBOX_DIR


def inbox_rel_path(item_id: str) -> str:
    """Workspace-relative inbox file path（park_item entry.destination 的口径）。"""
    return f".coworker/{INBOX_DIR}/{item_id}.json"


def inbox_abs_path(workspace: str | Path, item_id: str) -> Path:
    return inbox_dir(workspace) / f"{item_id}.json"


def _atomic_write_json(path: Path, doc: dict[str, Any]) -> None:
    """同目录 tmp + fsync + ``os.replace``（原子）。跨文件系统 ``os.replace`` 非原子，
    故 tmp 必须与目标同目录（``path.with_name``）；replace 前 fsync 落盘。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(doc, ensure_ascii=False, indent=2))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def write_inbox(path: Path, doc: dict[str, Any]) -> None:
    """原子写 inbox 文件：目录自动创建；目标已存在 = ``FileExistsError``。

    不静默覆盖——item_id 碰撞是缺陷，不是可接受的重写（负面对照：重复 item_id
    必须响亮失败，不能拿新 payload 盖旧判断）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(f"inbox already exists: {path}")
    _atomic_write_json(path, doc)


def read_inbox(path: Path) -> Optional[dict[str, Any]]:
    """读 inbox 文件；缺失/坏 JSON 返回 None（消费方须显式处理，不静默 coerce）。"""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def update_inbox_status(workspace: str | Path, item_id: str,
                        status: str) -> bool:
    """把 inbox 文件的 ``status`` 同步到 park_item entry 的状态
    （parked/consumed/archived）。文件缺失 = False（消费方须先确认文件存在）。"""
    path = inbox_abs_path(workspace, item_id)
    doc = read_inbox(path)
    if doc is None:
        return False
    doc["status"] = status
    _atomic_write_json(path, doc)
    return True

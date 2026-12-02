"""项目计划草稿的存储（B5："说一句需求 → 计划 → 一次确认 → 落成项目"）。

**它为什么单独存、不塞进项目对象文件**：草稿在"人还没点头"之前不是项目（不能占成员位、不能
派单、不能进左栏），也就不该出现在 `<state>/projects/` 里。所以草稿落在
``<state>/plans/<plan_id>.json``，只有 **apply** 之后才变成真正的项目对象。

写法沿用 :class:`~coworker.projects.store.ProjectStore` 的先例：原子写 + 0600 + 上一代留 ``.bak``
——状态是**可检视的**，不是黑盒。
"""

from __future__ import annotations

import json
import threading
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from .models import ProjectError
from .store import _atomic_write  # 同一个包、同一套原子写（tmp + fsync + os.replace + 0600）

PLANS_DIRNAME = "plans"
PLAN_STATUSES = ("draft", "confirmed", "applied")


def new_plan_id() -> str:
    return "pl-" + uuid.uuid4().hex[:12]


@dataclass
class PlanDraft:
    """"一句需求"被翻成的东西（还没落成项目）。

    ``stages`` 是**要依次派出去的活**（岗位 + 交付物 + 判据），``tasks`` 是它们的展开形态。
    两者都只是**计划**——``status`` 不是 ``confirmed`` 时，:meth:`apply` 会拒。
    """

    id: str
    requirement: str
    workspace: str = ""
    owner: str = ""
    template_id: str = ""
    title: str = ""
    goal: str = ""
    employees: list[dict[str, str]] = field(default_factory=list)
    custom_role: str = ""
    match_reasons: list[str] = field(default_factory=list)
    stages: list[dict[str, Any]] = field(default_factory=list)
    roles: list[dict[str, Any]] = field(default_factory=list)
    tasks: list[dict[str, Any]] = field(default_factory=list)
    acceptance: list[str] = field(default_factory=list)
    status: str = "draft"
    created_at: float = 0.0
    confirmed_at: Optional[float] = None
    confirmed_by: str = ""
    project_id: str = ""

    def __post_init__(self) -> None:
        if self.status not in PLAN_STATUSES:
            raise ProjectError(f"未知计划状态: {self.status!r}（{list(PLAN_STATUSES)}）")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "PlanDraft":
        names = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in (raw or {}).items() if k in names})


class PlanStore:
    """计划草稿所在之处（一个草稿一个文件）。"""

    def __init__(self, root: Optional[str | Path] = None) -> None:
        if root is None:
            from ..secrets import state_dir

            root = state_dir() / PLANS_DIRNAME
        self.root = Path(root)
        self._lock = threading.RLock()

    def path_for(self, plan_id: str) -> Path:
        return self.root / f"{plan_id}.json"

    def get(self, plan_id: str) -> PlanDraft:
        path = self.path_for(plan_id)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ProjectError(f"计划不存在: {plan_id}") from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise ProjectError(f"计划文件不可读 {path}（{exc.__class__.__name__}）") from exc
        return PlanDraft.from_dict(raw)

    def save(self, plan: PlanDraft) -> PlanDraft:
        with self._lock:
            data = json.dumps(plan.to_dict(), indent=2, ensure_ascii=False, allow_nan=False)
            _atomic_write(self.path_for(plan.id), data)
            return plan

    def list(self) -> list[PlanDraft]:
        with self._lock:
            rows: list[PlanDraft] = []
            for path in sorted(self.root.glob("pl-*.json")):
                try:
                    rows.append(PlanDraft.from_dict(json.loads(path.read_text(encoding="utf-8"))))
                except (OSError, json.JSONDecodeError, ProjectError):
                    continue
            return sorted(rows, key=lambda p: p.created_at, reverse=True)

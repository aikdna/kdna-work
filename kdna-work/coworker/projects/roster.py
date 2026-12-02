"""常驻员工名册的接缝 —— 项目层**不复制**员工记录，只按 id 引用它。

**为什么要有这层**：R23 要求"任何项目推进时**优先雇佣正式员工**，没有同类才创建临时员工"。
要"优先"，项目层就必须能读到常驻员工名册——而名册**已经存在**（``coworker.employees``，
阶段 1 ② 交付）。所以这里只做一个**适配器**：把 ``Employee`` 读成项目层需要的那几个字段
（id / 名字 / 岗位 / 领域 / 技能），**不新开一份名册**——两份名册就是两份真相。

``InMemoryResidentRoster`` 给测试与无员工模块的环境用（同一个接口、同一套语义），这样
"优先雇佣"这条逻辑在两种环境下**走的是同一条代码路径**。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence


def _norm(text: str) -> str:
    """匹配用的归一化：**大小写、空白、连字符/下划线/斜杠都不算区别**。

    只归一"同一种写法的不同拼法"（``平面-设计`` ≡ ``平面设计`` ≡ ``平面 设计``），
    **不做模糊匹配**：子串命中会让"设计"命中"平面设计"，那正是 B16 要堵的误聘入口。
    """

    return re.sub(r"[\s\-_/]+", "", (text or "").strip().lower())


@dataclass
class ResidentRecord:
    """项目层看到的常驻员工（只读视图）。字段少是**故意的**——够匹配就行。"""

    id: str
    name: str
    role: str = ""
    domain: str = ""
    skills: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    criteria: list[str] = field(default_factory=list)
    icon: str = ""
    archived: bool = False
    #: 休眠态（M2-3）：与 ``archived`` 不同——休眠是**可恢复**的暂停，不归档、不删记录，
    #: 但**不再被新项目自动雇佣**。常驻员工 ``enabled=False`` 时匹配必须为 0。
    enabled: bool = True

    def matches(
        self,
        *,
        role: str,
        domain: str,
        tags: Sequence[str],
        role_titles: Sequence[str] = (),
    ) -> int:
        """命中打分。**同域 AND 同岗**才命中（R22 §11.4 规则 4；B16 修正）。

        B16 之前这里是 **or**——"域**或**岗位至少命中一个"就能放行，后果是两条真缺陷：
        同域异岗（平面设计被当讲稿写手聘用）与异域同岗都算命中，也就是跨域污染。
        现在两道都是**硬闸门**，任一不满足直接 0 分：

        1. **域必须相等**（归一化后）；域缺失 = 不命中——默认关，不猜。
        2. **岗位必须相等**（归一化后）：常驻员工的 ``role`` 命中项目岗位的 **id 或 title**
           之一即可。允许 title 是因为用户给员工填的多半是人话岗位名（"平面设计"），
           而项目岗位的 id 是 slug（``design``）——只认 id 会把真实员工全挡在门外。

        **能力标签只在过闸之后影响排序**（加分），永远不能单独放行。
        """

        if self.archived:
            return 0
        if not self.enabled:
            return 0  # 休眠中的常驻员工不被新项目自动雇佣（M2-3，可恢复、不归档）
        if not domain or not self.domain or _norm(domain) != _norm(self.domain):
            return 0
        wanted_roles = {_norm(r) for r in (role, *role_titles) if (r or "").strip()}
        if not self.role or _norm(self.role) not in wanted_roles:
            return 0
        wanted = {t.strip().lower() for t in tags if t and t.strip()}
        have = {t.strip().lower() for t in self.tags}
        have |= {s.strip().lower() for s in self.skills}
        return 7 + len(wanted & have)


class ResidentRoster:
    """接口：``list`` 只读；``create`` 只在**用户主动创建或批准转正**时被调用。"""

    def list(self, *, include_archived: bool = False) -> list[ResidentRecord]:
        raise NotImplementedError

    def get(self, agent_id: str) -> Optional[ResidentRecord]:
        for row in self.list(include_archived=True):
            if row.id == agent_id:
                return row
        return None

    def create(self, record: ResidentRecord) -> ResidentRecord:
        raise NotImplementedError("这个名册是只读的")


class InMemoryResidentRoster(ResidentRoster):
    """测试/无员工模块环境用的名册。语义与真实名册一致：**不会替 Agent 创建常驻员工**。"""

    def __init__(self, records: Optional[Sequence[ResidentRecord]] = None) -> None:
        self._rows: dict[str, ResidentRecord] = {r.id: r for r in (records or [])}

    def list(self, *, include_archived: bool = False) -> list[ResidentRecord]:
        rows = list(self._rows.values())
        if not include_archived:
            rows = [r for r in rows if not r.archived]
        return sorted(rows, key=lambda r: r.id)

    def create(self, record: ResidentRecord) -> ResidentRecord:
        self._rows[record.id] = record
        return record

    def archive(self, agent_id: str) -> None:
        row = self._rows.get(agent_id)
        if row is not None:
            row.archived = True


class EmployeeRosterAdapter(ResidentRoster):
    """把 ``coworker.employees.EmployeeStore`` 读成项目层视图。

    **B16 起这里是直读、无损的**：``domain`` / ``role`` / ``tags`` / ``skills`` / ``criteria``
    每个字段都对应员工记录上的同名字段（``Employee`` 在 B16 补上了 ``domain`` / ``tags`` /
    ``criteria``）。B16 之前 ``domain`` 是拿 ``role`` 顶替、``tags`` 是从 role 里切词——
    那会让"命中"取决于字符串巧合，是匹配不可信的一半原因。

    旧记录（没有 ``domain`` 字段的）读出来 ``domain=""``：**匹配的域闸门直接拦下**，
    不猜、不顶替——用户给员工补上领域即可参与匹配（默认关，见 :meth:`ResidentRecord.matches`）。
    """

    def __init__(self, store: Any) -> None:
        self.store = store

    def list(self, *, include_archived: bool = False) -> list[ResidentRecord]:
        rows: list[ResidentRecord] = []
        for employee in self.store.list(include_archived=include_archived):
            rows.append(self._convert(employee))
        return rows

    @staticmethod
    def _convert(employee: Any) -> ResidentRecord:
        return ResidentRecord(
            id=employee.id,
            name=getattr(employee, "name", employee.id),
            role=getattr(employee, "role", "") or "",
            domain=getattr(employee, "domain", "") or "",
            skills=list(getattr(employee, "skills", []) or []),
            tags=list(getattr(employee, "tags", []) or []),
            criteria=list(getattr(employee, "criteria", []) or []),
            icon=getattr(employee, "icon", "") or "",
            archived=bool(getattr(employee, "archived", False)),
            enabled=bool(getattr(employee, "enabled", True)),
        )

    def create(self, record: ResidentRecord) -> ResidentRecord:
        raise NotImplementedError(
            "常驻员工由 coworker.employees 的名册负责创建（R21：只有用户能建），"
            "项目层只引用"
        )

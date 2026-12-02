"""B16 证据 —— 常驻员工匹配的**四条组合**，以及"判据有牙"的负向对照。

**缺陷**（B16 单）：B16 之前的判据是"**域或岗位至少命中一个**"（OR），后果是两条误聘：
同域异岗（`role=design / domain=平面设计` 的平面设计常驻员工，被同域"讲稿"岗聘用）
与异域同岗都算命中——这正是 R22 §11.4 规则 4「按域隔离」要防的跨域污染。

**修正后的语义**：**同域 AND 同岗**才命中；能力标签**只作排序**，不单独放行；
域或岗位缺失 = 不命中（默认关）。"同岗"可命中项目岗位的 **id 或 title**——用户的员工
档案里填的多半是人话岗位名（"平面设计"），只认 slug 会把真实员工全挡在门外。

跑：``python e2e-workspace/verify_resident_matching.py``；退出码 0 = 每一行 PASS。
``--combinations-json`` 只跑四条组合并打印 JSON（负向对照在**冻结子进程**里调这个模式）。

它不开端口、不读凭据、不碰 ``~/.kdnawork``：状态全在 ``COWORKER_STATE_DIR`` 的临时目录。

**未验范围**：只覆盖 `InMemoryResidentRoster`（构造值）与 `EmployeeRosterAdapter`
（真 `EmployeeStore`，临时文件）两条名册路径；没有 UI；没有跨机器/跨文件系统的验证；
`domain`/`tags`/`criteria` 三个员工字段是 B16 新增，**旧记录读出来是空串 → 不参与匹配**
（默认关），未做旧数据回填。
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO / "kdna-work"))

_STATE = tempfile.mkdtemp(prefix="kdna-resident-match-")
os.environ["COWORKER_STATE_DIR"] = _STATE

from coworker.employees.store import EmployeeStore  # noqa: E402
from coworker.projects import (  # noqa: E402
    CreatedBy,
    InMemoryResidentRoster,
    ProjectService,
    ProjectStore,
    ResidentRecord,
)
from coworker.projects.roster import EmployeeRosterAdapter  # noqa: E402

_ROSTER_PATH = _REPO / "kdna-work" / "coworker" / "projects" / "roster.py"

#: 四条组合：(标签, 岗位 id, 域, 是否该命中)。
COMBINATIONS: tuple[tuple[str, str, str, bool], ...] = (
    ("同域同岗", "design", "平面设计", True),
    ("同域异岗", "script", "平面设计", False),
    ("异域同岗", "design", "课程讲稿", False),
    ("域岗都不同", "ppt", "课件制作", False),
)

#: B16 之后的判据（两道硬闸门）。负向对照把这一段**按字节**换成 B16 之前的 OR 版本。
_AND_GATE = """        if not domain or not self.domain or _norm(domain) != _norm(self.domain):
            return 0
        wanted_roles = {_norm(r) for r in (role, *role_titles) if (r or "").strip()}
        if not self.role or _norm(self.role) not in wanted_roles:
            return 0"""

_OR_GATE = """        _domain_hit = bool(domain and self.domain and _norm(domain) == _norm(self.domain))
        wanted_roles = {_norm(r) for r in (role, *role_titles) if (r or "").strip()}
        _role_hit = bool(self.role and _norm(self.role) in wanted_roles)
        if not (_domain_hit or _role_hit):
            return 0"""

_REPORT: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _REPORT.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail else ""))


def _banner(text: str) -> None:
    print(f"\n──── {text} ────")


# ── 四条组合（可被冻结子进程单独调用） ───────────────────────────────────────
def run_combinations(root: Path | None = None) -> list[dict]:
    """四条组合的原始读数。每次都在**自己的临时状态目录**里起一个真项目。"""

    state = Path(root) if root is not None else Path(tempfile.mkdtemp(prefix="kdna-combo-"))
    store = ProjectStore(state / "projects")
    residents = InMemoryResidentRoster(
        [
            ResidentRecord(
                id="r-design-lead",
                name="设计负责人",
                role="design",
                domain="平面设计",
                skills=["封面版式", "配色"],
                tags=["design"],
                criteria=["封面版式统一"],
            )
        ]
    )
    service = ProjectService(store, residents, owner="owner")
    project = service.start_project("课程开发", owner="owner")
    service.plan_roles(
        project.id,
        [
            {"id": "design", "title": "平面设计", "criteria": ["版式统一"]},
            {"id": "script", "title": "讲稿"},
            {"id": "ppt", "title": "PPT 制作"},
        ],
    )
    rows: list[dict] = []
    for label, role_id, domain, _expected in COMBINATIONS:
        result = service.add_member(
            project.id,
            name=f"{label}-候选",
            role_id=role_id,
            domain=domain,
            tags=["design"],
            by=CreatedBy.USER.value,
        )
        rows.append(
            {
                "组合": label,
                "岗位": role_id,
                "域": domain,
                "命中": bool(result["matched_resident"]),
                "常驻": result["resident"].id if result["resident"] else "",
                "resident_ref": result["agent"].resident_ref,
            }
        )
    return rows


def _run_frozen_combinations() -> list[dict]:
    """在**全新子进程**里跑四条组合：导入的是**当前磁盘上的** roster.py。"""

    state = tempfile.mkdtemp(prefix="kdna-combo-frozen-")
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--combinations-json"],
        capture_output=True,
        text=True,
        env={**os.environ, "COWORKER_STATE_DIR": state},
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(
            f"冻结子进程跑四条组合失败（exit {proc.returncode}）：\n{proc.stderr}"
        )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _hits(rows: list[dict]) -> list[bool]:
    return [bool(row["命中"]) for row in rows]


# ── 员工记录 → 项目层视图（无损） ───────────────────────────────────────────
def verify_adapter_round_trip() -> None:
    """名册适配器**无损**：每个字段直读，读回来的记录能重建等价员工。"""

    root = Path(_STATE) / "employees"
    store = EmployeeStore(root / "employees.json")
    store.create(
        {
            "id": "design-lead",
            "name": "设计负责人",
            "role": "平面设计",
            "domain": "平面设计",
            "tags": ["版式", "配色"],
            "skills": ["封面版式", "信息图"],
            "criteria": ["封面留白 ≥30%"],
        }
    )
    # 旧记录：没有 domain（B16 之前的档案）
    store.create({"id": "legacy", "name": "老员工", "role": "平面设计"})

    rows = {row.id: row for row in EmployeeRosterAdapter(store).list()}
    lead = rows["design-lead"]
    check("适配器直读 domain（不再拿 role 顶替）", lead.domain == "平面设计", lead.domain)
    check("适配器直读 role", lead.role == "平面设计", lead.role)
    check("适配器直读 tags", lead.tags == ["版式", "配色"], str(lead.tags))
    check("适配器直读 skills", lead.skills == ["封面版式", "信息图"], str(lead.skills))
    check("适配器直读 criteria", lead.criteria == ["封面留白 ≥30%"], str(lead.criteria))
    check(
        "旧记录没有 domain → 空串，不猜",
        rows["legacy"].domain == "",
        repr(rows["legacy"].domain),
    )

    # 真名册端到端：员工档案里的 domain/tags/criteria 直接决定"命中"与沿用。
    service = ProjectService(
        ProjectStore(Path(_STATE) / "adapter-projects"),
        EmployeeRosterAdapter(store),
        owner="owner",
    )
    project = service.start_project("真名册项目", owner="owner")
    service.plan_roles(
        project.id, [{"id": "design", "title": "平面设计"}, {"id": "script", "title": "讲稿"}]
    )
    hired = service.add_member(
        project.id, name="设计位", role_id="design", domain="平面设计",
        by=CreatedBy.USER.value,
    )
    check(
        "真 EmployeeStore 上同域同岗命中（走分身）",
        hired["matched_resident"] is True
        and hired["agent"].resident_ref == "design-lead",
        hired["agent"].resident_ref,
    )
    check(
        "分身沿用常驻员工的判据（criteria 一起进来）",
        hired["agent"].charter.criteria == ["封面留白 ≥30%"],
        str(hired["agent"].charter.criteria),
    )
    legacy_hired = service.add_member(
        project.id, name="老员工位", role_id="script", domain="平面设计",
        by=CreatedBy.USER.value,
    )
    check(
        "旧记录（无 domain）不参与自动匹配 → 新建项目员工",
        legacy_hired["matched_resident"] is False,
        legacy_hired["agent"].id,
    )


# ── 负向对照：判据打回 OR，必须红 ──────────────────────────────────────────
def verify_negative_control(baseline: list[bool]) -> None:
    """把闸门按字节换回 B16 之前的 OR →（同域异岗 / 异域同岗）必须变成命中。

    跑完**按字节还原**，并给出 `shasum -a 256` 前后值——证据要能证明"我只动了这一次"。
    """

    original = _ROSTER_PATH.read_bytes()
    before = hashlib.sha256(original).hexdigest()
    text = original.decode("utf-8")
    if _AND_GATE not in text:
        raise SystemExit("负向对照找不到 AND 闸门原文——判据形状变了，先更新 _AND_GATE")
    try:
        _ROSTER_PATH.write_bytes(text.replace(_AND_GATE, _OR_GATE, 1).encode("utf-8"))
        drifted = _hits(_run_frozen_combinations())
        check(
            "判据打回 OR（B16 之前）→ 两条『不该命中』真的命中（旧判据是红的）",
            drifted == [True, True, True, False],
            f"OR 组合读数 {drifted}（B16 之后是 {baseline}）",
        )
        check(
            "被打回的判据确实覆盖了本单的两条缺陷",
            drifted[1] is True and drifted[2] is True,
            "同域异岗 / 异域同岗 都从 False 变 True",
        )
    finally:
        _ROSTER_PATH.write_bytes(original)
    after = hashlib.sha256(_ROSTER_PATH.read_bytes()).hexdigest()
    check("改动文件已按字节还原", before == after, f"sha256 {before[:16]} → {after[:16]}")
    restored = _hits(_run_frozen_combinations())
    check("还原后四条组合回到 B16 语义", restored == baseline, str(restored))


def main() -> int:  # noqa: C901 - 证据脚本，顺序直白比抽象重要
    _banner("1. 四条组合（常驻员工：role=design / domain=平面设计）")
    rows = run_combinations()
    for row in rows:
        print(
            f"  {row['组合']}：岗位={row['岗位']} 域={row['域']} → "
            f"命中={row['命中']} 常驻={row['常驻'] or '—'} resident_ref={row['resident_ref'] or '—'}"
        )
    hits = _hits(rows)
    for (label, _role, _domain, expected), actual in zip(COMBINATIONS, hits):
        check(f"{label} → {'命中' if expected else '不命中'}", actual is expected, str(actual))

    _banner("2. 冻结子进程复跑（同一文件、全新解释器）")
    frozen = _run_frozen_combinations()
    check("子进程读数与进程内一致", _hits(frozen) == hits, str(_hits(frozen)))
    check(
        "命中时用的是常驻员工的分身（resident_ref 指回名册）",
        rows[0]["resident_ref"] == "r-design-lead",
        rows[0]["resident_ref"],
    )

    _banner("3. 名册适配器无损 + 真 EmployeeStore 端到端")
    verify_adapter_round_trip()

    _banner("4. 负向对照（判据打回 OR → 必须红；跑完按字节还原）")
    verify_negative_control(hits)

    _banner("5. 原始证据")
    print(json.dumps({"combinations": rows, "hits": hits}, ensure_ascii=False, indent=2))

    failures = [row for row in _REPORT if not row["ok"]]
    print(f"\n{'─' * 60}\n{len(_REPORT) - len(failures)}/{len(_REPORT)} 通过"
          f"（状态目录 {_STATE}）")
    return 1 if failures else 0


if __name__ == "__main__":
    if "--combinations-json" in sys.argv:
        print(json.dumps(run_combinations(), ensure_ascii=False))
        raise SystemExit(0)
    raise SystemExit(main())

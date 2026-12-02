"""判据库 —— **可机检**的验收判据（B5 / P4）。

一条判据不是一句愿望，而是**一种确定性判定形态 + 一组参数**：给定产物，它能给出
``pass / fail`` 与**可复算的读数**（数到几页、每页几个点、时长多少分钟、几个占位符）。
读数必须能被别人用同一份产物重算出来——否则"通过"只是一句口头话。

形态（``FORMS``）刻意做成**文件名与文件内容级的确定性检查**，不依赖模型：

* ``every_section_single_point`` —— 每个小节只有一个点（"每页只讲一个点"）
* ``duration_within_range``      —— 声明/解析出来的时长落在区间内（"每讲 8–12 分钟"）
* ``artifact_present``           —— 有可交付文件
* ``no_placeholder_markers``     —— 没有 TODO/待补 之类占位
* ``files_nonempty``             —— 产物文件都在且非空
* ``sha256_recorded``            —— 每个产物都登记了校验和

**判据库不装判断资产**：本节只留"形态 + 参数"，KDNA 判断资产按 R9 仍是空槽位。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

from .models import Project, ProjectError, TaskRecord

#: 判据的机检形态（就是这些名字；没有形态的判据会被拒绝，见 :func:`validate_criterion`）。
FORMS: tuple[str, ...] = (
    "every_section_single_point",
    "duration_within_range",
    "artifact_present",
    "no_placeholder_markers",
    "files_nonempty",
    "sha256_recorded",
)


@dataclass(frozen=True)
class Criterion:
    """一条可机检判据。``form`` + ``params`` 是**判定形态**，``title`` 是人话。"""

    id: str
    title: str
    form: str
    params: dict[str, Any] = field(default_factory=dict)
    description: str = ""
    pass_meaning: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "form": self.form,
            "params": dict(self.params),
            "description": self.description,
            "pass_meaning": self.pass_meaning,
        }


#: 内建判据（全部有确定形态）。
CRITERIA: dict[str, Criterion] = {
    "c-page-single-point": Criterion(
        id="c-page-single-point",
        title="每页只有一个点",
        form="every_section_single_point",
        params={"max_points": 1},
        description="把产物按小节切开，数每个小节的要点行数；只要有一个小节超过 1 个点就不算通过。",
        pass_meaning="每一页/每一节都只说一件事（读者不会被一页里的三件事冲散）。",
    ),
    "c-lesson-duration": Criterion(
        id="c-lesson-duration",
        title="每讲时长 8–12 分钟",
        form="duration_within_range",
        params={"min": 8, "max": 12, "unit": "minutes"},
        description="从汇报里声明的 duration_minutes 或产物文本里的「时长：N 分钟」取数，落在区间内才算过。",
        pass_meaning="每一讲的体量是可控的一段，不是一堂课。",
    ),
    "c-deck-artifact": Criterion(
        id="c-deck-artifact",
        title="有可交付的课件文件",
        form="artifact_present",
        params={"min_count": 1},
        description="这件活至少登记了一个产物文件（有路径）。",
        pass_meaning="收活收的是文件，不是一句「做完了」。",
    ),
    "c-no-placeholder": Criterion(
        id="c-no-placeholder",
        title="没有占位符（TODO / 待补 / TBD）",
        form="no_placeholder_markers",
        params={"markers": ["TODO", "待补", "TBD", "XXX", "占位"]},
        description="扫产物正文，出现任何一个占位标记就不通过。",
        pass_meaning="交出来的是成品，不是「回头再补」。",
    ),
    "c-files-nonempty": Criterion(
        id="c-files-nonempty",
        title="产物文件都在且非空",
        form="files_nonempty",
        params={"min_bytes": 1},
        description="每个登记过的产物路径都要真实存在，且字节数不少于 min_bytes。",
        pass_meaning="产物不是空壳（空文件、断掉的路径都不算交付）。",
    ),
    "c-artifact-hash": Criterion(
        id="c-artifact-hash",
        title="每个产物都登记了校验和",
        form="sha256_recorded",
        params={},
        description="产物条目的 sha256 非空——复查的人可以对同一个哈希复算。",
        pass_meaning="收的活可以被独立复算（不是「我看过了」）。",
    ),
}


def list_criteria() -> list[dict[str, Any]]:
    return [CRITERIA[key].to_dict() for key in sorted(CRITERIA)]


def get_criterion(criterion_id: str) -> Criterion:
    criterion = CRITERIA.get(criterion_id)
    if criterion is None:
        raise ProjectError(f"判据库里没有这条判据: {criterion_id!r}")
    return criterion


def validate_criterion(criterion: Criterion) -> None:
    """**没有机检形态的判据不是判据**——这里把它拒掉。

    这就是"判据库"与"一句愿望"的分界线：``form`` 必须在 ``FORMS`` 里，且参数要能让形态算出
    一个 pass/fail。B5 的负向对照②打的就是这条线（把 ``form`` 抽掉之后必须红）。
    """

    if not (criterion.form or "").strip():
        raise ProjectError(
            f"判据 {criterion.id!r} 只有自然语言、没有机检形态——"
            "判据必须能算出 pass/fail 的读数（B5：判据库不许只写愿望）"
        )
    if criterion.form not in FORMS:
        raise ProjectError(
            f"判据 {criterion.id!r} 的形态 {criterion.form!r} 不在 FORMS 里: {list(FORMS)}"
        )
    if criterion.form == "duration_within_range":
        low, high = criterion.params.get("min"), criterion.params.get("max")
        if not isinstance(low, (int, float)) or not isinstance(high, (int, float)) or low > high:
            raise ProjectError(f"判据 {criterion.id!r} 的区间不合法: {criterion.params!r}")
    if criterion.form == "every_section_single_point":
        cap = criterion.params.get("max_points")
        if not isinstance(cap, int) or cap < 1:
            raise ProjectError(f"判据 {criterion.id!r} 的 max_points 不合法: {cap!r}")


# ── 证据收集 ────────────────────────────────────────────────────────────────
_MAX_TEXT_BYTES = 400_000


def collect_evidence(
    project: Project,
    task: TaskRecord,
    *,
    max_text_bytes: int = _MAX_TEXT_BYTES,
) -> dict[str, Any]:
    """把一件活的产物收成一份**可复算的证据**（路径、大小、正文、汇报里声明的读数）。"""

    rows: list[dict[str, Any]] = []
    texts: dict[str, str] = {}
    for artifact in project.artifacts:
        if artifact.task_id != task.id:
            continue
        path = Path(artifact.path) if artifact.path else None
        exists = bool(path) and path.is_file()
        size = path.stat().st_size if exists and path is not None else 0
        rows.append(
            {
                "id": artifact.id,
                "path": artifact.path,
                "kind": artifact.kind,
                "sha256": artifact.sha256,
                "exists": exists,
                "bytes": size,
            }
        )
        if exists and path is not None and size <= max_text_bytes:
            try:
                texts[artifact.id] = path.read_text(encoding="utf-8", errors="replace")
            except OSError:  # pragma: no cover - 读不到就当没有正文
                pass
    declared = dict((task.report or {}).get("evidence") or {})
    return {"artifacts": rows, "texts": texts, "declared": declared}


# ── 判定形态 ────────────────────────────────────────────────────────────────
_HEADING = re.compile(r"^#{1,6}\s")
_POINT = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\S")
_DURATION = re.compile(r"时长\s*[：:]\s*(\d+(?:\.\d+)?)\s*分钟|(\d+(?:\.\d+)?)\s*分钟")


def _split_sections(text: str) -> list[str]:
    lines = text.splitlines()
    if any(_HEADING.match(line) for line in lines):
        sections: list[str] = []
        current: list[str] = []
        for line in lines:
            if _HEADING.match(line):
                if current:
                    sections.append("\n".join(current))
                current = [line]
            else:
                current.append(line)
        if current:
            sections.append("\n".join(current))
        return sections
    # 没有标题就当空行分段的段落（小抄 / 纯文本产物）
    return [chunk for chunk in re.split(r"\n\s*\n", text) if chunk.strip()]


def _form_every_section_single_point(criterion: Criterion, evidence: dict[str, Any]) -> dict[str, Any]:
    cap = int(criterion.params["max_points"])
    worst, sections, offending = 0, 0, []
    for artifact_id, text in evidence["texts"].items():
        for index, section in enumerate(_split_sections(text)):
            sections += 1
            points = sum(1 for line in section.splitlines() if _POINT.match(line))
            worst = max(worst, points)
            if points > cap:
                offending.append({"artifact": artifact_id, "section": index + 1, "points": points})
    reading = {"sections": sections, "max_points": worst, "cap": cap, "offending": offending}
    return {"passed": sections > 0 and worst <= cap, "reading": reading}


def _form_duration_within_range(criterion: Criterion, evidence: dict[str, Any]) -> dict[str, Any]:
    low, high = criterion.params["min"], criterion.params["max"]
    minutes = evidence["declared"].get("duration_minutes")
    if not isinstance(minutes, (int, float)):
        minutes = None
        for text in evidence["texts"].values():
            match = _DURATION.search(text)
            if match:
                minutes = float(match.group(1) or match.group(2))
                break
    reading = {"minutes": minutes, "min": low, "max": high}
    return {"passed": minutes is not None and low <= minutes <= high, "reading": reading}


def _form_artifact_present(criterion: Criterion, evidence: dict[str, Any]) -> dict[str, Any]:
    want = int(criterion.params.get("min_count", 1))
    kind = str(criterion.params.get("kind", "") or "")
    rows = [row for row in evidence["artifacts"] if not kind or str(row["kind"]).startswith(kind)]
    reading = {"artifacts": len(rows), "min_count": want}
    return {"passed": len(rows) >= want, "reading": reading}


def _form_no_placeholder_markers(criterion: Criterion, evidence: dict[str, Any]) -> dict[str, Any]:
    markers = [str(m) for m in criterion.params.get("markers", [])]
    found: list[str] = []
    for artifact_id, text in evidence["texts"].items():
        for marker in markers:
            if marker in text:
                found.append(f"{artifact_id}:{marker}")
    reading = {"hits": len(found), "found": found, "markers": markers}
    return {"passed": not found, "reading": reading}


def _form_files_nonempty(criterion: Criterion, evidence: dict[str, Any]) -> dict[str, Any]:
    floor = int(criterion.params.get("min_bytes", 1))
    rows = evidence["artifacts"]
    smallest = min((int(row["bytes"]) for row in rows), default=0)
    missing = [row["id"] for row in rows if not row["exists"] or int(row["bytes"]) < floor]
    reading = {"files": len(rows), "smallest_bytes": smallest, "min_bytes": floor, "bad": missing}
    return {"passed": bool(rows) and not missing, "reading": reading}


def _form_sha256_recorded(criterion: Criterion, evidence: dict[str, Any]) -> dict[str, Any]:
    rows = evidence["artifacts"]
    with_hash = [row for row in rows if str(row["sha256"] or "").strip()]
    reading = {"artifacts": len(rows), "with_sha256": len(with_hash)}
    return {"passed": bool(rows) and len(with_hash) == len(rows), "reading": reading}


_FORM_IMPL = {
    "every_section_single_point": _form_every_section_single_point,
    "duration_within_range": _form_duration_within_range,
    "artifact_present": _form_artifact_present,
    "no_placeholder_markers": _form_no_placeholder_markers,
    "files_nonempty": _form_files_nonempty,
    "sha256_recorded": _form_sha256_recorded,
}


def evaluate_criterion(criterion: Criterion, evidence: dict[str, Any]) -> dict[str, Any]:
    """把**一条**判据在证据上算一遍，给出 pass/fail 与读数。"""

    validate_criterion(criterion)
    impl = _FORM_IMPL[criterion.form]
    verdict = impl(criterion, evidence or {"artifacts": [], "texts": {}, "declared": {}})
    return {
        "criterion_id": criterion.id,
        "title": criterion.title,
        "form": criterion.form,
        "passed": bool(verdict["passed"]),
        "reading": dict(verdict["reading"]),
    }


def evaluate(
    criterion_ids: Sequence[str],
    evidence: dict[str, Any],
) -> dict[str, Any]:
    """一串判据一次算完（收活的读数是这一步）。"""

    if not criterion_ids:
        raise ProjectError(
            "没有判据就不许收活——判据库是「能不能自动收活」的分水岭（B5）"
        )
    results = [evaluate_criterion(get_criterion(cid), evidence) for cid in criterion_ids]
    failed = [row["criterion_id"] for row in results if not row["passed"]]
    return {
        "results": results,
        "passed": len(results) - len(failed),
        "failed": failed,
        "all_passed": not failed,
    }


def human_titles(criterion_ids: Iterable[str]) -> list[str]:
    """判据的**人话标题**（进对象的 ``tasks[].criteria``，让不看库的人也能读懂）。"""

    return [get_criterion(cid).title for cid in criterion_ids]

"""**失败分类进产品**（能力主攻表第 7 条 · 第 163 件，2026-09-29）。

**它只解决一件事**：一次"没收成"的失败，**只归进一格**，不再糊成一个数（`reward=0`）。
三格＋一格兜底（**甲的判据先于乙、乙先于丙**；**⛔ 一条失败只能进一格**）：

* **甲 `environment_side`（环境／判据侧）** —— **判据根本没跑起来**（没有可机检判据／依赖拉不到／
  运行时错／读不到产物）。**「环境失败不得被记成判错」**：这一格**先于**丙。
* **乙 `no_artifact`（没落产物）** —— **判据跑了**，但**产物缺失或为空**（登记了却不存在／0 字节）。
  **「没落产物不得被记成环境」**：判据**跑起来了**却报"没产物"，就是乙，不是甲。
* **丙 `judged_wrong`（产物齐但判错）** —— **判据跑了、产物也在**，但**实质断言没过**。
* **未归类 `unclassified`** —— 上面三条都不成立（拿不准就归这里，**如实计数，⛔ 不硬塞**）。

**为什么放在产品侧**（`coworker/projects/`）：这里的记账本来就有"产物（`artifacts`）＋可机检判据
（`criteria_refs` → `criteria.evaluate`）"两样原料，**三格判据只用这两样 ＋ 一条求值是否跑起来**，
不靠猜、不引外部。落点＝`service.review()` 的复查记录（**记账**）与 `playbook.evaluate_task()` 的
收活读数（**审计**）；**⛔ 不碰卡面／任何用户可见文案**（界面冻结）。

**边界（如实）**：本模块**只分类、不修复**；它**不改**任何判据、不替模型拿分；它**不是**"能力门"。
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

#: 甲 —— 环境／判据侧（判据没跑起来）。
ENVIRONMENT_SIDE = "environment_side"
#: 乙 —— 没落产物（判据跑了，产物缺／空）。
NO_ARTIFACT = "no_artifact"
#: 丙 —— 产物齐但判错（判据跑了、产物在，实质断言没过）。
JUDGED_WRONG = "judged_wrong"
#: 兜底 —— 上面三条都不成立（如实计数，不硬塞）。
UNCLASSIFIED = "unclassified"

#: **闭集**（稳定标识；报告与断言都按它点名；⛔ 不许临时发明新词）。
FAILURE_CLASSES: tuple[str, ...] = (
    ENVIRONMENT_SIDE,
    NO_ARTIFACT,
    JUDGED_WRONG,
    UNCLASSIFIED,
)

#: 人话标签（**只进记账字段，不进任何界面文案**）。
LABELS: dict[str, str] = {
    ENVIRONMENT_SIDE: "甲 环境/判据侧",
    NO_ARTIFACT: "乙 没落产物",
    JUDGED_WRONG: "丙 产物齐但判错",
    UNCLASSIFIED: "未归类",
}


def _landed(artifacts: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """真正**落在盘上且非空**的产物（evidence 行＝`collect_evidence` 的那种形状）。"""

    out: list[Mapping[str, Any]] = []
    for row in artifacts or ():
        if not isinstance(row, Mapping):
            continue
        if row.get("exists") and int(row.get("bytes") or 0) > 0:
            out.append(row)
    return out


def classify_failure(
    *,
    artifacts: Sequence[Mapping[str, Any]] = (),
    evaluation: Mapping[str, Any] | None = None,
    evaluation_error: str = "",
    reason: str = "",
) -> dict[str, Any]:
    """**三格 ＋ 兜底**，一次一条失败，**只进一格**。

    * ``artifacts`` —— 这次失败的产物证据行（`{exists, bytes, path, id, ...}`；空＝没有产物行）。
    * ``evaluation`` —— 判据求值结果（`criteria.evaluate` 的形状：`{results, passed, failed, all_passed}`）。
    * ``evaluation_error`` —— **判据侧没跑起来**的原因（求值抛错／没有可机检判据…）；**非空即甲**。
    * ``reason`` —— 复查／收口时人给的那句话（**原样带进 evidence，只作留痕，不作判据**）。

    判定顺序（**必须照这个顺序**，"一条只进一格"就是它）：

    1. `evaluation_error` 非空 ⇒ **甲**（**环境失败不得被记成判错**）；
    2. 没有产物行、或产物行全都不存在／0 字节 ⇒ **乙**（**没落产物不得被记成环境**——
       这一支只有在**判据侧没抛错**（即真的跑起来了）时才可能命中）；
    3. 有落地产物、且 `evaluation` 明说没全过 ⇒ **丙**；
    4. 其余 ⇒ **未归类**。
    """

    landed = _landed(artifacts)
    base: dict[str, Any] = {
        "artifacts_total": len(artifacts or ()),
        "artifacts_landed": len(landed),
        "evaluation_ran": bool(evaluation is not None) and not evaluation_error,
    }

    if evaluation_error:
        return {
            "class": ENVIRONMENT_SIDE,
            "label": LABELS[ENVIRONMENT_SIDE],
            "why": f"判据侧没跑起来：{evaluation_error}",
            "failed_criteria": [],
            **base,
        }

    if not landed:
        return {
            "class": NO_ARTIFACT,
            "label": LABELS[NO_ARTIFACT],
            "why": ("判据跑了，但没有落地的产物（缺失或为空）"
                    if artifacts else "判据跑了，但一条产物都没有"),
            "failed_criteria": [],
            **base,
        }

    failed = [str(c) for c in ((evaluation or {}).get("failed") or [])]
    if evaluation is not None and not evaluation.get("all_passed", True):
        return {
            "class": JUDGED_WRONG,
            "label": LABELS[JUDGED_WRONG],
            "why": f"产物在（{len(landed)} 件），但 {len(failed)} 条判据没过",
            "failed_criteria": failed,
            **base,
        }

    return {
        "class": UNCLASSIFIED,
        "label": LABELS[UNCLASSIFIED],
        "why": "产物在、判据也没报不过——这次失败不在三格之内（如实记，不硬塞）",
        "failed_criteria": failed,
        **base,
    }


def summarize(rows: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """把一串失败记录**按格分开计数**（这就是"不再混成一个数"的那张表）。

    只数闭集里的四格；**未归类照数**（⛔ 不许扔掉，也不许并进别的格）。
    """

    counts = {name: 0 for name in FAILURE_CLASSES}
    for row in rows or ():
        name = str((row or {}).get("class") or "")
        if name in counts:
            counts[name] += 1
    counts["total"] = sum(counts[name] for name in FAILURE_CLASSES)
    return counts


__all__ = [
    "ENVIRONMENT_SIDE",
    "NO_ARTIFACT",
    "JUDGED_WRONG",
    "UNCLASSIFIED",
    "FAILURE_CLASSES",
    "LABELS",
    "classify_failure",
    "summarize",
]

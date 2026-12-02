"""岗位包（role pack）—— 可安装 / 可分发 / 可校验的岗位定义（D1 / 阶段 D 第一单）。

**这一单要解决的事**：B5 里"岗位"只是仓内 :data:`coworker.projects.playbook.ROLE_LIBRARY`
的一条条目（多一个岗位 = 多改一次源码）；D1 把它升级成一个**包**：装进本地岗位库之后，
B5 的"一句需求起项目"照样取用它，而且**读得出这个岗位是从哪个包来的**。岗位能携带，
才谈得上"数字员工长出来"（R22）——员工的第一块砖是**可复用的岗位定义**。

形态（尽量简单、可读、可校验）::

    field-research/              # 一个岗位包 = **一个目录**
      role.json                  # **一份清单**（唯一必需文件；同目录的其它文件原样随包走）
    <state>/role-packs/          # 本地岗位库（安装的目标）
      packs/<id>/                # 装进来的包（原样保留；不覆盖、不改写）
      archived/<id>-<ts>/        # 卸载 = **挪到这里**，不是删（与"归档不删"一致）
      events.jsonl               # 安装 / 列出 / 卸载的事件台账（append-only，seq 1..n）

清单里必须有六样东西（缺一样就拒，逐条见 :func:`validate_role_pack`）：

1. **身份** ``identity``：岗位名 / 一句话职责 / 适用场景；
2. **判断资产槽位** ``judgment_asset_slots``：**只留槽位、不装内容**（R9 红线——槽位里只要
   有内容就拒；而且随时能被 :func:`judgment_slot_reading` 读出来"现在是空的"）；
3. **工具** ``tools``：名字必须是**既有工具面**里的（现算自 B5 岗位库，
   :func:`tool_surface`——不另抄一份名单，也不许发明新名字）；
4. **检查点** ``checkpoints``：人看 / 复查 / 等判据，三种"停一下"；
5. **交付契约** ``deliverable``：产物种类 + **判据库引用**（与 B5 判据库同一口径：
   :func:`coworker.projects.criteria.validate_criterion`，能算出 pass/fail 的读数）；
6. **版本与来源** ``version``（自然语义版本 ``1.0.0``）+ ``source``。

**这一单不做"员工转正"**（D1 只做"岗位可携带"）：包描述的是**岗位**（是槽、不是人），
没有任何字段能表达"某个员工"。包与员工的接续写在 ``docs/role-pack-1.md`` 的"与 D2/D3 的接口"。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from .criteria import CRITERIA, Criterion, validate_criterion
from .models import ROLE_ID_RE, ProjectError, RoleKind
from .store import _atomic_write  # 同一个包、同一套原子写（tmp + fsync + os.replace + 0600）

#: 岗位包**格式**标识。尾巴上的 1 是"能读的形状"的版本；清单里的 ``version`` 才是
#: 这个包自己的语义版本（``1.2.3``）。两件事分开写，是为了将来改形状时能一眼分出老包。
PACK_FORMAT = "kdna-role-pack/1"
MANIFEST_NAME = "role.json"
ROLE_PACKS_DIRNAME = "role-packs"
PACKS_SUBDIR = "packs"
ARCHIVED_SUBDIR = "archived"
EVENTS_NAME = "events.jsonl"

#: 自然语义版本（``1.0.0``）。**不认** "v1"、"1"、"最新" 这类写法——它们既排不了序，
#: 也没法比较，装上去之后"我在跑哪个版本"就成了一句话（D1 负向对照⑤打的就是这条线）。
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")

#: 检查点的三种"停一下"（施工单：**人看 / 复查 / 等判据**）。
CHECKPOINT_STOPS: tuple[str, ...] = ("human", "review", "criteria")


class RolePackError(ProjectError):
    """岗位包不合法。**每一种拒绝都指名字段**——不然"包坏了"没法修。"""


def _text(value: Any) -> str:
    return str(value or "").strip()


def _is_empty(value: Any) -> bool:
    """槽位"还是空的"的判定：``None`` / 空串 / 空表 / 空对象。**其它一律算装了内容**。"""

    return value is None or value == "" or value == [] or value == {}


# ── 既有工具面 ──────────────────────────────────────────────────────────────
def tool_surface() -> tuple[str, ...]:
    """**现算**自 B5 的岗位库（``ROLE_LIBRARY``）——不另抄一份工具名单。

    两份名单就是两份真相：抄一份，装包时认的是抄的那份，而项目里跑的是岗位库那份。
    延期导入 ``playbook`` 是为了避开模块环（``playbook`` 反过来要用本模块的目录）。
    """

    from .playbook import ROLE_LIBRARY

    names = {_text(tool) for role in ROLE_LIBRARY.values() for tool in role.get("tools", [])}
    return tuple(sorted(name for name in names if name))


# ── 判断资产槽位（R9：只留槽位，不装内容） ──────────────────────────────────
def empty_slot(name: str = "judgment_asset", holds: str = "") -> dict[str, Any]:
    """一个**空**的判断资产槽位。``holds`` 写清"这里将来放什么形态的判断资产"。"""

    return {
        "slot": name,
        "filled": None,
        "holds": holds or "将来放这一类判断的 KDNA 判断资产（槽位只留位置，R9）",
    }


def judgment_slot_reading(specs: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """**槽位现在是不是空的**的读数（一包一行，外加总账）。

    这条读数是 R9 红线的一半：另一半是 :func:`validate_role_pack` 的槽位闸门——有人真往里
    塞了内容，包会被当场拒（负向对照③），而不仅仅是"读数不好看"。
    """

    rows: list[dict[str, Any]] = []
    for spec in specs:
        slots = spec.get("judgment_asset_slots") or [spec.get("judgment_asset_slot") or {}]
        for slot in slots:
            if not isinstance(slot, dict):
                continue
            filled = slot.get("filled")
            rows.append(
                {
                    "pack_id": (spec.get("origin") or {}).get("pack_id", "") or spec.get("id", ""),
                    "role_id": spec.get("id", ""),
                    "slot": slot.get("slot", ""),
                    "holds": slot.get("holds", ""),
                    "filled": filled,
                    "empty": _is_empty(filled),
                }
            )
    bad = [row for row in rows if not row["empty"]]
    return {
        "ok": not bad,
        "readonly": True,
        "policy": "R9：判断资产槽位只留位置，不装任何 KDNA 内容",
        "slots": rows,
        "count": len(rows),
        "filled": len(bad),
        "empty": not bad,
    }


# ── 判据（与 B5 判据库同一口径） ────────────────────────────────────────────
def _resolve_criteria(entries: Any, *, where: str) -> list[Criterion]:
    """把清单里的判据写成**判据库里那条**（或一条完整的判据对象）。

    两种写法：判据库 id（``"c-no-placeholder"``，推荐——库里改一次，所有包跟着改）或一条
    完整判据（``{"id", "title", "form", "params"}``，给还没进库的新判据留的路）。两种都会
    过 :func:`~coworker.projects.criteria.validate_criterion`，所以"只有自然语言的判据"
    在两种写法下都进不来。
    """

    if not isinstance(entries, (list, tuple)) or not entries:
        raise RolePackError(
            f"{where} 没写交付判据（deliverable.criteria 为空）——"
            "没有判据的岗位收不了活（B5 判据库同一口径）"
        )
    resolved: list[Criterion] = []
    for entry in entries:
        if isinstance(entry, str):
            criterion = CRITERIA.get(entry.strip())
            if criterion is None:
                raise RolePackError(
                    f"{where} 引用了判据库里没有的判据: {entry!r}（现有：{sorted(CRITERIA)}）"
                )
            resolved.append(criterion)
        elif isinstance(entry, dict):
            resolved.append(
                Criterion(
                    id=_text(entry.get("id")),
                    title=_text(entry.get("title")),
                    form=_text(entry.get("form")),
                    params=dict(entry.get("params") or {}),
                    description=_text(entry.get("description")),
                    pass_meaning=_text(entry.get("pass_meaning")),
                )
            )
        else:
            raise RolePackError(
                f"{where} 的判据只能是判据库 id 或一条完整判据，"
                f"实际是 {type(entry).__name__}"
            )
    return resolved


def manifest_digest(manifest_path: str | Path) -> str:
    """清单字节的 sha256——"这个包装上的到底是什么"的坐标。"""

    return hashlib.sha256(Path(manifest_path).read_bytes()).hexdigest()


def _check_criterion(criterion: Criterion, *, where: str) -> None:
    """判据必须能算出 pass/fail 的读数——**同一个判据库、同一个判定**（B5 的
    :func:`~coworker.projects.criteria.validate_criterion`，不是抄一份出来）。

    它抛的 ``ProjectError`` 在这里收成 :class:`RolePackError`："坏包"只有一个类型名，
    调用方不需要分"包坏了"还是"包里的一条判据坏了"。
    """

    try:
        validate_criterion(criterion)
    except ProjectError as exc:
        raise RolePackError(
            f"{where} 的判据 {criterion.id!r} 没有机检形态: {exc}"
        ) from exc


def find_manifest(path: str | Path) -> Path:
    """接受"一个目录"或"一份 role.json"，都归一成清单文件。"""

    target = Path(path).expanduser()
    if target.is_dir():
        candidate = target / MANIFEST_NAME
        if not candidate.is_file():
            raise RolePackError(f"这个目录里没有 {MANIFEST_NAME}：{target}")
        return candidate
    if target.is_file():
        return target
    raise RolePackError(f"找不到岗位包：{target}")


# ── 清单校验（六样东西 + 四条红线） ─────────────────────────────────────────
def _validate_templates(entries: Any, *, role_id: str, where: str) -> list[dict[str, Any]]:
    """包可以**自带模板**，说明"这个岗位在哪种活里被取用"（可选）。

    带模板的包才可能"装上去就用"：一句需求 → 匹配到这个模板 → 岗位落到计划里。模板沿用 B5
    模板的形状（``id / title / goal_shape / keywords / stages / checkpoints / acceptance``），
    阶段只能引用**本包岗位或内置岗位**——引用一个谁都没有的岗位，正是 B5 负向对照①要打的线。
    """

    if entries in (None, []):
        return []
    if not isinstance(entries, list):
        raise RolePackError(f"{where} 的 templates 必须是列表")
    from .playbook import ROLE_LIBRARY

    out: list[dict[str, Any]] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise RolePackError(f"{where} 的第 {index + 1} 个模板不是对象")
        template_id = _text(entry.get("id"))
        if not ROLE_ID_RE.match(template_id):
            raise RolePackError(f"{where} 的模板 id 不合法: {template_id!r}")
        stages = entry.get("stages")
        if not isinstance(stages, list) or not stages:
            raise RolePackError(f"{where} 的模板 {template_id!r} 没有阶段——计划无从来")
        stages_out: list[dict[str, Any]] = []
        for stage in stages:
            if not isinstance(stage, dict):
                raise RolePackError(f"{where} 的模板 {template_id!r} 里有不是对象的阶段")
            stage_role = _text(stage.get("role"))
            if stage_role != role_id and stage_role not in ROLE_LIBRARY:
                raise RolePackError(
                    f"{where} 的模板 {template_id!r} 引用了既不是本包岗位 {role_id!r}、"
                    f"也不在内置岗位库里的岗位: {stage_role!r}"
                )
            criteria = _resolve_criteria(stage.get("criteria"), where=f"{where}/{template_id}")
            for criterion in criteria:
                _check_criterion(criterion, where=f"{where}/{template_id}")
            stages_out.append(
                {
                    "id": _text(stage.get("id")) or _text(stage.get("title")),
                    "title": _text(stage.get("title")),
                    "role": stage_role,
                    "deliverable": _text(stage.get("deliverable")),
                    "criteria": [criterion.id for criterion in criteria],
                    "criteria_titles": [criterion.title for criterion in criteria],
                }
            )
        out.append(
            {
                "id": template_id,
                "title": _text(entry.get("title")) or template_id,
                "goal_shape": _text(entry.get("goal_shape")),
                "keywords": [str(k) for k in (entry.get("keywords") or [])],
                "stages": stages_out,
                "checkpoints": [str(c) for c in (entry.get("checkpoints") or [])],
                "acceptance": [str(a) for a in (entry.get("acceptance") or [])],
            }
        )
    return out


def validate_role_pack(
    pack: Any,
    *,
    digest: str = "",
    source_path: str = "",
) -> dict[str, Any]:
    """把一份清单**验成**一个岗位（B5 岗位的形状 + D1 的四个坐标）。

    拒绝都指名到字段。四条红线（施工单要求"打坏必须红"）分别是：

    * **交付契约**：没有 ``deliverable``（或没写清交什么）→ 拒（负向对照①）；
    * **判据形态**：判据只有自然语言、算不出 pass/fail → 拒（负向对照②）；
    * **判断资产槽位**：槽位里被塞了内容 → 拒（负向对照③ / R9）；
    * **工具名**：不在既有工具面里 → 拒（负向对照④）；
    * 外加 **版本**：缺版本或不是自然语义版本 → 拒（负向对照⑤）。
    """

    label = source_path or "（内存里的清单）"
    where = f"岗位包 {label}"
    if not isinstance(pack, dict):
        raise RolePackError(f"{where} 不是一份清单（期望一个 JSON 对象）")

    # ① 格式（形状版本）
    declared_format = _text(pack.get("format"))
    if declared_format != PACK_FORMAT:
        raise RolePackError(
            f"{where} 的 format 必须是 {PACK_FORMAT!r}，实际 {declared_format!r}"
            "——形状对不上就不该按这个形状读"
        )

    # ② 身份（岗位名 = id；slug 与项目角色 id 同一套规则，省得装上去再撞模型校验）
    pack_id = _text(pack.get("id"))
    if not ROLE_ID_RE.match(pack_id):
        raise RolePackError(f"{where} 的岗位 id 不合法: {pack_id!r}")
    identity = pack.get("identity")
    if not isinstance(identity, dict):
        raise RolePackError(f"{where} 没写身份（identity：岗位名 / 一句话职责 / 适用场景）")
    title = _text(identity.get("title")) or pack_id
    duty = _text(identity.get("duty"))
    if not duty:
        raise RolePackError(f"{where} 没写一句话职责（identity.duty 为空）")
    scenarios = [str(s).strip() for s in (identity.get("scenarios") or []) if str(s).strip()]
    if not scenarios:
        raise RolePackError(f"{where} 没写适用场景（identity.scenarios 为空）——不知道什么时候该用它")
    domain = _text(pack.get("domain"))
    if not domain:
        raise RolePackError(f"{where} 没写领域（domain 为空）——没有领域就匹配不到常驻员工")
    kind = _text(pack.get("kind")) or RoleKind.SPECIALIST.value
    if kind not in {k.value for k in RoleKind}:
        raise RolePackError(f"{where} 的岗位类型 {kind!r} 不在 {[k.value for k in RoleKind]} 里")

    # ③ 版本（自然语义版本；"v1"/"最新"/空 都不行）
    version = _text(pack.get("version"))
    if not SEMVER_RE.match(version):
        raise RolePackError(
            f"{where} 的 version 必须是自然语义版本（1.0.0 这种），实际 {version!r}"
            "——版本对不上就没法说清「我在跑哪个包」"
        )

    # ④ 来源
    source = pack.get("source")
    if not isinstance(source, dict) or not _text(source.get("kind")) or not _text(source.get("ref")):
        raise RolePackError(f"{where} 没写清来源（source.kind + source.ref）——来路不明的包不许装")

    # ⑤ 交付契约（产物种类 + 判据）：这一条是负向对照①的靶子
    deliverable = pack.get("deliverable")
    if not isinstance(deliverable, dict):
        raise RolePackError(
            f"{where} 缺交付契约（deliverable）——没有交付契约的包装上去也不知道要交什么"
        )
    contract = _text(deliverable.get("contract"))
    if not contract:
        raise RolePackError(f"{where} 的交付契约没写清交什么（deliverable.contract 为空）")
    deliverable_kind = _text(deliverable.get("kind"))
    if not deliverable_kind:
        raise RolePackError(f"{where} 的交付契约没写产物种类（deliverable.kind 为空）")
    # 判据必须有机检形态：这一条是负向对照②的靶子
    criteria = _resolve_criteria(deliverable.get("criteria"), where=where)
    for criterion in criteria:
        _check_criterion(criterion, where=where)

    # ⑥ 工具名必须与既有工具面同名：这一条是负向对照④的靶子
    surface = tool_surface()
    tools = [_text(tool) for tool in (pack.get("tools") or []) if _text(tool)]
    if not tools:
        raise RolePackError(f"{where} 没写工具（tools 为空）——不知道这个岗位用什么干活")
    unknown_tools = [tool for tool in tools if tool not in surface]
    if unknown_tools:
        raise RolePackError(
            f"{where} 用了既有工具面里没有的工具 {unknown_tools}——"
            f"工具名必须与既有工具面同名（现有：{list(surface)}）"
        )

    # ⑦ 检查点（人看 / 复查 / 等判据）
    checkpoints = pack.get("checkpoints")
    if not isinstance(checkpoints, list) or not checkpoints:
        raise RolePackError(f"{where} 没写检查点（checkpoints 为空）——不知道在哪儿停一下")
    checkpoints_out: list[dict[str, Any]] = []
    for entry in checkpoints:
        if not isinstance(entry, dict) or not _text(entry.get("name")):
            raise RolePackError(f"{where} 的检查点必须写成对象（name / stop / why）")
        stop = _text(entry.get("stop"))
        if stop not in CHECKPOINT_STOPS:
            raise RolePackError(
                f"{where} 的检查点 {entry.get('name')!r} 的停靠点 {stop!r} 不在 "
                f"{list(CHECKPOINT_STOPS)} 里（人看 / 复查 / 等判据）"
            )
        if not _text(entry.get("why")):
            raise RolePackError(f"{where} 的检查点 {entry.get('name')!r} 没写为什么要停（why 为空）")
        checkpoints_out.append(
            {"name": _text(entry.get("name")), "stop": stop, "why": _text(entry.get("why"))}
        )

    # ⑧ 判断资产槽位：**只留槽位、不装内容**（R9）。这一条是负向对照③的靶子
    slots = pack.get("judgment_asset_slots")
    if not isinstance(slots, list) or not slots:
        raise RolePackError(
            f"{where} 没留判断资产槽位（judgment_asset_slots 为空）——"
            "将来判断资产要挂在哪里就说不清了"
        )
    slots_out: list[dict[str, Any]] = []
    for entry in slots:
        if not isinstance(entry, dict) or not _text(entry.get("slot")):
            raise RolePackError(f"{where} 的槽位必须写成对象（slot / filled / holds）")
        if not _is_empty(entry.get("filled")):
            raise RolePackError(
                f"{where} 的判断资产槽位 {entry.get('slot')!r} 里被装进了内容"
                "（R9 红线：槽位只留位置，不装任何 KDNA 内容）"
            )
        if not _text(entry.get("holds")):
            raise RolePackError(
                f"{where} 的槽位 {entry.get('slot')!r} 没写清将来放什么形态的判断资产"
                "（holds 为空）"
            )
        slots_out.append(
            {"slot": _text(entry.get("slot")), "filled": None, "holds": _text(entry.get("holds"))}
        )

    templates = _validate_templates(pack.get("templates"), role_id=pack_id, where=where)

    return {
        "id": pack_id,
        "title": title,
        "domain": domain,
        "kind": kind,
        "criteria_titles": [criterion.title for criterion in criteria],
        # B5 岗位的形状（``_role_specs`` / ``apply`` 直接吃它）
        "responsibilities": [duty, *scenarios],
        "tools": tools,
        "checkpoints": [entry["name"] for entry in checkpoints_out],
        "checkpoint_specs": checkpoints_out,
        "deliverable": {
            "kind": deliverable_kind,
            "path_hint": _text(deliverable.get("path_hint")),
            "contract": contract,
            "criteria": [criterion.id for criterion in criteria],
        },
        "criteria": [criterion.id for criterion in criteria],
        # D1 的坐标
        "identity": {"title": title, "duty": duty, "scenarios": scenarios},
        "judgment_asset_slot": dict(slots_out[0]),
        "judgment_asset_slots": slots_out,
        "templates": templates,
        "origin": {
            "kind": "pack",
            "pack_id": pack_id,
            "version": version,
            "format": declared_format,
            "manifest_sha256": digest,
            "path": source_path,
            "source": {"kind": _text(source.get("kind")), "ref": _text(source.get("ref")),
                       "note": _text(source.get("note"))},
        },
    }


def load_role_pack(path: str | Path, *, digest: str = "") -> dict[str, Any]:
    """从一个目录（或一份 ``role.json``）读出并校验一个岗位包。"""

    manifest = find_manifest(path)
    try:
        raw = manifest.read_bytes()
        pack = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RolePackError(
            f"岗位包清单不是一份 JSON：{manifest}（{exc.__class__.__name__}）"
        ) from exc
    except OSError as exc:
        raise RolePackError(f"岗位包清单读不出来：{manifest}（{exc.__class__.__name__}）") from exc
    return validate_role_pack(
        pack,
        digest=digest or hashlib.sha256(raw).hexdigest(),
        source_path=str(manifest),
    )


# ── 本地岗位库（安装 / 列出 / 卸载） ────────────────────────────────────────
class RolePackStore:
    """本地岗位库：``<state>/role-packs/``。

    **安装** = 把包原样放进 ``packs/<id>/``；**卸载** = 挪进 ``archived/<id>-<ts>/``
    （**不删**——与项目/员工的"归档不删"同一条规矩，审计要能回头看当时装的是什么）。
    三个动作都往 ``events.jsonl`` 追加一行（``seq`` 从 1 连续递增，可回放）。

    **留痕用的台账形态是仓里既有的那一种**（``state_owner.py`` 的 ``owner_lifecycle.jsonl``、
    ``skills/ledger.py`` 的 ``skills-ledger.jsonl``）：append-only 的 JSONL，一行一个事件，
    没有第二套总线、没有数据库。**不覆盖**已装的包：换版本先卸载（归档）再装。
    """

    def __init__(self, root: Optional[str | Path] = None) -> None:
        if root is None:
            from ..secrets import state_dir

            root = state_dir() / ROLE_PACKS_DIRNAME
        self.root = Path(root)
        self.packs_dir = self.root / PACKS_SUBDIR
        self.archive_dir = self.root / ARCHIVED_SUBDIR
        self.events_path = self.root / EVENTS_NAME
        self._lock = threading.RLock()

    # -- 台账 ---------------------------------------------------------------
    def events(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        try:
            text = self.events_path.read_text(encoding="utf-8")
        except (FileNotFoundError, OSError):
            return rows
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                rows.append(row)
        return rows

    def events_intact(self) -> bool:
        """``seq`` 是不是 1..n 连续（"可回放"的前提；跳号说明被人改过）。"""

        seqs = [row.get("seq") for row in self.events()]
        return seqs == list(range(1, len(seqs) + 1))

    def _append_event(self, **row: Any) -> dict[str, Any]:
        with self._lock:
            entry = {"seq": len(self.events()) + 1, "at": time.time(), **row}
            self.events_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.events_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False, allow_nan=False) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(self.events_path, 0o600)
            return entry

    # -- 读 ----------------------------------------------------------------
    def installed_ids(self) -> list[str]:
        if not self.packs_dir.is_dir():
            return []
        return sorted(path.name for path in self.packs_dir.iterdir() if path.is_dir())

    def scan(self, *, include_archived: bool = False) -> list[dict[str, Any]]:
        """**纯读**：列出本地岗位库里的包（含坏包与已归档的）。不写任何状态。

        坏包不会被藏起来（``ok: false`` + 具体问题），但也**不会**被当成本事拿去用——
        目录解析（:meth:`RolePackCatalog.roles`）只认 ``ok`` 的包，坏包等于"这个岗位不在"。
        """

        rows: list[dict[str, Any]] = []
        for pack_id in self.installed_ids():
            rows.append(self._row(self.packs_dir / pack_id, installed=True))
        if include_archived and self.archive_dir.is_dir():
            for path in sorted(self.archive_dir.iterdir()):
                if path.is_dir():
                    rows.append(self._row(path, installed=False))
        return rows

    @staticmethod
    def _row(pack_dir: Path, *, installed: bool) -> dict[str, Any]:
        manifest = pack_dir / MANIFEST_NAME
        row: dict[str, Any] = {
            "id": pack_dir.name,
            "installed": installed,
            "path": str(pack_dir),
            "ok": False,
            "problems": [],
        }
        if not manifest.is_file():
            row["problems"] = [f"没有清单 {MANIFEST_NAME}"]
            return row
        try:
            spec = load_role_pack(pack_dir)
        except RolePackError as exc:
            row["problems"] = [str(exc)]
            return row
        row.update(
            {
                "ok": True,
                "id": spec["id"],
                "title": spec["title"],
                "version": spec["origin"]["version"],
                "domain": spec["domain"],
                "kind": spec["kind"],
                "tools": list(spec["tools"]),
                "checkpoints": list(spec["checkpoint_specs"]),
                "deliverable": dict(spec["deliverable"]),
                "slots": list(spec["judgment_asset_slots"]),
                "templates": [t["id"] for t in spec["templates"]],
                "manifest_sha256": spec["origin"]["manifest_sha256"],
                "spec": spec,
            }
        )
        return row

    def spec(self, pack_id: str) -> Optional[dict[str, Any]]:
        """读**已装**（未归档）的包并校验；读不出来就返回 ``None``（坏包 = 不在）。"""

        path = self.packs_dir / pack_id
        if not path.is_dir():
            return None
        try:
            return load_role_pack(path)
        except RolePackError:
            return None

    def list(self, *, include_archived: bool = False, actor: str = "user") -> list[dict[str, Any]]:
        """"可列出"：**读**一次本地岗位库，并在台账上留一行（谁、什么时候、列出几条）。"""

        rows = self.scan(include_archived=include_archived)
        self._append_event(
            action="listed",
            actor=actor,
            packs=[row["id"] for row in rows],
            installed=sum(1 for row in rows if row["installed"]),
            archived=sum(1 for row in rows if not row["installed"]),
            include_archived=bool(include_archived),
        )
        return rows

    # -- 写 ----------------------------------------------------------------
    def install(self, source: str | Path, *, actor: str = "user", reason: str = "") -> dict[str, Any]:
        """"可安装"：把一个包原样放进本地岗位库。

        装之前先过一次 :func:`validate_role_pack`（红线在**装的时候**就把住，不等用的时候），
        再拒一次"覆盖内置岗位"与"重装同一个 id"——本地库里同一个岗位只能有一个包。
        """

        from .playbook import ROLE_LIBRARY, TEMPLATES

        manifest = find_manifest(source)
        digest = manifest_digest(manifest)
        spec = load_role_pack(source, digest=digest)
        pack_id = spec["id"]
        if pack_id in ROLE_LIBRARY:
            raise RolePackError(
                f"岗位包 {pack_id!r} 撞了内置岗位库里的同名岗位——"
                "内置岗位由 playbook.ROLE_LIBRARY 负责，包不许覆盖它"
            )
        for template in spec["templates"]:
            if template["id"] in TEMPLATES:
                raise RolePackError(
                    f"岗位包 {pack_id!r} 带的模板 {template['id']!r} 撞了内置模板库里的同名模板"
                )
        with self._lock:
            dest = self.packs_dir / pack_id
            if dest.exists():
                raise RolePackError(
                    f"本地岗位库里已经有这个岗位包了: {pack_id}——"
                    "换版本请先卸载（卸载=归档，不删），包不许互相覆盖"
                )
            root = manifest.parent
            dest.parent.mkdir(parents=True, exist_ok=True)
            if root.is_dir():
                shutil.copytree(root, dest)          # 整个目录随包走（清单 + 同目录的资源）
            else:                                    # 源是一份单独的 role.json
                dest.mkdir(parents=True, exist_ok=True)
                _atomic_write(dest / MANIFEST_NAME, manifest.read_text(encoding="utf-8"))
            event = self._append_event(
                action="install",
                actor=actor,
                pack_id=pack_id,
                version=spec["origin"]["version"],
                manifest_sha256=digest,
                installed_to=str(dest),
                reason=reason,
            )
        return {"action": "install", "pack_id": pack_id, "version": spec["origin"]["version"],
                "manifest_sha256": digest, "installed_to": str(dest), "event": event, "spec": spec}

    def archive(self, pack_id: str, *, actor: str = "user", reason: str = "") -> dict[str, Any]:
        """"可卸载"：把包挪进 ``archived/``——**归档不抹掉**，字节还在，台账留一行。"""

        with self._lock:
            src = self.packs_dir / pack_id
            if not src.is_dir():
                raise RolePackError(f"本地岗位库里没有这个岗位包: {pack_id}")
            spec = load_role_pack(src)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            dest = self.archive_dir / f"{pack_id}-{stamp}"
            suffix = 1
            while dest.exists():
                suffix += 1
                dest = self.archive_dir / f"{pack_id}-{stamp}-{suffix}"
            self.archive_dir.mkdir(parents=True, exist_ok=True)
            files = sorted(
                str(path.relative_to(src)) for path in src.rglob("*") if path.is_file()
            )
            shutil.move(str(src), str(dest))
            event = self._append_event(
                action="uninstall",
                actor=actor,
                pack_id=pack_id,
                version=spec["origin"]["version"],
                manifest_sha256=spec["origin"]["manifest_sha256"],
                archived_to=str(dest),
                files_kept=files,
                reason=reason,
            )
        return {"action": "uninstall", "pack_id": pack_id, "version": spec["origin"]["version"],
                "archived_to": str(dest), "files_kept": files, "event": event}


# ── 目录：内置岗位库 ∪ 已装岗位包 ───────────────────────────────────────────
def builtin_spec(role_id: str) -> Optional[dict[str, Any]]:
    """把 B5 岗位库里的一条读成**同一个形状**的岗位（``origin.kind = "builtin"``）。

    "同一个形状"是这一层的全部价值：B5 的流程不用知道岗位是内置的还是包里的，
    而 :meth:`RolePackCatalog.role_origin` 随时能说清它是哪一种。
    """

    from .playbook import ROLE_LIBRARY

    source = ROLE_LIBRARY.get(role_id)
    if source is None:
        return None
    return {
        "id": role_id,
        "title": source.get("title", role_id),
        "domain": source.get("domain", ""),
        "kind": source.get("kind", RoleKind.SPECIALIST.value),
        "responsibilities": list(source.get("responsibilities", [])),
        "tools": list(source.get("tools", [])),
        "checkpoints": list(source.get("checkpoints", [])),
        "checkpoint_specs": [],
        "deliverable": dict(source.get("deliverable", {})),
        "criteria": list(source.get("criteria", [])),
        "judgment_asset_slot": dict(source.get("judgment_asset_slot", {})),
        "judgment_asset_slots": [dict(source.get("judgment_asset_slot", {}))],
        "templates": [],
        "origin": {"kind": "builtin", "role_id": role_id},
    }


class RolePackCatalog:
    """**一个解析口**：内置岗位库 ∪ 已安装的岗位包（含包自带的模板）。

    B5 的流程（``draft`` / ``apply``）只跟这一层打交道；它回答两件事：

    1. 现在能取到哪些**岗位**与**模板**（内置 + 已装包）；
    2. 某个岗位**从哪来**（``origin.kind`` = ``builtin`` 还是 ``pack``，包里还带
       ``version`` / ``manifest_sha256`` / ``source``）。

    **坏包等于不在**：清单被改坏（例如有人往判断资产槽位里塞了内容）的包不会进目录，
    于是"这个岗位"当场消失，而不是带病上阵。
    """

    def __init__(self, store: Optional[RolePackStore] = None) -> None:
        self.store = store if store is not None else RolePackStore()

    # -- 包 ----------------------------------------------------------------
    def installed(self) -> list[dict[str, Any]]:
        return [row["spec"] for row in self.store.scan() if row.get("ok")]

    def broken(self) -> list[dict[str, Any]]:
        return [row for row in self.store.scan() if not row.get("ok")]

    # -- 岗位 --------------------------------------------------------------
    def roles(self) -> dict[str, dict[str, Any]]:
        from .playbook import ROLE_LIBRARY

        table: dict[str, dict[str, Any]] = {}
        for role_id in sorted(ROLE_LIBRARY):
            spec = builtin_spec(role_id)
            if spec is not None:
                table[role_id] = spec
        for spec in self.installed():
            table[spec["id"]] = spec
        return table

    def role(self, role_id: str) -> Optional[dict[str, Any]]:
        return self.roles().get(role_id)

    def role_origin(self, role_id: str) -> dict[str, Any]:
        spec = self.role(role_id)
        if spec is None:
            return {"kind": "unknown", "role_id": role_id}
        return dict(spec.get("origin") or {})

    # -- 模板 --------------------------------------------------------------
    def templates(self) -> dict[str, dict[str, Any]]:
        from .playbook import TEMPLATES

        table: dict[str, dict[str, Any]] = {key: dict(TEMPLATES[key]) for key in TEMPLATES}
        for spec in self.installed():
            for template in spec["templates"]:
                table[template["id"]] = {
                    **template,
                    "role_pack": spec["id"],
                    "role_pack_version": spec["origin"]["version"],
                }
        return table

    def template(self, template_id: str) -> dict[str, Any]:
        """取一个模板并**当场校验它站得住**（岗位在目录里、判据都在判据库里）。

        模板来自岗位包的那条路：阶段只能引用**目录里已有的岗位**（本包岗位 + 内置岗位），
        判据必须能算出 pass/fail——与 B5 的 :func:`~coworker.projects.playbook.resolve_template`
        同一口径。内置模板原样交给它自己那条路，避免两份校验各说各话。
        """

        from .playbook import TEMPLATES, resolve_template

        if template_id in TEMPLATES:
            return resolve_template(template_id)
        table = self.templates()
        template = table.get(template_id)
        if template is None:
            raise ProjectError(f"模板库里没有这个模板: {template_id!r}")
        roles = self.roles()
        stages = template.get("stages") or []
        if not stages:
            raise ProjectError(f"模板 {template_id!r} 没有阶段——计划无从来")
        for stage in stages:
            if stage["role"] not in roles:
                raise ProjectError(
                    f"模板 {template_id!r} 的岗位 {stage['role']!r} 不在岗位库里——"
                    "缺岗位的模板必须被拒（B5 负向对照①）"
                )
            for criterion_id in stage.get("criteria") or []:
                criterion = CRITERIA.get(criterion_id)
                if criterion is None:
                    raise ProjectError(f"判据库里没有这条判据: {criterion_id!r}")
                _check_criterion(criterion, where=f"模板 {template_id!r}")
        return template

    def match_template(self, requirement: str, *, template_id: str = "") -> dict[str, Any]:
        from .playbook import match_template

        return match_template(requirement, template_id=template_id, templates=self.templates())

    # -- 读数 --------------------------------------------------------------
    def judgment_slots(self) -> dict[str, Any]:
        """判断资产槽位的读数：**已装包**的槽位现在是空的吗（R9）。"""

        reading = judgment_slot_reading([spec for spec in self.installed()])
        reading["packs"] = [spec["id"] for spec in self.installed()]
        reading["broken_packs"] = [row["id"] for row in self.broken()]
        return reading

    def library(self) -> dict[str, Any]:
        """目录的一览（给 CLI / 证据脚本读面用）：岗位 / 模板 / 工具面 / 槽位。"""

        roles = self.roles()
        return {
            "roles": [roles[key] for key in sorted(roles)],
            "templates": [self.templates()[key] for key in sorted(self.templates())],
            "tool_surface": list(tool_surface()),
            "packs": [spec["origin"] for spec in self.installed()],
            "judgment_slots": self.judgment_slots(),
        }


def install_role_pack(source: str | Path, *, store: Optional[RolePackStore] = None,
                      actor: str = "user", reason: str = "") -> dict[str, Any]:
    """一条命令形态：装一个岗位包（``python -m coworker.projects role-pack-install``）。"""

    return (store or RolePackStore()).install(source, actor=actor, reason=reason)


def list_role_packs(*, store: Optional[RolePackStore] = None, include_archived: bool = False,
                    actor: str = "user") -> list[dict[str, Any]]:
    return (store or RolePackStore()).list(include_archived=include_archived, actor=actor)


def archive_role_pack(pack_id: str, *, store: Optional[RolePackStore] = None,
                      actor: str = "user", reason: str = "") -> dict[str, Any]:
    return (store or RolePackStore()).archive(pack_id, actor=actor, reason=reason)

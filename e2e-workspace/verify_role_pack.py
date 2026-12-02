"""D1 端到端证据 —— **岗位包格式**（可安装 / 可列出 / 可卸载 / 装上去就能被项目取用）。

判据（施工单原文）：

1. **岗位包 = 一个目录 + 一份清单**：身份 / 判断资产槽位 / 工具 / 检查点 / 交付契约 / 版本 + 来源；
2. **可安装 / 可列出 / 可卸载**（卸载=**归档而不是抹掉**），三个动作走**既有台账形态**留痕；
3. **装上去就能用**：装一个包 → 用 B5 的"一句需求"起项目 → 该项目**真的用上了包里的岗位**
   （读数要能证明岗位来自包、不是内置库）；
4. **槽位是空的、且被盯着**：给一条"当前为空"的读数 + 一条"往里塞内容就红"的判据（R9）；
5. **与员工的关系**写在 ``docs/role-pack-1.md``：本单不做"员工转正"，只做"岗位可携带"。

本脚本给上面四样**原始读数**，并跑 **6 条负向对照**（打坏 → 必红 → **按字节还原** + sha256 前后值）。

跑：``COWORKER_STATE_DIR=$(mktemp -d) python e2e-workspace/verify_role_pack.py``；
退出码 0 = 每一行都是 PASS。它**不开端口、不读凭据、不碰 ``~/.kdnawork``**：状态全在
``COWORKER_STATE_DIR`` 的临时目录（本脚本自己也把它设成一个临时目录）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO / "kdna-work"))

_STATE = tempfile.mkdtemp(prefix="kdna-d1-rolepack-")
os.environ["COWORKER_STATE_DIR"] = _STATE

from coworker.projects import (  # noqa: E402
    CreatedBy,
    PACK_FORMAT,
    PlaybookService,
    ProjectError,
    ProjectService,
    ProjectStore,
    ROLE_LIBRARY,
    RolePackCatalog,
    RolePackError,
    RolePackStore,
    judgment_slot_reading,
    tool_surface,
    validate_role_pack,
)
from coworker.projects.plans import PlanStore  # noqa: E402

_ROLEPACK_PATH = _REPO / "kdna-work" / "coworker" / "projects" / "rolepack.py"
_SHIPPED_PACK = _REPO / "kdna-work" / "coworker" / "data" / "role-packs" / "field-research"
_B1_PROBE = _REPO / "e2e-workspace" / "verify_project_object_model.py"
_B16_PROBE = _REPO / "e2e-workspace" / "verify_resident_matching.py"
_B4_PROBE = _REPO / "e2e-workspace" / "verify_project_messages_review.py"

#: 负向对照①的锚点：交付契约（产物种类 + 交什么）必须在清单里。
_CONTRACT_GATE = '''    deliverable = pack.get("deliverable")
    if not isinstance(deliverable, dict):
        raise RolePackError(
            f"{where} 缺交付契约（deliverable）——没有交付契约的包装上去也不知道要交什么"
        )
    contract = _text(deliverable.get("contract"))
    if not contract:
        raise RolePackError(f"{where} 的交付契约没写清交什么（deliverable.contract 为空）")'''
_CONTRACT_BYPASS = '''    deliverable = pack.get("deliverable") or {}
    contract = _text(deliverable.get("contract"))
    if False:  # D1 负向对照①：交付契约闸门被拆掉
        raise RolePackError("缺交付契约")'''

#: 负向对照②的锚点：判据必须有机检形态（与 B5 判据库同一口径）。
_CRITERIA_GATE = '''    criteria = _resolve_criteria(deliverable.get("criteria"), where=where)
    for criterion in criteria:
        _check_criterion(criterion, where=where)'''
_CRITERIA_BYPASS = '''    criteria = _resolve_criteria(deliverable.get("criteria"), where=where)
    for criterion in criteria:
        pass  # D1 负向对照②：判据形态闸门被拆掉'''

#: 负向对照③的锚点：判断资产槽位只留槽位、不装内容（R9 红线）。
_SLOT_GATE = '''        if not _is_empty(entry.get("filled")):
            raise RolePackError(
                f"{where} 的判断资产槽位 {entry.get('slot')!r} 里被装进了内容"
                "（R9 红线：槽位只留位置，不装任何 KDNA 内容）"
            )'''
_SLOT_BYPASS = '''        if False:  # D1 负向对照③：槽位闸门被拆掉（允许往里装内容）
            raise RolePackError("槽位里不许装内容（R9）")'''

#: 负向对照④的锚点：工具名必须与既有工具面同名。
_TOOL_GATE = '''    unknown_tools = [tool for tool in tools if tool not in surface]
    if unknown_tools:
        raise RolePackError(
            f"{where} 用了既有工具面里没有的工具 {unknown_tools}——"
            f"工具名必须与既有工具面同名（现有：{list(surface)}）"
        )'''
_TOOL_BYPASS = '''    unknown_tools: list[str] = []
    if False:  # D1 负向对照④：工具面闸门被拆掉
        raise RolePackError("工具名必须与既有工具面同名")'''

#: 负向对照⑤的锚点：版本必须是自然语义版本。
_VERSION_GATE = '''    version = _text(pack.get("version"))
    if not SEMVER_RE.match(version):
        raise RolePackError(
            f"{where} 的 version 必须是自然语义版本（1.0.0 这种），实际 {version!r}"
            "——版本对不上就没法说清「我在跑哪个包」"
        )'''
_VERSION_BYPASS = '''    version = _text(pack.get("version"))
    if False:  # D1 负向对照⑤：版本闸门被拆掉
        raise RolePackError("版本必须是自然语义版本")'''

#: 负向对照⑥的锚点：清单格式标识必须对得上。
_FORMAT_GATE = '''    declared_format = _text(pack.get("format"))
    if declared_format != PACK_FORMAT:
        raise RolePackError(
            f"{where} 的 format 必须是 {PACK_FORMAT!r}，实际 {declared_format!r}"
            "——形状对不上就不该按这个形状读"
        )'''
_FORMAT_BYPASS = '''    declared_format = _text(pack.get("format"))
    if False:  # D1 负向对照⑥：格式闸门被拆掉
        raise RolePackError("format 不对")'''

_REPORT: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _REPORT.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f" — {detail}" if detail else ""))


def _banner(text: str) -> None:
    print(f"\n──── {text} ────")


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# ── 探针里的清单（一份好的 + 五份"打坏一个地方"的） ─────────────────────────
def _base_pack() -> dict:
    """探针用的**合格**清单（与随仓发的示例包同形，但短、只为一个岗位）。"""

    return {
        "format": PACK_FORMAT,
        "id": "probe-field",
        "version": "1.2.3",
        "source": {"kind": "probe", "ref": "e2e-workspace/verify_role_pack.py"},
        "identity": {"title": "探针岗位", "duty": "把探针跑一遍", "scenarios": ["探针"]},
        "domain": "调研",
        "kind": "specialist",
        "tools": ["问题清单"],
        "checkpoints": [{"name": "探针停一下", "stop": "review", "why": "要另一个人看一眼"}],
        "judgment_asset_slots": [{"slot": "judgment_asset", "filled": None, "holds": "将来放判断资产"}],
        "deliverable": {
            "kind": "探针笔记",
            "path_hint": "探针/笔记.md",
            "contract": "有出处、不留占位",
            "criteria": ["c-no-placeholder"],
        },
    }


def _variant(**changes) -> dict:
    """在合格清单上**只改一处**——一条负向对照只打一个靶子。"""

    pack = json.loads(json.dumps(_base_pack()))
    for key, value in changes.items():
        if key == "deliverable":
            pack["deliverable"] = {**pack["deliverable"], **value}
        elif key == "slot_filled":
            pack["judgment_asset_slots"][0]["filled"] = value
        else:
            pack[key] = value
    return pack


def _refused(pack: dict) -> bool:
    try:
        validate_role_pack(pack, source_path="probe")
    except RolePackError:
        return True
    return False


def run_probe() -> dict:
    """六条红线各自的读数 + 槽位读数。负向对照在**全新解释器**里重跑它。"""

    good = validate_role_pack(_base_pack(), source_path="probe")
    return {
        # 合格的包必须**装得进去**（不然负向对照"变红"就没有意义）
        "good_refused": _refused(_base_pack()),
        # ① 缺交付契约（只删 contract）
        "missing_contract_refused": _refused(_variant(deliverable={"contract": ""})),
        # ② 判据只有自然语言、无机检形态
        "formless_criteria_refused": _refused(
            _variant(deliverable={"criteria": [
                {"id": "c-wish", "title": "看着顺眼一点", "form": "", "params": {}},
            ]})
        ),
        # ③ 判断资产槽位里被塞了内容（R9 红线）
        "slot_content_refused": _refused(
            _variant(slot_filled={"content": "这里塞了一份判断资产"})
        ),
        # ④ 工具名不在既有工具面里
        "unknown_tool_refused": _refused(_variant(tools=["量子画笔"])),
        # ⑤ 包版本缺
        "bad_version_refused": _refused(_variant(version="")),
        # ⑥ 清单格式不符
        "bad_format_refused": _refused(_variant(format="kdna-role-pack/2")),
        # 槽位读数（好包 = 空）
        "good_slots": judgment_slot_reading([good]),
        "good_slot_count": len(good["judgment_asset_slots"]),
        "criteria_refs": list(good["criteria"]),
    }


def _run_frozen_probe() -> dict:
    state = tempfile.mkdtemp(prefix="kdna-d1-frozen-")
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--probe-json"],
        capture_output=True, text=True,
        env={**os.environ, "COWORKER_STATE_DIR": state},
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"冻结子进程跑探针失败（exit {proc.returncode}）：\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _service(root: str | Path = "") -> PlaybookService:
    base = Path(root or tempfile.mkdtemp(prefix="kdna-d1-probe-"))
    store = RolePackStore(base / "role-packs")
    return PlaybookService(
        ProjectService(ProjectStore(base / "projects"), None, owner="owner"),
        PlanStore(base / "plans"),
        RolePackCatalog(store),
    )


def negative_control(path: Path, label: str, anchor: str, broken: str, assertion, baseline: dict) -> None:
    """把一个红线按字节打坏 → 断言必须**变红** → 按字节还原 → sha256 前后一致。"""

    original = path.read_bytes()
    before = hashlib.sha256(original).hexdigest()
    text = original.decode("utf-8")
    if anchor not in text:
        raise SystemExit(f"负向对照「{label}」在 {path.name} 里找不到判据原文——形状变了")
    try:
        path.write_bytes(text.replace(anchor, broken, 1).encode("utf-8"))
        drifted = _run_frozen_probe()
        ok, detail = assertion(drifted)
        check(f"负向对照：{label} → 判据变红", ok, detail)
    finally:
        path.write_bytes(original)
    after = hashlib.sha256(path.read_bytes()).hexdigest()
    check(f"负向对照「{label}」按字节还原", before == after,
          f"{path.name} sha256 {before[:16]} → {after[:16]}")
    check(f"还原后 {label} 回到绿（读数与基线逐字一致）",
          _run_frozen_probe() == baseline, "还原后的探针读数 == 打坏前的基线读数")


def run_negative_controls(baseline: dict) -> None:
    check("基线：合格的岗位包装得进去（负向对照的对照）",
          baseline["good_refused"] is False, f"good_refused={baseline['good_refused']}")

    negative_control(
        _ROLEPACK_PATH, "①包装缺交付契约",
        _CONTRACT_GATE, _CONTRACT_BYPASS,
        lambda probe: (
            probe["missing_contract_refused"] is False,
            "没有交付契约的包不再被拒（missing_contract_refused=False）",
        ),
        baseline,
    )
    negative_control(
        _ROLEPACK_PATH, "②交付契约的判据只有自然语言、无机检形态",
        _CRITERIA_GATE, _CRITERIA_BYPASS,
        lambda probe: (
            probe["formless_criteria_refused"] is False,
            "「看着顺眼一点」这种愿望被当成了判据（formless_criteria_refused=False）",
        ),
        baseline,
    )
    negative_control(
        _ROLEPACK_PATH, "③判断资产槽位里被塞了内容（R9）",
        _SLOT_GATE, _SLOT_BYPASS,
        lambda probe: (
            probe["slot_content_refused"] is False,
            "槽位里塞了内容却照收（slot_content_refused=False）",
        ),
        baseline,
    )
    negative_control(
        _ROLEPACK_PATH, "④工具名不在既有工具面里",
        _TOOL_GATE, _TOOL_BYPASS,
        lambda probe: (
            probe["unknown_tool_refused"] is False,
            "「量子画笔」这种新造的工具名被放行（unknown_tool_refused=False）",
        ),
        baseline,
    )
    negative_control(
        _ROLEPACK_PATH, "⑤包版本缺失",
        _VERSION_GATE, _VERSION_BYPASS,
        lambda probe: (
            probe["bad_version_refused"] is False,
            "没写版本的包被放行（bad_version_refused=False）",
        ),
        baseline,
    )
    negative_control(
        _ROLEPACK_PATH, "⑥清单格式不符",
        _FORMAT_GATE, _FORMAT_BYPASS,
        lambda probe: (
            probe["bad_format_refused"] is False,
            "format 对不上的清单被放行（bad_format_refused=False）",
        ),
        baseline,
    )


def _count(script: Path) -> tuple[int, int, str]:
    state = tempfile.mkdtemp(prefix="kdna-d1-regress-")
    proc = subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True,
        env={**os.environ, "COWORKER_STATE_DIR": state}, check=False,
    )
    match = re.search(r"(\d+)/(\d+) 通过", proc.stdout or "")
    passed, total = (int(match.group(1)), int(match.group(2))) if match else (0, 0)
    return passed, total, f"exit {proc.returncode}"


def main() -> int:  # noqa: C901 - 证据脚本，顺序直白比抽象重要
    _banner("1. 岗位包 = 一个目录 + 一份清单（身份 / 槽位 / 工具 / 检查点 / 交付契约 / 版本+来源）")
    manifest = _SHIPPED_PACK / "role.json"
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    print(json.dumps(
        {"pack_dir": str(_SHIPPED_PACK.relative_to(_REPO)),
         "manifest": manifest.name,
         "format": raw["format"], "id": raw["id"], "version": raw["version"],
         "source": raw["source"],
         "identity": raw["identity"],
         "tools": raw["tools"],
         "checkpoints": raw["checkpoints"],
         "judgment_asset_slots": raw["judgment_asset_slots"],
         "deliverable": raw["deliverable"],
         "templates": [t["id"] for t in raw.get("templates", [])]},
        ensure_ascii=False, indent=2))
    check("包是「一个目录 + 一份清单」", manifest.is_file() and _SHIPPED_PACK.is_dir(),
          str(_SHIPPED_PACK))
    check("六样都在：身份 / 槽位 / 工具 / 检查点 / 交付契约 / 版本+来源",
          all(key in raw for key in (
              "identity", "judgment_asset_slots", "tools", "checkpoints",
              "deliverable", "version", "source")),
          str(sorted(raw)))
    check("身份写了岗位名 / 一句话职责 / 适用场景",
          bool(raw["identity"]["title"] and raw["identity"]["duty"] and raw["identity"]["scenarios"]),
          f"{raw['identity']['title']}：{raw['identity']['duty']}")
    check("工具名都在既有工具面里（不发明新名字）",
          all(tool in tool_surface() for tool in raw["tools"]),
          f"{raw['tools']} ⊆ 工具面（{len(tool_surface())} 个名字）")
    check("检查点写全了三种停靠（人看 / 复查 / 等判据）",
          {c["stop"] for c in raw["checkpoints"]} == {"human", "review", "criteria"},
          str([c["stop"] for c in raw["checkpoints"]]))
    check("交付契约 = 产物种类 + 可机检判据（与 B5 判据库同一口径）",
          bool(raw["deliverable"]["kind"]) and bool(raw["deliverable"]["contract"])
          and bool(raw["deliverable"]["criteria"]),
          f"{raw['deliverable']['kind']} / {raw['deliverable']['criteria']}")
    check("版本是自然语义版本 + 来源写清",
          raw["version"] == "1.0.0" and raw["source"]["kind"] and raw["source"]["ref"],
          f"{raw['version']} ← {raw['source']['kind']}")

    # ── 2. 可安装 / 可列出 / 可卸载（归档不删）+ 台账 ───────────────────────
    _banner("2. 可安装 / 可列出 / 可卸载（归档而不是抹掉）")
    playbook = _service(_STATE)
    store = playbook.packs.store
    installed = playbook.install_role_pack(str(_SHIPPED_PACK), actor="user", reason="D1 证据")
    print(json.dumps(
        {"install": {k: v for k, v in installed.items() if k != "spec"},
         "installed_manifest": str(Path(installed["installed_to"]) / "role.json")},
        ensure_ascii=False, indent=2))
    check("装上（包被原样放进本地岗位库）",
          Path(installed["installed_to"], "role.json").read_bytes() == manifest.read_bytes(),
          f"清单字节逐字相同（sha256 {installed['manifest_sha256'][:16]}）")

    shelves = playbook.list_role_packs()
    print(json.dumps([{k: v for k, v in row.items() if k != "spec"} for row in shelves],
                     ensure_ascii=False, indent=2))
    check("列出：装上的包看得到，且带版本 / 交付 / 模板",
          len(shelves) == 1 and shelves[0]["ok"] and shelves[0]["id"] == "field-research"
          and shelves[0]["version"] == "1.0.0" and shelves[0]["templates"] == ["field-research-report"],
          f"{shelves[0]['id']}@{shelves[0]['version']} ok={shelves[0]['ok']}")

    catalog_roles = playbook.packs.roles()
    print(json.dumps({"roles": sorted(catalog_roles),
                      "field-research_origin": catalog_roles["field-research"]["origin"]},
                     ensure_ascii=False, indent=2))
    check("装完就在目录里（内置岗位一个没少、包里的岗位多了一个）",
          set(ROLE_LIBRARY) <= set(catalog_roles) and "field-research" in catalog_roles
          and "field-research" not in ROLE_LIBRARY,
          f"{len(ROLE_LIBRARY)} 内置 + 1 包 = {len(catalog_roles)}")

    removed = playbook.archive_role_pack("field-research", actor="user", reason="证据：卸一次看看")
    kept = Path(removed["archived_to"]) / "role.json"
    print(json.dumps(
        {"uninstall": removed, "kept_files": sorted(
            str(p.relative_to(removed["archived_to"]))
            for p in Path(removed["archived_to"]).rglob("*") if p.is_file())},
        ensure_ascii=False, indent=2))
    check("卸载 = **归档而不是抹掉**（归档区里字节仍在，且与装进去时逐字相同）",
          kept.is_file() and kept.read_bytes() == manifest.read_bytes()
          and not (Path(installed["installed_to"])).exists(),
          f"archived_to={Path(removed['archived_to']).name}")
    after_uninstall = playbook.list_role_packs(include_archived=True)
    check("列出（--all）：已归档的也列得出来（不藏事）",
          any(row["id"] == "field-research" and not row["installed"] for row in after_uninstall),
          str([(row["id"], row["installed"]) for row in after_uninstall]))

    events = store.events()
    print(json.dumps(
        {"actions": [{"seq": row["seq"], "action": row["action"],
                      "pack_id": row.get("pack_id", "")} for row in events],
         "seq_intact": store.events_intact()}, ensure_ascii=False, indent=2))
    check("三个动作都走既有台账形态留痕（append-only，seq 1..n）",
          [row["action"] for row in events] == ["install", "listed", "uninstall", "listed"]
          and store.events_intact(),
          f"{[row['action'] for row in events]}")
    check("卸载那一行带撤销人与原因（可审计）",
          events[2]["actor"] == "user" and events[2]["reason"] == "证据：卸一次看看"
          and bool(events[2]["manifest_sha256"]),
          f"actor={events[2]['actor']} sha256={events[2]['manifest_sha256'][:16]}")

    # ── 3. 装上去就能用：一句需求 → 项目真的用上了包里的岗位 ─────────────────
    _banner("3. 装上去就能用：一句需求 → 项目真的用上了包里的岗位")
    reinstalled = playbook.install_role_pack(str(_SHIPPED_PACK), actor="user", reason="D1 证据（第二遍）")
    workspace = Path(_STATE) / "访谈项目"
    workspace.mkdir(parents=True, exist_ok=True)
    requirement = "帮我做一次用户访谈调研：要到现场走访取证，最后出一份报告"
    plan = playbook.draft(requirement, workspace=str(workspace))
    print(json.dumps(
        {"requirement": requirement, "plan": plan.id, "template": plan.template_id,
         "match": plan.match_reasons,
         "roles": [{"id": r["id"], "title": r["title"], "origin": r["origin"]["kind"]}
                   for r in plan.roles]},
        ensure_ascii=False, indent=2))
    check("一句需求命中了**包里带的模板**（不是内置模板）",
          plan.template_id == "field-research-report"
          and plan.template_id not in {"course-development", "research-report"},
          f"template={plan.template_id} 理由={plan.match_reasons}")
    check("计划的编制里有包里的岗位，且来路写的是包",
          any(r["id"] == "field-research" and r["origin"]["kind"] == "pack" for r in plan.roles)
          and any(r["id"] == "analyst" and r["origin"]["kind"] == "builtin" for r in plan.roles),
          str([(r["id"], r["origin"]["kind"]) for r in plan.roles]))

    playbook.confirm(plan.id, approved_by=CreatedBy.USER.value)
    landed = playbook.apply(plan.id)
    project_id = landed["project"].id
    provenance = playbook.role_provenance(project_id, "field-research")
    print(json.dumps(provenance, ensure_ascii=False, indent=2))
    row = provenance["roles"][0]
    check("项目里真的有这个岗位、真的有活挂在它身上",
          bool(row["tasks"]) and all(t["status"] for t in row["tasks"]),
          f"{len(row['tasks'])} 件活：{row['tasks'][0]['title']}")
    check("读数证明这个岗位**来自包而不是内置库**",
          row["in_builtin_library"] is False
          and row["origin"]["kind"] == "pack"
          and row["origin"]["pack_id"] == "field-research"
          and row["origin"]["version"] == "1.0.0"
          and row["origin"]["manifest_sha256"] == installed["manifest_sha256"],
          f"in_builtin_library=False origin=pack:{row['origin']['pack_id']}@"
          f"{row['origin']['version']} sha256={row['origin']['manifest_sha256'][:16]}")
    check("派单事件流里带着岗位来路（可回放）",
          bool(row["dispatch_events"])
          and row["dispatch_events"][0]["role_origin"]["pack_id"] == "field-research"
          and row["dispatch_events"][0]["task_id"] == row["tasks"][0]["task"],
          f"seq={row['dispatch_events'][0]['seq']} "
          f"task={row['dispatch_events'][0]['task_id']}")
    check("项目检查点记下了「按哪个版本的包组的班子」",
          any(cp["name"] == "role-pack-origins" and "field-research" in cp["detail"]
              for cp in playbook.projects.store.get(project_id).checkpoints),
          str([cp["name"] for cp in playbook.projects.store.get(project_id).checkpoints]))
    builtin_only = [r["id"] for r in plan.roles if r["origin"]["kind"] == "builtin"]
    check("内置岗位的来路仍然写 builtin（两种来路分得清）",
          len(builtin_only) >= 3 and all(rid in ROLE_LIBRARY for rid in builtin_only),
          str(builtin_only))

    # ── 4. 槽位是空的、且被盯着（R9） ──────────────────────────────────────
    _banner("4. 判断资产槽位：现在是空的，而且有人往里塞内容就会红（R9）")
    slot_reading = playbook.judgment_slots()
    print(json.dumps(slot_reading, ensure_ascii=False, indent=2))
    check("读数：**判断资产槽位当前为空**（R9）",
          slot_reading["empty"] is True and slot_reading["filled"] == 0
          and slot_reading["count"] >= 1
          and all(s["filled"] is None and s["empty"] for s in slot_reading["slots"]),
          f"count={slot_reading['count']} filled={slot_reading['filled']} "
          f"slot={slot_reading['slots'][0]['slot']}")
    check("槽位写清「将来放什么形态的判断资产」",
          all(s["holds"] for s in slot_reading["slots"]),
          slot_reading["slots"][0]["holds"][:48])

    # 真往**装上去的清单文件**里塞一段内容 → 必须红；按字节还原 → 必须回到绿。
    installed_manifest = Path(reinstalled["installed_to"]) / "role.json"
    original_bytes = installed_manifest.read_bytes()
    sha_before = hashlib.sha256(original_bytes).hexdigest()
    tampered = json.loads(original_bytes.decode("utf-8"))
    tampered["judgment_asset_slots"][0]["filled"] = {"content": "偷偷塞一份判断资产进去"}
    try:
        installed_manifest.write_text(
            json.dumps(tampered, ensure_ascii=False, indent=2), encoding="utf-8")
        broken = [row for row in store.scan() if not row["ok"]]
        catalog_after = RolePackCatalog(store)
        role_after = catalog_after.role("field-research")
        print(json.dumps(
            {"tampered_pack_row": {k: v for k, v in broken[0].items() if k != "spec"}
             if broken else None,
             "role_still_available": role_after is not None,
             "attempt_project_using_it": None},
            ensure_ascii=False, indent=2))
        check("有人往槽位里塞内容 → 这个包当场变红（R9）",
              bool(broken) and "R9" in broken[0]["problems"][0],
              broken[0]["problems"][0] if broken else "（没有红）")
        check("坏包不进目录：这个岗位等于不在（不带病上阵）",
              role_after is None and not any(
                  r["id"] == "field-research" for r in catalog_after.roles().values()),
              f"role()={role_after!r}")
        try:
            playbook.draft("做一次现场访谈调研", workspace=str(workspace),
                           template_id="field-research-report")
            draft_refused = False
        except ProjectError as exc:
            draft_refused = True
            print(f"（坏包起项目被拒：{exc}）")
        check("拿坏包带的模板起项目 → 按名字要也取不到（岗位/模板等于不存在）",
              draft_refused, "")
    finally:
        installed_manifest.write_bytes(original_bytes)
    sha_after = hashlib.sha256(installed_manifest.read_bytes()).hexdigest()
    check("按字节还原（清单 sha256 前后一致）", sha_before == sha_after,
          f"sha256 {sha_before[:16]} → {sha_after[:16]}")
    check("还原后槽位读数回到「空」", playbook.judgment_slots()["empty"] is True,
          str([s["filled"] for s in playbook.judgment_slots()["slots"]]))

    # ── 5. 六条负向对照（打坏 → 必红 → 按字节还原） ────────────────────────
    _banner("5. 负向对照（打坏判据 → 必须变红 → 按字节还原 + sha256 前后值）")
    baseline_path = _ROLEPACK_PATH
    baseline_sha = hashlib.sha256(baseline_path.read_bytes()).hexdigest()
    print(f"（打坏前的基线：{baseline_path.name} sha256 {baseline_sha}）")
    baseline = _run_frozen_probe()
    print(json.dumps(baseline, ensure_ascii=False, indent=2))
    run_negative_controls(baseline)
    check("全部负向对照跑完之后，基线文件逐字还原",
          hashlib.sha256(baseline_path.read_bytes()).hexdigest() == baseline_sha,
          f"{baseline_path.name} sha256 {baseline_sha[:16]}")

    # ── 6. 回归：既有 e2e 的条数不得减少 ───────────────────────────────────
    _banner("6. 回归：既有三条证据脚本的条数不得减少")
    for probe, floor in ((_B1_PROBE, 37), (_B16_PROBE, 19), (_B4_PROBE, 23)):
        passed, total, how = _count(probe)
        check(f"回归：{probe.stem} 条数不少于 {floor}", passed >= floor and total == passed,
              f"{passed}/{total}（{how}）")

    failures = [row for row in _REPORT if not row["ok"]]
    print(f"\n{'─' * 60}\n{len(_REPORT) - len(failures)}/{len(_REPORT)} 通过"
          f"（状态目录 {_STATE}）")
    return 1 if failures else 0


if __name__ == "__main__":
    if "--probe-json" in sys.argv:
        print(json.dumps(run_probe(), ensure_ascii=False))
        raise SystemExit(0)
    raise SystemExit(main())

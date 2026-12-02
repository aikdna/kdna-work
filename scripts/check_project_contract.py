"""项目对象模型契约门 —— 代码与 schema 必须同时改，不许"只写在文档里"。

这个脚本干三件事：

1. **版本对齐**：schema 里的 ``schema_version.const`` 必须等于
   ``coworker.projects.models.SCHEMA_VERSION``；对不上就红（改结构忘了升版本，是最常见的
   契约腐烂）。
2. **枚举对齐**：``tenure`` / 任务状态 / 消息类型 / 可见性 / 记忆层 / 提议状态的
   ``enum`` 必须与代码里的 Enum **逐个元素相等**——多一个少一个都红。
3. **真实载荷校验**：真起一个项目（临时 state 目录，不碰 ``~/.kdnawork``），把落盘 JSON
   按 schema 校一遍；``required`` / ``additionalProperties`` 都会真的被检查。

**为什么自己写校验器、不用 ``jsonschema``**：本地有、CI 的系统 python 没有——那样
"绿还是红"就取决于**怎么启动的**，而同一份判据必须在两种环境给出同一个答案（沿用
``tests/conftest.py`` 里那条 import-guard 的原则）。所以这里只实现 schema 用到的那个子集：
``type`` / ``required`` / ``properties`` / ``items`` / ``enum`` / ``const`` / ``pattern`` /
``minLength`` / ``minimum`` / ``additionalProperties: false``。

跑：``python scripts/check_project_contract.py``（``make lint`` 会调它）。
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "kdna-work"))

SCHEMA_PATH = REPO / "contracts" / "project-object-model.schema.json"

#: B4 第 1 条：会话之间的五件事都必须是**一等事件**。契约门按这份清单核真实载荷。
FIVE_MESSAGE_KINDS = ("ask", "answer", "dispatch", "report", "review")

#: B4 第 3 条：一条复查记录必须带齐这些字段，否则"复查人是另一个会话/员工"就只是句口号。
REQUIRED_REVIEW_KEYS = frozenset(
    {
        "reviewer",
        "reviewer_name",
        "reviewer_tenure",
        "reviewer_session",
        "assignee",
        "assignee_session",
        "independent",
        "verdict",
        "reason",
        "at",
        "criteria",
    }
)

_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "number": (int, float),
    "integer": int,
    "boolean": bool,
    "null": type(None),
}


class ContractError(AssertionError):
    pass


def _fail(message: str) -> None:
    raise ContractError(message)


def _type_ok(value: Any, name: str) -> bool:
    expected = _TYPES[name]
    if name in {"number", "integer"} and isinstance(value, bool):
        return False  # JSON 里 true 不是数字
    return isinstance(value, expected)


def validate(value: Any, schema: dict[str, Any], path: str = "$") -> None:
    """schema 用到的那个子集。不知道的关键字会被忽略，但**不会静默放过 type/required**。"""

    for constraint in schema.get("allOf", []):
        validate(value, constraint, path)
    if "if" in schema:
        try:
            validate(value, schema["if"], path)
        except ContractError:
            if "else" in schema:
                validate(value, schema["else"], path)
        else:
            if "then" in schema:
                validate(value, schema["then"], path)
    if "const" in schema and value != schema["const"]:
        _fail(f"{path}: 期望常量 {schema['const']!r}，实际 {value!r}")
    if "enum" in schema and value not in schema["enum"]:
        _fail(f"{path}: {value!r} 不在 {schema['enum']!r} 里")
    declared = schema.get("type")
    if declared is not None:
        names = declared if isinstance(declared, list) else [declared]
        if not any(_type_ok(value, name) for name in names):
            _fail(f"{path}: 类型应为 {names}，实际 {type(value).__name__}")
    if isinstance(value, str):
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            _fail(f"{path}: 长度 > maxLength={schema['maxLength']}")
        if "minLength" in schema and len(value) < schema["minLength"]:
            _fail(f"{path}: 长度 < minLength={schema['minLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            _fail(f"{path}: {value!r} 不匹配 {schema['pattern']!r}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            _fail(f"{path}: {value} < minimum={schema['minimum']}")
    if isinstance(value, dict):
        if "minProperties" in schema and len(value) < schema["minProperties"]:
            _fail(f"{path}: 字段数 < minProperties={schema['minProperties']}")
        for key in schema.get("required", []):
            if key not in value:
                _fail(f"{path}: 缺少必需字段 {key!r}")
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            extra = sorted(set(value) - set(properties))
            if extra:
                _fail(f"{path}: 出现 schema 未声明的字段 {extra}")
        for key, sub in properties.items():
            if key in value:
                validate(value[key], sub, f"{path}.{key}")
    if isinstance(value, list) and "items" in schema:
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            _fail(f"{path}: 项数 > maxItems={schema['maxItems']}")
        for index, item in enumerate(value):
            validate(item, schema["items"], f"{path}[{index}]")


def _enum_values(enum_cls: Any) -> list[str]:
    return [member.value for member in enum_cls]


def check_message_stream(raw: dict[str, Any]) -> list[str]:
    """B4 第 1 条：五类事件都在、``seq`` 是 1..n 连续递增（可回放的形状）。"""

    kinds = sorted({str(m.get("kind")) for m in raw.get("messages", [])})
    missing = sorted(set(FIVE_MESSAGE_KINDS) - set(kinds))
    if missing:
        _fail(f"事件流缺这几类一等事件: {missing}（B4 第 1 条：五类都要是一等事件）")
    seqs = [m.get("seq") for m in raw.get("messages", [])]
    if seqs != list(range(1, len(seqs) + 1)):
        _fail(f"messages[].seq 不是 1..n 连续递增（按 seq 重放的前提）: {seqs}")
    return kinds


def check_review_records(raw: dict[str, Any]) -> int:
    """B4 第 3 条：每条复查记录都带**跨会话留痕**，且 ``independent`` 恒为真。"""

    seen = 0
    for task in raw.get("tasks", []):
        record = task.get("review") or {}
        if not record:
            continue
        seen += 1
        missing = sorted(REQUIRED_REVIEW_KEYS - set(record))
        if missing:
            _fail(f"复查记录缺字段 {missing}（tasks[].review）——B4 要求跨会话留痕")
        if record.get("independent") is not True:
            _fail("复查记录 independent 不是 True——自审不算复查（R18③）")
        if record.get("reviewer") == record.get("assignee"):
            _fail("复查人 == 干活的人——修的人不能是唯一检查者（R18③）")
        if record.get("reviewer_session") == record.get("assignee_session"):
            _fail("复查会话 == 干活会话——B4 要求复查来自另一个会话/员工")
    if seen == 0:
        _fail("载荷里一条复查记录都没有——契约门没覆盖到 review 这一类事件")
    return seen


def check_failure_classes(raw: dict[str, Any]) -> int:
    """**第 163 件 · 失败分类进产品**：**打回**的复查记录必须带**一格**机器可读的失败分类。

    三格 ＋ 兜底（闭集＝`coworker.projects.FAILURE_CLASSES`）：**甲 环境/判据侧**／**乙 没落产物**／
    **丙 产物齐但判错**／**未归类**。契约门在**真载荷**上核：`tasks[].review.failure.class` 在闭集里，
    且带两个读数（`artifacts_landed`／`evaluation_ran`）。**没有打回记录 ⇒ 这一条没覆盖到 ⇒ 红**。
    """

    from coworker.projects import FAILURE_CLASSES

    allowed = set(FAILURE_CLASSES)
    checked = 0
    for task in raw.get("tasks", []):
        record = task.get("review") or {}
        if record.get("verdict") != "reject":
            continue
        checked += 1
        failure = record.get("failure") or {}
        name = failure.get("class")
        if name not in allowed:
            _fail(f"打回记录的失败分类不在闭集里: {name!r}"
                  f"（tasks[].review.failure.class；闭集={sorted(allowed)}）")
        for key in ("artifacts_landed", "evaluation_ran"):
            if key not in failure:
                _fail(f"失败分类缺读数字段 {key}（tasks[].review.failure）——分类要带读数，不许只有一句结论")
    if checked == 0:
        _fail("载荷里一条打回记录都没有——失败分类这条契约没覆盖到（B7 第 163 件）")
    return checked


def check_playbook_refs(raw: dict[str, Any]) -> dict[str, int]:
    """B5：项目引用的模板 / 判据都必须在库里，而且判据必须有确定判定形态。

    这条把"三个库落进对象模型"从一句口号变成可核的引用完整性：``template_ref`` 指向一个真模板，
    ``tasks[].criteria_refs`` 里的每个 id 都在判据库里、且都能算出 pass/fail 的读数。
    """

    from coworker.projects import CRITERIA, TEMPLATES, validate_criterion

    template_ref = str(raw.get("template_ref") or "")
    if template_ref and template_ref not in TEMPLATES:
        _fail(f"template_ref={template_ref!r} 不在模板库里")
    checked = 0
    for task in raw.get("tasks", []):
        for criterion_id in task.get("criteria_refs") or []:
            if criterion_id not in CRITERIA:
                _fail(f"任务引用了判据库里没有的判据: {criterion_id!r}")
            try:
                validate_criterion(CRITERIA[criterion_id])
            except Exception as exc:  # noqa: BLE001 - 契约门要把原因原样说出来
                _fail(f"判据 {criterion_id!r} 没有确定判定形态: {exc}")
            checked += 1
    return {"template_ref": 1 if template_ref else 0, "criteria_refs": checked}


def check_task_isolation(raw: dict[str, Any]) -> int:
    """B8-B：任务的 ``isolation`` 要么是空对象，要么是一份**可以回收**的坐标。

    这条把"任务级隔离"从一句口号变成可核的结构：非空时必须带齐六个键（``task_id`` /
    ``main_workspace`` / ``path`` / ``branch`` / ``base_commit`` / ``state``），
    ``state`` 只能在代码里那四个名字里（``worktree.WORKTREE_STATES``——同一份清单，
    不是文档里另抄一份），``task_id`` 必须等于它挂的那件任务，``path`` 必须在
    ``main_workspace`` **之外**（隔离区在主工作树里面 = 不污染主分支就是假的）。
    """

    from coworker.projects.worktree import WORKTREE_STATES

    seen = 0
    required = {"task_id", "main_workspace", "path", "branch", "base_commit", "state"}
    for task in raw.get("tasks", []):
        record = task.get("isolation") or {}
        if not record:
            continue
        seen += 1
        missing = sorted(required - set(record))
        if missing:
            _fail(f"任务 {task.get('id')!r} 的 isolation 缺字段 {missing}——回收就没有坐标了")
        if record.get("state") not in WORKTREE_STATES:
            _fail(
                f"任务 {task.get('id')!r} 的 isolation.state={record.get('state')!r} "
                f"不在 {list(WORKTREE_STATES)} 里"
            )
        if record.get("task_id") != task.get("id"):
            _fail(
                f"任务 {task.get('id')!r} 的 isolation 指向了另一件任务"
                f"（{record.get('task_id')!r}）——隔离区必须挂在自己身上"
            )
        main = Path(str(record.get("main_workspace"))).expanduser()
        path = Path(str(record.get("path"))).expanduser()
        try:
            path.relative_to(main)
        except ValueError:
            pass
        else:
            _fail(
                f"任务 {task.get('id')!r} 的隔离区在主工作树里面（{path} ⊆ {main}）"
                f"——那它就不叫隔离区"
            )
        if not str(record.get("branch") or "").strip():
            _fail(f"任务 {task.get('id')!r} 的 isolation 没写分支——合回主分支时没有把手")
        if not str(record.get("base_commit") or "").strip():
            _fail(f"任务 {task.get('id')!r} 的 isolation 没写分叉点——回退时没有坐标")
    return seen


def check_ladder_never_promotable(raw: dict[str, Any]) -> dict[str, int]:
    """B8-A：**哪些类永不可升格**必须有代码判据，且这张表与 ``risk.py`` 逐个对齐。

    这条把"文档里写清楚"升级成"代码里可枚举"：``MAX_RUNG`` 的键必须与 ``RiskClass``
    的五类逐个相等（少一类 = 有人没想过那一类），封顶在 ``once`` 的必须是 ``exec`` /
    ``write_local``（命令类与写本机文件），而 ``irreversible`` 必须在动作类别一侧被读绝。
    """

    from coworker.approval import MAX_RUNG, Rung, validate_promotion
    from coworker.risk import RiskClass

    want = sorted(member.value for member in RiskClass)
    have = sorted(risk.value for risk in MAX_RUNG)
    if want != have:
        _fail(f"可升格面只覆盖了 {have}，risk.py 有五类 {want}——有一类没被想过")
    capped = sorted(risk.value for risk, cap in MAX_RUNG.items() if cap == Rung.ONCE)
    if capped != ["exec", "read", "write_local"]:
        _fail(f"封顶在 once 的是 {capped}，期望 exec/read/write_local（硬边界是 exec 与 write_local）")
    # 负向对照的判据本体：不可逆类即便给出一个具名目标，也必须被读绝。
    verdict = validate_promotion(
        rung=Rung.ALLOWLIST,
        tool="run_shell",
        target="https://example.com/a",
        action_class="irreversible",
        approver="user",
        evidence="试升格",
    )
    if getattr(verdict, "ok", False):
        _fail("不可逆类竟然可以被升格成白名单——施工单的硬边界在代码里不成立")
    return {"risk_classes": len(have), "capped_at_once": len(capped)}


def check_ordinary_followup_contract(schema: dict[str, Any]) -> int:
    """Actual immutable delivery -> two queued linked tasks, plus earlier-data and refusal controls."""
    import copy
    import hashlib
    from coworker.projects import ProjectError, ProjectService, ProjectStore
    from coworker.projects.models import validate_task_followup
    from coworker.projects.delivery import prepare_delivery

    with tempfile.TemporaryDirectory(prefix="ordinary-followup-contract-") as temporary:
        root = Path(temporary).resolve()
        workspace = root / "workspace"
        workspace.mkdir()
        service = ProjectService(ProjectStore(root / "projects"))
        project = service.start_project("Ordinary followup contract", workspace=str(workspace))
        service.plan_roles(project.id, [{"id": "checker", "title": "检查"}])
        reviewer = service.add_member(project.id, name="独立检查员", role_id="checker", force_new=True)["agent"]
        task = service.dispatch(project.id, frm="user", to=project.coordinator_agent_id,
                                title="原件", criteria=["正文保留完整说明"])["task"]
        project = service.store.get(project.id)
        task = project.task(task.id)
        sid = f"{project.id}#{task.assignee}#{task.id}#123456789abc"
        task.status = "running"
        task.runs.append(dict(session_id=sid, status="running", project_member=task.assignee, employee_id=""))
        service.store.save(project)
        original = workspace / "source.md"
        original.write_text("完整原件", encoding="utf-8")
        host_report = workspace / "host-report.md"
        host_report.write_text("已完成原件", encoding="utf-8")
        turn = dict(project_id=project.id, member_id=task.assignee, source_session_id=sid,
                    source_turn_id="a" * 32, source_kind="task_attempt", task_id=task.id,
                    start_write_step=0, end_write_step=1, terminal_status="completed", state="completed",
                    write_recording_failed=False, raw_final_text="[原件](artifact:source.md)", task_report=None)
        writes = dict(ok=True, failure_code="", writes=[dict(session_id=sid, source_turn_id="a" * 32, step=1,
                    tool="write_file", path="source.md", target=str(original), length=original.stat().st_size,
                    sha256="sha256:" + hashlib.sha256(original.read_bytes()).hexdigest())])
        report = dict(summary="已完成", detail="已完成原件", evidence={}, artifact=dict(path=str(host_report),
                      kind="text/markdown", sha256=hashlib.sha256(host_report.read_bytes()).hexdigest()))
        prepared = prepare_delivery(turn=turn, writes=writes, workspace=workspace,
                                    readable_roots=(workspace,), task_report=report)
        if prepared["status"] != "prepared":
            _fail("ordinary followup contract source delivery not prepared")
        committed = service.commit_delivery(turn=dict(turn, state="prepared", prepared_files=prepared["prepared_files"],
                                                       task_report=prepared["task_report"]), source_check=lambda *_: None)
        if committed["status"] != "registered":
            _fail("ordinary followup contract source delivery not registered")
        source = service.store.get(project.id).task(task.id)
        request = dict(source_attempt=sid, source_report_sha256=service.source_report_digest(source.report),
                       artifact_ids=source.report["artifacts"], assignee=reviewer.id)
        for kind in ("review", "revision"):
            result = service.create_followup(project.id, source.id, kind=kind, request_id="contract-" + kind,
                                             feedback="补齐说明" if kind == "revision" else "", **request)
            binding = result["task"].followup
            validate_task_followup(binding)
            validate(service.store.get(project.id).storage_dict(), schema)
            if result["task"].status != "queued" or result["task"].runs:
                _fail("ordinary followup contract unexpectedly executed")
            for mutate in (lambda b: b.update(kind="automatic"), lambda b: b.pop("source_sha256"),
                           lambda b: b["source_manifest"][0].update(path="../outside")):
                damaged = copy.deepcopy(binding)
                mutate(damaged)
                try:
                    validate_task_followup(damaged)
                except ProjectError:
                    pass
                else:
                    _fail("ordinary followup malformed binding was accepted")
                try:
                    validate(damaged, schema["properties"]["tasks"]["items"]["properties"]["followup"])
                except ContractError:
                    pass
                else:
                    _fail("ordinary followup malformed binding passed persisted schema")
        previous = project.storage_dict()
        previous["schema_version"] = 9
        for row in previous["tasks"]:
            row.pop("followup", None)
        earlier = ProjectStore._decode(previous)
        if any(row.followup for row in earlier.tasks):
            _fail("earlier ordinary task acquired a followup")
        validate(earlier.storage_dict(), schema)
    return 2


def check_task_supplement_contract(schema):
    from copy import deepcopy
    from coworker.projects.models import TaskRecord

    sample = {"id": "s-" + "a" * 32, "target_task_id": "task-one", "quote": "budget800",
              "source_session_id": "p123456789abc#j-origin#conversation", "source_turn_id": "b" * 32,
              "source_member_id": "j-origin", "source_text_sha256": "c" * 64,
              "quote_start": 0, "quote_end": 9, "created_at": 1.0}
    task = TaskRecord(id="task-one", project_id="p123456789abc", title="budget", supplements=[sample])
    contract = schema["properties"]["tasks"]["items"]
    validate(task.to_dict(), contract)
    if TaskRecord.from_dict(task.to_dict()).supplements != [sample]:
        _fail("task supplement did not survive the real object round-trip")
    earlier = task.to_dict()
    earlier.pop("supplements")
    if TaskRecord.from_dict(earlier).supplements:
        _fail("earlier task unexpectedly acquired a supplement")
    for field, value in [("quote", ""), ("quote_start", True), ("source_turn_id", "forged")]:
        damaged = deepcopy(sample)
        damaged[field] = value
        try:
            TaskRecord(id="task-one", project_id="p123456789abc", title="budget", supplements=[damaged])
        except ValueError:
            pass
        else:
            _fail("malformed task supplement was accepted")
        try:
            validate(damaged, contract["properties"]["supplements"]["items"])
        except ContractError:
            pass
        else:
            _fail("malformed supplement passed its persisted schema")
    return 3


def check_followup_requirements_contract(schema):
    from copy import deepcopy
    from coworker.projects.models import validate_source_requirements

    sample = {"id": "s-" + "a" * 32, "target_task_id": "task-one", "quote": "budget800",
              "source_session_id": "p123456789abc#j-origin#conversation", "source_turn_id": "b" * 32,
              "source_member_id": "j-origin", "source_text_sha256": "c" * 64,
              "quote_start": 0, "quote_end": 9, "created_at": 1.0}
    contract = schema["properties"]["tasks"]["items"]["properties"]["followup"]
    rows = [sample]
    validate_source_requirements(rows, project_id="p123456789abc")
    validate(rows, contract["properties"]["source_requirements"])
    for damaged in ([sample, deepcopy(sample)], [dict(sample, quote="")],
                    [dict(sample, source_session_id="pffffffffffff#j-origin#conversation")]):
        try:
            validate_source_requirements(damaged, project_id="p123456789abc")
        except ValueError:
            pass
        else:
            _fail("malformed or foreign source requirements were accepted")
    return 3


def check_task_spec_contract(schema):
    from copy import deepcopy
    from coworker.projects import ProjectError
    from coworker.projects.models import validate_task_spec, validate_source_task_specs, validate_task_run_specs, followup_digest
    row = dict(project_id="p123456789abc", task_id="t-snapshot", attempt="p123456789abc#j-writer#t-snapshot#123456789abc",
               title="原始标题", instructions="人类原始任务说明")
    validate_task_spec(row, project_id=row["project_id"], task_id=row["task_id"], attempt=row["attempt"])
    run_schema = schema["properties"]["tasks"]["items"]["properties"]["runs"]["items"]["properties"]
    validate(row, run_schema["input_task_spec"])
    validate_source_task_specs([row], project_id=row["project_id"])
    validate_task_run_specs({}, project_id=row["project_id"], task_id=row["task_id"])
    good = dict(session_id=row["attempt"], input_task_spec=row, input_task_spec_sha256=followup_digest(row))
    validate_task_run_specs(good, project_id=row["project_id"], task_id=row["task_id"])
    bads = []
    for key in ("input_task_spec", "input_task_spec_sha256"):
        damaged = deepcopy(good); damaged.pop(key); bads.append(damaged)
    damaged = deepcopy(good); damaged["input_task_spec"]["instructions"] = "另一个要求"; bads.append(damaged)
    damaged = deepcopy(good); damaged["input_task_spec"]["project_id"] = "pabcdef123456"; bads.append(damaged)
    for damaged in bads:
        try:
            validate_task_run_specs(damaged, project_id=row["project_id"], task_id=row["task_id"])
        except ProjectError:
            continue
        _fail("partial, changed or foreign task snapshot accepted")
    for rows in ([row] * 2, [dict(row, instructions="x" * 64001)]):
        try:
            validate_source_task_specs(rows, project_id=row["project_id"])
        except ProjectError:
            continue
        _fail("duplicate or unbounded instruction history accepted")
    return len(bads) + 2


def check_project_task_judgment_contract(schema):
    from coworker.projects import ProjectError
    from coworker.projects.models import validate_task_run_judgment
    from coworker.task_judgment import none_binding

    project_id = "p123456789abc"
    task_id = "t-brief"
    session_id = f"{project_id}#j-writer#{task_id}#123456789abc"
    binding = none_binding()
    binding["attempts"] = [dict(n=1, session_id=session_id, at=binding["created_at"], mode="none")]
    run = dict(session_id=session_id, project_member="j-writer", judgment_binding=binding)
    run_schema = schema["properties"]["tasks"]["items"]["properties"]["runs"]["items"]
    validate(run, run_schema)
    validate_task_run_judgment(run, project_id=project_id, task_id=task_id, number=1)
    validate_task_run_judgment({}, project_id=project_id, task_id=task_id, number=1)
    try:
        validate_task_run_judgment(run, project_id="pffffffffffff", task_id=task_id, number=1)
    except ProjectError:
        return
    _fail("project judgment binding from a different project was accepted")


def main() -> int:
    from coworker.projects import models as m
    from coworker.projects import CreatedBy, InMemoryResidentRoster, ProjectService, ProjectStore

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    # 1) 版本对齐
    declared = (
        schema.get("properties", {}).get("schema_version", {}).get("const")
    )
    if declared != m.SCHEMA_VERSION:
        _fail(
            f"schema 声明 schema_version={declared!r}，代码是 {m.SCHEMA_VERSION}——"
            "改结构必须同时改 contracts/project-object-model.schema.json"
        )
    print(f"✓ schema_version 对齐（{m.SCHEMA_VERSION}）")
    print(f"✓ attempt task instruction contract（{check_task_spec_contract(schema)} refusal controls）")
    print(f"✓ task supplement contract（{check_task_supplement_contract(schema)} malformed / earlier round-trip）")
    print(f"✓ followup source requirements（{check_followup_requirements_contract(schema)} malformed / source scope）")
    print(f"✓ ordinary followup contract（{check_ordinary_followup_contract(schema)} kinds / earlier round-trip / refusals）")
    check_project_task_judgment_contract(schema)
    from dataclasses import fields
    origin_keys = {f.name for f in fields(m.AssistantProjectOrigin)}
    origin_schema = schema["properties"]["assistant_origin"]
    if set(origin_schema["required"]) != origin_keys or set(origin_schema["properties"]) != origin_keys:
        _fail("私有助手项目来源字段与持久 schema 不一致")
    if "assistant_request_id" not in schema["properties"]["tasks"]["items"]["properties"]:
        _fail("schema 缺少私有助手项目任务绑定")
    run_contract = schema["properties"]["tasks"]["items"]["properties"]["runs"]
    continuation = run_contract["items"]["properties"]["continuation"]
    sample = m.assistant_continuation_spec("a" * 64, "p123456789abc#j-test#task#123456789abc", "用户反馈")
    if set(continuation["required"]) != set(sample) | {"prior_report"}:
        _fail("schema 助手续派字段与生产合同不一致")
    for field_name in ("agent_id", "resident_ref", "promotion_id"):
        if field_name not in schema["properties"]["skill_versions"]["items"]["properties"]:
            _fail(f"技能版本缺少身份/确认链字段 {field_name}")

    # 2) 枚举对齐
    checks = [
        ("agents[].tenure", m.Tenure),
        ("agents[].created_by", m.CreatedBy),
        ("roles[].kind", m.RoleKind),
        ("assignments[].status", m.AssignmentStatus),
        ("tasks[].status", m.TaskStatus),
        ("messages[].kind", m.MessageKind),
        ("messages[].visibility", m.Visibility),
        ("memories[].layer", m.MemoryLayer),
        ("proposals[].status", m.ProposalStatus),
    ]
    props = schema["properties"]
    mapping = {
        "agents[].tenure": props["agents"]["items"]["properties"]["tenure"],
        "agents[].created_by": props["agents"]["items"]["properties"]["created_by"],
        "roles[].kind": props["roles"]["items"]["properties"]["kind"],
        "assignments[].status": props["assignments"]["items"]["properties"]["status"],
        "tasks[].status": props["tasks"]["items"]["properties"]["status"],
        "messages[].kind": props["messages"]["items"]["properties"]["kind"],
        "messages[].visibility": props["messages"]["items"]["properties"]["visibility"],
        "memories[].layer": props["memories"]["items"]["properties"]["layer"],
        "proposals[].status": props["proposals"]["items"]["properties"]["status"],
    }
    for label, enum_cls in checks:
        want = sorted(_enum_values(enum_cls))
        have = sorted(mapping[label]["enum"])
        if want != have:
            _fail(f"{label}: schema={have} 代码={want}")
    print(f"✓ {len(checks)} 组枚举与代码逐个相等")

    # 3) 真实载荷校验
    state = tempfile.mkdtemp(prefix="kdna-contract-check-")
    os.environ["COWORKER_STATE_DIR"] = state
    residents = InMemoryResidentRoster()
    service = ProjectService(ProjectStore(Path(state) / "projects"), residents, owner="owner")
    project = service.start_project("契约样例", goal="校验落盘结构", owner="owner")
    service.plan_roles(
        project.id, [{"id": "ppt", "title": "PPT"}, {"id": "script", "title": "讲稿"}]
    )
    member = service.add_member(
        project.id, name="制作员", role_id="ppt", domain="课件",
        by=CreatedBy.AGENT.value, actor=project.coordinator_agent_id,
    )
    other = service.add_member(
        project.id, name="讲稿员", role_id="script", domain="讲稿",
        by=CreatedBy.AGENT.value, actor=project.coordinator_agent_id,
    )
    task = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=member["agent"].id,
        title="做一页", criteria=["一页只讲一个点"],
    )["task"]
    service.report(project.id, task.id, agent_id=member["agent"].id, summary="完成")
    service.review(
        project.id, task.id, reviewer=project.coordinator_agent_id,
        verdict="accept", reason="符合判据",
    )
    # **第 163 件（失败分类进产品）**：**打回**也是一等记账 —— 打回的复查记录要带一格
    # 机器可读的失败分类（甲 环境/判据侧／乙 没落产物／丙 产物齐但判错／未归类）。这里造一条
    # **没落产物**的打回（判据跑了、产物为空 ⇒ 乙），让契约门在真载荷上核到那一格。
    reject_task = service.dispatch(
        project.id, frm=project.coordinator_agent_id, to=other["agent"].id,
        title="再出一页", criteria=["有产物且非空"], criteria_refs=["c-files-nonempty"],
    )["task"]
    service.report(project.id, reject_task.id, agent_id=other["agent"].id, summary="先交了")
    service.review(
        project.id, reject_task.id, reviewer=project.coordinator_agent_id,
        verdict="reject", reason="没见到产物",
    )
    # 五类事件都要在载荷里出现：问 / 答 是 B4 新补的一等事件。
    asked = service.ask(
        project.id, frm=member["agent"].id, to=other["agent"].id, question="用哪个配色？"
    )["message"]
    service.answer(
        project.id, frm=other["agent"].id, to=member["agent"].id,
        to_ask=asked.id, answer="深蓝",
    )
    # 越权动作请求也进事件流（请求 + 判决一起留痕），但**永不执行**。
    service.request_action(
        project.id, frm=member["agent"].id, action="write_outside_workspace",
        target=str(Path(state) / "escape.txt"), rationale="导出到工作区外",
    )
    service.remember(project.id, layer="project", content="样例记忆")

    project_file = ProjectStore(Path(state) / "projects").path_for(project.id)
    raw = json.loads(project_file.read_text(encoding="utf-8"))
    validate(raw, schema)
    print(f"✓ 真实载荷通过 schema 校验（{len(raw['agents'])} 成员 / "
          f"{len(raw['tasks'])} 任务 / {len(raw['messages'])} 消息事件）")

    # 4) B4 契约面：五类一等事件 + 跨会话复查留痕（都是**真载荷**上核，不是文档上写）
    kinds = check_message_stream(raw)
    print(f"✓ 五类一等事件都在事件流里（{kinds}），seq 1..n 连续递增")
    reviews = check_review_records(raw)
    print(f"✓ {reviews} 条复查记录带跨会话留痕（independent=True，复查会话 != 干活会话）")
    failures = check_failure_classes(raw)
    print(f"✓ {failures} 条打回记录带失败分类（甲/乙/丙/未归类；一条只进一格 ＋ 两个读数）")

    # 4b) B5 契约面：**三个库落进对象模型**——在一个真项目上核模板引用与判据引用完整性。
    from coworker.projects import Criterion, PlanStore, PlaybookService, validate_criterion

    playbook = PlaybookService(service, PlanStore(Path(state) / "plans"))
    plan = playbook.draft("做一套 6 讲的课程，配讲稿与课件", workspace=state)
    playbook.confirm(plan.id, approved_by=CreatedBy.USER.value)
    landed = playbook.apply(plan.id)["project"]
    b5_raw = json.loads(
        ProjectStore(Path(state) / "projects").path_for(landed.id).read_text(encoding="utf-8")
    )
    validate(b5_raw, schema)
    refs = check_playbook_refs(b5_raw)
    tasks_without_criteria = [t["id"] for t in b5_raw["tasks"] if not t.get("criteria")]
    if tasks_without_criteria:
        _fail(f"B5 落成的任务里有没判据的: {tasks_without_criteria}")
    print(f"✓ 三个库落进对象模型（模板 {b5_raw.get('template_ref')} / "
          f"{refs['criteria_refs']} 条判据引用在库里 / {len(b5_raw['tasks'])} 件任务都有判据）")

    # 负向对照：把 schema 的 required 当作有牙的东西——删一个必需字段必须红。
    broken = json.loads(json.dumps(raw))
    broken.pop("messages")
    try:
        validate(broken, schema)
    except ContractError:
        print("✓ 负向对照：删掉必需字段 messages → 契约门红（判据有牙）")
    else:
        _fail("负向对照失败：缺 messages 竟然通过了契约门")

    # 负向对照（B4）：把复查留痕的判据打坏，契约门必须红。
    for label, mutate in (
        ("复查记录丢 independent", lambda r: r["tasks"][0]["review"].pop("independent")),
        ("复查记录 independent=False", lambda r: r["tasks"][0]["review"].update(independent=False)),
        ("复查会话 == 干活会话",
         lambda r: r["tasks"][0]["review"].update(
             reviewer_session=r["tasks"][0]["review"]["assignee_session"])),
        ("复查人 == 干活的人",
         lambda r: r["tasks"][0]["review"].update(
             reviewer=r["tasks"][0]["review"]["assignee"])),
    ):
        damaged = json.loads(json.dumps(raw))
        mutate(damaged)
        try:
            check_review_records(damaged)
        except ContractError:
            print(f"✓ 负向对照：{label} → 契约门红（判据有牙）")
        else:
            _fail(f"负向对照失败：{label} 竟然通过了复查留痕检查")

    # 负向对照（第 163 件）：把失败分类打坏，契约门必须红。
    for label, mutate in (
        ("打回记录没有失败分类",
         lambda r: r["tasks"][1]["review"].pop("failure")),
        ("失败分类不在闭集里",
         lambda r: r["tasks"][1]["review"]["failure"].update(**{"class": "made-up-class"})),
        ("失败分类缺读数（只剩一句结论）",
         lambda r: r["tasks"][1]["review"]["failure"].pop("artifacts_landed")),
    ):
        damaged = json.loads(json.dumps(raw))
        mutate(damaged)
        try:
            check_failure_classes(damaged)
        except ContractError:
            print(f"✓ 负向对照：{label} → 契约门红（判据有牙）")
        else:
            _fail(f"负向对照失败：{label} 竟然通过了失败分类检查")

    # 负向对照（B4）：五类事件缺一类 → 契约门红。
    damaged = json.loads(json.dumps(raw))
    damaged["messages"] = [m for m in damaged["messages"] if m["kind"] != "answer"]
    damaged["messages"] = [
        {**m, "seq": i + 1} for i, m in enumerate(damaged["messages"])
    ]
    try:
        check_message_stream(damaged)
    except ContractError:
        print("✓ 负向对照：事件流缺 answer → 契约门红（五类是一等事件）")
    else:
        _fail("负向对照失败：缺 answer 竟然通过了五类事件检查")

    # 负向对照（B5）：**一句愿望不算判据**——没有机检形态的条目必须红。
    try:
        validate_criterion(Criterion(id="c-wish", title="做得好看一点", form="", params={}))
    except Exception:  # noqa: BLE001 - 契约门只关心"拒没拒"
        print("✓ 负向对照：判据只有自然语言、没有机检形态 → 契约门红（判据库有牙）")
    else:
        _fail("负向对照失败：没有机检形态的判据竟然通过了")

    # 负向对照（B5）：引用了库里不存在的判据 / 不存在的模板 → 红。
    for label, mutate in (
        ("任务引用了库里没有的判据",
         lambda payload: payload["tasks"][0].update(criteria_refs=["c-not-a-criterion"])),
        ("项目引用了库里没有的模板",
         lambda payload: payload.update(template_ref="no-such-template")),
    ):
        damaged = json.loads(json.dumps(b5_raw))
        mutate(damaged)
        try:
            check_playbook_refs(damaged)
        except ContractError:
            print(f"✓ 负向对照：{label} → 契约门红（引用完整性有牙）")
        else:
            _fail(f"负向对照失败：{label} 竟然通过了引用完整性检查")

    # 4c) B8-A 契约面：**永不可升格的类**必须有代码判据（而不是只写在文档里）。
    ladder = check_ladder_never_promotable(raw)
    print(
        f"✓ 授权阶梯的可升格面与 risk.py 五类逐个对齐"
        f"（{ladder['risk_classes']} 类，封顶在 once 的 {ladder['capped_at_once']} 类；"
        f"不可逆类升格被读绝）"
    )

    # 4d) B8-B 契约面：**任务级隔离的坐标可核**——真起一份隔离记录，落盘后按 schema + 判据核。
    import subprocess

    fixture = Path(state) / "isolation-repo"
    fixture.mkdir(parents=True, exist_ok=True)
    for args in (
        ("init", "-q", "-b", "main"),
        ("config", "user.email", "contract@example.invalid"),
        ("config", "user.name", "contract"),
    ):
        subprocess.run(["git", "-C", str(fixture), *args], check=True, capture_output=True)
    (fixture / "README.md").write_text("fixture\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(fixture), "add", "-A"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(fixture), "commit", "-q", "-m", "fixture"], check=True, capture_output=True
    )

    iso_project = service.start_project("隔离样例", goal="核任务级隔离", workspace=str(fixture))
    service.plan_roles(iso_project.id, [{"id": "generic", "title": "通用"}])
    worker = service.add_member(
        iso_project.id, name="干活员", role_id="generic", domain="课件",
        by=CreatedBy.AGENT.value, actor=iso_project.coordinator_agent_id,
    )["agent"]
    iso_task = service.dispatch(
        iso_project.id, frm=iso_project.coordinator_agent_id, to=worker.id,
        title="在隔离区里改一页", criteria=["主分支没被动过"],
    )["task"]
    isolated = service.isolate_task(iso_project.id, task_id=iso_task.id, workspace=str(fixture))
    if not isolated.get("ok"):
        _fail(f"任务级隔离起不来: {isolated.get('error')}")
    b8_raw = json.loads(
        ProjectStore(Path(state) / "projects")
        .path_for(iso_project.id)
        .read_text(encoding="utf-8")
    )
    validate(b8_raw, schema)
    isolated_count = check_task_isolation(b8_raw)
    if isolated_count == 0:
        _fail("载荷里一条 isolation 记录都没有——契约门没覆盖到 B8-B 的结构")
    print(f"✓ 任务级隔离的坐标落进对象模型（{isolated_count} 件任务带 isolation，schema 通过）")

    # 负向对照（B8-B）：把 isolation 打坏三处 → 契约门必须红。
    for label, mutate in (
        ("isolation.state 不认识",
         lambda payload: payload["tasks"][0]["isolation"].update(state="whatever")),
        ("isolation 缺分叉点",
         lambda payload: payload["tasks"][0]["isolation"].pop("base_commit")),
        ("隔离区在主工作树里面",
         lambda payload: payload["tasks"][0]["isolation"].update(
             path=payload["tasks"][0]["isolation"]["main_workspace"] + "/.coworker/tasks/x")),
    ):
        damaged = json.loads(json.dumps(b8_raw))
        mutate(damaged)
        try:
            check_task_isolation(damaged)
        except ContractError:
            print(f"✓ 负向对照：{label} → 契约门红（隔离判据有牙）")
        else:
            _fail(f"负向对照失败：{label} 竟然通过了隔离判据")

    print("✓ 项目对象模型契约门通过")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ContractError as exc:
        print(f"✗ 契约门红：{exc}", file=sys.stderr)
        raise SystemExit(1)

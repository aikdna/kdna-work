"""``python -m coworker.projects`` —— 对象模型/编排的命令行面（**B1 阶段没有 UI**）。

这条 CLI 就是"无 UI 跑通"的载体：起项目 → 定岗位 → 加成员（优先用常驻）→ 派单 → 汇报 →
复查 → 归档，全程可被脚本串起来、输出可当证据。它**不启动服务、不开端口、不读凭据**，
状态只落在 ``$COWORKER_STATE_DIR/projects/``。
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Optional, Sequence

from .models import (
    CreatedBy,
    ProjectError,
    TaskStatus,
    field_provenance_text,
)
from .actions import ACTION_CLASSES
from .plans import PlanStore
from .playbook import PlaybookService, list_roles, list_templates
from .criteria import list_criteria
from .roster import InMemoryResidentRoster, ResidentRecord
from .service import ProjectService
from .store import ProjectStore


def _build_service(args: argparse.Namespace) -> ProjectService:
    store = ProjectStore(getattr(args, "projects_dir", None))
    residents = None
    if getattr(args, "residents", None):
        rows = []
        for spec in args.residents:
            parts = dict(p.split("=", 1) for p in spec.split(",") if "=" in p)
            rows.append(
                ResidentRecord(
                    id=parts.get("id", "r-x"),
                    name=parts.get("name", parts.get("id", "r-x")),
                    role=parts.get("role", ""),
                    # 不再拿 role 顶替 domain：域是匹配的硬闸门，猜一个出来就是误聘入口
                    # （B16）。没写 domain 就没写——匹配时默认关。
                    domain=parts.get("domain", ""),
                    skills=[s for s in parts.get("skills", "").split("|") if s],
                    tags=[t for t in parts.get("tags", "").split("|") if t],
                    criteria=[c for c in parts.get("criteria", "").split("|") if c],
                )
            )
        residents = InMemoryResidentRoster(rows)
    return ProjectService(store, residents, owner=getattr(args, "owner", "") or "")


def _build_playbook(args: argparse.Namespace) -> PlaybookService:
    """三个库 + 计划 + 作战图的服务面（用的还是同一个项目 state 目录）。"""

    return PlaybookService(_build_service(args), PlanStore())


def _dump(value: Any) -> None:
    print(json.dumps(_jsonable(value), indent=2, ensure_ascii=False))


def _jsonable(value: Any) -> Any:
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "value") and hasattr(value, "name"):  # Enum
        return value.value
    return value


def _print_services(services: dict[str, Any], args: argparse.Namespace) -> None:
    if getattr(args, "json", False):
        _dump(services)
        return
    for key, value in services.items():
        if hasattr(value, "to_dict") and hasattr(value, "id"):
            print(f"{key}: {value.id}")
        else:
            print(f"{key}: {value}")


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--projects-dir", default=None,
                        help="项目目录（默认 $COWORKER_STATE_DIR/projects）")
    parser.add_argument("--owner", default="", help="项目所有者（用户）")
    parser.add_argument("--residents", action="append", default=[],
                        metavar="id=...,name=...,role=...,domain=...,skills=a|b,tags=x|y,criteria=p|q",
                        help="注入常驻员工名册（可重复）——无员工模块时的替代")
    parser.add_argument("--json", action="store_true")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m coworker.projects",
        description=__doc__.splitlines()[0],
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("judge", help="这件事该不该项目化（轻任务不项目化，R25①）")
    p.add_argument("--roles", type=int, default=1)
    p.add_argument("--steps", type=int, default=1)
    p.add_argument("--deliverables", type=int, default=0)
    p.add_argument("--needs-acceptance", action="store_true")
    p.add_argument("--single-sentence", action="store_true")

    p = sub.add_parser("start", help="起项目（默认带一个负责人）")
    _add_common(p)
    p.add_argument("--title", required=True)
    p.add_argument("--goal", default="")
    p.add_argument("--workspace", default="")
    p.add_argument("--coordinator-name", default="项目负责人")
    p.add_argument("--created-by", default=CreatedBy.USER.value, choices=["user", "agent"])
    p.add_argument("--criterion", action="append", default=[])

    p = sub.add_parser("plan", help="给项目定岗位清单")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--role", action="append", default=[], metavar="id:title[:kind]")

    p = sub.add_parser("add-member", help="加入项目（优先用同类常驻员工）")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--role", required=True)
    p.add_argument("--domain", default="")
    p.add_argument("--tag", action="append", default=[])
    p.add_argument("--skill", action="append", default=[])
    p.add_argument("--criterion", action="append", default=[])
    p.add_argument("--by", default=CreatedBy.USER.value, choices=["user", "agent"])
    p.add_argument("--actor", default="", help="是谁在加人（Agent 加人时传它的 id）")
    p.add_argument("--reports-to", default="")
    p.add_argument("--force-new", action="store_true", help="用户的覆盖权：别用常驻，另开一个")

    p = sub.add_parser("dispatch", help="派单")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--from", dest="frm", required=True)
    p.add_argument("--to", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--instructions", default="")
    p.add_argument("--criterion", action="append", default=[])

    p = sub.add_parser("report", help="汇报（过程细节默认不外播）")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--agent", required=True)
    p.add_argument("--summary", required=True)
    p.add_argument("--detail", default="")
    p.add_argument("--artifact", action="append", default=[], metavar="path[:kind]")

    p = sub.add_parser("review", help="复查（修的人不是唯一检查者）")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--reviewer", required=True)
    p.add_argument("--verdict", required=True, choices=["accept", "reject"])
    p.add_argument("--reason", default="")

    p = sub.add_parser("move-out", help="移出项目（自动归档，不删）")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--agent", required=True)

    p = sub.add_parser("archive", help="归档项目（不删）")
    _add_common(p)
    p.add_argument("--project", required=True)

    p = sub.add_parser("status", help="项目状态（作战图的原始数据）")
    _add_common(p)
    p.add_argument("--project", required=True)

    p = sub.add_parser("messages", help="消息事件流（按可见性过滤）")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--viewer", required=True)
    p.add_argument("--all", action="store_true", help="不过滤（= 用户看全部）")

    p = sub.add_parser("ask", help="问（一等事件；过程细节默认不外播）")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--from", dest="frm", required=True)
    p.add_argument("--to", required=True)
    p.add_argument("--question", required=True)
    p.add_argument("--visibility", default="process", choices=["process", "conclusion"])
    p.add_argument("--task", default="", help="挂在某件活上（可选）")

    p = sub.add_parser("answer", help="答（一等事件；必须挂在一个真问题上）")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--from", dest="frm", required=True)
    p.add_argument("--to", default="", help="答回问的人（默认就是问的人）")
    p.add_argument("--to-ask", dest="to_ask", required=True, help="被回答的那条问的事件 id")
    p.add_argument("--answer", required=True)

    p = sub.add_parser("request-action", help="动作请求（写工作区外/执行/出网/不可逆→一律走审批）")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--from", dest="frm", required=True)
    p.add_argument("--to", default="")
    p.add_argument("--action", required=True, choices=list(ACTION_CLASSES))
    p.add_argument("--target", default="")
    # dest 必须避开 "command"——子命令解析器已经把 `args.command` 用作命令名，
    # 复用同一个 dest 会让 `args.command` 被这条参数覆盖（表现为"未知命令: "）。
    p.add_argument("--command", dest="shell_command", default="")
    p.add_argument("--rationale", default="")
    p.add_argument("--task", default="")

    p = sub.add_parser("reviews", help="复查记录（谁复查了谁的哪件活、独立不独立）")
    _add_common(p)
    p.add_argument("--project", required=True)

    p = sub.add_parser("replay", help="按 seq 重放事件流并与当前状态对账")
    _add_common(p)
    p.add_argument("--project", required=True)

    p = sub.add_parser("viewer-messages", help="按视角取消息（用户 / 负责人 / 当事人 / 成员）")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--viewer", required=True)

    p = sub.add_parser("templates", help="模板库（B5）")
    _add_common(p)
    p.add_argument("--template", default="", help="只看一个模板（含阶段与判据）")

    p = sub.add_parser("roles", help="岗位库（B5）")
    _add_common(p)
    p.add_argument("--role", default="", help="只看一个岗位")

    p = sub.add_parser("role-pack-install", help="安装岗位包（D1：装进本地岗位库）")
    _add_common(p)
    p.add_argument("--from", dest="pack_path", required=True, help="岗位包目录（或一份 role.json）")
    p.add_argument("--reason", default="")

    p = sub.add_parser("role-packs", help="本地岗位库（含坏包与已归档的）")
    _add_common(p)
    p.add_argument("--all", action="store_true", help="含已归档（卸载不删）")
    p.add_argument("--slots", action="store_true", help="只看判断资产槽位读数（R9）")
    p.add_argument("--events", action="store_true", help="只看安装/列出/卸载的事件台账")

    p = sub.add_parser("role-pack-uninstall", help="卸载岗位包（D1：归档，不删）")
    _add_common(p)
    p.add_argument("--id", dest="pack_id", required=True)
    p.add_argument("--reason", default="")

    p = sub.add_parser("role-provenance", help="项目里的岗位从哪来（包 / 内置库）")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--role", default="", help="只看一个岗位")

    p = sub.add_parser("criteria", help="判据库（B5：每条都有确定判定形态）")
    _add_common(p)
    p.add_argument("--criterion", default="", help="只看一条判据")

    p = sub.add_parser("draft-plan", help="说一句需求 → 计划草稿（还没落成项目，等一次确认）")
    _add_common(p)
    p.add_argument("--requirement", required=True)
    p.add_argument("--workspace", default="")
    p.add_argument("--template", default="")
    p.add_argument("--confirm", action="store_true", help="一次确认并**立刻**落成项目")
    p.add_argument("--by", default=CreatedBy.USER.value)

    p = sub.add_parser("confirm-plan", help="确认一份计划（只有用户能批）")
    _add_common(p)
    p.add_argument("--plan", required=True)
    p.add_argument("--by", default=CreatedBy.USER.value)

    p = sub.add_parser("apply-plan", help="把已确认的计划落成项目 / 任职 / 任务")
    _add_common(p)
    p.add_argument("--plan", required=True)

    p = sub.add_parser("battle-map", help="作战图：谁在跑 / 卡在哪 / 产物在哪 / 谁签的字 / 下一步等谁")
    _add_common(p)
    p.add_argument("--project", required=True)

    p = sub.add_parser("needs-you", help="需要你四态（running / needs_decision / blocked_needs_help / ready_for_review）")
    _add_common(p)
    p.add_argument("--project", default="", help="给一个项目就只算它")

    p = sub.add_parser("evaluate-criteria", help="按判据库复算一件活的产物（pass/fail + 读数）")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--task", required=True)

    p = sub.add_parser("record-proposals", help="记录转正提议（只写不弹，B1）")
    _add_common(p)
    p.add_argument("--project", required=True)

    p = sub.add_parser("decide-promotion", help="转正决定（只有用户能拍板）")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--proposal", required=True)
    p.add_argument("--decision", required=True, choices=["accept", "decline"])
    p.add_argument("--by", default=CreatedBy.USER.value)

    p = sub.add_parser("remember", help="写一条记忆（三层，项目层不许写个人层）")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--layer", required=True, choices=["project", "personal", "organization"])
    p.add_argument("--content", required=True)
    p.add_argument("--agent", default="")

    p = sub.add_parser("promote-experience", help="提经验晋升（任务结束之后才允许）")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--agent", required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--content", required=True)
    p.add_argument("--target", default="personal_memory",
                   choices=["personal_memory", "skill_library"])

    p = sub.add_parser("decide-experience", help="批准/驳回经验晋升")
    _add_common(p)
    p.add_argument("--project", required=True)
    p.add_argument("--promotion", required=True)
    p.add_argument("--decision", required=True, choices=["accept", "decline"])
    p.add_argument("--by", default="review", choices=["user", "review"])

    p = sub.add_parser("roster", help="我的团队（同类项目员工聚合成一行）")
    _add_common(p)
    p.add_argument("--key", default="domain", choices=["domain", "role"])

    p = sub.add_parser("list", help="列项目")
    _add_common(p)
    p.add_argument("--all", action="store_true", help="含已归档")

    sub.add_parser("fields", help="字段来源表（生成证据文档用）")

    args = parser.parse_args(argv)

    try:
        return _run(args)
    except ProjectError as exc:
        print(f"拒绝：{exc}", file=sys.stderr)
        for problem in exc.problems:
            print(f"  - {problem}", file=sys.stderr)
        return 2


def _run(args: argparse.Namespace) -> int:  # noqa: C901 - 一个命令一个分支，直白胜过抽象
    if args.command == "judge":
        worth, reasons = ProjectService.should_start_project(
            roles_needed=args.roles,
            steps=args.steps,
            deliverables=args.deliverables,
            needs_acceptance=args.needs_acceptance,
            single_sentence=args.single_sentence,
        )
        print(json.dumps({"start_project": worth, "reasons": reasons}, ensure_ascii=False))
        return 0
    if args.command == "fields":
        print(field_provenance_text())
        return 0

    service = _build_service(args)

    if args.command == "start":
        project = service.start_project(
            args.title,
            goal=args.goal,
            workspace=args.workspace,
            owner=args.owner,
            created_by=args.created_by,
            coordinator_name=args.coordinator_name,
            criteria=args.criterion,
        )
        _print_services({"project": project, "coordinator": project.coordinator_agent_id}, args)
        return 0

    if args.command == "plan":
        roles = []
        for spec in args.role:
            bits = spec.split(":")
            roles.append(
                {
                    "id": bits[0],
                    "title": bits[1] if len(bits) > 1 else bits[0],
                    "kind": bits[2] if len(bits) > 2 else "specialist",
                }
            )
        project = service.plan_roles(args.project, roles)
        _print_services({"project": project, "roles": [r.id for r in project.roles]}, args)
        return 0

    if args.command == "add-member":
        result = service.add_member(
            args.project,
            name=args.name,
            role_id=args.role,
            domain=args.domain,
            tags=args.tag,
            skills=args.skill,
            criteria=args.criterion,
            by=args.by,
            actor=args.actor,
            reports_to=args.reports_to,
            force_new=args.force_new,
        )
        _print_services(
            {
                "agent": result["agent"],
                "matched_resident": result["matched_resident"],
                "resident": result["resident"].id if result["resident"] else "",
                "queued": result["queued"],
            },
            args,
        )
        return 0

    if args.command == "dispatch":
        result = service.dispatch(
            args.project,
            frm=args.frm,
            to=args.to,
            title=args.title,
            instructions=args.instructions,
            criteria=args.criterion,
        )
        _print_services(
            {"task": result["task"].id, "criteria_missing": result["criteria_missing"]}, args
        )
        return 0

    if args.command == "report":
        artifacts = []
        for spec in args.artifact:
            path, _, kind = spec.partition(":")
            artifacts.append({"path": path, "kind": kind})
        result = service.report(
            args.project,
            args.task,
            agent_id=args.agent,
            summary=args.summary,
            detail=args.detail,
            artifacts=artifacts,
        )
        _print_services({"task": result["task"].id, "artifacts": len(result["artifacts"])}, args)
        return 0

    if args.command == "review":
        result = service.review(
            args.project,
            args.task,
            reviewer=args.reviewer,
            verdict=args.verdict,
            reason=args.reason,
        )
        _print_services({"task": result["task"].id, "accepted": result["accepted"]}, args)
        return 0

    if args.command == "move-out":
        result = service.move_out(args.project, args.agent)
        _print_services({"agent": result["agent"].id, "archived": result["agent"].archived}, args)
        return 0

    if args.command == "archive":
        project = service.archive_project(args.project)
        _print_services({"project": project, "status": project.status}, args)
        return 0

    if args.command == "status":
        view = service.status(args.project)
        _print_services(
            {
                "project": view["project"].id,
                "members": len(view["members"]),
                "archived_members": len(view["archived_members"]),
                "tasks": view["tasks"],
                "artifacts": view["artifacts"],
                "proposals_recorded": view["proposals_recorded"],
                "needs_you": view["needs_you"],
            },
            args,
        )
        return 0

    if args.command == "messages":
        project = service.store.get(args.project)
        if args.all:
            events = project.messages
        else:
            events = service.visible_messages(args.project, args.viewer)
        if args.json:
            _dump(events)
            return 0
        for event in events:
            print(
                f"[{event.seq:>3}] {event.kind:<8} {event.frm} → {event.to} "
                f"({event.visibility}) {event.body}"
            )
        return 0

    if args.command == "ask":
        result = service.ask(
            args.project,
            frm=args.frm,
            to=args.to,
            question=args.question,
            visibility=args.visibility,
            refs={"task_id": args.task} if args.task else None,
        )
        _print_services({"message": result["message"].id, "kind": result["message"].kind}, args)
        return 0

    if args.command == "answer":
        result = service.answer(
            args.project,
            frm=args.frm,
            to=args.to,
            to_ask=args.to_ask,
            answer=args.answer,
        )
        _print_services(
            {"message": result["message"].id, "in_reply_to": result["in_reply_to"]}, args
        )
        return 0

    if args.command == "request-action":
        result = service.request_action(
            args.project,
            frm=args.frm,
            to=args.to,
            action=args.action,
            target=args.target,
            command=args.shell_command,
            rationale=args.rationale,
            task_id=args.task,
        )
        _print_services(
            {
                "message": result["message_id"],
                "action": result["request"]["class"],
                "allowed": result["approval"]["allowed"],
                "needs_user": result["approval"]["needs_user"],
                "executed": result["executed"],
                "routed_to": result["routed_to"],
                "reason": result["approval"]["reason"],
            },
            args,
        )
        return 0

    if args.command == "reviews":
        view = service.reviews(args.project)
        if args.json:
            _dump(view)
            return 0
        print(f"复查记录 {view['count']} 条（全部独立：{view['all_independent']}）")
        for row in view["reviews"]:
            print(
                f"  任务 {row['task_id']}  {row['status']:<8} 干活={row['assignee']} "
                f"复查={row['reviewer']}（{row['reviewer_name']}） 结论={row['verdict']} "
                f"独立={row['independent']} 理由={row['reason']}"
            )
            print(
                f"    会话：干活 {row['assignee_session']} / 复查 {row['reviewer_session']}"
            )
        return 0

    if args.command == "replay":
        view = service.replay(args.project)
        _print_services(
            {
                "project": view["project"],
                "events": len(view["events"]),
                "kinds": view["kinds"],
                "seq_contiguous": view["seq_contiguous"],
                "match": view["match"],
            },
            args,
        )
        if args.json:
            _dump({"replayed": view["replayed"], "live": view["live"]})
        return 0

    if args.command == "viewer-messages":
        view = service.messages_for_viewer(args.project, args.viewer)
        if args.json:
            _dump(view)
            return 0
        print(
            f"视角 {view['viewer']}（{view['role']}） 可见 {view['visible']}/{view['total']} "
            f"推送 {len(view['push'])} 条"
        )
        for row in view["messages"]:
            print(
                f"[{row['seq']:>3}] {row['kind']:<8} {row['frm']} → {row['to']} "
                f"({row['visibility']}/{row['scope']}) {row['body']}"
            )
        return 0

    if args.command == "templates":
        rows = list_templates()
        if args.template:
            rows = [row for row in rows if row["id"] == args.template]
            if not rows:
                raise ProjectError(f"模板库里没有这个模板: {args.template!r}")
        if args.json:
            _dump(rows)
            return 0
        for row in rows:
            print(f"{row['id']:<20} {row['title']}  — {row['goal_shape']}")
            for stage in row["stages"]:
                print(f"    {stage['title']:<10} 岗位={stage['role']:<16} 判据={stage['criteria']}")
        return 0

    if args.command == "roles":
        rows = list_roles()
        if args.role:
            rows = [row for row in rows if row["id"] == args.role]
            if not rows:
                raise ProjectError(f"岗位库里没有这个岗位: {args.role!r}")
        if args.json:
            _dump(rows)
            return 0
        for row in rows:
            print(f"{row['id']:<16} {row['title']:<8} 交付={row['deliverable']['kind']} "
                  f"判据={row['criteria']}")
        return 0

    if args.command == "criteria":
        rows = list_criteria()
        if args.criterion:
            rows = [row for row in rows if row["id"] == args.criterion]
            if not rows:
                raise ProjectError(f"判据库里没有这条判据: {args.criterion!r}")
        if args.json:
            _dump(rows)
            return 0
        for row in rows:
            print(f"{row['id']:<24} {row['title']:<18} 形态={row['form']} 参数={row['params']}")
        return 0

    if args.command in {"draft-plan", "confirm-plan", "apply-plan", "battle-map",
                        "needs-you", "evaluate-criteria", "role-pack-install", "role-packs",
                        "role-pack-uninstall", "role-provenance"}:
        playbook = _build_playbook(args)

        if args.command == "role-pack-install":
            result = playbook.install_role_pack(args.pack_path, reason=args.reason)
            if args.json:
                _dump({k: v for k, v in result.items() if k != "spec"})
                return 0
            print(f"装上：{result['pack_id']}@{result['version']} → {result['installed_to']}")
            print(f"清单 sha256：{result['manifest_sha256']}")
            print(f"台账：{json.dumps(result['event'], ensure_ascii=False)}")
            return 0

        if args.command == "role-packs":
            if args.events:
                rows = playbook.packs.store.events()
                if args.json:
                    _dump(rows)
                    return 0
                for row in rows:
                    print(json.dumps(row, ensure_ascii=False))
                return 0
            if args.slots:
                view = playbook.judgment_slots()
                if args.json:
                    _dump(view)
                    return 0
                print(f"槽位 {view['count']} 个，装内容的 {view['filled']} 个"
                      f"（{view['policy']}）")
                for row in view["slots"]:
                    print(f"  {row['pack_id']}:{row['role_id']}:{row['slot']} "
                          f"filled={row['filled']!r} empty={row['empty']}")
                return 0
            shelves = playbook.list_role_packs(include_archived=args.all)
            if args.json:
                _dump([{k: v for k, v in row.items() if k != "spec"} for row in shelves])
                return 0
            for row in shelves:
                state = "已装" if row["installed"] else "已归档"
                if row["ok"]:
                    print(f"{state}  {row['id']:<16} {row['version']:<8} "
                          f"{row['title']:<8} 交付={row['deliverable']['kind']} "
                          f"模板={row['templates']}")
                else:
                    print(f"{state}  {row['id']:<16} 坏包：{'；'.join(row['problems'])}")
            return 0

        if args.command == "role-pack-uninstall":
            result = playbook.archive_role_pack(args.pack_id, reason=args.reason)
            if args.json:
                _dump(result)
                return 0
            print(f"卸载（归档，不删）：{result['pack_id']}@{result['version']} → "
                  f"{result['archived_to']}")
            print(f"保留下来的文件：{result['files_kept']}")
            return 0

        if args.command == "role-provenance":
            view = playbook.role_provenance(args.project, args.role)
            if args.json:
                _dump(view)
                return 0
            for row in view["roles"]:
                origin = row["origin"]
                print(f"{row['role_id']:<16} 内置={row['in_builtin_library']} "
                      f"来源={origin.get('kind')} 包={origin.get('pack_id', '')} "
                      f"版本={origin.get('version', '')} 任务={len(row['tasks'])} "
                      f"派单留痕={len(row['dispatch_events'])}")
            return 0

        if args.command == "draft-plan":
            result = playbook.run_requirement(
                args.requirement,
                workspace=args.workspace,
                owner=args.owner,
                template_id=args.template,
                confirm=args.confirm,
                approved_by=args.by,
            )
            if args.json:
                _dump(
                    {
                        "plan": result["plan"],
                        "project": result["project"].id if result["project"] else "",
                        "tasks": len(result["plan"].tasks),
                        "awaiting": result.get("awaiting", ""),
                    }
                )
                return 0
            plan = result["plan"]
            print(f"计划 {plan.id}（模板 {plan.template_id}，状态 {plan.status}）")
            print(f"需求：{plan.requirement}")
            for stage, task in zip(plan.stages, plan.tasks):
                print(f"  {stage['title']:<10} 岗位={stage['role']:<16} "
                      f"判据={task['criteria']}")
            if result["project"] is None:
                print(f"→ 等你确认一次：python -m coworker.projects confirm-plan "
                      f"--plan {plan.id} --projects-dir ... --json")
            else:
                print(f"→ 已落成项目 {result['project'].id}（任务 {len(result['plan'].tasks)} 件）")
            return 0

        if args.command == "confirm-plan":
            plan = playbook.confirm(args.plan, approved_by=args.by)
            _print_services({"plan": plan.id, "status": plan.status, "by": plan.confirmed_by}, args)
            return 0

        if args.command == "apply-plan":
            result = playbook.apply(args.plan)
            _print_services(
                {"project": result["project"].id, "tasks": len(result["tasks"]),
                 "members": len(result["members"])},
                args,
            )
            return 0

        if args.command == "battle-map":
            view = playbook.battle_map(args.project)
            if args.json:
                _dump(view)
                return 0
            print(f"项目 {view['project']['id']}  {view['project']['title']}")
            print(f"  谁在跑：{[row['title'] + '→' + row['assignee'] for row in view['running']]}")
            print(f"  卡在哪：{view['stuck'] or '—'}")
            print(f"  产物在哪：{[row['path'] for row in view['artifacts']] or '—'}")
            print(f"  谁签的字：{[(s['task'], s['reviewer'], s['verdict']) for s in view['signatures']] or '—'}")
            print(f"  下一步等谁：{view['next_waits_on']}")
            print(f"  需要你：{view['needs_you']['state']}（投递 {len(view['needs_you']['deliveries'])} 条）")
            return 0

        if args.command == "needs-you":
            if args.project:
                view = playbook.needs_you(args.project)
                _dump(view) if args.json else print(
                    f"{view['project']}：{view['state']}（投递 {len(view['deliveries'])} 条）"
                    + ("" if view["quiet"] else f" {view['items']}")
                )
                return 0
            view = playbook.needs_you_overview()
            if args.json:
                _dump(view)
                return 0
            print(f"四态：{view['totals']}  需要你投递 {view['deliveries']} 条")
            for row in view["attention"]:
                print(f"  {row['project']}  {row['state']}  投递 {row['deliveries']}")
            return 0

        if args.command == "evaluate-criteria":
            view = playbook.evaluate_task(args.project, args.task)
            if args.json:
                _dump(view)
                return 0
            print(f"任务 {view['task_id']}：{view['passed']}/{len(view['results'])} 条判据通过")
            for row in view["results"]:
                print(f"  {'PASS' if row['passed'] else 'FAIL'}  {row['title']} "
                      f"({row['form']}) 读数={row['reading']}")
            return 0

    if args.command == "record-proposals":
        created = service.record_promotion_proposals(args.project)
        _print_services({"recorded": len(created)}, args)
        for proposal in created:
            print(
                f"（只记录，不弹窗）{proposal.domain} / {proposal.role_id} "
                f"在 {proposal.occurrences} 个项目里出现过"
            )
        return 0

    if args.command == "decide-promotion":
        result = service.decide_promotion(
            args.project, args.proposal, decision=args.decision, decided_by=args.by
        )
        _print_services(
            {
                "proposal": result["proposal"].id,
                "status": result["proposal"].status,
                "resident": result["resident"].id if result["resident"] else "",
            },
            args,
        )
        return 0

    if args.command == "remember":
        entry = service.remember(
            args.project, layer=args.layer, content=args.content, agent_id=args.agent
        )
        _print_services({"memory": entry.id, "layer": entry.layer}, args)
        return 0

    if args.command == "promote-experience":
        promotion = service.propose_promotion(
            args.project,
            agent_id=args.agent,
            task_id=args.task,
            content=args.content,
            target=args.target,
        )
        _print_services({"promotion": promotion.id, "status": promotion.status}, args)
        return 0

    if args.command == "decide-experience":
        result = service.decide_promotion_proposal(
            args.project, args.promotion, decision=args.decision, decided_by=args.by
        )
        _print_services(
            {
                "promotion": result["promotion"].id,
                "status": result["promotion"].status,
                "memory": result["memory"].id if result["memory"] else "",
            },
            args,
        )
        return 0

    if args.command == "roster":
        rows = service.roster(key=args.key)
        if args.json:
            _dump(rows)
            return 0
        for row in rows:
            print(
                f"{row['tenure']:<9} {row['label']:<16} ×{row['count']:<3} "
                f"(归档 {row['archived']}) 项目 {len(row['projects'])}"
            )
        return 0

    if args.command == "list":
        projects = service.store.list(include_archived=args.all)
        if args.json:
            _dump(projects)
            return 0
        for project in projects:
            open_tasks = sum(
                1 for t in project.tasks if t.status != TaskStatus.ACCEPTED.value
            )
            print(
                f"{project.id}  {project.status:<8} members={len(project.agents):<3} "
                f"tasks={len(project.tasks):<3} open={open_tasks:<3} {project.title}"
            )
        return 0

    raise SystemExit(f"未知命令: {args.command}")  # pragma: no cover

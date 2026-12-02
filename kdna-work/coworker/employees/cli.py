"""CLI for the employee object / roster (phase 1 ② minimum usable surface).

    python -m coworker.employees list [--all] [--json]
    python -m coworker.employees show <id> [--json]
    python -m coworker.employees create --name "Ops" --persona ops [options]
    python -m coworker.employees update <id> [options]
    python -m coworker.employees archive <id>
    python -m coworker.employees resolve <id> [--json]      # model/mode/tools resolution
    python -m coworker.employees budget <id> [--json]       # metered spend vs declared budget
    python -m coworker.employees migrate [--dry-run] [--persona ID]…
    python -m coworker.employees fields [--json]            # design-doc §3 field provenance

Exit codes: ``0`` ok · ``2`` invalid input (each problem printed on its own line) ·
``3`` unknown employee/persona · ``4`` the employee's pinned model does not resolve.
Nothing here prints credentials: provider availability is reported as a boolean.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .models import (
    FIELD_SOURCES,
    Employee,
    EmployeeError,
    WorkHours,
    WorkWindow,
    provider_prefix,
)
from .store import EmployeeStore

EXIT_OK = 0
EXIT_INVALID = 2
EXIT_UNKNOWN = 3
EXIT_UNRESOLVED_MODEL = 4

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


# --------------------------------------------------------------------------- #
# environment wiring (read-only collaborators)
# --------------------------------------------------------------------------- #
def build_store(*, with_usage: bool = False) -> EmployeeStore:
    """The store wired to this machine's state: persona registry, the automation DB when it
    already exists (reads only — the CLI never creates it) and the usage ledger."""
    from ..automation.store import TaskStore
    from ..personas.registry import PersonaRegistry
    from ..secrets import state_dir

    base = state_dir()
    store = EmployeeStore(base / "employees.json", personas=PersonaRegistry(state_path=base / "personas.json"))
    automation_db = base / "automation.db"
    if automation_db.is_file():
        try:
            store.task_store = TaskStore(automation_db)
        except Exception:  # noqa: BLE001 — a locked/broken DB must not break the roster CLI
            store.task_store = None
    if with_usage:
        try:
            from ..usage import UsageLedger

            store.usage_ledger = UsageLedger()
        except Exception:  # noqa: BLE001
            store.usage_ledger = None
    return store


def provider_available() -> Any:
    """``Callable[[str], bool]``: is the provider behind this model configured?

    Reads the secret store (never prints from it). Keyless providers are not the same as
    present: Ollama counts as available only when a local server actually answers — the same
    rule (and the same localhost→127.0.0.1 probe) the manager applies, so the CLI and the
    session path never disagree about a phantom local model."""
    from ..providers.registry import descriptor_configured, get_descriptor
    from ..secrets import SecretStore

    secrets = SecretStore()
    cache: dict[str, bool] = {}

    def check(model: str) -> bool:
        name = provider_prefix(model) or "openai"
        if name in cache:
            return cache[name]
        descriptor = get_descriptor(name)
        if descriptor is None:
            result = False
        elif not descriptor.needs_key:
            # B1c: probe with the localhost→127.0.0.1 fallback (::1-first resolution otherwise
            # times out against an IPv4-only Ollama).
            from ..tools.ollama_setup import server_alive

            profile = secrets.get("provider:ollama") or {}
            base = (profile.get("base_url") or "http://127.0.0.1:11434").strip().rstrip("/")
            if base.endswith("/v1"):
                base = base[: -len("/v1")]
            result = bool(server_alive(base, timeout=0.8))
        else:
            result = descriptor_configured(descriptor, secrets.get(f"provider:{name}") or {})
        cache[name] = result
        return result

    return check


def model_defaults() -> tuple[str, str]:
    """(global default model from ``prefs.json``, first connected provider's recommended
    model). Mirrors the manager's own resolution without constructing a SessionManager."""
    from ..providers.registry import provider_descriptors
    from ..secrets import state_dir

    prefs_path = state_dir() / "prefs.json"
    global_default = ""
    try:
        prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
        global_default = str(prefs.get("default_model") or "")
    except (OSError, json.JSONDecodeError, AttributeError):
        global_default = ""

    connected = ""
    check = provider_available()
    for descriptor in provider_descriptors():
        if not descriptor.recommended_model:
            continue
        model = (
            descriptor.recommended_model
            if descriptor.name == "openai"
            else f"{descriptor.name}:{descriptor.recommended_model}"
        )
        if check(model):
            connected = model
            break
    return global_default, connected


# --------------------------------------------------------------------------- #
# flag parsing
# --------------------------------------------------------------------------- #
def parse_work_hours(text: str, *, timezone: str, enabled: bool) -> WorkWindow:
    """``"mon-fri 09:00-18:00"`` / ``"mon,wed 09:00-12:30"`` / ``"* 00:00-23:59"``."""
    parts = (text or "").split()
    if len(parts) != 2:
        raise EmployeeError(
            f"work hours {text!r} must look like 'mon-fri 09:00-18:00'"
        )
    days = _parse_days(parts[0])
    window = parts[1].split("-")
    if len(window) != 2:
        raise EmployeeError(
            f"work hours {text!r} must carry a start-end span like 09:00-18:00"
        )
    return WorkWindow(days=days, start=window[0], end=window[1])


def _parse_days(spec: str) -> list[str]:
    if spec.strip() in ("*", "all"):
        return list(_DAYS)
    out: list[str] = []
    for chunk in spec.split(","):
        chunk = chunk.strip().lower()
        if not chunk:
            continue
        if "-" in chunk:
            start, _, end = chunk.partition("-")
            if start not in _DAYS or end not in _DAYS:
                raise EmployeeError(f"unknown day range {chunk!r}; use {list(_DAYS)}")
            first, last = _DAYS.index(start), _DAYS.index(end)
            if first > last:
                raise EmployeeError(f"day range {chunk!r} runs backwards")
            out.extend(_DAYS[first : last + 1])
        else:
            if chunk not in _DAYS:
                raise EmployeeError(f"unknown day {chunk!r}; use {list(_DAYS)}")
            out.append(chunk)
    return sorted(set(out), key=_DAYS.index)


def _payload_from_args(args: argparse.Namespace, *, creating: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {}

    def put(key: str, value: Any) -> None:
        if value is not None:
            payload[key] = value

    put("id", getattr(args, "employee_id", None))
    put("name", getattr(args, "name", None))
    put("persona", getattr(args, "persona", None))
    put("role", getattr(args, "role", None))
    put("domain", getattr(args, "domain", None))
    put("icon", getattr(args, "icon", None))
    put("owner", getattr(args, "owner", None))
    put("workspace", getattr(args, "workspace", None))
    put("model", getattr(args, "model", None))
    put("model_fallback", getattr(args, "model_fallback", None))
    put("vision_model", getattr(args, "vision_model", None))
    put("permission_mode", getattr(args, "permission_mode", None))
    put("memory_namespace", getattr(args, "memory_namespace", None))
    put("tools", getattr(args, "tool", None))
    put("skills", getattr(args, "skill", None))
    put("tags", getattr(args, "tag", None))
    put("criteria", getattr(args, "criteria", None))
    put("routines", getattr(args, "routine", None))
    put("channels", getattr(args, "channel", None))
    if getattr(args, "disabled", False):
        payload["enabled"] = False
    if getattr(args, "enabled", False):
        payload["enabled"] = True

    roots = []
    for root in getattr(args, "extra_root", None) or []:
        roots.append({"path": root, "writable": False, "label": Path(root).name})
    for root in getattr(args, "extra_root_rw", None) or []:
        roots.append({"path": root, "writable": True, "label": Path(root).name})
    if roots:
        payload["extra_roots"] = roots

    budget: dict[str, Any] = {}
    if getattr(args, "budget_tokens", None) is not None:
        budget["max_tokens"] = args.budget_tokens
    if getattr(args, "budget_calls", None) is not None:
        budget["max_calls"] = args.budget_calls
    if getattr(args, "budget_window", None):
        budget["window"] = args.budget_window
    if budget:
        payload["budget"] = budget

    windows = [
        parse_work_hours(
            text,
            timezone=getattr(args, "work_hours_tz", None) or "local",
            enabled=True,
        ).to_dict()
        for text in getattr(args, "work_hours", None) or []
    ]
    if windows or getattr(args, "work_hours_tz", None) or getattr(args, "pause", False):
        hours = WorkHours(
            enabled=bool(windows),
            timezone=getattr(args, "work_hours_tz", None) or "local",
            paused=bool(getattr(args, "pause", False)),
            windows=[WorkWindow.from_dict(w) for w in windows],
        )
        payload["work_hours"] = hours.to_dict()
    if getattr(args, "resume", False):
        payload["work_hours"] = {**(payload.get("work_hours") or {}), "paused": False}

    for field in getattr(args, "clear", None) or []:
        payload[field] = None
    if creating and "id" not in payload and not payload.get("name"):
        raise EmployeeError("create needs a --name (or an explicit --id)")
    return payload


def _add_common_flags(parser: argparse.ArgumentParser, *, creating: bool) -> None:
    parser.add_argument("--id", dest="employee_id", help="employee id (default: slug of --name)")
    parser.add_argument("--name", help="display name")
    parser.add_argument("--persona", help="template persona id this employee is born from")
    parser.add_argument("--role", help="role line (defaults to the persona tagline)")
    parser.add_argument(
        "--domain",
        help="领域（「优先雇佣同类常驻员工」的硬闸门之一；不填则不参与自动匹配）",
    )
    parser.add_argument(
        "--tag",
        action="append",
        metavar="LABEL",
        help="能力标签（参与匹配排序，repeatable）",
    )
    parser.add_argument(
        "--criteria",
        action="append",
        metavar="JUDGEMENT",
        help="判据「怎么算做得好」（随聘用进入项目，repeatable）",
    )
    parser.add_argument("--icon", help="icon override")
    parser.add_argument("--owner", help="who owns this employee (free text)")
    parser.add_argument("--workspace", help="primary workspace (absolute path)")
    parser.add_argument("--extra-root", action="append", metavar="PATH", help="extra read-only folder (repeatable)")
    parser.add_argument("--extra-root-rw", action="append", metavar="PATH", help="extra read-write folder (repeatable)")
    parser.add_argument("--model", help="PINNED model (e.g. ollama:qwen3.5:4b). Empty = unpinned")
    parser.add_argument(
        "--model-fallback",
        choices=["strict", "global_default"],
        help="what to do when the pinned model's provider is not configured (default: strict)",
    )
    parser.add_argument("--vision-model", help="pinned vision model (image caption fallback)")
    parser.add_argument("--mode", dest="permission_mode", help="default permission mode for new sessions")
    parser.add_argument("--tool", action="append", metavar="CAPABILITY", help="narrow the tool face (repeatable)")
    parser.add_argument(
        "--channel",
        action="append",
        metavar="CHANNEL[:TARGET][@INBOX]",
        help="channel binding, e.g. slack:C0123@ops or in-app (repeatable)",
    )
    parser.add_argument("--memory-namespace", dest="memory_namespace", help="memory namespace (default: employee:<id>)")
    parser.add_argument("--skill", action="append", metavar="NAME", help="skill in this employee's menu (repeatable)")
    parser.add_argument("--routine", action="append", metavar="TASK_ID", help="automation id owned by this employee (repeatable)")
    parser.add_argument(
        "--work-hours",
        action="append",
        metavar="'mon-fri 09:00-18:00'",
        help="on-duty window (repeatable)",
    )
    parser.add_argument("--work-hours-tz", dest="work_hours_tz", help="IANA zone for the windows (default: local)")
    parser.add_argument("--pause", action="store_true", help="mark the employee as paused")
    parser.add_argument("--resume", action="store_true", help="clear the paused mark")
    parser.add_argument("--budget-tokens", type=int, help="visible token ceiling (warn only)")
    parser.add_argument("--budget-calls", type=int, help="visible call ceiling (warn only)")
    parser.add_argument(
        "--budget-window",
        choices=["day", "week", "month", "total"],
        help="budget window (default: day)",
    )
    parser.add_argument("--disabled", action="store_true", help="create/leave it disabled")
    parser.add_argument("--enabled", action="store_true", help="(re-)enable the employee")
    if not creating:
        parser.add_argument(
            "--clear",
            action="append",
            choices=[
                "model", "vision_model", "permission_mode", "workspace",
                "memory_namespace", "owner", "tools", "skills", "routines",
                "channels", "extra_roots", "work_hours", "budget", "domain",
                "tags", "criteria",
            ],
            help="clear a field (repeatable)",
        )


# --------------------------------------------------------------------------- #
# rendering
# --------------------------------------------------------------------------- #
def _print_problems(problems: list[str]) -> None:
    for problem in problems:
        print(f"  - {problem}", file=sys.stderr)


def _fmt_time(value: Any) -> str:
    try:
        return datetime.fromtimestamp(float(value)).astimezone().strftime("%Y-%m-%d %H:%M %Z")
    except (TypeError, ValueError, OSError):
        return "-"


def _print_employee(employee: Employee, view: dict[str, Any]) -> None:
    model = view["model"]
    print(f"{employee.id}  {employee.name}")
    print(f"  persona      {employee.persona}"
          + ("" if employee.source == "explicit" else "   (derived default employee — no roster record)"))
    print(f"  role         {view['role'] or '-'}")
    print(f"  domain       {view['domain'] or '(unset — 不参与项目层的自动匹配)'}")
    print(f"  tags         {view['tags'] or '(none)'}")
    print(f"  criteria     {view['criteria'] or '(none)'}")
    print(f"  workspace    {employee.workspace or '(unbound — the session provisions a scratch)'}")
    for root in employee.extra_roots:
        print(f"    + root     {root.get('label') or Path(str(root.get('path', ''))).name}"
              f"  {'rw' if root.get('writable') else 'ro'}  {root.get('path')}")
    pin = model["model"] if model["ok"] else "(unresolved)"
    print(f"  model        {pin}   [source: {model['source']}"
          + (f", pinned: {model['pinned']}" if model["pinned"] else "") + "]")
    for problem in model["problems"]:
        print(f"    ! {problem}")
    for warning in model["warnings"]:
        print(f"    ! {warning}")
    rec = view["recommended_models"]
    if rec:
        print(f"  recommended  {rec}   [persona advice only — never applied automatically]")
    print(f"  mode         {view['mode']['value']}   [source: {view['mode']['source']}]")
    print(f"  tools        {view['tools']['value'] or '(none)'}   [source: {view['tools']['source']}]")
    print(f"  channels     {[c['channel'] + (':' + c['target'] if c['target'] else '') for c in view['channels']] or '(none)'}")
    print(f"  memory       {view['memory_namespace']}")
    print(f"  skills       {view['skills']['value'] or '(none)'}   [source: {view['skills']['source']}]")
    print(f"  routines     {view['routines'] or '(none)'}")
    print(f"  work hours   {employee.work_hours.text()}")
    print(f"  budget       {employee.budget.text()}")
    print(f"  owner        {employee.owner or '-'}")
    state = "archived" if employee.archived else ("enabled" if employee.enabled else "disabled")
    print(f"  state        {state}   (created {_fmt_time(employee.created_at)}, updated {_fmt_time(employee.updated_at)})")
    problems = view.get("problems") or []
    if problems:
        print("  problems:")
        _print_problems(problems)


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #
def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m coworker.employees", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="list the roster")
    p_list.add_argument("--all", action="store_true", help="include archived employees")
    p_list.add_argument("--json", action="store_true")

    p_show = sub.add_parser("show", help="show one employee (raw + resolved)")
    p_show.add_argument("employee")
    p_show.add_argument("--json", action="store_true")

    p_create = sub.add_parser("create", help="create an employee")
    _add_common_flags(p_create, creating=True)
    p_create.add_argument("--json", action="store_true")

    p_update = sub.add_parser("update", help="update an employee")
    p_update.add_argument("employee")
    _add_common_flags(p_update, creating=False)
    p_update.add_argument("--json", action="store_true")

    p_archive = sub.add_parser("archive", help="archive (soft-delete) an employee")
    p_archive.add_argument("employee")

    p_resolve = sub.add_parser("resolve", help="model/mode/tools resolution for an employee")
    p_resolve.add_argument("employee")
    p_resolve.add_argument("--json", action="store_true")

    p_budget = sub.add_parser("budget", help="metered spend vs the declared budget (warn only)")
    p_budget.add_argument("employee")
    p_budget.add_argument("--json", action="store_true")

    p_migrate = sub.add_parser("migrate", help="materialize explicit employees for personas in use")
    p_migrate.add_argument("--dry-run", action="store_true")
    p_migrate.add_argument("--persona", action="append", dest="personas")
    p_migrate.add_argument("--json", action="store_true")

    p_fields = sub.add_parser("fields", help="field provenance (design doc §3)")
    p_fields.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    try:
        if args.command == "fields":
            rows = [{"field": f, "status": s, "source": src} for f, s, src in FIELD_SOURCES]
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            else:
                for field, status, source in FIELD_SOURCES:
                    print(f"{field:<16} {status:<14} {source}")
            return EXIT_OK

        store = build_store(with_usage=args.command == "budget")
        global_default, connected_default = model_defaults() if args.command in ("show", "resolve") else ("", "")

        if args.command == "list":
            employees = store.list(include_archived=args.all)
            if args.json:
                print(json.dumps([e.to_dict() | {"source": e.source} for e in employees], ensure_ascii=False, indent=2))
                return EXIT_OK
            if not employees:
                print("(no employees — `employees list --all` shows archived ones; "
                      "`employees migrate` materializes the personas already in use)")
                return EXIT_OK
            for employee in employees:
                state = "archived" if employee.archived else ("enabled" if employee.enabled else "disabled")
                pin = employee.model or "unpinned"
                print(f"{employee.id:<20} {employee.name:<24} persona={employee.persona:<10} "
                      f"model={pin:<28} {state}")
            return EXIT_OK

        if args.command == "show":
            view = store.resolved(args.employee, global_default=global_default,
                                  connected_default=connected_default,
                                  provider_available=provider_available())
            if args.json:
                print(json.dumps(view, ensure_ascii=False, indent=2))
            else:
                _print_employee(store.resolve(args.employee), view)
            return EXIT_OK if view["model"]["ok"] else EXIT_UNRESOLVED_MODEL

        if args.command == "create":
            payload = _payload_from_args(args, creating=True)
            employee = store.create(payload)
            if args.json:
                print(json.dumps(employee.to_dict(), ensure_ascii=False, indent=2))
            else:
                print(f"created employee {employee.id!r} (persona {employee.persona}) "
                      f"→ {store.path}")
                if employee.id in set(store.persona_ids()):
                    print(f"note: id {employee.id!r} also names a persona — the explicit "
                          "employee now wins when a session asks for that agent")
            return EXIT_OK

        if args.command == "update":
            payload = _payload_from_args(args, creating=False)
            if not payload:
                raise EmployeeError("update needs at least one field to change")
            employee = store.update(args.employee, payload)
            if args.json:
                print(json.dumps(employee.to_dict(), ensure_ascii=False, indent=2))
            else:
                print(f"updated employee {employee.id!r}")
            return EXIT_OK

        if args.command == "archive":
            employee = store.archive(args.employee)
            print(f"archived employee {employee.id!r} (the record is kept; "
                  f"`employees list --all` still shows it)")
            return EXIT_OK

        if args.command == "resolve":
            view = store.resolved(args.employee, global_default=global_default,
                                  connected_default=connected_default,
                                  provider_available=provider_available())
            if args.json:
                print(json.dumps(view, ensure_ascii=False, indent=2))
            else:
                model = view["model"]
                print(f"{view['id']}: model={model['model'] or '(unresolved)'} "
                      f"[{model['source']}]")
                print(f"  pinned       {model['pinned'] or '(none)'}")
                print(f"  fallback     {store.resolve(args.employee).model_fallback}")
                print(f"  recommended  {view['recommended_models'] or '(none)'}  "
                      "[advice only — never applied]")
                print(f"  mode         {view['mode']['value']} [{view['mode']['source']}]")
                print(f"  tools        {view['tools']['value']} [{view['tools']['source']}]")
                for problem in model["problems"]:
                    print(f"  ! {problem}")
                for warning in model["warnings"]:
                    print(f"  ! {warning}")
            return EXIT_OK if view["model"]["ok"] else EXIT_UNRESOLVED_MODEL

        if args.command == "budget":
            report = store.budget_report(args.employee)
            if args.json:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                budget = report["budget"]
                print(f"{report['employee']}: budget "
                      f"tokens={budget['max_tokens']} calls={budget['max_calls']} "
                      f"window={budget['window']} on_exceed={budget['on_exceed']}")
                measured = report["measured"]
                print(f"  measured (this {budget['window']}): calls={measured['calls']} "
                      f"tokens={measured['total_tokens']}"
                      + (f" unknown_calls={measured['unknown_calls']}" if measured["unknown_calls"] else ""))
                print(f"  over: {report['over']}  (a report, never a gate — the ledger keeps counting)")
                if report.get("error"):
                    print(f"  ! {report['error']}")
            return EXIT_OK

        if args.command == "migrate":
            result = store.migrate(persona_ids=args.personas, dry_run=args.dry_run)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                verb = "would create" if result["dry_run"] else "created"
                print(f"{verb}: {result['created'] or '(nothing)'}")
                print(f"  already present: {result['skipped_existing'] or '(none)'}")
                print(f"  roster size: {result['roster_size']}  → {result['path']}")
            return EXIT_OK

    except EmployeeError as exc:
        print(str(exc), file=sys.stderr)
        _print_problems(exc.problems if exc.problems != [str(exc)] else [])
        unknown = "unknown employee" in str(exc)
        return EXIT_UNKNOWN if unknown else EXIT_INVALID

    parser.print_help()
    return EXIT_INVALID


if __name__ == "__main__":  # pragma: no cover — exercised via subprocess in the evidence run
    raise SystemExit(main())

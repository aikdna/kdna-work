"""Employee store — where the roster lives, and what happens to data that predates it.

**Path / format.** ``state_dir()/employees.json`` (``$COWORKER_STATE_DIR`` overrides the
directory), one file, mode 0600, written atomically (tmp + ``os.replace``) with the previous
generation kept as ``employees.json.bak``::

    {"version": 1, "updated_at": 1758..., "employees": [ {…Employee.to_dict()…} ]}

It is a *new* file next to the existing state (``personas.json``, ``inbox.json``,
``automation.db``, ``prefs.json``). Nothing else is rewritten: creating, updating or
archiving an employee never opens the session store, the automation DB or the inbox.

**Old data (no employee field).** Existing installs have no ``employees.json`` and sessions
carry no ``employee_id``. The rule is *no migration required*:

1. reading an employee id that has no explicit record returns a **derived default employee**
   whose ``id`` equals the persona id — so a session whose ``agent`` is ``cowork`` is already
   the employee ``cowork``, with no write anywhere;
2. ``resolve()`` never fails for a known persona id, so every existing session/automation
   keeps working exactly as before;
3. ``migrate()`` is **additive and idempotent**: it materializes explicit employee records
   for the personas actually in use (``--dry-run`` shows the plan), copying the persona's
   defaults with an empty pin and an empty mode override so the materialized record changes
   no behavior; it never overwrites an existing employee and never deletes one.

**Precedence.** An *explicit* employee whose id equals a persona id (what ``migrate``
produces) shadows that persona for session creation — that is the point of materializing the
default employee. Derived employees are never persisted and never shadow anything.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

from .models import (
    Budget,
    ChannelBinding,
    Employee,
    EmployeeError,
    ModelResolution,
    WorkHours,
    resolve_model,
    resolved_view,
    validate_intrinsic,
)

SCHEMA_VERSION = 1

_LIST_FIELDS = {
    "tools", "channels", "skills", "routines", "extra_roots", "tags", "criteria"
}
_CLEARABLE = {
    "model": "",
    "vision_model": "",
    "permission_mode": "",
    "workspace": "",
    "memory_namespace": "",
    "owner": "",
}


class EmployeeStore:
    """The roster. Thread-safe for the same lifetime reason the rest of the state is: one
    process owns ``~/.kdnawork/state`` (plan §4.3 P-state), but the request handler and the
    CLI can both touch the roster inside it."""

    def __init__(
        self,
        path: Optional[str | Path] = None,
        *,
        personas: Any = None,
        task_store: Any = None,
        usage_ledger: Any = None,
    ) -> None:
        if path is None:
            from ..secrets import state_dir

            path = state_dir() / "employees.json"
        self.path = Path(path)
        self.personas = personas
        # Optional collaborators used for *validation and read-only views* only. An employee
        # never writes through them: routines stay owned by the automation store.
        self.task_store = task_store
        self.usage_ledger = usage_ledger
        self._lock = threading.Lock()

    # -- persistence ------------------------------------------------------------
    def _read(self) -> list[Employee]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, json.JSONDecodeError) as exc:
            raise EmployeeError(
                f"employee roster {self.path} is unreadable ({exc.__class__.__name__}); "
                "fix or remove the file (a previous generation is kept next to it as "
                f"{self.path.name}.bak)"
            ) from exc
        if not isinstance(raw, dict) or not isinstance(raw.get("employees"), list):
            raise EmployeeError(
                f"employee roster {self.path} is malformed: expected a JSON object with an "
                "'employees' list"
            )
        return [Employee.from_dict(item) for item in raw["employees"] if isinstance(item, dict)]

    def _write(self, employees: Sequence[Employee]) -> None:
        payload = {
            "version": SCHEMA_VERSION,
            "updated_at": time.time(),
            "employees": [e.to_dict() for e in employees],
        }
        data = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, 0o600)
            if self.path.exists():
                # One previous generation, next to the live file — recoverable after a bad edit.
                shutil.copy2(self.path, self.path.with_name(f"{self.path.name}.bak"))
                os.chmod(self.path.with_name(f"{self.path.name}.bak"), 0o600)
            os.replace(tmp, self.path)
            _fsync_dir(self.path.parent)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    # -- reads ------------------------------------------------------------------
    def list(self, *, include_archived: bool = False) -> list[Employee]:
        with self._lock:
            employees = self._read()
        if include_archived:
            return employees
        return [e for e in employees if not e.archived]

    def get(self, employee_id: str) -> Optional[Employee]:
        """The explicit employee with this id, or None. Never derives (see ``resolve``)."""
        for employee in self.list(include_archived=True):
            if employee.id == employee_id:
                return employee
        return None

    def get_or_none(self, employee_id: str) -> Optional[Employee]:
        """Alias kept explicit for callers that read badly with a bare ``get``."""
        return self.get(employee_id)

    def known_ids(self, *, include_archived: bool = True) -> list[str]:
        return sorted(e.id for e in self.list(include_archived=include_archived))

    def resolve(self, handle: str) -> Employee:
        """Resolve an id used by a session/automation/CLI into an employee.

        An explicit record wins; otherwise a known persona id resolves to its derived default
        employee (legacy data keeps working with no migration). Unknown → ``EmployeeError``.
        """
        if not handle:
            raise EmployeeError("no employee or persona id given")
        explicit = self.get(handle)
        if explicit is not None:
            return explicit
        entry = self.persona_entry(handle)
        if entry is not None:
            return Employee.derived(
                handle,
                name=str(getattr(entry, "name", "") or handle),
                workspace="",
            )
        options = sorted(set(self.known_ids()) | set(self.persona_ids()))
        raise EmployeeError(
            f"unknown employee or persona {handle!r}; known: {options or '(none)'} "
            "(create one with `employees create`)"
        )

    # -- persona registry (optional collaborator) -------------------------------
    def persona_ids(self) -> list[str]:
        if self.personas is None:
            return []
        ids = getattr(self.personas, "ids", None)
        try:
            return list(ids() if callable(ids) else ids or [])
        except Exception:  # noqa: BLE001 — a broken registry must not break reads
            return []

    def persona_entry(self, persona_id: str) -> Any:
        if self.personas is None:
            return None
        getter = getattr(self.personas, "get", None)
        if not callable(getter):
            return None
        try:
            return getter(persona_id)
        except KeyError:
            return None

    # -- validation -------------------------------------------------------------
    def validate(self, employee: Employee) -> list[str]:
        """Every problem with this employee, human-readable. Empty list == valid."""
        problems = validate_intrinsic(employee)

        if self.personas is not None and employee.persona:
            entry = self.persona_entry(employee.persona)
            if entry is None:
                problems.append(
                    f"persona {employee.persona!r} is not installed; known personas: "
                    f"{sorted(self.persona_ids())}"
                )
            elif employee.tools:
                declared = set(getattr(entry, "tools", []) or [])
                extra = sorted(set(employee.tools) - declared)
                if extra:
                    problems.append(
                        f"tools {extra} are outside persona {employee.persona!r}'s declared "
                        f"capability face {sorted(declared)} — an employee may narrow the "
                        "tool face, never widen it (identity grants no capability)"
                    )

        if self.task_store is not None and employee.routines:
            known = {t.id for t in self.task_store.list()}
            missing = sorted(set(employee.routines) - known)
            if missing:
                problems.append(
                    f"routines {missing} are not known automations; known task ids: "
                    f"{sorted(known)}"
                )

        return problems

    def _require_valid(self, employee: Employee, *, context: str) -> None:
        problems = self.validate(employee)
        if problems:
            raise EmployeeError(
                f"invalid employee: {context}",
                problems,
            )

    # -- writes -----------------------------------------------------------------
    def create(
        self,
        data: dict[str, Any],
        *,
        now: Optional[float] = None,
    ) -> Employee:
        """Create an employee from field values (the CLI/API payload shape)."""
        with self._lock:
            employees = self._read()
            if not str(data.get("id", "") or "").strip():
                data = {**data, "id": _slug(str(data.get("name", "")))}
            employee = _from_payload(data)
            if any(e.id == employee.id for e in employees):
                raise EmployeeError(
                    f"employee {employee.id!r} already exists "
                    "(update it, or pick another id)"
                )
            stamp = now if now is not None else time.time()
            employee.created_at = stamp
            employee.updated_at = stamp
            self._require_valid(employee, context=f"create {employee.id!r}")
            employees.append(employee)
            self._write(employees)
            return employee

    def update(
        self,
        employee_id: str,
        changes: dict[str, Any],
        *,
        now: Optional[float] = None,
    ) -> Employee:
        """Patch an employee. Only the provided keys change; ``None`` clears a clearable
        scalar; an empty list clears a list field."""
        with self._lock:
            employees = self._read()
            index = next((i for i, e in enumerate(employees) if e.id == employee_id), None)
            if index is None:
                raise EmployeeError(f"unknown employee {employee_id!r}")
            current = employees[index]
            payload = current.to_dict()
            for key, value in changes.items():
                if key in ("id", "source"):
                    continue
                if key in _LIST_FIELDS:
                    payload[key] = list(value or [])
                elif value is None:
                    # An explicit clear: scalars go back to their default spelling, nested
                    # objects to their empty default, anything else is dropped.
                    if key in _CLEARABLE:
                        payload[key] = _CLEARABLE[key]
                    elif key in ("work_hours", "budget"):
                        payload[key] = {}
                    else:
                        payload.pop(key, None)
                elif value is not None:
                    payload[key] = value
            candidate = _from_payload(payload)
            candidate.created_at = current.created_at
            candidate.updated_at = now if now is not None else time.time()
            self._require_valid(candidate, context=f"update {employee_id!r}")
            employees[index] = candidate
            self._write(employees)
            return candidate

    def archive(
        self, employee_id: str, *, now: Optional[float] = None
    ) -> Employee:
        """Soft delete: the record is kept (never dropped) and hidden from the roster.

        Archiving is the sanctioned removal — the plan's "只归档不删除" discipline applied to
        employees — so a session that ran as this employee stays explainable afterwards.
        """
        with self._lock:
            employees = self._read()
            index = next((i for i, e in enumerate(employees) if e.id == employee_id), None)
            if index is None:
                raise EmployeeError(f"unknown employee {employee_id!r}")
            if employees[index].archived:
                raise EmployeeError(f"employee {employee_id!r} is already archived")
            employees[index].archived = True
            employees[index].enabled = False
            employees[index].updated_at = now if now is not None else time.time()
            self._write(employees)
            return employees[index]

    # -- migration --------------------------------------------------------------
    def migrate(
        self,
        *,
        persona_ids: Optional[Iterable[str]] = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Materialize explicit employees for personas that are actually in use.

        Additive and idempotent: existing employees are left untouched, nothing is deleted,
        and the created records carry an empty pin + empty mode override so the effective
        behavior of every existing session is unchanged.
        """
        wanted = sorted(set(persona_ids if persona_ids is not None else self.persona_ids()))
        with self._lock:
            employees = self._read()
            have = {e.id for e in employees}
            created: list[Employee] = []
            for persona_id in wanted:
                if persona_id in have or not persona_id:
                    continue
                entry = self.persona_entry(persona_id)
                if entry is None and self.personas is not None:
                    continue
                created.append(
                    Employee.derived(
                        persona_id,
                        name=str(getattr(entry, "name", "") or persona_id),
                    )
                )
            if created and not dry_run:
                employees.extend(created)
                self._write(employees)
        return {
            "dry_run": dry_run,
            "created": [e.id for e in created],
            "skipped_existing": sorted(set(wanted) & have),
            "roster_size": len(employees),
            "path": str(self.path),
        }

    # -- resolved views ---------------------------------------------------------
    def resolved(
        self,
        handle: str,
        *,
        global_default: str = "",
        connected_default: str = "",
        provider_available: Optional[Callable[[str], bool]] = None,
    ) -> dict[str, Any]:
        employee = self.resolve(handle)
        entry = self.persona_entry(employee.persona)
        view = resolved_view(
            employee,
            persona=entry,
            global_default=global_default,
            connected_default=connected_default,
            provider_available=provider_available,
            routines=self.routines_for(employee),
        )
        view["problems"] = self.validate(employee)
        return view

    def resolve_model(
        self,
        handle: str,
        *,
        global_default: str = "",
        connected_default: str = "",
        provider_available: Optional[Callable[[str], bool]] = None,
    ) -> ModelResolution:
        return resolve_model(
            self.resolve(handle),
            global_default=global_default,
            connected_default=connected_default,
            provider_available=provider_available,
        )

    def routines_for(self, employee: Employee) -> list[str]:
        """Task ids owned by this employee: the declared list plus the reverse index from the
        automation store (``ScheduledTask.employee``), so either direction is visible."""
        owned = list(employee.routines)
        if self.task_store is not None:
            try:
                tasks = self.task_store.list()
            except Exception:  # noqa: BLE001 — a missing/broken store must not break `show`
                tasks = []
            for task in tasks:
                if getattr(task, "employee", "") == employee.id and task.id not in owned:
                    owned.append(task.id)
        return owned

    def budget_report(self, handle: str) -> dict[str, Any]:
        """Metered spend for this employee (phase-0 ledger) vs the declared budget.

        Visibility only: ``over`` is a report, not a gate — the ledger keeps counting and no
        turn is ever interrupted (plan §1 invariant #4)."""
        employee = self.resolve(handle)
        report: dict[str, Any] = {
            "employee": employee.id,
            "budget": employee.budget.to_dict(),
            "measured": {"calls": 0, "total_tokens": 0, "unknown_calls": 0},
            "over": False,
            "ledger": None,
        }
        ledger = self.usage_ledger
        if ledger is None:
            try:
                from ..usage import UsageLedger

                ledger = UsageLedger()
            except Exception:  # noqa: BLE001 — no ledger yet (fresh install) is not an error
                return report
        report["ledger"] = str(getattr(ledger, "path", "") or "")
        try:
            summary = ledger.summary(
                employee=employee.id,
                window=("day" if employee.budget.window == "day" else None),
                group_by="day",
            )
        except Exception as exc:  # noqa: BLE001
            report["error"] = f"usage ledger unavailable: {exc.__class__.__name__}"
            return report
        totals = summary.get("totals", {})
        report["measured"] = {
            "calls": totals.get("calls", 0),
            "total_tokens": totals.get("total_tokens", 0),
            "unknown_calls": totals.get("unknown_calls", 0),
        }
        budget = employee.budget
        if budget.max_calls is not None and report["measured"]["calls"] > budget.max_calls:
            report["over"] = True
        if budget.max_tokens is not None and report["measured"]["total_tokens"] > budget.max_tokens:
            report["over"] = True
        return report


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", (text or "").strip().lower()).strip("-_")[:64]
    return slug if slug and slug[0].isalnum() else "employee"


def _from_payload(data: dict[str, Any]) -> Employee:
    """Build an Employee from a flat payload (CLI flags / API body / stored dict)."""
    raw = dict(data or {})
    raw.setdefault("id", _slug(str(raw.get("name", ""))))
    employee = Employee.from_dict(raw)
    # `channels` may arrive as the compact "channel:target" spelling.
    channels = raw.get("channels")
    if isinstance(channels, list) and channels and all(isinstance(c, str) for c in channels):
        employee.channels = [_parse_channel(text) for text in channels]
    elif isinstance(channels, list):
        employee.channels = [ChannelBinding.from_dict(c) for c in channels if isinstance(c, dict)]
    if isinstance(raw.get("work_hours"), dict):
        employee.work_hours = WorkHours.from_dict(raw["work_hours"])
    elif "work_hours" in raw and raw["work_hours"] is None:
        employee.work_hours = WorkHours()
    if isinstance(raw.get("budget"), dict):
        employee.budget = Budget.from_dict(raw["budget"])
    return employee


def _parse_channel(text: str) -> ChannelBinding:
    """``slack:C0123`` / ``telegram:12345`` / ``in-app`` → a binding. ``inbox=`` is the
    optional third segment (``slack:C1@ops``)."""
    head, _, inbox = (text or "").partition("@")
    channel, _, target = head.partition(":")
    return ChannelBinding(
        channel=(channel or "in-app").strip().lower(),
        target=target.strip(),
        inbox=(inbox.strip() or "default"),
    )


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:  # pragma: no cover — some filesystems refuse directory fsync
        pass
    finally:
        os.close(fd)

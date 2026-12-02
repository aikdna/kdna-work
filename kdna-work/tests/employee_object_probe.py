"""阶段 1 ② red→green probe for the employee object.

Run the SAME file twice:

* against a pristine ``git archive HEAD`` copy → the baseline has no employee object, so every
  check is red;
* against this worktree → every check is green.

The probe deliberately imports **baseline APIs only** (``coworker.server.manager``,
``coworker.sessions``, ``coworker.automation.models``) and never ``coworker.employees``, so the
baseline run cannot be contaminated by the venv's editable-install finder (which maps
``coworker.employees`` back to the working tree when the archive copy lacks it — measured
2026-09-18).

    python tests/employee_object_probe.py [--json]     # exit 0 = all green
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import fields
from pathlib import Path

_STATE = tempfile.mkdtemp(prefix="kdna-employee-probe-")
os.environ["COWORKER_STATE_DIR"] = _STATE
for _key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "ZAI_API_KEY"):
    os.environ.pop(_key, None)

from coworker.permissions import Mode  # noqa: E402
from coworker.providers import ModelCapabilities, ProviderClient  # noqa: E402
from coworker.server.manager import SessionManager  # noqa: E402
from coworker.sessions import SessionRecord  # noqa: E402


class _Stub(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):  # pragma: no cover
        raise AssertionError("no model call is expected")

    def capabilities(self, model):
        return ModelCapabilities()


def _probe() -> dict[str, object]:
    checks: dict[str, object] = {}
    workdir = Path(_STATE) / "ws"
    workdir.mkdir(parents=True, exist_ok=True)

    checks["session_record_has_employee_field"] = "employee_id" in {
        f.name for f in fields(SessionRecord)
    }

    manager = SessionManager(data_dir=Path(_STATE) / "data", provider=_Stub())
    checks["manager_has_roster"] = hasattr(manager, "employees")

    # 1) a legacy record (no employee field) still round-trips
    manager.session_store.save(
        SessionRecord(session_id="legacy", workspace=str(workdir), model="m",
                      mode="interactive", agent="cowork")
    )
    legacy = manager.session_store.load("legacy")
    checks["legacy_session_untouched"] = getattr(legacy, "employee_id", "") == ""

    # 2) an employee id selects an identity, a pin and a mode for a NEW session
    if checks["manager_has_roster"]:
        manager.employees.create({
            "id": "ops-desk", "name": "Ops Desk", "persona": "cowork",
            "workspace": str(workdir), "model": "ollama:qwen3.5:4b",
            "permission_mode": "plan", "tools": ["files"],
        })
        engine = manager.get_engine("emp", agent="ops-desk", workspace=str(workdir))
        checks["employee_id_selects_identity"] = getattr(engine, "employee_id", "") == "ops-desk"
        checks["pinned_model_governs_new_session"] = engine.model == "ollama:qwen3.5:4b"
        checks["employee_mode_governs_new_session"] = engine.permissions.mode is Mode.PLAN
        manager.save("emp", engine)
        checks["session_records_employee"] = (
            manager.session_store.load("emp").employee_id == "ops-desk"
        )
        full = manager.get_engine("full", agent="cowork", workspace=str(workdir))
        narrow = {s["function"]["name"] for s in engine.registry.schemas()}
        wide = {s["function"]["name"] for s in full.registry.schemas()}
        checks["tool_face_narrowed"] = bool(narrow) and narrow < wide
        created = manager.create_automation({
            "title": "digest", "instructions": "summarize", "cron": "0 9 * * 1-5",
            "employee": "ops-desk",
        })
        checks["automation_accepts_employee"] = bool(
            created.get("ok") and created["task"].get("employee") == "ops-desk"
        )
    else:
        # Baseline: the same user intent has no expression at all.
        engine = manager.get_engine("emp", agent="ops-desk", workspace=str(workdir))
        checks["employee_id_selects_identity"] = bool(
            engine is not None and getattr(engine, "employee_id", "") == "ops-desk"
        )
        checks["pinned_model_governs_new_session"] = False
        checks["employee_mode_governs_new_session"] = False
        checks["session_records_employee"] = False
        checks["tool_face_narrowed"] = False
        created = manager.create_automation({
            "title": "digest", "instructions": "summarize", "cron": "0 9 * * 1-5",
            "employee": "ops-desk",
        })
        checks["automation_accepts_employee"] = bool(
            created.get("ok") and created["task"].get("employee") == "ops-desk"
        )
    return checks


def main() -> int:
    try:
        checks = _probe()
    except Exception as exc:  # noqa: BLE001 — a baseline crash IS the red result
        checks = {"probe_error": f"{exc.__class__.__name__}: {exc}"}
    green = all(value is True for key, value in checks.items() if key != "probe_error") and (
        "probe_error" not in checks
    )
    if "--json" in sys.argv:
        print(json.dumps({"green": green, "checks": checks}, ensure_ascii=False, indent=2))
    else:
        for key, value in checks.items():
            print(f"{'PASS' if value is True else 'FAIL'}  {key}: {value}")
        print("GREEN" if green else "RED")
    return 0 if green else 1


if __name__ == "__main__":
    raise SystemExit(main())

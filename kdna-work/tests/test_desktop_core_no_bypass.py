"""阶段 10 只读审计 — the desktop surface grew; the door did not.

The owner's red line for this stage: ``不得为了新入口简化或隐藏桌面既有能力`` and ``不得绕过桌面``.
A behavioural test can only show that the paths it exercises behave; it cannot show that no *other*
path exists. So this file reads the source and pins the structural facts the new surface could have
quietly broken:

1. **one device authority, one frame boundary.** ``manager.py`` calls ``devices.authorize_frame``
   exactly once, inside ``accept_mobile_frame``; ``_accept_task_dispatch`` is called exactly once,
   from inside that same function and *after* the device gate and the frame boundary. A second
   call site anywhere would be a second door, and this test would name it;
2. **no task-specific permission decision.** ``task_runner.py`` never builds an approver, never
   touches ``permissions`` and never constructs a turn engine: it asks the manager for the engine
   the session would use anyway, so a dispatched task parks its approvals in the same Inbox as any
   other turn. Task state moves only through the store's own transitions.

It is deliberately a *read-only* audit: no socket, no model, no state directory. Lines are quoted
in the failure message so a red run says which line to look at.
"""

from __future__ import annotations

import re
from pathlib import Path

import coworker.server.manager as manager_module
import coworker.task_runner as task_runner_module

MANAGER_SRC = Path(manager_module.__file__).read_text(encoding="utf-8")
RUNNER_SRC = Path(task_runner_module.__file__).read_text(encoding="utf-8")
MANAGER_LINES = MANAGER_SRC.splitlines()
TASKS_SRC = Path(task_runner_module.__file__).with_name("tasks.py").read_text(encoding="utf-8")


def _body_of(source: str, header: str) -> tuple[int, str]:
    """The source of one manager method, as ``(first line number, text)``.

    Sliced by indentation rather than by AST so the failure message can quote real lines and the
    slice survives comment churn. ``header`` has to match at four-space indentation (a method of
    ``SessionManager``).
    """
    lines = source.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if line.startswith(f"    {header}")),
        None,
    )
    assert start is not None, f"{header} is gone from the manager"
    sig_end = start
    while sig_end < len(lines) and not lines[sig_end].split("#", 1)[0].rstrip().endswith(":"):
        sig_end += 1
    end = len(lines)
    for i in range(sig_end + 1, len(lines)):
        line = lines[i]
        if line.strip() and not line.startswith("        ") and not line.startswith("    #"):
            end = i
            break
    return start + 1, "\n".join(lines[start:end])


def _hits(pattern: str, text: str) -> list[int]:
    return [i for i, line in enumerate(text.splitlines(), start=1) if re.search(pattern, line)]


# --------------------------------------------------------------------------- #
# ① one device authority, one frame boundary
# --------------------------------------------------------------------------- #
def test_the_device_authority_is_called_from_exactly_one_place():
    hits = _hits(r"\.authorize_frame\(", MANAGER_SRC)
    assert len(hits) == 1, [f"manager.py:{n}: {MANAGER_LINES[n - 1]}" for n in hits]
    start, body = _body_of(MANAGER_SRC, "async def accept_mobile_frame(")
    assert re.search(r"\.authorize_frame\(", body), (
        "the only device-authority call left accept_mobile_frame; found line "
        f"{hits[0]} of a body starting at {start}"
    )


def test_the_task_route_is_inside_the_same_gates_and_after_them():
    start, body = _body_of(MANAGER_SRC, "async def accept_mobile_frame(")
    calls = _hits(r"self\._accept_task_dispatch\(", MANAGER_SRC)
    assert len(calls) == 1, [f"manager.py:{n}: {MANAGER_LINES[n - 1]}" for n in calls]
    call_line = calls[0]
    assert start <= call_line <= start + len(body.splitlines()), (
        f"_accept_task_dispatch is called at manager.py:{call_line}, outside "
        f"accept_mobile_frame (lines {start}..{start + len(body.splitlines())})"
    )
    # Order inside that body: device authority, then frame boundary, then the task branch.
    device_at = _hits(r"\.authorize_frame\(", body)[0]
    frame_at = _hits(r"check_inbound_frame\(", body)[0]
    task_at = _hits(r"self\._accept_task_dispatch\(", body)[0]
    assert device_at < frame_at < task_at, (device_at, frame_at, task_at)


def test_every_admission_hook_routes_through_accept_mobile_frame():
    """The two entry points a device frame has -- the HTTP seam and the relay hub -- both land on
    the same method. A new one that admitted a frame on its own would fail here."""
    app_src = (Path(manager_module.__file__).parent / "app.py").read_text(encoding="utf-8")
    seam = app_src.find('@app.post("/v1/devices/frames")')
    assert seam != -1, "the device-frame HTTP seam is gone"
    assert "manager.accept_mobile_frame(" in app_src[seam : seam + 1200], (
        "the device-frame HTTP seam no longer calls accept_mobile_frame"
    )
    _, hub_body = _body_of(MANAGER_SRC, "async def _on_mobile_frame(")
    assert "accept_mobile_frame(" in hub_body
    # And the sealed path is only a wrapper: it opens the envelope and hands the inner frame back
    # to the same admission function instead of judging it itself.
    _, sealed_body = _body_of(MANAGER_SRC, "async def _accept_sealed_frame(")
    forwards_inner = re.findall(r"^\s*return await self\.accept_mobile_frame\(\s*inner\b\s*[,)]", sealed_body, re.M)
    assert len(forwards_inner) == 1


# --------------------------------------------------------------------------- #
# ② no task-specific permission decision, one state machine
# --------------------------------------------------------------------------- #
def test_the_runner_cannot_decide_a_permission_and_builds_no_engine_itself():
    for forbidden in ("Approver", "permissions", "Mode(", "build_engine", "TurnEngine"):
        assert forbidden not in RUNNER_SRC, f"task_runner.py mentions {forbidden}"
    # The engine comes from the manager, which is where every approval callback already lives.
    assert "self._manager.get_engine(" in RUNNER_SRC


def test_task_state_only_moves_through_the_stores_own_transitions():
    # No direct assignment anywhere outside the store itself: a `record.state = …` in the manager
    # or the runner would be a second state machine.
    for name, src in (("manager.py", MANAGER_SRC), ("task_runner.py", RUNNER_SRC)):
        offenders = [
            f"{name}:{n}: {src.splitlines()[n - 1].strip()}"
            for n in _hits(r"\.state\s*=\s*[^=]", src)
        ]
        assert offenders == [], offenders
    assert "def mark_taken_over" in TASKS_SRC and "def mark_cancelled" in TASKS_SRC
    _, end_body = _body_of(MANAGER_SRC, "async def _end_task_on_desktop(")
    assert "self.tasks.mark_taken_over(" in end_body
    assert "self.tasks.mark_cancelled(" in end_body
    # The stop does not decide anything: it cancels a job and reports whether it did.
    assert "self.task_runner.stop(" in end_body


def test_the_desktop_entry_uses_the_frames_own_validator_and_runner():
    _, create_body = _body_of(MANAGER_SRC, "async def create_desktop_task(")
    assert "check_task_payload(" in create_body
    assert "self.tasks.accept(" in create_body
    assert "self._start_task(" in create_body

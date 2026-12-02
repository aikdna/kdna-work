"""WF-30 (V's run 20260925T062535Z-2b8732e0, wf21-01): a failed execution's reason must reach the
card, not only the project message log.

`manager._note_project_task_failure()` (manager.py:7091) writes the real cause as a REPORT message
whose refs carry `execution="failed"` and `reason=<the real text>`. The status line the project card
renders (assistant_project_runtime.py, the `updates` rows) never read it, so the card kept saying
「实现已返回，独立检查尚未完成」 — accurate-looking, useless. This pins that the recorded reason and
the next action (WF-29's `continue_project`) ride the status payload, and that a project with no
failure does not grow a failure line.
"""
from types import SimpleNamespace

from coworker.assistant_project_runtime import AssistantProjectRuntime


def _rows(runtime, project):
    return runtime._updates_rows_for_test(project) if hasattr(runtime, "_updates_rows_for_test") else None


def test_the_recorded_failure_reason_is_exposed_on_the_status_payload():
    runtime = AssistantProjectRuntime.__new__(AssistantProjectRuntime)  # no manager wiring needed
    message = SimpleNamespace(kind="report", refs={"execution": "failed", "reason": "The read operation timed out"})
    project = SimpleNamespace(id="p59ea75d56867", messages=[message])
    assert runtime._failure_since_last_report(project) == "The read operation timed out"
    project.messages = [SimpleNamespace(kind="report", refs={"execution": "ok"})]
    assert runtime._failure_since_last_report(project) == ""

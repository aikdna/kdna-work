"""WF-39 — a failed operation inside a still-running project must say which one it was and why.

V's run `20260925T122139Z-5b9f8fd3` (case `employee-project`, `outcome=fail`): two `research` calls
ended `error` at 12:25:58 (their own results said `"error": "no sources fetched"` with
`refusing to fetch …: a private network`), and the product showed only 「已完成 2 项操作，2 项未成功」
— no name, no reason, nowhere (evidence `07-two-ops-failed-and-asking-again.png` /
`08-project-page-no-failure-reason.png`). The reason had been in the event the whole time; the
projection dropped it.

These tests drive the projection directly (the same harness shape as
`test_assistant_project_review.py::test_worker_activity_is_event_bound_deduplicated_and_throttled`):
no model, no journey, no network. RED before the change: the summary carried the count and nothing
else, because `observe_event` kept `(name, status)` only.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from coworker.assistant_project_runtime import AssistantProjectRuntime
from coworker.events import Event, EventType

#: Verbatim shape of the two failed calls in V's run (trimmed to two URLs).
RESEARCH_RESULT = {
    "query": "跑步相关损伤发生率 新手跑者 每年受伤比例 研究 运动医学",
    "error": "no sources fetched",
    "errors": [
        {"url": "https://news.39.net/shx/260611/r3wmzy6.html",
         "reason": "refusing to fetch news.39.net (198.18.0.118): a private network"},
        {"url": "https://www.haodf.com/neirong/wenzhang/9393586290.html",
         "reason": "refusing to fetch www.haodf.com (198.18.0.121): a private network"},
    ],
}


def _runtime_and_run(purpose="implementation"):
    notices: list = []
    run = SimpleNamespace(project_id="p-test", purpose=purpose, released=False,
                          activity={"active": {}, "finished": {}, "failed": {}, "stage": "starting"},
                          activity_notice_at=0, activity_notice_handle=None)
    runtime = object.__new__(AssistantProjectRuntime)
    runtime.jobs = {run.project_id: run}
    runtime.manager = SimpleNamespace(notify_data_changed=lambda scope: notices.append(scope))
    return runtime, run


def _finish(runtime, run, call_id, name, **extra):
    runtime.observe_event(run, Event(EventType.TOOL_FINISHED,
                                     {"tool_call_id": call_id, "name": name, **extra}))


def test_a_failed_operation_keeps_the_tools_own_reason():
    """The count must come with the operation's name and the tool's own words."""
    async def go():
        runtime, run = _runtime_and_run()
        runtime.observe_event(run, Event(EventType.TOOL_STARTED,
                                         {"tool_call_id": "r1", "name": "research"}))
        _finish(runtime, run, "r1", "research", status="error",
                result_preview=json.dumps(RESEARCH_RESULT, ensure_ascii=False))
        summary = runtime.activity_summary(run)
        assert "1 项未成功" in summary
        assert "检索公开来源" in summary, summary          # names the operation
        assert "no sources fetched" in summary, summary     # the tool's own error
        assert "refusing to fetch news.39.net" in summary, summary
        assert runtime._failed_operations(run) == [{
            "name": "research", "label": "检索公开来源", "status": "error",
            "reason": "no sources fetched：refusing to fetch news.39.net (198.18.0.118): a private network",
        }]
    asyncio.run(go())


def test_two_failures_are_both_named_and_a_bare_code_is_never_the_visible_sentence():
    """V's exact situation: two failures; a refusal code stays machine-readable, not spoken."""
    async def go():
        runtime, run = _runtime_and_run()
        _finish(runtime, run, "r1", "research", status="error",
                result_preview=json.dumps(RESEARCH_RESULT, ensure_ascii=False))
        _finish(runtime, run, "r2", "research", status="error",
                result_preview=json.dumps({**RESEARCH_RESULT, "query": "WHO 身体活动指南"},
                                          ensure_ascii=False))
        _finish(runtime, run, "r3", "run_shell", status="denied",
                reason="sandbox_background_refused")
        summary = runtime.activity_summary(run)
        assert "3 项未成功" in summary, summary
        assert summary.count("检索公开来源") >= 1
        assert "运行项目命令：没有留下可读的原因记录" in summary, summary
        assert "sandbox_background_refused" not in summary, "a bare code is not a sentence"
        ops = runtime._failed_operations(run)
        assert [o["name"] for o in ops] == ["research", "research", "run_shell"]
        assert ops[-1]["reason"] == "sandbox_background_refused"   # machines still get the code
    asyncio.run(go())


def test_a_failure_with_no_recorded_reason_says_so_instead_of_inventing_one():
    async def go():
        runtime, run = _runtime_and_run()
        _finish(runtime, run, "x1", "write_file", status="error")
        summary = runtime.activity_summary(run)
        assert "写入文件：没有留下可读的原因记录" in summary, summary
        assert runtime._failed_operations(run)[0]["reason"] == ""
    asyncio.run(go())


def test_the_failure_projection_is_bounded_and_stale_entries_drop():
    """A status line, not an audit log: the newest few are kept, the oldest drop."""
    async def go():
        runtime, run = _runtime_and_run()
        for i in range(6):
            _finish(runtime, run, f"c{i}", "run_shell", status="error",
                    reason=f"sandbox refused command {i}")
        assert "6 项未成功" in runtime.activity_summary(run)
        ops = runtime._failed_operations(run)
        assert [o["reason"] for o in ops] == [f"sandbox refused command {i}" for i in (3, 4, 5)]
        assert len(run.activity["failed"]) == 3
        # A later success clears the "last failed" pointer but keeps the count honest.
        _finish(runtime, run, "ok1", "read_file", status="ok")
        assert not run.activity.get("last_failed")
        assert "6 项未成功" in runtime.activity_summary(run)
    asyncio.run(go())


def test_the_reason_never_carries_raw_question_text_or_reasoning():
    """The projection still ignores everything that is not an emitted tool fact."""
    async def go():
        runtime, run = _runtime_and_run()
        runtime.observe_event(run, Event(EventType.QUESTION_REQUESTED, {"question": "private detail"}))
        runtime.observe_event(run, Event(EventType.REASONING_DELTA, {"text": "private thinking"}))
        assert "private" not in repr(run.activity)
    asyncio.run(go())


# WF-40 (读码于 0fbe9830): `finish_execution(status="interrupted", reason=…)` writes the reason into
# the message BODY and only `refs.execution="interrupted"` into the refs, while the reader accepted
# `"failed"` alone — so the card's failure line went blank for exactly the parked-attempt shape the
# card `interrupted-attempt-explained` is about.
def _message(kind: str, refs: dict, body: str = ""):
    return SimpleNamespace(kind=kind, refs=refs, body=body)


def test_an_interrupted_attempt_keeps_its_reason_too():
    runtime, _ = _runtime_and_run()
    reason = "执行进程已退出；外部动作结果可能未知，请检查后决定是否重新执行"
    project = SimpleNamespace(messages=[
        _message("report", {"task_id": "t1", "execution": "reported"}, body="初稿完成"),
        _message("report", {"task_id": "t1", "execution": "interrupted"}, body=reason),
    ])
    assert runtime._failure_since_last_report(project) == reason


def test_a_later_report_still_supersedes_an_interrupted_attempt():
    """The guard the old code already had must keep working — a later report clears the line."""
    runtime, _ = _runtime_and_run()
    project = SimpleNamespace(messages=[
        _message("report", {"task_id": "t1", "execution": "interrupted"}, body="被中断"),
        _message("report", {"task_id": "t1", "execution": "reported"}, body="已按最新要求重做"),
    ])
    assert runtime._failure_since_last_report(project) == ""

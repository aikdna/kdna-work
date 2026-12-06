"""C2 subagent system tests — task package, compliance gates, runner, store.

Deterministic: ScriptedProvider (no LLM); judgment assets are real pack-built
.kdna files driven through the full load contract (plan-load → load).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from coworker.permissions import Mode
from coworker.providers import (
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)
from coworker.subagents.compliance import (
    check_compliance,
    render_compliance_blocks,
    resolve_compliance_assets,
)
from coworker.subagents.core import (
    ACCEPTED,
    COMPLETED,
    EXHAUSTED,
    FAILED,
    REJECTED,
    RUNNING,
    SubagentStore,
    normalize_package,
    validate_package,
)
from coworker.subagents.runner import SubagentRunner, build_task_engine
from coworker.tools.kdna_authoring import create_from_draft
from coworker.tools.kdna_library import KdnaLibrary


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _text_turn(text):
    return AssistantTurn(text=text, finish_reason="stop")


def _tool_turn(name, args, call_id="call_1"):
    return AssistantTurn(
        tool_calls=[ToolCall(id=call_id, name=name, arguments=args)],
        finish_reason="tool_calls",
    )


class ScriptedProvider(ProviderClient):
    def __init__(self, turns):
        self._turns = list(turns)

    def complete(self, *, model, messages, tools=None, **settings):
        return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


@pytest.fixture()
def library(tmp_path, offline_046_cli, official_060_samples):
    """A real Container 0.6.0 library with two distinct official exemplars installed."""
    lib = KdnaLibrary(root=tmp_path / "library")
    ids = {}
    samples = {
        "code-review": official_060_samples / "kdna-code-review-system-1.0.2.zh-CN.kdna",
        "content-review": official_060_samples / "kdna-human-writing-system-1.0.1.zh-CN.kdna",
    }
    for name, sample_path in samples.items():
        installed = lib.install(str(sample_path), source="official-exemplar", validator="native")
        assert installed.get("ok"), installed
        ids[name] = installed["entry"]["asset_id"]
    return lib, ids


def _seed_work_priority_060(lib: KdnaLibrary) -> str:
    draft = {
        "id": "work-priority",
        "title": "工作优先级判断",
        "summary": "指导目标执行回路的战略纪律与任务优先级取舍。",
        "version": "1.0.0",
        "issues": [
            {
                "id": "priority:focus",
                "question": "多项任务并行时先推进哪一项？",
                "judgment": "优先完成阻塞验收证据的关键路径，暂缓非阻塞美化。",
                "conditions": "适用于目标执行与多步骤任务调度。",
            }
        ],
    }
    created = create_from_draft(
        draft,
        language="zh",
        asset_id="kdna:pack:work-priority",
        library=lib,
    )
    assert created.get("ok"), created
    return created["asset_id"]


def _runner(tmp_path, provider, library=None, model="gpt-5.6-sol"):
    return SubagentRunner(
        workspace=tmp_path / "ws",
        provider=provider,
        model=model,
        library=library,
        store=SubagentStore(tmp_path / "ws"),
    )


# --------------------------------------------------------------------------- #
# task package validation
# --------------------------------------------------------------------------- #

def test_package_requires_description():
    assert validate_package({}) == ["missing required field: description"]


def test_package_grant_is_a_closed_set():
    problems = validate_package(
        {"description": "x", "tools": {"grant": ["delete_everything"], "mode": "auto"}}
    )
    assert any("ungrantable" in p for p in problems)


def test_package_grant_requires_auto_mode():
    problems = validate_package(
        {"description": "x", "tools": {"grant": ["write_file"], "mode": "plan"}}
    )
    assert any("mode=auto" in p for p in problems)


def test_package_budget_must_be_positive():
    problems = validate_package({"description": "x", "budget": {"max_tool_calls": 0}})
    assert any("max_tool_calls" in p for p in problems)


def test_package_compliance_fail_closed_on_unknown_asset(library):
    lib, _ = library
    problems = validate_package(
        {"description": "x", "judgment_compliance": [{"asset_id": "kdna:nope"}]},
        library=lib,
    )
    assert any("not in library" in p for p in problems)


def test_package_compliance_fail_closed_on_disabled_asset(library):
    lib, ids = library
    assert lib.set_state(ids["code-review"], "disabled")["ok"]
    problems = validate_package(
        {"description": "x",
         "judgment_compliance": [{"asset_id": ids["code-review"]}]},
        library=lib,
    )
    assert any("disabled" in p for p in problems)


def test_general_validate_rejects_self_declared_kind():
    pkg = {"description": "x", "kind": "satellite-production"}
    assert any("kind" in p for p in validate_package(pkg))


def test_general_validate_rejects_mcp_grants():
    pkg = {
        "description": "x",
        "tools": {"grant": ["mcp__code2ppt__lint"], "mode": "auto"},
    }
    problems = validate_package(pkg)
    assert any("MCP" in p for p in problems)


def test_normalize_drops_kind():
    pkg = {"description": "x", "kind": "anything"}
    normalized = normalize_package(pkg)
    assert "kind" not in normalized


def test_generic_validate_rejects_satellite_attempt():
    pkg = {"description": "x", "satellite_attempt": 2}
    problems = validate_package(pkg)
    assert any("satellite_attempt" in p for p in problems)


def test_generic_normalize_drops_satellite_attempt():
    pkg = {"description": "x", "satellite_attempt": 5}
    normalized = normalize_package(pkg)
    assert "satellite_attempt" not in normalized


def test_task_spawn_does_not_persist_satellite_attempt(tmp_path):
    store = SubagentStore(tmp_path)
    pkg = normalize_package({"description": "x", "satellite_attempt": 7})
    rec = store.spawn(pkg, kind="task")
    assert "satellite_attempt" not in rec
    assert "satellite_attempt" not in rec["package"]


# --------------------------------------------------------------------------- #
# child engine shape (permissions red line, no recursion)
# --------------------------------------------------------------------------- #

def _pkg(**over):
    pkg = {"description": "task"}
    pkg.update(over)
    return normalize_package(pkg)


def test_child_engine_default_read_only_plan_mode(tmp_path):
    engine = build_task_engine(
        _pkg(), workspace=tmp_path, provider=ScriptedProvider([]), model="m"
    )
    names = set(engine.registry.names())
    assert {"grep", "read_file", "list_files"} <= names
    assert "write_file" not in names and "run_shell" not in names
    assert engine.permissions.mode is Mode.PLAN


def test_child_engine_grant_opens_exactly_the_granted_tools(tmp_path):
    engine = build_task_engine(
        _pkg(tools={"grant": ["write_file"], "mode": "auto"}),
        workspace=tmp_path, provider=ScriptedProvider([]), model="m",
    )
    names = set(engine.registry.names())
    assert "write_file" in names and "replace_in_file" not in names
    assert engine.permissions.mode is Mode.AUTO


def test_child_engine_never_recurses(tmp_path):
    engine = build_task_engine(
        _pkg(), workspace=tmp_path, provider=ScriptedProvider([]), model="m"
    )
    names = set(engine.registry.names())
    assert "spawn_subagent" not in names and "explore" not in names


def test_child_engine_persona_and_compliance_in_instructions(tmp_path, library):
    lib, ids = library
    resolved = resolve_compliance_assets(
        str(tmp_path), [{"asset_id": ids["code-review"], "governs": "质量取舍"}], lib
    )["assets"]
    block = render_compliance_blocks(resolved, "gpt-5.6-sol")
    engine = build_task_engine(
        _pkg(persona="You are a strict reviewer."),
        workspace=tmp_path, provider=ScriptedProvider([]), model="m",
        compliance_block=block,
    )
    system = engine.messages[0]["content"]
    assert "You are a strict reviewer." in system
    assert ids["code-review"] in system
    assert resolved[0]["digest"] in system  # provenance rides the injection
    assert "Judgment Compliance" in system  # the report contract


# --------------------------------------------------------------------------- #
# compliance resolution — full load contract, fail-closed
# --------------------------------------------------------------------------- #

def test_resolve_uses_real_load_contract_and_records_digest(tmp_path, library):
    lib, ids = library
    result = resolve_compliance_assets(
        str(tmp_path), [{"asset_id": ids["code-review"]}], lib
    )
    assert result["ok"]
    asset = result["assets"][0]
    assert asset["asset_id"] == ids["code-review"]
    assert asset["digest"]  # library sha256 — exact bytes for the audit
    assert asset["capsule"].get("context")  # a real loaded capsule


def test_resolve_refuses_unloadable_asset_fail_closed(tmp_path, library, monkeypatch):
    """A needs_password plan (licensed/protected asset) refuses the spawn —
    compliance injection never bypasses authorization."""
    lib, ids = library
    from coworker.subagents import compliance as comp

    monkeypatch.setattr(
        comp._core, "plan_load",
        lambda path, workspace=None: {
            "ok": True,
            "plan": {"state": "needs_password", "can_load_now": False,
                     "issues": [{"code": "KDNA_AUTH_PASSWORD_REQUIRED"}]},
        },
    )
    result = resolve_compliance_assets(
        str(tmp_path), [{"asset_id": ids["code-review"]}], lib
    )
    assert not result["ok"]
    assert "needs_password" in result["error"]
    assert "never bypassed" in result["error"]


# --------------------------------------------------------------------------- #
# format gate — deterministic deviation check
# --------------------------------------------------------------------------- #

_BOUND = [
    {"asset_id": "kdna:a", "digest": "sha-a"},
    {"asset_id": "kdna:b", "digest": "sha-b"},
]


def test_gate_nothing_bound_accepts():
    assert check_compliance("anything", [])["accepted"]


def test_gate_missing_section_rejected():
    result = check_compliance("a report without the section", _BOUND)
    assert not result["accepted"]
    assert any("missing required section" in r for r in result["reasons"])


def test_gate_compliant_accepted():
    report = (
        "Done.\n## Judgment Compliance\n"
        "- kdna:a: compliant\n- kdna:b: compliant\n"
    )
    result = check_compliance(report, _BOUND)
    assert result["accepted"] and result["deviations"] == []


def test_gate_deviation_without_citation_rejected():
    report = (
        "## Judgment Compliance\n"
        "- kdna:a: deviated I skipped a test\n- kdna:b: compliant\n"
    )
    result = check_compliance(report, _BOUND)
    assert not result["accepted"]
    assert any("without a citation" in r for r in result["reasons"])


def test_gate_deviation_citing_unbound_asset_rejected():
    report = (
        "## Judgment Compliance\n"
        "- kdna:a: deviated [deviation: kdna:zzz axiom-1] reason\n"
        "- kdna:b: compliant\n"
    )
    result = check_compliance(report, _BOUND)
    assert not result["accepted"]
    assert any("unbound asset" in r for r in result["reasons"])


def test_gate_undeclared_bound_asset_rejected():
    report = "## Judgment Compliance\n- kdna:a: compliant\n"
    result = check_compliance(report, _BOUND)
    assert not result["accepted"]
    assert any("kdna:b" in r for r in result["reasons"])


def test_gate_cited_deviation_accepted_with_digest():
    report = (
        "## Judgment Compliance\n"
        "- kdna:a: deviated [deviation: kdna:a boundary-2] tests were redundant\n"
        "- kdna:b: compliant\n"
    )
    result = check_compliance(report, _BOUND)
    assert result["accepted"]
    dev = result["deviations"][0]
    assert dev["asset_id"] == "kdna:a"
    assert dev["digest"] == "sha-a"  # audit matches exact bytes
    assert dev["entry"] == "boundary-2"
    assert dev["reason"] == "tests were redundant"


def test_gate_lie_passes_format_gate_by_design():
    """The format gate checks FORM: a report that claims compliance while the
    output violates passes here — catching lies is the semantic REVIEW gate."""
    report = "## Judgment Compliance\n- kdna:a: compliant\n- kdna:b: compliant\n"
    assert check_compliance(report, _BOUND)["accepted"]


# --------------------------------------------------------------------------- #
# runner — lifecycle, budget discipline, parallel gather, semantic gate
# --------------------------------------------------------------------------- #

def test_spawn_completes_and_accepts(tmp_path, library):
    lib, ids = library
    (tmp_path / "ws").mkdir()
    report = (
        "Reviewed the diff.\n## Judgment Compliance\n"
        f"- {ids['code-review']}: compliant\n"
    )
    provider = ScriptedProvider(
        [_tool_turn("grep", {"pattern": "def"}), _text_turn(report)]
    )
    runner = _runner(tmp_path, provider, library=lib)
    result = runner.spawn({
        "description": "review the change",
        "judgment_compliance": [{"asset_id": ids["code-review"]}],
    })
    assert result["state"] == COMPLETED
    assert result["verdict"] == ACCEPTED
    assert result["tool_calls"] == 1
    assert result["compliance_assets"][0]["digest"]  # bytes recorded


def test_spawn_budget_exhausted_never_completed(tmp_path):
    (tmp_path / "ws").mkdir()
    provider = ScriptedProvider(
        [
            _tool_turn("grep", {"pattern": "a"}, "c1"),
            _tool_turn("grep", {"pattern": "b"}, "c2"),
            _text_turn("late report"),
        ]
    )
    runner = _runner(tmp_path, provider)
    result = runner.spawn(
        {"description": "x", "budget": {"max_rounds": 5, "max_tool_calls": 1}}
    )
    assert result["state"] == EXHAUSTED  # 预算尽≠完成
    assert result["verdict"] is None


def test_spawn_no_report_failed(tmp_path):
    (tmp_path / "ws").mkdir()
    provider = ScriptedProvider([_tool_turn("grep", {"pattern": "a"})])
    runner = _runner(tmp_path, provider)
    result = runner.spawn({"description": "x"})
    assert result["state"] == FAILED


def test_spawn_refuses_unknown_compliance_asset(tmp_path, library):
    lib, _ = library
    runner = _runner(tmp_path, ScriptedProvider([]), library=lib)
    result = runner.spawn(
        {"description": "x", "judgment_compliance": [{"asset_id": "kdna:nope"}]}
    )
    assert "subagent_id" not in result
    assert any("not in library" in p for p in result["problems"])


def test_spawn_many_parallel_and_all_or_nothing(tmp_path, library):
    lib, ids = library
    (tmp_path / "ws").mkdir()
    # one scripted provider per subagent is NOT how the runner works — the
    # runner shares the provider; give it enough turns for both children.
    provider = ScriptedProvider([_text_turn("r1"), _text_turn("r2")])
    runner = _runner(tmp_path, provider, library=lib)
    result = runner.spawn_many([{"description": "one"}, {"description": "two"}])
    assert result["ok"]
    states = [r["state"] for r in result["records"]]
    assert states == [COMPLETED, COMPLETED]

    bad = runner.spawn_many(
        [{"description": "ok"}, {"description": ""}]  # invalid → refuse batch
    )
    assert not bad["ok"] and "problems" in bad


def test_semantic_gate_overrides_format_gate(tmp_path):
    """The lying subagent: format gate accepts, main-agent REVIEW rejects."""
    (tmp_path / "ws").mkdir()
    provider = ScriptedProvider([_text_turn("all fine\n## Judgment Compliance\n")])
    runner = _runner(tmp_path, provider)
    record = runner.spawn({"description": "x"})
    assert record["state"] == COMPLETED
    # no bound assets → format gate accepts trivially; the report is still a lie
    assert record["verdict"] == ACCEPTED
    reviewed = runner.review(
        record["subagent_id"], REJECTED,
        "report claims done but the file was never written",
    )
    assert reviewed["ok"]
    assert runner.store.get(record["subagent_id"])["verdict"] == REJECTED
    assert "never written" in runner.store.get(record["subagent_id"])["verdict_reason"]


def test_store_persists_under_workspace(tmp_path):
    (tmp_path / "ws").mkdir()
    runner = _runner(tmp_path, ScriptedProvider([_text_turn("done")]))
    record = runner.spawn({"description": "x"})
    path = tmp_path / "ws" / ".coworker" / "subagents" / f"{record['subagent_id']}.json"
    assert path.is_file()
    assert runner.store.list()[0]["subagent_id"] == record["subagent_id"]


# --------------------------------------------------------------------------- #
# W10.2 — crash containment, distinct models, workspace isolation tiers
# --------------------------------------------------------------------------- #

class ExplodingProvider(ProviderClient):
    def complete(self, *, model, messages, tools=None, **settings):
        raise RuntimeError("provider crashed mid-stream")

    def capabilities(self, model):
        return ModelCapabilities()


def test_crash_is_contained_to_a_failed_record(tmp_path):
    """A crashing child must land as a FAILED record — never an exception
    escaping to the caller's session (W10.2 崩溃不影响主会话)."""
    (tmp_path / "ws").mkdir()
    runner = _runner(tmp_path, ExplodingProvider())
    record = runner.spawn({"description": "x"})  # must NOT raise
    assert record["state"] == FAILED
    assert "crashed" in record["timeline"][-1]["note"]
    assert record["verdict"] is None


def test_crash_in_gather_does_not_take_down_siblings(tmp_path):
    """spawn_many: one dead child never kills its siblings or the batch."""
    (tmp_path / "ws").mkdir()

    class HalfDeadProvider(ProviderClient):
        """First complete() explodes, later ones answer normally."""

        def __init__(self):
            self.calls = 0

        def complete(self, *, model, messages, tools=None, **settings):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("boom")
            return AssistantTurn(text="survived", finish_reason="stop")

        def capabilities(self, model):
            return ModelCapabilities()

    runner = _runner(tmp_path, HalfDeadProvider())
    result = runner.spawn_many([{"description": "a"}, {"description": "b"}])
    assert result["ok"]  # the batch itself survives
    states = sorted(r["state"] for r in result["records"])
    assert states == sorted([FAILED, COMPLETED])


class ModelRecordingProvider(ProviderClient):
    def __init__(self, turns):
        self._turns = list(turns)
        self.models_seen: list[str] = []

    def complete(self, *, model, messages, tools=None, **settings):
        self.models_seen.append(model)
        return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


def test_parallel_dispatch_with_distinct_models(tmp_path):
    """wave10 W10.2: 并行派 2+ 子代理（不同模型）—— each child runs on the
    model its own package names."""
    (tmp_path / "ws").mkdir()
    provider = ModelRecordingProvider([_text_turn("r1"), _text_turn("r2")])
    runner = _runner(tmp_path, provider)
    result = runner.spawn_many([
        {"description": "one", "model": "model-cheap"},
        {"description": "two", "model": "model-strong"},
    ])
    assert result["ok"]
    assert sorted(provider.models_seen) == ["model-cheap", "model-strong"]
    models = sorted(r["model"] for r in result["records"])
    assert models == ["model-cheap", "model-strong"]  # stamped on the records


def test_dir_isolation_auto_creates_and_contains_writes(tmp_path):
    (tmp_path / "ws").mkdir()
    provider = ScriptedProvider([
        _tool_turn("write_file", {"path": "out.txt", "content": "isolated"}, "w1"),
        _text_turn("wrote out.txt"),
    ])
    runner = _runner(tmp_path, provider)
    record = runner.spawn({
        "description": "write out.txt",
        "isolation": "dir",
        "tools": {"grant": ["write_file"], "mode": "auto"},
    })
    assert record["state"] == COMPLETED, record
    info = record["workspace_info"]
    assert info["isolation"] == "dir"
    # the write landed in the isolated dir, NOT the main workspace
    assert (Path(info["path"]) / "out.txt").read_text() == "isolated"
    assert not (tmp_path / "ws" / "out.txt").exists()


def test_dir_isolation_explicit_path(tmp_path):
    (tmp_path / "ws").mkdir()
    target = tmp_path / "elsewhere"
    record = _runner(tmp_path, ScriptedProvider([_text_turn("ok")])).spawn(
        {"description": "x", "workspace": str(target)}
    )
    assert record["workspace_info"] == {"isolation": "dir", "path": str(target)}
    assert target.is_dir()  # auto-created


def test_git_isolation_worktree_and_branch(tmp_path):
    import subprocess

    ws = tmp_path / "ws"
    ws.mkdir()
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    subprocess.run(["git", "-C", str(ws), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(ws), "config", "user.name", "t"], check=True)
    # repo convention (kdnawork's own .gitignore:38): .coworker/ is ignored, so
    # the worktree location produces no status noise
    (ws / ".gitignore").write_text(".coworker/\n")
    (ws / "base.txt").write_text("base")
    subprocess.run(["git", "-C", str(ws), "add", "."], check=True)
    subprocess.run(["git", "-C", str(ws), "commit", "-qm", "base"], check=True)

    provider = ScriptedProvider([
        _tool_turn("write_file", {"path": "change.txt", "content": "in worktree"}, "w1"),
        _text_turn("done"),
    ])
    runner = _runner(tmp_path, provider)
    record = runner.spawn({
        "description": "write change.txt",
        "isolation": "git",
        "tools": {"grant": ["write_file"], "mode": "auto"},
    })
    assert record["state"] == COMPLETED, record
    info = record["workspace_info"]
    assert info["isolation"] == "git"
    assert info["branch"] == f"subagent/{record['subagent_id']}"
    # the write landed in the worktree, NOT the main checkout
    assert (Path(info["path"]) / "change.txt").read_text() == "in worktree"
    assert not (ws / "change.txt").exists()
    # main checkout is untouched (clean status)
    status = subprocess.run(["git", "-C", str(ws), "status", "--porcelain"],
                            capture_output=True, text=True)
    assert status.stdout.strip() == ""


def test_git_isolation_refuses_non_repo_fail_closed(tmp_path):
    (tmp_path / "ws").mkdir()  # not a git repo
    runner = _runner(tmp_path, ScriptedProvider([_text_turn("never")]))
    record = runner.spawn({"description": "x", "isolation": "git"})
    assert record["state"] == FAILED
    assert "not a git repository" in record["timeline"][-1]["note"]
    assert "never degrades" in record["timeline"][-1]["note"]


def test_isolation_validation():
    assert any("shared|dir|git" in p for p in
               validate_package({"description": "x", "isolation": "jail"}))
    assert any("takes no explicit workspace" in p for p in validate_package(
        {"description": "x", "isolation": "git", "workspace": "/tmp/x"}))
    assert any("implies isolation=dir" in p for p in validate_package(
        {"description": "x", "isolation": "shared", "workspace": "/tmp/x"}))
    # explicit workspace alone implies dir — valid
    assert validate_package({"description": "x", "workspace": "/tmp/x"}) == []


def test_kind_field_distinguishes_presets(tmp_path):
    (tmp_path / "ws").mkdir()
    runner = _runner(tmp_path, ScriptedProvider([_text_turn("ok")]))
    task = runner.spawn({"description": "x"})
    explore_like = runner.spawn({"description": "y"}, kind="explore")
    assert task["kind"] == "task" and explore_like["kind"] == "explore"
    kinds = {r["subagent_id"]: r["kind"] for r in runner.store.list()}
    assert kinds[task["subagent_id"]] == "task"
    assert kinds[explore_like["subagent_id"]] == "explore"


# --------------------------------------------------------------------------- #
# W10.3 — cancel (runtime registry), cleanup (worktree), diff (merge aid)
# --------------------------------------------------------------------------- #

class _FakeEngine:
    def __init__(self):
        self.interrupts = 0

    def request_interrupt(self):
        self.interrupts += 1


def test_runtime_registry_cancel_outcomes():
    from coworker.subagents import runtime

    engine = _FakeEngine()
    runtime.register("sub-live", engine)
    try:
        assert runtime.cancel_subagent("sub-live") == "cancelled"
        assert engine.interrupts == 1
        assert runtime.cancel_subagent("sub-ghost") == "not-found"
    finally:
        runtime.deregister("sub-live")
    assert runtime.get_engine("sub-live") is None


def test_runner_cancel_three_cases(tmp_path):
    (tmp_path / "ws").mkdir()
    runner = _runner(tmp_path, ScriptedProvider([_text_turn("done")]))
    record = runner.spawn({"description": "x"})
    sid = record["subagent_id"]
    # finished → refuses
    refused = runner.cancel(sid)
    assert not refused["ok"] and "already finished" in refused["error"]

    # non-terminal + no live engine → honest not-found refusal
    runner.store.transition(sid, RUNNING, note="simulate running")
    nf = runner.cancel(sid)
    assert not nf["ok"] and "no live engine" in nf["error"]

    # non-terminal + live engine → interrupt requested + note recorded
    from coworker.subagents import runtime

    engine = _FakeEngine()
    runtime.register(sid, engine)
    try:
        ok = runner.cancel(sid, reason="owner called it off")
        assert ok["ok"] and engine.interrupts == 1
        notes = [t["note"] for t in runner.store.get(sid)["timeline"]]
        assert any("cancel requested" in n and "owner called it off" in n for n in notes)
    finally:
        runtime.deregister(sid)


def test_cascade_reports_every_child_honestly(tmp_path):
    """级联结果逐子代理落账：cancelled / already-terminal / not-found，
    不许静默跳过（Owner 硬要求）。"""
    from coworker.subagents import runtime

    (tmp_path / "ws").mkdir()
    runner = _runner(tmp_path, ScriptedProvider([_text_turn("r")]))
    store = runner.store

    def mk(desc):
        return runner.store.spawn(
            normalize_package({"description": desc, "goal_id": "goal-x"})
        )["subagent_id"]

    live = mk("live")       # running + registered engine → cancelled
    done = mk("done")       # already terminal → already-terminal
    ghost = mk("ghost")     # running, NO engine (race edge) → not-found

    store.transition(live, RUNNING, note="run")
    store.transition(done, COMPLETED, note="finished")
    store.transition(ghost, RUNNING, note="run")
    engine = _FakeEngine()
    runtime.register(live, engine)
    try:
        results = runtime.cancel_goal_subagents("goal-x", store)
    finally:
        runtime.deregister(live)

    by_id = {r["subagent_id"]: r["result"] for r in results}
    assert len(results) == 3  # nothing skipped
    assert by_id[live] == "cancelled" and engine.interrupts == 1
    assert by_id[done] == "already-terminal"
    assert by_id[ghost] == "not-found"


def _git_ws(tmp_path):
    import subprocess

    ws = tmp_path / "ws"
    ws.mkdir()
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    subprocess.run(["git", "-C", str(ws), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(ws), "config", "user.name", "t"], check=True)
    (ws / ".gitignore").write_text(".coworker/\n")
    (ws / "base.txt").write_text("base")
    subprocess.run(["git", "-C", str(ws), "add", "."], check=True)
    subprocess.run(["git", "-C", str(ws), "commit", "-qm", "base"], check=True)
    return ws


def _spawn_git_isolated(tmp_path, ws, provider):
    runner = SubagentRunner(
        workspace=ws, provider=provider, model="gpt-5.6-sol",
        store=SubagentStore(ws),
    )
    record = runner.spawn({
        "description": "write change.txt",
        "isolation": "git",
        "tools": {"grant": ["write_file"], "mode": "auto"},
    })
    assert record["state"] == COMPLETED, record
    return runner, record


def test_base_commit_recorded_and_diff_shows_child_change(tmp_path):
    ws = _git_ws(tmp_path)
    provider = ScriptedProvider([
        _tool_turn("write_file", {"path": "base.txt", "content": "base, edited"}, "w1"),
        _tool_turn("write_file", {"path": "change.txt", "content": "child work"}, "w2"),
        _text_turn("done"),
    ])
    runner, record = _spawn_git_isolated(tmp_path, ws, provider)
    info = record["workspace_info"]
    assert info["base_commit"]  # spawn-time HEAD captured

    d = runner.diff(record["subagent_id"])
    assert d["ok"] and d["kind"] == "git-diff"
    # tracked modification shows in stat + patch
    assert "base.txt" in d["stat"] and "base, edited" in d["patch"]
    # NEW (untracked) files are listed honestly — git diff alone hides them
    assert {"path": "change.txt", "size_bytes": 10} in d["untracked"]
    assert d["truncated"] is False

    stat_only = runner.diff(record["subagent_id"], stat_only=True)
    assert stat_only["ok"] and "patch" not in stat_only and stat_only["stat_only"]


def test_diff_dir_and_shared_tiers(tmp_path):
    (tmp_path / "ws").mkdir()
    provider = ScriptedProvider([
        _tool_turn("write_file", {"path": "a.txt", "content": "x"}, "w1"),
        _text_turn("done"),
    ])
    runner = SubagentRunner(
        workspace=tmp_path / "ws", provider=provider, model="m",
        store=SubagentStore(tmp_path / "ws"),
    )
    rec = runner.spawn({
        "description": "x", "isolation": "dir",
        "tools": {"grant": ["write_file"], "mode": "auto"},
    })
    d = runner.diff(rec["subagent_id"])
    assert d["ok"] and d["kind"] == "file-listing"
    assert d["files"] == [{"path": "a.txt", "size_bytes": 1}]

    shared = runner.spawn({"description": "y"})
    refused = runner.diff(shared["subagent_id"])
    assert not refused["ok"] and "no isolated artifacts" in refused["error"]


def test_cleanup_refuses_running_and_non_git(tmp_path):
    (tmp_path / "ws").mkdir()
    runner = _runner(tmp_path, ScriptedProvider([_text_turn("ok")]))
    rec = runner.spawn({"description": "x"})  # shared isolation, terminal
    refused = runner.cleanup(rec["subagent_id"])
    assert not refused["ok"] and "no worktree" in refused["error"]

    running = runner.store.spawn(
        normalize_package({"description": "r", "isolation": "git"})
    )
    runner.store.transition(running["subagent_id"], RUNNING, note="run")
    refused = runner.cleanup(running["subagent_id"])
    assert not refused["ok"] and "not finished" in refused["error"]


def test_cleanup_dirty_refuses_without_force(tmp_path):
    import subprocess

    ws = _git_ws(tmp_path)
    provider = ScriptedProvider([
        _tool_turn("write_file", {"path": "change.txt", "content": "unmerged"}, "w1"),
        _text_turn("done"),
    ])
    runner, record = _spawn_git_isolated(tmp_path, ws, provider)
    sid = record["subagent_id"]

    # the child's write is uncommitted → dirty → refused without force
    refused = runner.cleanup(sid)
    assert not refused["ok"] and "uncommitted" in refused["error"]
    assert any("change.txt" in ln for ln in refused["dirty"])
    assert Path(record["workspace_info"]["path"]).is_dir()  # still there

    # force removes it and records the decision honestly
    forced = runner.cleanup(sid, force=True)
    assert forced["ok"], forced
    cl = runner.store.get(sid)["cleanup"]
    assert cl["worktree_removed"] and cl["forced"] and cl["dirty_at_cleanup"]
    assert cl["branch_disposition"] == "keep" and cl["branch_deleted"] is False
    assert not Path(record["workspace_info"]["path"]).is_dir()
    # the branch survives (keep default) — mergeable later
    branch = record["workspace_info"]["branch"]
    assert subprocess.run(["git", "-C", str(ws), "rev-parse", "--verify", branch],
                          capture_output=True).returncode == 0
    # idempotent second call
    again = runner.cleanup(sid)
    assert again["ok"] and again["cleanup"]["worktree_removed"]


def test_cleanup_branch_dispositions(tmp_path):
    import subprocess

    # delete-if-merged on an UNMERGED branch → git's own -d safety net refuses.
    # The branch needs a real unmerged COMMIT (uncommitted bytes are not
    # commits), so commit the child's change inside the worktree first.
    ws = _git_ws(tmp_path)
    provider = ScriptedProvider([
        _tool_turn("write_file", {"path": "c.txt", "content": "x"}, "w1"),
        _text_turn("done"),
    ])
    runner, record = _spawn_git_isolated(tmp_path, ws, provider)
    sid = record["subagent_id"]
    branch = record["workspace_info"]["branch"]
    worktree = record["workspace_info"]["path"]
    subprocess.run(["git", "-C", worktree, "add", "."], check=True)
    subprocess.run(["git", "-C", worktree, "commit", "-qm", "child commit"],
                   check=True)

    result = runner.cleanup(sid, branch_disposition="delete-if-merged", force=True)
    assert result["ok"] and "warning" in result  # honest partial outcome
    cl = runner.store.get(sid)["cleanup"]
    assert cl["branch_deleted"] is False and "branch_error" in cl
    assert subprocess.run(["git", "-C", str(ws), "rev-parse", "--verify", branch],
                          capture_output=True).returncode == 0

    # delete (-D) without force → double gate refuses
    refused = runner.cleanup(sid, branch_disposition="delete")
    assert not refused["ok"] and "force=true" in refused["error"]
    # with force → branch gone
    deleted = runner.cleanup(sid, branch_disposition="delete", force=True)
    assert deleted["ok"] and deleted["cleanup"]["branch_deleted"] is True
    assert subprocess.run(["git", "-C", str(ws), "rev-parse", "--verify", branch],
                          capture_output=True).returncode != 0


# --------------------------------------------------------------------------- #
# W10.4 — cost telemetry: TURN_END usage accumulates into the record
# --------------------------------------------------------------------------- #

def test_cost_tokens_accumulate_from_turn_end_usage(tmp_path):
    from coworker.providers.base import TokenUsage

    (tmp_path / "ws").mkdir()

    class UsageProvider(ScriptedProvider):
        def complete(self, *, model, messages, tools=None, **settings):
            turn = self._turns.pop(0)
            # every turn reports usage so the cost ledger is exercised
            turn.usage = TokenUsage(input=100, output=40, cache_read=5, cache_write=2)
            return turn

    provider = UsageProvider([
        _tool_turn("grep", {"pattern": "a"}, "c1"),
        _text_turn("done"),
    ])
    runner = _runner(tmp_path, provider)
    record = runner.spawn({"description": "x"})
    assert record["state"] == COMPLETED
    # two round-trips (tool + final) × usage
    assert record["cost"]["tokens"]["input"] == 200
    assert record["cost"]["tokens"]["output"] == 80
    assert record["cost"]["tokens"]["cache_read"] == 10
    assert record["cost"]["tokens"]["cache_write"] == 4


def test_cost_tokens_default_to_zero_without_usage(tmp_path):
    (tmp_path / "ws").mkdir()
    runner = _runner(tmp_path, ScriptedProvider([_text_turn("done")]))
    record = runner.spawn({"description": "x"})
    assert record["cost"]["tokens"] == {
        "input": 0, "output": 0, "cache_read": 0, "cache_write": 0}


# --------------------------------------------------------------------------- #
# W10.5 — flywheel backflow: subagent output → memory-auto library asset
# --------------------------------------------------------------------------- #

@pytest.mark.usefixtures("offline_046_cli")
def test_save_subagent_judgment_backflow(tmp_path):
    from coworker.goals.tools import goal_tools

    lib = KdnaLibrary(root=tmp_path / "library")
    _seed_work_priority_060(lib)

    (tmp_path / "ws").mkdir()
    runner = _runner(tmp_path, ScriptedProvider([_text_turn("ok")]), library=lib)
    record = runner.spawn({"description": "x"})

    from coworker.goals.core import GoalStore

    s = GoalStore(tmp_path / "ws")
    tools = {t.__name__: t for t in goal_tools(s, library=lib, runner=runner)}
    saved = tools["save_subagent_judgment"](
        record["subagent_id"], "团队评审私规", ["任何改动必须带测试"],
        boundaries=["不重写代码"], value_order=["正确性", "简洁"],
    )
    assert saved["ok"], saved
    entry = saved["entry"]
    # W11-verbatim metadata: memory-auto lifecycle + provenance context_ref
    assert entry["lifecycle"] == "memory-auto"
    assert entry["provenance"] == {"kind": "subagent",
                                   "context_ref": record["subagent_id"],
                                   "goal_id": None}
    assert entry["source"] == "memory-auto"
    assert entry["asset_id"] == f"kdna:memory-auto:{record['subagent_id']}"
    # installed into the library, searchable
    hits = lib.search(q="评审私规")
    assert any(e["asset_id"] == entry["asset_id"] for e in hits)


def test_save_subagent_judgment_refuses_without_context_ref(tmp_path):
    from coworker.goals.core import GoalStore
    from coworker.goals.tools import goal_tools
    from coworker.tools.kdna_library import KdnaLibrary

    lib = KdnaLibrary(root=tmp_path / "library")
    (tmp_path / "ws").mkdir()
    runner = _runner(tmp_path, ScriptedProvider([]), library=lib)
    tools = {t.__name__: t for t in goal_tools(GoalStore(tmp_path / "ws"),
                                               library=lib, runner=runner)}
    # no subagent record → provenance.context_ref unavailable → refuse (W11)
    refused = tools["save_subagent_judgment"]("sub-nope", "t", ["a"])
    assert not refused["ok"] and "context_ref" in refused["error"]


@pytest.mark.usefixtures("offline_046_cli")
def test_bind_steering_bumps_library_use_count(tmp_path):
    from coworker.goals.tools import goal_tools
    from coworker.goals.core import GoalStore

    lib = KdnaLibrary(root=tmp_path / "library")
    _seed_work_priority_060(lib)

    s = GoalStore(tmp_path)
    g = s.create("x", {"desired_end_state": "d", "verification_evidence": "v"})[
        "goal"]["goal_id"]
    tools = {t.__name__: t for t in goal_tools(s, library=lib)}
    r = tools["bind_steering"](
        g, [{"asset_id": "kdna:pack:work-priority", "governs": "战略纪律"}])
    assert r["ok"], r
    entry = next(e for e in lib.assets()
                 if e["asset_id"] == "kdna:pack:work-priority")
    assert entry["usage"]["use_count"] == 1  # 推荐采纳计入 use_count (W11)


# -- B5 §5: MCP tools enter a child engine ONLY via an explicit grant ----------
def _mcp_tool(name):
    from coworker.tools import schema as ai

    def _invoke(**kwargs):
        return {"ok": True}

    _invoke.__name__ = name
    _, server, tool = name.split("__", 2)
    _invoke.__aisuite_tool_metadata__ = ai.ToolMetadata(
        name=name, category="mcp", risk_level="medium", requires_approval=True,
        metadata={"mcp_source": {"server": server, "tool": tool}},
    )
    _invoke.__coworker_schema__ = {
        "type": "function",
        "function": {"name": name, "description": "mcp", "parameters": {"type": "object", "properties": {}}},
    }
    return _invoke


def test_child_engine_no_mcp_tools_by_default(tmp_path):
    engine = build_task_engine(
        _pkg(),
        workspace=tmp_path,
        provider=ScriptedProvider([]),
        model="m",
        mcp_tools=[_mcp_tool("mcp__fs__read"), _mcp_tool("mcp__fs__write")],
    )
    names = set(engine.registry.names())
    assert "mcp__fs__read" not in names and "mcp__fs__write" not in names


def test_child_engine_mcp_tool_exact_grant(tmp_path):
    engine = build_task_engine(
        _pkg(tools={"grant": ["mcp__fs__read"], "mode": "auto"}),
        workspace=tmp_path,
        provider=ScriptedProvider([]),
        model="m",
        mcp_tools=[_mcp_tool("mcp__fs__read"), _mcp_tool("mcp__fs__write")],
    )
    names = set(engine.registry.names())
    assert "mcp__fs__read" in names
    assert "mcp__fs__write" not in names


def test_child_engine_mcp_server_grant_opens_whole_server(tmp_path):
    engine = build_task_engine(
        _pkg(tools={"grant": ["mcp__fs"], "mode": "auto"}),
        workspace=tmp_path,
        provider=ScriptedProvider([]),
        model="m",
        mcp_tools=[_mcp_tool("mcp__fs__read"), _mcp_tool("mcp__git__read")],
    )
    names = set(engine.registry.names())
    assert "mcp__fs__read" in names
    assert "mcp__git__read" not in names  # different server, not granted


# -- B5 §10.2: task-package browser declaration (CDP dual-mode + fail-closed) --
def test_child_engine_browser_cdp_without_endpoint_fails_closed(tmp_path):
    with pytest.raises(ValueError) as exc:
        build_task_engine(
            _pkg(browser={"mode": "cdp"}),  # no endpoint, no env
            workspace=tmp_path, provider=ScriptedProvider([]), model="m",
        )
    assert "cdp" in str(exc.value).lower()
    assert "endpoint" in str(exc.value).lower()


def test_child_engine_browser_default_headless(tmp_path):
    engine = build_task_engine(
        _pkg(), workspace=tmp_path, provider=ScriptedProvider([]), model="m"
    )
    assert engine.browser_mode == "headless"
    assert engine.browser_endpoint is None


def test_child_engine_browser_cdp_with_endpoint(tmp_path):
    engine = build_task_engine(
        _pkg(browser={"mode": "cdp", "endpoint": "http://127.0.0.1:9222"}),
        workspace=tmp_path, provider=ScriptedProvider([]), model="m",
    )
    assert engine.browser_mode == "cdp"
    assert engine.browser_endpoint == "http://127.0.0.1:9222"


def test_child_engine_browser_cdp_endpoint_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_BROWSER_CDP", "http://127.0.0.1:9333")
    engine = build_task_engine(
        _pkg(browser={"mode": "cdp"}),
        workspace=tmp_path, provider=ScriptedProvider([]), model="m",
    )
    assert engine.browser_mode == "cdp"
    assert engine.browser_endpoint == "http://127.0.0.1:9333"


def test_child_engine_browser_invalid_mode_rejected(tmp_path):
    with pytest.raises(ValueError):
        build_task_engine(
            _pkg(browser={"mode": "weird"}),
            workspace=tmp_path, provider=ScriptedProvider([]), model="m",
        )

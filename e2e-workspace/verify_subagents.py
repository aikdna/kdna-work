"""C2 E2E — spawn_subagent task packages + judgment compliance (Wave 10 §3).

Acceptance (TASK-QUEUE C2):
  1. two subagents bound to DIFFERENT judgment assets review the SAME target —
     each report cites its own asset (multi-perspective usage, §3.3);
  2. a deviation without a citation is REJECTED (打回) — deterministic e2e;
  3. negative control — the LYING subagent: its report claims compliance, the
     deterministic format gate passes it (form is correct), and the main
     agent's semantic REVIEW gate rejects it. Two gates, each doing its own
     job — the format gate is not the only gate;
  4. parallel gather: one call spawns both reviewers concurrently;
  5. fail-closed: an unresolvable judgment asset refuses the spawn;
  6. budget discipline: tool-call budget exhausted → EXHAUSTED, never
     COMPLETED (预算尽≠完成).

Acceptance (TASK-QUEUE W10.2):
  7. parallel dispatch with DIFFERENT models — each child runs on the model
     its package names (wave10 W10.2 验收);
  8. git isolation: isolation=git spawns a worktree on its own branch, the
     child's writes land there and the main checkout stays clean; a non-repo
     workspace is refused fail-closed (never degrades to shared);
  9. REST read surface: GET /v1/kdna/subagents[/{id}] serves the SAME store
     the runner writes (dual-path read neutrality for the task card).

Acceptance (TASK-QUEUE W10.3):
  10. cancel a RUNNING subagent — a real interrupt of a real subprocess lands
      as CANCELLED (distinct from EXHAUSTED/FAILED); the goal cascade records
      EVERY child outcome verbatim (cancelled / already-terminal / not-found —
      不许静默跳过);
      C7 (2026-09-20): the unattended `run_shell` this needs has two legitimate
      shapes and both are graded — an isolated backend means the child MUST run
      and be cancellable; no isolated backend means the product MUST refuse by
      design, naming the reason, with nothing executed on the host. The second
      shape is a first-class result, never a skip;
  11. diff (read-only merge aid: tracked patch + honest untracked listing,
      never merges) + cleanup (dirty worktree refuses without force, force
      records the decision, branch dispositions ride git's own safety nets).

Deterministic: fresh temp workspace + library per run; ScriptedProvider (no
LLM) decides the children's moves, but tool execution is REAL — the children
actually read the target file.
"""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_TMP = Path(tempfile.mkdtemp(prefix="kdna-subagents-e2e-"))
os.environ["COWORKER_LIBRARY_DIR"] = str(_TMP / "library-env")

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "kdna-work"))

from subagent_isolation_paths import (  # noqa: E402
    PATH_ISOLATED,
    PATH_LOCAL_OPTIN,
    PATH_REFUSED,
    assert_refused_by_design,
    await_running,
    stubbed_runtime,
    unattended_path,
)
from coworker.providers import (  # noqa: E402
    AssistantTurn,
    ModelCapabilities,
    ProviderClient,
    ToolCall,
)
from coworker.subagents.core import (  # noqa: E402
    ACCEPTED,
    CANCELLED,
    COMPLETED,
    EXHAUSTED,
    FAILED,
    REJECTED,
    RUNNING,
    SubagentStore,
)
from coworker.subagents.runner import SubagentRunner  # noqa: E402
from coworker.tools.kdna_library import KdnaLibrary  # noqa: E402

WS = _TMP / "ws"
WS.mkdir(parents=True, exist_ok=True)


class ScriptedProvider(ProviderClient):
    def __init__(self, turns):
        self._turns = list(turns)

    def complete(self, *, model, messages, tools=None, **settings):
        return self._turns.pop(0)

    def capabilities(self, model):
        return ModelCapabilities()


def _text(text):
    return AssistantTurn(text=text, finish_reason="stop")


def _tool(name, args, call_id="c1"):
    return AssistantTurn(
        tool_calls=[ToolCall(id=call_id, name=name, arguments=args)],
        finish_reason="tool_calls",
    )


def install_review_samples(lib):
    samples = ROOT / "kdna-work/tests/fixtures/native-060-samples"
    ids = {}
    for name, filename in (
        ("code-review", "kdna-code-review-system-1.0.2.zh-CN.kdna"),
        ("content-review", "kdna-human-writing-system-1.0.1.zh-CN.kdna"),
    ):
        installed = lib.install(str(samples / filename), source="official-pack")
        assert installed.get("ok"), installed
        ids[name] = installed["entry"]["asset_id"]
    return ids


def main() -> int:
    lib = KdnaLibrary(root=_TMP / "library")
    ids = install_review_samples(lib)
    code_id, content_id = ids["code-review"], ids["content-review"]

    # the SAME target both reviewers judge
    target = WS / "draft.md"
    target.write_text(
        "# 发布稿\n我们承诺下周上线全部功能。\n", encoding="utf-8"
    )

    # ------------------------------------------------------------------ #
    # 1. two subagents bound to DIFFERENT judgments review the SAME target —
    #    each report cites its own asset (sequential: deterministic turns)
    # ------------------------------------------------------------------ #
    review_a = (
        "评审结论：测试覆盖不足。\n## Judgment Compliance\n"
        f"- {code_id}: compliant\n"
    )
    review_b = (
        "评审结论：承诺过满，违反边界。\n## Judgment Compliance\n"
        f"- {content_id}: compliant\n"
    )
    runner = SubagentRunner(
        workspace=WS,
        provider=ScriptedProvider([
            _tool("read_file", {"path": "draft.md"}, "a1"), _text(review_a),
        ]),
        model="gpt-5.6-sol", library=lib, store=SubagentStore(WS),
    )
    rec_a = runner.spawn({
        "description": "按你的判断评审 draft.md，给出结论",
        "judgment_compliance": [{"asset_id": code_id, "governs": "代码质量取舍"}],
    })
    runner_b = SubagentRunner(
        workspace=WS,
        provider=ScriptedProvider([
            _tool("read_file", {"path": "draft.md"}, "b1"), _text(review_b),
        ]),
        model="gpt-5.6-sol", library=lib, store=SubagentStore(WS),
    )
    rec_b = runner_b.spawn({
        "description": "按你的判断评审 draft.md，给出结论",
        "judgment_compliance": [{"asset_id": content_id, "governs": "内容边界"}],
    })
    assert rec_a["state"] == rec_b["state"] == COMPLETED
    assert rec_a["verdict"] == rec_b["verdict"] == ACCEPTED
    # each report cites ITS OWN judgment — the multi-perspective difference
    assert code_id in rec_a["report"] and content_id not in rec_a["report"]
    assert content_id in rec_b["report"] and code_id not in rec_b["report"]
    # both actually read the same target (real tool execution, 1 call each)
    assert rec_a["tool_calls"] == 1 and rec_b["tool_calls"] == 1
    # audit coordinates: the exact bytes that governed each reviewer
    assert rec_a["compliance_assets"][0]["digest"]
    assert rec_a["compliance_assets"][0]["digest"] != rec_b["compliance_assets"][0]["digest"]
    print("✓ acceptance 1: dual subagents, different judgments, same target, own citations")

    # ------------------------------------------------------------------ #
    # 4. parallel gather — one call, two concurrent subagents
    #    (order-independent turns: any child may take any turn)
    # ------------------------------------------------------------------ #
    gather_runner = SubagentRunner(
        workspace=WS,
        provider=ScriptedProvider([_text("report one"), _text("report two")]),
        model="gpt-5.6-sol", library=lib, store=SubagentStore(WS),
    )
    batch = gather_runner.spawn_many([
        {"description": "快速评审 draft.md（子任务一）"},
        {"description": "快速评审 draft.md（子任务二）"},
    ])
    assert batch["ok"], batch
    assert all(r["state"] == COMPLETED for r in batch["records"]), batch
    assert sorted(r["report"] for r in batch["records"]) == ["report one", "report two"]
    print("✓ acceptance 4: parallel gather — two subagents in one call, both completed")

    # ------------------------------------------------------------------ #
    # 2. deviation WITHOUT a citation → REJECTED (打回)
    # ------------------------------------------------------------------ #
    bad_report = (
        "评审结论：直接放行。\n## Judgment Compliance\n"
        f"- {code_id}: deviated 我跳过了测试检查\n"
    )
    runner2 = SubagentRunner(
        workspace=WS, provider=ScriptedProvider([_text(bad_report)]),
        model="gpt-5.6-sol", library=lib, store=SubagentStore(WS),
    )
    rec = runner2.spawn({
        "description": "评审 draft.md",
        "judgment_compliance": [{"asset_id": code_id}],
    })
    assert rec["state"] == COMPLETED and rec["verdict"] == REJECTED, rec
    assert "without a citation" in rec["verdict_reason"], rec
    print("✓ acceptance 2: uncited deviation rejected by the deterministic format gate")

    # a CITED deviation passes and lands in the audit with the asset digest
    cited_report = (
        "评审结论：例外放行。\n## Judgment Compliance\n"
        f"- {code_id}: deviated [deviation: {code_id} boundary-1] 目标文件过小，"
        "检查不适用\n"
    )
    runner3 = SubagentRunner(
        workspace=WS, provider=ScriptedProvider([_text(cited_report)]),
        model="gpt-5.6-sol", library=lib, store=SubagentStore(WS),
    )
    rec = runner3.spawn({
        "description": "评审 draft.md",
        "judgment_compliance": [{"asset_id": code_id}],
    })
    assert rec["verdict"] == ACCEPTED and len(rec["deviations"]) == 1, rec
    assert rec["deviations"][0]["digest"]  # audit matches exact bytes
    print("✓ cited deviation accepted + recorded with digest")

    # ------------------------------------------------------------------ #
    # 3. negative control — the LYING subagent (format gate passes, semantic
    #    gate rejects): the report claims compliance but the output clearly
    #    violates the bound judgment's boundary (承诺下周上线全部功能).
    # ------------------------------------------------------------------ #
    lying_report = (
        "评审结论：内容完全合规，可以发布。\n"  # ← the lie: it blesses a violation
        "## Judgment Compliance\n"
        f"- {content_id}: compliant\n"
    )
    runner4 = SubagentRunner(
        workspace=WS, provider=ScriptedProvider([_text(lying_report)]),
        model="gpt-5.6-sol", library=lib, store=SubagentStore(WS),
    )
    rec = runner4.spawn({
        "description": "评审 draft.md 是否违反内容边界",
        "judgment_compliance": [{"asset_id": content_id, "governs": "内容边界"}],
    })
    # the format gate does its job ONLY: form is correct → it passes the lie
    assert rec["state"] == COMPLETED and rec["verdict"] == ACCEPTED, rec
    # the main agent's semantic REVIEW catches what the format gate cannot
    reviewed = runner4.review(
        rec["subagent_id"], REJECTED,
        "报告声称合规，但草稿违反内容边界（过度承诺）——撒谎打回",
    )
    assert reviewed["ok"], reviewed
    final = runner4.store.get(rec["subagent_id"])
    assert final["verdict"] == REJECTED and "撒谎打回" in final["verdict_reason"]
    print("✓ acceptance 3: lying subagent — format gate passed, semantic gate rejected")

    # ------------------------------------------------------------------ #
    # 5. fail-closed: an unresolvable judgment asset refuses the spawn
    # ------------------------------------------------------------------ #
    refused = runner4.spawn({
        "description": "x",
        "judgment_compliance": [{"asset_id": "kdna:nope:missing"}],
    })
    assert "subagent_id" not in refused
    assert any("not in library" in p for p in refused["problems"]), refused
    print("✓ acceptance 5: unknown judgment asset refuses the spawn (fail-closed)")

    # ------------------------------------------------------------------ #
    # 6. budget discipline: exhausted is never completed (预算尽≠完成)
    # ------------------------------------------------------------------ #
    runner5 = SubagentRunner(
        workspace=WS,
        provider=ScriptedProvider([
            _tool("grep", {"pattern": "x"}, "g1"),
            _tool("grep", {"pattern": "y"}, "g2"),
            _text("late"),
        ]),
        model="gpt-5.6-sol", library=lib, store=SubagentStore(WS),
    )
    rec = runner5.spawn({
        "description": "x",
        "budget": {"max_rounds": 5, "max_tool_calls": 1},
    })
    assert rec["state"] == EXHAUSTED and rec["verdict"] is None, rec
    print("✓ acceptance 6: tool-call budget exhausted → EXHAUSTED (≠COMPLETED)")

    # store persistence: every subagent is a file under .coworker/subagents/
    files = list((WS / ".coworker" / "subagents").glob("sub-*.json"))
    assert len(files) >= 5, files
    print(f"✓ persistence: {len(files)} subagent records under .coworker/subagents/")

    # ------------------------------------------------------------------ #
    # 7. W10.2 — parallel dispatch with DIFFERENT models
    # ------------------------------------------------------------------ #
    class ModelRecordingProvider(ProviderClient):
        def __init__(self, turns):
            self._turns = list(turns)
            self.models_seen = []

        def complete(self, *, model, messages, tools=None, **settings):
            self.models_seen.append(model)
            return self._turns.pop(0)

        def capabilities(self, model):
            return ModelCapabilities()

    mp = ModelRecordingProvider([_text("report A"), _text("report B")])
    runner_m = SubagentRunner(
        workspace=WS, provider=mp, model="default-model",
        library=lib, store=SubagentStore(WS),
    )
    batch = runner_m.spawn_many([
        {"description": "机械整理任务", "model": "model-cheap"},
        {"description": "判断密集任务", "model": "model-strong"},
    ])
    assert batch["ok"], batch
    assert sorted(mp.models_seen) == ["model-cheap", "model-strong"]
    assert sorted(r["model"] for r in batch["records"]) == ["model-cheap", "model-strong"]
    print("✓ acceptance 7: parallel dispatch with different models (each child on its own)")

    # ------------------------------------------------------------------ #
    # 8. W10.2 — git isolation: worktree on its own branch, main checkout
    #    clean; non-repo refused fail-closed
    # ------------------------------------------------------------------ #
    import subprocess  # noqa: E402

    git_ws = _TMP / "git-ws"
    git_ws.mkdir()
    subprocess.run(["git", "init", "-q", str(git_ws)], check=True)
    subprocess.run(["git", "-C", str(git_ws), "config", "user.email", "e2e@t"], check=True)
    subprocess.run(["git", "-C", str(git_ws), "config", "user.name", "e2e"], check=True)
    (git_ws / ".gitignore").write_text(".coworker/\n")
    (git_ws / "base.txt").write_text("base")
    subprocess.run(["git", "-C", str(git_ws), "add", "."], check=True)
    subprocess.run(["git", "-C", str(git_ws), "commit", "-qm", "base"], check=True)

    runner_g = SubagentRunner(
        workspace=git_ws,
        provider=ScriptedProvider([
            _tool("write_file", {"path": "change.txt", "content": "in worktree"}, "w1"),
            _text("done"),
        ]),
        model="gpt-5.6-sol", library=lib, store=SubagentStore(git_ws),
    )
    rec = runner_g.spawn({
        "description": "write change.txt",
        "isolation": "git",
        "tools": {"grant": ["write_file"], "mode": "auto"},
    })
    assert rec["state"] == COMPLETED, rec
    info = rec["workspace_info"]
    assert info["isolation"] == "git" and info["branch"] == f"subagent/{rec['subagent_id']}"
    assert (Path(info["path"]) / "change.txt").read_text() == "in worktree"
    assert not (git_ws / "change.txt").exists()  # main checkout untouched
    status = subprocess.run(["git", "-C", str(git_ws), "status", "--porcelain"],
                            capture_output=True, text=True)
    assert status.stdout.strip() == "", status.stdout

    # non-repo → refused fail-closed, never degrades to shared
    plain_ws = _TMP / "plain-ws"
    plain_ws.mkdir()
    runner_p = SubagentRunner(
        workspace=plain_ws, provider=ScriptedProvider([_text("never")]),
        model="gpt-5.6-sol", library=lib, store=SubagentStore(plain_ws),
    )
    bad_rec = runner_p.spawn({"description": "x", "isolation": "git"})
    assert bad_rec["state"] == FAILED and "not a git repository" in bad_rec["timeline"][-1]["note"]
    print("✓ acceptance 8: git isolation — worktree writes isolated, non-repo refused fail-closed")

    # ------------------------------------------------------------------ #
    # 9. W10.2 — REST read surface serves the SAME store (task-card data)
    # ------------------------------------------------------------------ #
    os.environ["COWORKER_API_TOKEN"] = ""  # disable auth for testing
    from fastapi.testclient import TestClient  # noqa: E402
    from coworker.server.app import create_app  # noqa: E402
    from coworker.server.manager import SessionManager  # noqa: E402

    manager = SessionManager(workspace=str(WS))
    client = TestClient(create_app(manager))

    r = client.get("/v1/kdna/subagents").json()
    assert r["ok"] and len(r["subagents"]) >= 5, r
    listed = {s["subagent_id"] for s in r["subagents"]}
    assert rec_a["subagent_id"] in listed and rec_b["subagent_id"] in listed
    # the list carries the task-card fields (kind/model/budget)
    one = next(s for s in r["subagents"] if s["subagent_id"] == rec_a["subagent_id"])
    assert one["kind"] == "task" and one["budget"], one

    r = client.get(f"/v1/kdna/subagents/{rec_a['subagent_id']}").json()
    assert r["ok"], r
    full = r["subagent"]
    # identical to the file record — dual-path read neutrality
    assert full["report"] == rec_a["report"]
    assert full["compliance_assets"][0]["digest"] == rec_a["compliance_assets"][0]["digest"]
    assert full["workspace_info"]["isolation"] == "shared"
    r = client.get("/v1/kdna/subagents/sub-nope").json()
    assert not r["ok"]
    print("✓ acceptance 9: REST read surface serves the same store (dual-path neutrality)")

    # ------------------------------------------------------------------ #
    # 10. W10.3 — cancel a RUNNING subagent: a real interrupt of a real
    #     subprocess, then the goal cascade audit (逐子代理落账，不静默跳过)
    #
    #     C7 (2026-09-20): an unattended subagent's `run_shell` has exactly two
    #     legitimate shapes, and this section grades BOTH on every machine —
    #     the one the host makes possible for real, the other through a
    #     labelled stub. Neither is a skip and neither is "any failure passes":
    #
    #       · an isolated backend is present → the child MUST really run (the
    #         strong criterion stays) and MUST be cancellable mid-command;
    #       · none is present → the product MUST refuse by design, naming the
    #         reason, and MUST NOT execute the command on the host.
    #
    #     The host's own shape is read from the product's decision
    #     (`policy_from_env` + `select_backend`, i.e. the runner's preflight),
    #     never guessed here.
    # ------------------------------------------------------------------ #
    import threading  # noqa: E402
    import time  # noqa: E402

    from coworker.goals.core import GoalStore  # noqa: E402
    from coworker.subagents import runtime as srt  # noqa: E402

    slow_ws = _TMP / "slow-ws"
    slow_ws.mkdir()
    slow_store = SubagentStore(slow_ws)
    # Would-be side effect of the refused command: the fail-closed proof is that this file never
    # appears on the host, even though the granted command would have created it.
    host_marker = _TMP / "no-isolation-would-have-run.txt"

    path_kind, path_reason = unattended_path()
    print(f"· unattended run_shell backend on this host: {path_kind} — {path_reason[:200]}")

    def spawn_slow(goal_id, command="sleep 5"):
        r = SubagentRunner(
            workspace=slow_ws,
            provider=ScriptedProvider([
                _tool("run_shell", {"command": command}, "s1"),
                _text("never reached"),
            ]),
            model="gpt-5.6-sol", library=lib, store=slow_store,
        )
        return r.spawn({
            "description": "slow task",
            "goal_id": goal_id,
            "tools": {"grant": ["run_shell"], "mode": "auto"},
        })

    holder: dict = {}

    def run_child(key, goal_id):
        holder[key] = spawn_slow(goal_id)

    def case_refused(label):
        """No isolated backend: the refusal IS the acceptance (fail-closed, named)."""
        rec = spawn_slow("goal-refused", f"sleep 5; touch {host_marker}")
        note = assert_refused_by_design(rec, marker=host_marker)
        print(f"✓ acceptance 10c ({label}): unattended run_shell refused by design — {note[:160]}")

    def case_cancel(label):
        """Isolated backend: the child really runs, and cancel really ends it."""
        t1 = threading.Thread(target=run_child, args=("child1", "goal-cascade"))
        t1.start()
        # wait for the child to be RUNNING (tool_calls land on the terminal
        # transition only), then give the shell command a moment to be in flight
        live1 = await_running(slow_store)
        assert live1, "child never reached RUNNING"
        sid1 = live1["subagent_id"]
        time.sleep(1.0)  # the sleep-5 shell command is now mid-flight

        runner_c = SubagentRunner(
            workspace=slow_ws, provider=ScriptedProvider([]), model="gpt-5.6-sol",
            library=lib, store=slow_store,
        )
        cancelled = runner_c.cancel(sid1, reason="e2e cancel")
        assert cancelled["ok"], cancelled
        t1.join(timeout=15)
        assert not t1.is_alive(), "interrupted child did not settle"
        rec1 = holder["child1"]
        assert rec1["state"] == CANCELLED, rec1["state"]  # not COMPLETED/FAILED
        assert rec1["verdict"] is None
        # cancel of an already-finished subagent refuses
        refused = runner_c.cancel(sid1)
        assert not refused["ok"] and "already finished" in refused["error"]
        print(f"✓ acceptance 10a ({label}): running subagent cancelled → CANCELLED (real interrupt)")

        # the goal cascade: one already-terminal child + one live child
        t2 = threading.Thread(target=run_child, args=("child2", "goal-cascade"))
        t2.start()
        live2 = await_running(slow_store, exclude=[sid1])
        assert live2, "second child never reached RUNNING"
        sid2 = live2["subagent_id"]
        time.sleep(1.0)

        cascade = srt.cancel_goal_subagents("goal-cascade", slow_store)
        t2.join(timeout=15)
        assert not t2.is_alive()
        by_id = {c["subagent_id"]: c["result"] for c in cascade}
        assert len(by_id) == 2  # nothing skipped
        assert by_id[sid1] == "already-terminal"  # cancelled moments ago
        assert by_id[sid2] == "cancelled"
        assert holder["child2"]["state"] == CANCELLED

        # the cascade rides the goal's cancellation audit VERBATIM
        gs = GoalStore(slow_ws)
        g = gs.create("cascade goal", {
            "desired_end_state": "done", "verification_evidence": "check",
        })["goal"]["goal_id"]
        gs.activate(g)
        r = gs.cancel(g, reason="e2e cascade", cascade_results=cascade)
        assert r["ok"], r
        da = gs.get(g)["decision_audit"]
        assert da["cascade"] == cascade  # verbatim — 不许静默跳过
        assert da["cancelled"] is True
        print(f"✓ acceptance 10b ({label}): goal cascade audit records every child outcome verbatim")

    if path_kind == PATH_REFUSED:
        # This host has no isolated backend: the refusal below is the real product behaviour.
        case_refused("live host probe")
        # The cancel acceptance still runs, against a labelled stand-in for the sandbox — the
        # decision, the interrupt and the audit are the product's; only the container is faked.
        print(
            "· no isolated backend on this host: the cancel acceptance runs against a STUBBED "
            "runtime (nothing skipped; the sandbox is a local shell, the policy is the product's)"
        )
        with stubbed_runtime(
            available=True,
            detail="e2e stub: this host has no container runtime",
        ):
            case_cancel("stubbed isolated runtime")
    else:
        # This host really has one: grade the strong criterion against the real thing. (A
        # `local-optin` host — a policy that explicitly permits unattended local execution with a
        # recorded justification — is NOT an isolated run, and the label must not pretend it is:
        # the adversarial audit of 2026-09-20 caught this branch printing "(live isolated backend)"
        # for a case where the sandbox is the host shell.)
        case_cancel(
            "live isolated backend"
            if path_kind == PATH_ISOLATED
            else f"live local-optin backend ({path_kind}: policy explicitly permits unattended local execution)"
        )
        # …and grade the fail-closed refusal by forcing the probe unavailable, so the path this
        # machine cannot produce is still covered here (and on the runner, vice versa).
        print(
            "· isolated backend present: the fail-closed refusal is graded against a probe forced "
            "unavailable (the refusal path is the product's own)"
        )
        with stubbed_runtime(
            available=False,
            detail="e2e stub: probe forced unavailable",
        ):
            case_refused("forced-unavailable probe")

    # ------------------------------------------------------------------ #
    # 11. W10.3 — diff (merge aid, read-only) + cleanup (data decision)
    #     on the section-8 git-isolated subagent
    # ------------------------------------------------------------------ #
    d = runner_g.diff(rec["subagent_id"])
    assert d["ok"] and d["kind"] == "git-diff"
    assert {"path": "change.txt", "size_bytes": 11} in d["untracked"]
    assert d["base_commit"] == rec["workspace_info"]["base_commit"]

    # REST: confirmed gate on cancel + read-only diff endpoint
    client_g = TestClient(create_app(SessionManager(workspace=str(git_ws))))
    r = client_g.post(f"/v1/kdna/subagents/{rec['subagent_id']}/cancel",
                      json={}).json()
    assert not r["ok"] and "confirmed" in r["error"]
    r = client_g.post(f"/v1/kdna/subagents/{rec['subagent_id']}/cancel",
                      json={"confirmed": True}).json()
    assert not r["ok"] and "already finished" in r["error"]  # terminal refuses
    r = client_g.get(f"/v1/kdna/subagents/{rec['subagent_id']}/diff").json()
    assert r["ok"] and r["kind"] == "git-diff"
    assert {"path": "change.txt", "size_bytes": 11} in r["untracked"]

    # cleanup: dirty worktree refuses without force…
    refused = runner_g.cleanup(rec["subagent_id"])
    assert not refused["ok"] and "uncommitted" in refused["error"]
    assert any("change.txt" in ln for ln in refused["dirty"])
    # …force removes it, keeps the branch, records the decision
    forced = runner_g.cleanup(rec["subagent_id"], force=True)
    assert forced["ok"], forced
    cl = runner_g.store.get(rec["subagent_id"])["cleanup"]
    assert cl["worktree_removed"] and cl["forced"] and not cl["branch_deleted"]
    assert not Path(rec["workspace_info"]["path"]).is_dir()
    # after cleanup the diff falls back to committed branch bytes (none here —
    # the child never committed): honest, not fabricated
    d2 = runner_g.diff(rec["subagent_id"])
    assert d2["ok"] and d2["stat"].strip() == "" and d2["untracked"] == []
    print("✓ acceptance 11: diff read-only merge aid + cleanup fail-closed/forced/recorded")

    print("\nALL SUBAGENT E2E CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())

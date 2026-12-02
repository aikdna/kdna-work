"""WF-21 — a review that cited evidence in words gets one keyed repackaging turn.

V's run `20260925T090449Z-c342308c` (snapshot `1b421799`): the reviewer produced complete
`checks[]` but wrote `evidence_ids` as human descriptions of what it ran, while the link gate
requires the evidence table's own keys (provider call ids). It refused with `unresolved_evidence`
and, because that reason was not retryable, the one-shot repackaging turn never fired.

Negative force: on the pre-fix shape `needs_contract_correction` answers False, and
`contract_reminder` does not exist.
"""
import json

from coworker.assistant_project_review import (
    CONTRACT_REMINDER,
    contract_reminder,
    needs_contract_correction,
)


def review_with_described_evidence():
    return {
        "evidence_linked": False,
        "link_reason": "unresolved_evidence",
        "source_reads": ["source/flip.py"],
        "evidence": {
            "call_01_MUOyLpOAtpOTFvRVWgwe8480": {
                "kind": "command", "command": "cd source && python3 flip.py abc",
            },
            "call_02_read": {"kind": "source_read", "path": "source/flip.py"},
        },
    }


def test_described_evidence_still_earns_the_one_shot_repackaging_turn():
    review = review_with_described_evidence()
    assert needs_contract_correction(review) is True
    assert needs_contract_correction({**review, "source_reads": []}) is False
    assert needs_contract_correction(review, already_corrected=True) is False


def test_the_ask_offers_the_real_keys_as_data_not_as_a_verdict():
    ask = contract_reminder(review_with_described_evidence()["evidence"])
    assert "call_01_MUOyLpOAtpOTFvRVWgwe8480" in ask
    assert "call_02_read" in ask
    assert "不要补造证据" in ask
    assert "不要为了通过而改结论" in ask


def test_a_review_with_no_evidence_is_not_coached():
    assert contract_reminder({}) == CONTRACT_REMINDER
    assert contract_reminder(None) == CONTRACT_REMINDER


def test_the_whole_review_rule_replaces_the_per_check_rule():
    """WF-21 门①（`3b247709`）的三条性质，钉在**判定层**（retry/链接决定的入口）。

    1. **改回旧形状必红**：旧形状下"逐条缺 `source_read`"直接落 `missing_source_read` 且**不可纠正**
       （`missing_source_read` 不在 `LINK_RETRY_REASONS`）——本用例断言它**在集合里且可纠正**；
       把 `missing_source_read` 从集合里去掉，这条立刻红。
    2. **伪造键不得通过**：`unresolved_evidence` 仍可纠正（真键才链接；伪造键不会因为任何改动被放行）。
       把 `unresolved_evidence` 从集合里去掉、或把 `evidence_linked` 置真，这里会红。
    3. **整份零 `source_read` 不得链接**：本入口要求 `source_reads` 非空——整份没读过源文件时**不给纠正**，
       直接以具名原因失败（`:278` 的设计闸）。去掉该要求，这条红。
    """
    described = {"evidence_linked": False, "link_reason": "unresolved_evidence",
                 "source_reads": ["source/flip.py"]}
    unread = {"evidence_linked": False, "link_reason": "missing_source_read", "source_reads": []}
    per_check_shortfall = {"evidence_linked": False, "link_reason": "missing_source_read",
                           "source_reads": ["source/flip.py"]}

    assert needs_contract_correction(described) is True            # ② forged keys stay repairable
    assert needs_contract_correction(per_check_shortfall) is True   # ① old shape would answer False
    assert needs_contract_correction(unread) is False              # ③ zero reads is never accepted
    assert needs_contract_correction({"evidence_linked": True, "link_reason": None,
                                      "source_reads": ["source/flip.py"]}) is False


def test_the_review_level_rule_accepts_a_check_that_cited_only_its_command(tmp_path):
    """WF-21 门① **行为层**（`3b247709`；V 的 run `20260925T094318Z-06e1827f`）。

    上一节（判定层）钉的是"这条原因可不可纠正"，**对门①没有否定力**：`missing_source_read`
    早在 `c830ace5` 就进了 `LINK_RETRY_REASONS`，所以改回旧形状那三条断言照样为真。真正会翻的是
    **链接决定本身**，就是本用例。

    V 第三次重走的事实（读于该 run 自己的机器态 `evidence/wf21e-03-machine-state.json`
    → `/corrected_reply_analysis`）：一次性纠正之后，5 条 checks **全部**改用真键，但只有 2 条同时引了
    `source_read`；另 3 条只引 `command`——**其中一条是 `inspection`**（它用 `ls -la`／`find`／
    `shasum` 观察冻结源件的文件清单），另两条是 `execution`。逐条要求 `source_read` 因此把整份结论
    记成 `missing_source_read`。→ 规则改成**整份一次**：`reads` 非空即可，**并且不要再把
    `inspection` 单独收紧回 `source_read`**（上面那条 `inspection` 就是反例，收紧即复现同一失败）。

    四条性质同处一例：①只引自己跑过的命令的执行类核对项**不再被拒**（旧形状上这条断言的是
    `missing_source_read`，改回旧形状必红）；②`inspection` 用命令观察源件同样不被拒；
    ③伪造键仍 `unresolved_evidence`；④整份零 `source_read` 仍 `missing_source_read`（引了多少条命令都不行）。
    """
    from coworker.assistant_project_review import assessment

    source = tmp_path / "source"
    manifest = [{"path": "README.md", "bytes": 1, "sha256": "x"}]
    messages = [
        {"role": "assistant", "tool_calls": [
            {"id": "read", "function": {"name": "read_file",
                                        "arguments": '{"path":"source/README.md"}'}},
            {"id": "run", "function": {"name": "run_shell",
                                       "arguments": '{"command":"python3 flip.py abc"}'}}]},
        {"role": "tool", "tool_call_id": "read", "_display": {"tool_status": "ok"},
         "content": '{"content":"source read"}'},
        {"role": "tool", "tool_call_id": "run", "_display": {"tool_status": "ok"},
         "content": '{"exit_code":0}'},
    ]
    criteria = ["说明来源", "跑过脚本"]
    # ① inspection 用命令观察冻结源件；② execution 只引它自己跑的那条命令 —— 两条都只引 command
    command_only = [
        {"criterion": "说明来源", "method": "inspection", "expected": "清单符合",
         "observed": "ls -la / shasum 亲验", "evidence_ids": ["run"]},
        {"criterion": "跑过脚本", "method": "execution", "expected": "cba",
         "observed": "独立运行", "evidence_ids": ["run"]},
    ]

    def review(checks):
        return json.dumps({"verdict": "pass", "checks": checks}, ensure_ascii=False)

    linked = assessment(review(command_only), messages, source=source, manifest=manifest,
                        criteria=criteria)
    assert linked["link_reason"] != "missing_source_read", linked
    assert linked["evidence_linked"] is True and linked["verdict"] == "assessment_recorded", linked

    # ③ 伪造键不得通过（真键是 run，混进来的这条在证据表里不存在）
    forged = [command_only[0], dict(command_only[1], evidence_ids=["made-up-call"])]
    unresolved = assessment(review(forged), messages, source=source, manifest=manifest,
                            criteria=criteria)
    assert unresolved["link_reason"] == "unresolved_evidence", unresolved
    assert unresolved["evidence_linked"] is False, unresolved

    # ④ 整份零 source_read：把 read 这条调用与它的结果一起去掉，只留 run（**改调用表，不是丢整条
    # assistant 消息**——丢整条会把 run 的 call id 一起带走，于是得到 unresolved_evidence，测不到本性质）
    no_reads = []
    for message in messages:
        if message.get("tool_call_id") == "read":
            continue
        if message.get("tool_calls"):
            message = {**message, "tool_calls": [call for call in message["tool_calls"]
                                                 if call["id"] != "read"]}
        no_reads.append(message)
    all_execution = [dict(command_only[0], method="execution"), command_only[1]]
    silent = assessment(review(all_execution), no_reads, source=source, manifest=manifest,
                        criteria=criteria)
    assert silent["link_reason"] == "missing_source_read", silent
    assert silent["evidence_linked"] is False and silent["source_reads"] == [], silent


def test_a_review_that_covers_every_criterion_and_adds_extras_still_links(tmp_path):
    """WF-21 第三闸（`assistant_project_review.py:403-405` 的成员检查，读于 `9ad8d2a7`；
    V 的 run `20260925T100011Z-31c5cf71`）。

    那一趟：复核把 6 条任务判据**逐字全覆盖**，另外多给了 2 条自标「（补充）」的核对项，门却答
    `uncovered_criteria` —— 判据成员检查被写成"逐字白名单"，于是"多做几条"被记成覆盖不足。
    改成**覆盖导向**：任务判据必须全被覆盖（缺一条仍 `uncovered_criteria`），**额外项允许**，
    且**每一条（含额外项）都要过**证据键可解析／`method` 合法／`execution` 必须有命令或预览；
    额外项另记进 `extra_checks` 供人审（`checks ⊆ criteria` 不再成立，靠这个字段看）。

    四条性质同处一例：**(a)** 全覆盖＋两条额外 → 链接（旧逻辑在这里必红 `uncovered_criteria`）；
    **(b)** 少覆盖一条任务判据 → 仍 `uncovered_criteria`；**(c)** 伪造键 → `unresolved_evidence`；
    **(d)** 整份零 `source_read` → 不得链接。
    """
    from coworker.assistant_project_review import assessment

    source = tmp_path / "source"
    manifest = [{"path": "README.md", "bytes": 1, "sha256": "x"}]
    messages = [
        {"role": "assistant", "tool_calls": [
            {"id": "read", "function": {"name": "read_file",
                                        "arguments": '{"path":"source/README.md"}'}},
            {"id": "run", "function": {"name": "run_shell",
                                       "arguments": '{"command":"python3 flip.py abc"}'}}]},
        {"role": "tool", "tool_call_id": "read", "_display": {"tool_status": "ok"},
         "content": '{"content":"source read"}'},
        {"role": "tool", "tool_call_id": "run", "_display": {"tool_status": "ok"},
         "content": '{"exit_code":0}'},
    ]
    criteria = ["说明来源", "跑过脚本"]
    extra = "（补充）顺手验了编码"
    full = [
        {"criterion": "说明来源", "method": "inspection", "expected": "e", "observed": "o",
         "evidence_ids": ["read"]},
        {"criterion": "跑过脚本", "method": "execution", "expected": "e", "observed": "o",
         "evidence_ids": ["run"]},
        {"criterion": extra, "method": "inspection", "expected": "e", "observed": "o",
         "evidence_ids": ["read"]},
    ]

    def review(checks):
        return json.dumps({"verdict": "pass", "checks": checks}, ensure_ascii=False)

    # (a) 全覆盖＋额外项 → 链接（旧形状在这里答 uncovered_criteria）
    covered_plus_extra = assessment(review(full), messages, source=source, manifest=manifest,
                                    criteria=criteria)
    assert covered_plus_extra["evidence_linked"] is True, covered_plus_extra
    assert covered_plus_extra["verdict"] == "assessment_recorded", covered_plus_extra
    assert covered_plus_extra["extra_checks"] == [extra], covered_plus_extra

    # (b) 少覆盖一条任务判据（额外项再多也不算覆盖）
    missing = assessment(review([full[0], full[2]]), messages, source=source, manifest=manifest,
                         criteria=criteria)
    assert missing["link_reason"] == "uncovered_criteria", missing

    # (c) 伪造键仍被拒，哪怕任务判据已经全覆盖
    forged = [dict(full[0], evidence_ids=["made-up-call"]), full[1], full[2]]
    unresolved = assessment(review(forged), messages, source=source, manifest=manifest,
                            criteria=criteria)
    assert unresolved["link_reason"] == "unresolved_evidence", unresolved

    # (d) 整份零 source_read：额外项也救不了（把读取那条调用与它的结果一起摘掉）
    no_reads = []
    for message in messages:
        if message.get("tool_call_id") == "read":
            continue
        if message.get("tool_calls"):
            message = {**message, "tool_calls": [call for call in message["tool_calls"]
                                                 if call["id"] != "read"]}
        no_reads.append(message)
    silent_checks = [dict(check, method="execution", evidence_ids=["run"]) for check in full]
    silent = assessment(review(silent_checks), no_reads, source=source, manifest=manifest,
                        criteria=criteria)
    assert silent["evidence_linked"] is False, silent
    assert silent["link_reason"] == "missing_source_read", silent


def test_a_check_that_forgot_the_source_read_gets_the_one_shot_ask_named():
    """WF-21 second half: V's run `20260925T093144Z-5364b4a9` — 7 of 8 checks were fine, one check
    cited only a command, and the gate answered `missing_source_read` while the one-shot ask never
    fired. The ask now names that class; the gate's acceptance is unchanged."""
    review = {
        "evidence_linked": False, "link_reason": "missing_source_read",
        "source_reads": ["source/flip.py"],
        "evidence": {"call_03_read": {"kind": "source_read", "path": "source/flip.py"}},
    }
    assert needs_contract_correction(review) is True
    ask = contract_reminder(review["evidence"], review["link_reason"])
    assert "source_read" in ask and "证据" in ask        # the missing class is named, in words
    # Nothing about acceptance changes: an unnamed reason adds nothing.
    assert "本次未通过的原因" not in contract_reminder({}, None)

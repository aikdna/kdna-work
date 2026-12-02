"""Formal review analysis must not masquerade as a new artifact declaration.

Drafted from source 5811186; no tests have been run for this candidate.
The recorded B4 review mentioned three slash-joined supplemental filenames in
observed text. The existing public extractor treats them as one missing path.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json

import pytest

from coworker.answer_claims import check_answer, find_claims, make_answer_auditor
from coworker.engine import TurnEngine
from coworker.events import EventType
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.tools import ToolRegistry


JOINED = "方案报价.csv/活动约束.md/筹备会议纪要.md"
SOURCE_NAMES = JOINED.split("/")  # Three synthetic input files, never a production token heuristic.
OUTPUT = "work/复核成果.md"


def written(root, name, data=b"synthetic source\n"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def formal_review(verdict="pass"):
    return {
        "verdict": verdict,
        "checks": [{
            "criterion": "F2 来源约束",
            "method": "inspection",
            "expected": "对照 " + JOINED + "，不把源文件当新交付",
            "observed": "已核对 " + JOINED + "；源材料 sha256: " + "a" * 64,
            "evidence_ids": ["call-source-a", "call-source-b", "call-source-c"],
        }],
        "findings": ["复核分析 " + JOINED + "；历史哈希 sha256: " + "b" * 64],
    }


def encoded(value, style):
    text = json.dumps(value, ensure_ascii=False, indent=2 if style == "pretty" else None)
    if style == "fenced":
        return "复核结果：\n```json\n" + text + "\n```"
    return text


@pytest.mark.parametrize("style", ["compact", "pretty", "fenced"])
@pytest.mark.parametrize("verdict", ["pass", "fail", "unverified"])
def test_formal_review_analysis_fields_do_not_create_delivery_claims(tmp_path, style, verdict):
    value = formal_review(verdict)
    digests = [written(tmp_path, name, name.encode()) for name in SOURCE_NAMES]
    value["checks"][0]["observed"] = JOINED + " 已逐个读取；" + "; ".join(
        "源材料哈希 sha256: " + digest for digest in digests)
    value["checks"][0]["evidence_ids"] += [
        "scratch/evidence/source-read.txt", "sha256: " + "c" * 64,
        "spill:992ed9bc22ec0e0c",
    ]
    # Source mentions in every analysis field remain analysis, even as valid paths.
    value["checks"][0]["criterion"] += " scratch/evidence/source-read.txt"
    text = encoded(value, style)
    assert find_claims(text) == []
    check = check_answer(text, [tmp_path])
    assert check["counts"] == {"claims": 0, "ok": 0, "mismatch": 0, "unchecked": 0}
    assert check["scanned_files"] == 0
    assert check["block"] is None


@pytest.mark.parametrize("location", ["root", "artifacts", "check-extra", "nested"])
@pytest.mark.parametrize("wrong", [False, True])
def test_explicit_file_hash_declarations_inside_a_review_are_still_verified(tmp_path, location, wrong):
    digest = written(tmp_path, OUTPUT)
    declaration = {"path": OUTPUT, "sha256": "a" * 64 if wrong else digest}
    value = formal_review()
    if location == "root":
        value.update(declaration)
    elif location == "artifacts":
        value["artifacts"] = [declaration]
    elif location == "check-extra":
        value["checks"][0]["artifacts"] = [declaration]
    else:
        value = {"review": value, "artifacts": [declaration]}
    check = check_answer(encoded(value, "compact"), [tmp_path])
    assert [(row["path"], row["status"]) for row in check["verdicts"]] == [
        (OUTPUT, "digest_mismatch" if wrong else "ok")]
    assert ("✗ 哈希不符" in check["block"]) is wrong


@pytest.mark.parametrize("declaration", [
    {"path": "out/genuinely-missing.md"},
    {"artifacts": [{"path": "out/genuinely-missing.md"}]},
    {"artifacts": ["out/genuinely-missing.md"]},
])
def test_explicit_missing_artifact_still_warns_inside_formal_review(tmp_path, declaration):
    value = formal_review()
    value.update(declaration)
    check = check_answer(encoded(value, "compact"), [tmp_path])
    assert [(row["path"], row["status"]) for row in check["verdicts"]] == [
        ("out/genuinely-missing.md", "missing")]
    assert "✗ 会话目录里没有这个文件" in check["block"]


@pytest.mark.parametrize("wrong", [False, True])
def test_suffix_named_directories_are_not_split_or_globally_exempted(tmp_path, wrong):
    # This exact slash-joined token can legally be a real path in an explicit declaration.
    digest = written(tmp_path, JOINED)
    value = formal_review()
    value["artifacts"] = [{"path": JOINED, "sha256": "d" * 64 if wrong else digest}]
    check = check_answer(encoded(value, "pretty"), [tmp_path])
    assert [(row["path"], row["status"]) for row in check["verdicts"]] == [
        (JOINED, "digest_mismatch" if wrong else "ok")]


@pytest.mark.parametrize("case", [
    "no-verdict", "wrong-verdict", "list-verdict", "no-findings", "wrong-findings",
    "empty-checks", "wrong-checks", "non-object-check", "missing-criterion",
    "non-string-criterion", "empty-expected", "object-observed", "wrong-method",
    "list-method", "string-evidence", "empty-evidence", "object-evidence-entry",
])
def test_incomplete_or_wrong_shaped_review_does_not_gain_an_exemption(tmp_path, case):
    value = formal_review()
    check = value["checks"][0]
    if case == "no-verdict":
        del value["verdict"]
    elif case == "wrong-verdict":
        value["verdict"] = "accepted"
    elif case == "list-verdict":
        value["verdict"] = ["pass"]
    elif case == "no-findings":
        del value["findings"]
    elif case == "wrong-findings":
        value["findings"] = {"observed": JOINED}
    elif case == "empty-checks":
        value["checks"] = []
    elif case == "wrong-checks":
        value["checks"] = check
    elif case == "non-object-check":
        value["checks"].append("wrong row")
    elif case == "missing-criterion":
        del check["criterion"]
    elif case == "non-string-criterion":
        check["criterion"] = 7
    elif case == "empty-expected":
        check["expected"] = " "
    elif case == "object-observed":
        check["observed"] = {"description": JOINED}
    elif case == "wrong-method":
        check["method"] = "guess"
    elif case == "list-method":
        check["method"] = ["inspection"]
    elif case == "string-evidence":
        check["evidence_ids"] = "call-source-a"
    elif case == "empty-evidence":
        check["evidence_ids"] = []
    elif case == "object-evidence-entry":
        check["evidence_ids"] = [{"id": "call-source-a"}]
    claims = find_claims(encoded(value, "compact"))
    assert any(row["path"] == JOINED for row in claims)
    assert check_answer(encoded(value, "pretty"), [tmp_path])["counts"]["mismatch"] >= 1


@pytest.mark.parametrize("style", ["plain", "non-review-json", "malformed-json"])
def test_other_json_plain_text_and_malformed_json_keep_existing_path_checks(tmp_path, style):
    if style == "plain":
        text = "文件位置 `" + JOINED + "`"
    elif style == "non-review-json":
        text = json.dumps({"observed": JOINED, "analysis": "sha256: " + "e" * 64}, ensure_ascii=False)
    else:
        text = encoded(formal_review(), "compact")[:-1]
    assert any(row["path"] == JOINED for row in find_claims(text))
    assert check_answer(text, [tmp_path])["counts"]["mismatch"] >= 1


class FinalOnlyProvider(ProviderClient):
    def __init__(self, answer):
        self.answer, self.calls = answer, 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        return AssistantTurn(text=self.answer, finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def test_real_engine_final_review_keeps_valid_json_without_new_footer(tmp_path):
    for name in SOURCE_NAMES:
        written(tmp_path, name)
    value = formal_review()
    value["checks"] = [dict(copy.deepcopy(value["checks"][0]), criterion=f"F{index + 1}")
                       for index in range(14)]
    answer = encoded(value, "compact")
    provider = FinalOnlyProvider(answer)
    engine = TurnEngine(provider=provider, registry=ToolRegistry(),
                        permissions=PermissionEngine(workspace_root=tmp_path), model="synthetic")
    engine.answer_auditor = make_answer_auditor([tmp_path])

    async def collect():
        return [event async for event in engine.run("复核已有成果；分析本身不是新的文件交付。")]

    events = asyncio.run(collect())
    message = next(event for event in events if event.type is EventType.ASSISTANT_MESSAGE)
    assert message.data["text"] == answer
    assert message.data["artifact_claim_check"] == {}
    assert engine.messages[-1]["content"] == answer
    assert json.loads(engine.messages[-1]["content"]) == value
    assert provider.calls == 1  # Synthetic provider only; no model/network.

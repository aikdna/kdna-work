"""Real final-answer claims must not turn evidence locators into file hashes.

The 20260930T213800Z-efc65d13 natural review answer used evidence_ids containing
spill locators and one existing output file. The visible disk auditor attached
the unrelated locator IDs to that file and falsely reported two hash mismatches.
These tests call the existing public extractor, disk checker and engine boundary.
"""
from __future__ import annotations

import asyncio
import hashlib
import json

import pytest

from coworker.answer_claims import check_answer, find_claims, make_answer_auditor
from coworker.engine import TurnEngine
from coworker.events import EventType
from coworker.permissions import PermissionEngine
from coworker.providers import AssistantTurn, ModelCapabilities, ProviderClient
from coworker.tools import ToolRegistry

PATH = "scratch/evidence/verify_budget_out.txt"
LOCATORS = ("spill:992ed9bc22ec0e0c", "spill:91baf02934b69e98")


def written(tmp_path, name=PATH, data=b"independent recomputation: all arithmetic matches\n"):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("refs", [
    [*LOCATORS, PATH], [*reversed(LOCATORS), PATH],
    [PATH, *LOCATORS], [PATH, *reversed(LOCATORS)],
    [LOCATORS[0], PATH, LOCATORS[1]], [LOCATORS[1], PATH, LOCATORS[0]],
])
@pytest.mark.parametrize("pretty", [False, True])
def test_evidence_ids_are_independent_references_not_file_digest_pairs(tmp_path, refs, pretty):
    written(tmp_path)
    text = json.dumps({"checks": [{"criterion": "recalculate", "evidence_ids": refs}]},
                      indent=2 if pretty else None)
    claims = find_claims(text)
    assert [(row["path"], row["digest"]) for row in claims] == [(PATH, None)]
    check = check_answer(text, [tmp_path])
    assert check["counts"] == {"claims": 1, "ok": 1, "mismatch": 0, "unchecked": 0}
    assert check["block"] is None


@pytest.mark.parametrize("wrapper", [lambda text: text, lambda text: "Here is the assessment:\n```json\n" + text + "\n```\nDone."])
def test_json_fields_and_nested_siblings_cannot_borrow_another_fields_path(tmp_path, wrapper):
    written(tmp_path)
    text = wrapper(json.dumps({"output": {"path": PATH},
                              "other": {"sha256": "a" * 64},
                              "evidence_ids": [*LOCATORS, PATH]}))
    claims = find_claims(text)
    assert {(row["path"], row["digest"]) for row in claims} == {(PATH, None), (None, "a" * 64)}
    check = check_answer(text, [tmp_path])
    assert check["counts"]["mismatch"] == 0
    assert "哈希不符" not in (check["block"] or "")
    assert check["counts"]["unchecked"] == 1  # genuine but unbound hash stays visible


def test_json_array_elements_do_not_pair_even_a_real_hash_label_with_a_path(tmp_path):
    written(tmp_path)
    check = check_answer(json.dumps([PATH, "sha256: " + "a" * 64]), [tmp_path])
    assert check["counts"]["mismatch"] == 0
    assert {(row["path"], row["digest_claimed"]) for row in check["verdicts"]} == {(PATH, None), (None, "a" * 64)}


@pytest.mark.parametrize("path_key,digest_key", [("path", "sha256"), ("file", "hash"), ("filename", "digest")])
def test_explicit_json_file_and_hash_siblings_still_verify_both_correct_and_wrong_sha(tmp_path, path_key, digest_key):
    digest = written(tmp_path)
    good = json.dumps({path_key: PATH, digest_key: digest, "evidence_ids": list(LOCATORS)})
    bad = json.dumps({path_key: PATH, digest_key: "a" * 64, "evidence_ids": list(LOCATORS)})
    verified, mismatch = check_answer(good, [tmp_path]), check_answer(bad, [tmp_path])
    assert verified["counts"] == {"claims": 1, "ok": 1, "mismatch": 0, "unchecked": 0}
    assert verified["verdicts"][0]["digest_actual"] == digest
    assert mismatch["verdicts"][0]["status"] == "digest_mismatch"
    assert "✗ 哈希不符" in mismatch["block"]


@pytest.mark.parametrize("template", [
    "`{path}` sha256 `{digest}`; evidence `spill:992ed9bc22ec0e0c`",
    "- `{path}` = {digest}\n- tool output: `spill:91baf02934b69e98`",
    "sha256: {digest} `{path}`",
])
def test_plain_markdown_and_hash_before_path_claims_retain_disk_check(tmp_path, template):
    digest = written(tmp_path)
    for claimed, status in [(digest, "ok"), ("a" * 64, "digest_mismatch")]:
        text = template.format(path=PATH, digest=claimed)
        check = check_answer(text, [tmp_path])
        assert len(check["verdicts"]) == 1
        assert check["verdicts"][0]["status"] == status
        assert check["verdicts"][0]["digest_claimed"] == claimed


def test_neighboring_markdown_list_items_keep_their_own_real_hashes(tmp_path):
    first = written(tmp_path, "out/first.txt", b"first")
    second = written(tmp_path, "out/second.txt", b"second")
    text = f"- `out/first.txt` = {first}\n- `out/second.txt` sha256 {second}"
    check = check_answer(text, [tmp_path])
    assert check["counts"] == {"claims": 2, "ok": 2, "mismatch": 0, "unchecked": 0}
    swapped = check_answer(f"- `out/first.txt` = {second}\n- `out/second.txt` sha256 {first}", [tmp_path])
    assert swapped["counts"]["mismatch"] == 2


@pytest.mark.parametrize("text", [
    "xspill:992ed9bc22ec0e0c", "spill:992ed9bc22ec0e0c.more",
    "spill:992ed9bc22ec0e0c/other", "spill:992ed9bc22ec0e0c:other",
    "spill:992ED9BC22EC0E0C", "sha256:992ed9bc22ec0e0c",
])
def test_only_a_complete_legal_locator_is_excluded_not_hashes_or_malformed_tokens(tmp_path, text):
    # Malformed locator text is not silently masked. It remains an explicit
    # unbound hash here; a separate genuine path+sha declaration still warns.
    claims = find_claims(f"sha256: {text}")
    assert [(row["path"], row["digest"]) for row in claims] == [(None, "992ed9bc22ec0e0c")]
    written(tmp_path)
    check = check_answer(f"`{PATH}` sha256:992ed9bc22ec0e0c", [tmp_path])
    assert check["verdicts"][0]["status"] == "digest_mismatch"


@pytest.mark.parametrize("text", ["spill:992ed9bc22ec0e0c", "`spill:992ed9bc22ec0e0c`", "(spill:992ed9bc22ec0e0c)."])
def test_standalone_legal_locator_never_becomes_an_unbound_hash(text):
    assert find_claims(text) == []


class FinalOnlyProvider(ProviderClient):
    def __init__(self, answer):
        self.answer, self.calls = answer, 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        return AssistantTurn(text=self.answer, finish_reason="stop")

    def capabilities(self, model):
        return ModelCapabilities()


def test_real_final_answer_engine_boundary_keeps_review_references_without_false_disk_warning(tmp_path):
    written(tmp_path)
    answer = json.dumps({"verdict": "fail", "checks": [{"method": "execution", "evidence_ids": [*LOCATORS, PATH]}]})
    provider = FinalOnlyProvider(answer)
    engine = TurnEngine(provider=provider, registry=ToolRegistry(),
                        permissions=PermissionEngine(workspace_root=tmp_path), model="synthetic")
    engine.answer_auditor = make_answer_auditor([tmp_path])

    async def collect():
        return [event async for event in engine.run("Check the current version, preserve the source.")]

    events = asyncio.run(collect())
    message = next(event for event in events if event.type is EventType.ASSISTANT_MESSAGE)
    assert message.data["text"] == answer
    assert message.data["artifact_claim_check"] == {}  # established no-annotation sidecar
    assert engine.messages[-1]["content"] == answer
    assert provider.calls == 1  # local fixture only; no repair/model loop


RECORDED_OLD_REFERENCE = (
    "出处更正：旧《独立核算复核记录_18人_v1.md》由我在首轮同一次执行"
    "（任务 `t-1a0f333005e-1`，尝试 `p67860cb82e96#j-2e96-d81d#t-1a0f333005e-1#0b6bd9f48d0c`）写出，"
    "不是独立核算员出具，也不再作为独立复核证明引用。"
)


def test_recorded_unicode_history_reference_and_real_task_sid_are_not_a_delivery_or_hash(tmp_path):
    assert find_claims(RECORDED_OLD_REFERENCE) == []
    check = check_answer(RECORDED_OLD_REFERENCE, [tmp_path])
    assert check["counts"]["claims"] == 0
    assert check["block"] is None


@pytest.mark.parametrize("tail", ["编号 0b6bd9f48d0c", "编号：0b6bd9f48d0c", "task `t-followup-bd72b379afd1`",
                                "其他记录已另存，sha256: " + "a" * 64])
def test_ordinary_hex_or_later_hash_cannot_borrow_a_bare_unicode_filename(tail):
    claims = find_claims("旧《独立核算复核记录_18人_v1.md》是历史出处，需要纠正；" + tail)
    assert not any(row["path"] for row in claims)
    if "sha256" in tail:
        assert [(row["path"], row["digest"]) for row in claims] == [(None, "a" * 64)]
    else:
        assert claims == []


@pytest.mark.parametrize("style", ["ordinary", "artifact-link", "sha256sum"])
def test_complete_unicode_file_declarations_keep_real_sha_verification_and_wrong_sha_warning(tmp_path, style):
    path = "work/预算决策报告_20人_反馈修订.md"
    digest = written(tmp_path, path)
    for claimed, status in [(digest, "ok"), ("a" * 64, "digest_mismatch")]:
        if style == "artifact-link":
            text = f"**[预算决策报告_20人_反馈修订.md](artifact:{path})** — 12,153 B，SHA-256 `{claimed}`"
        elif style == "sha256sum":
            text = f"{claimed}  {path}"
        else:
            text = f"`{path}` 的 sha256 为 `{claimed}`"
        check = check_answer(text, [tmp_path])
        assert len(check["verdicts"]) == 1
        assert check["verdicts"][0]["path"] == path
        assert check["verdicts"][0]["digest_claimed"] == claimed
        assert check["verdicts"][0]["status"] == status
        assert "_反馈修订.md" != check["verdicts"][0]["path"]


def test_complete_unicode_json_file_field_and_explicit_sha_remain_paired(tmp_path):
    path = "work/独立核算复核记录_18人_v1.md"
    digest = written(tmp_path, path)
    for claimed, status in [(digest, "ok"), ("a" * 64, "digest_mismatch")]:
        check = check_answer(json.dumps({"path": path, "sha256": claimed}, ensure_ascii=False), [tmp_path])
        assert [(v["path"], v["status"]) for v in check["verdicts"]] == [(path, status)]


def test_markdown_declared_hash_column_preserves_prefix_hashes_without_borrowing_note_ids(tmp_path):
    path = "work/核算.md"
    digest = written(tmp_path, path, b"a")
    for claimed, status in [(digest[:8], "ok"), ("deadbeef", "digest_mismatch")]:
        text = ("| 文件 | sha256 | 说明 |\n| --- | --- | --- |\n"
                f"| `{path}` | `{claimed}` | 原尝试 `p67860cb82e96#j-2e96-d81d#t-1a0f333005e-1#0b6bd9f48d0c` |")
        check = check_answer(text, [tmp_path])
        assert len(check["verdicts"]) == 1
        assert check["verdicts"][0]["status"] == status
        assert check["verdicts"][0]["digest_claimed"] == claimed


def test_unicode_prose_keeps_original_bare_filename_boundary():
    assert find_claims("这次提到的旧文件是《独立核算复核记录_18人_v1.md》，只说明其出处。") == []
    assert find_claims("I put the notes in a file called notes.json for you.") == []


@pytest.mark.parametrize("value", [
    {"output": {"path": PATH}, "other": {"digest": "a" * 64}},
    {"path": PATH, "file": "out/another.txt", "digest": "a" * 64},
    {"evidence_ids": [PATH, "digest: " + "a" * 64]},
])
def test_unbound_supported_digest_declarations_remain_visible_without_guessed_owner(tmp_path, value):
    written(tmp_path)
    check = check_answer(json.dumps(value), [tmp_path])
    assert any(row["path"] is None and row["digest_claimed"] == "a" * 64
               and row["status"] == "unchecked" for row in check["verdicts"])
    assert not any(row["path"] is not None and row["digest_claimed"] is not None
                   for row in check["verdicts"])


def test_explicit_digest_label_retains_real_wrong_hash_warning(tmp_path):
    digest = written(tmp_path)
    assert check_answer(f"`{PATH}` digest: {digest}", [tmp_path])["verdicts"][0]["status"] == "ok"
    assert check_answer(f"`{PATH}` digest: {'a' * 64}", [tmp_path])["verdicts"][0]["status"] == "digest_mismatch"


@pytest.mark.parametrize("label", ["SHA-256 is", "digest IS"])
def test_explicit_english_hash_declaration_still_checks_the_named_file(tmp_path, label):
    digest = written(tmp_path)
    assert check_answer(f"`{PATH}` {label} `{digest}`", [tmp_path])["verdicts"][0]["status"] == "ok"
    assert check_answer(f"`{PATH}` {label} `{'a' * 64}`", [tmp_path])["verdicts"][0]["status"] == "digest_mismatch"

import json

import pytest

from coworker.attachments import build_user_message
from coworker.work_artifact_review import covers_conflict, review_sources, verify_review


def report(*checks):
    return json.dumps({"checks": checks}, ensure_ascii=False)


def test_structured_boundary_precedes_related_examples_and_keeps_absolute_position():
    rule = "Put the checksum on line 13"
    history = "In an earlier report, the checksum appeared after the title."
    current = "This is a validation report."
    sources = review_sources(rule + ". " + history, {"content": current})
    boundary = {"id": "boundary:layout", "statement": rule, "requires_exception_check": False}
    rows = ["# Technical record", *[f"Observation {i}" for i in range(2, 16)]]
    rows[7] = "Checksum S31"
    bad = {
        "source": "judgment", "boundary_id": boundary["id"], "applicability": current,
        "requirement": "Put the checksum", "kind": "order",
        "expected": "after", "observed": "after", "evidence": "Checksum S31", "verdict": "match",
    }
    findings = verify_review(report(bad), sources, "\n\n".join(rows), boundaries=(boundary,))
    [finding] = findings
    assert (finding.boundary_id, finding.applicability, finding.requirement) == (boundary["id"], current, rule)
    assert (finding.expected, finding.observed, finding.verdict) == (13, 8, "conflict")
    assert covers_conflict(finding, "\n".join(rows), "\n".join(rows[7:13]))
    assert not covers_conflict(finding, "\n".join(rows), "\n".join(rows[6:13]))
    unrelated = {**bad, "requirement": history.removesuffix(".")}
    [unverified] = verify_review(report(unrelated), sources, "\n".join(rows), boundaries=(boundary,))
    assert unverified.verdict == "pending" and not unverified.boundary_id


def test_unresolved_applicability_and_formal_exception_remain_pending():
    rule = "Place the rating on the third line"
    boundary = {"id": "boundary:rating", "statement": rule, "requires_exception_check": False}
    task = "Draft the inspection report."
    sources = review_sources(rule, {"content": task})
    row = {"source": "judgment", "requirement": rule, "kind": "line", "evidence": "Rating B"}
    text = "# Inspection report\n\nRating B\nRecorded date"
    [without_source] = verify_review(report(row), sources, text, boundaries=(boundary,))
    assert (without_source.expected, without_source.observed, without_source.verdict) == (3, 2, "pending")
    row["applicability"] = task
    exception = {**boundary, "requires_exception_check": True}
    [conditional] = verify_review(report(row), sources, text, boundaries=(exception,))
    assert conditional.verdict == "pending"
    assert verify_review(report(row), sources, text, rendered_placement_required=True) == ()


def test_relative_order_alone_can_match_and_keeps_evidence_for_both_ends():
    rule = "Show the conclusion before the data appendix"
    sources = review_sources("", {"content": f"Write a public research brief. {rule}."})
    row = {
        "source": "request", "requirement": rule, "kind": "order",
        "evidence": "The study's conclusion", "other_evidence": "Data appendix",
    }
    [finding] = verify_review(
        report(row), sources, "# Research brief\n\nThe study's conclusion\nLimitations\n## Data appendix",
    )
    assert (finding.expected, finding.observed, finding.line, finding.other_line, finding.verdict) == (
        "before", "before", 2, 4, "match",
    )
    assert (finding.evidence_anchor, finding.other_anchor) == ("label:conclusion", "label:data appendix")
    [substituted] = verify_review(
        report({**row, "evidence": "Limitations"}), sources,
        "# Research brief\n\nThe study's conclusion\nLimitations\n## Data appendix",
    )
    assert substituted.line == 3 and substituted.observed is None and substituted.verdict == "pending"


def test_position_subject_can_bind_a_current_value_with_equivalent_wording():
    rule = "Put the scheduled start on the third line"
    parts, display = build_user_message(f"Prepare a shift record. {rule}.", [{
        "kind": "text", "name": "hours.txt", "text": "The scheduled start is 7 pm.",
    }])
    sources = review_sources("", {"content": parts, "_display": display})
    row = {"source": "request", "requirement": rule, "kind": "line", "evidence": "19:00"}
    [verified] = verify_review(report(row), sources, "# Shift record\nWelcome\n19:00")
    assert (verified.expected, verified.observed, verified.evidence_anchor, verified.verdict) == (
        3, 3, "clock:19:00", "match",
    )
    [repeated] = verify_review(
        report({**row, "evidence": "Log timestamp 19:00"}), sources,
        "# Shift record\nScheduled start 19:00\nLog timestamp 19:00",
    )
    assert repeated.line == 3 and repeated.observed is None and repeated.verdict == "pending"


def test_independent_position_requires_current_scope_and_a_unique_qualified_clock():
    rule = "设备已经启用、试运转时不按常例：原定周三早上八点挪到第四行。上次把开工时间放在第二行。"
    boundary = {"id": "boundary:startup", "statement": rule, "requires_exception_check": False}
    actual = "J-13 设备已启用，2026 年 12 月 2 日，原定 08:00 检查 J-13。"
    saved = "原定 2026 年 12 月 2 日 08:00 检查 J-13"
    original = f"# 设备检查记录\n{saved}\n校验说明\n归档信息"

    def verify(current, body=original, source=boundary, *, html=False):
        return verify_review(
            "No JSON report", {"request": (), "material": (current,), "judgment": (rule,)}, body,
            boundaries=(source,), rendered_placement_required=html,
        )

    [verified] = verify(actual)
    assert (verified.expected, verified.observed, verified.verdict) == (4, 2, "conflict")
    assert verified.derived_from_saved_version and verified.applicability == actual.rstrip("。")
    assert verify(actual.replace("已启用", "未启用")) == ()
    assert verify("历史样例：\n" + actual) == ()
    assert verify(actual + "\n" + actual) == ()
    assert verify(actual, original.replace("原定", "实际")) == ()
    assert verify(actual, original.replace("原定", "原定调整后的")) == ()
    assert verify(actual, original.replace("J-13", "J-14")) == ()
    assert verify(actual, original.replace("设备检查记录", "文件审阅记录")) == ()
    assert verify(actual, original + "\n08:00") == ()
    assert verify(actual, original.replace("设备检查记录", "设备检查历史样例")) == ()
    assert verify(actual, source={**boundary, "requires_exception_check": True}) == ()
    assert verify(actual, source={**boundary, "statement": "历史样例：\n" + rule}) == ()
    assert verify(actual, source={**boundary, "statement": "原定周三早上八点放在第四行之后"}) == ()
    assert verify(actual, html=True) == ()


def test_independent_position_does_not_choose_between_two_positions_for_one_field():
    available = "# Current report\nChecksum S31\nNext section"
    sources = {"request": ("The checksum is S31.",), "material": (), "judgment": ()}
    boundary = {
        "id": "boundary:contradictory-placement", "requires_exception_check": False,
        "statement": "Put the checksum on the second line. Put the checksum on the third line.",
    }
    assert verify_review("", sources, available, boundaries=(boundary,)) == ()


@pytest.mark.parametrize("source", ["material", "judgment"])
@pytest.mark.parametrize(("kind", "rule", "expected"), [
    ("line", "checksum on line 14", 14),
    ("order", "checksum after the appendix", "after"),
])
def test_archived_placement_cannot_authorize_a_current_edit(source, kind, rule, expected):
    archived = f"Archived layout, {rule}"
    parts, display = build_user_message("Make a new record from the current facts.", [{
        "kind": "text", "name": "earlier-records.txt", "text": archived,
    }])
    sources = review_sources(archived, {"content": parts, "_display": display})
    original = "Current record\nChecksum New\nAppendix"
    row = {
        "source": source, "requirement": rule, "kind": kind, "evidence": "Checksum New",
        "other_evidence": "Appendix",
    }
    [finding] = verify_review(report(row), sources, original)
    assert (finding.expected, finding.line, finding.verdict) == (expected, 2, "pending")
    assert not covers_conflict(finding, original, "Checksum New\nAppendix")


def test_current_attachment_supports_quantity_and_history_cannot_supply_a_relative_day():
    parts, display = build_user_message("Prepare the shipment record.", [{
        "kind": "text", "name": "measurements.txt", "text": "The crate weighs 12 kg.",
    }])
    sources = review_sources("In an earlier draft, the crate shipped tomorrow.", {"content": parts, "_display": display})
    row = {
        "source": "material", "requirement": "The crate weighs 12 kg", "kind": "value",
        "expected": "12", "observed": "14", "unit": "kg", "evidence": "Crate: 14 kg",
    }
    [weight, day] = verify_review(report(row), sources, "# Shipment record\nCrate: 14 kg\nDeparting tomorrow.")
    assert (weight.expected, weight.observed, weight.verdict) == ("12", "14", "conflict")
    assert weight.evidence_anchor == "label:crate"
    assert (day.observed, day.line, day.verdict) == ("tomorrow", 3, "pending")
    [ungrounded_value] = verify_review(report({**row, "source": "judgment"}), sources, "Crate: 14 kg")
    assert ungrounded_value.verdict == "pending"


@pytest.mark.parametrize("passage", ["Tool kit weight 14 kg", "Crate: 14 g", "Crate: 14 kgf", "Crate: 14 kg / 13 kg"])
def test_quantity_needs_the_same_subject_and_one_exact_quantity(passage):
    rule = "The crate weighs 12 kg"
    sources = review_sources("", {"content": rule})
    row = {
        "source": "request", "requirement": rule, "kind": "value",
        "expected": "12", "observed": "14", "unit": "kg", "evidence": passage,
    }
    [finding] = verify_review(report(row), sources, passage)
    assert (finding.expected, finding.observed, finding.line, finding.verdict) == ("12", None, 1, "pending")
    assert not covers_conflict(finding, passage, passage)


def test_quantity_with_one_shared_identifier_rejects_ambiguous_subjects():
    rule = "Crate C-31 gross weight: 12 kg"
    sources = review_sources("", {"content": rule})
    passage = "Crate C-31 gross weight: 14 kg"
    row = {
        "source": "request", "requirement": rule, "kind": "value",
        "expected": "12", "observed": "14", "unit": "kg", "evidence": passage,
    }
    [same] = verify_review(report(row), sources, passage)
    assert (same.observed, same.evidence_anchor, same.verdict) == ("14", "identifier:c-31", "conflict")
    ambiguous = "Crate C-31 / C-32 gross weight: 14 kg"
    [multiple_ids] = verify_review(report({**row, "evidence": ambiguous}), sources, ambiguous)
    [repeated_id] = verify_review(report(row), sources, passage + "\nC-31: 13 kg")
    other_measure = "Crate C-31 net weight: 14 kg"
    [other] = verify_review(report({**row, "evidence": other_measure}), sources, other_measure)
    assert multiple_ids.verdict == repeated_id.verdict == other.verdict == "pending"
    assert not covers_conflict(other, other_measure, other_measure)


def test_missing_or_ambiguous_evidence_cannot_erase_a_previously_bound_constraint():
    rule = "Keep the rating on the fourth line"
    sources = review_sources("", {"content": f"Draft the record. {rule}."})
    row = {"source": "request", "requirement": rule, "kind": "line", "evidence": "Rating C"}
    [known] = verify_review(report(row), sources, "# Record\nRating C\nAppendix")
    [ambiguous] = verify_review(report(row), sources, "# Record\nRating C\nAppendix\nRating C")
    assert ambiguous.expected == 4 and ambiguous.observed is None and ambiguous.verdict == "pending"
    [not_rechecked] = verify_review("The file matches all requirements.", sources, "# Record\nAppendix", previous=(known,))
    assert not_rechecked.criterion == known.criterion and not_rechecked.verdict == "pending"


@pytest.mark.parametrize("rule", [
    "Never put the explanation on line 4",
    "Put the explanation after the fourth line",
    "说明应出现在第四行之后",
])
def test_negation_and_relative_references_do_not_become_exact_positions(rule):
    sources = review_sources("", {"content": f"Draft a brief. {rule}."})
    [finding] = verify_review(
        report({"source": "request", "requirement": rule, "kind": "line", "evidence": "Explanation"}),
        sources, "# Brief\nSummary\nContext\nExplanation",
    )
    assert finding.verdict == "pending" and finding.expected is None

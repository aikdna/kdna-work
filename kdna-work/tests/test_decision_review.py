"""Regressions for checking consequential claims in the reply and saved work."""

import json

import pytest

from coworker.decision_review import ReviewDraft, handoff, revised_surface, surface_from_text, verify_review
from coworker.web.decision_sources import SourceRead


def test_branch_and_date_corrections_reach_the_schedule_budget_and_checklist():
    reply = surface_from_text("建议 3月12日参观桂桥博物馆东馆。", prefix="reply-")
    itinerary = surface_from_text(
        "<html><body><h1>桂桥博物馆参观安排</h1>"
        '<p class="route"><strong>3月12日</strong>参观桂桥博物馆东馆。</p>'
        "<table><tr><td>费用</td><td>桂桥博物馆西馆特展免费入场。</td></tr></table>"
        "<ul><li>3月12日预订桂桥博物馆东馆门票。</li></ul></body></html>",
        prefix="file-",
        path="itinerary.html",
    )
    east = SourceRead(
        "S1",
        "https://museum.example/visit?branch=east",
        "3月12日桂桥博物馆东馆闭馆。\n桂桥博物馆东馆在3月13日恢复开放。",
    )
    west = SourceRead(
        "S2",
        "https://museum.example/visit?branch=west",
        "3月12日桂桥博物馆西馆开放，当日特展门票为60元。",
    )
    draft = ReviewDraft(
        "安排3月12日的参观并列出门票费用。",
        (reply, itinerary),
        {east.id: east, west.id: west},
    )
    blocks = [block for surface in draft.surfaces for block in surface.blocks if block.requires_check]
    assert len(blocks) == 4
    checks = []
    for block in blocks:
        if "西馆" in block.text:
            quote = west.text
            checks.append({"id": block.id, "status": "verified", "source_id": west.id, "quote": quote,
                           "replacement": quote})
        else:
            quote = east.text.splitlines()[0]
            checks.append({"id": block.id, "status": "verified", "source_id": east.id, "quote": quote,
                           "replacement": quote})

    review = verify_review(json.dumps({"checks": checks}), draft)

    assert review.complete
    assert (review.verified, review.pending) == (4, 0)
    assert set(review.cited_sources) == {east, west}
    changed = revised_surface(itinerary, review)
    plan, marker, sources = changed.partition('<section aria-label="本轮核对依据">')
    assert marker
    assert '<p class="route">' in changed
    assert "<table><tr><td>费用</td><td>" in changed
    assert "<ul><li>" in changed
    assert plan.count("3月12日桂桥博物馆东馆闭馆。") == 2
    assert west.text in plan
    assert f'{east.text.splitlines()[0]} · <a href="{east.url}"' in sources
    assert f'{west.text} · <a href="{west.url}"' in sources
    assert sources.endswith("</body></html>")
    assert "桂桥博物馆西馆特展免费入场" not in changed
    assert "预订桂桥博物馆东馆门票" not in changed
    notice = handoff(draft, review, applied=True)
    assert "3月12日桂桥博物馆东馆闭馆。" in notice
    assert "建议 3月12日参观桂桥博物馆东馆。" not in notice
    assert "打开成品" in notice


@pytest.mark.parametrize(
    ("source_id", "quote"),
    [
        ("S1", "3月12日桂桥博物馆西馆开放，当日特展门票为60元。"),
        ("S2", "3月12日桂桥博物馆西馆开放，当日特展免费入场。"),
        ("S3", "3月12日桂桥博物馆西馆开放，当日特展门票为60元。"),
        ("S2", "开放"),
    ],
    ids=["wrong-branch", "invented-quote", "unknown-source", "context-free-quote"],
)
def test_verification_requires_a_reviewable_quote_from_the_cited_read(source_id, quote):
    reply = surface_from_text("3月12日桂桥博物馆西馆开放，当日特展免费入场。", prefix="reply-")
    east = SourceRead(
        "S1", "https://museum.example/visit?branch=east",
        "3月13日桂桥博物馆东馆开放，基本陈列可免费入场。",
    )
    west = SourceRead(
        "S2", "https://museum.example/visit?branch=west",
        "3月12日桂桥博物馆西馆开放，当日特展门票为60元。",
    )
    draft = ReviewDraft("核实3月12日西馆门票。", (reply,), {east.id: east, west.id: west})
    result = {"checks": [{"id": reply.blocks[0].id, "status": "verified", "source_id": source_id, "quote": quote}]}

    review = verify_review(json.dumps(result), draft)

    assert not review.complete
    assert review.verified == 0
    assert review.cited_sources == ()
    notice = handoff(draft, review, applied=False)
    assert "待核" in notice
    assert "特展免费入场" not in notice


def test_refund_check_preserves_confirmed_store_policy_and_gives_a_seller_alternative():
    store_claim = "Pine Store purchases qualify for a refund within 10 days."
    seller_claim = "The outside retailer's activation code qualifies for a refund."
    reply = surface_from_text(f"{store_claim}\n{seller_claim}", prefix="reply-")
    checklist = surface_from_text(
        f"# Order checklist\n- {store_claim}\n- {seller_claim}\n",
        prefix="file-",
        path="refund checklist.md",
    )
    source = SourceRead(
        "S1", "https://store.example/refunds",
        "Pine Store purchases qualify for a refund within 10 days. "
        "Products bought elsewhere are handled by the original seller.",
    )
    draft = ReviewDraft("Which orders should I request a refund for?", (reply, checklist), {source.id: source})
    checks = []
    for surface in draft.surfaces:
        for block in surface.blocks:
            if block.text == store_claim:
                checks.append({"id": block.id, "status": "verified", "source_id": source.id, "quote": store_claim})
            elif block.text == seller_claim:
                checks.append({
                    "id": block.id,
                    "status": "pending",
                    "subject": "the outside retailer's eligibility rules",
                    "fallback": "contact the seller with the receipt before counting on a refund",
                })

    review = verify_review(json.dumps({"checks": checks}), draft)

    assert review.complete
    assert (review.verified, review.pending) == (2, 2)
    changed = revised_surface(checklist, review)
    assert f"- {store_claim}" in changed
    assert "- Needs confirmation: the outside retailer's eligibility rules." in changed
    assert "contact the seller with the receipt" in changed
    assert seller_claim not in changed
    assert f"{store_claim} · [S1]({source.url})" in changed
    notice = handoff(draft, review, applied=True)
    assert "https://store.example/refunds" in notice
    assert "artifact:refund%20checklist.md" in notice
    assert seller_claim not in notice


def test_invalid_citation_leaves_the_other_checked_decision_usable():
    confirmed = "The ferry operator offers a refund within 14 days."
    unproven = "The outside ticket seller offers free cancellations."
    artifact = surface_from_text(f"{confirmed}\n{unproven}", prefix="file-", path="bookings.md")
    reply = surface_from_text("Open the checklist for both bookings.", prefix="reply-")
    source = SourceRead("S1", "https://ferry.example/refunds", confirmed)
    draft = ReviewDraft("Can I get a refund?", (reply, artifact), {source.id: source})
    report = {"checks": [
        {"id": artifact.blocks[0].id, "status": "verified", "source_id": "S1", "quote": confirmed},
        {"id": artifact.blocks[1].id, "status": "verified", "source_id": "S1", "quote": unproven},
    ]}
    checked = verify_review(json.dumps(report), draft)
    assert checked.complete and (checked.verified, checked.pending) == (1, 1)
    saved = revised_surface(artifact, checked)
    assert confirmed in saved and unproven not in saved
    assert "Needs confirmation: cancellation terms." in saved
    assert "start with the options that have a checked source" in saved


def test_one_sellers_policy_does_not_verify_an_aside_about_other_sellers():
    official = "原商店无法为外部购买的序列号退款。"
    next_step = "如需售后，请联系原销售商确认其售后政策"
    aside = "通常已兑换的商品极难退款"
    reply = surface_from_text(f"{official}{next_step}（{aside}）。", prefix="reply-")
    source = SourceRead("S1", "https://store.example/refunds", official)
    draft = ReviewDraft("激活码能退款吗？", (reply,), {source.id: source})
    row = {"id": reply.blocks[0].id, "status": "verified", "source_id": "S1", "quote": official}
    checked = verify_review(json.dumps({"checks": [row]}), draft)
    assert checked.complete and checked.pending == 1
    result = handoff(draft, checked, applied=True)
    assert official in result and next_step in result
    assert "待向负责机构确认" in result and aside not in result


def test_numbered_alternatives_and_extra_admission_need_their_own_evidence():
    east = SourceRead("S1", "https://museum.example/east", "海堤馆周二正常开放，购票参观潮汐特展。")
    west = SourceRead("S2", "https://museum.example/west", "河湾馆周二开放，17:00停止入场。")
    sources = {source.id: source for source in (east, west)}
    supported = "① 海堤馆周二可购票参观潮汐特展；② 河湾馆周二开放，17:00停止入场。"
    for text, refs, expected in (
        (supported, [], False),
        (supported.replace("潮汐特展", "潮汐特展及望海展厅"), [{"source_id": "S2", "quote": west.text}], False),
        (supported, [{"source_id": "S2", "quote": west.text}], True),
    ):
        reply = surface_from_text(text, prefix="reply-")
        draft = ReviewDraft("给我周二的参观备选。", (reply,), sources)
        row = {"id": reply.blocks[0].id, "status": "verified", "source_id": "S1",
               "quote": east.text, "references": refs}
        checked = verify_review(json.dumps({"checks": [row]}), draft)
        assert checked.complete is expected
        if expected:
            assert checked.cited_sources == (east, west)


@pytest.mark.parametrize(
    "result_type",
    ["malformed", "omitted", "false-context", "false-context-with-reference", "no-alternative"],
)
def test_incomplete_review_exposes_a_draft_without_repeating_unchecked_advice(result_type):
    recommendation = (
        "周二去桂桥博物馆东馆，仅供参考。"
        if result_type == "false-context-with-reference"
        else "周二去桂桥博物馆东馆。"
    )
    reply = surface_from_text(recommendation, prefix="reply-")
    itinerary = surface_from_text(f"<p>{recommendation}</p>", prefix="file-", path="itinerary.html")
    draft = ReviewDraft("帮我安排周二去哪里。", (reply, itinerary), {})
    assert reply.blocks[0].requires_check and itinerary.blocks[0].requires_check
    if result_type == "malformed":
        raw = "I reviewed it but did not return a report."
    else:
        checks = []
        if result_type == "omitted":
            checks = [{
                "id": reply.blocks[0].id,
                "status": "pending",
                "subject": "东馆开放时间",
                "fallback": "先在河边公园散步",
            }]
        elif result_type.startswith("false-context"):
            checks = [{"id": block.id, "status": "context"} for surface in draft.surfaces for block in surface.blocks]
        elif result_type == "no-alternative":
            checks = [{"id": block.id, "status": "pending", "subject": "东馆开放时间"}
                      for surface in draft.surfaces for block in surface.blocks]
        raw = json.dumps({"checks": checks})

    review = verify_review(raw, draft)

    assert not review.complete
    assert review.verified == 0
    assert review.cited_sources == ()
    notice = handoff(draft, review, applied=False)
    assert "打开待核草稿" in notice
    assert "artifact:itinerary.html" in notice
    assert recommendation not in notice

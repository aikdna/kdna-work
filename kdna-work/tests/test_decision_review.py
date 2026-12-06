"""Regressions for checking consequential claims in the reply and saved work."""

import json

import pytest

from coworker.decision_review import CheckedDraft, ReviewDraft, handoff, revised_surface, surface_from_text, verify_review
from coworker.web.decision_sources import SourceRead


def test_saved_table_shares_repeated_context_without_dropping_visible_blocks():
    label = "The verified dates and published eligibility rules for each of the available courses"
    rows = "".join(f"<tr><td>Course {index}</td><td>USD 25</td><td>Book online before Friday</td>"
                   "<td>The designated course location is shown in the operator's enrollment form.</td></tr>"
                   for index in range(40))
    page = surface_from_text(f"<h1>{label}</h1><table>{rows}</table>", prefix="F-", path="courses.html")
    draft = ReviewDraft("Compare current course fees", (page,), {})

    packet = json.loads(draft.evidence_packet())

    assert len(packet["draft"]) == len(page.blocks)
    assert sum(len(block.context) for block in page.blocks) > 18_000
    fee = next(row for row in packet["draft"] if row["text"] == "USD 25")
    assert "Course 0" in packet["contexts"][fee["context"]]


def test_course_budget_keeps_estimates_when_published_fee_needs_correction():
    reply = surface_from_text("The application fee is $20.", prefix="R")
    page = surface_from_text(
        "<h2>Course costs</h2><table><thead><tr><th>Expense</th><th>Estimated amount</th></tr></thead>"
        "<tr><td>Supplies</td><td>$35–$60<br>Check the current quote before purchasing.</td></tr>"
        "<tr><td>Shared transport</td><td>$10–$25</td></tr></table>", prefix="F-", path="budget.html",
    )
    rule = "The application fee is $25."
    source = SourceRead("S1", "https://classes.example/enrollment", rule)
    draft = ReviewDraft("Check the application fee. Show my estimated budget separately.", (reply, page), {source.id: source})
    checks = [{"id": reply.blocks[0].id, "status": "verified", "source_id": source.id,
               "quote": rule, "replacement": rule}]
    checks.extend({"id": block.id, "status": "omit"} for block in page.blocks if "$" in block.text)

    review = verify_review(json.dumps({"checks": checks}), draft)
    assert review.complete and not review.unchecked
    assert handoff(draft, review, applied=True).startswith(rule)
    assert revised_surface(page, review) == page.text


def test_unchecked_discount_can_leave_a_plain_section_title():
    reply = surface_from_text("河湾剧场周二正常开放。", prefix="R")
    page = surface_from_text("<div class='slot'>河湾剧场（夜场八折）</div>", prefix="F-", path="shows.html")
    source = SourceRead("S1", "https://theater.example/hours", reply.text)
    draft = ReviewDraft("周二能去看剧吗？", (reply, page), {source.id: source})
    row = {"id": reply.blocks[0].id, "status": "verified", "source_id": source.id, "quote": source.text}

    checked = verify_review(json.dumps({"checks": [row]}), draft)
    assert checked.complete and page.blocks[0].id in checked.unchecked
    assert "<div class='slot'>河湾剧场</div>" in revised_surface(page, checked)
    assert "八折" not in revised_surface(page, checked)


def test_return_preparation_separates_merchant_fees_from_estimated_expenses():
    page = surface_from_text(
        "<h2>配件退货准备</h2><table><tr><th>项目</th><th>估算金额</th><th>商家实际收费</th></tr>"
        "<tr><td>包装</td><td>预算 ¥12–30。<br>退货运费收取 ¥50。</td><td>65</td></tr></table>",
        prefix="F-", path="returns.html",
    )
    reply = surface_from_text("自收到订单之日起 14 天内可申请退款。", prefix="R")
    source = SourceRead("S1", "https://store.example/returns", reply.text)
    draft = ReviewDraft("核对商家退货规则。保留自己的包装预算。", (reply, page), {source.id: source})
    required = [row["text"] for row in json.loads(draft.evidence_packet())["draft"] if row["required"]]
    assert "预算 ¥12–30。" not in required
    assert {"退货运费收取 ¥50。", "65"} <= set(required)
    checks = [{"id": reply.blocks[0].id, "status": "verified", "source_id": source.id, "quote": source.text}]
    checks.extend({"id": b.id, "status": "pending", "replacement": "在订单页查看"}
                  for b in page.blocks if b.text in {"预算 ¥12–30。", "退货运费收取 ¥50。", "65"})

    checked = verify_review(json.dumps({"checks": checks}), draft)
    revised = revised_surface(page, checked)
    assert checked.complete
    assert "<td>预算 ¥12–30。<br>在订单页查看。</td><td>在订单页查看</td>" in revised


def test_plain_amount_column_in_an_estimate_section_retains_items_and_subtotal():
    page = surface_from_text(
        "<h3>个人参考估算（未实际发生）</h3><table>"
        "<tr><th>项目</th><th>金额</th><th>性质</th></tr>"
        "<tr><td>包材</td><td>5–10 元</td><td>个人估算</td></tr>"
        "<tr><td>整理资料</td><td>10–20 元</td><td>个人估算</td></tr>"
        "<tr><td>两项小计</td><td>15–30 元</td><td>个人估算</td></tr></table>"
        "<h3>商家费用</h3><table><tr><th>项目</th><th>实际收费</th></tr>"
        "<tr><td>退回运费</td><td>15 元</td></tr></table>", prefix="F-", path="checklist.html",
    )
    draft = ReviewDraft("保留两项估算，核实实际收费。", (page,), {})
    packet = json.loads(draft.evidence_packet())
    amounts = {item["text"]: item["required"] for item in packet["draft"] if item["text"].endswith("元")}
    assert amounts == {"5–10 元": False, "10–20 元": False, "15–30 元": False, "15 元": True}


def test_pending_discount_cannot_retell_an_unconfirmed_promotion():
    reply = surface_from_text("河湾剧场周二正常开放。", prefix="R")
    page = surface_from_text("<h2>河湾剧场（夜场八折）</h2>", prefix="F-", path="shows.html")
    source = SourceRead("S1", "https://theater.example/hours", reply.text)
    draft = ReviewDraft("周二能去看剧吗？", (reply, page), {source.id: source})
    checks = [{"id": reply.blocks[0].id, "status": "verified", "source_id": source.id, "quote": source.text},
              {"id": page.blocks[0].id, "status": "pending", "replacement": "河湾剧场（17:00 后八折）"}]

    checked = verify_review(json.dumps({"checks": checks}), draft)
    assert checked.complete and page.blocks[0].id in checked.unchecked
    assert revised_surface(page, checked) == "<h2>河湾剧场</h2>"


def test_checking_admission_cannot_remove_the_row_identity():
    page = surface_from_text(
        "<table><tr><th>场地</th><th>周二票价</th></tr>"
        "<tr><td><strong>河湾剧场</strong><br>湖滨东路</td><td>60 元</td></tr></table>",
        prefix="F-", path="shows.html",
    )
    source = SourceRead("S1", "https://theater.example/fees", "周二普通票统一为 90 元。")
    draft = ReviewDraft("确认剧场周二票价。", (page,), {source.id: source})
    amount = next(block for block in page.blocks if block.text == "60 元")
    venue = next(block for block in page.blocks if "河湾剧场" in block.text)
    rows = [{"id": venue.id, "status": "omit"}, {"id": amount.id, "status": "verified",
             "source_id": source.id, "quote": source.text, "replacement": "90 元"}]

    checked = verify_review(json.dumps({"checks": rows}), draft)
    assert checked.complete and not checked.unchecked
    assert "<td><strong>河湾剧场</strong><br>湖滨东路</td><td>90 元</td>" in revised_surface(page, checked)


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
    plan, marker, sources = changed.partition('<details><summary>参考来源</summary>')
    assert marker
    assert '<p class="route">' in changed
    assert "<table><tr><td>费用</td><td>" in changed
    assert "<ul><li>" in changed
    assert plan.count("3月12日桂桥博物馆东馆闭馆。") == 2
    assert west.text in plan
    assert f'<a href="{east.url}"' in sources
    assert f'<a href="{west.url}"' in sources
    assert "3月12日桂桥博物馆东馆闭馆。" not in sources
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
    assert "还不能给你一个可靠的建议" in notice
    assert "特展免费入场" not in notice


def test_refund_check_preserves_confirmed_store_policy_and_gives_a_seller_alternative():
    store_claim = "Pine Store purchases qualify for a refund within 10 days."
    seller_claim = "The outside retailer's activation code qualifies for a refund."
    opening = "Start with the order you placed directly with Pine Store."
    fallback = "For the activation code, ask the seller with your receipt before counting on a refund."
    reply = surface_from_text(f"{opening}\n\n{store_claim}\n{seller_claim}", prefix="reply-")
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
                    "replacement": fallback,
                })

    review = verify_review(json.dumps({"checks": checks}), draft)

    assert review.complete
    assert (review.verified, review.pending) == (2, 2)
    changed = revised_surface(checklist, review)
    assert f"- {store_claim}" in changed
    assert f"- {fallback}" in changed
    assert seller_claim not in changed
    assert f"[store.example]({source.url})" in changed
    notice = handoff(draft, review, applied=True)
    assert "https://store.example/refunds" in notice
    assert "artifact:refund%20checklist.md" in notice
    assert seller_claim not in notice
    assert notice.startswith(opening)
    assert "Needs confirmation" not in notice


def test_invalid_citation_leaves_the_other_checked_decision_usable():
    confirmed = "The ferry operator offers a refund within 14 days."
    unproven = "The outside ticket seller offers free cancellations."
    artifact = surface_from_text(f"# Your bookings\n\n- {confirmed}\n- {unproven}\n", prefix="file-", path="bookings.md")
    reply = surface_from_text("Open the checklist for both bookings.", prefix="reply-")
    source = SourceRead("S1", "https://ferry.example/refunds", confirmed)
    draft = ReviewDraft("Can I get a refund?", (reply, artifact), {source.id: source})
    report = {"checks": [
        {"id": artifact.blocks[1].id, "status": "verified", "source_id": "S1", "quote": confirmed},
        {"id": artifact.blocks[2].id, "status": "verified", "source_id": "S1", "quote": unproven},
    ]}
    checked = verify_review(json.dumps(report), draft)
    assert checked.complete and (checked.verified, checked.pending) == (1, 1)
    saved = revised_surface(artifact, checked)
    assert confirmed in saved and unproven not in saved
    assert saved.startswith(f"# Your bookings\n\n- {confirmed}\n\nSources\n")


def test_one_sellers_policy_does_not_verify_an_aside_about_other_sellers():
    official = "原商店无法为外部购买的序列号退款。"
    next_step = "如需售后，请联系原销售商确认其售后政策"
    aside = "通常已兑换的商品极难退款"
    reply = surface_from_text(f"{official}{next_step}（{aside}）。", prefix="reply-")
    source = SourceRead("S1", "https://store.example/refunds", official)
    draft = ReviewDraft("激活码能退款吗？", (reply,), {source.id: source})
    rows = [{"id": block.id, "status": "verified", "source_id": "S1", "quote": official} for block in reply.blocks]
    checked = verify_review(json.dumps({"checks": rows}), draft)
    assert checked.complete and checked.pending == 1
    result = handoff(draft, checked, applied=True)
    assert official in result and next_step in result
    assert "待向负责机构确认" not in result and aside not in result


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


def test_single_current_offer_does_not_cover_earlier_items_in_a_list():
    rule = "河湾馆周二购票可参观码头故事。展期内不开放其他展厅。"
    claim = "周二参观常设的船模馆、木作展厅，以及购票参观《码头故事》。"
    reply = surface_from_text(claim, prefix="reply-")
    source = SourceRead("S1", "https://museum.example/current", rule)
    draft = ReviewDraft("周二可以买票去看哪些展览？", (reply,), {source.id: source})
    row = {"id": reply.blocks[0].id, "status": "verified", "source_id": source.id, "quote": rule}

    assert not verify_review(json.dumps({"checks": [row]}), draft).complete
    row["replacement"] = "周二可以买票去河湾馆看《码头故事》。这段时间其他展厅不开放。"
    checked = verify_review(json.dumps({"checks": [row]}), draft)
    assert checked.complete
    assert handoff(draft, checked, applied=True).startswith("周二可以买票去河湾馆看《码头故事》。")


def test_recommending_a_discount_preserves_its_availability_condition():
    rule = "周四的入场券享八折优惠。每场限量，售完即止。"
    reply = surface_from_text("周四直接到场买八折票。", prefix="reply-")
    source = SourceRead("S1", "https://theater.example/booking", rule)
    draft = ReviewDraft("周四的票多少钱？", (reply,), {source.id: source})
    row = {"id": reply.blocks[0].id, "status": "verified", "source_id": source.id, "quote": rule}
    assert not verify_review(json.dumps({"checks": [row]}), draft).complete

    row["replacement"] = "周四的票有八折优惠，数量有限，出门前先查余票。"
    checked = verify_review(json.dumps({"checks": [row]}), draft)
    assert checked.complete
    assert handoff(draft, checked, applied=True).startswith(row["replacement"])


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
                "replacement": "东馆的周二开放时间还没查到。想现在定行程，可以先安排河边散步。",
            }]
        elif result_type.startswith("false-context"):
            checks = [{"id": block.id, "status": "context"} for surface in draft.surfaces for block in surface.blocks]
        elif result_type == "no-alternative":
            checks = [{"id": block.id, "status": "pending"}
                      for surface in draft.surfaces for block in surface.blocks]
        raw = json.dumps({"checks": checks})

    review = verify_review(raw, draft)

    assert not review.complete
    assert review.verified == 0
    assert review.cited_sources == ()
    notice = handoff(draft, review, applied=False)
    assert "查看草稿" in notice
    assert "artifact:itinerary.html" in notice
    assert recommendation not in notice


def test_secondary_reference_and_operating_hours_conflict_cannot_verify_venue_hours():
    page = surface_from_text(
        "<table><tr><th>场馆名称</th><th>开放时间与闭馆日</th></tr>"
        "<tr><td>滨河美术馆</td><td>周二至周日 10:00–17:00</td></tr></table>"
        "<p>16:00–17:30 参观海堤博物馆。</p>",
        prefix="F-", path="plan.html",
    )
    wiki = SourceRead("S1", "https://zh.wikipedia.org/wiki/Harbor_Gallery", "开放时间：周二至周日 10:00–17:00")
    operator = SourceRead(
        "S2", "https://harborgallery.example/visit",
        "开放时间 周二至周日 11:00-18:00（周一闭馆），最晚入场时间 17:00。",
    )
    museum = SourceRead(
        "S3", "https://seawallmuseum.example/visit",
        "周二至周日 9:00-17:00（15:00停止入场）。",
    )
    draft = ReviewDraft("帮我核实周二参观时间。", (page,), {"S1": wiki, "S2": operator, "S3": museum})
    hours_block = next(block for block in page.blocks if block.text == "周二至周日 10:00–17:00")
    visit_block = next(block for block in page.blocks if block.text == "16:00–17:30 参观海堤博物馆。")

    # Encyclopedia source is rejected even with verbatim text.
    bad_wiki = verify_review(json.dumps({"checks": [
        {"id": hours_block.id, "status": "verified", "source_id": "S1", "quote": wiki.text},
        {"id": visit_block.id, "status": "verified", "source_id": "S3", "quote": museum.text},
    ]}), draft)
    assert not bad_wiki.complete

    # Operator quote with conflicting hours or past-cutoff slot is rejected; corrected replacement passes.
    conflicting = verify_review(json.dumps({"checks": [
        {"id": hours_block.id, "status": "verified", "source_id": "S2", "quote": operator.text},
        {"id": visit_block.id, "status": "verified", "source_id": "S3", "quote": museum.text},
    ]}), draft)
    assert not conflicting.complete

    fixed = verify_review(json.dumps({"checks": [
        {"id": hours_block.id, "status": "verified", "source_id": "S2", "quote": operator.text,
         "replacement": "周二至周日 11:00–18:00（17:00停入）"},
        {"id": visit_block.id, "status": "verified", "source_id": "S3", "quote": museum.text,
         "replacement": "13:30–15:00 参观海堤博物馆（15:00停止入场）。"},
    ]}), draft)
    assert fixed.complete and not fixed.unchecked
    revised = revised_surface(page, fixed)
    assert "<th>开放时间与闭馆日</th>" in revised
    assert "周二至周日 11:00–18:00（17:00停入）" in revised
    assert "10:00–17:00" not in revised


def test_published_fare_in_budget_table_requires_matching_direction_and_eligibility():
    page = surface_from_text(
        "<h2>费用拆分参考（2人同行）</h2><table>"
        "<tr><th>项目</th><th>性质</th><th>参考金额（2人合计）</th><th>说明</th></tr>"
        "<tr><td>舒适型酒店（2晚）</td><td>预估花费</td><td>1,200 – 2,000 元</td><td>按每晚预算估算。</td></tr>"
        "<tr><td>机场快线（可选）</td><td>公开票价</td><td>80 元（单程2人）</td><td>可选交通。</td></tr></table>",
        prefix="F-", path="budget.html",
    )
    operator = SourceRead(
        "S1", "https://airport.example/express",
        "普通票：单程50元，往返80元；凭当日机票或交通卡单程享8折（40元）。",
    )
    draft = ReviewDraft("核实机场快线票价并保留酒店估算。", (page,), {"S1": operator})
    packet = json.loads(draft.evidence_packet())
    req_by_text = {item["text"]: item["required"] for item in packet["draft"]}
    assert req_by_text["1,200 – 2,000 元"] is False
    assert req_by_text["80 元（单程2人）"] is True
    fare_block = next(block for block in page.blocks if block.text == "80 元（单程2人）")

    # 80 元（单程2人） omits the boarding-pass/transit-card eligibility for the 40-yuan discount.
    unqualified = verify_review(json.dumps({"checks": [
        {"id": fare_block.id, "status": "verified", "source_id": "S1", "quote": operator.text},
    ]}), draft)
    assert not unqualified.complete

    # Against a regular-only quote (单程50元，往返80元), 80 元（单程2人） fails one-way amount check too.
    regular_only = SourceRead("S2", "https://airport.example/express", "普通票：单程50元，往返80元。")
    draft_regular = ReviewDraft("核实机场快线票价。", (page,), {"S2": regular_only})
    wrong_direction = verify_review(json.dumps({"checks": [
        {"id": fare_block.id, "status": "verified", "source_id": "S2", "quote": regular_only.text},
    ]}), draft_regular)
    assert not wrong_direction.complete

    # Explicitly stating the regular fare or the discount eligibility passes.
    qualified = verify_review(json.dumps({"checks": [
        {"id": fare_block.id, "status": "verified", "source_id": "S1", "quote": operator.text,
         "replacement": "普通单程 100 元（50元/人）；凭当日机票或交通卡享8折为 80 元（40元/人），不计入地面小计"},
    ]}), draft)
    assert qualified.complete and not qualified.unchecked
    assert "1,200 – 2,000 元" in revised_surface(page, qualified)


def test_limited_stock_evening_session_requires_availability_check_and_surfaces_repair_issue():
    reply = surface_from_text("海湾美术馆每日 10:00–21:00 开放。", prefix="R")
    page = surface_from_text(
        "<p><span>17:00 – 19:30</span><strong>海湾美术馆夜场看展</strong></p>",
        prefix="F-", path="plan.html",
    )
    hours = SourceRead("S1", "https://baymuseum.example/visit", "开放时间：每日 10:00-21:00（20:00停止入场）。")
    tickets = SourceRead(
        "S2", "https://baymuseum.example/ticketing",
        "指定日期门票限量发售，现场备有少量余票，售完即止。夜场票17:00后入馆。",
    )
    draft = ReviewDraft("安排海湾美术馆夜场参观。", (reply, page), {"S1": hours, "S2": tickets})
    slot = next(block for block in page.blocks if "夜场看展" in block.text)
    first_pass = verify_review(json.dumps({"checks": [
        {"id": reply.blocks[0].id, "status": "verified", "source_id": "S1", "quote": hours.text},
        {"id": slot.id, "status": "verified", "source_id": "S2", "quote": tickets.text},
    ]}), draft)
    assert first_pass.complete and slot.id in first_pass.unchecked
    assert first_pass.unchecked_reasons[slot.id] == "limited_inventory_requires_check_and_fallback"

    repair = draft.repair_draft(first_pass)
    assert repair is not None
    repair_packet = json.loads(repair.evidence_packet())
    assert repair_packet["draft"][0]["issue"] == "limited_inventory_requires_check_and_fallback"

    repaired = verify_review(json.dumps({"checks": [{
        "id": slot.id, "status": "verified", "source_id": "S2", "quote": tickets.text,
        "replacement": "17:00–19:30 海湾美术馆夜场看展（指定日票限量发售、售完即止，出发前先查余票；售罄则改去滨江步道散步）",
    }]}), repair)
    assert repaired.complete and not repaired.unchecked
    assert "售完即止" in revised_surface(page, repaired)


def test_zero_yuan_fee_cell_verifies_against_a_free_policy_quote():
    page = surface_from_text(
        "<table><tr><th>官方费用项</th><th>收费标准</th></tr>"
        "<tr><td>邮寄退货手续费</td><td>0 元（免费）</td></tr>"
        "<tr><td>基本陈列门票</td><td>0 元</td></tr></table>",
        prefix="F-", path="fees.html",
    )
    store = SourceRead("S1", "https://store.example/returns", "官方提供免费邮寄退货或到店退货服务。")
    museum = SourceRead("S2", "https://museum.example/visit", "基本陈列向公众免费开放，免预约刷证入馆。")
    draft = ReviewDraft("核实官方费用与门票。", (page,), {"S1": store, "S2": museum})
    checks = []
    for block in page.blocks:
        if block.text == "0 元（免费）":
            checks.append({"id": block.id, "status": "verified", "source_id": "S1", "quote": store.text})
        elif block.text == "0 元":
            checks.append({"id": block.id, "status": "verified", "source_id": "S2", "quote": museum.text})
    checked = verify_review(json.dumps({"checks": checks}), draft)
    assert checked.complete and not checked.unchecked
    revised = revised_surface(page, checked)
    assert "<td>0 元（免费）</td>" in revised
    assert "<td>0 元</td>" in revised


def test_plain_comparisons_like_wind_force_survive_review_while_html_tags_stay_rejected():
    page = surface_from_text(
        "<div class='box'>12月8日（周二）小雨 11℃/9℃，风力 &lt;3级，安排室内看展。</div>",
        prefix="F-", path="weather.html",
    )
    weather = SourceRead("S1", "https://weather.example/city", "8日 小雨 11/9℃ <3级")
    draft = ReviewDraft("查周二天气并安排室内看展。", (page,), {"S1": weather})
    block = page.blocks[0]
    safe = verify_review(json.dumps({"checks": [{
        "id": block.id, "status": "verified", "source_id": "S1", "quote": weather.text,
        "replacement": "12月8日（周二）小雨 11℃/9℃，风力 <3级，建议室内活动。",
    }]}), draft)
    assert safe.complete and not safe.unchecked
    assert "风力 &lt;3级，建议室内活动。" in revised_surface(page, safe)

    html_injection = verify_review(json.dumps({"checks": [{
        "id": block.id, "status": "verified", "source_id": "S1", "quote": weather.text,
        "replacement": "12月8日 <script>alert(1)</script> 小雨",
    }]}), draft)
    assert not html_injection.complete

    status_keyword = verify_review(json.dumps({"checks": [{
        "id": block.id, "status": "pending", "replacement": "omit",
    }]}), draft)
    assert not status_keyword.complete


def test_revised_surface_strips_secondary_reference_links_and_keeps_primary_links():
    page = surface_from_text(
        "<ul>"
        "<li>来源：<a href='https://official.example/visit'>官网指南</a>、"
        "<a href='https://zh.wikipedia.org/wiki/Harbor_Gallery'>维基百科</a></li>"
        "<li><a href='https://en.wikipedia.org/wiki/Harbor_Gallery'>Wikipedia</a></li>"
        "</ul>",
        prefix="S-", path="plan.html",
    )
    checked = CheckedDraft({}, (), 0, 0, True)
    revised = revised_surface(page, checked)
    assert "official.example/visit" in revised
    assert "wikipedia.org" not in revised
    assert "<li></li>" not in revised


def test_chinese_and_arabic_discount_numerals_match_and_unchecked_table_cells_do_not_blank():
    page = surface_from_text(
        "<table><thead><tr><th>场馆</th><th>票务说明</th></tr></thead><tbody>"
        "<tr><td>浦东美术馆</td><td>17:00 后入场享夜场票 8 折优惠（限量发售，出发前先查余票，售罄改逛外滩）。</td></tr>"
        "<tr><td>当代馆</td><td>5楼《未知特展》免费</td></tr>"
        "<tr><td>往返机票</td><td>临近明天出发波动大，请以购票平台实时出票价为准</td></tr>"
        "</tbody></table>",
        prefix="T-", path="table.html",
    )
    map_src = SourceRead("S1", "https://museum.example/ticketing",
                         "17:00后夜场票已享八折优惠；指定日票限量发售，售完即止。")
    draft = ReviewDraft("核实上海行程与票务。", (page,), {"S1": map_src})
    map_block = next(b for b in page.blocks if "8 折优惠" in b.text)
    checked = verify_review(json.dumps({"checks": [{
        "id": map_block.id, "status": "verified", "source_id": "S1", "quote": map_src.text,
    }]}), draft)
    assert checked.complete
    revised = revised_surface(page, checked)
    assert "8 折优惠" in revised
    assert "<td></td>" not in revised
    assert "以官方当日公示为准" in revised
    assert "临近明天出发波动大" in revised


def test_non_required_timeline_slot_headers_and_actual_ticket_disclaimers_survive_review():
    page = surface_from_text(
        "<div class='w-date'>12月7日（周一）· 深圳出发</div>"
        "<div class='slot-head'><span class='slot-time'>上午 · 09:30–12:30</span>"
        "<span class='tag'>梧桐区 Citywalk</span></div>"
        "<p>含机票参考总预算（仅作行前资金规划参考，机票以实际出票为准）：独行约 2,210–3,920 元/人。</p>"
        "<p>上博东馆周二闭馆。</p>",
        prefix="S-", path="plan.html",
    )
    src = SourceRead("S1", "https://museum.example/visit", "上海博物馆东馆周二闭馆。")
    draft = ReviewDraft("帮我规划上海行程。", (page,), {"S1": src})
    slot = next(b for b in page.blocks if "梧桐区 Citywalk" in b.text)
    museum = next(b for b in page.blocks if "上博东馆周二闭馆" in b.text)
    assert not slot.requires_check
    assert not any("深圳出发" in b.text and b.requires_check for b in page.blocks)
    checked = verify_review(json.dumps({"checks": [
        {"id": slot.id, "status": "omit"},
        {"id": museum.id, "status": "verified", "source_id": "S1", "quote": src.text},
    ]}), draft)
    assert checked.complete and not checked.unchecked
    revised = revised_surface(page, checked)
    assert "12月7日（周一）· 深圳出发" in revised
    assert "上午 · 09:30–12:30" in revised
    assert "梧桐区 Citywalk" in revised
    assert "含机票参考总预算" in revised


def test_refund_row_label_and_personal_subtotal_with_official_exclusion_note_stay_intact():
    page = surface_from_text(
        "<h2>表一：Apple 官方收费与免费规则</h2>"
        "<table><thead><tr><th>项目</th><th>规则</th></tr></thead><tbody>"
        "<tr><td>退款方式与地区限制</td><td>原路退回中国大陆账户。</td></tr>"
        "</tbody></table>"
        "<h2>表二：个人杂项准备成本</h2>"
        "<table><thead><tr><th>个人准备项</th><th>预估金额（人民币）</th><th>用途与实际支出备注</th></tr></thead><tbody>"
        "<tr><td>防震气泡袋/纸箱</td><td>5–10 元</td><td>外层缓冲</td></tr>"
        "<tr><td>个人杂项准备成本小计</td><td>15–30 元</td>"
        "<td>仅包含上述两项个人自估费用，不与官方费用混算。</td></tr>"
        "</tbody></table>",
        prefix="R-", path="refund.html",
    )
    src = SourceRead("S1", "https://store.example/returns", "退款将原路退回中国大陆账户。")
    draft = ReviewDraft("核实中国大陆官方退货规则并列出个人预估成本。", (page,), {"S1": src})
    rule_cell = next(b for b in page.blocks if "原路退回" in b.text)
    assert not any(b.text == "退款方式与地区限制" and b.requires_check for b in page.blocks)
    checked = verify_review(json.dumps({"checks": [
        {"id": rule_cell.id, "status": "verified", "source_id": "S1", "quote": src.text},
    ]}), draft)
    assert checked.complete
    revised = revised_surface(page, checked)
    assert "<td>退款方式与地区限制</td>" in revised
    assert "<td>5–10 元</td>" in revised
    assert "<td>15–30 元</td>" in revised
    assert "<td></td>" not in revised

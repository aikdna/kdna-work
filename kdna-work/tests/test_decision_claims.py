import pytest

from coworker.decision_claims import collect_blocks, decision_intent, render_changes


@pytest.mark.parametrize("message", [
    "帮我规划一个去外地的旅游计划，我在深圳，明天出发",
    "展览周二开放吗，免费入场吗？",
    "Can I visit the library next Wed?",
    "Check the official per-seat price and write a purchasing recommendation.",
    "哪一笔购买能退款？给我一份可以打开的清单。",
])
def test_decision_requests_trigger_review(message):
    assert decision_intent(message)


@pytest.mark.parametrize("message", [
    "创建一份 Word 文件，标题为首次交付验收，正文为这是测试文件。",
    "Write a Word document using the supplied meeting notes and sign it January 10, 2026.",
    "请按已有文字生成一份项目进度报告。",
    "制作一份 12 月 8 日的内部会议纪要。",
])
def test_supplied_materials_do_not_trigger_review(message):
    assert not decision_intent(message)


@pytest.mark.parametrize("message", [
    "借阅到期那天阅览室闭馆，文件怎么规定？",
    "What does the original say about free admission on Friday?",
])
def test_reporting_a_read_local_source_does_not_need_public_evidence(message):
    assert decision_intent(message)
    assert not decision_intent(message, has_read_judgment=True)


def test_local_source_does_not_replace_a_requested_external_check():
    message = "文件怎么规定闭馆日入场？也核实馆方官网，看看明天能否入场。"
    assert decision_intent(message, has_read_judgment=True)


def test_html_itinerary_budget_and_checklist_can_be_repaired_independently():
    page = """<!DOCTYPE html><html><head><title>周三闭馆</title></head><body>
<script>let text = '门票 900 元';</script><style>.hero::after {content: '周二闭馆'}</style>
<h1>三日旅行计划</h1><section><h2>周二 · 第三天</h2>
<p class="schedule"><strong>市历史馆</strong> 周二正常开放，免费入场。</p>
<table class="budget"><tr><th>项目</th><th>预估费用</th></tr>
<tr><td>入场预算</td><td><strong>免费</strong></td></tr></table>
<ul><li><strong>行前清单</strong><ul><li class="reserve">周二买票后去市历史馆</li></ul></li>
<li>带伞和水</li></ul><template><p>免费入场</p></template></section></body></html>"""
    blocks = collect_blocks(page, html=True, prefix="file-")
    by_text = {block.text: block for block in blocks}
    assert {block.text for block in blocks if block.requires_check} == {
        "市历史馆 周二正常开放，免费入场。", "免费", "周二买票后去市历史馆",
    }
    assert "入场预算" in by_text["免费"].context
    assert "周二" in by_text["市历史馆 周二正常开放，免费入场。"].context
    assert all(before.end <= after.start for before, after in zip(blocks, blocks[1:]))

    result = render_changes(page, blocks, {
        by_text["市历史馆 周二正常开放，免费入场。"].id: "暂未核实市历史馆，先去河畔公共步道。",
        by_text["免费"].id: "暂未核实 <以官网为准>",
        by_text["周二买票后去市历史馆"].id: "周二先走公共步道，买票前查官方公告。",
    }, html=True)
    assert result == page.replace(
        "<strong>市历史馆</strong> 周二正常开放，免费入场。", "暂未核实市历史馆，先去河畔公共步道。",
    ).replace(
        "<strong>免费</strong>", "<strong>暂未核实 &lt;以官网为准&gt;</strong>",
    ).replace("周二买票后去市历史馆", "周二先走公共步道，买票前查官方公告。")


def test_hidden_inline_fragment_cannot_leave_unbalanced_markup():
    page = '<p>首选：<em>周二 &amp; 免费入场<span hidden>仅供草稿</span>最好提前预约</em>。</p>'
    blocks = collect_blocks(page, html=True, prefix="f-")
    assert [block.text for block in blocks] == ["首选：", "周二 & 免费入场", "最好提前预约", "。"]
    repaired = render_changes(page, blocks, {blocks[1].id: "票务待核 > 先走备用路线"}, html=True)
    assert repaired == page.replace("周二 &amp; 免费入场", "票务待核 &gt; 先走备用路线")


def test_markdown_preserves_headings_crlf_prefixes_and_code():
    text = "# 行程\r\n\r\n  - [ ] 周二免费入场  \r\n| 门票 | 30 元 |\r\n```md\r\n- 入场 50 元\r\n```\r\n"
    blocks = collect_blocks(text, html=False, prefix="r-")
    assert [block.text for block in blocks] == ["行程", "周二免费入场", "门票", "30 元"]
    replacements = {blocks[1].id: "待核，先走公共步道", blocks[3].id: "待核 | 先走免费步道"}
    assert render_changes(text, blocks, replacements, html=False) == text.replace(
        "周二免费入场", "待核，先走公共步道",
    ).replace("30 元", r"待核 \| 先走免费步道")
    with pytest.raises(ValueError, match="original line"):
        render_changes(text, blocks, {blocks[1].id: "一行\n另起一行"}, html=False)
    with pytest.raises(ValueError, match="unknown block"):
        render_changes(text, blocks, {"forged": "应拒绝混入"}, html=False)


def test_real_amount_row_and_english_admission_rule_need_context():
    page = "<h2>Admissions and ticket prices</h2><table><tr><td>North hall</td><td>Free</td></tr>"
    page += "<tr><td>South hall</td><td>29.99</td></tr></table><p>North hall is closed on Tuesday.</p>"
    blocks = collect_blocks(page, html=True, prefix="e-")
    assert [block.text for block in blocks if block.requires_check] == [
        "Free", "29.99", "North hall is closed on Tuesday.",
    ]


def test_markdown_table_uses_its_heading_and_only_rewrites_the_disputed_cell():
    text = """## Route
Venue | Admission | Note
:---- | -----: | ---
History Hall | Free | Take the lift B\\|C
Science Terrace | 29.99 | Bus terminal
"""
    blocks = collect_blocks(text, html=False, prefix="r-")
    values = [block for block in blocks if block.requires_check]
    assert [block.text for block in values] == ["Free", "29.99"]
    assert "History Hall" in values[0].context and "Admission" in values[0].context
    assert render_changes(text, blocks, {values[0].id: "Pending, take the river path"}, html=False) == text.replace(
        "History Hall | Free |", "History Hall | Pending, take the river path |",
    )


def test_static_dates_and_scope_headings_leave_operating_claims_for_review():
    page = """<div>海港出发 · 2026年12月6日（周日）– 12月8日（周二）</div>
<nav><a href="#budget">200–400元住宿选区</a></nav>
<h2>第三天 · 12月8日（周二）</h2><h3>200–400元住宿选区建议</h3>
<h3>周二历史馆闭馆</h3><p>周二新馆开放，安检后免费入场。</p>
<table><tr><th>参考区间（200–400元）</th></tr><tr><td>门票 30 元</td></tr></table>
<ul><li>立即预约（今晚/明早）：<ul><li>周二买票后去新馆</li></ul></li></ul>"""
    blocks = collect_blocks(page, html=True, prefix="scope-")
    assert [block.text for block in blocks if block.requires_check] == [
        "周二历史馆闭馆", "周二新馆开放，安检后免费入场。", "门票 30 元", "周二买票后去新馆",
    ]


def test_a_table_cell_can_keep_opening_hours_without_an_unsupported_discount():
    text = "<table><tr><th>项目</th><th>入场条件</th></tr>"
    text += "<tr><td>市民讲座</td><td>18:00止入。只需购票即可入场；夜场八折。</td></tr></table>"
    blocks = collect_blocks(text, html=True, prefix="review-")
    times = [block for block in blocks if block.requires_check]
    assert [block.text for block in times] == ["18:00止入。", "只需购票即可入场；", "夜场八折。"]
    assert all("入场条件" in block.context for block in times)
    result = render_changes(text, blocks, {times[1].id: "需提前购票", times[2].id: ""}, html=True)
    assert "<td>18:00止入。需提前购票。</td>" in result


def test_review_keeps_table_entity_labels_and_line_breaks():
    page = ("<table><tr><th>博物馆名称</th><th>周二门票及预约规则</th></tr>"
            "<tr><td><strong>桂桥博物馆北馆</strong><br>北门街 20 号</td>"
            "<td>90 元入场。<br>必须现场预约。</td></tr></table>")
    blocks = collect_blocks(page, html=True, prefix="entry-")
    claims = [block for block in blocks if block.requires_check]
    assert [block.text for block in claims] == ["90 元入场。", "必须现场预约。"]
    revised = render_changes(page, blocks, {claims[0].id: "50 元入场。", claims[1].id: "请在官网预约。"}, html=True)
    assert "<strong>桂桥博物馆北馆</strong><br>北门街 20 号" in revised
    assert "<td>50 元入场。<br>请在官网预约。</td>" in revised


def test_hours_ranges_and_evening_gallery_slots_require_check_without_blanking_column_headers():
    page = (
        "<table><tr><th>场馆名称</th><th>开放时间与闭馆日</th></tr>"
        "<tr><td>滨河美术馆</td><td>周二至周日 10:00–17:00<br>周一闭馆</td></tr>"
        "<tr><td>海湾美术馆</td><td>每日 10:00–21:00（20:00停入）</td></tr></table>"
        "<p><span class='time'>17:00 – 19:30</span><strong>海湾美术馆夜场看展</strong></p>"
    )
    blocks = collect_blocks(page, html=True, prefix="h-")
    required = {block.text for block in blocks if block.requires_check}
    assert "开放时间与闭馆日" not in required
    assert {
        "周二至周日 10:00–17:00",
        "周一闭馆",
        "每日 10:00–21:00（20:00停入）",
        "17:00 – 19:30海湾美术馆夜场看展",
    } <= required


def test_nav_toc_and_checklist_labels_stay_intact_and_independent():
    page = (
        "<nav><a href='#hours'>场馆开闭馆速查</a></nav>"
        "<div class='checklist'>"
        "<label><input type='checkbox'/><span>带身份证原件</span></label>"
        "<label><input type='checkbox'/><span>2元轮渡刷码上船</span></label>"
        "</div>"
    )
    blocks = collect_blocks(page, html=True, prefix="n-")
    assert [block.text for block in blocks if block.requires_check] == ["2元轮渡刷码上船"]
    ferry = next(block for block in blocks if block.requires_check)
    revised = render_changes(page, blocks, {ferry.id: "轮渡票价以现场公示为准"}, html=True)
    assert "<a href='#hours'>场馆开闭馆速查</a>" in revised
    assert "<label><input type='checkbox'/><span>带身份证原件</span></label>" in revised
    assert "<label><input type='checkbox'/><span>轮渡票价以现场公示为准</span></label>" in revised


def test_fixed_fare_in_heading_requires_check_while_budget_range_headings_stay_exempt():
    page = (
        "<h3>第二天｜2元轮渡与江景漫步</h3>"
        "<h3>200–400元住宿选区建议</h3>"
        "<h3>预算 600–1000 元酒店片区</h3>"
    )
    blocks = collect_blocks(page, html=True, prefix="p-")
    assert [block.text for block in blocks if block.requires_check] == ["第二天｜2元轮渡与江景漫步"]


def test_recurring_daily_clock_ranges_require_check():
    page = (
        "<p>馆内咖啡厅/书店/餐厅每天 10:00–22:00。</p>"
        "<p>预计 14:00–16:00 在附近散步休息。</p>"
    )
    blocks = collect_blocks(page, html=True, prefix="h-")
    assert [block.text for block in blocks if block.requires_check] == ["馆内咖啡厅/书店/餐厅每天 10:00–22:00。"]


def test_travel_date_meta_headings_and_primary_source_lists_stay_unflagged():
    page = (
        "<div class='meta-box'><span>出行日期</span><span>2026.12.7(周一)—12.9(周三)</span></div>"
        "<div class='day'>12月9日（周三 · 返程）</div>"
        "<h3>文博场馆周一/周二闭馆日避坑表</h3>"
        "<table><tr><th>场馆</th><th>闭馆规律（重要）</th></tr></table>"
        "<h2>Day 1 · 12月7日（周一）｜飞抵虹桥 → 上博东馆（避开周一闭馆坑）</h2>"
        "<h2>Day 2｜12月8日（周二）：海派梧桐 Citywalk · 历史/艺术免费展 · 豫园灯火</h2>"
        "<h2>信息核实来源</h2>"
        "<ul><li>上海博物馆（开放/闭馆/免预约说明）："
        "<a href='https://www.shanghaimuseum.net/visit'>上海博物馆官网</a></li></ul>"
    )
    blocks = collect_blocks(page, html=True, prefix="u-")
    assert [block.text for block in blocks if block.requires_check] == []

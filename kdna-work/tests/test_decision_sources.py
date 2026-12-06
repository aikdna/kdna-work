"""Verify only tool-read text and the excerpt actually sent to review."""

import socket

import pytest

from coworker.decision_review import bound_sources
from coworker.web.decision_sources import (
    is_secondary_reference,
    matches_quote,
    matches_url,
    pack_sources,
    source_read,
)
from coworker.web.fetch import _detail_links, _html_to_text, _parse_html, make_web_fetch_tool


def test_assigned_ids_distinguish_sources_when_provider_reuses_call_id():
    east = source_read("S1", {
        "tool_call_id": "call_0",
        "url": "https://venue.example/visit?branch=east#hours",
        "text": "East branch\nClosed on Tuesdays.",
    })
    centre = source_read("S2", {
        "tool_call_id": "call_0",
        "url": "https://venue.example/visit?branch=centre",
        "text": "Centre branch\nSpecial exhibit requires a ticket.",
    })
    assert east is not None and centre is not None
    sources = pack_sources([east, centre])
    assert list(sources) == ["S1", "S2"]
    assert matches_quote(sources["S1"], "East branch Closed on Tuesdays.")
    assert not matches_quote(sources["S2"], "Closed on Tuesdays.")
    assert not matches_quote(sources["S1"], "Special exhibit requires a ticket.")


def test_matches_final_url_preserving_entity_and_query_without_network(monkeypatch):
    def no_lookup(*args):
        pytest.fail("source identity must not make a network lookup")

    monkeypatch.setattr(socket, "getaddrinfo", no_lookup)
    final = "https://transit.example:443/airport/east?service=night&date=2026-12-07#fare"
    source = source_read("S3", {
        "requested_url": "http://transit.example/airport",
        "url": final,
        "text": "East airport night service. Last departure 23:40.",
    })
    assert source is not None and source.url == final
    assert matches_url(source, "https://TRANSIT.example/airport/east?service=night&date=2026-12-07#times")
    assert not matches_url(source, "http://transit.example/airport")
    assert not matches_url(source, "https://transit.example/airport/west?service=night&date=2026-12-07")
    assert not matches_url(source, final.replace("service=night", "service=day"))
    assert not matches_url(source, final.replace("2026-12-07", "2026-12-08"))


@pytest.mark.parametrize("url", [
    "https://reader:fixture@venue.example/visit?branch=east",
    "https://venue.example/visit?branch=east&access_token=fixture-value",
    "https://venue.example/visit?branch=east&X%2DAmz%2DSignature=fixture-value",
    "https://venue.example/visit?branch=east&sig=fixture-value",
    "https://venue.example/visit?branch=east#access_token=fixture-value",
])
def test_credential_bearing_url_cannot_be_recorded_or_displayed_as_an_anchor(url):
    result = {"text": "East branch closes on Tuesdays."}
    public = source_read("S1", {**result, "url": "https://venue.example/visit?branch=east#hours"})
    assert public is not None
    assert source_read("S2", {**result, "url": url}) is None
    assert not matches_url(public, url)


@pytest.mark.parametrize("result", [
    {"results": [{"url": "https://official.example", "snippet": "Open Tuesdays."}]},
    {"method": "snippet_fallback", "text": "Open Tuesdays."},
    {"error": "fetch failed", "text": "Open Tuesdays."},
    {"isError": True, "text": "Open Tuesdays."},
    {"text": "  \n\t "},
    {"text": "Just a moment! Verifying you are human."},
    {"text": "Please enable JavaScript to continue."},
    {"text": "错误。 处理你的请求时出错。"},
    {"text": "var opening = 'Open Tuesdays.';", "content_type": "application/javascript; charset=utf-8"},
    {"text": "<div><template>Open Tuesdays.</template><script>Open Tuesdays.</script></div>"},
    {"text": "Open Tuesdays.", "url": "file:///tmp/page.html"},
])
def test_empty_template_error_and_search_results_do_not_make_evidence(result):
    assert source_read("S4", {"url": "https://official.example", **result}) is None


def test_builtin_fetch_producer_has_marker_and_skips_hidden_template():
    assert make_web_fetch_tool().__coworker_public_source_read__ is True
    text = _html_to_text(
        "<main><template>Free admission.</template><script>Open Tuesdays.</script>"
        "<p>Timed tickets $20.</p></main>"
    )
    source = source_read("S5", {"url": "https://venue.example/fees", "text": text})
    assert source is not None and matches_quote(source, "Timed tickets $20.")
    assert not matches_quote(source, "Free admission.")
    assert not matches_quote(source, "Open Tuesdays.")


def test_review_excerpt_allocates_short_pages_and_rejects_omitted_text():
    short = source_read("S1", {"url": "https://venue.example/address", "text": "Pier 7"})
    long_a = source_read("S2", {"url": "https://venue.example/schedule",
                               "text": "Last train 21:30. " + "notes " * 12 + "Overnight service."})
    long_b = source_read("S3", {"url": "https://venue.example/ticket",
                               "text": "Advance ticket $9. " + "policy " * 12 + "Cash only."})
    assert short is not None and long_a is not None and long_b is not None
    sources = pack_sources({"S1": short, "S2": long_a, "S3": long_b}, max_chars=46)
    assert sources["S1"] == short
    assert sum(len(source.text) for source in sources.values()) == 46
    assert matches_quote(sources["S2"], "Last train 21:30.")
    assert matches_quote(sources["S3"], "Advance ticket $9.")
    assert not matches_quote(sources["S2"], "Overnight service.")
    assert not matches_quote(sources["S3"], "Cash only.")
    assert not matches_quote(sources["S3"], "")
    assert pack_sources([long_a], max_chars=0) == {}
def test_public_page_detail_links_lead_to_the_current_offering():
    page = _parse_html('<p>Welcome</p><a href="/help/returns?locale=cn"><span>Returns</span></a>'
                       '<a href="/pricing#details">Fees</a><a href="/pricing">Pricing</a>'
                       '<a href="https://elsewhere.example/refunds">Refunds</a>'
                       '<a href="/policy?token=fixture">Private policy link</a>')
    assert _detail_links(page, "https://retail.example/overview") == [
        {"title": "Returns", "url": "https://retail.example/help/returns?locale=cn"},
        {"title": "Fees", "url": "https://retail.example/pricing"},
    ]


def test_secondary_encyclopedias_and_duplicate_query_views_do_not_enter_primary_reads():
    wiki = source_read("S1", {"url": "https://zh.wikipedia.org/wiki/Harbor_Gallery", "text": "Open 10:00-17:00"})
    baike = source_read("S2", {"url": "https://baike.baidu.com/item/Harbor_Gallery", "text": "Open 10:00-17:00"})
    primary = source_read("S3", {"url": "https://harborgallery.example/visit", "text": "Open 11:00-18:00"})
    duplicate = source_read("S4", {"url": "https://harborgallery.example/visit?tab=hours", "text": "Open 11:00-18:00"})
    assert wiki is not None and baike is not None and primary is not None and duplicate is not None
    assert is_secondary_reference(wiki.url) and is_secondary_reference(baike.url)
    assert not is_secondary_reference(primary.url)
    packed = bound_sources([wiki, baike, duplicate, primary])
    assert list(packed) == ["S3"]
    assert packed["S3"].url == "https://harborgallery.example/visit"

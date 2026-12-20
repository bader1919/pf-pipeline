"""
Behaviour tests for the scraper's AWS WAF handling (scraper/pf_scraper.py).

No network and no real browser: the Playwright page/context are replaced by
small fakes, so these run in CI without `playwright install`.

Run: pytest tests/
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scraper"))
import pf_scraper  # noqa: E402
from pf_scraper import (  # noqa: E402
    PFBrowser, WafBlockedError, build_next_data_url, category_failure,
    get_listings_from_page, get_meta, load_waf_state, normalize_next_data,
)

PAGE = "https://www.propertyfinder.bh/en/rent/properties-for-rent.html?page=2"
PATH = "/en/rent/properties-for-rent.html"


class FakeResponse:
    def __init__(self, status, headers=None, body=None):
        self.status = status
        self.headers = headers or {}
        self._body = body

    def json(self):
        return self._body


class FakeRequest:
    def __init__(self, responses):
        self.responses = list(responses)
        self.urls = []

    def get(self, url, **_):
        self.urls.append(url)
        return self.responses.pop(0)


class FakeContext:
    def __init__(self, responses):
        self.request = FakeRequest(responses)


def json_response(listings):
    return FakeResponse(200, {"content-type": "application/json"},
                        {"pageProps": {"searchResult": {"listings": listings}}, "__N_SSP": True})


def make_fetcher(monkeypatch, responses, build_id="old"):
    """A PFBrowser wired to fakes instead of Chromium."""
    monkeypatch.setattr(pf_scraper, "REQUEST_DELAY_MIN", 0)
    monkeypatch.setattr(pf_scraper, "REQUEST_DELAY_MAX", 0)
    fetcher = PFBrowser.__new__(PFBrowser)
    fetcher.builds = {PATH: (build_id, "/search")}
    fetcher.json_enabled = True
    fetcher._json_failures = 0
    fetcher._json_ever_worked = False
    fetcher._last_done = None
    fetcher.context = FakeContext(responses)
    fetcher.navigations = []
    fetcher.saves = 0

    def navigate(url, want_html=False):
        fetcher.navigations.append(url)
        fetcher.builds[PATH] = ("new", "/search")
        return {"props": {"pageProps": {"searchResult": {"listings": [{"id": "nav"}]}}}, "buildId": "new"}, ""

    def save_state():
        fetcher.saves += 1

    fetcher.navigate = navigate
    fetcher.save_state = save_state
    return fetcher


def test_next_data_payload_is_reshaped_like_script_next_data():
    payload = {"pageProps": {"searchResult": {"listings": [{"id": 1}]}}, "__N_SSP": True}
    normalized = normalize_next_data(payload, "BID")
    assert normalized == {"props": {"pageProps": payload["pageProps"]}, "buildId": "BID"}
    assert get_listings_from_page(normalized, "listings") == [{"id": 1}]


def test_next_data_url_keeps_path_query_and_asset_prefix():
    assert build_next_data_url(PAGE, "BID", "/search") == (
        "https://www.propertyfinder.bh/search/_next/data/BID/en/rent/properties-for-rent.html.json?page=2")


def test_waf_state_loads_only_valid_json_objects(tmp_path):
    path = tmp_path / "waf_state.json"
    assert load_waf_state(str(path)) is None
    path.write_text("{not json", encoding="utf-8")
    assert load_waf_state(str(path)) is None
    path.write_text("[]", encoding="utf-8")
    assert load_waf_state(str(path)) is None
    state = {"cookies": [{"name": "aws-waf-token", "value": "x"}], "origins": []}
    path.write_text(json.dumps(state), encoding="utf-8")
    assert load_waf_state(str(path)) == state


def test_json_pagination_returns_normalized_page(monkeypatch):
    fetcher = make_fetcher(monkeypatch, [json_response([{"id": "a"}])])
    data = fetcher.fetch_next_data(PAGE)
    assert get_listings_from_page(data, "listings") == [{"id": "a"}]
    assert data["buildId"] == "old"
    assert fetcher.navigations == []


def test_expired_token_challenge_refreshes_once_saves_state_and_retries(monkeypatch):
    challenge = FakeResponse(202, {"x-amzn-waf-action": "challenge"})
    fetcher = make_fetcher(monkeypatch, [challenge, json_response([{"id": "b"}])])
    data = fetcher.fetch_next_data(PAGE)
    assert fetcher.navigations == [PAGE]
    assert fetcher.saves == 1
    assert "/_next/data/new/" in fetcher.context.request.urls[1]   # retried with the refreshed buildId
    assert get_listings_from_page(data, "listings") == [{"id": "b"}]


def test_challenge_again_after_refresh_uses_the_navigated_page(monkeypatch):
    challenge = FakeResponse(202, {"x-amzn-waf-action": "challenge"})
    fetcher = make_fetcher(monkeypatch, [challenge, challenge])
    data = fetcher.fetch_next_data(PAGE)
    assert fetcher.navigations == [PAGE]
    assert get_listings_from_page(data, "listings") == [{"id": "nav"}]


def test_captcha_stops_the_run(monkeypatch):
    fetcher = make_fetcher(monkeypatch, [FakeResponse(405, {"x-amzn-waf-action": "captcha"})])
    with pytest.raises(WafBlockedError):
        fetcher.fetch_next_data(PAGE)


def test_refused_next_data_falls_back_to_navigation_for_the_rest_of_the_run(monkeypatch):
    fetcher = make_fetcher(monkeypatch, [FakeResponse(403, {"content-type": "text/html"})])
    first = fetcher.fetch_next_data(PAGE)
    second = fetcher.fetch_next_data(PAGE)
    assert get_listings_from_page(first, "listings") == [{"id": "nav"}]
    assert get_listings_from_page(second, "listings") == [{"id": "nav"}]
    assert len(fetcher.context.request.urls) == 1   # JSON path tried once, then switched off
    assert fetcher.navigations == [PAGE, PAGE]


class FakeGotoResponse:
    def __init__(self, status):
        self.status = status
        self.headers = {}


def test_403_twice_with_fresh_context_stops_the_run(monkeypatch):
    fetcher = make_fetcher(monkeypatch, [])
    del fetcher.navigate                                   # use the real navigate()
    fresh_contexts = []
    fetcher._open_context = lambda state: fresh_contexts.append(state)
    fetcher.page = type("Page", (), {"goto": lambda self, url, **_: FakeGotoResponse(403)})()
    with pytest.raises(WafBlockedError, match="403"):
        fetcher.navigate(PAGE)
    assert fresh_contexts == [None]                        # retried exactly once, without saved cookies


def test_agents_are_read_from_the_find_agent_page_shape():
    next_data = {"props": {"pageProps": {"agents": {
        "data": [{"id": 4832, "name": "A"}] * 20,
        "meta": {"total": 374, "totalPages": 19, "page": 1, "perPage": 20}}}}}
    assert len(get_listings_from_page(next_data, "agents")) == 20
    meta = get_meta(next_data)
    assert meta["total_count"] == 374 and meta["per_page"] == 20   # a full agents page is not the last page


def test_unknown_path_is_navigated_first_to_learn_its_build(monkeypatch):
    fetcher = make_fetcher(monkeypatch, [json_response([{"id": "a"}])])
    other = "https://www.propertyfinder.bh/en/find-agent/search?page=2"
    fetcher.fetch_next_data(other)
    assert fetcher.navigations == [other] and fetcher.context.request.urls == []


@pytest.mark.parametrize("records, errors, failed", [
    ([{"id": 1}], [], False),
    ([], [], True),                                        # empty category
    ([{"id": 1}], ["p7: timed out"], True),                # partial category
])
def test_category_gate(records, errors, failed):
    assert (category_failure(records, errors) is not None) is failed

"""
PropertyFinder Bahrain -- full catalogue scraper.

Strategy:
  1. DISCOVER: load each category page, extract subcategory links + counts
  2. AUTO-SPLIT: if a URL has >MAX_PAGES*PER_PAGE listings, drill into location sub-pages
  3. PAGINATE: for each final URL combo, paginate through all pages
  4. DEDUP: merge listings by ID

Fetching (AWS WAF):
  Since 2026-11-18 the site answers plain HTTP clients with an empty 202 and
  `x-amzn-waf-action: challenge` -- a JavaScript challenge only a real browser
  can complete. Every page is therefore loaded through ONE headless Chromium
  browser + context (Playwright), reused across all 6 categories:
  - page.goto(url), then wait for script#__NEXT_DATA__ to attach: by then the
    WAF challenge has run and the aws-waf-token cookie is set.
  - After that first browser load, pages are plain HTTP GETs through
    context.request (same cookies, no rendering), tried in order:
      1. Next.js /_next/data/<buildId>/...json -- PF currently refuses it (403,
         even for its own router), so it switches itself off for the run;
      2. the page HTML itself, __NEXT_DATA__ read from the <script> tag
         (~1s per page instead of ~3-6s rendered).
    A request answered with `x-amzn-waf-action: challenge` (token expired)
    triggers one page.goto to refresh the cookie, then one retry. Any other
    failure falls back to page.goto for that page; a fast path that fails
    MAX_REQUEST_FAILURES times in a row is switched off for the run.
  - Cookies are saved to data/waf_state.json and loaded on the next start.
  - No CAPTCHA solving: a CAPTCHA, or a 403 that survives one retry in a fresh
    context, stops the run with a clear error and a non-zero exit.

Rate limiting:
  - one browser page, requests strictly sequential
  - 1-2s random delay between consecutive requests
"""

import json
import os
import random
import re
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
from bs4 import BeautifulSoup
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

# ── Source of truth -- category entry points ──────────────────────────────────
# Price trends collection flag - set to True to enable detailed price history collection
# WARNING: This will significantly slow down scraping (potentially adding 1+ hour)
ENABLE_PRICE_TRENDS = False

CATEGORIES = [
    {
        "name": "residential_rent",
        "url": "https://www.propertyfinder.bh/en/rent/properties-for-rent.html",
        "data_key": "listings",
    },
    {
        "name": "residential_sale",
        "url": "https://www.propertyfinder.bh/en/buy/properties-for-sale.html",
        "data_key": "listings",
    },
    {
        "name": "commercial_rent",
        "url": "https://www.propertyfinder.bh/en/commercial-rent/properties-for-rent.html",
        "data_key": "listings",
    },
    {
        "name": "commercial_sale",
        # Same filters as the old /en/search?c=3&fu=0&ob=mr (category_id=3,
        # furnished=0 = any, sort=mr); PF now answers /en/search?... with 403.
        "url": "https://www.propertyfinder.bh/en/commercial-buy/properties-for-sale.html",
        "data_key": "listings",
    },
    {
        "name": "new_projects",
        "url": "https://www.propertyfinder.bh/en/new-projects",
        "data_key": "projects",
    },
    {
        "name": "agents",
        "url": "https://www.propertyfinder.bh/en/find-agent/search",
        "data_key": "agents",
    },
]
# ─────────────────────────────────────────────────────────────────────────────

MAX_PAGES = 50
PER_PAGE = 25
MAX_LISTINGS = MAX_PAGES * PER_PAGE  # 1250

# Rate limiting: random pause between consecutive requests (one browser page)
REQUEST_DELAY_MIN = 1.0
REQUEST_DELAY_MAX = 2.0

# Browser timeouts (ms). Bounded so a stuck challenge can never hang the run.
NAV_TIMEOUT_MS = 60_000         # page.goto
NEXT_DATA_TIMEOUT_MS = 45_000   # WAF challenge + render until __NEXT_DATA__ attaches
REQUEST_TIMEOUT_MS = 30_000     # context.request.get (/_next/data JSON or page HTML)

NEXT_DATA_SELECTOR = "script#__NEXT_DATA__"
WAF_HEADER = "x-amzn-waf-action"
# Not needed to read __NEXT_DATA__; blocking them keeps each page load light.
BLOCKED_RESOURCE_TYPES = {"image", "media", "font"}
# A request fast path is switched off for the run after this many failures in a row.
MAX_REQUEST_FAILURES = 3
# Fast paths tried in order before falling back to rendering the page.
REQUEST_TIERS = ("json", "html")
TIER_LABELS = {"json": "/_next/data", "html": "page HTML request"}

NEXT_DATA_RE = re.compile(
    r'<script id="__NEXT_DATA__" type="application/json"[^>]*>(.*?)</script>', re.DOTALL)

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
RAW_DIR = os.path.join(DATA_DIR, "raw")
# Browser cookies (aws-waf-token) kept between runs. Gitignored; lives in
# data/, not data/raw/, because cleaner.py reads every JSON file in data/raw/.
WAF_STATE_PATH = os.path.join(DATA_DIR, "waf_state.json")


def safe_print(msg: str):
    print(msg, flush=True)


class FetchError(RuntimeError):
    """One page could not be loaded; the caller decides whether that is fatal."""


class WafBlockedError(RuntimeError):
    """AWS WAF demands a CAPTCHA or keeps answering 403: stop the whole run."""


def load_waf_state(path: str = WAF_STATE_PATH):
    """Saved browser storage state, or None when missing or not valid JSON."""
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError) as exc:
        safe_print(f"  WAF state {path} unreadable ({exc}) -- starting a fresh browser context")
        return None
    if not isinstance(state, dict):
        safe_print(f"  WAF state {path} is not a storage-state object -- starting a fresh browser context")
        return None
    return state


def build_next_data_url(page_url: str, build_id: str, asset_prefix: str = "") -> str:
    """Next.js data URL for a page: <prefix>/_next/data/<buildId><path>.json?<query>."""
    parsed = urlparse(page_url)
    path = parsed.path.rstrip("/") or "/index"
    data_path = f"{asset_prefix.rstrip('/')}/_next/data/{build_id}{path}.json"
    return urlunparse(parsed._replace(path=data_path))


def normalize_next_data(payload: dict, build_id: str) -> dict:
    """/_next/data returns {"pageProps": ...}; reshape it like script#__NEXT_DATA__."""
    return {"props": {"pageProps": payload.get("pageProps") or {}}, "buildId": build_id}


class PFBrowser:
    """One Chromium browser + context + page, shared by every fetch in the run."""

    def __init__(self, playwright, state_path: str = WAF_STATE_PATH):
        self.state_path = state_path
        # PF runs several Next.js apps (search, new-projects, find-agent), each
        # with its own buildId and assetPrefix: track them per page path.
        self.builds = {}               # url path -> (buildId, assetPrefix)
        self.enabled = {tier: True for tier in REQUEST_TIERS}   # request fast paths
        self._failures = {tier: 0 for tier in REQUEST_TIERS}
        self.fetches = {"json": 0, "html": 0, "browser": 0}      # pages per method, logged on close
        self._state_saved = False      # set by the first successful page.goto
        self._last_done = None         # monotonic time the previous request finished
        self._doc_status = None        # last main-document response (challenge reloads included)
        self._doc_waf = None
        self.context = None
        self.page = None
        args = ["--disable-dev-shm-usage"] if sys.platform.startswith("linux") else []
        self.browser = playwright.chromium.launch(headless=True, args=args)
        try:
            self._open_context(load_waf_state(state_path))
        except BaseException:
            self.browser.close()
            raise

    # ── browser plumbing ────────────────────────────────────────────────────
    def _open_context(self, storage_state):
        if self.context is not None:
            self.context.close()
        try:
            self.context = self.browser.new_context(storage_state=storage_state)
        except PlaywrightError as exc:
            if storage_state is None:
                raise
            safe_print(f"  Saved WAF state rejected by the browser ({exc}) -- starting a fresh context")
            self.context = self.browser.new_context()
        self.context.route("**/*", self._route)
        self.page = self.context.new_page()
        self.page.on("response", self._on_response)

    @staticmethod
    def _route(route):
        if route.request.resource_type in BLOCKED_RESOURCE_TYPES:
            route.abort()
        else:
            route.continue_()

    def _on_response(self, response):
        request = response.request
        if request.is_navigation_request() and request.frame == self.page.main_frame:
            self._doc_status = response.status
            self._doc_waf = response.headers.get(WAF_HEADER)

    def _throttle(self):
        if self._last_done is None:
            return
        wait = random.uniform(REQUEST_DELAY_MIN, REQUEST_DELAY_MAX) - (time.monotonic() - self._last_done)
        if wait > 0:
            time.sleep(wait)

    def save_state(self):
        """Persist cookies (aws-waf-token) to data/waf_state.json, atomically."""
        os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.context.storage_state(), f)
        os.replace(tmp, self.state_path)

    def close(self):
        safe_print("  Pages fetched: " + ", ".join(
            f"{n} via {TIER_LABELS.get(k, 'browser page load')}" for k, n in self.fetches.items()))
        try:
            if self.context is not None:
                try:
                    self.save_state()
                except (PlaywrightError, OSError) as exc:
                    safe_print(f"  WARNING: could not save WAF state: {exc}")
                self.context.close()
        finally:
            self.browser.close()

    # ── fetching ────────────────────────────────────────────────────────────
    def _remember_build(self, url: str, next_data: dict):
        build_id = next_data.get("buildId")
        if not build_id:
            return
        path = urlparse(url).path
        previous = self.builds.get(path)
        if previous and previous[0] != build_id:
            safe_print(f"    Next.js buildId changed for {path}: {previous[0]} -> {build_id}")
        self.builds[path] = (build_id, next_data.get("assetPrefix") or "")

    def navigate(self, url: str, want_html: bool = False):
        """
        page.goto(url) and wait for script#__NEXT_DATA__ (the WAF challenge, if
        any, completes first). Returns (next_data, html); html is "" unless asked.
        """
        for attempt in (1, 2):
            self._throttle()
            self._doc_status = self._doc_waf = None
            try:
                response = self.page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                status = response.status if response else None
                waf = response.headers.get(WAF_HEADER) if response else None
                if waf == "captcha":
                    raise WafBlockedError(f"AWS WAF CAPTCHA (HTTP {status}) for {url} -- "
                                          "not solved automatically; stopping")
                if status == 403:
                    if attempt == 1:
                        safe_print(f"    HTTP 403 for {url} -- retrying once with a fresh browser context")
                        self._open_context(None)
                        continue
                    raise WafBlockedError(f"HTTP 403 for {url} again after retrying with a "
                                          "fresh browser context; stopping")
                if status is not None and status >= 400:
                    raise FetchError(f"HTTP {status} for {url}")
                self.page.wait_for_selector(NEXT_DATA_SELECTOR, state="attached",
                                            timeout=NEXT_DATA_TIMEOUT_MS)
                raw = self.page.locator(NEXT_DATA_SELECTOR).first.text_content() or ""
                html = self.page.content() if want_html else ""
            except PlaywrightTimeoutError as exc:
                if self._doc_waf == "captcha":
                    raise WafBlockedError(f"AWS WAF CAPTCHA (HTTP {self._doc_status}) for {url} -- "
                                          "not solved automatically; stopping") from exc
                raise FetchError(f"timed out loading {url} (last document HTTP {self._doc_status}, "
                                 f"{WAF_HEADER}: {self._doc_waf}): {exc}") from exc
            except PlaywrightError as exc:
                raise FetchError(f"browser error loading {url}: {exc}") from exc
            finally:
                self._last_done = time.monotonic()
            try:
                next_data = json.loads(raw)
            except json.JSONDecodeError:
                next_data = {}
            self._remember_build(url, next_data)
            self.fetches["browser"] += 1
            if not self._state_saved:
                self.save_state()   # keep the fresh aws-waf-token even if the run dies later
                self._state_saved = True
            return next_data, html
        raise AssertionError("unreachable")

    def _parse(self, tier: str, url: str, resp):
        """__NEXT_DATA__-shaped dict from a 200 response, or None."""
        if tier == "json":
            if "json" not in (resp.headers.get("content-type") or ""):
                return None
            try:
                payload = resp.json()
            except ValueError:
                return None
            if not (isinstance(payload, dict) and isinstance(payload.get("pageProps"), dict)):
                return None
            return normalize_next_data(payload, self.builds[urlparse(url).path][0])
        match = NEXT_DATA_RE.search(resp.text())
        if not match:
            return None
        try:
            next_data = json.loads(match.group(1))
        except json.JSONDecodeError:
            return None
        if not isinstance(next_data, dict) or "props" not in next_data:
            return None
        self._remember_build(url, next_data)
        return next_data

    def _request(self, tier: str, url: str):
        """One context.request GET for a page. Returns (next_data | None, waf action)."""
        if tier == "json":
            build_id, asset_prefix = self.builds[urlparse(url).path]
            target = build_next_data_url(url, build_id, asset_prefix)
            headers = {"x-nextjs-data": "1", "referer": url}
        else:
            target, headers = url, None
        self._throttle()
        resp = None
        try:
            resp = self.context.request.get(target, headers=headers,
                                            timeout=REQUEST_TIMEOUT_MS, fail_on_status_code=False)
            status, waf = resp.status, resp.headers.get(WAF_HEADER)
            data = self._parse(tier, url, resp) if status == 200 else None
            detail = f"HTTP {status} ({resp.headers.get('content-type')})"
        except PlaywrightError as exc:
            data, waf, detail = None, None, f"request error: {exc}"
        finally:
            if resp is not None:
                resp.dispose()   # bodies otherwise stay in memory until the context closes
            self._last_done = time.monotonic()
        if data is not None:
            self._failures[tier] = 0
            self.fetches[tier] += 1
        elif waf not in ("challenge", "captcha"):
            self._failures[tier] += 1
            if self._failures[tier] >= MAX_REQUEST_FAILURES:
                self.enabled[tier] = False
                safe_print(f"    {TIER_LABELS[tier]} failed {MAX_REQUEST_FAILURES}x in a row "
                           f"(last: {detail}) -- switched off for the rest of the run")
        return data, waf

    def _fetch_via_request(self, tier: str, url: str):
        """Fast path with the WAF rules applied. Returns next_data or None (caller falls back)."""
        data, waf = self._request(tier, url)
        if waf == "captcha":
            raise WafBlockedError(f"AWS WAF CAPTCHA on {TIER_LABELS[tier]} for {url} -- "
                                  "not solved automatically; stopping")
        if waf == "challenge":
            # aws-waf-token expired mid-run: one real navigation re-runs the
            # challenge, then retry the request once.
            safe_print(f"    {WAF_HEADER}: challenge for {url} -- refreshing the WAF token via page navigation")
            navigated, _ = self.navigate(url)
            self.save_state()
            data, waf = self._request(tier, url)
            if data is None:
                if waf == "captcha":
                    raise WafBlockedError(f"AWS WAF CAPTCHA on {TIER_LABELS[tier]} for {url} -- "
                                          "not solved automatically; stopping")
                return navigated
        return data

    def fetch_next_data(self, url: str) -> dict:
        """
        __NEXT_DATA__-shaped dict for a page: plain HTTP via context.request
        when the site serves it, a rendered page.goto otherwise. The run's
        first page always goes through the browser so the WAF challenge runs.
        """
        if self._state_saved:
            for tier in REQUEST_TIERS:
                if not self.enabled[tier]:
                    continue
                if tier == "json" and urlparse(url).path not in self.builds:
                    continue   # buildId for this Next.js app not known yet
                data = self._fetch_via_request(tier, url)
                if data is not None:
                    return data
        return self.navigate(url)[0]


def build_page_url(base_url: str, page: int) -> str:
    parsed = urlparse(base_url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    qs["page"] = [str(page)]
    return urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))


def _agents_block(next_data: dict) -> dict:
    """The find-agent app puts agents at pageProps.agents = {data, meta}, not searchResult."""
    block = next_data.get("props", {}).get("pageProps", {}).get("agents")
    return block if isinstance(block, dict) else {}


def get_meta(next_data: dict) -> dict:
    sr = next_data.get("props", {}).get("pageProps", {}).get("searchResult", {})
    meta = sr.get("meta", {})
    agents_meta = _agents_block(next_data).get("meta")
    if not meta and isinstance(agents_meta, dict):
        return {
            "total_count": agents_meta.get("total", 0),
            "page_count": agents_meta.get("totalPages", 0),
            "per_page": agents_meta.get("perPage", 20),
            "page": agents_meta.get("page", 1),
        }
    return {
        "total_count": meta.get("total_count", 0),
        "page_count": meta.get("page_count", 0),
        "per_page": meta.get("per_page", 25),
        "page": meta.get("page", 1),
    }


def get_listings_from_page(next_data: dict, data_key: str) -> list:
    sr = next_data.get("props", {}).get("pageProps", {}).get("searchResult", {})
    if data_key == "listings":
        return sr.get("listings") or []
    elif data_key == "projects":
        data = sr.get("data") or {}
        return data.get("projects") or sr.get("projects") or []
    elif data_key == "agents":
        return (sr.get("agents") or (sr.get("data") or {}).get("agents")
                or _agents_block(next_data).get("data") or [])
    else:
        return sr.get(data_key) or []


def discover_subcategory_links(html: str) -> list:
    links = []
    soup = BeautifulSoup(html, "html.parser")
    for a_tag in soup.find_all("a", href=True):
        text = a_tag.get_text(strip=True)
        match = re.match(r"^(.+?)\(([0-9,]+)\)$", text)
        if match:
            name = match.group(1).strip()
            count = int(match.group(2).replace(",", ""))
            href = a_tag["href"]
            if href.startswith("/en/") and count > 0:
                full_url = f"https://www.propertyfinder.bh{href}"
                links.append({"name": name, "url": full_url, "count": count})
    return links


def drill_level(fetcher: PFBrowser, parent_name: str, sub: dict, data_key: str, results: list, level: int):
    """Recursively drill into sub-pages until count <= MAX_LISTINGS."""
    indent = "      " + "  " * level
    sub_name = f"{parent_name}/{sub['name']}"
    sub_count = sub["count"]
    sub_url = sub["url"]

    if sub_count <= MAX_LISTINGS:
        safe_print(f"{indent}{sub_name}: {sub_count} - OK")
        results.append({"name": sub_name, "url": sub_url, "count": sub_count, "data_key": data_key})
        return

    safe_print(f"{indent}{sub_name}: {sub_count} - drilling...")

    try:
        _, html = fetcher.navigate(sub_url, want_html=True)
    except FetchError as e:
        safe_print(f"{indent}  Error: {e}, keeping as-is")
        results.append({"name": sub_name, "url": sub_url, "count": sub_count, "data_key": data_key})
        return

    deeper = discover_subcategory_links(html)
    if not deeper:
        safe_print(f"{indent}  No deeper links, keeping as-is")
        results.append({"name": sub_name, "url": sub_url, "count": sub_count, "data_key": data_key})
        return

    for d in deeper:
        drill_level(fetcher, sub_name, d, data_key, results, level + 1)


def build_price_url(base_url: str, price_from, price_to) -> str:
    """Add price-range filter params (pf/pt) to a search URL."""
    parsed = urlparse(base_url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    if price_from is not None:
        qs["pf"] = [str(price_from)]
    if price_to is not None:
        qs["pt"] = [str(price_to)]
    return urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))


def fetch_count(url: str, fetcher: PFBrowser) -> int:
    """Total listing count for a search URL, from __NEXT_DATA__."""
    return get_meta(fetcher.fetch_next_data(url))["total_count"]


def split_by_price(base_url: str, name: str, total: int, data_key: str,
                   fetcher: PFBrowser) -> list:
    """
    HTML-independent splitting: recursively bisect the price range until each
    bracket holds <= MAX_LISTINGS. Relies only on __NEXT_DATA__ counts, so it
    survives PropertyFinder redesigning their page markup.
    Returns [] if price filtering doesn't work (caller falls back further).
    """
    # Sanity check: a filter that excludes nothing means pf/pt are ignored.
    probe = fetch_count(build_price_url(base_url, 0, 1), fetcher)
    if probe >= total:
        safe_print("      price-filter probe ineffective -- pf/pt params not honored")
        return []

    results = []

    def bisect(lo, hi, count, depth):
        indent = "      " + "  " * depth
        label = f"{name}/price {lo}-{hi if hi is not None else 'max'}"
        if count <= MAX_LISTINGS or depth >= 12 or (hi is not None and hi - lo < 2):
            safe_print(f"{indent}{label}: {count} - OK")
            results.append({"name": label, "url": build_price_url(base_url, lo, hi),
                            "count": count, "data_key": data_key})
            return
        # Open-ended top bracket: pick a pivot by doubling; else midpoint.
        mid = (lo + hi) // 2 if hi is not None else max(lo * 2, 1000)
        lo_url = build_price_url(base_url, lo, mid)
        lo_count = fetch_count(lo_url, fetcher)
        hi_count = count - lo_count
        safe_print(f"{indent}{label}: {count} -> [{lo}-{mid}]={lo_count}, [{mid+1}-...]={hi_count}")
        bisect(lo, mid, lo_count, depth + 1)
        bisect(mid + 1, hi, hi_count, depth + 1)

    bisect(0, None, total, 0)
    covered = sum(r["count"] for r in results)
    safe_print(f"      price split covered {covered}/{total}")
    return results if covered >= total * 0.8 else []


def discover_and_split(category: dict, fetcher: PFBrowser) -> list:
    base_url = category["url"]
    data_key = category["data_key"]
    name = category["name"]

    print(f"\n  Discovering: {name}")

    next_data, html = fetcher.navigate(base_url, want_html=True)
    meta = get_meta(next_data)
    total = meta["total_count"]
    category["site_total"] = total   # ground truth from the site, for the final sanity gate

    if data_key != "listings":
        print(f"    {name}: {total} records (non-listing, no split)")
        return [{"name": name, "url": base_url, "count": total, "data_key": data_key}]

    if total == 0:
        print(f"    {name}: no listings found")
        return []

    if total <= MAX_LISTINGS:
        print(f"    {name}: {total} listings - fits in single URL")
        return [{"name": name, "url": base_url, "count": total, "data_key": data_key}]

    print(f"    {name}: {total} listings - splitting...")

    sub_links = discover_subcategory_links(html)
    print(f"    Found {len(sub_links)} sub-links")

    results = []
    for sub in sub_links:
        drill_level(fetcher, name, sub, data_key, results, level=0)

    total_split = sum(u["count"] for u in results)
    print(f"    Split into {len(results)} URLs, sum: {total_split}")

    # Fallback 1: HTML sub-links vanished or cover too little (site redesign)
    # -> split by price range instead (relies only on __NEXT_DATA__ counts).
    if total_split < total * 0.8:
        print(f"    WARNING: sub-link split covers {total_split}/{total} -- "
              f"falling back to price-range splitting")
        price_results = split_by_price(base_url, name, total, data_key, fetcher)
        if price_results:
            return price_results

        # Fallback 2: never scrape zero. Take the base URL's first 50 pages
        # (1,250 listings) rather than losing the whole category.
        print(f"    WARNING: price split also failed -- scraping base URL "
              f"(max {MAX_LISTINGS} of {total} listings)")
        return [{"name": name, "url": base_url, "count": min(total, MAX_LISTINGS),
                 "data_key": data_key}]

    return results


def fetch_price_trends(share_url: str, fetcher: PFBrowser) -> dict:
    """Fetch price trends data from a listing detail page."""
    try:
        next_data, _ = fetcher.navigate(share_url)
        if not next_data:
            return {}

        page_props = next_data.get("props", {}).get("pageProps", {})
        price_trends = page_props.get("priceTrendsData", {})

        # Extract key trends data
        trends_summary = {
            "has_trends": bool(price_trends),
            "axis_label": price_trends.get("axisLabel", ""),
            "community_name": price_trends.get("communityName", ""),
            "tower_name": price_trends.get("towerName", ""),
        }

        # Add latest prices from different timeframes
        graph = price_trends.get("graph", {})
        for timeframe in ["1Y", "2Y", "5Y"]:
            if timeframe in graph and graph[timeframe]:
                latest = graph[timeframe][-1]  # Get most recent data point
                trends_summary[f"latest_{timeframe.lower()}_community_price"] = latest.get("communityPrice", "")
                trends_summary[f"latest_{timeframe.lower()}_tower_price"] = latest.get("towerPrice", "")
                trends_summary[f"latest_{timeframe.lower()}_date"] = latest.get("date", "")

        return trends_summary

    except FetchError as e:
        safe_print(f"    Price trends fetch error: {e}")
        return {}


def scrape_url(url_info: dict, fetcher: PFBrowser) -> tuple:
    """
    Paginate through all pages of a single URL.
    Returns (records, error): error is None when every page loaded, else the
    reason pagination stopped early (the category is then incomplete).
    """
    base_url = url_info["url"]
    data_key = url_info["data_key"]
    name = url_info["name"]
    all_records = []

    page = 1
    while page <= MAX_PAGES:
        url = build_page_url(base_url, page)
        try:
            next_data = fetcher.fetch_next_data(url)
        except FetchError as exc:
            safe_print(f"    {name} p{page} error: {exc} -- retrying once")
            try:
                next_data = fetcher.navigate(url)[0]
            except FetchError as exc2:
                safe_print(f"    {name} p{page} error: {exc2}")
                return all_records, f"{name} p{page}: {exc2}"

        if not next_data and page == 1:
            safe_print(f"    {name} p{page}: WARNING - __NEXT_DATA__ not found in page HTML. "
                       f"Site may have changed structure or blocked the request.")
        records = get_listings_from_page(next_data, data_key)

        if not records:
            if page == 1 and next_data:
                safe_print(f"    {name} p{page}: WARNING - __NEXT_DATA__ found but no '{data_key}' "
                           f"at props.pageProps.searchResult. Path may have changed.")
            break

        # Add price trends data to each record (only for listings, not projects/agents)
        # NOTE: Price trends collection is disabled by default due to performance impact
        # To enable, set ENABLE_PRICE_TRENDS = True at the top of the file
        if data_key == "listings" and ENABLE_PRICE_TRENDS:
            for record in records:
                if isinstance(record, dict):
                    # Real API: url is a top-level field. Old nested API used property.share_url.
                    share_url = record.get("url") or record.get("share_url") or (record.get("property") or {}).get("share_url", "")
                    if share_url:
                        trends = fetch_price_trends(share_url, fetcher)
                        if trends:
                            record["price_trends"] = trends

        all_records.extend(records)
        safe_print(f"    {name} p{page}: +{len(records)} ({len(all_records)})")

        if len(records) < get_meta(next_data)["per_page"]:   # 25 listings, 20 agents
            break

        page += 1

    return all_records, None


def scrape_category(plan: dict, fetcher: PFBrowser) -> tuple:
    """Scrape all URLs for a category. Returns (cat_name, records_list, errors)."""
    category = plan["category"]
    urls = plan["urls"]
    cat_name = category["name"]
    all_records = []
    seen_ids = set()
    errors = []

    safe_print(f"\n[{cat_name.upper()}] -- {len(urls)} URLs")

    for url_info in urls:
        records, error = scrape_url(url_info, fetcher)
        if error:
            safe_print(f"    FAILED {url_info['name']}: {error}")
            errors.append(error)

        for rec in records:
            # Skip non-listing records like project_recommendation
            # Real API: listings are flat dicts with no listing_type field.
            # Old API used listing_type == "property" with a nested property sub-object.
            # Support both: skip only if listing_type is explicitly set to something else.
            if isinstance(rec, dict) and rec.get("listing_type") not in ["property", None]:
                continue

            rec_id = None
            if isinstance(rec, dict):
                # Real API: id is a top-level field. Old API: nested under property.id.
                rec_id = rec.get("id") or (rec.get("property") or {}).get("id")
            if rec_id and rec_id not in seen_ids:
                seen_ids.add(rec_id)
                all_records.append(rec)
            elif not rec_id:
                all_records.append(rec)

    return cat_name, all_records, errors


def category_failure(records: list, errors: list):
    """Why a scraped category must not be trusted downstream, or None if complete."""
    if errors:
        return f"{len(errors)} URL(s) failed: {errors[0]}"
    if not records:
        return "returned 0 records"
    return None


def run_scrape(fetcher: PFBrowser, scrape_start: str, summary: dict, failures: dict):
    """
    Discover + scrape every category; write each COMPLETE category to
    data/raw/<category>.json and record its count in `summary`. Failed
    categories go into `failures` and get no raw file, so a partial scrape is
    never cleaned and diffed as "removed". Both dicts are filled in place so
    they stay accurate when a WafBlockedError aborts the run midway.
    """
    # Phase 1: Discover all URLs (sequential -- each level depends on previous)
    all_url_plans = []
    for category in CATEGORIES:
        try:
            urls = discover_and_split(category, fetcher)
        except FetchError as exc:
            safe_print(f"    ERROR: discovery failed for {category['name']}: {exc}")
            failures[category["name"]] = f"discovery failed: {exc}"
            urls = []
        all_url_plans.append({"category": category, "urls": urls})

    total_urls = sum(len(p["urls"]) for p in all_url_plans)
    total_expected = sum(sum(u["count"] for u in p["urls"]) for p in all_url_plans)
    print(f"\n{'='*60}")
    print(f"Discovery: {total_urls} URLs, ~{total_expected} expected listings")
    print(f"{'='*60}")

    # Save discovery manifest for validation
    discovery_manifest = {
        "discovered_at": scrape_start,
        "categories": len(CATEGORIES),
        "urls_by_category": {}
    }
    for plan in all_url_plans:
        cat_name = plan["category"]["name"]
        discovery_manifest["urls_by_category"][cat_name] = {
            "urls": [
                {"name": u["name"], "url": u["url"], "expected_count": u["count"]}
                for u in plan["urls"]
            ],
            "total_expected": sum(u["count"] for u in plan["urls"])
        }

    discovery_path = os.path.join(RAW_DIR, "discovery_manifest.json")
    with open(discovery_path, "w", encoding="utf-8") as f:
        json.dump(discovery_manifest, f, indent=2, ensure_ascii=False)
    print(f"Discovery manifest saved -> {discovery_path}")

    # Phase 2: Scrape all categories (sequential -- one shared browser page)
    for plan in all_url_plans:
        cat_name = plan["category"]["name"]
        if cat_name in failures:
            safe_print(f"\n[{cat_name.upper()}] -- skipped ({failures[cat_name]})")
            continue
        cat_name, records, errors = scrape_category(plan, fetcher)
        failure = category_failure(records, errors)
        if failure:
            failures[cat_name] = failure
            safe_print(f"  {cat_name}: INCOMPLETE ({len(records)} records, {failure}) -- raw file not written")
            continue

        out_path = os.path.join(RAW_DIR, f"{cat_name}.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(records, f, ensure_ascii=False)
        summary[cat_name] = len(records)
        safe_print(f"  {cat_name}: {len(records)} unique records -> {out_path}")


def main():
    scrape_start = datetime.now(timezone.utc).isoformat()
    os.makedirs(RAW_DIR, exist_ok=True)

    print(f"Starting scrape -- {len(CATEGORIES)} categories")
    print(f"Config: 1 Chromium browser/context (Playwright), "
          f"{REQUEST_DELAY_MIN}-{REQUEST_DELAY_MAX}s delay between requests")
    print(f"Max {MAX_PAGES} pages/URL, {PER_PAGE}/page, {MAX_LISTINGS} max/URL")

    failures = {}     # category -> reason; any entry fails the run
    summary = {}      # category -> records written to data/raw/
    blocked = False
    with sync_playwright() as playwright:
        fetcher = None
        try:
            fetcher = PFBrowser(playwright)
            run_scrape(fetcher, scrape_start, summary, failures)
        except WafBlockedError as exc:
            blocked = True
            print(f"\nERROR: {exc}")
            for category in CATEGORIES:
                if category["name"] not in summary:
                    failures.setdefault(category["name"], f"not scraped: {exc}")
        finally:
            if fetcher is not None:
                fetcher.close()

    manifest = {
        "scraped_at": scrape_start,
        "categories": len(CATEGORIES),
        "counts": summary,
        "total": sum(summary.values()),
        "failed_categories": failures,   # {} when every category is complete
    }
    with open(os.path.join(RAW_DIR, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)

    # VALIDATION PHASE: Compare actual vs expected
    discovery_path = os.path.join(RAW_DIR, "discovery_manifest.json")
    if not blocked:   # a blocked run may stop before this run's discovery manifest exists
        print(f"\n{'='*60}")
        print("VALIDATION: Actual vs Expected Counts")
        print(f"{'='*60}")

        validation_alerts = []
        with open(discovery_path, "r", encoding="utf-8") as f:
            discovery = json.load(f)

        for cat_name, expected_data in discovery["urls_by_category"].items():
            expected = expected_data["total_expected"]
            actual = summary.get(cat_name, 0)

            diff = actual - expected
            pct_diff = (diff / expected * 100) if expected > 0 else 0

            status = "✅ OK"
            if abs(pct_diff) > 10:
                status = "⚠️  MISMATCH"
                validation_alerts.append({
                    "category": cat_name,
                    "expected": expected,
                    "actual": actual,
                    "diff": diff,
                    "pct_diff": pct_diff
                })

            print(f"  {cat_name}: {actual:,} / {expected:,} ({pct_diff:+.1f}%) {status}")

        if validation_alerts:
            print(f"\n⚠️  VALIDATION ALERTS DETECTED:")
            for alert in validation_alerts:
                print(f"    {alert['category']}: expected {alert['expected']}, got {alert['actual']} ({alert['pct_diff']:+.1f}% off)")
            print("\nInvestigate: Check if website counts changed, or deduplication bug.")

            # Save validation report
            validation_report = {
                "validated_at": datetime.now(timezone.utc).isoformat(),
                "alerts": validation_alerts,
                "discovery_manifest": discovery_path
            }
            report_path = os.path.join(RAW_DIR, "validation_report.json")
            with open(report_path, "w", encoding="utf-8") as f:
                json.dump(validation_report, f, indent=2, ensure_ascii=False)
            print(f"Validation report saved -> {report_path}")
        else:
            print("\n✅ All categories within expected range (±10%)")

    print(f"\nDone. {manifest['total']} total records in {len(CATEGORIES)} categories.")

    # ── Per-category gate ────────────────────────────────────────────────────
    # A category that failed or came back empty has no raw file; the run must
    # stop here so cleaner/comparator never diff it as "all listings removed".
    if failures:
        print(f"\nERROR: {len(failures)} of {len(CATEGORIES)} categories incomplete -- failing the run:")
        for cat_name, reason in failures.items():
            print(f"    {cat_name}: {reason}")
        sys.exit(1)

    # ── Hard sanity gate ─────────────────────────────────────────────────────
    # Compare what we scraped against the totals the SITE itself reported on
    # each category page (ground truth, independent of how splitting went).
    # A silent 484-of-25,000 day must fail the run, not commit as healthy.
    site_total = sum(c.get("site_total", 0) for c in CATEGORIES if c["data_key"] == "listings")
    scraped_total = sum(summary.get(c["name"], 0) for c in CATEGORIES if c["data_key"] == "listings")
    if scraped_total == 0:
        print("\nERROR: scraped 0 listings. The site returned no listing data "
              "(site-reported total: {:,}); a 0 here means requests were "
              "refused, e.g. the AWS WAF bot check -- failing the run.".format(site_total))
        sys.exit(1)
    if site_total > 0 and scraped_total < site_total * 0.6:
        print(f"\nERROR: scraped only {scraped_total:,} of {site_total:,} listings "
              f"the site reports ({scraped_total/site_total*100:.0f}%). "
              f"Discovery/splitting is likely broken -- failing the run.")
        sys.exit(1)


if __name__ == "__main__":
    main()

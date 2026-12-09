"""Playwright-based scrapers for JavaScript-heavy state portals.

Karnataka (KPPP), Telangana, Andhra Pradesh, Gujarat (nProcure) and Bihar
(eProc2) do not run GePNIC. Their tender lists are rendered by JavaScript, so
we drive headless Chromium, then read tenders from two places:

1. Any JSON responses the page loads that look like tender lists (most
   reliable, as it survives visual redesigns).
2. The rendered HTML tables, through the shared header-based table parser.

Each portal has a small subclass with its start URLs and the menu links to
click. All of these can be overridden in ``portals.yaml`` without code changes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from typing import Any, Optional

from ..http import PortalGate, detect_gate
from ..models import RawTender
from .base import BaseScraper
from .parsing import parse_listing_table

log = logging.getLogger(__name__)


class BrowserPool:
    """One shared Chromium instance for all browser scrapers in a run."""

    def __init__(self, concurrency: int = 2):
        self._pw = None
        self._browser = None
        self._lock = asyncio.Lock()
        self.semaphore = asyncio.Semaphore(max(1, concurrency))
        self.unavailable_reason: Optional[str] = None

    async def browser(self):
        async with self._lock:
            if self._browser is not None or self.unavailable_reason:
                return self._browser
            try:
                from playwright.async_api import async_playwright
            except ImportError:
                self.unavailable_reason = "playwright is not installed (pip install playwright && playwright install chromium)"
                return None
            try:
                self._pw = await async_playwright().start()
                executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None
                self._browser = await self._pw.chromium.launch(
                    headless=True,
                    executable_path=executable,
                    args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
                )
            except Exception as exc:  # noqa: BLE001
                self.unavailable_reason = f"could not launch Chromium: {exc}"[:300]
                return None
            return self._browser

    async def close(self) -> None:
        if self._browser is not None:
            await self._browser.close()
        if self._pw is not None:
            await self._pw.stop()
        self._browser = self._pw = None


# Keys used to recognise tender records inside captured JSON.
JSON_KEYS = {
    "title": ("tendertitle", "title", "nameofwork", "workname", "tendername", "subject", "description", "itemdescription", "workdescription"),
    "ref": ("tenderrefno", "tenderreferenceno", "referenceno", "refno", "tendernumber", "tenderno", "nitno", "bidnumber", "tenderid", "id"),
    "org": ("departmentname", "department", "deptname", "organisation", "organization", "orgname", "officename", "entityname", "procuringentity"),
    "closing": ("bidsubmissionenddate", "submissionenddate", "closingdate", "bidenddate", "lastdate", "enddate", "duedate", "bidclosingdate"),
    "published": ("publisheddate", "publishdate", "startdate", "bidstartdate", "createddate"),
    "value": ("estimatedvalue", "estimatedcost", "tendervalue", "ecv", "estimatedcontractvalue", "value"),
    "emd": ("emdamount", "emd"),
    "url": ("url", "link", "detailurl"),
}


def _norm_key(k: str) -> str:
    return re.sub(r"[^a-z0-9]", "", k.lower())


def _pick(record: dict[str, Any], field: str) -> str:
    normed = {_norm_key(k): v for k, v in record.items() if isinstance(k, str)}
    for cand in JSON_KEYS[field]:
        v = normed.get(cand)
        if v not in (None, "", [], {}):
            return str(v)[:500] if not isinstance(v, (dict, list)) else ""
    for cand in JSON_KEYS[field]:
        for k, v in normed.items():
            if cand in k and v not in (None, "", [], {}) and not isinstance(v, (dict, list)):
                return str(v)[:500]
    return ""


def extract_json_tenders(payload: Any, min_items: int = 2) -> list[dict[str, str]]:
    """Find lists of tender-like dicts anywhere in a JSON payload."""
    found: list[dict[str, str]] = []

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 6:
            return
        if isinstance(node, list):
            dicts = [x for x in node if isinstance(x, dict)]
            if len(dicts) >= min_items:
                mapped = []
                for d in dicts:
                    title = _pick(d, "title")
                    if title and len(title) >= 6:
                        mapped.append({f: _pick(d, f) for f in JSON_KEYS} | {"title": title})
                if len(mapped) >= max(1, len(dicts) // 2):
                    found.extend(mapped)
                    return
            for x in node[:200]:
                walk(x, depth + 1)
        elif isinstance(node, dict):
            for v in node.values():
                walk(v, depth + 1)

    walk(payload)
    return found


class BrowserScraper(BaseScraper):
    kind = "browser"
    pool: Optional[BrowserPool] = None  # set by the registry before running

    # Subclasses override these defaults; portals.yaml options override both.
    default_start_urls: list[str] = []
    default_click_texts: list[str] = ["Active Tenders", "Latest Tenders", "Current Tenders", "Tenders"]
    default_json_url_pattern: str = r"tender|bid|search|list"
    default_next_texts: list[str] = ["Next", "›", "»", ">"]

    @property
    def start_urls(self) -> list[str]:
        return self.portal.options.get("start_urls") or self.default_start_urls or [self.portal.base_url]

    async def scrape(self) -> list[RawTender]:
        if self.pool is None:
            raise PortalGate("disabled", "Browser scraping is disabled (PLAYWRIGHT_ENABLED=false)")
        browser = await self.pool.browser()
        if browser is None:
            raise PortalGate("disabled", f"Browser unavailable: {self.pool.unavailable_reason}")
        async with self.pool.semaphore:
            context = await browser.new_context(
                ignore_https_errors=True,
                user_agent=self.settings.user_agent,
                locale="en-IN",
                timezone_id="Asia/Kolkata",
                viewport={"width": 1366, "height": 900},
            )
            try:
                return await self._scrape_with_context(context)
            finally:
                await context.close()

    async def _scrape_with_context(self, context) -> list[RawTender]:
        json_records: list[dict[str, str]] = []
        pattern = re.compile(self.portal.options.get("json_url_pattern", self.default_json_url_pattern), re.I)

        async def on_response(response) -> None:
            try:
                ctype = response.headers.get("content-type", "")
                if "json" not in ctype or not pattern.search(response.url):
                    return
                body = await response.text()
                if len(body) > 8_000_000:
                    return
                json_records.extend(extract_json_tenders(json.loads(body)))
            except Exception:  # noqa: BLE001 - captured responses are best effort
                return

        page = await context.new_page()
        page.on("response", lambda r: asyncio.ensure_future(on_response(r)))
        page.set_default_timeout(self.settings.request_timeout * 1000)

        html_rows_total = 0
        last_gate: Optional[tuple[str, str]] = None
        for url in self.start_urls:
            try:
                await page.goto(url, wait_until="domcontentloaded")
                await self._settle(page)
            except Exception as exc:  # noqa: BLE001
                self.notes.append(f"could not open {url}: {exc.__class__.__name__}")
                continue
            await self.navigate(page)
            for page_no in range(self.max_pages):
                html = await page.content()
                rows = parse_listing_table(html, page.url, self.portal.options.get("table_selector"))
                gate = detect_gate(html, has_results=bool(rows) or bool(json_records))
                if gate:
                    last_gate = gate
                    break
                for row in rows:
                    self.partial_results.append(
                        self.make_tender(
                            title=row.title,
                            tender_ref_no=row.ref_no or row.cells.get("ref", ""),
                            tender_id=row.tender_id,
                            organisation=row.organisation,
                            published_date=row.published,
                            closing_date=row.closing,
                            opening_date=row.opening,
                            url=row.link or page.url,
                            search_url=self.start_urls[0],
                            extra={"estimated_value": row.cells.get("value", "")} if row.cells.get("value") else {},
                        )
                    )
                html_rows_total += len(rows)
                if not await self._click_next(page):
                    break
            await asyncio.sleep(1.0)

        await asyncio.sleep(1.0)  # let pending response handlers finish
        for rec in json_records:
            self.partial_results.append(
                self.make_tender(
                    title=rec["title"],
                    tender_ref_no=rec.get("ref", ""),
                    organisation=rec.get("org", ""),
                    published_date=rec.get("published", ""),
                    closing_date=rec.get("closing", ""),
                    url=rec.get("url", "") if rec.get("url", "").startswith("http") else "",
                    search_url=self.start_urls[0],
                    extra={k: v for k, v in (("estimated_value", rec.get("value")), ("emd", rec.get("emd"))) if v},
                )
            )
        if not self.partial_results and last_gate:
            raise PortalGate(*last_gate)
        return self._dedupe(self.partial_results)

    async def _settle(self, page) -> None:
        try:
            await page.wait_for_load_state("networkidle", timeout=20_000)
        except Exception:  # noqa: BLE001
            pass

    async def navigate(self, page) -> None:
        """Click through menus to reach the tender list. Override per portal if needed."""
        for text in self.portal.options.get("click_texts", self.default_click_texts):
            try:
                locator = page.get_by_role("link", name=re.compile(re.escape(text), re.I)).first
                if await locator.count() == 0:
                    locator = page.get_by_text(text, exact=False).first
                if await locator.count() == 0:
                    continue
                await locator.click(timeout=8_000)
                await self._settle(page)
                return
            except Exception:  # noqa: BLE001 - try the next candidate
                continue

    async def _click_next(self, page) -> bool:
        for text in self.portal.options.get("next_texts", self.default_next_texts):
            try:
                loc = page.get_by_role("link", name=text, exact=True)
                if await loc.count() == 0:
                    loc = page.get_by_role("button", name=text, exact=True)
                if await loc.count() == 0:
                    continue
                target = loc.first
                if await target.is_disabled():
                    return False
                before = await page.content()
                await target.click(timeout=8_000)
                await self._settle(page)
                return (await page.content()) != before
            except Exception:  # noqa: BLE001
                continue
        return False

    @staticmethod
    def _dedupe(items: list[RawTender]) -> list[RawTender]:
        seen: set[tuple[str, str]] = set()
        out = []
        for t in items:
            key = (t.tender_ref_no, t.title.lower()[:80])
            if key in seen:
                continue
            seen.add(key)
            out.append(t)
        return out


class KarnatakaKPPPScraper(BrowserScraper):
    """kppp.karnataka.gov.in: Angular app; tender search results arrive as JSON."""

    kind = "kppp"
    default_start_urls = ["https://kppp.karnataka.gov.in/#/portal/search-tender/live"]
    default_click_texts = ["Search Tenders", "Live Tenders", "Tenders"]
    default_json_url_pattern = r"tender|search|portal-service"

    async def navigate(self, page) -> None:
        await super().navigate(page)
        # The live-tender search needs a category; try each and submit.
        for category in self.portal.options.get("categories", ["SERVICES", "GOODS"]):
            try:
                select = page.locator("select").first
                if await select.count():
                    await select.select_option(label=re.compile(category, re.I))
                button = page.get_by_role("button", name=re.compile("search", re.I)).first
                if await button.count():
                    await button.click(timeout=8_000)
                    await self._settle(page)
            except Exception:  # noqa: BLE001
                continue


class TelanganaScraper(BrowserScraper):
    kind = "telangana"
    default_start_urls = ["https://tender.telangana.gov.in/"]
    default_click_texts = ["Current Tenders", "Latest Tenders", "Active Tenders", "Tenders"]


class AndhraPradeshScraper(BrowserScraper):
    kind = "andhra"
    default_start_urls = ["https://tender.apeprocurement.gov.in/"]
    default_click_texts = ["Current Tenders", "Latest Tenders", "Active Tenders", "Tenders"]


class GujaratNProcureScraper(BrowserScraper):
    kind = "nprocure"
    default_start_urls = ["https://tender.nprocure.com/"]
    default_click_texts = ["Active Tenders", "Latest Tenders", "Tender List", "Tenders"]


class BiharEProcScraper(BrowserScraper):
    kind = "bihar"
    default_start_urls = ["https://eproc2.bihar.gov.in/EPSV2Web/"]
    default_click_texts = ["Active Tenders", "Latest Tenders", "Current Tenders", "Tenders"]

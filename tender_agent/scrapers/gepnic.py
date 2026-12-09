"""Shared scraper for NIC GePNIC portals (``/nicgep/app``) and CPPP.

All ~26 state/UT NIC portals run the same GePNIC software, so one parser
covers them. Two public listings are used, neither of which needs a CAPTCHA:

* ``FrontEndLatestActiveTenders``: newest active tenders, paginated.
* ``FrontEndTendersByOrganisation``: fallback, walks organisations (IT
  departments first) when the latest-tenders page is empty or gated.

GePNIC detail links are tied to the HTTP session, so detail pages for keyword
candidates are fetched in the same session straight after the listing.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..http import PortalGate, detect_gate
from ..models import RawTender
from .base import BaseScraper
from .parsing import (
    ListingRow,
    find_next_link,
    parse_detail_pairs,
    parse_listing_table,
    soupify,
    summarise_detail,
    text_of,
)

log = logging.getLogger(__name__)

DEFAULT_ORG_PRIORITY = [
    "information technology", "it department", "electronics", "e-governance", "egovernance", "it mission",
    "technology", "informatics", "digital", "data", "innovation", "startup", "ites", "society for", "nic",
    "smart city", "police", "health", "education", "transport", "revenue", "finance",
]


class GePNICScraper(BaseScraper):
    kind = "gepnic"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._detail_count = 0

    @property
    def app_url(self) -> str:
        return f"{self.portal.base_url}/nicgep/app"

    @property
    def latest_url(self) -> str:
        return self.portal.options.get(
            "latest_url", f"{self.app_url}?page=FrontEndLatestActiveTenders&service=page"
        )

    @property
    def by_org_url(self) -> str:
        return self.portal.options.get(
            "by_org_url", f"{self.app_url}?page=FrontEndTendersByOrganisation&service=page"
        )

    @property
    def search_url(self) -> str:
        return f"{self.app_url}?page=FrontEndAdvancedSearch&service=page"

    async def scrape(self) -> list[RawTender]:
        mode = self.portal.options.get("mode", "latest")
        gate: Optional[PortalGate] = None
        if mode in ("latest", "both"):
            try:
                await self._walk_listing(self.latest_url, self.max_pages)
            except PortalGate as exc:
                gate = exc
        if mode == "by_organisation" or mode == "both" or (not self.partial_results and gate is None):
            try:
                await self._walk_organisations()
            except PortalGate as exc:
                gate = gate or exc
        if not self.partial_results and gate is not None:
            raise gate
        if gate is not None:
            self.notes.append(f"partial: {gate.message}")
        return self.partial_results

    async def _walk_listing(self, url: str, max_pages: int, org_hint: str = "") -> int:
        seen_urls: set[str] = set()
        added = 0
        page_no = 0
        next_url: Optional[str] = url
        while next_url and page_no < max_pages and next_url not in seen_urls:
            seen_urls.add(next_url)
            page_no += 1
            resp = await self.fetch(next_url)
            html = resp.text
            rows = parse_listing_table(html, str(resp.url))
            gate = detect_gate(html, has_results=bool(rows))
            if gate:
                raise PortalGate(*gate)
            if not rows:
                break
            added += await self._add_rows(rows, org_hint)
            next_url = find_next_link(html, str(resp.url))
            await asyncio.sleep(float(self.portal.options.get("delay", 0.7)))
        return added

    async def _add_rows(self, rows: list[ListingRow], org_hint: str) -> int:
        detail_budget = self.settings.max_detail_fetches
        count = 0
        for row in rows:
            tender = self.make_tender(
                title=row.title,
                tender_ref_no=row.ref_no,
                tender_id=row.tender_id,
                organisation=row.organisation or org_hint,
                published_date=row.published,
                closing_date=row.closing,
                opening_date=row.opening,
                url=row.link,
                search_url=self.search_url,
            )
            text = f"{tender.title} {tender.organisation}"
            if row.link and self.is_candidate(text) and self._detail_count < detail_budget:
                await self._enrich(tender)
            self.partial_results.append(tender)
            count += 1
        return count

    async def _enrich(self, tender: RawTender) -> None:
        self._detail_count += 1
        try:
            resp = await self.fetch(tender.url)
        except Exception as exc:  # noqa: BLE001 - detail pages are best effort
            log.debug("[%s] detail fetch failed for %s: %s", self.portal.id, tender.url, exc)
            return
        pairs = parse_detail_pairs(resp.text)
        if not pairs:
            return
        summary = summarise_detail(pairs)
        tender.extra.update(summary)
        if summary.get("closing_date") and not tender.closing_date:
            tender.closing_date = summary["closing_date"]
        tender.detail_text = " | ".join(f"{k}: {v}" for k, v in pairs.items() if v)[:4000]
        await asyncio.sleep(float(self.portal.options.get("delay", 0.7)))

    async def _walk_organisations(self) -> None:
        resp = await self.fetch(self.by_org_url)
        html = resp.text
        orgs = self._parse_org_list(html, str(resp.url))
        if not orgs:
            gate = detect_gate(html)
            if gate:
                raise PortalGate(*gate)
            return
        priority = [p.lower() for p in self.portal.options.get("org_priority", DEFAULT_ORG_PRIORITY)]

        def rank(item: tuple[str, str, int]) -> tuple[int, int]:
            name = item[0].lower()
            for i, p in enumerate(priority):
                if p in name:
                    return (i, -item[2])
            return (len(priority), -item[2])

        orgs.sort(key=rank)
        max_orgs = int(self.portal.options.get("max_orgs", 40))
        pages_per_org = int(self.portal.options.get("pages_per_org", 3))
        for name, link, _count in orgs[:max_orgs]:
            await self._walk_listing(link, pages_per_org, org_hint=name)

    @staticmethod
    def _parse_org_list(html: str, base_url: str) -> list[tuple[str, str, int]]:
        soup: BeautifulSoup = soupify(html)
        table = soup.find("table", id="table")
        if table is None:
            return []
        out: list[tuple[str, str, int]] = []
        for tr in table.find_all("tr"):
            cells = tr.find_all("td")
            if len(cells) < 3:
                continue
            a = tr.find("a", href=True)
            if a is None:
                continue
            name = text_of(cells[1])
            count_text = text_of(cells[-1])
            count = int(count_text) if count_text.isdigit() else 0
            out.append((name, urljoin(base_url, a["href"]), count))
        return out


class CPPPScraper(GePNICScraper):
    """Central Public Procurement Portal (eprocure.gov.in/cppp).

    CPPP is a Drupal front-end over the same GePNIC data, with stable detail
    links. Listings are paginated with ``?page=N``.
    """

    kind = "cppp"

    @property
    def search_url(self) -> str:
        return f"{self.portal.base_url}/cppp/advancesearch"

    async def scrape(self) -> list[RawTender]:
        paths = self.portal.options.get("listing_paths", ["/cppp/latestactivetendersnew/cpppdata"])
        gate: Optional[PortalGate] = None
        for path in paths:
            for page in range(0, self.max_pages):
                url = f"{self.portal.base_url}{path}" + (f"?page={page}" if page else "")
                try:
                    resp = await self.fetch(url)
                except PortalGate as exc:
                    gate = exc
                    break
                rows = parse_listing_table(resp.text, str(resp.url))
                g = detect_gate(resp.text, has_results=bool(rows))
                if g:
                    gate = PortalGate(*g)
                    break
                if not rows:
                    break
                await self._add_rows(rows, "")
                await asyncio.sleep(float(self.portal.options.get("delay", 0.7)))
        if not self.partial_results and gate is not None:
            raise gate
        if gate is not None:
            self.notes.append(f"partial: {gate.message}")
        return self.partial_results

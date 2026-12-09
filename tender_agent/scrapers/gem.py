"""GeM (Government e-Marketplace) bids via bidplus.gem.gov.in.

The public "All Bids" page loads results from ``/all-bids-data`` (POST, form
fields ``payload`` (JSON) and a CSRF token taken from the page or cookie). We
run one full-text search per software/AI search term and keep ongoing bids.

GeM changes this endpoint from time to time and often refuses non-Indian IPs.
If the JSON call fails, the scraper falls back to CPPP's GeM mirror listing
(``eprocure.gov.in/cppp/gemtender``), which uses the shared table parser.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Optional

from ..http import PortalGate, detect_gate
from ..keywords import SEARCH_TERMS
from ..models import RawTender
from .base import BaseScraper
from .parsing import parse_listing_table

log = logging.getLogger(__name__)


def _first(value: Any) -> str:
    if isinstance(value, list):
        value = value[0] if value else ""
    return "" if value is None else str(value)


class GeMScraper(BaseScraper):
    kind = "gem"

    @property
    def bidplus(self) -> str:
        return self.portal.options.get("bidplus_url", "https://bidplus.gem.gov.in")

    async def scrape(self) -> list[RawTender]:
        try:
            await self._scrape_bidplus()
        except PortalGate as exc:
            self.notes.append(f"bidplus: {exc.message}")
        except Exception as exc:  # noqa: BLE001
            log.warning("[%s] bidplus API failed: %s", self.portal.id, exc)
            self.notes.append(f"bidplus API failed ({exc.__class__.__name__})")
        if not self.partial_results and self.portal.options.get("cppp_fallback", True):
            await self._scrape_cppp_mirror()
        return self.partial_results

    async def _csrf_token(self) -> str:
        resp = await self.fetch(f"{self.bidplus}/all-bids")
        gate = detect_gate(resp.text, has_results="all-bids" in resp.text)
        if gate:
            raise PortalGate(*gate)
        m = re.search(r'name=["\']csrf_bd_gem_nk["\']\s+value=["\']([^"\']+)', resp.text) or re.search(
            r"csrf_bd_gem_nk['\"]?\s*[:=]\s*['\"]([^'\"]+)", resp.text
        )
        if m:
            return m.group(1)
        for name, value in self.client.cookies.items():
            if "csrf" in name.lower():
                return value
        raise PortalGate("error", "Could not find GeM CSRF token; the All Bids page layout has changed")

    async def _scrape_bidplus(self) -> None:
        token = await self._csrf_token()
        terms = self.portal.options.get("search_terms", SEARCH_TERMS)
        seen: set[str] = set()
        for term in terms:
            for page in range(1, int(self.portal.options.get("pages_per_term", 2)) + 1):
                payload = {
                    "page": page,
                    "param": {"searchBid": term, "searchType": "fullText"},
                    "filter": {
                        "bidStatusType": "ongoing_bids",
                        "byType": "all",
                        "highBidValue": "",
                        "byEndDate": {"from": "", "to": ""},
                        "sort": "Bid-End-Date-Latest",
                    },
                }
                resp = await self.fetch(
                    f"{self.bidplus}/all-bids-data",
                    method="POST",
                    data={"payload": json.dumps(payload), "csrf_bd_gem_nk": token},
                    headers={"X-Requested-With": "XMLHttpRequest", "Referer": f"{self.bidplus}/all-bids"},
                )
                try:
                    data = resp.json()
                except ValueError:
                    raise PortalGate("blocked", "GeM returned HTML instead of JSON (bot protection or session issue)")
                docs = self._docs(data)
                if not docs:
                    break
                for doc in docs:
                    tender = self._doc_to_tender(doc)
                    if tender and tender.tender_ref_no not in seen:
                        seen.add(tender.tender_ref_no)
                        self.partial_results.append(tender)
                await asyncio.sleep(float(self.portal.options.get("delay", 1.0)))

    @staticmethod
    def _docs(data: Any) -> list[dict]:
        node = data
        for key in ("response", "response", "docs"):
            if isinstance(node, dict) and key in node:
                node = node[key]
        return node if isinstance(node, list) else []

    def _doc_to_tender(self, doc: dict) -> Optional[RawTender]:
        bid_no = _first(doc.get("b_bid_number") or doc.get("bid_number"))
        title = _first(doc.get("b_category_name") or doc.get("bd_category_name") or doc.get("b_bid_title"))
        if not bid_no or not title:
            return None
        bid_id = _first(doc.get("b_id") or doc.get("id"))
        ministry = _first(doc.get("ba_official_details_minName"))
        dept = _first(doc.get("ba_official_details_deptName"))
        org = " / ".join(x for x in (ministry, dept) if x)
        extra = {
            "quantity": _first(doc.get("b_total_quantity")),
            "bid_type": _first(doc.get("b_bid_type")),
        }
        return self.make_tender(
            title=title,
            tender_ref_no=bid_no,
            tender_id=bid_no,
            organisation=org,
            published_date=_first(doc.get("final_start_date_sort") or doc.get("b_start_date")),
            closing_date=_first(doc.get("final_end_date_sort") or doc.get("b_end_date")),
            url=f"{self.bidplus}/showbidDocument/{bid_id}" if bid_id else f"{self.bidplus}/all-bids",
            search_url=f"{self.bidplus}/all-bids",
            extra={k: v for k, v in extra.items() if v},
        )

    async def _scrape_cppp_mirror(self) -> None:
        base = self.portal.options.get("cppp_mirror_url", "https://eprocure.gov.in/cppp/gemtender")
        for page in range(0, self.max_pages):
            url = base + (f"?page={page}" if page else "")
            try:
                resp = await self.fetch(url)
            except PortalGate as exc:
                self.notes.append(f"CPPP GeM mirror: {exc.message}")
                return
            rows = parse_listing_table(resp.text, str(resp.url))
            if not rows:
                gate = detect_gate(resp.text)
                if gate:
                    self.notes.append(f"CPPP GeM mirror: {gate[1]}")
                return
            for row in rows:
                self.partial_results.append(
                    self.make_tender(
                        title=row.title,
                        tender_ref_no=row.ref_no or row.tender_id,
                        tender_id=row.tender_id,
                        organisation=row.organisation,
                        published_date=row.published,
                        closing_date=row.closing,
                        url=row.link,
                        search_url=f"{self.bidplus}/all-bids",
                    )
                )
            await asyncio.sleep(0.7)
        if self.partial_results:
            self.notes.append("used CPPP GeM mirror")

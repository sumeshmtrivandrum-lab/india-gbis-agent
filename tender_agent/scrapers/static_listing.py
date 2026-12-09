"""Scraper for plain HTML "Tenders" pages, used for state IT nodal corporations
(Keltron, KSIDC, ELCOT, Keonics, MahaIT, Webel, GIL, UPDESCO, RISL).

These sites list tenders either as a table or as a list of links to PDF
notices. We try the table parser first, then fall back to collecting tender-
looking links. Each portal entry in ``portals.yaml`` lists one or more URLs.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from urllib.parse import urljoin, urlparse

from ..http import PortalGate, detect_gate
from ..models import RawTender
from .base import BaseScraper
from .parsing import DATE_RE, parse_listing_table, soupify, text_of

TENDERISH = re.compile(
    r"tender|rfp|rfq|eoi|expression of interest|request for proposal|nit\b|notice inviting|bid|quotation|empanelment|corrigendum",
    re.I,
)
SKIP_LINK = re.compile(r"archive|login|register|privacy|disclaimer|sitemap|contact|feedback|facebook|twitter|youtube", re.I)
REF_RE = re.compile(
    r"\b(?:(?:tender|rfp|nit|eoi|ref(?:erence)?|bid)\s*(?:no\.?|number|id)\s*[:.]?\s*)([A-Z0-9][A-Z0-9/\-_.()]{3,60})",
    re.I,
)


class StaticListingScraper(BaseScraper):
    kind = "static"

    async def scrape(self) -> list[RawTender]:
        urls = self.portal.options.get("urls") or [self.portal.base_url]
        failures: list[str] = []
        for url in urls:
            try:
                resp = await self.fetch(url)
            except PortalGate as exc:
                failures.append(f"{url}: {exc.message}")
                continue
            html = resp.text
            found = self._from_table(html, str(resp.url)) or self._from_links(html, str(resp.url))
            if not found:
                gate = detect_gate(html)
                if gate:
                    failures.append(f"{url}: {gate[1]}")
            self.partial_results.extend(found)
            await asyncio.sleep(0.5)
        if not self.partial_results and failures:
            raise PortalGate("error", " | ".join(failures)[:400])
        if failures:
            self.notes.append(f"{len(failures)} URL(s) failed")
        return self._dedupe(self.partial_results)

    def _from_table(self, html: str, base: str) -> list[RawTender]:
        out = []
        for row in parse_listing_table(html, base, self.portal.options.get("table_selector")):
            if not TENDERISH.search(row.title) and len(row.title) < 25:
                continue
            ref = row.ref_no or self._ref_from_text(" ".join(row.raw_cells))
            dates = DATE_RE.findall(" ".join(row.raw_cells))
            out.append(
                self.make_tender(
                    title=row.title,
                    tender_ref_no=ref,
                    organisation=row.organisation or self.portal.name,
                    published_date=row.published,
                    closing_date=row.closing or (dates[-1] if dates else ""),
                    url=row.link or base,
                    search_url=base,
                )
            )
        return out

    def _from_links(self, html: str, base: str) -> list[RawTender]:
        soup = soupify(html)
        for tag in soup(["header", "nav", "footer", "script", "style"]):
            tag.decompose()
        host = urlparse(base).netloc
        out = []
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if href.startswith(("javascript", "mailto", "#")):
                continue
            label = text_of(a)
            context = text_of(a.find_parent(["li", "tr", "p", "div"])) or label
            if len(label) < 12 and len(context) < 25:
                continue
            title = label if len(label) >= 12 else context[:300]
            full = urljoin(base, href)
            is_doc = full.lower().endswith((".pdf", ".doc", ".docx", ".zip"))
            if SKIP_LINK.search(title) and not is_doc:
                continue
            if not (TENDERISH.search(title) or TENDERISH.search(full) or (is_doc and TENDERISH.search(context))):
                continue
            if urlparse(full).netloc not in (host, "") and not is_doc:
                continue
            dates = DATE_RE.findall(context)
            out.append(
                self.make_tender(
                    title=title,
                    tender_ref_no=self._ref_from_text(context) or self._hash_ref(full, title),
                    organisation=self.portal.name,
                    closing_date=dates[-1] if dates else "",
                    url=full,
                    search_url=base,
                    detail_text=context[:1500] if context != title else "",
                )
            )
        return out

    @staticmethod
    def _ref_from_text(text: str) -> str:
        m = REF_RE.search(text or "")
        return m.group(1).strip(" .,;") if m else ""

    @staticmethod
    def _hash_ref(url: str, title: str) -> str:
        return "H-" + hashlib.sha1(f"{url}|{title.lower()}".encode()).hexdigest()[:16]

    @staticmethod
    def _dedupe(items: list[RawTender]) -> list[RawTender]:
        seen: set[str] = set()
        out = []
        for t in items:
            if t.tender_ref_no in seen:
                continue
            seen.add(t.tender_ref_no)
            out.append(t)
        return out

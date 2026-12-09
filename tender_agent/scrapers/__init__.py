"""Scraper registry and concurrent runner."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Iterable, Optional

import yaml

from ..config import Settings
from ..models import PortalConfig, PortalStatus, RawTender
from .base import BaseScraper, CandidateFn
from .browser import (
    AndhraPradeshScraper,
    BiharEProcScraper,
    BrowserPool,
    BrowserScraper,
    GujaratNProcureScraper,
    KarnatakaKPPPScraper,
    TelanganaScraper,
)
from .gem import GeMScraper
from .gepnic import CPPPScraper, GePNICScraper
from .static_listing import StaticListingScraper

log = logging.getLogger(__name__)

SCRAPERS: dict[str, type[BaseScraper]] = {
    "gepnic": GePNICScraper,
    "cppp": CPPPScraper,
    "gem": GeMScraper,
    "static": StaticListingScraper,
    "browser": BrowserScraper,
    "kppp": KarnatakaKPPPScraper,
    "telangana": TelanganaScraper,
    "andhra": AndhraPradeshScraper,
    "nprocure": GujaratNProcureScraper,
    "bihar": BiharEProcScraper,
}


def load_portals(path: Path, only: Optional[Iterable[str]] = None) -> list[PortalConfig]:
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    entries = data.get("portals", data) if isinstance(data, dict) else data
    portals = [PortalConfig.from_dict(e) for e in entries]
    ids = [p.id for p in portals]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f"Duplicate portal ids in {path}: {', '.join(sorted(dupes))}")
    unknown = {p.kind for p in portals} - set(SCRAPERS)
    if unknown:
        raise ValueError(f"Unknown scraper kind(s) in {path}: {', '.join(sorted(unknown))}")
    if only:
        wanted = set(only)
        portals = [p for p in portals if p.id in wanted]
        missing = wanted - {p.id for p in portals}
        if missing:
            raise ValueError(f"Unknown portal id(s): {', '.join(sorted(missing))}")
    return portals


async def run_all(
    portals: list[PortalConfig], settings: Settings, is_candidate: CandidateFn
) -> tuple[list[RawTender], list[PortalStatus]]:
    """Scrape all enabled portals concurrently and return tenders plus a health report."""
    sem = asyncio.Semaphore(max(1, settings.scrape_concurrency))
    pool = BrowserPool(settings.browser_concurrency) if settings.playwright_enabled else None

    async def run_one(portal: PortalConfig) -> tuple[list[RawTender], PortalStatus]:
        if not portal.enabled:
            return [], PortalStatus(portal.id, portal.name, portal.state, "disabled", message="disabled in portals.yaml")
        cls = SCRAPERS[portal.kind]
        scraper = cls(portal, settings, is_candidate)
        if isinstance(scraper, BrowserScraper):
            scraper.pool = pool
        async with sem:
            return await scraper.run()

    try:
        results = await asyncio.gather(*(run_one(p) for p in portals))
    finally:
        if pool is not None:
            await pool.close()

    tenders: list[RawTender] = []
    health: list[PortalStatus] = []
    for found, status in results:
        tenders.extend(found)
        health.append(status)
    return tenders, health

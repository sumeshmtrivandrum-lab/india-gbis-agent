"""Base class for all portal scrapers."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable, Optional

import httpx

from ..config import Settings
from ..http import PortalGate, is_ssl_error, make_client, request_with_retry
from ..models import PortalConfig, PortalStatus, RawTender

log = logging.getLogger(__name__)

CandidateFn = Callable[[str], bool]


class BaseScraper:
    """Subclasses implement :meth:`scrape`. :meth:`run` adds timeouts and health reporting."""

    kind = "base"

    def __init__(self, portal: PortalConfig, settings: Settings, is_candidate: CandidateFn):
        self.portal = portal
        self.settings = settings
        self.is_candidate = is_candidate
        self.notes: list[str] = []
        self._client: Optional[httpx.AsyncClient] = None
        self._ssl_relaxed = False
        # Scrapers append here as they go, so a timeout or a CAPTCHA on page N
        # still keeps pages 1..N-1.
        self.partial_results: list[RawTender] = []

    # -- helpers ------------------------------------------------------------
    @property
    def max_pages(self) -> int:
        return int(self.portal.max_pages or self.settings.default_max_pages)

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = make_client(self.settings.user_agent, self.settings.request_timeout, strict_ssl=True)
        return self._client

    async def fetch(self, url: str, method: str = "GET", **kwargs) -> httpx.Response:
        """Fetch with retries. On a TLS failure, retry once with verification off and note it."""
        try:
            resp = await request_with_retry(self.client, method, url, **kwargs)
        except (httpx.ConnectError, httpx.ReadError) as exc:
            if not is_ssl_error(exc) or self._ssl_relaxed or not self.portal.options.get("ssl_fallback", True):
                raise
            log.warning("[%s] TLS error (%s); retrying without certificate verification", self.portal.id, exc)
            cookies = self.client.cookies
            await self.client.aclose()
            self._client = make_client(self.settings.user_agent, self.settings.request_timeout, strict_ssl=False)
            self._client.cookies.update(cookies)
            self._ssl_relaxed = True
            self.notes.append("TLS certificate could not be verified; fetched with verification disabled")
            resp = await request_with_retry(self.client, method, url, **kwargs)
        if resp.status_code in (401, 403):
            raise PortalGate("blocked", f"HTTP {resp.status_code} from {url} (portal may block cloud/non-Indian IPs)")
        if resp.status_code == 404:
            raise PortalGate("error", f"HTTP 404 for {url}; the listing URL may have changed")
        resp.raise_for_status()
        return resp

    def make_tender(self, **kwargs) -> RawTender:
        return RawTender(
            portal_id=self.portal.id,
            portal_name=self.portal.name,
            state=self.portal.state,
            **kwargs,
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # -- main entry ---------------------------------------------------------
    async def scrape(self) -> list[RawTender]:  # pragma: no cover - abstract
        raise NotImplementedError

    async def run(self) -> tuple[list[RawTender], PortalStatus]:
        start = time.monotonic()
        status = PortalStatus(self.portal.id, self.portal.name, self.portal.state, "ok")
        tenders: list[RawTender] = []
        try:
            tenders = await asyncio.wait_for(self.scrape(), timeout=self.settings.portal_timeout)
            status.status = "ok" if tenders else "empty"
            if not tenders:
                status.message = "No tenders parsed from listing (layout may have changed)."
        except PortalGate as gate:
            status.status = gate.status  # type: ignore[assignment]
            status.message = gate.message
            tenders = list(self.partial_results)
        except asyncio.TimeoutError:
            status.status = "timeout"
            status.message = f"Gave up after {self.settings.portal_timeout:.0f}s"
            tenders = list(self.partial_results)
        except httpx.TimeoutException as exc:
            status.status = "timeout"
            status.message = f"Network timeout: {exc.__class__.__name__}"
            tenders = list(self.partial_results)
        except httpx.TransportError as exc:
            status.status = "blocked" if isinstance(exc, httpx.ProxyError) else "error"
            status.message = f"Could not connect: {exc.__class__.__name__}: {str(exc)[:160]}"
            tenders = list(self.partial_results)
        except Exception as exc:  # noqa: BLE001 - one bad portal must not stop the run
            log.exception("[%s] scraper failed", self.portal.id)
            status.status = "error"
            status.message = f"{exc.__class__.__name__}: {str(exc)[:200]}"
        finally:
            await self.close()
        if self.notes:
            status.message = "; ".join(filter(None, [status.message, *self.notes]))
        status.tenders_found = len(tenders)
        status.duration_s = round(time.monotonic() - start, 1)
        log.info("[%s] %s: %d tenders in %.1fs %s", self.portal.id, status.status, len(tenders),
                 status.duration_s, status.message)
        return tenders, status

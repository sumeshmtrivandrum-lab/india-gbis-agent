"""HTTP helpers: tolerant TLS, retries, and detection of CAPTCHA / login walls."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import ssl
from typing import Optional

import certifi
import httpx

log = logging.getLogger(__name__)


class PortalGate(Exception):
    """Raised when a portal shows a CAPTCHA, login wall, maintenance page or block page."""

    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def build_ssl_context(strict: bool = True) -> ssl.SSLContext | bool:
    """SSL context tuned for Indian government sites.

    Many portals still use legacy renegotiation, small DH keys or incomplete
    certificate chains. With ``strict=True`` we keep certificate verification on
    but relax the protocol quirks; with ``strict=False`` verification is off
    (used only as a fallback, and reported in the portal health footer).
    """
    if not strict:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    else:
        ctx = ssl.create_default_context(cafile=certifi.where())
        extra_ca = os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE")
        if extra_ca and os.path.exists(extra_ca):
            ctx.load_verify_locations(cafile=extra_ca)
    ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
    try:
        ctx.set_ciphers("DEFAULT:@SECLEVEL=1")
    except ssl.SSLError:
        pass
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def make_client(user_agent: str, timeout: float, strict_ssl: bool = True) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        verify=build_ssl_context(strict_ssl),
        timeout=httpx.Timeout(timeout, connect=min(timeout, 20.0)),
        follow_redirects=True,
        headers={
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
            "Accept-Language": "en-IN,en;q=0.9",
        },
        limits=httpx.Limits(max_connections=4, max_keepalive_connections=2),
    )


def is_ssl_error(exc: BaseException) -> bool:
    text = f"{type(exc).__name__}: {exc}".lower()
    cause = exc.__cause__ or exc.__context__
    if cause is not None:
        text += f" {type(cause).__name__}: {cause}".lower()
    return any(s in text for s in ("ssl", "certificate", "tls", "handshake"))


_CAPTCHA_RE = re.compile(r"captcha|g-recaptcha|hcaptcha|cf-turnstile|enter the (?:characters|code) (?:shown|displayed)", re.I)
_LOGIN_RE = re.compile(
    r"(?:please|kindly)\s+log\s?in|login to (?:view|continue)|session (?:has )?expired|"
    r"only (?:registered|logged[- ]in) (?:users|bidders)",
    re.I,
)
_MAINT_RE = re.compile(r"under maintenance|site is (?:temporarily )?down|scheduled maintenance|service unavailable", re.I)
_BLOCK_RE = re.compile(r"access denied|request rejected|forbidden|you have been blocked|attention required|web application firewall", re.I)


def detect_gate(html: str, *, has_results: bool = False) -> Optional[tuple[str, str]]:
    """Look for CAPTCHA/login/maintenance/block markers in a page.

    ``has_results`` lowers sensitivity: many GePNIC pages include a CAPTCHA box
    on the search form while still listing tenders, which is not a gate.
    """
    if not html:
        return None
    sample = html[:200_000]
    if _BLOCK_RE.search(sample[:5000]) and len(sample) < 20_000:
        return ("blocked", "Portal returned an access-denied / firewall page (often blocks non-Indian or cloud IPs).")
    if _MAINT_RE.search(sample) and not has_results:
        return ("maintenance", "Portal reports it is under maintenance.")
    if has_results:
        return None
    if _LOGIN_RE.search(sample):
        return ("login_required", "Portal shows tenders only to logged-in users.")
    if _CAPTCHA_RE.search(sample):
        return ("captcha", "Portal requires a CAPTCHA before listing tenders; skipped (CAPTCHAs are not bypassed).")
    return None


async def request_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    attempts: int = 3,
    backoff: float = 2.0,
    **kwargs,
) -> httpx.Response:
    """Send a request, retrying transient failures (timeouts, 5xx, 429)."""
    last_exc: Optional[BaseException] = None
    for attempt in range(1, attempts + 1):
        try:
            resp = await client.request(method, url, **kwargs)
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < attempts:
                wait = backoff * attempt
                retry_after = resp.headers.get("retry-after", "")
                if retry_after.isdigit():
                    wait = min(int(retry_after), 60)
                log.debug("%s %s -> %s, retrying in %.1fs", method, url, resp.status_code, wait)
                await asyncio.sleep(wait)
                continue
            return resp
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
            last_exc = exc
            if is_ssl_error(exc):
                raise
            if attempt < attempts:
                await asyncio.sleep(backoff * attempt)
                continue
            raise
    assert last_exc is not None
    raise last_exc

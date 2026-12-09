"""Command-line entry point.

Examples:
    python main.py                         # full daily run: scrape, score, write site/index.html
    python main.py --open                  # same, then open the page in your browser
    python main.py --email                 # also send the email digest (needs SMTP/Resend settings)
    python main.py --only kerala cppp      # limit to some portals
    python main.py --list-portals
    python main.py --test-email            # send a sample digest to check email settings
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import webbrowser
from pathlib import Path

from tender_agent.config import get_settings
from tender_agent.emailer import build_digest, send_digest
from tender_agent.models import PortalStatus
from tender_agent.pipeline import RunOptions, run_daily
from tender_agent.scrapers import load_portals


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Daily AI & software tender digest for Indian government portals")
    p.add_argument("--only", nargs="+", metavar="PORTAL_ID", help="run only these portal ids")
    p.add_argument("--email", action="store_true", help="also send the email digest (or set EMAIL_ENABLED=true)")
    p.add_argument("--no-email", action="store_true", help="never send email, even if EMAIL_ENABLED=true")
    p.add_argument("--open", action="store_true", help="open the generated web page in your browser")
    p.add_argument("--no-classify", action="store_true", help="scrape and store only; skip scoring")
    p.add_argument("--preview", type=Path, metavar="FILE", help="write the email HTML to FILE (with --email)")
    p.add_argument("--list-portals", action="store_true", help="print configured portals and exit")
    p.add_argument("--test-email", action="store_true", help="send a sample digest and exit")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if args.list_portals:
        for portal in load_portals(settings.portals_file):
            flag = "" if portal.enabled else " (disabled)"
            print(f"{portal.id:<22} {portal.kind:<10} {portal.state:<20} {portal.base_url}{flag}")
        return 0

    if args.test_email:
        health = [PortalStatus("test", "Test portal", "Kerala", "ok", 0, "email configuration test")]
        subject, html, text = build_digest([], health, settings, {"scraped": 0, "new": 0, "classified": 0})
        asyncio.run(send_digest(settings, "[TEST] " + subject, html, text))
        print("Test email sent.")
        return 0

    result = asyncio.run(
        run_daily(
            settings,
            RunOptions(
                only_portals=args.only,
                send_email=(args.email or settings.email_enabled) and not args.no_email,
                classify=not args.no_classify,
                preview_path=args.preview,
            ),
        )
    )
    ok = sum(1 for h in result.health if h.status == "ok")
    index = settings.site_dir / "index.html"
    print(
        f"Done: {result.scraped} scraped, {result.new} new, {result.candidates} candidates, "
        f"{result.classified} scored, {result.emailed} emailed. Portals OK: {ok}/{len(result.health)}"
    )
    print(f"Web page: {index}")
    if args.open:
        webbrowser.open(index.resolve().as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

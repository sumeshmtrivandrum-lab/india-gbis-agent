"""Build the daily web page (static HTML + JSON) published to GitHub Pages."""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Sequence

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .config import Settings
from .emailer import CATEGORY_LABELS, STATUS_COLORS
from .models import ClassifiedTender, PortalStatus

log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
TEMPLATES = Path(__file__).parent / "templates"

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def parse_deadline(text: Optional[str]) -> Optional[date]:
    """Parse the date part of portal deadlines such as '30-Dec-2026 03:00 PM', '2026-12-28', '22/12/2026'."""
    if not text:
        return None
    s = text.strip()
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.search(r"(\d{1,2})[-/. ]([A-Za-z]{3,9}|\d{1,2})[-/. ,]+(\d{2,4})", s)
        if not m:
            return None
        d = int(m.group(1))
        mo_raw = m.group(2)
        mo = int(mo_raw) if mo_raw.isdigit() else _MONTHS.get(mo_raw[:3].lower(), 0)
        y = int(m.group(3))
        y = y + 2000 if y < 100 else y
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def build_site(
    items: Sequence[tuple[ClassifiedTender, str]],
    health: Sequence[PortalStatus],
    settings: Settings,
    stats: dict[str, int],
    now: Optional[datetime] = None,
) -> Path:
    """Write index.html, tenders.json and health.json to settings.site_dir; return the index path."""
    now = (now or datetime.now(timezone.utc)).astimezone(IST)
    today = now.date()
    run_start = now - timedelta(hours=20)

    rows = []
    for ct, first_seen in items:
        deadline = parse_deadline(ct.assessment.submission_deadline or ct.raw.closing_date)
        if deadline and deadline < today:
            continue  # closed
        seen = datetime.fromisoformat(first_seen).astimezone(IST)
        rows.append({
            "t": ct,
            "a": ct.assessment,
            "score": ct.score,
            "url": ct.direct_url,
            "search_url": ct.raw.search_url,
            "session_link": "session=T" in ct.direct_url or "DirectLink" in ct.direct_url,
            "category_label": CATEGORY_LABELS.get(ct.assessment.category, ct.assessment.category),
            "is_new": seen >= run_start,
            "first_seen": seen.strftime("%d %b %Y"),
            "deadline_date": deadline.isoformat() if deadline else "",
            "days_left": (deadline - today).days if deadline else None,
            "tier": "ai" if ct.score >= settings.high_priority_score else "software",
        })
    rows.sort(key=lambda r: (not r["is_new"], -r["score"], r["deadline_date"] or "9999"))

    states = sorted({r["a"].state for r in rows if r["a"].state})
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html", "j2"]))
    html = env.get_template("site.html.j2").render(
        rows=rows,
        states=states,
        new_count=sum(1 for r in rows if r["is_new"]),
        ai_count=sum(1 for r in rows if r["tier"] == "ai"),
        sw_count=sum(1 for r in rows if r["tier"] == "software"),
        health=sorted(health, key=lambda h: (h.status != "ok", h.state, h.portal_name)),
        portals_ok=sum(1 for h in health if h.status == "ok"),
        status_colors=STATUS_COLORS,
        stats=stats,
        updated=now.strftime("%a %d %b %Y, %I:%M %p IST"),
        settings=settings,
        screener=settings.claude_model if settings.use_claude else "free keyword scoring",
    )

    out = settings.site_dir
    out.mkdir(parents=True, exist_ok=True)
    (out / ".nojekyll").write_text("", encoding="utf-8")
    index = out / "index.html"
    index.write_text(html, encoding="utf-8")
    (out / "tenders.json").write_text(json.dumps([
        {
            **r["a"].model_dump(exclude={"candidate_id"}),
            "portal": r["t"].raw.portal_name,
            "tender_id": r["t"].raw.tender_id,
            "url": r["url"],
            "first_seen": r["first_seen"],
            "is_new": r["is_new"],
        }
        for r in rows
    ], ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "health.json").write_text(json.dumps([h.__dict__ for h in health], ensure_ascii=False, indent=1),
                                     encoding="utf-8")
    log.info("Wrote web page with %d open tenders (%d new) to %s", len(rows),
             sum(1 for r in rows if r["is_new"]), index)
    return index

"""Render the daily HTML digest and send it via SMTP or Resend."""

from __future__ import annotations

import asyncio
import logging
import smtplib
import ssl
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Sequence

import httpx
from jinja2 import Environment, FileSystemLoader, select_autoescape

from .config import Settings
from .models import ClassifiedTender, PortalStatus

log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
TEMPLATES = Path(__file__).parent / "templates"

CATEGORY_LABELS = {
    "generative_ai": "Generative AI",
    "ai_ml": "AI / ML",
    "chatbot_nlp": "Chatbot / NLP",
    "computer_vision": "Computer vision",
    "data_analytics": "Data analytics",
    "custom_software": "Custom software",
    "not_relevant": "Other",
}

STATUS_COLORS = {
    "ok": "#15803d",
    "empty": "#b45309",
    "captcha": "#b91c1c",
    "login_required": "#b91c1c",
    "blocked": "#b91c1c",
    "maintenance": "#b45309",
    "timeout": "#b45309",
    "error": "#b91c1c",
    "disabled": "#6b7280",
}


@dataclass
class _View:
    raw: object
    a: object
    score: int
    url: str
    category_label: str
    session_link: bool


def _view(t: ClassifiedTender) -> _View:
    url = t.direct_url
    return _View(
        raw=t.raw,
        a=t.assessment,
        score=t.score,
        url=url,
        category_label=CATEGORY_LABELS.get(t.assessment.category, t.assessment.category),
        session_link="session=T" in url or "DirectLink" in url,
    )


def build_digest(
    tenders: Sequence[ClassifiedTender],
    health: Sequence[PortalStatus],
    settings: Settings,
    stats: dict[str, int],
    now: datetime | None = None,
) -> tuple[str, str, str]:
    """Return (subject, html, plain_text)."""
    now = (now or datetime.now(timezone.utc)).astimezone(IST)
    high = sorted((t for t in tenders if t.score >= settings.high_priority_score), key=lambda t: -t.score)
    software = sorted(
        (t for t in tenders if settings.min_score <= t.score < settings.high_priority_score), key=lambda t: -t.score
    )
    portals_ok = sum(1 for h in health if h.status == "ok")
    date_label = now.strftime("%a %d %b %Y")
    subject = f"{settings.email_subject_prefix}: {len(high)} AI + {len(software)} software · {now.strftime('%d %b %Y')}"
    preheader = (
        f"{len(high)} high-priority AI and {len(software)} custom software tenders. "
        f"{portals_ok} of {len(health)} portals reachable."
    )

    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html", "j2"]))
    html = env.get_template("digest.html.j2").render(
        subject=subject,
        preheader=preheader,
        date_label=date_label,
        high=high,
        software=software,
        sections=[
            {
                "title": f"High-priority AI ({settings.high_priority_score}-10)",
                "color": "#7c3aed",
                "entries": [_view(t) for t in high],
                "empty": "No new AI-centred tenders today.",
            },
            {
                "title": f"Custom software ({settings.min_score}-{settings.high_priority_score - 1})",
                "color": "#0369a1",
                "entries": [_view(t) for t in software],
                "empty": "No new custom software tenders today.",
            },
        ],
        health=sorted(health, key=lambda h: (h.status != "ok", h.state, h.portal_name)),
        portals_ok=portals_ok,
        portals_total=len(health),
        status_colors=STATUS_COLORS,
        stats=stats,
        model=settings.claude_model,
    )

    lines = [subject, ""]
    for title, items in (("HIGH-PRIORITY AI", high), ("CUSTOM SOFTWARE", software)):
        lines.append(f"== {title} ({len(items)}) ==")
        for t in items:
            a = t.assessment
            lines += [
                f"[{t.score}/10] {a.title}",
                f"  {a.department} | {a.state} | {t.raw.portal_name}",
                f"  Deadline: {a.submission_deadline or 'n/a'} | Value: {a.estimated_value or 'n/a'} | EMD: {a.emd or 'n/a'}",
                f"  Ref: {a.reference_number}",
                f"  {a.key_technical_scope}",
                f"  {t.direct_url}",
                "",
            ]
        lines.append("")
    lines.append("== PORTAL HEALTH ==")
    for h in health:
        lines.append(f"{h.portal_name} ({h.state}): {h.status}, {h.tenders_found} tenders. {h.message}")
    return subject, html, "\n".join(lines)


def _send_smtp(settings: Settings, subject: str, html: str, text: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.email_from
    msg["To"] = ", ".join(settings.email_to)
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=settings.email_from.split("@")[-1].strip("> ") or None)
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")

    context = ssl.create_default_context()
    if settings.smtp_security == "ssl":
        server: smtplib.SMTP = smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, context=context, timeout=60)
    else:
        server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=60)
    with server:
        server.ehlo()
        if settings.smtp_security == "starttls":
            server.starttls(context=context)
            server.ehlo()
        if settings.smtp_user:
            server.login(settings.smtp_user, settings.smtp_password)
        server.send_message(msg)


async def _send_resend(settings: Settings, subject: str, html: str, text: str) -> None:
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {settings.resend_api_key}"},
            json={"from": settings.email_from, "to": settings.email_to, "subject": subject, "html": html, "text": text},
        )
        if resp.status_code >= 300:
            raise RuntimeError(f"Resend API error {resp.status_code}: {resp.text[:300]}")


async def send_digest(settings: Settings, subject: str, html: str, text: str) -> None:
    settings.validate_for_email()
    if settings.email_provider == "resend":
        await _send_resend(settings, subject, html, text)
    else:
        await asyncio.to_thread(_send_smtp, settings, subject, html, text)
    log.info("Digest sent to %d recipient(s) via %s", len(settings.email_to), settings.email_provider)

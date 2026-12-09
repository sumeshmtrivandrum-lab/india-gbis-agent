"""End-to-end daily run: scrape -> dedupe -> pre-filter -> score -> web page (and optional email)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .config import Settings
from .db import TenderDB
from .emailer import build_digest, send_digest
from .keywords import is_candidate
from .models import PortalStatus
from .scorer import score_all
from .scrapers import load_portals, run_all
from .site import build_site

log = logging.getLogger(__name__)


@dataclass
class RunOptions:
    only_portals: Optional[list[str]] = None
    send_email: bool = False
    classify: bool = True
    build_site: bool = True
    preview_path: Optional[Path] = None


@dataclass
class RunResult:
    scraped: int = 0
    new: int = 0
    candidates: int = 0
    classified: int = 0
    emailed: int = 0
    health: list[PortalStatus] = field(default_factory=list)


async def run_daily(settings: Settings, opts: RunOptions) -> RunResult:
    portals = load_portals(settings.portals_file, opts.only_portals)
    log.info("Scraping %d portal(s)", len(portals))
    db = TenderDB(settings.db_path)
    run_id = db.start_run()
    result = RunResult()
    try:
        tenders, health = await run_all(portals, settings, is_candidate)
        result.health = health
        result.scraped = len(tenders)

        flags = {
            (t.portal_id, t.tender_ref_no): is_candidate(" ".join([t.title, t.organisation, t.detail_text[:1000]]))
            for t in tenders
        }
        new = db.upsert_scraped(tenders, flags)
        result.new = len(new)
        log.info("Scraped %d tenders, %d new", result.scraped, result.new)

        pending = db.pending_candidates(settings.max_candidates_per_run)
        result.candidates = len(pending)
        if opts.classify and pending:
            if settings.use_claude:
                settings.validate_for_classification()
                from .classifier import TenderClassifier  # optional, paid

                classifier = TenderClassifier(settings)
                log.info("Sending %d candidate tender(s) to %s", len(pending), settings.claude_model)
                classified = await classifier.classify(pending)
                log.info(
                    "Claude classified %d (failed batches: %d, tokens in/out: %d/%d)",
                    len(classified), classifier.failed_batches, classifier.input_tokens, classifier.output_tokens,
                )
            else:
                classified = score_all(pending)
                log.info("Keyword-scored %d candidate(s) (free mode)", len(classified))
            for item in classified:
                db.save_assessment(item.raw, item.assessment)
            result.classified = len(classified)
        elif pending:
            log.info("Skipping screening for %d candidate(s) (--no-classify)", len(pending))

        stats = {"scraped": result.scraped, "new": result.new, "classified": result.classified}

        if opts.build_site:
            build_site(db.relevant_since(settings.min_score, settings.site_days), health, settings, stats)

        if opts.send_email:
            to_send = db.unemailed_relevant(settings.min_score)
            subject, html, text = build_digest(to_send, health, settings, stats)
            if opts.preview_path:
                opts.preview_path.write_text(html, encoding="utf-8")
                log.info("Wrote email preview to %s", opts.preview_path)
            if to_send or settings.send_empty_digest:
                await send_digest(settings, subject, html, text)
                db.mark_emailed(to_send)
                result.emailed = len(to_send)
            else:
                log.info("Nothing new to email and SEND_EMPTY_DIGEST=false")
    finally:
        db.finish_run(run_id, scraped=result.scraped, new=result.new, classified=result.classified,
                      emailed=result.emailed, health=result.health)
        db.close()
    return result

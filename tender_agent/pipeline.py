"""End-to-end daily run: scrape -> dedupe -> pre-filter -> Claude -> email."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .classifier import TenderClassifier
from .config import Settings
from .db import TenderDB
from .emailer import build_digest, send_digest
from .keywords import is_candidate
from .models import PortalStatus
from .scrapers import load_portals, run_all

log = logging.getLogger(__name__)


@dataclass
class RunOptions:
    only_portals: Optional[list[str]] = None
    send_email: bool = True
    classify: bool = True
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
            settings.validate_for_classification()
            classifier = TenderClassifier(settings)
            log.info("Sending %d candidate tender(s) to %s", len(pending), settings.claude_model)
            classified = await classifier.classify(pending)
            for item in classified:
                db.save_assessment(item.raw, item.assessment)
            result.classified = len(classified)
            log.info(
                "Classified %d (failed batches: %d, tokens in/out: %d/%d)",
                len(classified), classifier.failed_batches, classifier.input_tokens, classifier.output_tokens,
            )
        elif pending:
            log.info("Skipping classification for %d candidate(s) (--no-classify)", len(pending))

        to_send = db.unemailed_relevant(settings.min_score)
        stats = {"scraped": result.scraped, "new": result.new, "classified": result.classified}
        subject, html, text = build_digest(to_send, health, settings, stats)

        if opts.preview_path:
            opts.preview_path.write_text(html, encoding="utf-8")
            log.info("Wrote digest preview to %s", opts.preview_path)

        if opts.send_email and (to_send or settings.send_empty_digest):
            await send_digest(settings, subject, html, text)
            db.mark_emailed(to_send)
            result.emailed = len(to_send)
        elif not opts.send_email:
            log.info("Email disabled for this run; %d tender(s) remain queued for the next digest", len(to_send))
        else:
            log.info("Nothing new to send and SEND_EMPTY_DIGEST=false")
    finally:
        db.finish_run(run_id, scraped=result.scraped, new=result.new, classified=result.classified,
                      emailed=result.emailed, health=result.health)
        db.close()
    return result

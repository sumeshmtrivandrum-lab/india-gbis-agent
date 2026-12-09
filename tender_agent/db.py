"""SQLite storage. Tenders are deduplicated by (portal_id, tender_ref_no)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional

from .models import ClassifiedTender, PortalStatus, RawTender, TenderAssessment

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenders (
    portal_id        TEXT NOT NULL,
    tender_ref_no    TEXT NOT NULL,
    tender_id        TEXT,
    portal_name      TEXT,
    state            TEXT,
    title            TEXT,
    organisation     TEXT,
    published_date   TEXT,
    closing_date     TEXT,
    url              TEXT,
    raw_json         TEXT,
    is_candidate     INTEGER NOT NULL DEFAULT 0,
    first_seen_at    TEXT NOT NULL,
    last_seen_at     TEXT NOT NULL,
    classified_at    TEXT,
    is_relevant      INTEGER,
    relevance_score  INTEGER,
    category         TEXT,
    assessment_json  TEXT,
    emailed_at       TEXT,
    PRIMARY KEY (portal_id, tender_ref_no)
);
CREATE INDEX IF NOT EXISTS idx_tenders_tender_id ON tenders(tender_id);
CREATE INDEX IF NOT EXISTS idx_tenders_pending ON tenders(is_candidate, classified_at);

CREATE TABLE IF NOT EXISTS runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    scraped       INTEGER DEFAULT 0,
    new_tenders   INTEGER DEFAULT 0,
    classified    INTEGER DEFAULT 0,
    emailed       INTEGER DEFAULT 0,
    portal_health TEXT
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class TenderDB:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=DELETE")  # single file, safe to cache in CI
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.commit()
        self.conn.close()

    # -- runs ---------------------------------------------------------------
    def start_run(self) -> int:
        cur = self.conn.execute("INSERT INTO runs(started_at) VALUES (?)", (_now(),))
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, *, scraped: int, new: int, classified: int, emailed: int,
                   health: list[PortalStatus]) -> None:
        self.conn.execute(
            "UPDATE runs SET finished_at=?, scraped=?, new_tenders=?, classified=?, emailed=?, portal_health=? WHERE id=?",
            (_now(), scraped, new, classified, emailed,
             json.dumps([h.__dict__ for h in health], ensure_ascii=False), run_id),
        )
        self.conn.commit()

    # -- tenders ------------------------------------------------------------
    def upsert_scraped(self, tenders: Iterable[RawTender], candidate_flags: dict[tuple[str, str], bool]) -> list[RawTender]:
        """Insert tenders; return only those never seen before (by portal_id + ref no).

        A tender whose portal tender_id was already stored under another portal
        (e.g. a state tender mirrored on CPPP) is stored but not returned as new.
        """
        now = _now()
        new: list[RawTender] = []
        for t in tenders:
            key = (t.portal_id, t.tender_ref_no)
            row = self.conn.execute(
                "SELECT 1 FROM tenders WHERE portal_id=? AND tender_ref_no=?", key
            ).fetchone()
            if row:
                self.conn.execute(
                    "UPDATE tenders SET last_seen_at=?, closing_date=COALESCE(NULLIF(?, ''), closing_date) "
                    "WHERE portal_id=? AND tender_ref_no=?",
                    (now, t.closing_date, *key),
                )
                continue
            duplicate_elsewhere = bool(
                t.tender_id
                and self.conn.execute(
                    "SELECT 1 FROM tenders WHERE tender_id=? AND portal_id<>?", (t.tender_id, t.portal_id)
                ).fetchone()
            )
            is_cand = candidate_flags.get(key, False) and not duplicate_elsewhere
            self.conn.execute(
                """INSERT INTO tenders(portal_id, tender_ref_no, tender_id, portal_name, state, title, organisation,
                       published_date, closing_date, url, raw_json, is_candidate, first_seen_at, last_seen_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (t.portal_id, t.tender_ref_no, t.tender_id, t.portal_name, t.state, t.title, t.organisation,
                 t.published_date, t.closing_date, t.url, json.dumps(t.__dict__, ensure_ascii=False, default=str),
                 int(is_cand), now, now),
            )
            if not duplicate_elsewhere:
                new.append(t)
        self.conn.commit()
        return new

    def pending_candidates(self, limit: int) -> list[RawTender]:
        """Candidates not yet classified (includes leftovers from failed earlier runs)."""
        rows = self.conn.execute(
            "SELECT raw_json FROM tenders WHERE is_candidate=1 AND classified_at IS NULL "
            "ORDER BY first_seen_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        out: list[RawTender] = []
        for r in rows:
            data = json.loads(r["raw_json"])
            out.append(RawTender(**data))
        return out

    def save_assessment(self, tender: RawTender, a: TenderAssessment) -> None:
        self.conn.execute(
            """UPDATE tenders SET classified_at=?, is_relevant=?, relevance_score=?, category=?, assessment_json=?
               WHERE portal_id=? AND tender_ref_no=?""",
            (_now(), int(a.is_relevant), int(a.relevance_score), a.category, a.model_dump_json(),
             tender.portal_id, tender.tender_ref_no),
        )
        self.conn.commit()

    def unemailed_relevant(self, min_score: int) -> list[ClassifiedTender]:
        rows = self.conn.execute(
            "SELECT raw_json, assessment_json FROM tenders WHERE is_relevant=1 AND relevance_score>=? "
            "AND emailed_at IS NULL ORDER BY relevance_score DESC, closing_date",
            (min_score,),
        ).fetchall()
        return [
            ClassifiedTender(RawTender(**json.loads(r["raw_json"])), TenderAssessment.model_validate_json(r["assessment_json"]))
            for r in rows
        ]

    def relevant_since(self, min_score: int, days: int) -> list[tuple[ClassifiedTender, str]]:
        """Relevant tenders first seen in the last ``days`` days, with their first_seen_at timestamp."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        rows = self.conn.execute(
            "SELECT raw_json, assessment_json, first_seen_at FROM tenders WHERE is_relevant=1 AND relevance_score>=? "
            "AND first_seen_at>=? ORDER BY first_seen_at DESC, relevance_score DESC",
            (min_score, cutoff),
        ).fetchall()
        return [
            (ClassifiedTender(RawTender(**json.loads(r["raw_json"])),
                              TenderAssessment.model_validate_json(r["assessment_json"])), r["first_seen_at"])
            for r in rows
        ]

    def mark_emailed(self, tenders: Iterable[ClassifiedTender]) -> None:
        now = _now()
        self.conn.executemany(
            "UPDATE tenders SET emailed_at=? WHERE portal_id=? AND tender_ref_no=?",
            [(now, t.raw.portal_id, t.raw.tender_ref_no) for t in tenders],
        )
        self.conn.commit()

    def stats(self) -> dict[str, Optional[int]]:
        row = self.conn.execute(
            "SELECT COUNT(*) AS total, SUM(is_candidate) AS candidates, SUM(is_relevant) AS relevant, "
            "SUM(CASE WHEN emailed_at IS NOT NULL THEN 1 ELSE 0 END) AS emailed FROM tenders"
        ).fetchone()
        return dict(row)

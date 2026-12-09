import asyncio
from datetime import datetime, timezone

from tender_agent.config import Settings
from tender_agent.db import TenderDB
from tender_agent.models import PortalStatus, RawTender
from tender_agent.scorer import score_tender
from tender_agent.site import build_site, parse_deadline


def raw(title, **kw):
    return RawTender(portal_id="kerala", portal_name="Kerala e-Tenders", state="Kerala", title=title,
                     tender_ref_no=kw.pop("ref", title[:10]), **kw)


def test_scores():
    genai = score_tender(raw("Development of Generative AI based Citizen Chatbot for e-District"))
    assert genai.is_relevant and genai.relevance_score == 10 and genai.category == "generative_ai"
    cv = score_tender(raw("RFP for Selection of Agency for AI based Video Analytics Platform"))
    assert cv.is_relevant and cv.relevance_score >= 9
    app = score_tender(raw("Design and development of mobile application for PDS"))
    assert app.is_relevant and app.relevance_score == 7 and app.category == "custom_software"
    hw = score_tender(raw("Supply of desktop computers and printers for offices"))
    assert not hw.is_relevant
    cams = score_tender(raw("Supply and installation of AI cameras at junctions"))
    assert not cams.is_relevant and cams.exclusion_reason == "hardware_supply"
    deo = score_tender(raw("Hiring of data entry operators for MIS"))
    assert not deo.is_relevant and deo.exclusion_reason == "manpower_outsourcing"
    wall = score_tender(raw("Construction of compound wall"))
    assert not wall.is_relevant


def test_detail_fields_used():
    t = raw("Development of web portal", extra={"estimated_value": "48,00,000", "emd": "96,000",
                                                 "emd_exemption": "Yes", "work_description": "Portal with dashboards"})
    a = score_tender(t)
    assert a.estimated_value == "48,00,000" and a.emd == "96,000"
    assert a.msme_startup_exemption == "EMD exemption: Yes"
    assert a.key_technical_scope == "Portal with dashboards"


def test_parse_deadline():
    assert parse_deadline("30-Dec-2026 03:00 PM").isoformat() == "2026-12-30"
    assert parse_deadline("2026-12-28").isoformat() == "2026-12-28"
    assert parse_deadline("22/12/2026").isoformat() == "2026-12-22"
    assert parse_deadline("soon") is None


def test_build_site(tmp_path):
    s = Settings()
    s.site_dir = tmp_path / "site"
    db = TenderDB(tmp_path / "t.db")
    open_t = raw("Development of AI chatbot", ref="A", closing_date="30-Dec-2099")
    closed_t = raw("Development of web portal", ref="B", closing_date="01-Jan-2020")
    db.upsert_scraped([open_t, closed_t], {("kerala", "A"): True, ("kerala", "B"): True})
    for t in db.pending_candidates(10):
        db.save_assessment(t, score_tender(t))
    items = db.relevant_since(6, 30)
    assert len(items) == 2
    index = build_site(items, [PortalStatus("kerala", "Kerala e-Tenders", "Kerala", "ok", 2)], s,
                       {"scraped": 2, "new": 2, "classified": 2})
    html = index.read_text()
    assert "Development of AI chatbot" in html and "Development of web portal" not in html
    assert "NEW" in html and "free keyword scoring" in html
    assert (s.site_dir / "tenders.json").exists() and (s.site_dir / ".nojekyll").exists()
    db.close()

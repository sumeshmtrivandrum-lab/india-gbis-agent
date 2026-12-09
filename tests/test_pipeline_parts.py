import asyncio
from pathlib import Path
from types import SimpleNamespace

import httpx

from tender_agent.classifier import TenderClassifier
from tender_agent.config import Settings
from tender_agent.db import TenderDB
from tender_agent.emailer import build_digest
from tender_agent.http import detect_gate
from tender_agent.keywords import is_candidate
from tender_agent.models import BatchAssessment, ClassifiedTender, PortalConfig, PortalStatus, RawTender, TenderAssessment
from tender_agent.scrapers.gepnic import GePNICScraper
from tender_agent.scrapers.static_listing import StaticListingScraper

FIX = Path(__file__).parent / "fixtures"


def make_settings(tmp_path: Path, **kw) -> Settings:
    s = Settings()
    s.db_path = tmp_path / "t.db"
    s.anthropic_api_key = "test-key"
    s.email_to = ["someone@example.com"]
    s.email_from = "Tenders <bot@example.com>"
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def tender(ref="R1", title="Development of AI chatbot", portal="kerala", tid="") -> RawTender:
    return RawTender(portal_id=portal, portal_name=portal.title(), state="Kerala", title=title,
                     tender_ref_no=ref, tender_id=tid, closing_date="30-Dec-2026")


def assessment(i=0, score=9, relevant=True) -> TenderAssessment:
    return TenderAssessment(
        candidate_id=i, is_relevant=relevant, exclusion_reason="none" if relevant else "civil_or_electrical_works",
        category="generative_ai" if relevant else "not_relevant", relevance_score=score, state="Kerala",
        department="KSITM", title="GenAI chatbot", reference_number="x", key_technical_scope="Build a chatbot.",
    )


def test_prefilter():
    assert is_candidate("Development of Generative AI based Citizen Chatbot")
    assert is_candidate("Design, development and maintenance of web portal for tourism")
    assert not is_candidate("Construction of Compound Wall at GHSS Kollam")
    assert not is_candidate("Supply of furniture for office")
    assert is_candidate("Construction of road monitoring system using computer vision")


def test_gate_detection():
    assert detect_gate("<p>Please login to view tenders</p>")[0] == "login_required"
    assert detect_gate("<img id='captchaImage'> enter captcha")[0] == "captcha"
    assert detect_gate("<img id='captchaImage'> enter captcha", has_results=True) is None


def test_db_dedupe(tmp_path):
    db = TenderDB(tmp_path / "t.db")
    t1, t2 = tender("R1"), tender("R2", "Construction of wall")
    flags = {("kerala", "R1"): True, ("kerala", "R2"): False}
    assert len(db.upsert_scraped([t1, t2], flags)) == 2
    assert db.upsert_scraped([t1, t2], flags) == []
    # Same GePNIC tender id mirrored on CPPP is not new.
    mirrored = tender("CPPP-R1", portal="cppp", tid="2026_X_1_1")
    original = tender("R9", portal="kerala", tid="2026_X_1_1")
    db.upsert_scraped([original], {("kerala", "R9"): True})
    assert db.upsert_scraped([mirrored], {("cppp", "CPPP-R1"): True}) == []
    pending = db.pending_candidates(10)
    assert {p.tender_ref_no for p in pending} == {"R1", "R9"}
    db.save_assessment(pending[0], assessment(score=9))
    rel = db.unemailed_relevant(6)
    assert len(rel) == 1
    db.mark_emailed(rel)
    assert db.unemailed_relevant(6) == []
    db.close()


def test_digest_render(tmp_path):
    s = make_settings(tmp_path)
    items = [ClassifiedTender(tender("A"), assessment(score=9)), ClassifiedTender(tender("B"), assessment(score=6))]
    items[1].assessment.category = "custom_software"
    health = [PortalStatus("kerala", "Kerala e-Tenders", "Kerala", "ok", 2),
              PortalStatus("mizoram", "Mizoram", "Mizoram", "captcha", 0, "CAPTCHA")]
    subject, html, text = build_digest(items, health, s, {"scraped": 2, "new": 2, "classified": 2})
    assert "1 AI + 1 software" in subject
    assert "High-priority AI" in html and "Custom software" in html and "Portal health" in html
    assert "captcha" in html and "GenAI chatbot" in text


def test_classifier_maps_results(tmp_path):
    s = make_settings(tmp_path, claude_batch_size=10)
    clf = TenderClassifier(s)
    batch = [tender("A", "AI chatbot"), tender("B", "Compound wall")]
    batch[0].extra["emd"] = "2,50,000"

    async def fake_parse(**kwargs):
        assert kwargs["output_format"] is BatchAssessment
        assert "candidate_id=\"1\"" in kwargs["messages"][0]["content"]
        out = BatchAssessment(assessments=[assessment(0, 12), assessment(1, 1, relevant=False)])
        return SimpleNamespace(parsed_output=out, stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=10, output_tokens=5))

    clf.client = SimpleNamespace(messages=SimpleNamespace(parse=fake_parse))
    res = asyncio.run(clf.classify(batch))
    assert len(res) == 2
    assert res[0].score == 10 and res[0].assessment.reference_number == "A"
    assert res[0].assessment.emd == "2,50,000"
    assert res[0].assessment.submission_deadline == "30-Dec-2026"
    assert not res[1].assessment.is_relevant


def _mock_scraper(cls, portal, settings, routes):
    def handler(request: httpx.Request) -> httpx.Response:
        for needle, body in routes.items():
            if needle in str(request.url):
                return httpx.Response(200, text=body, headers={"content-type": "text/html"})
        return httpx.Response(200, text="<html><body>nothing</body></html>")

    scraper = cls(portal, settings, is_candidate)
    scraper._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    return scraper


def test_gepnic_scraper_end_to_end(tmp_path):
    s = make_settings(tmp_path, max_detail_fetches=5)
    portal = PortalConfig.from_dict({"id": "kerala", "name": "Kerala", "state": "Kerala", "kind": "gepnic",
                                     "base_url": "https://etenders.kerala.gov.in", "delay": 0})
    routes = {
        "FrontEndLatestActiveTenders&service=page": (FIX / "gepnic_latest.html").read_text(),
        "sp=SAbc": (FIX / "gepnic_detail.html").read_text(),
    }
    scraper = _mock_scraper(GePNICScraper, portal, s, routes)
    tenders, status = asyncio.run(scraper.run())
    assert status.status == "ok"
    assert len(tenders) == 2
    ai = tenders[0]
    assert ai.tender_ref_no == "KSITM/IT/112/2026"
    assert ai.extra["estimated_value"] == "1,25,00,000"
    assert "GenAI chatbot" in ai.detail_text
    assert tenders[1].detail_text == ""  # civil work: no detail fetch


def test_static_scraper(tmp_path):
    s = make_settings(tmp_path)
    portal = PortalConfig.from_dict({"id": "keltron", "name": "Keltron", "state": "Kerala", "kind": "static",
                                     "base_url": "https://keltron.org", "urls": ["https://keltron.org/tenders"]})
    scraper = _mock_scraper(StaticListingScraper, portal, s, {"/tenders": (FIX / "static_corp.html").read_text()})
    tenders, status = asyncio.run(scraper.run())
    titles = {t.title for t in tenders}
    assert "RFP for Development of Mobile Application for Citizen Services" in titles
    refs = {t.tender_ref_no for t in tenders}
    assert "KEL/IT/2026/31" in refs
    assert not any("Contact" in t for t in titles)
    assert status.status == "ok"

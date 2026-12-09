from pathlib import Path

from tender_agent.scrapers.browser import extract_json_tenders
from tender_agent.scrapers.parsing import (
    find_next_link,
    parse_detail_pairs,
    parse_listing_table,
    split_title_cell,
    summarise_detail,
)

FIX = Path(__file__).parent / "fixtures"


def test_gepnic_listing_rows():
    html = (FIX / "gepnic_latest.html").read_text()
    rows = parse_listing_table(html, "https://etenders.kerala.gov.in/nicgep/app")
    assert len(rows) == 2
    r = rows[0]
    assert r.title == "Development of Generative AI based Citizen Chatbot for e-District"
    assert r.ref_no == "KSITM/IT/112/2026"
    assert r.tender_id == "2026_KSITM_812345_1"
    assert r.closing == "30-Dec-2026 03:00 PM"
    assert r.organisation.startswith("Kerala State IT Mission")
    assert r.link.startswith("https://etenders.kerala.gov.in/nicgep/app?component=")


def test_gepnic_next_link():
    html = (FIX / "gepnic_latest.html").read_text()
    nxt = find_next_link(html, "https://etenders.kerala.gov.in/nicgep/app?page=FrontEndLatestActiveTenders&service=page")
    assert nxt and "linkFwd" in nxt and nxt.startswith("https://etenders.kerala.gov.in/")


def test_cppp_listing_rows():
    html = (FIX / "cppp_latest.html").read_text()
    rows = parse_listing_table(html, "https://eprocure.gov.in/cppp/latestactivetendersnew/cpppdata")
    assert len(rows) == 1
    r = rows[0]
    assert r.title == "RFP for Selection of Agency for AI based Video Analytics Platform"
    assert r.ref_no == "NHAI/IT/2026/07"
    assert r.tender_id == "2026_NHAI_234567_1"
    assert r.link == "https://eprocure.gov.in/cppp/tendersfullview/MTIzNDU2"
    assert find_next_link(html, "https://eprocure.gov.in/cppp/latestactivetendersnew/cpppdata").endswith("?page=1")


def test_split_title_plain():
    assert split_title_cell("Supply of laptops") == ("Supply of laptops", "", "")


def test_detail_pairs():
    pairs = parse_detail_pairs((FIX / "gepnic_detail.html").read_text())
    summary = summarise_detail(pairs)
    assert summary["estimated_value"] == "1,25,00,000"
    assert summary["emd"] == "2,50,000"
    assert summary["closing_date"] == "30-Dec-2026 03:00 PM"
    assert "GenAI chatbot" in summary["work_description"]


def test_extract_json_tenders():
    payload = {
        "data": {
            "content": [
                {"tenderNumber": "KA/2026/1", "tenderTitle": "Development of AI chatbot for Seva Sindhu", "deptName": "EDCS",
                 "bidSubmissionEndDate": "2026-12-28", "estimatedValue": 5000000},
                {"tenderNumber": "KA/2026/2", "tenderTitle": "Construction of rural road", "deptName": "PWD",
                 "bidSubmissionEndDate": "2026-12-20", "estimatedValue": 9000000},
            ]
        }
    }
    recs = extract_json_tenders(payload)
    assert len(recs) == 2
    assert recs[0]["ref"] == "KA/2026/1"
    assert recs[0]["org"] == "EDCS"
    assert recs[0]["closing"] == "2026-12-28"
    assert recs[0]["value"] == "5000000"

"""Free, offline relevance scoring (no API key needed).

This is the default screener. It scores each candidate tender from 1 to 10
with keyword rules and fills the same fields the Claude screener produces,
using whatever the portal published (title, organisation, detail page fields).
Set USE_CLAUDE=true with an ANTHROPIC_API_KEY to use Claude instead.
"""

from __future__ import annotations

import re
from typing import Optional

from .models import ClassifiedTender, RawTender, TenderAssessment


def _rx(*patterns: str) -> re.Pattern[str]:
    return re.compile("|".join(patterns), re.IGNORECASE)


# Category rules, checked in order. The first category that matches wins.
CATEGORIES: list[tuple[str, re.Pattern[str]]] = [
    ("generative_ai", _rx(r"\bgen(?:erative)?[\s-]?ai\b", r"\bLLMs?\b", r"\blarge language model", r"\bGPT\b",
                          r"\bRAG\b", r"\bcopilot\b", r"\bAI[\s-]?(?:assistant|agent)s?\b")),
    ("chatbot_nlp", _rx(r"\bchat ?bots?\b", r"\bvoice ?bots?\b", r"\bconversational\b", r"\bvirtual assistant",
                        r"\bNLP\b", r"\bnatural language", r"\bspeech[\s-]to[\s-]text", r"\btext[\s-]to[\s-]speech",
                        r"\bmachine translation", r"\bOCR\b", r"\bsentiment analy")),
    ("computer_vision", _rx(r"\bcomputer vision\b", r"\bvideo analytics", r"\bimage (?:analytics|recognition|processing)",
                            r"\bfac(?:e|ial) recognition", r"\bANPR\b", r"\bobject detection", r"\bAI[\s-]?(?:based )?camera")),
    ("ai_ml", _rx(r"\bartificial intelligence\b", r"\bmachine learning\b", r"\bdeep learning\b", r"\bAI\b",
                  r"\bAI[/-]ML\b", r"\bpredictive (?:analytics|model)", r"\bneural network", r"\bdata science")),
    ("data_analytics", _rx(r"\bdata analytics\b", r"\bbig data\b", r"\bbusiness intelligence\b", r"\bBI (?:tool|platform|dashboard)",
                           r"\bdata (?:lake|warehouse|platform)", r"\banalytics (?:platform|solution|dashboard)",
                           r"\bdashboards?\b", r"\bdecision support")),
    ("custom_software", _rx(r"\bsoftware (?:development|application|solution)", r"\bapplication development",
                            r"\bdevelop(?:ment|ing)? (?:of )?(?:an? )?(?:web|mobile|android|ios|online|software|application|portal|app|system|platform|module|erp|crm|website)",
                            r"\bdesign,? develop", r"\bmobile (?:app|application)", r"\bweb (?:portal|application|app)",
                            r"\bwebsite\b", r"\bportal\b", r"\bERP\b", r"\bCRM\b", r"\bHRMS\b", r"\bMIS\b",
                            r"\be-?governance", r"\be-?office\b", r"\bsystem integrat", r"\bcustomi[sz]ation",
                            r"\bsoftware\b", r"\bSaaS\b", r"\bdigiti[sz]ation", r"\bonline (?:system|platform|application)",
                            r"\bGIS (?:application|platform|portal)", r"\bIT (?:solution|system|project)")),
]

AI_CATEGORIES = {"generative_ai", "chatbot_nlp", "computer_vision", "ai_ml"}

DEVELOPMENT = _rx(r"\bdevelop", r"\bdesign", r"\bimplement", r"\bbuild", r"\bcustomi[sz]", r"\bintegrat",
                  r"\bsolution\b", r"\bplatform\b", r"\bselection of (?:agency|SI|system integrator|vendor|firm)", r"\bRFP\b")

HARDWARE = _rx(r"\b(?:supply|procurement|purchase|providing)(?: and installation)? of .{0,40}"
               r"(?:computers?|laptops?|desktops?|servers?|printers?|scanners?|cctv|cameras?|ups\b|tablets?|"
               r"projectors?|networking|switch(?:es)?|routers?|storage|hardware|kiosks?|display|smart ?boards?|licen[cs]es?)",
               r"\bAMC (?:of|for) .{0,30}(?:computers|hardware|printers|ups|cctv)", r"\bcomprehensive maintenance\b",
               r"\bsupply,? installation,? testing and commissioning")
MANPOWER = _rx(r"\bmanpower\b", r"\boutsourc(?:ed|ing) (?:staff|personnel|manpower)", r"\bdeployment of (?:staff|personnel|manpower)",
               r"\bdata entry operators?\b", r"\bhiring of .{0,25}(?:staff|personnel|operators|consultants on contract)",
               r"\bfacility management services\b", r"\bFMS\b")
CIVIL = _rx(r"\bconstruction of\b", r"\bcivil works?\b", r"\b(?:repair|renovation|maintenance) (?:of|to) .{0,30}(?:road|building|drain|wall|quarters)",
            r"\belectrification\b", r"\broads?\b", r"\bbridge\b", r"\bpipeline\b", r"\bwater supply\b",
            r"\bbuilding works?\b", r"\binterior works?\b", r"\bplumbing\b")


def _first_match(pattern: re.Pattern[str], *texts: str) -> Optional[str]:
    for t in texts:
        m = pattern.search(t or "")
        if m:
            return m.group(0)
    return None


def score_tender(t: RawTender) -> TenderAssessment:
    title = t.title
    detail = " ".join(
        str(v) for v in (t.extra.get("work_description"), t.extra.get("product_category"), t.detail_text[:2000]) if v
    )
    everything = f"{title} {t.organisation} {detail}"

    category = "not_relevant"
    in_title = False
    for name, pattern in CATEGORIES:
        if pattern.search(title):
            category, in_title = name, True
            break
    if category == "not_relevant":
        for name, pattern in CATEGORIES:
            if pattern.search(detail):
                category = name
                break

    has_dev = bool(DEVELOPMENT.search(everything))
    exclusion = "none"
    if category == "not_relevant":
        exclusion = "other_non_software"
    elif HARDWARE.search(title) and not (has_dev and DEVELOPMENT.search(title)):
        exclusion = "hardware_supply"
    elif MANPOWER.search(title) and not DEVELOPMENT.search(title):
        exclusion = "manpower_outsourcing"
    elif CIVIL.search(title) and category not in AI_CATEGORIES:
        exclusion = "civil_or_electrical_works"

    if exclusion != "none":
        score = 2 if category != "not_relevant" else 1
        relevant = False
    else:
        relevant = True
        if category in AI_CATEGORIES:
            ai_hits = sum(1 for n, p in CATEGORIES if n in AI_CATEGORIES and p.search(everything))
            score = 9 if in_title else 8
            if in_title and (ai_hits >= 2 or category == "generative_ai"):
                score = 10
        elif category == "data_analytics":
            score = 7 if in_title else 6
        else:  # custom_software
            score = 7 if (in_title and has_dev) else 6 if in_title else 5
        if score < 6:
            relevant = False

    scope = t.extra.get("work_description") or title
    msme = t.extra.get("emd_exemption") or t.extra.get("allow_preferential_bidder")
    if msme and msme.strip().lower() in {"no", "n/a", "na", "-"}:
        msme = None
    return TenderAssessment(
        candidate_id=0,
        is_relevant=relevant,
        exclusion_reason=exclusion,  # type: ignore[arg-type]
        category=category if relevant else ("not_relevant" if category == "not_relevant" else category),  # type: ignore[arg-type]
        relevance_score=score,
        state=t.state,
        department=t.organisation or t.portal_name,
        title=title,
        reference_number=t.tender_ref_no,
        estimated_value=t.extra.get("estimated_value") or None,
        emd=t.extra.get("emd") or None,
        submission_deadline=t.closing_date or t.extra.get("closing_date") or None,
        key_technical_scope=str(scope)[:400],
        eligibility_highlights=(t.extra.get("pre_qualification") or None),
        msme_startup_exemption=(f"EMD exemption: {msme}" if msme else None),
    )


def score_all(tenders: list[RawTender]) -> list[ClassifiedTender]:
    return [ClassifiedTender(t, score_tender(t)) for t in tenders]

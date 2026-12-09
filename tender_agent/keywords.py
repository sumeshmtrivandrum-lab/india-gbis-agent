"""Cheap keyword pre-filter.

Every portal publishes thousands of tenders a day, almost all of them civil works,
hardware or manpower. Sending each one to Claude would be slow and expensive, so
scraped tenders pass through this filter first. It is deliberately generous
(false positives are fine, Claude removes them); it only needs to avoid
false negatives for software and AI work.
"""

from __future__ import annotations

import re

# Phrases that strongly suggest AI / software development scope.
POSITIVE_PATTERNS = [
    r"\bartificial intelligence\b", r"\bA\.?I\.?\b(?!\s*(?:mbulance|r ?condition))", r"\bgen(?:erative)?[\s-]?ai\b",
    r"\bmachine learning\b", r"\bdeep learning\b", r"\bML\b", r"\bLLM", r"\blarge language model",
    r"\bchat ?bot", r"\bconversational\b", r"\bvirtual assistant", r"\bNLP\b", r"\bnatural language",
    r"\bspeech[\s-]to[\s-]text", r"\btext[\s-]to[\s-]speech", r"\bOCR\b", r"\btranslation (?:engine|platform|tool)",
    r"\bcomputer vision\b", r"\bimage (?:analytics|recognition|processing)", r"\bvideo analytics",
    r"\bfacial recognition", r"\bface recognition", r"\bANPR\b", r"\bobject detection",
    r"\bdata analytics\b", r"\banalytics\b", r"\bbig data\b", r"\bdata (?:lake|warehouse|platform|science)",
    r"\bbusiness intelligence\b", r"\bdashboard", r"\bpredictive\b", r"\bdecision support",
    r"\bsoftware\b", r"\bapplication development", r"\bapp development", r"\bweb ?(?:site|portal|application|app)",
    r"\bportal\b", r"\bmobile (?:app|application)", r"\bandroid\b", r"\biOS\b", r"\bERP\b", r"\bCRM\b",
    r"\bHRMS\b", r"\be-?governance", r"\be-?office\b", r"\bMIS\b", r"\bIT (?:system|solution|project|services)",
    r"\bsystem integrat", r"\bdigiti[sz]ation", r"\bdigital (?:platform|transformation|solution)",
    r"\bcloud\b", r"\bSaaS\b", r"\bAPI\b", r"\bdevelopment,? (?:operation|implementation|maintenance)",
    r"\bdesign,? develop", r"\bdevelop(?:ment)? of .{0,40}(?:system|platform|software|application|portal)",
    r"\bcustomi[sz]ation", r"\bGIS\b", r"\bblockchain", r"\bIoT\b", r"\bcommand (?:and|&) control",
    r"\bRFP\b.{0,60}(?:system|software|platform|solution|agency)", r"\bselection of (?:agency|SI|system integrator)",
]

# Phrases that indicate the tender is clearly something else. A tender is only
# dropped when it matches one of these AND no strong positive phrase.
NEGATIVE_PATTERNS = [
    r"\bconstruction of\b", r"\bcivil work", r"\broad\b", r"\bbridge\b", r"\bbuilding work", r"\brepair(?:s)? (?:of|to) (?:road|building|drain)",
    r"\bdrain(?:age)?\b", r"\bpipeline\b", r"\bwater supply\b", r"\bsewer", r"\bculvert", r"\bplastering", r"\bpainting\b",
    r"\bsupply of (?:furniture|stationery|medicine|drugs|food|uniform|vehicle|cement|steel)", r"\bcatering\b",
    r"\bhousekeeping\b", r"\bsecurity guard", r"\bmanpower supply", r"\boutsourc(?:ed|ing) (?:staff|manpower)",
    r"\bhiring of (?:vehicle|taxi|car|bus)", r"\belectrification\b", r"\btransformer\b", r"\bsubstation\b",
    r"\bdesilting", r"\bfencing\b", r"\bboundary wall", r"\bplantation\b", r"\bscrap\b", r"\bauction\b",
]

STRONG_POSITIVE_PATTERNS = [
    r"\bartificial intelligence\b", r"\bgen(?:erative)?[\s-]?ai\b", r"\bmachine learning\b", r"\bchat ?bot",
    r"\bsoftware development\b", r"\bapplication development\b", r"\bmobile app", r"\bweb (?:portal|application)",
    r"\bcomputer vision\b", r"\bdata analytics\b", r"\bLLM", r"\bNLP\b", r"\bERP\b",
]

_POS = re.compile("|".join(POSITIVE_PATTERNS), re.IGNORECASE)
_NEG = re.compile("|".join(NEGATIVE_PATTERNS), re.IGNORECASE)
_STRONG = re.compile("|".join(STRONG_POSITIVE_PATTERNS), re.IGNORECASE)


def is_candidate(text: str) -> bool:
    """Return True if a tender's title/description might be AI or software development."""
    if not text:
        return False
    if _STRONG.search(text):
        return True
    if not _POS.search(text):
        return False
    return not _NEG.search(text)


def matched_keywords(text: str) -> list[str]:
    return sorted({m.group(0).strip().lower() for m in _POS.finditer(text or "")})


# Search terms used by portals that support keyword search (GeM, CPPP search, etc.).
SEARCH_TERMS = [
    "artificial intelligence",
    "generative AI",
    "machine learning",
    "chatbot",
    "computer vision",
    "data analytics",
    "software development",
    "application development",
    "mobile app",
    "web portal",
    "ERP",
]

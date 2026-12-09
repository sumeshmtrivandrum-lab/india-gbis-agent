"""Data models shared across scrapers, storage, classification and email."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

PortalHealth = Literal[
    "ok", "empty", "captcha", "login_required", "blocked", "maintenance", "timeout", "error", "disabled"
]


@dataclass
class PortalConfig:
    id: str
    name: str
    state: str
    kind: str
    base_url: str
    enabled: bool = True
    max_pages: Optional[int] = None
    options: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PortalConfig":
        known = {"id", "name", "state", "kind", "base_url", "enabled", "max_pages"}
        missing = [k for k in ("id", "name", "state", "kind", "base_url") if not data.get(k)]
        if missing:
            raise ValueError(f"Portal entry {data!r} is missing: {', '.join(missing)}")
        options = dict(data.get("options") or {})
        options.update({k: v for k, v in data.items() if k not in known and k != "options"})
        return cls(
            id=str(data["id"]),
            name=str(data["name"]),
            state=str(data["state"]),
            kind=str(data["kind"]),
            base_url=str(data["base_url"]).rstrip("/"),
            enabled=bool(data.get("enabled", True)),
            max_pages=data.get("max_pages"),
            options=options,
        )


def _clean(text: Optional[str]) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


@dataclass
class RawTender:
    """A tender as scraped from a listing (and optionally its detail page)."""

    portal_id: str
    portal_name: str
    state: str
    title: str
    tender_ref_no: str = ""
    tender_id: str = ""
    organisation: str = ""
    published_date: str = ""
    closing_date: str = ""
    opening_date: str = ""
    url: str = ""
    search_url: str = ""
    detail_text: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.title = _clean(self.title)
        self.tender_ref_no = _clean(self.tender_ref_no)
        self.tender_id = _clean(self.tender_id)
        self.organisation = _clean(self.organisation)
        self.published_date = _clean(self.published_date)
        self.closing_date = _clean(self.closing_date)
        self.opening_date = _clean(self.opening_date)
        if not self.tender_ref_no:
            # Fall back to the portal's tender id, then to a stable hash, so the
            # (portal_id, tender_ref_no) dedupe key always exists.
            self.tender_ref_no = self.tender_id or self.fingerprint()

    def fingerprint(self) -> str:
        basis = "|".join([self.portal_id, self.title.lower(), self.organisation.lower(), self.url])
        return "H-" + hashlib.sha1(basis.encode("utf-8")).hexdigest()[:16]

    def text_for_llm(self, max_detail_chars: int = 2500) -> str:
        parts = [
            f"Portal: {self.portal_name} ({self.portal_id})",
            f"Portal state/UT: {self.state}",
            f"Title: {self.title}",
            f"Reference no: {self.tender_ref_no}",
        ]
        if self.tender_id:
            parts.append(f"Tender ID: {self.tender_id}")
        if self.organisation:
            parts.append(f"Organisation: {self.organisation}")
        if self.published_date:
            parts.append(f"Published: {self.published_date}")
        if self.closing_date:
            parts.append(f"Bid submission closing: {self.closing_date}")
        if self.opening_date:
            parts.append(f"Bid opening: {self.opening_date}")
        for key, value in self.extra.items():
            if value and isinstance(value, (str, int, float)) and len(str(value)) < 400:
                parts.append(f"{key}: {value}")
        if self.detail_text:
            parts.append("Detail page text: " + _clean(self.detail_text)[:max_detail_chars])
        return "\n".join(parts)


@dataclass
class PortalStatus:
    portal_id: str
    portal_name: str
    state: str
    status: PortalHealth
    tenders_found: int = 0
    message: str = ""
    duration_s: float = 0.0


# ---------------------------------------------------------------------------
# Claude structured output schema
# ---------------------------------------------------------------------------

Category = Literal[
    "generative_ai",
    "ai_ml",
    "chatbot_nlp",
    "computer_vision",
    "data_analytics",
    "custom_software",
    "not_relevant",
]

ExclusionReason = Literal[
    "none",
    "hardware_supply",
    "manpower_outsourcing",
    "civil_or_electrical_works",
    "other_non_software",
]


class TenderAssessment(BaseModel):
    candidate_id: int = Field(description="The candidate_id given in the input for this tender.")
    is_relevant: bool = Field(
        description="True only if the core deliverable is AI/ML/GenAI/NLP/CV/analytics work or "
        "custom software (web, mobile, enterprise application) development."
    )
    exclusion_reason: ExclusionReason = Field(
        description="Why it is not relevant; 'none' when is_relevant is true."
    )
    category: Category
    relevance_score: int = Field(
        description="Integer 1-10. 8-10: AI/GenAI/ML/NLP/CV is the core deliverable. "
        "6-7: custom software/app/portal/analytics development. 1-5: weak or incidental software scope."
    )
    state: str = Field(description="Indian state/UT where the buyer is located, or 'Central' for central bodies.")
    department: str = Field(description="Buying department / organisation, as stated in the tender.")
    title: str = Field(description="Clean, human-readable tender title.")
    reference_number: str
    estimated_value: Optional[str] = Field(
        default=None, description="Estimated tender value as stated (keep currency), or null if not stated."
    )
    emd: Optional[str] = Field(default=None, description="EMD amount/exemption as stated, or null.")
    submission_deadline: Optional[str] = Field(
        default=None, description="Bid submission closing date/time as stated, or null."
    )
    key_technical_scope: str = Field(
        description="One or two sentences on what must be built or delivered. Only facts from the input."
    )
    eligibility_highlights: Optional[str] = Field(
        default=None, description="Key eligibility (turnover, experience, certifications) if stated, else null."
    )
    msme_startup_exemption: Optional[str] = Field(
        default=None, description="MSME / Startup / EMD / experience exemptions if stated, else null."
    )


class BatchAssessment(BaseModel):
    assessments: list[TenderAssessment]


@dataclass
class ClassifiedTender:
    raw: RawTender
    assessment: TenderAssessment

    @property
    def score(self) -> int:
        return max(1, min(10, int(self.assessment.relevance_score)))

    @property
    def direct_url(self) -> str:
        return self.raw.url or self.raw.search_url

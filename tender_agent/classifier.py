"""Claude-based relevance filter and field extraction using Structured Outputs."""

from __future__ import annotations

import asyncio
import logging
from typing import Sequence

import anthropic

from .config import Settings
from .models import BatchAssessment, ClassifiedTender, RawTender, TenderAssessment

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You screen Indian government procurement tenders for a company that builds AI and custom software.

For each tender in the input, decide whether its core deliverable is software or AI work, score it, and extract details.

Relevant (is_relevant = true):
- Generative AI, LLM applications, AI/ML models, predictive analytics, recommendation systems.
- Chatbots, voice bots, NLP, speech, OCR, translation systems.
- Computer vision: video analytics, ANPR, face recognition, image analysis software.
- Data analytics platforms, dashboards, BI, data lakes, MIS with real development work.
- Custom web portals, mobile apps, enterprise applications (ERP/CRM/HRMS/e-governance), system integration where building or customising software is the main scope.

Not relevant (is_relevant = false), with the matching exclusion_reason:
- hardware_supply: buying computers, servers, CCTV cameras, networking, printers, licences, AMC of hardware, where software is incidental.
- manpower_outsourcing: deploying staff, data-entry operators, IT support personnel, FMS manpower.
- civil_or_electrical_works: construction, repairs, electrification, roads, buildings.
- other_non_software: everything else (consumables, vehicles, events, training-only, printing, audits).
Mixed tenders count as relevant only if software/AI development is a substantial part of the scope.

relevance_score (integer 1-10):
- 9-10: AI/GenAI/ML/NLP/CV is the central deliverable.
- 8: AI is a major, explicit component of a larger software project.
- 6-7: custom software, app, portal, analytics or ERP development without a central AI component.
- 3-5: software is present but minor, or the scope is too vague to judge.
- 1-2: not software.

Extraction rules:
- Use only facts present in the input. Never invent values, amounts, dates or URLs. Use null when a value is not stated.
- Keep amounts and dates as written, including currency.
- state: the Indian state/UT of the buyer; use the portal's state when unclear, or "Central" for central ministries and CPSEs.
- key_technical_scope: one or two plain sentences on what must be built or delivered.
- Return exactly one assessment per input tender, with the same candidate_id."""


def _format_batch(batch: Sequence[RawTender]) -> str:
    blocks = []
    for i, tender in enumerate(batch):
        blocks.append(f"<tender candidate_id=\"{i}\">\n{tender.text_for_llm()}\n</tender>")
    return "Assess these tenders:\n\n" + "\n\n".join(blocks)


class TenderClassifier:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key, max_retries=4, timeout=300.0)
        self.sem = asyncio.Semaphore(max(1, settings.claude_max_concurrency))
        self.failed_batches = 0
        self.input_tokens = 0
        self.output_tokens = 0

    async def classify(self, tenders: Sequence[RawTender]) -> list[ClassifiedTender]:
        size = max(1, self.settings.claude_batch_size)
        batches = [list(tenders[i:i + size]) for i in range(0, len(tenders), size)]
        results = await asyncio.gather(*(self._classify_batch(b) for b in batches))
        return [item for batch in results for item in batch]

    async def _classify_batch(self, batch: list[RawTender]) -> list[ClassifiedTender]:
        async with self.sem:
            try:
                response = await self.client.messages.parse(
                    model=self.settings.claude_model,
                    max_tokens=16000,
                    system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
                    messages=[{"role": "user", "content": _format_batch(batch)}],
                    output_format=BatchAssessment,
                )
            except anthropic.AuthenticationError:
                raise
            except anthropic.NotFoundError as exc:
                raise SystemExit(f"Claude model {self.settings.claude_model!r} not found: {exc}") from exc
            except anthropic.RateLimitError as exc:
                log.error("Claude rate limit hit after retries; batch left for next run: %s", exc)
                self.failed_batches += 1
                return []
            except anthropic.APIStatusError as exc:
                log.error("Claude API error %s; batch left for next run: %s", exc.status_code, exc.message)
                self.failed_batches += 1
                return []
            except anthropic.APIConnectionError as exc:
                log.error("Could not reach Claude API; batch left for next run: %s", exc)
                self.failed_batches += 1
                return []

        self.input_tokens += response.usage.input_tokens
        self.output_tokens += response.usage.output_tokens
        if response.stop_reason == "refusal":
            log.warning("Claude declined a batch of %d tenders; skipping it", len(batch))
            self.failed_batches += 1
            return []
        if response.stop_reason == "max_tokens" or response.parsed_output is None:
            if len(batch) > 1:
                mid = len(batch) // 2
                log.warning("Batch output truncated; splitting %d tenders into two batches", len(batch))
                left, right = await asyncio.gather(self._classify_batch(batch[:mid]), self._classify_batch(batch[mid:]))
                return left + right
            self.failed_batches += 1
            return []

        out: list[ClassifiedTender] = []
        by_id: dict[int, TenderAssessment] = {a.candidate_id: a for a in response.parsed_output.assessments}
        for i, tender in enumerate(batch):
            a = by_id.get(i)
            if a is None:
                log.warning("No assessment returned for %s / %s", tender.portal_id, tender.tender_ref_no)
                continue
            # Identity fields come from the scraper, never from the model.
            a.relevance_score = max(1, min(10, int(a.relevance_score)))
            a.reference_number = tender.tender_ref_no
            if not a.submission_deadline and tender.closing_date:
                a.submission_deadline = tender.closing_date
            if not a.estimated_value and tender.extra.get("estimated_value"):
                a.estimated_value = str(tender.extra["estimated_value"])
            if not a.emd and tender.extra.get("emd"):
                a.emd = str(tender.extra["emd"])
            out.append(ClassifiedTender(tender, a))
        return out

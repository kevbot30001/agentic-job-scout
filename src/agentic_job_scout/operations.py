from __future__ import annotations

import hashlib
import re
from collections.abc import Awaitable, Callable
from typing import Any

from agentic_sdk.contracts import (
    AnalysisLevel,
    CoverageInfo,
    Evidence,
    ReportEnvelope,
    ReportItem,
    ReportOutcome,
    SourceFailure,
    SourceReference,
    utcnow,
)
from agentic_sdk.contracts.run import RunResult
from agentic_sdk.wrapper import RunContext

from .sources.base import RawPosting
from .sources.lever import LeverFetchResult, fetch_lever_site
from .state import JobScoutState

SERVICE_ID = "job-scout"
SUPPORTED_OPERATIONS = ["collect_and_report"]
OPERATION_INPUT_SCHEMAS: dict[str, dict[str, Any]] = {
    "collect_and_report": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "max_items": {"type": "integer", "minimum": 1, "maximum": 50},
            "include_previously_seen": {"type": "boolean", "default": False},
        },
    }
}
LeverFetcher = Callable[..., Awaitable[LeverFetchResult]]


def _contains(text: str, phrase: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(phrase.strip()) + r"(?!\w)", text, re.I))


def _item_id(posting: RawPosting) -> str:
    digest = hashlib.sha256(f"{posting.source_id}:{posting.external_id}".encode()).hexdigest()[:24]
    return f"job-scout:lever:{digest}"


def score_posting(posting: RawPosting, config: dict[str, Any]) -> tuple[float, list[str]] | None:
    """Apply explicit hard filters, then transparent lexical fit scoring."""
    profile = config["profile"]
    criteria = config.get("criteria") or {}
    title = posting.title
    body = f"{title} {posting.description}"
    if not title or any(_contains(body, term) for term in criteria.get("excluded_keywords", [])):
        return None
    titles = criteria.get("titles") or []
    matched_titles = [term for term in titles if _contains(title, term)]
    if titles and not matched_titles:
        return None
    locations = profile.get("locations") or []
    workplace = str(posting.raw.get("workplace_type") or "").lower()
    if locations and posting.location:
        location_match = any(_contains(posting.location, place) for place in locations)
        if not location_match and not (profile.get("remote_ok", True) and workplace == "remote"):
            return None

    skills = profile["skills"]
    matched_skills = [term for term in skills if _contains(body, term)]
    keywords = criteria.get("keywords") or []
    matched_keywords = [term for term in keywords if _contains(body, term)]
    title_score = 1.0 if matched_titles else 0.0
    if not titles:
        title_score = sum(_contains(title, term) for term in skills) / len(skills)
    skill_score = len(matched_skills) / len(skills)
    keyword_score = len(matched_keywords) / len(keywords) if keywords else skill_score
    score = round(0.45 * title_score + 0.40 * skill_score + 0.15 * keyword_score, 4)
    reasons = [f"Title match: {', '.join(matched_titles) or 'none'}"] if titles else []
    reasons.append(f"Profile skills mentioned: {', '.join(matched_skills) or 'none'}")
    if keywords:
        reasons.append(f"Criteria keywords mentioned: {', '.join(matched_keywords) or 'none'}")
    return score, reasons


class JobScoutAgent:
    def __init__(
        self, state: JobScoutState, *, lever_fetcher: LeverFetcher = fetch_lever_site
    ) -> None:
        self.state = state
        self._fetch_lever = lever_fetcher

    async def on_success(self, ctx: RunContext, result: RunResult) -> None:
        await self.state.mark_reported(ctx.instance_id, [item.id for item in result.report.items])

    async def collect_and_report(self, ctx: RunContext) -> ReportEnvelope:
        await self.state.initialize()
        config = ctx.config
        source_config = (config.get("sources") or {}).get("lever") or {}
        sites = source_config.get("sites", []) if source_config.get("enabled") else []
        checked: list[str] = []
        failed: list[SourceFailure] = []
        warnings: list[str] = []
        postings: list[RawPosting] = []
        for site in sites:
            source_id = f"lever:{site.get('region', 'global')}:{site['slug']}"
            checked.append(source_id)
            try:
                result = await self._fetch_lever(site["slug"], region=site.get("region", "global"))
                postings.extend(result.postings)
                if result.truncated:
                    warnings.append(f"{source_id} hit the 1000-posting collection limit.")
            except Exception as exc:
                failed.append(
                    SourceFailure(
                        source_id=source_id,
                        error=(str(exc) or exc.__class__.__name__)[:500],
                        retryable=True,
                    )
                )
        if not checked:
            warnings.append("No live job source is enabled; configure explicit Lever sites.")
        if postings and (config.get("criteria") or {}).get("max_age_days"):
            warnings.append(
                "Posting age could not be verified: the Lever list API does not "
                "document a publication date."
            )
        if postings and (config.get("criteria") or {}).get("seniority"):
            warnings.append("Configured seniority could not be verified from Lever metadata.")
        if postings and config["profile"].get("years_experience") is not None:
            warnings.append("Years-of-experience requirements were not verified.")
        if postings and (config.get("ranking") or {}).get("priorities"):
            warnings.append("Free-text ranking priorities were not used by lexical scoring.")
        if postings and any(posting.location is None for posting in postings):
            warnings.append("Some posting locations are unknown; location filtering is incomplete.")
        if postings and ctx.collection_window is not None:
            warnings.append("Collection window could not be enforced without publication dates.")
        unique = {_item_id(posting): posting for posting in postings}
        scored: list[tuple[str, RawPosting, float, list[str]]] = []
        for item_id, posting in unique.items():
            assessment = score_posting(posting, config)
            if assessment is not None and assessment[0] >= (config.get("ranking") or {}).get(
                "min_fit_score", 0.5
            ):
                scored.append((item_id, posting, *assessment))
        scored.sort(key=lambda row: (-row[2], row[0]))
        if not ctx.operation_input.get("include_previously_seen", False):
            seen = await self.state.reported_ids(ctx.instance_id, [row[0] for row in scored])
            scored = [row for row in scored if row[0] not in seen]
        limit = min(
            ctx.operation_input.get("max_items", 50),
            (config.get("ranking") or {}).get("max_items", 10),
        )
        items = [
            ReportItem(
                id=item_id,
                type="job",
                title=f"{posting.title} — {posting.company}",
                source_url=posting.source_url,
                relevance=f"Deterministic lexical fit {score:.2f}. " + "; ".join(reasons),
                evidence=[
                    Evidence(kind="posting_text", text=posting.title, source_url=posting.source_url)
                ],
                analysis_level=AnalysisLevel.NOT_APPLICABLE,
                service_fields={
                    "company": posting.company,
                    "location": posting.location,
                    "workplace_type": posting.raw.get("workplace_type"),
                    "fit_score": score,
                    "assessment_method": "explicit-filters-and-lexical-fit-v1",
                },
            )
            for item_id, posting, score, reasons in scored[:limit]
        ]
        now = utcnow()
        outcome = (
            ReportOutcome.PARTIAL
            if warnings or failed
            else ReportOutcome.NEW_RESULTS
            if items
            else ReportOutcome.NO_NEW_RESULTS
        )
        return ReportEnvelope(
            run_id=ctx.run_id,
            title=f"Job Scout — {config['profile']['label']}",
            outcome=outcome,
            recap=f"{len(items)} job(s) selected from {len(unique)} unique postings.",
            highlights=[item.title for item in items[:3]],
            coverage=CoverageInfo(
                sources_checked=checked,
                sources_failed=failed,
                items_examined=len(unique),
                notes=["Hard filters and transparent lexical fit; no model calls."],
            ),
            sections=[],
            items=items,
            warnings=warnings,
            source_references=[
                SourceReference(
                    id=source_id,
                    title="Lever public postings API",
                    url="https://api.lever.co/",
                    retrieved_at=now,
                )
                for source_id in checked
            ],
            generated_at=now,
            collection_window=ctx.collection_window,
        )

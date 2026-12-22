"""Report items and the report envelope.

``service_fields`` of a ``job`` item is the contract with the platform's Job
Scout views (see docs/design.md, "Report items"). Keys are stable; new keys may
be added, existing ones are not renamed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from agentic_sdk.contracts import (
    AnalysisLevel,
    CollectionWindow,
    CoverageInfo,
    Evidence,
    ItemDates,
    ReportEnvelope,
    ReportItem,
    ReportOutcome,
    ReportSection,
    SourceReference,
)

from .normalize import Posting, stable_hash
from .schemas import Screening

SOURCE_LABELS = {
    "greenhouse": "Greenhouse",
    "lever": "Lever",
    "ashby": "Ashby",
    "workday": "Workday",
    "amazon": "Amazon Jobs",
    "mycareersfuture": "MyCareersFuture",
    "page": "Company page",
    "pasted": "Pasted text",
}
SOURCE_URLS = {
    "greenhouse": "https://developers.greenhouse.io/job-board.html",
    "lever": "https://github.com/lever/postings-api",
    "ashby": "https://developers.ashbyhq.com/docs/public-job-posting-api",
    "workday": "https://www.workday.com/",
    "amazon": "https://www.amazon.jobs/",
    "mycareersfuture": "https://www.mycareersfuture.gov.sg/",
}


def item_id(job_id: str) -> str:
    return f"job-scout:job:{job_id}"


def job_id_from_item(value: str) -> str | None:
    prefix = "job-scout:job:"
    return value[len(prefix) :] if value.startswith(prefix) else None


def stars_for(fit: int) -> int:
    return max(1, min(5, round((fit - 4) / 1.2))) if fit > 4 else 1


@dataclass(slots=True)
class Selected:
    posting: Posting
    job_id: str
    screening: Screening
    secondary: bool
    watched: bool
    flags: list[str]
    matched: str | None = None
    brief: dict[str, Any] | None = None
    questions: list[dict[str, Any]] = field(default_factory=list)
    first_seen_at: datetime | None = None
    reposted: bool = False


def _salary_fields(posting: Posting, override: Any = None) -> dict[str, Any] | None:
    salary = override or posting.salary
    return salary.to_json() if salary else None


def make_job_item(selected: Selected, *, now: datetime, pick: str) -> ReportItem:
    posting = selected.posting
    brief = dict(selected.brief or {})
    deadline = brief.pop("_deadline", None) or posting.deadline_at
    salary = brief.pop("_salary", None)
    workplace = brief.pop("_workplace", None) or posting.workplace
    fit = selected.screening.fit
    flags = list(selected.flags)
    if selected.watched:
        flags.append("watched")
    if selected.reposted:
        flags.append("reposted")
    if deadline and (deadline - now).days <= 7:
        flags.append("closing_soon")
    if posting.extra.get("posted_by_agency"):
        flags.append("agency")
    if posting.posted_at and (now - posting.posted_at).days <= 3:
        flags.append("new")
    evidence = [
        Evidence(kind="requirement", text=req["quote"], source_url=posting.url)
        for req in brief.get("requirements", [])[:6]
        if req.get("quote")
    ]
    for breaker in selected.screening.dealbreakers[:2]:
        if breaker.quote:
            evidence.append(Evidence(kind="watch_out", text=breaker.quote, source_url=posting.url))
    fields: dict[str, Any] = {
        "pick": pick,
        "company": posting.company,
        "company_key": posting.company_key,
        "role_title": posting.title,
        "department": posting.department,
        "locations": [place.label for place in posting.places],
        "countries": sorted(posting.countries),
        "location_label": posting.location_label,
        "workplace": workplace,
        "employment_type": posting.employment_type,
        "seniority": posting.seniority,
        "seniority_is_guess": posting.seniority_is_guess,
        "salary": _salary_fields(posting, salary),
        "fit": {
            "score": fit,
            "role": selected.screening.role or selected.matched or "",
            "reason": selected.screening.reason,
            "seniority_fit": selected.screening.seniority_fit,
            "secondary": selected.secondary,
        },
        "flags": list(dict.fromkeys(flags)),
        "source": {
            "kind": posting.source,
            "label": SOURCE_LABELS.get(posting.source, posting.source),
            "board": posting.board,
        },
        "apply_url": posting.apply_url or posting.url,
        "first_seen_at": selected.first_seen_at.isoformat() if selected.first_seen_at else None,
        "analysis": "brief" if selected.brief else "screen",
        "description_excerpt": posting.description[:600],
        "has_description": bool(posting.description),
        "skills": list(posting.extra.get("skills") or [])[:12],
        "min_years_experience": posting.extra.get("minimum_years_experience"),
    }
    if selected.questions:
        fields["questions"] = selected.questions[:30]
    fields.update({k: v for k, v in brief.items() if not k.startswith("_")})
    relevance = brief.get("why_it_fits") or selected.screening.reason
    return ReportItem(
        id=item_id(selected.job_id),
        type="job",
        title=f"{posting.title} · {posting.company}",
        source_url=posting.url,
        dates=ItemDates(published_at=posting.posted_at, deadline_at=deadline),
        relevance=relevance,
        priority_stars=stars_for(fit),
        evidence=evidence,
        analysis_level=(
            AnalysisLevel.FULL_TEXT
            if selected.brief and posting.description
            else AnalysisLevel.METADATA_ONLY
            if not posting.description
            else AnalysisLevel.ABSTRACT_ONLY
        ),
        service_fields=fields,
    )


UPDATE_ORDER = {"deadline": 0, "closed": 1, "reopened": 2, "changed": 3, "follow_up": 4}


@dataclass(slots=True)
class Update:
    job_id: str
    posting: Posting
    kind: str  # deadline | closed | reopened | changed | follow_up
    headline: str
    detail: str
    status: str
    changes: list[dict[str, str]] = field(default_factory=list)
    deadline_at: datetime | None = None


def make_update_item(update: Update) -> ReportItem:
    posting = update.posting
    fields: dict[str, Any] = {
        "pick": "update",
        "kind": update.kind,
        "headline": update.headline,
        "detail": update.detail,
        "changes": update.changes[:8],
        "tracked_status": update.status,
        "job_item_id": item_id(update.job_id),
        "company": posting.company,
        "role_title": posting.title,
        "location_label": posting.location_label,
        "apply_url": posting.apply_url or posting.url,
        "source": {
            "kind": posting.source,
            "label": SOURCE_LABELS.get(posting.source, posting.source),
        },
    }
    if update.kind == "closed":
        fields["suggested_status"] = "closed"
    return ReportItem(
        # Its own id (the platform stores items by id, so reusing the job's id would
        # overwrite the job card); service_fields.job_item_id links it to the job.
        id=f"job-scout:update:{update.job_id}:{update.kind}",
        type="job_update",
        title=f"{posting.title} · {posting.company}",
        source_url=posting.url,
        dates=ItemDates(deadline_at=update.deadline_at),
        relevance=update.headline,
        evidence=[
            Evidence(kind="change", text=change["after"][:400], source_url=posting.url)
            for change in update.changes[:3]
            if change.get("after")
        ],
        service_fields=fields,
    )


def make_suggestion_item(name: str, key: str, url: str, jobs: list[str]) -> ReportItem:
    return ReportItem(
        id=f"job-scout:company:{stable_hash(key, 16)}",
        type="company_suggestion",
        title=name,
        source_url=url,
        relevance=f"{len(jobs)} good-fit postings this run: " + "; ".join(jobs[:3]),
        service_fields={
            "pick": "suggestion",
            "company": name,
            "company_key": key,
            "jobs": jobs[:5],
        },
    )


def build_report(
    *,
    run_id: str,
    label: str,
    items: list[ReportItem],
    coverage: CoverageInfo,
    warnings: list[str],
    window: CollectionWindow | None,
    generated_at: datetime,
    recap: str,
    highlights: list[str],
    sources: list[str],
    sections: list[ReportSection] | None = None,
    title: str | None = None,
) -> ReportEnvelope:
    failed = bool(coverage.sources_failed)
    if warnings or failed:
        outcome = ReportOutcome.PARTIAL
    elif items:
        outcome = ReportOutcome.NEW_RESULTS
    else:
        outcome = ReportOutcome.NO_NEW_RESULTS
    references = [
        SourceReference(
            id=kind,
            title=SOURCE_LABELS.get(kind, kind),
            url=SOURCE_URLS[kind],
            retrieved_at=generated_at,
        )
        for kind in sources
        if kind in SOURCE_URLS
    ]
    return ReportEnvelope(
        run_id=run_id,
        title=title or f"{label} — {generated_at:%d %b %Y}",
        outcome=outcome,
        recap=recap[:600],
        highlights=highlights[:5],
        coverage=coverage,
        sections=sections or [],
        items=items,
        warnings=warnings,
        source_references=references,
        generated_at=generated_at,
        collection_window=window,
    )

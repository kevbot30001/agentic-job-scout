"""Public company job boards: Greenhouse, Lever and Ashby.

All three publish every open posting of a company through a documented,
key-less JSON API, so a successful read is a *full board*: a posting missing
from two complete reads in a row has closed.
"""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from .base import BoardFetch, RawPosting, Salary
from .http import PoliteClient, SourceError

SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
LEVER_HOSTS = {"global": "api.lever.co", "eu": "api.eu.lever.co"}
LEVER_PAGE = 100
LEVER_MAX = 2000


def _check_slug(slug: str) -> str:
    if not SLUG_RE.match(slug):
        raise SourceError(f"invalid board slug {slug!r}", retryable=False)
    return slug


def parse_time(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, int | float):  # epoch milliseconds (Lever)
        return datetime.fromtimestamp(value / 1000, tz=UTC)
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


# --- Greenhouse ------------------------------------------------------------------


def _greenhouse_posting(slug: str, entry: dict[str, Any]) -> RawPosting | None:
    job_id = entry.get("id")
    url = entry.get("absolute_url")
    if job_id is None or not isinstance(url, str):
        return None
    metadata = {
        str(item.get("name") or "").lower(): item.get("value")
        for item in entry.get("metadata") or []
        if isinstance(item, dict)
    }
    workplace = str(metadata.get("location type") or metadata.get("workplace type") or "")
    location = ((entry.get("location") or {}).get("name") or "").strip()
    locations = tuple(
        part.strip() for part in re.split(r"[;|]", location) if part.strip()
    ) or tuple(office.get("name") for office in entry.get("offices") or [] if office.get("name"))
    departments = [d.get("name") for d in entry.get("departments") or [] if d.get("name")]
    return RawPosting(
        source="greenhouse",
        board=f"greenhouse:{slug}",
        external_id=str(job_id),
        title=str(entry.get("title") or "").strip(),
        company=str(entry.get("company_name") or slug).strip(),
        url=url,
        apply_url=url,
        description=html.unescape(str(entry.get("content") or "")),
        locations=tuple(dict.fromkeys(locations)),
        workplace=workplace or None,
        posted_at=parse_time(entry.get("first_published")),
        updated_at=parse_time(entry.get("updated_at")),
        deadline_at=parse_time(entry.get("application_deadline")),
        department=departments[0] if departments else None,
        extra={"questions": {"kind": "greenhouse", "slug": slug, "job_id": str(job_id)}},
    )


async def fetch_greenhouse(client: PoliteClient, slug: str) -> BoardFetch:
    slug = _check_slug(slug)
    board = f"greenhouse:{slug}"
    data = await client.get_json(
        f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", params={"content": "true"}
    )
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list):
        raise SourceError(f"{board}: unexpected response", retryable=False)
    postings = [p for p in (_greenhouse_posting(slug, e) for e in jobs if isinstance(e, dict)) if p]
    return BoardFetch(board=board, kind="full_board", postings=postings, complete=True)


async def fetch_greenhouse_job(client: PoliteClient, slug: str, job_id: str) -> RawPosting:
    """One posting, with its application form questions (``extra.questions_list``)."""
    slug = _check_slug(slug)
    data = await client.get_json(
        f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{quote(job_id)}",
        params={"questions": "true"},
    )
    posting = _greenhouse_posting(slug, data) if isinstance(data, dict) else None
    if posting is None:
        raise SourceError("greenhouse: unexpected response", retryable=False)
    questions = []
    for question in data.get("questions") or []:
        if not isinstance(question, dict) or not question.get("label"):
            continue
        types = [f.get("type") for f in question.get("fields") or [] if isinstance(f, dict)]
        questions.append(
            {
                "label": " ".join(str(question["label"]).split())[:300],
                "required": bool(question.get("required")),
                "type": _question_type(types),
            }
        )
    return RawPosting(
        **{
            **{name: getattr(posting, name) for name in posting.__slots__},
            "extra": {**posting.extra, "questions_list": questions},
        }
    )


def _question_type(types: list[Any]) -> str:
    if "input_file" in types:
        return "file"
    if "textarea" in types:
        return "long_text"
    if any(str(t).startswith("multi_value") for t in types):
        return "choice"
    return "short_text"


# --- Lever -------------------------------------------------------------------------


def _lever_salary(entry: dict[str, Any]) -> Salary | None:
    salary = entry.get("salaryRange")
    if not isinstance(salary, dict) or not (salary.get("min") or salary.get("max")):
        return None
    interval = str(salary.get("interval") or "").lower()
    period = "year" if "year" in interval else "month" if "month" in interval else None
    if "hour" in interval:
        period = "hour"
    return Salary(
        minimum=salary.get("min"),
        maximum=salary.get("max"),
        currency=salary.get("currency"),
        period=period,
        text="",
    )


def _lever_description(entry: dict[str, Any]) -> str:
    parts = [str(entry.get("description") or entry.get("descriptionPlain") or "")]
    for block in entry.get("lists") or []:
        if isinstance(block, dict):
            parts.append(f"<h3>{html.escape(str(block.get('text') or ''))}</h3>")
            parts.append(f"<ul>{block.get('content') or ''}</ul>")
    parts.append(str(entry.get("additional") or entry.get("additionalPlain") or ""))
    return "\n".join(part for part in parts if part)


async def fetch_lever(client: PoliteClient, slug: str, *, region: str = "global") -> BoardFetch:
    slug = _check_slug(slug)
    host = LEVER_HOSTS.get(region)
    if host is None:
        raise SourceError(f"unknown Lever region {region!r}", retryable=False)
    board = f"lever:{slug}" if region == "global" else f"lever-{region}:{slug}"
    postings: list[RawPosting] = []
    offset = 0
    while offset < LEVER_MAX:
        page = await client.get_json(
            f"https://{host}/v0/postings/{slug}",
            params={"mode": "json", "skip": offset, "limit": LEVER_PAGE},
        )
        if not isinstance(page, list):
            raise SourceError(f"{board}: unexpected response", retryable=False)
        for entry in page:
            if not isinstance(entry, dict) or not entry.get("id") or not entry.get("hostedUrl"):
                continue
            categories = (
                entry.get("categories") if isinstance(entry.get("categories"), dict) else {}
            )
            locations = categories.get("allLocations") or (
                [categories["location"]] if categories.get("location") else []
            )
            postings.append(
                RawPosting(
                    source="lever",
                    board=board,
                    external_id=str(entry["id"]),
                    title=str(entry.get("text") or "").strip(),
                    company=slug,
                    url=str(entry["hostedUrl"]),
                    apply_url=entry.get("applyUrl"),
                    description=_lever_description(entry),
                    locations=tuple(str(loc) for loc in locations if loc),
                    workplace=entry.get("workplaceType"),
                    employment_type=categories.get("commitment"),
                    posted_at=parse_time(entry.get("createdAt")),
                    salary=_lever_salary(entry),
                    department=categories.get("team"),
                )
            )
        offset += len(page)
        if len(page) < LEVER_PAGE:
            return BoardFetch(board=board, kind="full_board", postings=postings, complete=True)
    return BoardFetch(
        board=board,
        kind="full_board",
        postings=postings,
        complete=False,
        note=f"{board} has more than {LEVER_MAX} postings; the rest were not read.",
    )


# --- Ashby -------------------------------------------------------------------------

ASHBY_INTERVALS = {"1 YEAR": "year", "1 MONTH": "month", "1 HOUR": "hour"}


def _ashby_salary(entry: dict[str, Any]) -> Salary | None:
    compensation = entry.get("compensation")
    if not isinstance(compensation, dict):
        return None
    low: float | None = None
    high: float | None = None
    currency = period = None
    for tier in compensation.get("compensationTiers") or []:
        for component in (tier or {}).get("components") or []:
            if (component or {}).get("compensationType") != "Salary":
                continue
            currency = currency or component.get("currencyCode")
            period = period or ASHBY_INTERVALS.get(str(component.get("interval")))
            if component.get("currencyCode") != currency:
                continue
            if component.get("minValue") is not None:
                low = min(low, component["minValue"]) if low is not None else component["minValue"]
            if component.get("maxValue") is not None:
                high = (
                    max(high, component["maxValue"]) if high is not None else component["maxValue"]
                )
    if low is None and high is None:
        return None
    return Salary(
        minimum=low,
        maximum=high,
        currency=currency,
        period=period,
        text=str(compensation.get("scrapeableCompensationSalarySummary") or ""),
    )


async def fetch_ashby(client: PoliteClient, slug: str) -> BoardFetch:
    slug = _check_slug(slug)
    board = f"ashby:{slug}"
    data = await client.get_json(
        f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
        params={"includeCompensation": "true"},
    )
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list):
        raise SourceError(f"{board}: unexpected response", retryable=False)
    postings = []
    for entry in jobs:
        if not isinstance(entry, dict) or not entry.get("id") or entry.get("isListed") is False:
            continue
        locations = [entry.get("location")] + [
            (item or {}).get("location") for item in entry.get("secondaryLocations") or []
        ]
        address = ((entry.get("address") or {}).get("postalAddress") or {}).get("addressCountry")
        workplace = entry.get("workplaceType") or ("Remote" if entry.get("isRemote") else None)
        postings.append(
            RawPosting(
                source="ashby",
                board=board,
                external_id=str(entry["id"]),
                title=str(entry.get("title") or "").strip(),
                company=slug,
                url=str(entry.get("jobUrl") or f"https://jobs.ashbyhq.com/{slug}/{entry['id']}"),
                apply_url=entry.get("applyUrl"),
                description=str(
                    entry.get("descriptionHtml") or entry.get("descriptionPlain") or ""
                ),
                locations=tuple(
                    dict.fromkeys(
                        str(loc) + (f", {address}" if i == 0 and address else "")
                        for i, loc in enumerate(locations)
                        if loc
                    )
                ),
                workplace=workplace,
                employment_type=entry.get("employmentType"),
                posted_at=parse_time(entry.get("publishedAt")),
                salary=_ashby_salary(entry),
                department=entry.get("department"),
            )
        )
    return BoardFetch(board=board, kind="full_board", postings=postings, complete=True)

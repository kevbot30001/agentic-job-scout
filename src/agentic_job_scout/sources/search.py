"""Search-based sources: MyCareersFuture, Amazon Jobs and Workday career sites.

A search returns the postings that match a query, not a whole board, so a
posting missing from a search result says nothing about whether it closed.
None of these APIs is formally documented; each was probed on 19 Dec 2026 and
every parser is defensive. Requests are slow and few on purpose (Workday in
particular rate-limits quickly).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlparse

from .ats import parse_time
from .base import BoardFetch, RawPosting, Salary
from .http import PoliteClient, SourceError

# --- MyCareersFuture (Singapore) ------------------------------------------------------

MCF_API = "https://api.mycareersfuture.gov.sg/v2/jobs"
MCF_PERIODS = {"monthly": "month", "annually": "year", "annual": "year", "hourly": "hour"}


def _mcf_date(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)[:10]).replace(tzinfo=UTC)
    except ValueError:
        return None


def mcf_posting(entry: dict[str, Any]) -> RawPosting | None:
    uuid = entry.get("uuid")
    if not uuid:
        return None
    meta = entry.get("metadata") or {}
    salary_data = entry.get("salary") or {}
    salary = None
    if not meta.get("isHideSalary") and (salary_data.get("minimum") or salary_data.get("maximum")):
        kind = str(((salary_data.get("type") or {}).get("salaryType")) or "").lower()
        salary = Salary(
            minimum=salary_data.get("minimum"),
            maximum=salary_data.get("maximum"),
            currency="SGD",
            period=MCF_PERIODS.get(kind, "month"),
        )
    hiring = (entry.get("hiringCompany") or {}).get("name")
    posted_by = (entry.get("postedCompany") or {}).get("name")
    address = entry.get("address") or {}
    overseas = address.get("isOverseas")
    location = "Overseas" if overseas else "Singapore"
    if address.get("district") or address.get("street"):
        location = "Singapore"
    flexible = [
        str(item.get("flexibleWorkArrangement") or "").lower()
        for item in entry.get("flexibleWorkArrangements") or []
        if isinstance(item, dict)
    ]
    expiry = _mcf_date(meta.get("expiryDate"))
    return RawPosting(
        source="mycareersfuture",
        board="mycareersfuture",
        external_id=str(uuid),
        title=str(entry.get("title") or "").strip(),
        company=str(hiring or posted_by or "Unknown employer").strip(),
        url=str(meta.get("jobDetailsUrl") or f"https://www.mycareersfuture.gov.sg/job/{uuid}"),
        apply_url=str(meta.get("jobDetailsUrl") or "") or None,
        description=str(entry.get("description") or ""),
        locations=(location,),
        workplace="hybrid" if any("hybrid" in f or "home" in f for f in flexible) else None,
        employment_type=", ".join(
            str(t.get("employmentType")) for t in entry.get("employmentTypes") or [] if t
        )
        or None,
        seniority=", ".join(str(p.get("position")) for p in entry.get("positionLevels") or [] if p)
        or None,
        posted_at=_mcf_date(meta.get("newPostingDate") or meta.get("originalPostingDate")),
        updated_at=parse_time(meta.get("updatedAt")),
        # The listing's expiry is when it leaves the portal, not an application deadline.
        deadline_at=None,
        salary=salary,
        extra={
            "skills": [s.get("skill") for s in entry.get("skills") or [] if s.get("skill")][:30],
            "minimum_years_experience": entry.get("minimumYearsExperience"),
            "listing_expires_at": expiry.isoformat() if expiry else None,
            "posted_by_agency": bool(meta.get("isPostedOnBehalf"))
            or (bool(hiring) and hiring != posted_by),
            "applications": meta.get("totalNumberJobApplication"),
        },
    )


async def search_mycareersfuture(
    client: PoliteClient, query: str, *, max_results: int = 200, page_size: int = 100
) -> BoardFetch:
    board = "mycareersfuture"
    postings: list[RawPosting] = []
    page = 0
    total: int | None = None
    while len(postings) < max_results:
        data = await client.get_json(
            MCF_API,
            params={
                "search": query,
                "limit": page_size,
                "page": page,
                "sortBy": "new_posting_date",
            },
        )
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list):
            raise SourceError("MyCareersFuture: unexpected response", retryable=True)
        total = data.get("total") if isinstance(data.get("total"), int) else total
        postings.extend(p for p in (mcf_posting(e) for e in results if isinstance(e, dict)) if p)
        page += 1
        if len(results) < page_size or (total is not None and page * page_size >= total):
            break
    return BoardFetch(board=board, kind="search", postings=postings[:max_results], complete=True)


async def fetch_mycareersfuture_job(client: PoliteClient, uuid: str) -> RawPosting | None:
    if not re.fullmatch(r"[0-9a-f]{32}", uuid):
        raise SourceError("invalid MyCareersFuture job id", retryable=False)
    try:
        data = await client.get_json(f"{MCF_API}/{uuid}")
    except SourceError as exc:
        if exc.status in {404, 410}:
            return None
        raise
    return mcf_posting(data) if isinstance(data, dict) else None


# --- Amazon Jobs ------------------------------------------------------------------------


def _amazon_date(value: Any) -> datetime | None:
    try:
        return datetime.strptime(str(value).strip(), "%B %d, %Y").replace(tzinfo=UTC)
    except ValueError:
        return None


def amazon_posting(entry: dict[str, Any]) -> RawPosting | None:
    path = entry.get("job_path")
    job_id = entry.get("id_icims") or entry.get("id")
    if not path or not job_id:
        return None
    url = "https://www.amazon.jobs" + str(path)
    description = "\n".join(
        part
        for part in (
            str(entry.get("description") or ""),
            "<h3>Basic qualifications</h3>" + str(entry.get("basic_qualifications") or ""),
            "<h3>Preferred qualifications</h3>" + str(entry.get("preferred_qualifications") or ""),
        )
        if part
    )
    schedule = str(entry.get("job_schedule_type") or "")
    return RawPosting(
        source="amazon",
        board="amazon",
        external_id=str(job_id),
        title=str(entry.get("title") or "").strip(),
        company=str(entry.get("company_name") or "Amazon").strip() or "Amazon",
        url=url,
        apply_url=entry.get("url_next_step") or url,
        description=description,
        locations=tuple(
            dict.fromkeys(
                str(loc) for loc in [entry.get("normalized_location"), entry.get("location")] if loc
            )
        )[:1],
        employment_type="internship" if entry.get("is_intern") else (schedule or None),
        posted_at=_amazon_date(entry.get("posted_date")),
        department=entry.get("job_category"),
        extra={
            "basic_qualifications": entry.get("basic_qualifications"),
            "preferred_qualifications": entry.get("preferred_qualifications"),
            "country_code": entry.get("country_code"),
        },
    )


async def search_amazon(
    client: PoliteClient,
    query: str,
    *,
    countries: list[str],
    max_results: int = 200,
    page_size: int = 100,
) -> BoardFetch:
    postings: list[RawPosting] = []
    offset = 0
    params: list[tuple[str, str | int]] = [("base_query", query), ("sort", "recent")]
    params += [("normalized_country_code[]", code) for code in countries]
    while len(postings) < max_results:
        data = await client.get_json(
            "https://www.amazon.jobs/en/search.json",
            params=[*params, ("result_limit", page_size), ("offset", offset)],
        )
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, list):
            raise SourceError("Amazon Jobs: unexpected response", retryable=True)
        postings.extend(p for p in (amazon_posting(e) for e in jobs if isinstance(e, dict)) if p)
        offset += len(jobs)
        hits = data.get("hits") if isinstance(data.get("hits"), int) else 0
        if len(jobs) < page_size or offset >= hits:
            break
    return BoardFetch(board="amazon", kind="search", postings=postings[:max_results], complete=True)


# --- Workday career sites --------------------------------------------------------------

WORKDAY_HOST_RE = re.compile(r"^[a-z0-9-]+\.wd\d+\.myworkdayjobs\.com$")
POSTED_RE = re.compile(r"(\d+)\+?\s+Days?\s+Ago", re.I)


def workday_base(tenant: str, host: str, site: str) -> str:
    if not WORKDAY_HOST_RE.match(host) or not re.fullmatch(r"[A-Za-z0-9_-]+", site):
        raise SourceError("invalid Workday site", retryable=False)
    if not re.fullmatch(r"[a-z0-9-]+", tenant):
        raise SourceError("invalid Workday tenant", retryable=False)
    return f"https://{host}/wday/cxs/{tenant}/{site}"


def _workday_posted(text: Any, now: datetime) -> datetime | None:
    value = str(text or "")
    if "today" in value.lower():
        return now
    if "yesterday" in value.lower():
        return now - timedelta(days=1)
    match = POSTED_RE.search(value)
    if match and "+" not in value:
        return now - timedelta(days=int(match.group(1)))
    return None


def _location_from_path(path: str) -> str | None:
    # /job/Singapore-Singapore-Suntec-Tower/AI-Research-Scientist_JR2015372
    parts = path.strip("/").split("/")
    if len(parts) >= 3 and parts[0] == "job":
        return parts[1].replace("-", " ")
    return None


async def search_workday(
    client: PoliteClient,
    *,
    company: str,
    tenant: str,
    host: str,
    site: str,
    query: str,
    max_results: int = 60,
    page_size: int = 20,
    now: datetime | None = None,
) -> BoardFetch:
    base = workday_base(tenant, host, site)
    board = f"workday:{tenant}"
    now = now or datetime.now(UTC)
    postings: list[RawPosting] = []
    offset = 0
    while len(postings) < max_results:
        data = await client.post_json(
            f"{base}/jobs",
            {"appliedFacets": {}, "limit": page_size, "offset": offset, "searchText": query},
        )
        jobs = data.get("jobPostings") if isinstance(data, dict) else None
        if not isinstance(jobs, list):
            raise SourceError(f"{board}: unexpected response", retryable=True)
        for entry in jobs:
            path = (entry or {}).get("externalPath")
            if not path or not entry.get("title"):
                continue
            location = entry.get("locationsText") or ""
            if re.fullmatch(r"\d+ Locations?", str(location)):
                location = _location_from_path(path) or location
            req = (entry.get("bulletFields") or [path.rsplit("_", 1)[-1]])[0]
            postings.append(
                RawPosting(
                    source="workday",
                    board=board,
                    external_id=str(req),
                    title=str(entry["title"]).strip(),
                    company=company,
                    url=f"https://{host}/{site}{path}",
                    apply_url=f"https://{host}/{site}{path}/apply",
                    description="",  # fetched later, only for shortlisted postings
                    locations=(str(location),) if location else (),
                    posted_at=_workday_posted(entry.get("postedOn"), now),
                    extra={"detail": {"kind": "workday", "base": base, "path": path}},
                )
            )
        offset += len(jobs)
        total = data.get("total") if isinstance(data.get("total"), int) else 0
        if len(jobs) < page_size or offset >= total:
            break
    return BoardFetch(board=board, kind="search", postings=postings[:max_results], complete=True)


async def fetch_workday_detail(client: PoliteClient, detail: dict[str, Any]) -> dict[str, Any]:
    """Description, locations and time type for one Workday posting.

    Raises SourceError with status 404/410 when the posting is gone.
    """
    base = str(detail.get("base") or "")
    path = str(detail.get("path") or "")
    host = urlparse(base).hostname or ""
    if not WORKDAY_HOST_RE.match(host) or not path.startswith("/job/"):
        raise SourceError("invalid Workday posting reference", retryable=False)
    data = await client.get_json(base + quote(path, safe="/_-.~"))
    info = (data or {}).get("jobPostingInfo") or {}
    locations = [info.get("location")] + list(info.get("additionalLocations") or [])
    return {
        "description": str(info.get("jobDescription") or ""),
        "locations": [str(loc) for loc in locations if loc],
        "employment_type": info.get("timeType"),
        "remote": info.get("remoteType"),
        "external_url": info.get("externalUrl"),
        "start_date": info.get("startDate"),
    }

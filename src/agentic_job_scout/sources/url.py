"""Turn a job link someone pasted into a posting.

Known job boards are read through their APIs. Any other careers page is read
once and its schema.org ``JobPosting`` data (JSON-LD, which most career sites
publish for search engines) is used; failing that, the page's visible text.
LinkedIn, Indeed and Glassdoor pages are never fetched: their terms forbid it
and they need a login, so the user is asked to paste the text instead.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urlparse

from .ats import fetch_ashby, fetch_greenhouse_job, fetch_lever, parse_time
from .base import RawPosting, Salary
from .http import PoliteClient, SourceError
from .search import fetch_mycareersfuture_job, fetch_workday_detail, workday_base

BLOCKED_HOSTS = ("linkedin.com", "indeed.com", "glassdoor.com", "glassdoor.sg", "jobstreet.com")


class BlockedSite(SourceError):
    def __init__(self, host: str) -> None:
        super().__init__(
            f"{host} pages are not fetched (their terms forbid automated access). "
            "Paste the job description text instead.",
            retryable=False,
        )


def is_blocked(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == blocked or host.endswith("." + blocked) for blocked in BLOCKED_HOSTS)


async def posting_from_url(client: PoliteClient, url: str) -> RawPosting:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not host:
        raise SourceError("not a web link", retryable=False)
    if is_blocked(url):
        raise BlockedSite(host)
    path = [part for part in parsed.path.split("/") if part]

    # Greenhouse: boards.greenhouse.io/<slug>/jobs/<id>, job-boards.greenhouse.io/..., ?gh_jid=
    if host.endswith("greenhouse.io") and len(path) >= 3 and path[-2] == "jobs":
        return await fetch_greenhouse_job(client, path[0], path[-1])
    # Lever: jobs.lever.co/<slug>/<uuid>
    if host in {"jobs.lever.co", "jobs.eu.lever.co"} and len(path) >= 2:
        board = await fetch_lever(client, path[0], region="eu" if ".eu." in host else "global")
        for posting in board.postings:
            if posting.external_id == path[1]:
                return posting
        raise SourceError("this Lever posting is no longer listed", retryable=False, status=404)
    # Ashby: jobs.ashbyhq.com/<slug>/<uuid>
    if host == "jobs.ashbyhq.com" and len(path) >= 2:
        board = await fetch_ashby(client, path[0])
        for posting in board.postings:
            if posting.external_id == path[1]:
                return posting
        raise SourceError("this Ashby posting is no longer listed", retryable=False, status=404)
    # MyCareersFuture: .../job/<category>/<slug>-<32 hex>
    if host.endswith("mycareersfuture.gov.sg") and path:
        match = re.search(r"([0-9a-f]{32})$", path[-1])
        if match:
            posting = await fetch_mycareersfuture_job(client, match.group(1))
            if posting is None:
                raise SourceError("this job is no longer listed", retryable=False, status=404)
            return posting
    # Workday: <tenant>.wdN.myworkdayjobs.com/[locale/]<site>/job/<loc>/<title_req>
    if host.endswith(".myworkdayjobs.com") and "job" in path:
        index = path.index("job")
        site = path[index - 1] if index >= 1 else ""
        tenant = host.split(".")[0]
        job_path = "/" + "/".join(path[index:])
        detail = await fetch_workday_detail(
            client, {"base": workday_base(tenant, host, site), "path": job_path}
        )
        title = path[-1].rsplit("_", 1)[0].replace("-", " ")
        return RawPosting(
            source="workday",
            board=f"workday:{tenant}",
            external_id=path[-1].rsplit("_", 1)[-1],
            title=title,
            company=tenant,
            url=url,
            apply_url=url.rstrip("/") + "/apply",
            description=detail["description"],
            locations=tuple(detail["locations"]),
            employment_type=detail["employment_type"],
            workplace=detail["remote"],
        )
    gh_jid = parse_qs(parsed.query).get("gh_jid")
    final_url, page = await client.get_text(url)
    posting = posting_from_html(page, final_url)
    if posting is None:
        raise SourceError("no job description found on that page", retryable=False)
    if gh_jid and posting.source == "page":
        posting = RawPosting(
            **{
                **{n: getattr(posting, n) for n in posting.__slots__},
                "external_id": gh_jid[0],
            }
        )
    return posting


def posting_from_text(text: str, *, company: str = "", title: str = "") -> RawPosting:
    """A posting pasted as plain text (for sites that cannot be fetched)."""
    body = text.strip()
    first = next((line.strip() for line in body.splitlines() if line.strip()), "")
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()[:24]
    return RawPosting(
        source="pasted",
        board="pasted",
        external_id=digest,
        title=(title or first[:120] or "Pasted job posting").strip(),
        company=(company or "Unknown company").strip(),
        url=f"https://agentic.invalid/pasted/{digest}",
        description=body,
    )


# --- Generic pages ---------------------------------------------------------------------


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.scripts: list[str] = []
        self.text: list[str] = []
        self.title = ""
        self._in_ld = False
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "script" and (values.get("type") or "").lower() == "application/ld+json":
            self._in_ld = True
            self.scripts.append("")
        elif tag in {"script", "style", "noscript", "nav", "footer", "header", "svg"}:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in {"p", "br", "li", "h1", "h2", "h3", "h4", "div", "tr"}:
            self.text.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._in_ld:
            self._in_ld = False
        elif tag in {"script", "style", "noscript", "nav", "footer", "header", "svg"}:
            self._skip = max(0, self._skip - 1)
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_ld:
            self.scripts[-1] += data
        elif self._in_title:
            self.title += data
        elif not self._skip:
            self.text.append(data)


def _job_postings(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(node, list):
        for child in node:
            found.extend(_job_postings(child))
    elif isinstance(node, dict):
        kind = node.get("@type")
        kinds = kind if isinstance(kind, list) else [kind]
        if "JobPosting" in kinds:
            found.append(node)
        for key in ("@graph", "mainEntity", "itemListElement"):
            if key in node:
                found.extend(_job_postings(node[key]))
    return found


def _ld_locations(data: dict[str, Any]) -> tuple[str, ...]:
    places = data.get("jobLocation") or []
    places = places if isinstance(places, list) else [places]
    labels = []
    for place in places:
        address = (place or {}).get("address") if isinstance(place, dict) else None
        if isinstance(address, dict):
            country = address.get("addressCountry")
            if isinstance(country, dict):
                country = country.get("name")
            parts = [address.get("addressLocality"), address.get("addressRegion"), country]
            label = ", ".join(str(p) for p in parts if p)
            if label:
                labels.append(label)
        elif isinstance(address, str):
            labels.append(address)
    return tuple(dict.fromkeys(labels))


def _ld_salary(data: dict[str, Any]) -> Salary | None:
    salary = data.get("baseSalary")
    if not isinstance(salary, dict):
        return None
    value = salary.get("value") if isinstance(salary.get("value"), dict) else {}
    low = value.get("minValue", value.get("value"))
    high = value.get("maxValue", value.get("value"))
    unit = str(value.get("unitText") or "").upper()
    period = {"YEAR": "year", "MONTH": "month", "HOUR": "hour"}.get(unit)
    if low is None and high is None:
        return None
    try:
        return Salary(
            minimum=float(low) if low is not None else None,
            maximum=float(high) if high is not None else None,
            currency=salary.get("currency"),
            period=period,
        )
    except (TypeError, ValueError):
        return None


def posting_from_html(page: str, url: str) -> RawPosting | None:
    collector = _Collector()
    try:
        collector.feed(page)
    except Exception:  # noqa: BLE001 - malformed HTML still yields what was parsed
        pass
    host = urlparse(url).hostname or "page"
    for script in collector.scripts:
        try:
            data = json.loads(script.strip())
        except ValueError:
            continue
        for posting in _job_postings(data):
            org = posting.get("hiringOrganization")
            company = org.get("name") if isinstance(org, dict) else org
            identifier = posting.get("identifier")
            if isinstance(identifier, dict):
                identifier = identifier.get("value")
            location_type = str(posting.get("jobLocationType") or "").upper()
            return RawPosting(
                source="page",
                board=f"page:{host}",
                external_id=str(identifier or hashlib.sha256(url.encode()).hexdigest()[:24]),
                title=html.unescape(str(posting.get("title") or "")).strip(),
                company=html.unescape(str(company or host)).strip(),
                url=url,
                apply_url=str(posting.get("url") or url),
                description=str(posting.get("description") or ""),
                locations=_ld_locations(posting),
                workplace="remote" if "TELECOMMUTE" in location_type else None,
                employment_type=", ".join(posting["employmentType"])
                if isinstance(posting.get("employmentType"), list)
                else posting.get("employmentType"),
                posted_at=parse_time(posting.get("datePosted")),
                deadline_at=parse_time(posting.get("validThrough")),
                salary=_ld_salary(posting),
                extra={"structured_data": True},
            )
    text = re.sub(r"[ \t]+", " ", "".join(collector.text))
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    if len(text) < 300:
        return None
    return RawPosting(
        source="page",
        board=f"page:{host}",
        external_id=hashlib.sha256(url.encode()).hexdigest()[:24],
        title=html.unescape(collector.title).strip()[:200] or "Job posting",
        company=host,
        url=url,
        description=text[:30000],
        extra={"structured_data": False},
    )

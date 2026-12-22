"""Deterministic hard filters, each with a reason the report can count.

Rule: a filter only drops a posting on what the posting actually says. When a
field is unknown (no location, no employment type, no salary), the posting is
kept and flagged, so vague postings are never silently lost.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .config import SENIORITY_ORDER, JobScoutConfig
from .normalize import Posting, company_key

FILTER_LABELS = {
    "company": "from a company you avoid",
    "dealbreaker": "matched a dealbreaker",
    "employment_type": "wrong kind of employment",
    "seniority": "outside your seniority range",
    "location": "outside your locations",
    "authorization": "work authorization excludes you",
    "salary": "pay below your floor",
    "age": "posted too long ago",
}

NO_SPONSORSHIP = re.compile(
    r"(?:(?:not|unable to|cannot|can't|won't|will not|do not|does not)\s+"
    r"(?:be\s+able\s+to\s+)?(?:offer|provide|sponsor|support)[^.]{0,40}?"
    r"(?:visa|sponsorship|work permit|employment pass))"
    r"|(?:no\s+(?:visa\s+)?sponsorship)"
    r"|(?:sponsorship\s+(?:is\s+)?not\s+(?:available|provided|offered))",
    re.I,
)
CITIZENS_ONLY = re.compile(
    r"(?:(?:only\s+)?(?:singapore(?:an)?|us|u\.s\.|american|uk|british)\s+citizens?"
    r"(?:\s+(?:and|or|/)\s+(?:permanent residents?|prs?|green card holders?))?\s+only)"
    r"|(?:open\s+(?:only\s+)?to\s+(?:singapore(?:an)?|us|u\.s\.)\s+citizens)"
    r"|(?:must\s+be\s+(?:a\s+)?(?:singapore(?:an)?|us|u\.s\.)\s+citizen)",
    re.I,
)
CITIZENSHIP_COUNTRY = {
    "singapore": "SG",
    "singaporean": "SG",
    "us": "US",
    "u.s.": "US",
    "american": "US",
    "uk": "GB",
    "british": "GB",
}
PERIOD_PER_YEAR = {"year": 1.0, "month": 12.0, "hour": 2080.0}


@dataclass(slots=True)
class FilterResult:
    passed: bool
    key: str | None = None
    reason: str = ""
    flags: list[str] = field(default_factory=list)
    evidence: str | None = None


def _phrase(text: str, phrase: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(phrase.strip()) + r"(?!\w)", text, re.I))


def _snippet(text: str, match: re.Match[str]) -> str:
    start = max(0, text.rfind(".", 0, match.start()) + 1)
    end = text.find(".", match.end())
    return " ".join(text[start : end if end != -1 else match.end() + 120].split())[:300]


def check_location(posting: Posting, config: JobScoutConfig) -> FilterResult:
    prefs = config.profile.locations
    if not posting.places:
        return FilterResult(True, flags=["location_unknown"])
    wanted = set(prefs.countries)
    cities = [city.lower() for city in prefs.cities]
    remote_mode = prefs.remote
    any_unknown = False
    for place in posting.places:
        if remote_mode == "exclude" and place.remote:
            continue
        if remote_mode == "only" and not place.remote:
            continue
        if not place.countries:
            if place.remote and (place.worldwide or not wanted):
                return FilterResult(True, flags=["remote"])
            any_unknown = True
            continue
        if wanted and not (set(place.countries) & wanted):
            continue
        if cities and not place.remote and not any(c in place.label.lower() for c in cities):
            continue
        return FilterResult(True, flags=["remote"] if place.remote else [])
    if any_unknown:
        return FilterResult(True, flags=["location_unclear"])
    where = posting.location_label
    return FilterResult(False, "location", f"Located in {where}")


def check_authorization(posting: Posting, config: JobScoutConfig) -> FilterResult:
    statuses = config.profile.work_authorization
    if not statuses or not posting.description:
        return FilterResult(True)
    text = posting.description
    countries = posting.countries
    match = NO_SPONSORSHIP.search(text)
    if match:
        affected = [c for c in countries if statuses.get(c) == "needs_sponsorship"]
        if affected and len(affected) == len(countries):
            return FilterResult(
                False,
                "authorization",
                f"No visa sponsorship, and you need it in {', '.join(affected)}",
                evidence=_snippet(text, match),
            )
    match = CITIZENS_ONLY.search(text)
    if match:
        words = match.group(0).lower()
        country = next((code for word, code in CITIZENSHIP_COUNTRY.items() if word in words), None)
        status = statuses.get(country) if country else None
        allows_pr = bool(re.search(r"permanent resident|\bprs?\b|green card", words))
        if status == "needs_sponsorship" or (status == "permanent_resident" and not allows_pr):
            return FilterResult(
                False,
                "authorization",
                f"Requires {country} citizenship" + (" or residency" if allows_pr else ""),
                evidence=_snippet(text, match),
            )
    return FilterResult(True)


def check_salary(posting: Posting, config: JobScoutConfig) -> FilterResult:
    floor = config.profile.salary_floor
    salary = posting.salary
    if floor is None or salary is None or salary.currency != floor.currency:
        return FilterResult(True, flags=[] if salary else ["salary_unknown"])
    top = salary.maximum or salary.minimum
    if top is None or salary.period not in PERIOD_PER_YEAR:
        return FilterResult(True)
    yearly = top * PERIOD_PER_YEAR[salary.period]
    wanted = floor.amount * PERIOD_PER_YEAR[floor.period]
    if yearly < wanted:
        return FilterResult(
            False,
            "salary",
            f"Pays up to {salary.currency} {top:,.0f} per {salary.period}",
        )
    return FilterResult(True)


def check_seniority(posting: Posting, config: JobScoutConfig) -> FilterResult:
    wanted = config.profile.seniority
    if not wanted or posting.seniority is None:
        return FilterResult(True)
    level = posting.seniority
    if level in wanted:
        return FilterResult(True)
    # Only drop clear mismatches: two or more steps away, or interns / managers
    # when they were not asked for.
    order = {name: index for index, name in enumerate(SENIORITY_ORDER)}
    distance = min(abs(order[level] - order[w]) for w in wanted)
    if level in {"intern", "manager"} or distance >= 2:
        return FilterResult(False, "seniority", f"Level looks like {level}")
    return FilterResult(True, flags=["seniority_adjacent"])


def evaluate(posting: Posting, config: JobScoutConfig, *, now: datetime) -> FilterResult:
    profile = config.profile
    avoided = {company_key(name) for name in config.companies.avoid}
    if posting.company_key in avoided:
        return FilterResult(False, "company", f"{posting.company} is on your avoid list")
    haystack = f"{posting.title}\n{posting.description}"
    for phrase in profile.dealbreakers:
        if _phrase(haystack, phrase):
            return FilterResult(False, "dealbreaker", f"Mentions “{phrase}”")
    flags: list[str] = []
    if posting.employment_type is None:
        flags.append("employment_type_unknown")
    elif profile.employment_types and posting.employment_type not in profile.employment_types:
        return FilterResult(
            False, "employment_type", f"{posting.employment_type.replace('_', ' ')} role"
        )
    for check in (check_seniority, check_location, check_authorization, check_salary):
        result = check(posting, config)
        if not result.passed:
            return result
        flags.extend(result.flags)
    if posting.posted_at and posting.posted_at < now - timedelta(days=config.search.max_age_days):
        return FilterResult(False, "age", f"Posted {posting.posted_at:%d %b %Y}")
    return FilterResult(True, flags=list(dict.fromkeys(flags)))

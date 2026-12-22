"""Which boards to read: the bundled directory plus your watched companies.

A watched company without a known job board is resolved by trying the public
board APIs (Greenhouse, Ashby, Lever) with slugs derived from its name. A board
counts as found only when it answers with a postings list; for Greenhouse the
board's company name must also match.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import CompanyRef, JobScoutConfig
from ..normalize import company_key
from .http import PoliteClient, SourceError

DIRECTORY_PATH = Path(__file__).resolve().parents[1] / "data" / "companies.json"


@dataclass(frozen=True, slots=True)
class Company:
    name: str
    ats: str
    slug: str
    host: str | None = None
    site: str | None = None
    tags: tuple[str, ...] = ()
    origin: str = "directory"  # directory | watch

    @property
    def key(self) -> str:
        return company_key(self.name)

    @property
    def board(self) -> str:
        if self.ats == "workday":
            return f"workday:{self.slug}"
        if self.ats == "amazon":
            return "amazon"
        return f"{self.ats}:{self.slug}"


@dataclass(slots=True)
class BoardPlan:
    companies: list[Company] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)


def load_directory(path: Path = DIRECTORY_PATH) -> list[Company]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return [
        Company(
            name=entry["name"],
            ats=entry["ats"],
            slug=entry["slug"],
            host=entry.get("host"),
            site=entry.get("site"),
            tags=tuple(entry.get("tags") or ()),
        )
        for entry in data["companies"]
    ]


def slug_candidates(name: str) -> list[str]:
    base = re.sub(r"[^a-z0-9 ]+", "", company_key(name).replace("-", " "))
    words = base.split()
    if not words:
        return []
    return list(dict.fromkeys(["".join(words), "-".join(words), words[0]]))


async def resolve_company(client: PoliteClient, name: str) -> Company | None:
    want = company_key(name)
    for slug in slug_candidates(name):
        try:
            data = await client.get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
        except SourceError:
            data = None
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if isinstance(jobs, list):
            names = {company_key(str(j.get("company_name") or "")) for j in jobs[:20]}
            if not jobs or want in names or any(want in n or n in want for n in names if n):
                return Company(name=name, ats="greenhouse", slug=slug, origin="watch")
        for ats, url in (
            ("ashby", f"https://api.ashbyhq.com/posting-api/job-board/{slug}"),
            ("lever", f"https://api.lever.co/v0/postings/{slug}?mode=json&limit=1"),
        ):
            try:
                data = await client.get_json(url)
            except SourceError:
                continue
            listing = data.get("jobs") if isinstance(data, dict) else data
            if isinstance(listing, list):
                return Company(name=name, ats=ats, slug=slug, origin="watch")
    return None


def _from_ref(ref: CompanyRef) -> Company | None:
    if ref.ats and ref.slug:
        return Company(
            name=ref.name, ats=ref.ats, slug=ref.slug, host=ref.host, site=ref.site, origin="watch"
        )
    return None


async def plan_boards(
    config: JobScoutConfig,
    client: PoliteClient,
    *,
    resolved: dict[str, dict[str, Any]],
    directory: list[Company] | None = None,
) -> tuple[BoardPlan, dict[str, dict[str, Any]]]:
    """Companies to read this run, plus newly resolved watch entries to remember."""
    plan = BoardPlan()
    by_key: dict[str, Company] = {}
    if config.sources.directory.enabled:
        tags = {t.lower() for t in config.sources.directory.tags}
        for company in directory if directory is not None else load_directory():
            if tags and not tags & {t.lower() for t in company.tags}:
                continue
            by_key[company.key] = company
    learned: dict[str, dict[str, Any]] = {}
    for ref in config.companies.watch:
        company = _from_ref(ref)
        key = company_key(ref.name)
        if company is None and key in by_key:
            existing = by_key[key]
            company = Company(
                name=existing.name,
                ats=existing.ats,
                slug=existing.slug,
                host=existing.host,
                site=existing.site,
                tags=existing.tags,
                origin="watch",
            )
        if company is None and key in resolved:
            entry = resolved[key]
            company = (
                Company(name=ref.name, ats=entry["ats"], slug=entry["slug"], origin="watch")
                if entry.get("ats")
                else None
            )
            if company is None:
                plan.unresolved.append(ref.name)
                continue
        if company is None:
            company = await resolve_company(client, ref.name)
            learned[key] = {"ats": company.ats, "slug": company.slug} if company else {"ats": None}
            if company is None:
                plan.unresolved.append(ref.name)
                continue
        by_key[key] = company
    plan.companies = list(by_key.values())
    return plan, learned

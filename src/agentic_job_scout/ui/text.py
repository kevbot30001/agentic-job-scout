"""Names and labels for job pages."""

from __future__ import annotations

import re
from typing import Any

from ..normalize import company_key, display_company
from ..sources.directory import load_directory

# Only flags that change a decision; "salary not stated" and the like are noise.
FLAGS = {
    "new": ("new", "a"),
    "watched": ("watch list", "a"),
    "reposted": ("reposted", ""),
    "agency": ("via recruiter", ""),
    "outside_constraints": ("outside your filters", "w"),
    "authorization_unclear": ("check work authorization", "w"),
}
WORKPLACE = {"remote": "Remote", "hybrid": "Hybrid", "onsite": "On-site"}
EMPLOYMENT = {
    "part_time": "Part-time",
    "contract": "Contract",
    "internship": "Internship",
    "temporary": "Temporary",
}
SITES = {
    "greenhouse": "Greenhouse",
    "ashby": "Ashby",
    "lever": "Lever",
    "workday": "Workday",
    "mycareersfuture": "MyCareersFuture",
    "amazon": "Amazon",
}
# Watch-outs that only restate what the page already shows (reports made before the
# agent filtered these out).
_BOILERPLATE = re.compile(
    r"r[ée]sum[ée] (?:was|is|has) not|no r[ée]sum[ée]|without a r[ée]sum[ée]|placeholder"
    r"|(?:posting|it|listing) (?:does not|doesn't|says nothing|states no|gives no|lists no)"
    r"|(?:no|not) (?:salary|deadline|pay)[^.]{0,40}(?:stated|mentioned|given|listed)",
    re.IGNORECASE,
)


def is_boilerplate(value: Any) -> bool:
    return bool(_BOILERPLATE.search(str(value or "")))


def company(value: str | None) -> str:
    return display_company(str(value)) if value else ""


def board_names(watch: list[dict[str, Any]]) -> dict[str, str]:
    """Board identifier -> company name, from the directory and the watch list."""
    names = {entry.board: entry.name for entry in load_directory()}
    for entry in watch:
        if entry.get("ats") and entry.get("slug") and entry.get("name"):
            names[f"{entry['ats']}:{entry['slug']}"] = entry["name"]
    return names


def board_name(board: str, names: dict[str, str]) -> str:
    if board in names:
        return names[board]
    site, _, slug = board.partition(":")
    if not slug:
        return SITES.get(site, site.replace("-", " ").title())
    return company(slug.replace("-", " ").title())


def board_label(board: str) -> str:
    return board_name(board, board_names([]))


def board_via(board: str) -> str:
    site, _, slug = board.partition(":")
    return SITES.get(site, site.title()) if slug else "Search"


__all__ = [
    "EMPLOYMENT",
    "FLAGS",
    "WORKPLACE",
    "board_label",
    "board_name",
    "board_names",
    "board_via",
    "company",
    "company_key",
    "is_boilerplate",
]

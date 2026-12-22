"""Normalized postings: one shape for every source.

Everything here is deterministic. Seniority from titles is labelled as a
guess; salary is taken only from structured source fields; dates only when the
source provides them.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from .geo import Place, parse_places
from .sources.base import RawPosting, Salary

MAX_DESCRIPTION = 24000
COMPANY_SUFFIXES = re.compile(
    r"\b(?:inc|incorporated|ltd|limited|llc|plc|corp|corporation|co|company|gmbh|ag|sa|bv|"
    r"pte|pty|private|holdings?|group|technologies|technology|labs?)\b\.?",
    re.I,
)


def stable_hash(value: Any, length: int = 24) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:length]


class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "br", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "ul", "ol"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._skip += 1
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self._skip = max(0, self._skip - 1)
        elif tag in self.BLOCK or tag == "li":
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(value: str) -> str:
    """Readable plain text with paragraph and bullet breaks kept."""
    if not value:
        return ""
    if "<" not in value and "&" not in value:
        text = value
    else:
        parser = _TextExtractor()
        try:
            parser.feed(value)
            parser.close()
            text = "".join(parser.parts)
        except Exception:  # noqa: BLE001 - fall back to a crude strip
            text = re.sub(r"<[^>]+>", " ", html.unescape(value))
    text = text.replace("\u00a0", " ").replace("\r", "")
    lines = [" ".join(line.split()) for line in text.split("\n")]
    out: list[str] = []
    for line in lines:
        if line in {"", "-"}:
            if out and out[-1] != "":
                out.append("")
            continue
        out.append(line)
    return "\n".join(out).strip()[:MAX_DESCRIPTION]


# Local-entity words: "Salesforce.com Singapore Pte. Ltd." is Salesforce for matching.
ENTITY_WORDS = frozenset(
    {"singapore", "sg", "asia", "pacific", "apac", "international", "global", "com", "the"}
)
LEGAL_TAIL = re.compile(
    r"[\s,]+(?:pte\.?\s*ltd\.?|private\s+limited|pvt\.?\s*ltd\.?|ltd\.?|limited|inc\.?|"
    r"llc|l\.l\.c\.|plc|corp\.?|corporation|gmbh|s\.a\.|b\.v\.)\s*$",
    re.I,
)
KEEP_UPPER = frozenset({"AND", "THE", "OF", "FOR", "CO"})


def company_key(name: str) -> str:
    cleaned = COMPANY_SUFFIXES.sub(" ", name.lower())
    words = re.sub(r"[^a-z0-9]+", " ", cleaned).split()
    kept = [w for w in words if w not in ENTITY_WORDS] or words
    return "-".join(kept) or "unknown"


# Brand spellings for employers seen in Singapore job banks, which list legal names in
# capitals; the company directory adds its own names (see _known_names).
BRAND_NAMES = (
    "ByteDance",
    "TikTok",
    "Google",
    "Microsoft",
    "Meta",
    "Apple",
    "IBM",
    "Grab",
    "Shopee",
    "Sea",
    "Lazada",
    "GovTech",
    "DBS Bank",
    "OCBC",
    "UOB",
    "Agoda",
    "Visa",
    "Mastercard",
    "PayPal",
    "LinkedIn",
    "Alibaba",
    "Tencent",
    "Huawei",
    "Baidu",
    "Booking.com",
    "Canva",
    "Atlassian",
    "Netflix",
    "Uber",
    "Snap",
    "Qualcomm",
    "Intel",
    "AMD",
    "Micron",
    "Dyson",
    "Shopify",
    "Zendesk",
    "HP",
    "Dell",
    "Oracle",
    "SAP",
    "Siemens",
    "Sony",
    "Samsung",
)
TRAILING_ENTITY = re.compile(
    r"(?:\s*\([^)]*\)|[\s,]+(?:singapore|sg|asia(?:\s+pacific)?|apac|international|global)"
    r"|\.com)\s*$",
    re.I,
)


@lru_cache(maxsize=1)
def _known_names() -> dict[str, str]:
    names = {company_key(n): n for n in BRAND_NAMES}
    try:
        directory = json.loads(
            (Path(__file__).parent / "data" / "companies.json").read_text(encoding="utf-8")
        )
        names.update({company_key(c["name"]): c["name"] for c in directory["companies"]})
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return names


def display_company(name: str) -> str:
    """Readable company name: 'BYTEDANCE PTE. LTD.' -> 'ByteDance',
    'SALESFORCE.COM SINGAPORE PTE. LTD.' -> 'Salesforce'."""
    name = " ".join(name.split())
    previous = None
    while previous != name:
        previous = name
        stripped = TRAILING_ENTITY.sub("", LEGAL_TAIL.sub("", name)).strip(" ,")
        name = stripped or name
    known = _known_names().get(company_key(name))
    if known:
        return known
    letters = [c for c in name if c.isalpha()]
    single_acronym = " " not in name and len(letters) <= 6
    if (
        letters
        and not single_acronym
        and sum(c.isupper() for c in letters) / len(letters) > 0.8
        and len(letters) > 3
    ):
        words = []
        for word in name.split():
            bare = re.sub(r"[^A-Za-z]", "", word)
            if len(bare) <= 3 and bare.isalpha() and bare not in KEEP_UPPER:
                words.append(word)
            else:
                words.append(
                    word.capitalize() if word[:1].isalpha() else word[:1] + word[1:].capitalize()
                )
        name = " ".join(words)
    return name or "Unknown company"


def title_key(title: str) -> str:
    text = re.sub(r"\(.*?\)|\[.*?\]", " ", title.lower())
    text = re.sub(r"[^a-z0-9+#]+", " ", text)
    return " ".join(text.split())


# --- Classification ----------------------------------------------------------------------

EMPLOYMENT_PATTERNS = (
    ("internship", re.compile(r"\bintern(ship)?\b", re.I)),
    ("contract", re.compile(r"\b(contract|contractor|freelance|fixed[- ]term)\b", re.I)),
    ("temporary", re.compile(r"\b(temp|temporary|seasonal)\b", re.I)),
    ("part_time", re.compile(r"\bpart[- ]?time\b", re.I)),
    ("full_time", re.compile(r"\b(full[- ]?time|permanent|regular)\b", re.I)),
)

SENIORITY_PATTERNS = (
    ("intern", re.compile(r"\bintern(ship)?\b|\bco-?op\b", re.I)),
    ("manager", re.compile(r"\b(director|head of|vp|vice president|manager|chief)\b", re.I)),
    ("principal", re.compile(r"\b(principal|distinguished|fellow)\b", re.I)),
    ("staff", re.compile(r"\bstaff\b", re.I)),
    ("senior", re.compile(r"\b(senior|sr\.?|lead)\b", re.I)),
    (
        "entry",
        re.compile(r"\b(new grad(uate)?|graduate|entry[- ]level|fresh(er)?|early career)\b", re.I),
    ),
    ("junior", re.compile(r"\b(junior|jr\.?|associate)\b", re.I)),
    (
        "mid",
        re.compile(
            r"\b(mid[- ]level|intermediate)\b|\b(engineer|scientist|developer) (ii|2)\b", re.I
        ),
    ),
)
MCF_LEVELS = {
    "fresh/entry level": "entry",
    "junior executive": "junior",
    "executive": "mid",
    "senior executive": "senior",
    "professional": "mid",
    "manager": "manager",
    "middle management": "manager",
    "senior management": "manager",
    "non-executive": "junior",
}


def employment_type(raw: str | None, title: str) -> str | None:
    for text in (raw or "", title):
        for kind, pattern in EMPLOYMENT_PATTERNS:
            if text and pattern.search(text.replace("_", " ")):
                return kind
        compact = (text or "").lower().replace(" ", "").replace("-", "").replace("_", "")
        if compact in {"fulltime", "parttime"}:
            return "full_time" if compact == "fulltime" else "part_time"
    return None


def seniority(title: str, raw: str | None = None) -> tuple[str | None, bool]:
    """(level, is_guess). Source-declared levels are not guesses; titles are."""
    if raw:
        for part in raw.split(","):
            level = MCF_LEVELS.get(part.strip().lower())
            if level:
                return level, False
    for level, pattern in SENIORITY_PATTERNS:
        if pattern.search(title):
            return level, True
    return None, True


def workplace(raw: str | None, places: list[Place], description: str) -> str | None:
    value = (raw or "").lower().replace("-", "").replace("_", "").replace(" ", "")
    if value in {"remote", "fullyremote"}:
        return "remote"
    if value == "hybrid":
        return "hybrid"
    if value in {"onsite", "inoffice", "office"}:
        return "onsite"
    if places and all(place.remote for place in places):
        return "remote"
    head = description[:4000].lower()
    if re.search(r"\bhybrid\b", head):
        return "hybrid"
    if re.search(r"\bfully remote\b|\b100% remote\b", head):
        return "remote"
    return None


# --- The normalized posting -------------------------------------------------------------


@dataclass(slots=True)
class Posting:
    posting_id: str
    source: str
    board: str
    external_id: str
    title: str
    company: str
    company_key: str
    url: str
    apply_url: str | None
    description: str
    places: list[Place]
    workplace: str | None
    employment_type: str | None
    seniority: str | None
    seniority_is_guess: bool
    posted_at: datetime | None
    deadline_at: datetime | None
    salary: Salary | None
    department: str | None
    extra: dict[str, Any] = field(default_factory=dict)
    content_hash: str = ""

    @property
    def countries(self) -> set[str]:
        return {code for place in self.places for code in place.countries}

    @property
    def location_label(self) -> str:
        labels = [place.label for place in self.places]
        if not labels:
            return "Location not stated"
        return labels[0] + (f" +{len(labels) - 1}" if len(labels) > 1 else "")

    def embedding_text(self) -> str:
        return f"{self.title} at {self.company}. {self.description[:1500]}"

    def to_json(self) -> dict[str, Any]:
        return {
            "posting_id": self.posting_id,
            "source": self.source,
            "board": self.board,
            "external_id": self.external_id,
            "title": self.title,
            "company": self.company,
            "company_key": self.company_key,
            "url": self.url,
            "apply_url": self.apply_url,
            "description": self.description,
            "places": [place.to_json() for place in self.places],
            "workplace": self.workplace,
            "employment_type": self.employment_type,
            "seniority": self.seniority,
            "seniority_is_guess": self.seniority_is_guess,
            "posted_at": self.posted_at.isoformat() if self.posted_at else None,
            "deadline_at": self.deadline_at.isoformat() if self.deadline_at else None,
            "salary": self.salary.to_json() if self.salary else None,
            "department": self.department,
            "extra": self.extra,
            "content_hash": self.content_hash,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Posting:
        def when(value: Any) -> datetime | None:
            return datetime.fromisoformat(value) if value else None

        return cls(
            posting_id=data["posting_id"],
            source=data["source"],
            board=data["board"],
            external_id=data["external_id"],
            title=data["title"],
            company=data["company"],
            company_key=data["company_key"],
            url=data["url"],
            apply_url=data.get("apply_url"),
            description=data.get("description") or "",
            places=[
                Place(
                    label=p["label"],
                    countries=tuple(p.get("countries") or ()),
                    remote=bool(p.get("remote")),
                    worldwide=bool(p.get("worldwide")),
                )
                for p in data.get("places") or []
            ],
            workplace=data.get("workplace"),
            employment_type=data.get("employment_type"),
            seniority=data.get("seniority"),
            seniority_is_guess=bool(data.get("seniority_is_guess", True)),
            posted_at=when(data.get("posted_at")),
            deadline_at=when(data.get("deadline_at")),
            salary=Salary.from_json(data.get("salary")),
            department=data.get("department"),
            extra=dict(data.get("extra") or {}),
            content_hash=data.get("content_hash") or "",
        )


def posting_id_for(board: str, external_id: str) -> str:
    return stable_hash([board, external_id])


def content_hash(posting: Posting) -> str:
    salary = posting.salary.to_json() if posting.salary else None
    return stable_hash(
        [
            title_key(posting.title),
            " ".join(posting.description.split()),
            [place.label for place in posting.places],
            salary,
            posting.deadline_at.isoformat() if posting.deadline_at else None,
        ]
    )


def normalize(raw: RawPosting, *, company_name: str | None = None) -> Posting:
    description = html_to_text(raw.description)
    places = parse_places(list(raw.locations), workplace=raw.workplace)
    company = display_company((company_name or raw.company or "").strip() or "Unknown company")
    level, guess = seniority(raw.title, raw.seniority)
    posting = Posting(
        posting_id=posting_id_for(raw.board, raw.external_id),
        source=raw.source,
        board=raw.board,
        external_id=raw.external_id,
        title=" ".join(raw.title.split()) or "Untitled posting",
        company=company,
        company_key=company_key(company),
        url=raw.url,
        apply_url=raw.apply_url,
        description=description,
        places=places,
        workplace=workplace(raw.workplace, places, description),
        employment_type=employment_type(raw.employment_type, raw.title),
        seniority=level,
        seniority_is_guess=guess,
        posted_at=raw.posted_at,
        deadline_at=raw.deadline_at,
        salary=raw.salary,
        department=raw.department,
        extra=dict(raw.extra),
    )
    posting.content_hash = content_hash(posting)
    return posting


def with_description(posting: Posting, description: str, **changes: Any) -> Posting:
    """A copy with a (detail-page) description and recomputed derived fields."""
    places = changes.pop("places", None)
    data = posting.to_json()
    data["description"] = html_to_text(description)
    data.update(changes)
    updated = Posting.from_json(data)
    if places is not None:
        updated.places = places
    updated.workplace = workplace(posting.workplace, updated.places, updated.description)
    updated.content_hash = content_hash(updated)
    return updated

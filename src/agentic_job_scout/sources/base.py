"""What every source connector returns.

A connector reads one *board* (a company's job board) or runs one *search*
(an aggregator query). Connectors never apply to jobs, never log in, and never
call a model. A board read is ``complete`` only when every page was read; only
complete full-board reads may be used to infer that a posting has closed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

FetchKind = Literal["full_board", "search"]


@dataclass(frozen=True, slots=True)
class Salary:
    minimum: float | None
    maximum: float | None
    currency: str | None  # ISO 4217, e.g. "SGD"
    period: str | None  # year | month | hour
    text: str = ""
    source: str = "structured"  # structured | quoted

    def to_json(self) -> dict[str, Any]:
        return {
            "min": self.minimum,
            "max": self.maximum,
            "currency": self.currency,
            "period": self.period,
            "text": self.text,
            "source": self.source,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any] | None) -> Salary | None:
        if not data:
            return None
        return cls(
            minimum=data.get("min"),
            maximum=data.get("max"),
            currency=data.get("currency"),
            period=data.get("period"),
            text=str(data.get("text") or ""),
            source=str(data.get("source") or "structured"),
        )


@dataclass(frozen=True, slots=True)
class RawPosting:
    """A posting as a source describes it, before normalization."""

    source: (
        str  # connector kind: greenhouse | lever | ashby | workday | amazon | mycareersfuture | url
    )
    board: str  # e.g. "greenhouse:stripe", "mycareersfuture"
    external_id: str
    title: str
    company: str
    url: str
    description: str = ""  # HTML or plain text; normalized later
    apply_url: str | None = None
    locations: tuple[str, ...] = ()
    workplace: str | None = None  # onsite | hybrid | remote
    employment_type: str | None = None  # raw source value
    seniority: str | None = None  # raw source value (e.g. MCF position level)
    posted_at: datetime | None = None
    updated_at: datetime | None = None
    deadline_at: datetime | None = None
    salary: Salary | None = None
    department: str | None = None
    # Source-specific structured facts (qualification lists, skills, years of
    # experience, detail endpoints). Values must be JSON-compatible.
    extra: Mapping[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class BoardFetch:
    board: str
    kind: FetchKind
    postings: list[RawPosting] = field(default_factory=list)
    complete: bool = False
    error: str | None = None
    note: str | None = None
    requests: int = 0

    @property
    def failed(self) -> bool:
        return self.error is not None and not self.postings

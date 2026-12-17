from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from agentic_sdk.contracts import CollectionWindow


@dataclass(frozen=True, slots=True)
class RawPosting:
    """Normalized-enough input returned by a source connector."""

    source_id: str
    external_id: str
    title: str
    company: str
    source_url: str
    description: str = ""
    location: str | None = None
    published_at: datetime | None = None
    raw: Mapping[str, Any] = field(default_factory=dict)


class SourceConnector(Protocol):
    source_id: str

    async def collect(
        self,
        *,
        window: CollectionWindow | None,
        operation_input: Mapping[str, Any],
    ) -> list[RawPosting]:
        """Fetch postings for the collection window without performing LLM work."""
        ...

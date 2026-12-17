from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from .base import RawPosting

API_HOSTS = {"global": "api.lever.co", "eu": "api.eu.lever.co"}
JOB_HOSTS = {"jobs.lever.co", "jobs.eu.lever.co"}
PAGE_SIZE = 100
MAX_POSTINGS = 1000


@dataclass(frozen=True, slots=True)
class LeverFetchResult:
    postings: list[RawPosting]
    truncated: bool


async def fetch_lever_site(
    slug: str,
    *,
    region: str = "global",
    client: httpx.AsyncClient | None = None,
) -> LeverFetchResult:
    """Fetch one explicitly configured public Lever board; never submit applications."""
    if region not in API_HOSTS or not slug.replace("-", "").replace("_", "").isalnum():
        raise ValueError("invalid Lever site")
    own_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=20, headers={"Accept": "application/json"})
    postings: list[RawPosting] = []
    offset = 0
    try:
        while offset < MAX_POSTINGS:
            response = await client.get(
                f"https://{API_HOSTS[region]}/v0/postings/{slug}",
                params={"mode": "json", "skip": offset, "limit": PAGE_SIZE},
            )
            response.raise_for_status()
            page = response.json()
            if not isinstance(page, list):
                raise ValueError("Lever returned a non-list response")
            for entry in page:
                if not isinstance(entry, dict):
                    continue
                posting_id = entry.get("id")
                url = entry.get("hostedUrl")
                if not isinstance(posting_id, str) or not isinstance(url, str):
                    continue
                parsed = urlparse(url)
                if parsed.scheme != "https" or parsed.hostname not in JOB_HOSTS:
                    continue
                categories = entry.get("categories") or {}
                if not isinstance(categories, dict):
                    categories = {}
                postings.append(
                    RawPosting(
                        source_id=f"lever:{region}:{slug}",
                        external_id=posting_id,
                        title=str(entry.get("text") or "").strip(),
                        company=slug,
                        source_url=url,
                        description=str(entry.get("descriptionPlain") or "").strip(),
                        location=str(categories.get("location") or "").strip() or None,
                        raw={
                            "workplace_type": entry.get("workplaceType"),
                            "team": categories.get("team"),
                            "commitment": categories.get("commitment"),
                        },
                    )
                )
            offset += len(page)
            if len(page) < PAGE_SIZE:
                return LeverFetchResult(postings=postings, truncated=False)
        return LeverFetchResult(postings=postings, truncated=True)
    finally:
        if own_client:
            await client.aclose()

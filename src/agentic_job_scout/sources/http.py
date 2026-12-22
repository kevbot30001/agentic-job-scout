"""A polite HTTP client shared by all connectors.

- At most ``per_host`` requests in flight to one host (default 2).
- Small, bounded retries for 429/5xx and transport errors, honouring
  ``Retry-After`` up to a cap; everything else fails fast.
- A generic User-Agent; no personal data is ever sent.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any
from urllib.parse import urlparse

import httpx

USER_AGENT = "agentic-job-scout/0.3 (personal job monitor)"
RETRY_STATUSES = {429, 500, 502, 503, 504}


class SourceError(Exception):
    """A source could not be read; the message is safe to show in a report."""

    def __init__(self, message: str, *, retryable: bool = True, status: int | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.status = status


class PoliteClient:
    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        per_host: int = 2,
        max_retries: int = 2,
        timeout: float = 25.0,
        sleep: Any = asyncio.sleep,
    ) -> None:
        self._own = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=10.0),
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        self._per_host = per_host
        self._max_retries = max_retries
        self._sleep = sleep
        self._locks: dict[str, asyncio.Semaphore] = defaultdict(
            lambda: asyncio.Semaphore(self._per_host)
        )
        self.requests = 0

    async def aclose(self) -> None:
        if self._own:
            await self._client.aclose()

    async def __aenter__(self) -> PoliteClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        host = urlparse(url).hostname or ""
        last: SourceError | None = None
        for attempt in range(self._max_retries + 1):
            async with self._locks[host]:
                self.requests += 1
                try:
                    response = await self._client.request(method, url, **kwargs)
                except httpx.TransportError as exc:
                    last = SourceError(f"{host}: {exc.__class__.__name__}", retryable=True)
                    response = None
            if response is not None:
                if response.status_code < 400:
                    return response
                if response.status_code not in RETRY_STATUSES:
                    raise SourceError(
                        f"{host} returned HTTP {response.status_code}",
                        retryable=False,
                        status=response.status_code,
                    )
                last = SourceError(
                    f"{host} returned HTTP {response.status_code}",
                    retryable=True,
                    status=response.status_code,
                )
                wait = _retry_after(response.headers.get("Retry-After"))
            else:
                wait = None
            if attempt < self._max_retries:
                await self._sleep(wait if wait is not None else min(20.0, 1.5 * (2**attempt)))
        assert last is not None
        raise last

    async def get_json(self, url: str, **kwargs: Any) -> Any:
        response = await self.request("GET", url, **kwargs)
        try:
            return response.json()
        except ValueError as exc:
            raise SourceError(f"{urlparse(url).hostname} returned invalid JSON") from exc

    async def post_json(self, url: str, payload: Any, **kwargs: Any) -> Any:
        response = await self.request("POST", url, json=payload, **kwargs)
        try:
            return response.json()
        except ValueError as exc:
            raise SourceError(f"{urlparse(url).hostname} returned invalid JSON") from exc

    async def get_text(self, url: str, **kwargs: Any) -> tuple[str, str]:
        """(final URL, body text) for an HTML page."""
        headers = {"Accept": "text/html,application/xhtml+xml"}
        response = await self.request("GET", url, headers=headers, **kwargs)
        return str(response.url), response.text


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return min(20.0, max(0.0, float(value)))
    except ValueError:
        return None

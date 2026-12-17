from __future__ import annotations

import asyncio
import time
from pathlib import Path
from uuid import uuid4

import httpx
import yaml
from fastapi.testclient import TestClient

from agentic_job_scout.operations import score_posting
from agentic_job_scout.service import create_service_app
from agentic_job_scout.sources.base import RawPosting
from agentic_job_scout.sources.lever import LeverFetchResult, fetch_lever_site

CONFIG = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "examples" / "example-config.yaml").read_text()
)
POSTING = RawPosting(
    source_id="lever:global:example",
    external_id="posting-1",
    title="Platform Engineer",
    company="Example",
    source_url="https://jobs.lever.co/example/posting-1",
    description="Python, PostgreSQL, distributed systems and reliable platforms.",
    location="Paris",
    raw={"workplace_type": "remote"},
)


def test_hard_filters_and_lexical_score():
    assert score_posting(POSTING, CONFIG)[0] >= 0.5
    excluded = {**CONFIG, "criteria": {**CONFIG["criteria"], "excluded_keywords": ["PostgreSQL"]}}
    assert score_posting(POSTING, excluded) is None
    wrong_title = RawPosting(
        source_id=POSTING.source_id,
        external_id="posting-2",
        title="Sales Executive",
        company=POSTING.company,
        source_url=POSTING.source_url,
        description=POSTING.description,
        location=POSTING.location,
        raw=POSTING.raw,
    )
    assert score_posting(wrong_title, CONFIG) is None


def test_lever_connector_uses_plaintext_and_rejects_untrusted_urls():
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.params["mode"] == "json"
        return httpx.Response(
            200,
            json=[
                {
                    "id": "posting-1",
                    "text": "Platform Engineer",
                    "descriptionPlain": "Python and PostgreSQL",
                    "hostedUrl": "https://jobs.lever.co/example/posting-1",
                    "categories": {"location": "Paris"},
                },
                {
                    "id": "posting-2",
                    "text": "Untrusted",
                    "hostedUrl": "https://attacker.example/posting-2",
                },
            ],
        )

    async def collect():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await fetch_lever_site("example", client=client)

    result = asyncio.run(collect())
    assert not result.truncated
    assert len(result.postings) == 1
    assert result.postings[0].description == "Python and PostgreSQL"


async def fake_lever(_slug: str, *, region: str) -> LeverFetchResult:
    assert region == "global"
    return LeverFetchResult(postings=[POSTING], truncated=False)


def test_live_source_path_returns_evidence_without_model_calls(tmp_path):
    config = {
        **CONFIG,
        "sources": {"lever": {"enabled": True, "sites": [{"slug": "example"}]}},
    }
    app = create_service_app(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'jobs.db'}",
        lever_fetcher=fake_lever,
    )
    with TestClient(app) as client:
        accepted = client.post(
            "/v1/runs",
            json={
                "platform_run_id": f"platform-{uuid4()}",
                "instance_id": "job-scout-default",
                "operation": "collect_and_report",
                "config_revision": 1,
                "config": config,
                "operation_input": {},
                "execution_limits": {"timeout_seconds": 10, "max_attempts": 1},
                "idempotency_key": f"job-scout-test-{uuid4()}",
            },
        )
        assert accepted.status_code == 202, accepted.text
        run_id = accepted.json()["run"]["run_id"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status = client.get(f"/v1/runs/{run_id}").json()
            if status["state"] in {"succeeded", "failed"}:
                break
            time.sleep(0.02)
        assert status["state"] == "succeeded", status
        report = client.get(f"/v1/runs/{run_id}/result").json()["report"]
        assert report["outcome"] == "partial"  # publication age is not verifiable
        assert len(report["items"]) == 1
        assert report["items"][0]["evidence"][0]["text"] == "Platform Engineer"
        assert report["items"][0]["service_fields"]["assessment_method"].startswith(
            "explicit-filters"
        )

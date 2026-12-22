from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from agentic_job_scout.pipeline import Fetchers, JobScoutAgent
from agentic_job_scout.schemas import (
    ApplicationDrafts,
    Brief,
    Document,
    DraftAnswer,
    DraftBullet,
    Process,
    Quoted,
    Requirement,
    Screening,
    ScreeningBatch,
)
from agentic_job_scout.service import create_service_app
from agentic_job_scout.sources.base import BoardFetch, RawPosting, Salary
from agentic_job_scout.sources.directory import Company
from agentic_job_scout.sources.http import SourceError
from agentic_job_scout.store import JobStore

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
RESUME = (
    "Kim Tan\nkim@example.com\n+65 9123 4567\n"
    "Machine learning engineer, 4 years. Trained transformer models in PyTorch on 64 GPUs. "
    "Built an inference service handling 2k requests per second. MSc Computer Science."
)

ML_BODY = (
    "<p>Join our applied ML team building large language model products.</p>"
    "<ul><li>3+ years of experience with PyTorch</li>"
    "<li>Experience serving models in production</li>"
    "<li>Nice to have: publications at NeurIPS or ICML</li></ul>"
    "<p>To apply, submit your résumé and a short cover letter. The process includes a "
    "coding interview and a research presentation.</p>"
)


def make_config(**overrides) -> dict:
    config = {
        "profile": {
            "label": "Test search",
            "summary": "Machine learning engineer looking for applied LLM work.",
            "resume": RESUME,
            "target_roles": ["machine learning engineer", "research scientist"],
            "secondary_roles": ["data scientist"],
            "keywords": ["PyTorch"],
            "dealbreakers": ["commission only"],
            "seniority": ["junior", "mid", "senior"],
            "locations": {"countries": ["SG"], "remote": "include"},
            "work_authorization": {"SG": "citizen"},
        },
        "sources": {
            "directory": {"enabled": True},
            "mycareersfuture": {"enabled": True},
            "amazon": {"enabled": False},
            "workday": {"enabled": False},
        },
        "search": {"queries": ["machine learning"], "screen_limit": 20},
        "ranking": {"min_fit": 6, "max_items": 10},
        "analysis": {"deep_brief": 2},
    }
    for key, value in overrides.items():
        config[key] = {**config.get(key, {}), **value}
    return config


def raw(
    external_id: str,
    title: str,
    *,
    location: str = "Singapore",
    description: str = ML_BODY,
    board: str = "greenhouse:acme",
    source: str = "greenhouse",
    company: str = "Acme AI",
    days_ago: float = 1,
    deadline: datetime | None = None,
    salary: Salary | None = None,
    employment_type: str | None = "Full-time",
    extra: dict | None = None,
) -> RawPosting:
    return RawPosting(
        source=source,
        board=board,
        external_id=external_id,
        title=title,
        company=company,
        url=f"https://boards.greenhouse.io/acme/jobs/{external_id}",
        apply_url=f"https://boards.greenhouse.io/acme/jobs/{external_id}#app",
        description=description,
        locations=(location,) if location else (),
        employment_type=employment_type,
        posted_at=NOW - timedelta(days=days_ago),
        deadline_at=deadline,
        salary=salary,
        extra=extra
        if extra is not None
        else {"questions": {"kind": "greenhouse", "slug": "acme", "job_id": external_id}},
    )


def acme_board() -> list[RawPosting]:
    return [
        raw("101", "Machine Learning Engineer"),
        raw("102", "Research Scientist, Large Language Models"),
        raw("103", "Account Executive", description="<p>Sell our platform. Quota carrying.</p>"),
        raw("104", "Machine Learning Engineer", location="San Francisco, CA"),
        raw("105", "Senior Engineering Manager, ML"),
        raw("106", "Machine Learning Intern"),
        raw("107", "Sales Lead", description="<p>This role is commission only.</p>"),
    ]


def mcf_results() -> list[RawPosting]:
    return [
        raw(
            "a" * 32,
            "Data Scientist (Machine Learning)",
            source="mycareersfuture",
            board="mycareersfuture",
            company="Bigco Pte. Ltd.",
            salary=Salary(minimum=8000, maximum=12000, currency="SGD", period="month"),
            extra={"skills": ["Python", "PyTorch"], "posted_by_agency": False},
        ),
    ]


# Fit the fake model gives, by title fragment.
FITS = {
    "Machine Learning Engineer": 9,
    "Research Scientist": 8,
    "Data Scientist": 7,
    "Account Executive": 1,
}


class FakeModel:
    model_id = "fake-model"

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[str] = []
        self.prompts: list[str] = []

    async def complete_json(self, *, system, user, schema, **_kwargs):
        from agentic_sdk.model import ModelRequestError

        self.prompts.append(user)
        if self.fail:
            self.calls.append("fail")
            raise ModelRequestError("endpoint down", retryable=True)
        if schema is ScreeningBatch:
            self.calls.append("screen")
            judgments = []
            for header in re.findall(r"<posting>\n(\{.*?\})\n", user):
                data = json.loads(header)
                fit = next((v for k, v in FITS.items() if k in data["title"]), 5)
                role = "data scientist" if "Data Scientist" in data["title"] else ""
                judgments.append(
                    Screening(
                        posting_id=data["posting_id"],
                        fit=fit,
                        role=role,
                        reason=f"Fits because of {data['title']}.",
                    )
                )
            return ScreeningBatch(judgments=judgments)
        if schema is Brief:
            self.calls.append("brief")
            return Brief(
                tldr="Build LLM products on an applied ML team in Singapore.",
                team="Applied ML",
                why_it_fits="You train transformer models in PyTorch.",
                watch_outs=["Research presentation in the loop."],
                requirements=[
                    Requirement(
                        text="3+ years of PyTorch",
                        kind="must",
                        category="skill",
                        quote="3+ years of experience with PyTorch",
                        status="met",
                        resume_evidence="Trained transformer models in PyTorch on 64 GPUs",
                    ),
                    Requirement(
                        text="Production model serving",
                        kind="must",
                        quote="Experience serving models in production",
                        status="met",
                        resume_evidence="this evidence is not in the resume at all",
                    ),
                    Requirement(
                        text="Kubernetes",
                        kind="must",
                        quote="Deep Kubernetes expertise required",  # invented
                        status="gap",
                    ),
                ],
                process=Process(
                    documents=[
                        Document(name="Résumé", quote="submit your résumé"),
                        Document(name="Cover letter", quote="a short cover letter"),
                    ],
                    steps=[Quoted(text="Coding interview", quote="a coding interview")],
                ),
                fit=8,
            )
        if schema is ApplicationDrafts:
            self.calls.append("drafts")
            return ApplicationDrafts(
                cover_letter=(
                    "I trained transformer models in PyTorch. I also led a team at Google."
                ),
                resume_bullets=[
                    DraftBullet(
                        bullet="Trained transformer models in PyTorch on 64 GPUs",
                        based_on="Trained transformer models in PyTorch on 64 GPUs",
                    ),
                    DraftBullet(bullet="Won the Turing Award", based_on="Turing Award"),
                ],
                answers=[DraftAnswer(question="Why Acme?", answer="I like LLM products.")],
                checklist=["Résumé", "Cover letter"],
            )
        raise AssertionError(f"unexpected schema {schema}")

    async def aclose(self) -> None:
        return None


class FakeEmbedder:
    model_id = "fake-embedding"
    concepts = ["machine learning", "research", "language model", "sales", "data", "pytorch"]

    async def embed(self, texts):
        return [
            [1.0 if c in text.lower() else 0.0 for c in self.concepts] + [0.1] for text in texts
        ]

    async def aclose(self) -> None:
        return None


class FakeSources:
    """Replaces every network fetcher; boards map slug -> postings or an exception."""

    def __init__(self) -> None:
        self.boards: dict[str, list[RawPosting] | Exception] = {"acme": acme_board()}
        self.mcf: list[RawPosting] | Exception = mcf_results()
        self.mcf_alive: set[str] = set()
        self.urls: dict[str, RawPosting | Exception] = {}
        self.calls: list[str] = []

    def fetchers(self) -> Fetchers:
        async def greenhouse(_client, slug):
            self.calls.append(f"greenhouse:{slug}")
            value = self.boards.get(slug, SourceError("HTTP 404", retryable=False, status=404))
            if isinstance(value, Exception):
                raise value
            return BoardFetch(
                board=f"greenhouse:{slug}", kind="full_board", postings=list(value), complete=True
            )

        async def greenhouse_job(_client, slug, job_id):
            self.calls.append(f"greenhouse_job:{slug}:{job_id}")
            return RawPosting(
                source="greenhouse",
                board=f"greenhouse:{slug}",
                external_id=job_id,
                title="x",
                company="Acme AI",
                url="https://boards.greenhouse.io/acme",
                extra={
                    "questions_list": [
                        {"label": "Resume/CV", "required": True, "type": "file"},
                        {"label": "Why Acme?", "required": False, "type": "long_text"},
                    ]
                },
            )

        async def mycareersfuture(_client, query, *, max_results=200):
            self.calls.append(f"mcf:{query}")
            if isinstance(self.mcf, Exception):
                raise self.mcf
            return BoardFetch(
                board="mycareersfuture", kind="search", postings=list(self.mcf), complete=True
            )

        async def mycareersfuture_job(_client, uuid):
            self.calls.append(f"mcf_job:{uuid}")
            return object() if uuid in self.mcf_alive else None

        async def url(_client, link):
            value = self.urls[link]
            if isinstance(value, Exception):
                raise value
            return value

        async def no_sleep(_seconds):
            return None

        return Fetchers(
            greenhouse=greenhouse,
            greenhouse_job=greenhouse_job,
            mycareersfuture=mycareersfuture,
            mycareersfuture_job=mycareersfuture_job,
            url=url,
            sleep=no_sleep,
        )


DIRECTORY = [Company(name="Acme AI", ats="greenhouse", slug="acme", tags=("ai",))]


@pytest.fixture
def scout(tmp_path):
    def build(*, model=None, sources=None, embedder="fake", now=NOW):
        model = model or FakeModel()
        sources = sources or FakeSources()
        clock = {"now": now}
        url = f"sqlite+aiosqlite:///{tmp_path}/scout.db"
        agent = JobScoutAgent(
            JobStore(url),
            model_factory=lambda _budget: model,
            embedder_factory=(lambda: FakeEmbedder()) if embedder == "fake" else (lambda: None),
            fetchers=sources.fetchers(),
            directory=DIRECTORY,
            now_fn=lambda: clock["now"],
        )
        app = create_service_app(database_url=url, agent=agent)
        app.state.scout_agent = agent
        return app, model, sources, clock

    return build


def run_once(
    client: TestClient,
    config: dict,
    *,
    operation: str = "collect_and_report",
    operation_input=None,
    instance_id: str = "job-scout-test",
    expect: str = "succeeded",
) -> dict:
    payload = {
        "platform_run_id": f"test-{uuid4()}",
        "instance_id": instance_id,
        "operation": operation,
        "config_revision": 1,
        "config": config,
        "operation_input": operation_input or {},
        "execution_limits": {"timeout_seconds": 60, "max_attempts": 1, "max_model_calls": 50},
        "idempotency_key": str(uuid4()),
    }
    accepted = client.post("/v1/runs", json=payload)
    assert accepted.status_code == 202, accepted.text
    run_id = accepted.json()["run"]["run_id"]
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        status = client.get(f"/v1/runs/{run_id}").json()
        if status["state"] in {"succeeded", "failed", "cancelled", "timed_out"}:
            break
        time.sleep(0.02)
    assert status["state"] == expect, status.get("error") or status
    agent = getattr(client.app.state, "scout_agent", None)
    while agent is not None and run_id in agent._pending and time.monotonic() < deadline:
        time.sleep(0.01)  # on_success runs just after the run is marked succeeded
    if expect != "succeeded":
        return status
    return client.get(f"/v1/runs/{run_id}/result").json()["report"]


def by_title(report: dict) -> dict[str, dict]:
    return {
        item["service_fields"]["role_title"]: item
        for item in report["items"]
        if item["type"] == "job"
    }

"""Job Scout's pages, drawn from the same data the platform sends."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from agentic_sdk.contracts import (
    ReportEnvelope,
    UiFeedback,
    UiReport,
    UiRequest,
    UiRun,
    UiSavedItem,
    UiService,
    UiTrackedItem,
    UiWidgetRequest,
)

from agentic_job_scout.config import JobScoutConfig
from agentic_job_scout.operations import OPERATION_INPUT_SCHEMAS
from agentic_job_scout.ui import build_ui
from agentic_job_scout.ui.text import board_name, board_via, company, is_boilerplate

NOW = datetime(2026, 12, 22, 2, 0, tzinfo=UTC)  # 10:00 in Singapore
SERVICE = UiService(id="jobs", display_name="AI jobs", agent_type="job-scout", base="/s/jobs")
CONFIG = {
    "profile": {"label": "AI", "resume": "Trained models.", "target_roles": ["ML engineer"]},
    "companies": {"watch": [{"name": "Acme AI"}]},
    "ranking": {"min_fit": 6},
}


class Store:
    """Only what the pages read."""

    def __init__(self, boards: dict[str, Any] | Exception | None = None) -> None:
        self.found = boards or {}

    async def boards(self) -> dict[str, Any]:
        if isinstance(self.found, Exception):
            raise self.found
        return self.found


def job_item(
    job_id: str,
    title: str,
    company: str,
    *,
    score: int = 8,
    pick: str = "more",
    deadline_days: int | None = None,
) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "pick": pick,
        "company": company,
        "company_key": company.lower(),
        "role_title": title,
        "locations": ["Singapore"],
        "countries": ["SG"],
        "location_label": "Singapore",
        "workplace": "hybrid",
        "employment_type": "full_time",
        "seniority": "senior",
        "seniority_is_guess": True,
        "salary": {"minimum": 8000, "maximum": 12000, "currency": "SGD", "period": "month"},
        "fit": {
            "score": score,
            "role": "machine learning engineer",
            "reason": "Squarely your target role.",
            "seniority_fit": "match",
            "secondary": False,
        },
        "flags": ["new", "watched"],
        "source": {"kind": "greenhouse", "label": "Greenhouse", "board": "greenhouse:acme"},
        "apply_url": f"https://boards.greenhouse.io/acme/jobs/{job_id}#app",
        "analysis": "brief" if pick == "top" else "screen",
        "description_excerpt": "Join our applied ML team building LLM products.",
        "has_description": True,
        "skills": ["PyTorch"],
    }
    if pick == "top":
        fields.update(
            {
                "tldr": "Build LLM products on an applied ML team.",
                "why_it_fits": "You train transformers in PyTorch.",
                "watch_outs": ["Research presentation in the loop."],
                "requirements": [
                    {
                        "text": "3+ years of PyTorch",
                        "kind": "must",
                        "category": "skill",
                        "quote": "3+ years of experience with PyTorch",
                        "status": "met",
                        "resume_evidence": "Trained transformer models in PyTorch",
                    },
                    {
                        "text": "Kubernetes",
                        "kind": "must",
                        "category": "skill",
                        "quote": "Experience with Kubernetes",
                        "status": "gap",
                        "resume_evidence": "",
                    },
                ],
                "fit_summary": {
                    "must_total": 2,
                    "must_met": 1,
                    "must_partial": 0,
                    "gaps": ["Kubernetes"],
                    "unknown": 0,
                    "checked_against_resume": True,
                },
                "process": {
                    "apply_url": "https://boards.greenhouse.io/acme/jobs/1#app",
                    "documents": [{"name": "Cover letter", "required": True, "quote": "x"}],
                    "steps": [{"text": "Coding interview", "quote": "a coding interview"}],
                    "deadline_quote": "",
                    "authorization": None,
                },
                "questions": [{"label": "Why Acme?", "required": True, "type": "long_text"}],
                "claims_dropped": 1,
            }
        )
    dates: dict[str, Any] = {"published_at": (NOW - timedelta(days=1)).isoformat()}
    if deadline_days is not None:
        dates["deadline_at"] = (NOW + timedelta(days=deadline_days)).isoformat()
    return {
        "id": f"job-scout:job:{job_id}",
        "type": "job",
        "title": f"{title} · {company}",
        "source_url": f"https://boards.greenhouse.io/acme/jobs/{job_id}",
        "relevance": "You train transformers in PyTorch.",
        "analysis_level": "full_text" if pick == "top" else "abstract_only",
        "dates": dates,
        "service_fields": fields,
    }


def job_update(job_id: str, kind: str, headline: str) -> dict[str, Any]:
    return {
        "id": f"job-scout:update:{job_id}:{kind}",
        "type": "job_update",
        "title": "Machine Learning Engineer · Acme AI",
        "source_url": f"https://boards.greenhouse.io/acme/jobs/{job_id}",
        "relevance": headline,
        "service_fields": {
            "pick": "update",
            "kind": kind,
            "headline": headline,
            "detail": "It disappeared from Acme AI's job board around 17 Dec.",
            "changes": [],
            "tracked_status": "applied",
            "job_item_id": f"job-scout:job:{job_id}",
            "company": "Acme AI",
            "role_title": "Machine Learning Engineer",
            "location_label": "Singapore",
            "apply_url": "https://boards.greenhouse.io/acme/jobs/1",
            "source": {"kind": "greenhouse", "label": "Greenhouse"},
            **({"suggested_status": "closed"} if kind == "closed" else {}),
        },
    }


def suggestion(name: str) -> dict[str, Any]:
    return {
        "id": "job-scout:company:" + name.split()[0].lower(),
        "type": "company_suggestion",
        "title": name,
        "source_url": "https://jobs.example.com/1",
        "relevance": f"3 good-fit postings at {name}",
        "service_fields": {
            "pick": "suggestion",
            "company": name,
            "jobs": ["Engineer (fit 9/10)", "Scientist (fit 8/10)", "Lead (fit 8/10)"],
        },
    }


def report(items: list[dict[str, Any]], run_id: str = "r1", operation="collect_and_report"):
    return UiReport(
        id=f"report-{run_id}",
        run_id=run_id,
        operation=operation,
        started_at=NOW - timedelta(hours=1),
        envelope=ReportEnvelope.model_validate(
            {
                "run_id": run_id,
                "generated_at": NOW.isoformat(),
                "outcome": "new_results" if items else "no_new_results",
                "title": "AI jobs",
                "recap": "New jobs.",
                "items": items,
                "coverage": {
                    "sources_checked": ["greenhouse:openai"],
                    "funnel": [{"key": "collected", "label": "Open postings read", "count": 8763}],
                },
            }
        ),
    )


def run(run_id: str = "r1", hours_ago: int = 1, operation="collect_and_report", **extra) -> UiRun:
    values = {"items": 2, "picks": {"top": 1, "more": 1}, **extra}
    return UiRun(
        report_id=f"report-{run_id}",
        run_id=run_id,
        operation=operation,
        started_at=NOW - timedelta(hours=hours_ago),
        title=extra.pop("title", "AI jobs"),
        outcome="new_results",
        **{key: value for key, value in values.items() if key != "title"},
    )


def tracked(item: dict[str, Any], status: str, **extra: Any) -> UiTrackedItem:
    return UiTrackedItem(
        item_id=item["id"],
        title=item["title"],
        source_url=item["source_url"],
        run_id="r0",
        status=status,
        status_since=NOW - timedelta(days=2),
        data=item,
        **extra,
    )


JOBS = [
    job_item("j1", "ML Engineer", "Acme AI", score=9, pick="top"),
    job_item("j2", "Data Scientist", "Globex", score=7),
]


def request(kind: type = UiRequest, **values: Any) -> Any:
    base = {"service": SERVICE, "now": NOW, "timezone": "Asia/Singapore", "config": CONFIG}
    return kind(**{**base, **values})


def draw(tab: str, store: Store | None = None, **values: Any) -> str:
    html = asyncio.run(build_ui(store or Store()).render_view(tab, request(**values))).html
    # What the platform would drop anyway must not be there in the first place.
    assert "<script" not in html and " style=" not in html and " onclick" not in html
    for action in re.findall(r'<form[^>]*action="([^"]*)"', html):
        assert action.startswith("/services/jobs/")
    return html


def widget(size: str = "m", **values: Any):
    made = request(UiWidgetRequest, size=size, **values)
    return asyncio.run(build_ui(Store()).render_widget(made))


# --- Desk --------------------


def test_the_desk_before_the_first_search():
    html = draw("desk")
    assert "No search yet" in html and "Nothing tracked yet" in html
    assert 'action="/services/jobs/operations/analyze_posting"' in html


def test_the_desk_lists_matches_and_opens_the_best():
    html = draw("desk", report=report(JOBS), runs=[run()])
    assert "2 of 8,763 open postings" in html
    assert html.index("Briefed in full") < html.index("Rated from the posting")
    assert "<h2>ML Engineer</h2>" in html
    assert "meets 1 of 2 required" in html
    assert "You train transformers in PyTorch." in html
    assert "Coding interview" in html and "Cover letter" in html and "Why Acme?" in html
    assert "SGD" in html
    assert 'class="box desk"' in html  # a phone shows the list first


def test_a_chosen_job_opens_with_its_forms():
    html = draw("desk", report=report(JOBS), runs=[run()], query={"item": "job-scout:job:j2"})
    assert "<h2>Data Scientist</h2>" in html and 'class="box desk open"' in html
    assert 'action="/services/jobs/items/job-scout%3Ajob%3Aj2/track"' in html
    assert 'action="/services/jobs/operations/prepare_application"' in html
    assert "Next job" not in html  # it is the last one


def test_drafting_needs_a_resume():
    config = {**CONFIG, "profile": {"label": "AI", "resume": " "}}
    html = draw("desk", report=report(JOBS), runs=[run()], config=config)
    assert "operations/prepare_application" not in html
    assert "add it first" in html


def test_the_board_puts_each_job_in_its_stage():
    entries = [
        tracked(JOBS[0], "applied", note="Referred by Sam"),
        tracked(job_item("j3", "Closed Role", "Initech"), "rejected"),
    ]
    kept = UiSavedItem(
        item_id=JOBS[1]["id"],
        title="x",
        source_url="https://x.example",
        run_id="r1",
        updated_at=NOW,
        saved=True,
        data=JOBS[1],
    )
    html = draw("desk", tracking=entries, saved=[kept])
    assert "2 active" in html
    applied = html[html.index('aria-label="Applied"') :]
    assert "ML Engineer" in applied and "Referred by Sam" in applied
    interested = html[html.index('aria-label="Interested"') : html.index('aria-label="Preparing"')]
    assert "Data Scientist" in interested and "Saved, not tracked" in interested
    assert "Finished · 1" in html and "Closed Role" in html
    # On a phone the first stage with something in it is open; ?stage= picks another.
    assert '<section class="on" aria-label="Interested">' in html
    chosen = draw("desk", tracking=entries, query={"stage": "applied"})
    assert '<section class="on" aria-label="Applied">' in chosen


def test_deadlines_count_local_days():
    late_evening = datetime(2026, 12, 23, 23, 59, tzinfo=UTC) - timedelta(hours=8)
    html = draw(
        "desk",
        tracking=[tracked(JOBS[0], "preparing", deadline_at=late_evening, own_deadline=True)],
    )
    assert "closes tomorrow" in html
    assert 'value="2026-12-23"' in html


def test_changes_to_tracked_jobs_come_first():
    items = [job_update("j1", "closed", "Taken down"), *JOBS]
    html = draw("desk", report=report(items), runs=[run()])
    assert "Changes to jobs you track" in html and "Taken down" in html
    assert 'name="status" value="closed">Mark closed' in html
    assert "2 of 8,763" in html  # an update is not a match


def test_an_analyzed_posting_is_shown_on_its_own():
    item = job_item("a1", "Applied Scientist", "Acme AI", pick="analyzed")
    item["service_fields"]["filter"] = {"reason": "Based in New York; you want Singapore."}
    asked = report([item], "r9", "analyze_posting")
    html = draw("desk", report=asked, runs=[run()])
    assert "Back to the desk" in html and "<h2>Applied Scientist</h2>" in html
    assert "New York" in html
    assert "New matches" not in html


def test_a_draft_marks_what_the_resume_does_not_back():
    item = {
        "id": "job-scout:kit:1",
        "type": "application_kit",
        "title": "Application",
        "source_url": "https://jobs.example.com/1",
        "relevance": "Draft",
        "service_fields": {
            "pick": "kit",
            "role_title": "ML Engineer",
            "company": "Acme AI",
            "job_item_id": "job-scout:job:j1",
            "flagged": 1,
            "cover_letter": [
                {"text": "I trained models."},
                {"text": "I led ten people.", "unsupported": ["ten people"]},
            ],
            "resume_bullets": [{"text": "Trained models", "grounded": True, "based_on": "x"}],
            "answers": [{"question": "Why Acme?", "answer": [{"text": "The work."}]}],
        },
    }
    html = draw("desk", report=report([item], "r9", "prepare_application"))
    assert "1 passage marked" in html
    assert "ten people" in html and html.count("<mark") == 1
    assert "Why Acme?" in html


def test_text_from_a_posting_stays_text():
    item = job_item("x", "<img src=x onerror=alert(1)>", "<b>Evil</b>", pick="top")
    html = asyncio.run(
        build_ui(Store()).render_view("desk", request(report=report([item]), runs=[run()]))
    ).html
    assert "<img src=x" not in html and "<b>Evil" not in html


# --- Companies, history, profile --------------------


def test_companies_suggests_what_is_not_watched_yet():
    boards = {
        "greenhouse:openai": state(count=895),
        "workday:adobe": state(count=46, failures=2, error="HTTP 429"),
    }
    items = [suggestion("BYTEDANCE PTE. LTD."), suggestion("Acme AI")]
    html = draw("companies", Store(boards), report=report(items))
    assert "ByteDance" in html and "and 1 more" in html
    assert html.count(">Watch</button>") == 2  # the suggestion and the add form
    assert 'aria-label="Remove Acme AI"' in html
    assert html.index("Adobe") < html.index("OpenAI")  # trouble first
    assert "HTTP 429" in html and "2 boards" in html


def state(count: int, failures: int = 0, error: str | None = None) -> dict[str, Any]:
    return {
        "kind": "greenhouse",
        "complete_reads": 1,
        "last_attempt_at": NOW,
        "last_count": count,
        "consecutive_failures": failures,
        "last_error": error,
    }


def test_companies_works_without_the_job_database():
    html = draw("companies", Store(RuntimeError("down")))
    assert "No board read yet" in html and "Acme AI" in html


def test_history_keeps_searches_and_questions_apart():
    runs = [
        run("r1", sources_failed=["workday:adobe"]),
        run("r2", 3, operation="analyze_posting", title="Analysis: ML Engineer"),
    ]
    html = draw("history", runs=runs)
    assert "Adobe" in html
    assert html.index("Postings you asked about") < html.index("Analysis: ML Engineer")


def test_every_profile_field_exists_and_shows_its_real_default():
    """A wrong name could not be saved; a wrong default would be saved without being asked."""
    minimal = {"profile": {"label": "A", "target_roles": ["x"]}}
    real = JobScoutConfig.model_validate(minimal).model_dump(mode="json")
    html = draw("profile", config=minimal)
    names = set(re.findall(r'<(?:input|textarea|select)[^>]* name="([a-z_.]+\.[a-z_.]+)"', html))
    assert len(names) > 8
    for name in names:
        node = real
        for part in name.split("."):
            assert part in node, name
            node = node[part]
    for name, shown in re.findall(
        r'<input[^>]*type="(?:number|range)"[^>]*name="([^"]+)"[^>]*value="([^"]*)"', html
    ):
        node = real
        for part in name.split("."):
            node = node[part]
        assert shown == str(node), name
    for name, checked in re.findall(
        r'<input[^>]*type="checkbox"[^>]*name="([^"]+)"[^>]*?( checked)?>', html
    ):
        node = real
        for part in name.split("."):
            node = node[part]
        assert bool(checked) == node, name


def test_profile_shows_the_saved_values():
    html = draw("profile")
    assert "Trained models." in html and "ML engineer" in html
    assert 'action="/services/jobs/profile"' in html
    assert 'name="profile.resume"' in html and 'name="revision"' in html


def test_the_resume_is_declared_private():
    assert build_ui(Store()).describe().private_config == ["profile.resume"]


# --- Widget --------------------


@pytest.mark.parametrize("size", ["s", "m", "l"])
def test_widget_counts_matches_and_applications(size):
    made = widget(
        size, filled_report=report(JOBS), runs=[run()], tracking=[tracked(JOBS[0], "applied")]
    )
    assert "8,763 open postings" in made.html and "ML Engineer" in made.html
    assert ("Interview" in made.html) == (size != "s")
    assert made.attention == []


def test_widget_says_what_needs_you():
    soon = tracked(JOBS[0], "preparing", deadline_at=NOW + timedelta(days=1))
    made = widget(
        filled_report=report(JOBS),
        runs=[run(sources_failed=["workday:adobe"], picks={"top": 1, "update": 2})],
        tracking=[soon],
        config={"profile": {}},
    )
    notes = [f"{note.text} {note.detail}" for note in made.attention]
    assert "ML Engineer closes tomorrow." in notes[0]
    assert "2 changes to jobs you track" in notes[1]
    assert "no résumé" in notes[2]
    assert "Adobe couldn't be read" in notes[3]
    assert made.attention[0].query == {"item": JOBS[0]["id"], "run": "r0"}


def test_widget_does_not_warn_once_you_applied():
    done = tracked(JOBS[0], "applied", deadline_at=NOW + timedelta(days=1))
    assert widget(filled_report=report(JOBS), runs=[run()], tracking=[done]).attention == []


def test_empty_widget_points_to_the_profile():
    made = widget()
    assert "No search yet" in made.html and 'href="/s/jobs/profile"' in made.html


# --- Markdown and names --------------------


def test_markdown_has_requirements_and_updates():
    items = [job_update("j1", "closed", "Taken down"), *JOBS]
    made = asyncio.run(build_ui(Store()).render_markdown(request(report=report(items))))
    assert made.markdown.startswith("# AI jobs")
    for part in ("ML Engineer", "3+ years of PyTorch", "Taken down", "Data Scientist"):
        assert part in made.markdown


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("SALESFORCE.COM SINGAPORE PTE. LTD.", "Salesforce"),
        ("BYTEDANCE PTE. LTD.", "ByteDance"),
        ("KEYSIGHT TECHNOLOGIES SINGAPORE (SALES) PTE. LTD.", "Keysight Technologies"),
        ("NVIDIA", "NVIDIA"),
        ("", ""),
        (None, ""),
    ],
)
def test_company_names_read_like_brands(raw, shown):
    assert company(raw) == shown


def test_board_names():
    assert board_name("greenhouse:openai", {"greenhouse:openai": "OpenAI"}) == "OpenAI"
    assert board_name("mycareersfuture", {}) == "MyCareersFuture"
    assert board_name("lever:some-startup", {}) == "Some Startup"
    assert (board_via("workday:adobe"), board_via("amazon")) == ("Workday", "Search")


def test_watch_outs_that_say_nothing_are_dropped():
    assert is_boilerplate("The posting does not state a salary.")
    assert not is_boilerplate("It asks for 3+ years of experience.")


def test_a_saved_and_rated_job_shows_both():
    html = draw(
        "desk",
        report=report(JOBS),
        runs=[run()],
        feedback={JOBS[0]["id"]: UiFeedback(saved=True, rating="relevant")},
    )
    reader = html[html.index("<h2>ML Engineer</h2>") :]
    assert reader.count('aria-pressed="true"') == 2


# --- Telegram recap -----------------------------------------------------------------------------


def recap_of(*items: dict[str, Any]):
    return asyncio.run(build_ui(Store()).render_digest(request(report=report(list(items)))))


def test_the_recap_lists_attention_then_the_top_jobs():
    made = recap_of(
        job_update("u1", "closed", "The posting was taken down"), *JOBS, suggestion("Initech")
    )
    lines = made.html.split("\n")
    assert lines[0] == "<b>AI jobs</b>"
    assert lines[1].startswith("⊘ The posting was taken down: <a ")
    assert lines[3] == "2 new for you out of 8,763 open postings"
    assert lines[5].startswith("1. <a ") and "ML Engineer</a> · Acme AI" in lines[5]
    assert lines[5].endswith("9/10")
    assert "Initech" not in made.html  # suggestions stay in the report
    assert made.save == [job["id"] for job in JOBS]  # and get no button


def test_the_recap_of_one_analyzed_posting():
    job = job_item("a1", "Applied Scientist", "Acme AI", pick="analyzed")
    job["service_fields"]["filter"] = {"reason": "Based in New York; you want Singapore."}
    text = recap_of(job).html
    assert "Applied Scientist" in text and "⚠ Based in New York" in text


def test_a_message_to_the_bot_starts_an_analysis():
    message = build_ui(Store()).describe().message
    properties = OPERATION_INPUT_SCHEMAS[message.operation]["properties"]
    assert {message.link_field, message.text_field} <= set(properties)
    assert message.max_text == properties[message.text_field]["maxLength"]

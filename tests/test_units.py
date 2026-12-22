from __future__ import annotations

import asyncio
import json
from datetime import timedelta

from agentic_job_scout.config import JobScoutConfig, redact_contact_details
from agentic_job_scout.filters import evaluate
from agentic_job_scout.geo import parse_place
from agentic_job_scout.normalize import company_key, html_to_text, normalize, seniority
from agentic_job_scout.sources.ats import _ashby_salary, _greenhouse_posting
from agentic_job_scout.sources.directory import slug_candidates
from agentic_job_scout.sources.search import amazon_posting, mcf_posting
from agentic_job_scout.sources.url import is_blocked, posting_from_html, posting_from_text
from agentic_job_scout.store import JobStore
from agentic_job_scout.verify import normalize_text, parse_date, parse_salary, quote_in
from conftest import NOW, make_config, raw

# --- sources -----------------------------------------------------------------------------


def test_greenhouse_entry_is_parsed_with_locations_deadline_and_question_ref():
    posting = _greenhouse_posting(
        "acme",
        {
            "id": 42,
            "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/42",
            "title": " Research Engineer ",
            "company_name": "Acme AI",
            "location": {"name": "Singapore; Remote - APAC"},
            "content": "&lt;p&gt;Build models&lt;/p&gt;",
            "first_published": "2026-12-01T10:00:00-05:00",
            "application_deadline": "2027-01-15",
            "departments": [{"name": "Research"}],
            "metadata": [{"name": "Location Type", "value": "Hybrid"}],
        },
    )
    assert posting.title == "Research Engineer"
    assert posting.locations == ("Singapore", "Remote - APAC")
    assert posting.description == "<p>Build models</p>"
    assert posting.deadline_at.year == 2027
    assert posting.workplace == "Hybrid"
    assert posting.extra["questions"] == {"kind": "greenhouse", "slug": "acme", "job_id": "42"}


def test_mycareersfuture_entry_keeps_salary_level_and_agency_facts():
    entry = {
        "uuid": "b" * 32,
        "title": "Machine Learning Engineer",
        "description": "<p>Build ML.</p>",
        "salary": {"minimum": 7000, "maximum": 11000, "type": {"salaryType": "Monthly"}},
        "postedCompany": {"name": "Recruit Agency Pte Ltd"},
        "hiringCompany": {"name": "Bigco Pte Ltd"},
        "positionLevels": [{"position": "Senior Executive"}],
        "employmentTypes": [{"employmentType": "Full Time"}],
        "skills": [{"skill": "PyTorch"}],
        "minimumYearsExperience": 3,
        "address": {"district": "Downtown"},
        "metadata": {
            "jobDetailsUrl": "https://www.mycareersfuture.gov.sg/job/x",
            "newPostingDate": "2026-12-10",
            "expiryDate": "2027-01-09",
            "isPostedOnBehalf": True,
        },
    }
    posting = mcf_posting(entry)
    assert posting.company == "Bigco Pte Ltd"
    assert posting.salary.minimum == 7000 and posting.salary.period == "month"
    assert posting.deadline_at is None  # listing expiry is not a deadline
    assert posting.extra["posted_by_agency"] is True
    assert posting.extra["skills"] == ["PyTorch"]
    normalized = normalize(posting)
    assert normalized.employment_type == "full_time"
    assert normalized.countries == {"SG"}
    hidden = mcf_posting({**entry, "metadata": {**entry["metadata"], "isHideSalary": True}})
    assert hidden.salary is None


def test_amazon_entry_folds_qualifications_into_the_description():
    posting = amazon_posting(
        {
            "id_icims": "2890001",
            "job_path": "/en/jobs/2890001/applied-scientist",
            "title": "Applied Scientist",
            "normalized_location": "Singapore, SGP",
            "description": "Build recommendation models.",
            "basic_qualifications": "- PhD in machine learning",
            "preferred_qualifications": "- Publications",
            "posted_date": "December 2, 2026",
            "job_schedule_type": "full-time",
        }
    )
    assert posting.url == "https://www.amazon.jobs/en/jobs/2890001/applied-scientist"
    assert "PhD in machine learning" in posting.description
    assert posting.posted_at.day == 2
    assert normalize(posting).countries == {"SG"}


def test_ashby_salary_uses_only_salary_components():
    salary = _ashby_salary(
        {
            "compensation": {
                "scrapeableCompensationSalarySummary": "$200K – $260K",
                "compensationTiers": [
                    {
                        "components": [
                            {
                                "compensationType": "Salary",
                                "currencyCode": "USD",
                                "interval": "1 YEAR",
                                "minValue": 200000,
                                "maxValue": 260000,
                            },
                            {"compensationType": "EquityPercentage", "minValue": 0.1},
                        ]
                    }
                ],
            }
        }
    )
    assert (salary.minimum, salary.maximum, salary.currency, salary.period) == (
        200000,
        260000,
        "USD",
        "year",
    )


def test_careers_page_json_ld_and_blocked_sites():
    page = (
        "<html><head><title>Jobs</title><script type='application/ld+json'>"
        + json.dumps(
            {
                "@context": "https://schema.org",
                "@type": "JobPosting",
                "title": "ML Engineer",
                "hiringOrganization": {"name": "Pageco"},
                "description": "<p>Train models.</p>",
                "datePosted": "2026-12-01",
                "validThrough": "2027-01-31",
                "jobLocation": {
                    "@type": "Place",
                    "address": {"addressLocality": "Singapore", "addressCountry": "SG"},
                },
                "employmentType": "FULL_TIME",
            }
        )
        + "</script></head><body>x</body></html>"
    )
    posting = posting_from_html(page, "https://careers.pageco.com/jobs/1")
    assert posting.company == "Pageco" and posting.title == "ML Engineer"
    assert posting.deadline_at.month == 1
    assert normalize(posting).countries == {"SG"}
    assert normalize(posting).employment_type == "full_time"
    assert is_blocked("https://www.linkedin.com/jobs/view/123")
    assert is_blocked("https://sg.indeed.com/viewjob?jk=1")
    assert not is_blocked("https://jobs.lever.co/acme/1")
    pasted = posting_from_text("We are hiring. " * 30, company="Co", title="Engineer")
    assert pasted.url.startswith("https://agentic.invalid/pasted/")


def test_slug_candidates():
    assert slug_candidates("Hugging Face, Inc.") == ["huggingface", "hugging-face", "hugging"]


# --- normalization -------------------------------------------------------------------------


def test_places_countries_and_remote():
    assert parse_place("San Francisco, CA").countries == ("US",)
    assert parse_place("Singapore").countries == ("SG",)
    remote_us = parse_place("Remote - US")
    assert remote_us.remote and remote_us.countries == ("US",)
    unknown = parse_place("Remote")  # region not stated: remote, but not "anywhere"
    assert unknown.remote and not unknown.worldwide and unknown.countries == ()
    anywhere = parse_place("Remote - Worldwide")
    assert anywhere.remote and anywhere.worldwide
    assert "GB" in parse_place("EMEA").countries


def test_text_titles_and_companies():
    text = html_to_text("<p>Intro</p><ul><li>One</li><li>Two</li></ul><script>x()</script>")
    assert "- One" in text and "- Two" in text and "x()" not in text
    assert company_key("Acme AI, Inc.") == company_key("acme ai")
    assert seniority("Senior Machine Learning Engineer")[0] == "senior"
    assert seniority("Machine Learning Intern")[0] == "intern"
    assert seniority("Staff Research Scientist")[0] == "staff"


def test_resume_redaction():
    redacted = redact_contact_details(
        "Kim\nkim@example.com\n+65 9123 4567\nhttps://kim.dev\nPyTorch"
    )
    assert "example.com" not in redacted and "9123" not in redacted and "kim.dev" not in redacted
    assert "PyTorch" in redacted


# --- filters -------------------------------------------------------------------------------


def _config(**profile):
    config = make_config()
    config["profile"].update(profile)
    return JobScoutConfig.model_validate(config)


def test_unknown_location_is_kept_and_flagged():
    result = evaluate(normalize(raw("1", "ML Engineer", location="")), _config(), now=NOW)
    assert result.passed and "location_unknown" in result.flags


def test_remote_modes():
    remote = normalize(raw("1", "ML Engineer", location="Remote"))
    assert evaluate(remote, _config(), now=NOW).passed
    excluded = _config(locations={"countries": ["SG"], "remote": "exclude"})
    assert not evaluate(remote, excluded, now=NOW).passed
    only = _config(locations={"countries": ["SG"], "remote": "only"})
    onsite = normalize(raw("2", "ML Engineer", location="Singapore"))
    assert not evaluate(onsite, only, now=NOW).passed


def test_sponsorship_and_citizenship():
    text = "<p>Build ML.</p><p>We are unable to sponsor visas for this role.</p>"
    posting = normalize(raw("1", "ML Engineer", location="New York, NY", description=text))
    needs = _config(
        locations={"countries": ["US"], "remote": "include"},
        work_authorization={"US": "needs_sponsorship"},
    )
    result = evaluate(posting, needs, now=NOW)
    assert not result.passed and result.key == "authorization"
    citizen = _config(
        locations={"countries": ["US"], "remote": "include"}, work_authorization={"US": "citizen"}
    )
    assert evaluate(posting, citizen, now=NOW).passed
    sg_only = normalize(
        raw(
            "2",
            "ML Engineer",
            description="<p>Open to Singaporeans only.</p><p>Singapore citizens only.</p>",
        )
    )
    pr = _config(work_authorization={"SG": "permanent_resident"})
    assert evaluate(sg_only, pr, now=NOW).key == "authorization"


def test_salary_floor_compares_annualised_pay_in_the_same_currency():
    from agentic_job_scout.sources.base import Salary

    monthly = normalize(
        raw(
            "1",
            "ML Engineer",
            salary=Salary(minimum=4000, maximum=6000, currency="SGD", period="month"),
        )
    )
    floor = _config(salary_floor={"amount": 100000, "currency": "SGD", "period": "year"})
    assert evaluate(monthly, floor, now=NOW).key == "salary"
    usd = normalize(
        raw(
            "2",
            "ML Engineer",
            salary=Salary(minimum=50000, maximum=60000, currency="USD", period="year"),
        )
    )
    assert evaluate(usd, floor, now=NOW).passed  # different currency: never dropped


def test_old_postings_and_wrong_employment_types_are_dropped():
    old = normalize(raw("1", "ML Engineer", days_ago=200))
    assert evaluate(old, _config(), now=NOW).key == "age"
    contract = normalize(raw("2", "ML Engineer", employment_type="Contract"))
    assert evaluate(contract, _config(), now=NOW).key == "employment_type"
    unknown = normalize(raw("3", "ML Engineer", employment_type=None))
    assert evaluate(unknown, _config(), now=NOW).passed


# --- verification --------------------------------------------------------------------------


def test_quotes_must_be_verbatim_modulo_spacing_and_case():
    source = normalize_text("You have 3+ years  of experience with PyTorch.\nYou like JAX.")
    assert quote_in("3+ years of experience with pytorch", source)
    assert quote_in("3+ years of experience … You like JAX", source)
    assert not quote_in("5+ years of experience with PyTorch", source)
    assert not quote_in("PyTorch", source)  # too short to count as evidence


def test_salary_and_date_parsing():
    salary = parse_salary("The base salary range is $150k - $200k per year.")
    assert (salary.minimum, salary.maximum, salary.currency, salary.period) == (
        150000,
        200000,
        "USD",
        "year",
    )
    monthly = parse_salary("S$8,000 to S$12,000 monthly")
    assert monthly.currency == "SGD" and monthly.period == "month"
    assert parse_date("Applications close on 15 January 2027").month == 1


# --- store ---------------------------------------------------------------------------------


def test_store_dedups_across_sources_and_truncated_reads_never_close(tmp_path):
    async def scenario():
        store = JobStore(f"sqlite+aiosqlite:///{tmp_path}/s.db")
        await store.initialize()
        board = normalize(raw("1", "Machine Learning Engineer"))
        mcf = normalize(
            raw(
                "c" * 32,
                "Machine Learning Engineer",
                source="mycareersfuture",
                board="mycareersfuture",
            )
        )
        other = normalize(raw("2", "Research Scientist"))
        ids = await store.upsert_postings([board, other], NOW)
        ids |= await store.upsert_postings([mcf], NOW)
        assert ids[mcf.posting_id] == ids[board.posting_id]
        assert ids[other.posting_id] != ids[board.posting_id]
        await store.record_board(
            "greenhouse:acme", "full_board", now=NOW, complete=True, count=2, error=None
        )
        for day in (1, 2, 3):
            now = NOW + timedelta(days=day)
            await store.upsert_postings([other], now)
            closed = await store.record_board(
                "greenhouse:acme", "full_board", now=now, complete=False, count=1, error=None
            )
            assert closed == []
        # A search source never closes postings by absence.
        for day in (4, 5):
            await store.record_board(
                "mycareersfuture",
                "search",
                now=NOW + timedelta(days=day),
                complete=True,
                count=0,
                error=None,
            )
        assert (await store.posting(mcf.posting_id))["closed_at"] is None
        # Two complete reads without it close it; seeing it again reopens it.
        for day in (6, 7):
            now = NOW + timedelta(days=day)
            await store.upsert_postings([other], now)
            closed = await store.record_board(
                "greenhouse:acme", "full_board", now=now, complete=True, count=1, error=None
            )
        assert closed == [board.posting_id]
        await store.upsert_postings([board], NOW + timedelta(days=20))
        row = await store.posting(board.posting_id)
        assert row["closed_at"] is None and row["reopened_at"] is not None
        await store.close()

    asyncio.run(scenario())


def test_company_names_are_readable_and_match_across_sources():
    from agentic_job_scout.normalize import display_company
    from agentic_job_scout.pipeline import search_queries

    assert display_company("BYTEDANCE PTE. LTD.") == "ByteDance"
    assert display_company("DBS BANK LTD.") == "DBS Bank"
    assert display_company("OpenAI, Inc.") == "OpenAI"
    assert company_key("SALESFORCE.COM SINGAPORE PTE. LTD.") == company_key("Salesforce")
    assert search_queries(["machine learning engineer", "applied scientist"]) == [
        "machine learning engineer",
        "applied scientist",
        "machine learning",
    ]

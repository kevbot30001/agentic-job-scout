"""Job Scout preferences (non-secret).

The JSON Schema in the manifest is generated from these models, so the agent's
validation and the platform's validation cannot drift apart (a test keeps the
shipped ``schemas/config.schema.json`` in sync).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal

from agentic_sdk.contracts import AgentModel
from pydantic import Field, ValidationInfo, field_validator, model_validator

SCHEMAS_DIR = Path(__file__).parent / "schemas"
SCHEMA_PATH = SCHEMAS_DIR / "config.schema.json"
EXAMPLE_PATH = Path(__file__).parent / "data" / "example-config.json"
CONFIG_SCHEMA_VERSION = "2.0"

Text = Annotated[str, Field(min_length=1, max_length=300)]
CountryCode = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
Seniority = Literal["intern", "entry", "junior", "mid", "senior", "staff", "principal", "manager"]
EmploymentType = Literal["full_time", "part_time", "contract", "internship", "temporary"]
Authorization = Literal["citizen", "permanent_resident", "needs_sponsorship"]
Ats = Literal["greenhouse", "lever", "ashby", "workday", "amazon"]

SENIORITY_ORDER: tuple[str, ...] = (
    "intern",
    "entry",
    "junior",
    "mid",
    "senior",
    "staff",
    "principal",
    "manager",
)


def _unique(values: list[str], info: ValidationInfo) -> list[str]:
    cleaned = [" ".join(value.split()) for value in values]
    lowered = [value.lower() for value in cleaned]
    if len(set(lowered)) != len(lowered):
        raise ValueError(f"{info.field_name} must contain unique values")
    return cleaned


class LocationPreferences(AgentModel):
    countries: list[CountryCode] = Field(
        default_factory=list,
        max_length=20,
        description=(
            "Countries you can work in, as two-letter codes (SG, US, GB…). Empty means any "
            "country. Postings that do not say where they are are kept and flagged."
        ),
    )
    cities: list[Text] = Field(
        default_factory=list,
        max_length=20,
        description="Optional: only these cities (matched in the posting's location text).",
    )
    remote: Literal["include", "exclude", "only"] = Field(
        default="include",
        description=(
            "include: remote jobs open to your countries also count; exclude: on-site and "
            "hybrid only; only: remote jobs only."
        ),
    )

    @field_validator("cities")
    @classmethod
    def _cities(cls, values: list[str], info: ValidationInfo) -> list[str]:
        return _unique(values, info)


class SalaryFloor(AgentModel):
    amount: float = Field(gt=0, description="The lowest pay you would consider.")
    currency: str = Field(pattern=r"^[A-Z]{3}$", description="ISO currency code, e.g. SGD.")
    period: Literal["year", "month", "hour"] = "year"


class ProfileConfig(AgentModel):
    label: str = Field(
        min_length=1,
        max_length=120,
        description="Short name for this search, shown in reports and Telegram.",
    )
    summary: str = Field(
        default="",
        max_length=3000,
        description=(
            "A few sentences in your own words: what you do, what you want next, and what "
            "you do not want. The main signal for ranking."
        ),
    )
    resume: str = Field(
        default="",
        max_length=30000,
        description=(
            "Your résumé as plain text (import a PDF with the resume tool or paste it). Used "
            "to check each requirement against your background. Contact details are removed "
            "before any model call when analysis.redact_contact_details is on."
        ),
    )
    target_roles: list[Text] = Field(
        default_factory=list,
        max_length=15,
        description="Roles you want, e.g. 'machine learning engineer'. Matched by meaning.",
    )
    secondary_roles: list[Text] = Field(
        default_factory=list,
        max_length=15,
        description="Roles you would consider; they rank lower and are capped in reports.",
    )
    keywords: list[Text] = Field(
        default_factory=list,
        max_length=40,
        description="Exact phrases that give a posting a small ranking boost (e.g. 'PyTorch').",
    )
    dealbreakers: list[Text] = Field(
        default_factory=list,
        max_length=40,
        description="Postings whose title or text contains any of these phrases are dropped.",
    )
    seniority: list[Seniority] = Field(
        default_factory=list,
        description=(
            "Levels you want. Titles clearly outside them (e.g. 'Staff' or 'Director' for a "
            "junior search) are dropped; titles without a level are kept. Empty means any."
        ),
    )
    employment_types: list[EmploymentType] = Field(
        default_factory=lambda: ["full_time"],
        description="Kinds of employment you want. Postings that do not say are kept.",
    )
    locations: LocationPreferences = Field(default_factory=LocationPreferences)
    work_authorization: dict[CountryCode, Authorization] = Field(
        default_factory=dict,
        description=(
            "Your status per country, e.g. {SG: citizen, US: needs_sponsorship}. Used only "
            "against explicit statements in a posting ('no visa sponsorship', 'citizens only')."
        ),
    )
    salary_floor: SalaryFloor | None = Field(
        default=None,
        description="Drop postings whose stated maximum pay is below this (same currency only).",
    )
    priorities: list[Text] = Field(
        default_factory=list,
        max_length=15,
        description="What makes a job better for you, in your own words.",
    )
    earliest_start: date | None = Field(
        default=None, description="When you could start (shown to the model as context)."
    )

    @field_validator("target_roles", "secondary_roles", "keywords", "dealbreakers", "priorities")
    @classmethod
    def _lists(cls, values: list[str], info: ValidationInfo) -> list[str]:
        return _unique(values, info)

    @model_validator(mode="after")
    def _needs_signal(self) -> ProfileConfig:
        if not (self.summary.strip() or self.target_roles):
            raise ValueError("profile needs a summary or at least one target role")
        overlap = {r.lower() for r in self.target_roles} & {r.lower() for r in self.secondary_roles}
        if overlap:
            raise ValueError("a role cannot be both target and secondary: " + ", ".join(overlap))
        return self


class CompanyRef(AgentModel):
    name: str = Field(min_length=1, max_length=120)
    ats: Ats | None = Field(
        default=None,
        description="Job board system. Leave empty to detect it (Greenhouse, Lever or Ashby).",
    )
    slug: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$",
        description="Board name in the job board's URL, e.g. 'stripe'.",
    )
    host: str | None = Field(
        default=None,
        pattern=r"^[a-z0-9-]+\.wd\d+\.myworkdayjobs\.com$",
        description="Workday only: the career site host, e.g. nvidia.wd5.myworkdayjobs.com.",
    )
    site: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9_-]+$",
        description="Workday only: the site name in the career page URL.",
    )

    @model_validator(mode="after")
    def _workday_needs_site(self) -> CompanyRef:
        if self.ats == "workday" and not (self.slug and self.host and self.site):
            raise ValueError("a Workday company needs slug (tenant), host and site")
        return self


class CompaniesConfig(AgentModel):
    watch: list[CompanyRef] = Field(
        default_factory=list,
        max_length=150,
        description=(
            "Companies you especially want to hear from: always read, and their postings "
            "rank a little higher."
        ),
    )
    avoid: list[Text] = Field(
        default_factory=list,
        max_length=100,
        description="Companies whose postings are never shown.",
    )


class DirectorySource(AgentModel):
    enabled: bool = Field(
        default=True,
        description="Read the job boards of the bundled company directory (40+ tech and AI firms).",
    )
    tags: list[Text] = Field(
        default_factory=list,
        description="Only directory companies with one of these tags (ai, big-tech, fintech…).",
    )


class MyCareersFutureSource(AgentModel):
    enabled: bool = Field(
        default=True, description="Search MyCareersFuture, Singapore's national job portal."
    )
    max_results_per_query: int = Field(default=200, ge=20, le=1000)


class AmazonSource(AgentModel):
    enabled: bool = Field(default=True, description="Search Amazon's own job site.")
    countries: list[Annotated[str, Field(pattern=r"^[A-Z]{3}$")]] = Field(
        default_factory=lambda: ["SGP"],
        description="Three-letter country codes Amazon filters on (SGP, USA, GBR…).",
    )
    max_results_per_query: int = Field(default=100, ge=20, le=500)


class WorkdaySource(AgentModel):
    enabled: bool = Field(
        default=True,
        description=(
            "Search the Workday career sites of directory and watched companies (NVIDIA, "
            "Salesforce, Adobe…). Workday limits request rates, so searches are few."
        ),
    )
    max_results_per_query: int = Field(default=40, ge=10, le=200)


class SourcesConfig(AgentModel):
    directory: DirectorySource = Field(default_factory=DirectorySource)
    mycareersfuture: MyCareersFutureSource = Field(default_factory=MyCareersFutureSource)
    amazon: AmazonSource = Field(default_factory=AmazonSource)
    workday: WorkdaySource = Field(default_factory=WorkdaySource)


class SearchConfig(AgentModel):
    queries: list[Text] = Field(
        default_factory=list,
        max_length=8,
        description=(
            "Search terms for search-based sources (MyCareersFuture, Amazon, Workday). Empty "
            "means your target roles."
        ),
    )
    max_age_days: int = Field(
        default=60,
        ge=1,
        le=365,
        description="Drop postings published longer ago than this (when the date is known).",
    )
    max_postings_per_run: int = Field(
        default=4000,
        ge=100,
        le=20000,
        description="Most postings one run ranks (newest kept); the rest wait for the next run.",
    )
    screen_limit: int = Field(
        default=60,
        ge=5,
        le=300,
        description="How many of the closest postings the model reads per run.",
    )


class RankingConfig(AgentModel):
    min_fit: int = Field(
        default=6, ge=1, le=10, description="Minimum model fit (0-10) to appear in a report."
    )
    max_items: int = Field(default=12, ge=1, le=40, description="Most jobs in one report.")
    max_secondary_items: int = Field(
        default=4, ge=0, le=40, description="Most jobs matching only a secondary role."
    )


class AnalysisConfig(AgentModel):
    deep_brief: int = Field(
        default=5,
        ge=0,
        le=15,
        description="How many top jobs get a full brief: requirements, fit and how to apply.",
    )
    fit_check: bool = Field(
        default=True,
        description="Check each requirement against your résumé (needs profile.resume).",
    )
    redact_contact_details: bool = Field(
        default=True,
        description="Remove emails, phone numbers, addresses and links from the résumé first.",
    )
    application_questions: bool = Field(
        default=True,
        description="Read the application form's questions where the job board publishes them.",
    )


class TrackingConfig(AgentModel):
    deadline_warning_days: int = Field(default=7, ge=1, le=60)
    follow_up_after_days: int = Field(
        default=10, ge=2, le=90, description="Suggest a follow-up this long after you apply."
    )


class JobScoutConfig(AgentModel):
    profile: ProfileConfig
    companies: CompaniesConfig = Field(default_factory=CompaniesConfig)
    sources: SourcesConfig = Field(default_factory=SourcesConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    ranking: RankingConfig = Field(default_factory=RankingConfig)
    analysis: AnalysisConfig = Field(default_factory=AnalysisConfig)
    tracking: TrackingConfig = Field(default_factory=TrackingConfig)

    def queries(self) -> list[str]:
        return list(self.search.queries or self.profile.target_roles[:4] or ["software engineer"])


def _build_schema() -> dict[str, Any]:
    schema = JobScoutConfig.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = "https://agentic.local/schemas/job-scout/config.v2.json"
    schema["title"] = "Job Scout preferences"
    schema["description"] = (
        "Non-secret job search preferences. Schedules, limits, notifications and secrets are "
        "configured on the platform."
    )
    return schema


CONFIG_SCHEMA: dict[str, Any] = _build_schema()
EXAMPLE_CONFIG: dict[str, Any] = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))

CONTACT_PATTERNS = (
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    re.compile(r"(?:https?://|www\.)\S+", re.I),
    re.compile(r"\b(?:linkedin|github)\.com/\S+", re.I),
    re.compile(r"(?<!\d)(?:\+?\d[\d\s().-]{7,}\d)(?!\d)"),
    re.compile(
        r"\b\d{1,5}\s+[A-Za-z0-9 .'-]{2,40}\s(?:street|st|road|rd|avenue|ave|drive|dr|lane|ln|"
        r"boulevard|blvd|crescent|close|way)\b[^\n]*",
        re.I,
    ),
    re.compile(r"\bSingapore\s+\d{6}\b"),
)


def redact_contact_details(text: str) -> str:
    for pattern in CONTACT_PATTERNS:
        text = pattern.sub("[redacted]", text)
    return text


def resume_for_model(config: JobScoutConfig) -> str:
    resume = config.profile.resume.strip()
    if resume and config.analysis.redact_contact_details:
        resume = redact_contact_details(resume)
    return resume


def profile_hash(config: JobScoutConfig) -> str:
    """Hash of everything that changes how postings are judged."""
    relevant = config.profile.model_dump(mode="json")
    canonical = json.dumps(relevant, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def write_schema() -> None:
    """Regenerate schemas/config.schema.json (checked by a test)."""
    SCHEMAS_DIR.mkdir(exist_ok=True)
    SCHEMA_PATH.write_text(
        json.dumps(CONFIG_SCHEMA, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    write_schema()

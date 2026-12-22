"""Shapes the model must return. Lenient on purpose: extra keys are ignored,
numbers are coerced and over-long text is trimmed, so a cosmetic deviation
does not cost a retry. Everything here is checked again by ``verify``."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore")


def trim(value: object, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def trim_sentences(value: object, limit: int) -> str:
    """Shorten to whole sentences when possible, so text never stops mid-thought."""
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    cut = max(text.rfind(mark, 0, limit) for mark in (". ", "! ", "? "))
    if cut >= limit // 3:
        return text[: cut + 1]
    return trim(text, limit)


def team_name(value: object) -> str:
    """Just the team's name ("NVIDIA Research Singapore"), never a description of it."""
    text = " ".join(str(value or "").split())
    text = re.split(r"\s[—–-]\s|[(:;\"“]|, (?=[a-z])", text, maxsplit=1)[0].strip(" ,.")
    return text if 0 < len(text) <= 60 else ""


# Watch-outs the interface already shows (no résumé, unstated salary…) or that are about
# the profile rather than the job; the model adds them despite the prompt.
BOILERPLATE_WATCH_OUT = re.compile(
    r"r[ée]sum[ée] (?:was|is|has) not|no r[ée]sum[ée]|without a r[ée]sum[ée]|placeholder"
    r"|(?:posting|it|listing) (?:does not|doesn't|says nothing|states no|gives no|lists no)"
    r"|(?:no|not) (?:salary|deadline|pay)[^.]{0,40}(?:stated|mentioned|given|listed)",
    re.I,
)


def _choice(value: object, allowed: set[str], default: str) -> str:
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    return text if text in allowed else default


class Quoted(_Lenient):
    text: str = ""
    quote: str = ""

    @field_validator("text", "quote", mode="before")
    @classmethod
    def _t(cls, value: object) -> str:
        return trim(value, 400)


class Screening(_Lenient):
    posting_id: str = Field(min_length=1, max_length=64)
    fit: int = Field(ge=0, le=10)
    role: str = ""
    seniority_fit: Literal["below", "match", "above", "unclear"] = "unclear"
    reason: str = Field(min_length=1)
    dealbreakers: list[Quoted] = Field(default_factory=list)

    @field_validator("fit", mode="before")
    @classmethod
    def _fit(cls, value: object) -> int:
        number = float(value)  # type: ignore[arg-type]
        if 0 < number <= 1 and not number.is_integer():
            number *= 10
        return max(0, min(10, round(number)))

    @field_validator("seniority_fit", mode="before")
    @classmethod
    def _seniority(cls, value: object) -> str:
        return _choice(value, {"below", "match", "above", "unclear"}, "unclear")

    @field_validator("role", mode="before")
    @classmethod
    def _role(cls, value: object) -> str:
        return trim(value, 160)

    @field_validator("reason", mode="before")
    @classmethod
    def _reason(cls, value: object) -> str:
        return trim(value, 300) or "No reason given."


class ScreeningBatch(_Lenient):
    judgments: list[Screening]


class Requirement(_Lenient):
    text: str = Field(min_length=3)
    kind: Literal["must", "nice"] = "must"
    category: Literal["skill", "experience", "education", "authorization", "language", "other"] = (
        "other"
    )
    quote: str = ""
    status: Literal["met", "partial", "gap", "unknown"] = "unknown"
    resume_evidence: str = ""

    @field_validator("text", "quote", "resume_evidence", mode="before")
    @classmethod
    def _t(cls, value: object) -> str:
        return trim(value, 400)

    @field_validator("kind", mode="before")
    @classmethod
    def _kind(cls, value: object) -> str:
        text = str(value or "").lower()
        return "nice" if any(w in text for w in ("nice", "prefer", "bonus", "plus")) else "must"

    @field_validator("category", mode="before")
    @classmethod
    def _category(cls, value: object) -> str:
        return _choice(
            value,
            {"skill", "experience", "education", "authorization", "language", "other"},
            "other",
        )

    @field_validator("status", mode="before")
    @classmethod
    def _status(cls, value: object) -> str:
        return _choice(value, {"met", "partial", "gap", "unknown"}, "unknown")


class Document(_Lenient):
    name: str = Field(min_length=2)
    required: bool = True
    quote: str = ""

    @field_validator("name", "quote", mode="before")
    @classmethod
    def _t(cls, value: object) -> str:
        return trim(value, 200)


class Process(_Lenient):
    documents: list[Document] = Field(default_factory=list)
    steps: list[Quoted] = Field(default_factory=list)
    deadline_quote: str = ""
    salary_quote: str = ""
    workplace: Literal["onsite", "hybrid", "remote", "unclear"] = "unclear"
    workplace_quote: str = ""
    authorization: Quoted | None = None

    @field_validator("workplace", mode="before")
    @classmethod
    def _workplace(cls, value: object) -> str:
        return _choice(value, {"onsite", "hybrid", "remote", "unclear"}, "unclear")

    @field_validator("deadline_quote", "salary_quote", "workplace_quote", mode="before")
    @classmethod
    def _t(cls, value: object) -> str:
        return trim(value, 300)


class Brief(_Lenient):
    tldr: str = Field(min_length=10)
    team: str = ""
    why_it_fits: str = ""
    watch_outs: list[str] = Field(default_factory=list)
    requirements: list[Requirement] = Field(default_factory=list)
    process: Process = Field(default_factory=Process)
    fit: int | None = None

    @field_validator("tldr", "why_it_fits", mode="before")
    @classmethod
    def _short(cls, value: object) -> str:
        return trim_sentences(value, 360)

    @field_validator("team", mode="before")
    @classmethod
    def _team(cls, value: object) -> str:
        return team_name(value)

    @field_validator("watch_outs", mode="before")
    @classmethod
    def _bullets(cls, value: object) -> list[str]:
        if isinstance(value, str):
            value = [value]
        kept = [
            trim_sentences(v, 220)
            for v in (value or [])  # type: ignore[union-attr]
            if str(v or "").strip() and not BOILERPLATE_WATCH_OUT.search(str(v))
        ]
        return kept[:3]

    @field_validator("requirements", mode="before")
    @classmethod
    def _cap(cls, value: object) -> object:
        return list(value)[:20] if isinstance(value, list) else value


class DraftBullet(_Lenient):
    bullet: str = Field(min_length=5)
    based_on: str = ""

    @field_validator("bullet", "based_on", mode="before")
    @classmethod
    def _t(cls, value: object) -> str:
        return trim(value, 400)


class DraftAnswer(_Lenient):
    question: str = Field(min_length=3)
    answer: str = ""

    @field_validator("question", mode="before")
    @classmethod
    def _q(cls, value: object) -> str:
        return trim(value, 300)

    @field_validator("answer", mode="before")
    @classmethod
    def _a(cls, value: object) -> str:
        return str(value or "").strip()[:2500]


class ApplicationDrafts(_Lenient):
    cover_letter: str = ""
    resume_bullets: list[DraftBullet] = Field(default_factory=list)
    answers: list[DraftAnswer] = Field(default_factory=list)
    checklist: list[str] = Field(default_factory=list)
    talking_points: list[str] = Field(default_factory=list)

    @field_validator("cover_letter", mode="before")
    @classmethod
    def _letter(cls, value: object) -> str:
        return str(value or "").strip()[:6000]

    @field_validator("checklist", "talking_points", mode="before")
    @classmethod
    def _bullets(cls, value: object) -> list[str]:
        if isinstance(value, str):
            value = [value]
        return [trim(v, 300) for v in (value or []) if str(v or "").strip()][:12]  # type: ignore[union-attr]

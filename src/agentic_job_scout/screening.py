"""Model stages: batched screening, per-job briefs, application drafts.

Every model result is cached under a hash of everything that produced it
(posting content, profile, résumé, feedback, prompt version, model), so a
retried run reuses finished work. Failures never fabricate: an unscreened
posting stays unseen and is retried next run; a failed brief falls back to the
screening result and says so.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from agentic_sdk.model import (
    ModelCallBudgetExceeded,
    ModelRequestError,
    ModelResponseError,
    StructuredModel,
    model_option,
)

from .config import JobScoutConfig, profile_hash
from .normalize import Posting, stable_hash
from .prompts import (
    PROMPT_VERSION,
    SeekerContext,
    build_brief_prompt,
    build_draft_prompt,
    build_screening_prompt,
)
from .schemas import ApplicationDrafts, Brief, Screening, ScreeningBatch
from .store import JobStore
from .verify import normalize_text, parse_date, parse_salary, quote_in, sentences, unsupported_terms

SCREEN_BATCH = 6
BRIEF_CONCURRENCY = 3


def quick_effort() -> str | None:
    value = model_option("quick_effort", "AGENTIC_JOBS_SCREEN_EFFORT", "low")
    return None if value in {"", "default"} else value


def thorough_effort() -> str | None:
    value = model_option("thorough_effort", "AGENTIC_JOBS_BRIEF_EFFORT", "high")
    return None if value in {"", "default"} else value


def _key(*parts: object) -> str:
    return stable_hash([PROMPT_VERSION, *parts], length=40)


@dataclass(slots=True)
class ScreenOutcome:
    judgments: dict[str, Screening]
    unjudged: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    cached: int = 0


async def screen_postings(
    model: StructuredModel,
    store: JobStore,
    *,
    instance_id: str,
    config: JobScoutConfig,
    context: SeekerContext,
    postings: list[Posting],
) -> ScreenOutcome:
    base = [model.model_id, profile_hash(config), context.cache_parts()]
    keys = {p.posting_id: _key("screen", *base, p.posting_id, p.content_hash) for p in postings}
    cached = await store.cache_get(instance_id, list(keys.values()))
    outcome = ScreenOutcome(judgments={})
    pending = []
    for posting in postings:
        payload = cached.get(keys[posting.posting_id])
        if payload is not None:
            outcome.judgments[posting.posting_id] = Screening.model_validate(payload)
            outcome.cached += 1
        else:
            pending.append(posting)
    effort = quick_effort()

    async def run(batch: list[Posting], retry: bool = True) -> None:
        system, user = build_screening_prompt(config, context, batch)
        try:
            result = await model.complete_json(
                system=system, user=user, schema=ScreeningBatch, reasoning_effort=effort
            )
        except ModelCallBudgetExceeded:
            outcome.errors.append("model-call budget exhausted")
            return
        except (ModelRequestError, ModelResponseError) as exc:
            outcome.errors.append(str(exc)[:200])
            return
        wanted = {p.posting_id for p in batch}
        fresh = []
        for judgment in result.judgments:
            if judgment.posting_id in wanted and judgment.posting_id not in outcome.judgments:
                outcome.judgments[judgment.posting_id] = judgment
                fresh.append((keys[judgment.posting_id], judgment.model_dump(mode="json")))
        await store.cache_put(instance_id, "screen", fresh)
        missing = [p for p in batch if p.posting_id not in outcome.judgments]
        if missing and retry:
            await run(missing, retry=False)

    batches = [pending[i : i + SCREEN_BATCH] for i in range(0, len(pending), SCREEN_BATCH)]
    semaphore = asyncio.Semaphore(3)

    async def guarded(batch: list[Posting]) -> None:
        async with semaphore:
            await run(batch)

    await asyncio.gather(*(guarded(batch) for batch in batches))
    outcome.unjudged = [p.posting_id for p in postings if p.posting_id not in outcome.judgments]
    return outcome


# --- Briefs --------------------------------------------------------------------------------


def verify_brief(
    brief: Brief, posting: Posting, *, resume: str, now: datetime
) -> tuple[dict[str, Any], int]:
    """service_fields for a briefed job, keeping only verifiable claims.

    Returns (fields, dropped) where dropped counts model claims left out.
    """
    source = normalize_text(f"{posting.title}\n{posting.description}")
    resume_text = normalize_text(resume)
    dropped = 0
    requirements = []
    for req in brief.requirements:
        if not req.quote or not quote_in(req.quote, source):
            dropped += 1
            continue
        status = req.status
        evidence = req.resume_evidence
        if status in {"met", "partial"}:
            if not resume_text or not evidence or not quote_in(evidence, resume_text):
                status, evidence = "unknown", ""
        elif status == "gap" and not resume_text:
            status = "unknown"
        if not resume_text:
            evidence = ""
        requirements.append(
            {
                "text": req.text,
                "kind": req.kind,
                "category": req.category,
                "quote": req.quote,
                "status": status,
                "resume_evidence": evidence,
            }
        )
    process = brief.process
    documents = []
    for doc in process.documents:
        if doc.quote and not quote_in(doc.quote, source):
            dropped += 1
            continue
        documents.append({"name": doc.name, "required": doc.required, "quote": doc.quote})
    steps = []
    for step in process.steps:
        if step.quote and quote_in(step.quote, source):
            steps.append({"text": step.text, "quote": step.quote})
        else:
            dropped += 1
    deadline = posting.deadline_at
    deadline_quote = ""
    if process.deadline_quote:
        if quote_in(process.deadline_quote, source):
            parsed = parse_date(process.deadline_quote)
            if parsed and parsed >= now and deadline is None:
                deadline = parsed
            deadline_quote = process.deadline_quote
        else:
            dropped += 1
    salary = posting.salary
    if salary is None and process.salary_quote:
        if quote_in(process.salary_quote, source):
            salary = parse_salary(process.salary_quote)
        else:
            dropped += 1
    authorization = None
    if process.authorization and process.authorization.quote:
        if quote_in(process.authorization.quote, source):
            authorization = process.authorization.model_dump()
        else:
            dropped += 1
    workplace = posting.workplace
    if workplace is None and process.workplace != "unclear":
        if process.workplace_quote and quote_in(process.workplace_quote, source):
            workplace = process.workplace
    musts = [r for r in requirements if r["kind"] == "must"]
    fields = {
        "tldr": brief.tldr,
        "team": brief.team,
        "why_it_fits": brief.why_it_fits,
        "watch_outs": brief.watch_outs,
        "requirements": requirements,
        "fit_summary": {
            "must_total": len(musts),
            "must_met": sum(r["status"] == "met" for r in musts),
            "must_partial": sum(r["status"] == "partial" for r in musts),
            "gaps": [r["text"] for r in requirements if r["status"] == "gap"][:6],
            "unknown": sum(r["status"] == "unknown" for r in musts),
            "checked_against_resume": bool(resume_text),
        },
        "process": {
            "apply_url": posting.apply_url or posting.url,
            "documents": documents,
            "steps": steps,
            "deadline_quote": deadline_quote,
            "authorization": authorization,
        },
        "claims_dropped": dropped,
    }
    if brief.fit is not None:
        fields["brief_fit"] = max(0, min(10, int(brief.fit)))
    return fields | {"_deadline": deadline, "_salary": salary, "_workplace": workplace}, dropped


@dataclass(slots=True)
class BriefOutcome:
    briefs: dict[str, Brief]
    errors: list[str] = field(default_factory=list)


async def brief_postings(
    model: StructuredModel,
    store: JobStore,
    *,
    instance_id: str,
    config: JobScoutConfig,
    context: SeekerContext,
    postings: list[Posting],
    resume: str,
    questions: dict[str, list[dict[str, Any]]],
) -> BriefOutcome:
    base = [model.model_id, profile_hash(config), context.cache_parts(), stable_hash(resume)]
    keys = {
        p.posting_id: _key(
            "brief", *base, p.posting_id, p.content_hash, questions.get(p.posting_id)
        )
        for p in postings
    }
    cached = await store.cache_get(instance_id, list(keys.values()))
    outcome = BriefOutcome(briefs={})
    effort = thorough_effort()
    semaphore = asyncio.Semaphore(BRIEF_CONCURRENCY)

    async def run(posting: Posting) -> None:
        payload = cached.get(keys[posting.posting_id])
        if payload is not None:
            outcome.briefs[posting.posting_id] = Brief.model_validate(payload)
            return
        system, user = build_brief_prompt(
            config, context, posting, resume=resume, questions=questions.get(posting.posting_id)
        )
        async with semaphore:
            try:
                result = await model.complete_json(
                    system=system, user=user, schema=Brief, reasoning_effort=effort
                )
            except ModelCallBudgetExceeded:
                outcome.errors.append("model-call budget exhausted")
                return
            except (ModelRequestError, ModelResponseError) as exc:
                outcome.errors.append(f"{posting.title[:60]}: {str(exc)[:160]}")
                return
        outcome.briefs[posting.posting_id] = result
        await store.cache_put(
            instance_id, "brief", [(keys[posting.posting_id], result.model_dump(mode="json"))]
        )

    await asyncio.gather(*(run(p) for p in postings))
    return outcome


# --- Application drafts --------------------------------------------------------------------


def check_drafts(drafts: ApplicationDrafts, *, resume: str, posting: Posting) -> dict[str, Any]:
    """Flag every sentence that names something absent from the résumé and posting."""
    sources = normalize_text(f"{resume}\n{posting.title}\n{posting.company}\n{posting.description}")
    resume_text = normalize_text(resume)

    def review(text: str) -> list[dict[str, Any]]:
        out = []
        for sentence in sentences(text):
            missing = unsupported_terms(sentence, sources)
            out.append({"text": sentence, "unsupported": missing})
        return out

    letter = review(drafts.cover_letter) if drafts.cover_letter else []
    bullets = []
    for bullet in drafts.resume_bullets:
        grounded = bool(bullet.based_on) and quote_in(bullet.based_on, resume_text)
        bullets.append(
            {
                "text": bullet.bullet,
                "based_on": bullet.based_on if grounded else "",
                "grounded": grounded,
                "unsupported": unsupported_terms(bullet.bullet, sources),
            }
        )
    answers = [
        {"question": a.question, "answer": review(a.answer)} for a in drafts.answers if a.answer
    ]
    flagged = (
        sum(bool(s["unsupported"]) for s in letter)
        + sum(bool(b["unsupported"]) or not b["grounded"] for b in bullets)
        + sum(bool(s["unsupported"]) for a in answers for s in a["answer"])
    )
    return {
        "cover_letter": letter,
        "resume_bullets": bullets,
        "answers": answers,
        "checklist": drafts.checklist,
        "talking_points": drafts.talking_points,
        "flagged": flagged,
    }


async def draft_application(
    model: StructuredModel,
    *,
    config: JobScoutConfig,
    posting: Posting,
    resume: str,
    materials: list[str],
    questions: list[dict[str, Any]],
) -> ApplicationDrafts:
    system, user = build_draft_prompt(
        config, posting, resume=resume, materials=materials, questions=questions
    )
    return await model.complete_json(
        system=system, user=user, schema=ApplicationDrafts, reasoning_effort=thorough_effort()
    )

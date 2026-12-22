"""On-demand operations: analyze one posting, prepare an application.

``analyze_posting`` takes a link (any job board, or a company careers page) or
pasted text and returns the same brief a scheduled run gives its top picks,
including the hard-filter verdict, so you can judge a posting someone sent you.

``prepare_application`` drafts a cover letter, résumé bullets and answers to the
form's questions for one job. Every sentence naming something that is in
neither your résumé nor the posting is flagged for you to check.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from agentic_sdk.contracts import (
    CoverageInfo,
    FunnelStage,
    ReportEnvelope,
    ReportItem,
    SourceFailure,
    utcnow,
)
from agentic_sdk.model import (
    ModelCallBudgetExceeded,
    ModelRequestError,
    ModelResponseError,
    StructuredModel,
)
from agentic_sdk.wrapper import RunContext

from .config import JobScoutConfig, resume_for_model
from .filters import FILTER_LABELS, evaluate
from .geo import parse_places
from .normalize import Posting, employment_type, normalize, stable_hash, with_description
from .prompts import SeekerContext
from .reporting import Selected, build_report, item_id, job_id_from_item, make_job_item
from .schemas import Screening
from .screening import (
    brief_postings,
    check_drafts,
    draft_application,
    screen_postings,
    verify_brief,
)
from .sources.http import PoliteClient, SourceError
from .sources.url import BlockedSite, posting_from_text, posting_from_url

if TYPE_CHECKING:
    from .pipeline import JobScoutAgent, PendingCommit

MAX_MATERIALS = 4
MAX_MATERIAL_CHARS = 6000


def _failed_report(
    ctx: RunContext, config: JobScoutConfig, source: str, message: str
) -> ReportEnvelope:
    now = utcnow()
    return build_report(
        run_id=ctx.run_id,
        label=config.profile.label,
        title="Posting could not be read",
        items=[],
        coverage=CoverageInfo(
            sources_checked=[source],
            sources_failed=[SourceFailure(source_id=source, error=message[:500], retryable=False)],
            items_examined=0,
        ),
        warnings=[message],
        window=None,
        generated_at=now,
        recap=message[:600],
        highlights=[],
        sources=[],
    )


async def _hydrate_one(agent: JobScoutAgent, client: PoliteClient, posting: Posting) -> Posting:
    detail = posting.extra.get("detail")
    if posting.description or not isinstance(detail, dict):
        return posting
    try:
        data = await agent.fetchers.workday_detail(client, detail)
    except SourceError:
        return posting
    places = parse_places(
        data.get("locations") or [p.label for p in posting.places], workplace=data.get("remote")
    )
    return with_description(
        posting,
        data.get("description") or "",
        employment_type=posting.employment_type
        or employment_type(str(data.get("employment_type") or "") or None, posting.title),
        places=places or posting.places,
    )


async def _questions(
    agent: JobScoutAgent, client: PoliteClient, posting: Posting
) -> list[dict[str, Any]]:
    ref = posting.extra.get("questions")
    if isinstance(posting.extra.get("questions_list"), list):
        return list(posting.extra["questions_list"])
    if not isinstance(ref, dict) or ref.get("kind") != "greenhouse":
        return []
    try:
        raw = await agent.fetchers.greenhouse_job(client, ref["slug"], ref["job_id"])
    except SourceError:
        return []
    return list(raw.extra.get("questions_list") or [])


async def analyze_posting(
    agent: JobScoutAgent,
    ctx: RunContext,
    config: JobScoutConfig,
    get_model: Callable[[], StructuredModel],
    client: PoliteClient,
    pending: PendingCommit,
) -> ReportEnvelope:
    now = agent._now()
    data = ctx.operation_input
    url = str(data.get("url") or "").strip()
    text = str(data.get("text") or "").strip()
    await ctx.report_progress("Reading the posting", step="collecting")
    source = "link" if url else "pasted text"
    try:
        if url:
            fetch_url = agent.fetchers.url or posting_from_url
            raw = await fetch_url(client, url)
        elif len(text) >= 200:
            raw = posting_from_text(
                text, company=str(data.get("company") or ""), title=str(data.get("title") or "")
            )
        else:
            return _failed_report(
                ctx,
                config,
                source,
                "Give a link to the posting or paste its full text (200+ characters).",
            )
    except BlockedSite:
        return _failed_report(
            ctx,
            config,
            source,
            "That site does not allow automated reading. Open the posting, copy its text and use "
            "“Paste text” instead.",
        )
    except SourceError as exc:
        return _failed_report(ctx, config, source, f"The posting could not be read: {exc}")
    posting = await _hydrate_one(agent, client, normalize(raw))
    mapping = await agent.store.upsert_postings([posting], now)
    job_id = mapping.get(posting.posting_id, posting.posting_id)
    if raw.extra.get("questions_list"):
        questions = list(raw.extra["questions_list"])
    else:
        questions = (
            await _questions(agent, client, posting)
            if config.analysis.application_questions
            else []
        )
    decision = evaluate(posting, config, now=now)
    warnings: list[str] = []
    notes: list[str] = []
    if not decision.passed:
        notes.append(
            "Outside your constraints: "
            + (decision.reason or FILTER_LABELS.get(decision.key or "", "filtered"))
            + ". Analyzed anyway because you asked."
        )
    if not posting.description:
        warnings.append("No job description was found; the analysis is based on the title only.")
    await ctx.report_progress("Judging fit", step="screening")
    model = get_model()
    context = SeekerContext(liked_titles=[], disliked_titles=[])
    outcome = await screen_postings(
        model,
        agent.store,
        instance_id=ctx.instance_id,
        config=config,
        context=context,
        postings=[posting],
    )
    judgment = outcome.judgments.get(posting.posting_id)
    if judgment is None:
        warnings.append(
            "The model could not judge this posting: " + "; ".join(outcome.errors)[:300]
        )
        judgment = Screening(
            posting_id=posting.posting_id, fit=0, reason="Not judged (model failed)."
        )
    await ctx.report_progress("Writing the brief", step="briefing")
    resume = resume_for_model(config) if config.analysis.fit_check else ""
    briefs = await brief_postings(
        model,
        agent.store,
        instance_id=ctx.instance_id,
        config=config,
        context=context,
        postings=[posting],
        resume=resume,
        questions={posting.posting_id: questions},
    )
    selected = Selected(
        posting=posting,
        job_id=job_id,
        screening=judgment,
        secondary=False,
        watched=False,
        flags=list(decision.flags) + ([] if decision.passed else ["outside_constraints"]),
        questions=questions,
        first_seen_at=now,
    )
    brief = briefs.briefs.get(posting.posting_id)
    if brief is not None:
        selected.brief, dropped = verify_brief(brief, posting, resume=resume, now=now)
        if dropped:
            notes.append(
                f"{dropped} model claims could not be matched to the posting and were left out."
            )
    else:
        warnings.append("The full brief failed: " + "; ".join(briefs.errors)[:300])
    item = make_job_item(selected, now=now, pick="analyzed")
    if not decision.passed:
        item.service_fields["filter"] = {
            "key": decision.key,
            "label": FILTER_LABELS.get(decision.key or "", decision.key),
            "reason": decision.reason,
            "evidence": decision.evidence,
        }
    pending.seen.append((job_id, "reported", judgment.fit, posting.content_hash))
    return build_report(
        run_id=ctx.run_id,
        label=config.profile.label,
        title=f"Analysis: {posting.title} · {posting.company}",
        items=[item],
        coverage=CoverageInfo(
            sources_checked=[posting.board],
            items_examined=1,
            funnel=[FunnelStage(key="analyzed", label="Posting analyzed", count=1, detail=source)],
            notes=notes,
        ),
        warnings=warnings,
        window=None,
        generated_at=agent._now(),
        recap=f"Fit {judgment.fit}/10. {judgment.reason}"[:600],
        highlights=[],
        sources=[posting.source],
    )


async def prepare_application(
    agent: JobScoutAgent,
    ctx: RunContext,
    config: JobScoutConfig,
    get_model: Callable[[], StructuredModel],
    client: PoliteClient,
    pending: PendingCommit,
) -> ReportEnvelope:
    del pending
    now = agent._now()
    data = ctx.operation_input
    job_id = job_id_from_item(str(data.get("item_id") or ""))
    materials = [
        str(m)[:MAX_MATERIAL_CHARS] for m in (data.get("materials") or []) if str(m).strip()
    ][:MAX_MATERIALS]
    posting: Posting | None = None
    if job_id:
        rows = (await agent.store.postings_by_job([job_id])).get(job_id) or []
        if rows:
            row = max(rows, key=lambda r: (r["closed_at"] is None, r["last_seen_at"]))
            posting = Posting.from_json(row["payload"])
    source_url = str(data.get("source_url") or "").strip()
    if posting is None and source_url:
        try:
            raw = await (agent.fetchers.url or posting_from_url)(client, source_url)
        except SourceError as exc:
            return _failed_report(ctx, config, "link", f"The posting could not be read: {exc}")
        posting = normalize(raw)
        mapping = await agent.store.upsert_postings([posting], now)
        job_id = mapping.get(posting.posting_id, posting.posting_id)
    if posting is None or job_id is None:
        return _failed_report(
            ctx,
            config,
            "posting",
            "That job is no longer in the posting store; analyze its link first.",
        )
    if not config.profile.resume.strip():
        return _failed_report(
            ctx,
            config,
            "profile",
            "Add your résumé (profile.resume in Settings) first: drafts are written only from it.",
        )
    await ctx.report_progress("Reading the application form", step="collecting")
    posting = await _hydrate_one(agent, client, posting)
    questions = await _questions(agent, client, posting)
    await ctx.report_progress("Drafting your application", step="briefing")
    resume = resume_for_model(config)
    warnings: list[str] = []
    try:
        drafts = await draft_application(
            get_model(),
            config=config,
            posting=posting,
            resume=resume,
            materials=materials,
            questions=questions,
        )
    except (ModelCallBudgetExceeded, ModelRequestError, ModelResponseError) as exc:
        return _failed_report(
            ctx, config, "model", f"The drafts could not be written: {str(exc)[:300]}"
        )
    review = check_drafts(drafts, resume=resume, posting=posting)
    if review["flagged"]:
        warnings.append(
            f"{review['flagged']} sentences name things absent from your résumé and the posting; "
            "they are highlighted. Check them before sending."
        )
    kit = ReportItem(
        id=f"job-scout:kit:{job_id}:{stable_hash([posting.content_hash, materials], 8)}",
        type="application_kit",
        title=f"Application kit · {posting.title} · {posting.company}",
        source_url=posting.url,
        relevance="Drafts to adapt: never send them unread.",
        service_fields={
            "pick": "kit",
            "job_item_id": item_id(job_id),
            "company": posting.company,
            "role_title": posting.title,
            "apply_url": posting.apply_url or posting.url,
            "questions": questions[:30],
            **review,
        },
    )
    return build_report(
        run_id=ctx.run_id,
        label=config.profile.label,
        title=f"Application kit: {posting.title} · {posting.company}",
        items=[kit],
        coverage=CoverageInfo(
            sources_checked=[posting.board],
            items_examined=1,
            funnel=[FunnelStage(key="drafted", label="Application drafted", count=1)],
        ),
        warnings=warnings,
        window=None,
        generated_at=agent._now(),
        recap=(
            f"Drafted a cover letter, {len(review['resume_bullets'])} résumé bullets and "
            f"{len(review['answers'])} answers."
        ),
        highlights=[],
        sources=[posting.source],
    )

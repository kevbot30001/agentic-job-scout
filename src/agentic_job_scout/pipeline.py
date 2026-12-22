"""Job Scout run: collect → normalize → filter → rank → screen → brief → track → report.

1. Collect: read the job boards of the directory and watched companies (full
   boards) and run your searches on MyCareersFuture, Amazon and Workday sites.
2. Normalize every posting, record it (shared facts), and close postings that
   were missing from two complete reads of their board.
3. Keep open postings this search has not judged yet; apply hard filters.
4. Rank by similarity to your profile; the model screens the closest.
5. The best get a full brief: requirements checked against your résumé, how
   to apply, verified quotes.
6. Tracked jobs (from the platform) are re-checked for closures, edits,
   deadlines and follow-ups.

Seen marks and "already announced" markers are written in ``on_success``,
after the platform stored the report.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from agentic_sdk.contracts import (
    CollectionWindow,
    CoverageInfo,
    FunnelStage,
    ReportEnvelope,
    SourceCheckpoint,
    SourceFailure,
    utcnow,
)
from agentic_sdk.contracts.run import RunResult
from agentic_sdk.model import (
    ModelBudget,
    StructuredModel,
    create_embedding_client_from_env,
    create_model_client_from_env,
)
from agentic_sdk.wrapper import RunContext

from . import ondemand
from .config import JobScoutConfig, resume_for_model
from .filters import FILTER_LABELS, evaluate
from .geo import parse_places
from .normalize import Posting, company_key, employment_type, normalize, with_description
from .prompts import SeekerContext
from .reporting import (
    UPDATE_ORDER,
    Selected,
    build_report,
    make_job_item,
    make_suggestion_item,
    make_update_item,
)
from .retrieval import Anchor, Embedder, rank_postings
from .screening import brief_postings, screen_postings, verify_brief
from .sources import ats, search
from .sources.base import BoardFetch
from .sources.directory import Company, load_directory, plan_boards
from .sources.http import PoliteClient, SourceError
from .store import JobStore
from .tracking import check_tracked, parse_tracked

logger = logging.getLogger(__name__)

ModelFactory = Callable[[ModelBudget], StructuredModel]
EmbedderFactory = Callable[[], Embedder | None]
ClientFactory = Callable[[], PoliteClient]
BOARD_CONCURRENCY = 6
WORKDAY_PAUSE_SECONDS = 1.5
RESOLVER_SCOPE = "_resolver"


@dataclass(slots=True)
class Fetchers:
    """Every network call the pipeline makes; replaced by fakes in tests."""

    greenhouse: Callable[..., Awaitable[BoardFetch]] = ats.fetch_greenhouse
    lever: Callable[..., Awaitable[BoardFetch]] = ats.fetch_lever
    ashby: Callable[..., Awaitable[BoardFetch]] = ats.fetch_ashby
    greenhouse_job: Callable[..., Awaitable[Any]] = ats.fetch_greenhouse_job
    mycareersfuture: Callable[..., Awaitable[BoardFetch]] = search.search_mycareersfuture
    mycareersfuture_job: Callable[..., Awaitable[Any]] = search.fetch_mycareersfuture_job
    amazon: Callable[..., Awaitable[BoardFetch]] = search.search_amazon
    workday: Callable[..., Awaitable[BoardFetch]] = search.search_workday
    workday_detail: Callable[..., Awaitable[dict[str, Any]]] = search.fetch_workday_detail
    url: Callable[..., Awaitable[Any]] | None = None
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep


@dataclass(slots=True)
class PendingCommit:
    seen: list[tuple[str, str, int | None, str | None]] = field(default_factory=list)
    markers: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class FeedbackSignal:
    title: str
    text: str


def parse_feedback(raw: Any) -> tuple[list[FeedbackSignal], list[FeedbackSignal]]:
    if not isinstance(raw, dict):
        return [], []

    def signals(key: str) -> list[FeedbackSignal]:
        out = []
        for entry in raw.get(key) or []:
            if isinstance(entry, dict) and str(entry.get("title") or "").strip():
                title = str(entry["title"]).strip()
                out.append(FeedbackSignal(title=title, text=str(entry.get("text") or title)))
        return out[:50]

    return signals("liked"), signals("disliked")


def build_anchors(
    config: JobScoutConfig, liked: list[FeedbackSignal], disliked: list[FeedbackSignal]
) -> list[Anchor]:
    profile = config.profile
    anchors: list[Anchor] = []
    if profile.summary.strip():
        anchors.append(Anchor("summary", "your summary", profile.summary))
    anchors += [Anchor("role", role, role) for role in profile.target_roles]
    anchors += [Anchor("secondary", role, role) for role in profile.secondary_roles]
    if profile.resume.strip():
        anchors.append(Anchor("resume", "your résumé", resume_for_model(config)[:3000]))
    anchors += [Anchor("liked", f"a job you saved: “{s.title}”", s.text) for s in liked]
    anchors += [Anchor("disliked", s.title, s.text) for s in disliked]
    return anchors


def _is_secondary(config: JobScoutConfig, role: str, matched_kind: str | None) -> bool:
    secondary = {r.lower() for r in config.profile.secondary_roles}
    if role:
        return role.lower() in secondary
    return matched_kind == "secondary"


def select_items(relevant: list[Selected], *, max_items: int, max_secondary: int) -> list[Selected]:
    chosen: list[Selected] = []
    secondary = 0
    for item in relevant:
        if len(chosen) >= max_items:
            break
        if item.secondary:
            if secondary >= max_secondary:
                continue
            secondary += 1
        chosen.append(item)
    return chosen


AGENCY_NAME = re.compile(
    r"consult|recruit|staffing|talent|personnel|manpower|resourc|headhunt|search\b|\bhr\b"
    r"|placement|employment\s+agency|outsourc",
    re.I,
)


def search_queries(queries: list[str], limit: int = 8) -> list[str]:
    """Search terms plus their broader head ("machine learning engineer" -> "machine
    learning"): job-site search matches phrases strictly, and filters and ranking
    remove what the broader search adds."""
    out: dict[str, str] = {}
    for query in queries:
        out.setdefault(query.lower(), query)
    for query in queries:
        words = query.split()
        if len(words) >= 3:
            head = " ".join(words[:2])
            out.setdefault(head.lower(), head)
    return list(out.values())[:limit]


def _plural(count: int, word: str) -> str:
    return f"{count:,} {word}" + ("" if count == 1 else "s")


class JobScoutAgent:
    def __init__(
        self,
        store: JobStore,
        *,
        model_factory: ModelFactory | None = None,
        embedder_factory: EmbedderFactory | None = None,
        client_factory: ClientFactory | None = None,
        fetchers: Fetchers | None = None,
        directory: list[Company] | None = None,
        now_fn: Callable[[], datetime] = utcnow,
    ) -> None:
        self.store = store
        self._model_factory = model_factory or create_model_client_from_env
        self._embedder_factory = embedder_factory or create_embedding_client_from_env
        self._client_factory = client_factory or PoliteClient
        self.fetchers = fetchers or Fetchers()
        self._directory = directory
        self._now = now_fn
        self._locks: dict[str, asyncio.Lock] = {}
        self._pending: dict[str, PendingCommit] = {}

    def _lock(self, instance_id: str) -> asyncio.Lock:
        return self._locks.setdefault(instance_id, asyncio.Lock())

    async def on_success(self, ctx: RunContext, result: RunResult) -> None:
        del result
        pending = self._pending.pop(ctx.run_id, None)
        if pending is None:
            return
        async with self._lock(ctx.instance_id):
            await self.store.mark_seen(ctx.instance_id, pending.seen)
            await self.store.cache_put(
                ctx.instance_id,
                "update",
                [(marker, {"at": utcnow().isoformat()}) for marker in pending.markers],
            )
            await self.store.prune()

    async def handle(self, ctx: RunContext) -> ReportEnvelope:
        await self.store.initialize()
        config = JobScoutConfig.model_validate(ctx.config)
        budget = ModelBudget(ctx.execution_limits.max_model_calls)
        model: StructuredModel | None = None
        embedder: Embedder | None = None
        client = self._client_factory()

        def get_model() -> StructuredModel:
            nonlocal model
            if model is None:
                model = self._model_factory(budget)
            return model

        try:
            async with self._lock(ctx.instance_id):
                pending = PendingCommit()
                self._pending[ctx.run_id] = pending
                if ctx.operation == "analyze_posting":
                    return await ondemand.analyze_posting(
                        self, ctx, config, get_model, client, pending
                    )
                if ctx.operation == "prepare_application":
                    return await ondemand.prepare_application(
                        self, ctx, config, get_model, client, pending
                    )
                embedder = self._embedder_factory()
                return await self._collect_and_report(
                    ctx, config, get_model, embedder, client, pending
                )
        except BaseException:
            self._pending.pop(ctx.run_id, None)
            raise
        finally:
            await client.aclose()
            for closable in (model, embedder):
                if closable is not None:
                    await closable.aclose()  # type: ignore[attr-defined]

    # -- collection ----------------------------------------------------------------
    async def _read_boards(
        self,
        ctx: RunContext,
        config: JobScoutConfig,
        client: PoliteClient,
        companies: list[Company],
    ) -> list[tuple[Company | None, BoardFetch]]:
        f = self.fetchers
        semaphore = asyncio.Semaphore(BOARD_CONCURRENCY)
        done = 0
        queries = config.queries()
        broad = search_queries(queries)
        boards = [c for c in companies if c.ats in {"greenhouse", "lever", "ashby"}]
        total = len(boards)

        async def read(company: Company) -> tuple[Company | None, BoardFetch]:
            nonlocal done
            async with semaphore:
                try:
                    if company.ats == "greenhouse":
                        fetch = await f.greenhouse(client, company.slug)
                    elif company.ats == "lever":
                        fetch = await f.lever(client, company.slug)
                    else:
                        fetch = await f.ashby(client, company.slug)
                except SourceError as exc:
                    fetch = BoardFetch(board=company.board, kind="full_board", error=str(exc))
                except Exception as exc:  # noqa: BLE001 - one board never sinks the run
                    fetch = BoardFetch(
                        board=company.board, kind="full_board", error=exc.__class__.__name__
                    )
                done += 1
                if done % 5 == 0 or done == total:
                    await ctx.report_progress(
                        f"Read {done} of {total} company job boards",
                        step="collecting",
                        current=done,
                        total=total,
                    )
                return company, fetch

        results = list(await asyncio.gather(*(read(c) for c in boards)))

        async def searches() -> list[tuple[Company | None, BoardFetch]]:
            out: list[tuple[Company | None, BoardFetch]] = []
            if config.sources.mycareersfuture.enabled:
                merged = BoardFetch(board="mycareersfuture", kind="search", complete=True)
                errors = []
                for query in broad:
                    try:
                        fetch = await f.mycareersfuture(
                            client,
                            query,
                            max_results=config.sources.mycareersfuture.max_results_per_query,
                        )
                        merged.postings.extend(fetch.postings)
                    except SourceError as exc:
                        errors.append(f"“{query}”: {exc}")
                if errors:
                    merged.error = "; ".join(errors)[:400]
                    merged.complete = False
                out.append((None, merged))
            amazon = next((c for c in companies if c.ats == "amazon"), None)
            if config.sources.amazon.enabled and amazon is not None:
                merged = BoardFetch(board="amazon", kind="search", complete=True)
                errors = []
                for query in broad:
                    try:
                        fetch = await f.amazon(
                            client,
                            query,
                            countries=list(config.sources.amazon.countries),
                            max_results=config.sources.amazon.max_results_per_query,
                        )
                        merged.postings.extend(fetch.postings)
                    except SourceError as exc:
                        errors.append(f"“{query}”: {exc}")
                if errors:
                    merged.error = "; ".join(errors)[:400]
                    merged.complete = False
                out.append((amazon, merged))
            return out

        async def workdays() -> list[tuple[Company | None, BoardFetch]]:
            out: list[tuple[Company | None, BoardFetch]] = []
            if not config.sources.workday.enabled:
                return out
            for company in [c for c in companies if c.ats == "workday" and c.host and c.site]:
                merged = BoardFetch(board=company.board, kind="search", complete=True)
                errors = []
                for query in queries:
                    try:
                        fetch = await f.workday(
                            client,
                            company=company.name,
                            tenant=company.slug,
                            host=company.host,
                            site=company.site,
                            query=query,
                            max_results=config.sources.workday.max_results_per_query,
                        )
                        merged.postings.extend(fetch.postings)
                    except SourceError as exc:
                        errors.append(f"“{query}”: {exc}")
                    await f.sleep(WORKDAY_PAUSE_SECONDS)
                if errors and not merged.postings:
                    merged.error = "; ".join(errors)[:400]
                    merged.complete = False
                elif errors:
                    merged.note = (
                        f"{company.name}: some searches failed ({'; '.join(errors)[:200]})"
                    )
                out.append((company, merged))
            return out

        await ctx.report_progress(
            "Searching MyCareersFuture, Amazon and Workday career sites", step="collecting"
        )
        extra = await asyncio.gather(searches(), workdays())
        return results + extra[0] + extra[1]

    async def _hydrate(
        self, client: PoliteClient, postings: list[Posting], now: datetime, notes: list[str]
    ) -> list[Posting]:
        """Fetch full descriptions for shortlisted postings that lack one (Workday)."""
        out: list[Posting] = []
        failed = 0
        gone: list[str] = []
        for posting in postings:
            detail = posting.extra.get("detail")
            if posting.description or not isinstance(detail, dict):
                out.append(posting)
                continue
            try:
                data = await self.fetchers.workday_detail(client, detail)
            except SourceError as exc:
                if exc.status in {404, 410}:
                    gone.append(posting.posting_id)
                    continue
                failed += 1
                out.append(posting)
                continue
            places = parse_places(
                data.get("locations") or [p.label for p in posting.places],
                workplace=data.get("remote"),
            )
            updated = with_description(
                posting,
                data.get("description") or "",
                employment_type=posting.employment_type
                or employment_type(str(data.get("employment_type") or "") or None, posting.title),
                places=places or posting.places,
            )
            await self.store.save_detail(updated, now)
            out.append(updated)
            await self.fetchers.sleep(WORKDAY_PAUSE_SECONDS)
        if gone:
            await self.store.mark_closed(gone, now)
            notes.append(f"{_plural(len(gone), 'shortlisted Workday posting')} had closed.")
        if failed:
            notes.append(
                f"{_plural(failed, 'Workday description')} could not be fetched (rate limit); "
                "those postings were judged from their title and location."
            )
        return out

    async def _collect_and_report(
        self,
        ctx: RunContext,
        config: JobScoutConfig,
        get_model: Callable[[], StructuredModel],
        embedder: Embedder | None,
        client: PoliteClient,
        pending: PendingCommit,
    ) -> ReportEnvelope:
        now = self._now()
        notes: list[str] = []
        warnings: list[str] = []
        liked, disliked = parse_feedback(ctx.operation_input.get("feedback"))
        tracked = parse_tracked(ctx.operation_input.get("tracked"))
        max_items = config.ranking.max_items
        requested = ctx.operation_input.get("max_items")
        if isinstance(requested, int) and not isinstance(requested, bool) and requested > 0:
            max_items = min(max_items, requested)

        # 1. Plan and collect ----------------------------------------------------------
        await ctx.report_progress("Preparing your search", step="preparing")
        resolved_cache = await self.store.cache_get(
            RESOLVER_SCOPE, [company_key(ref.name) for ref in config.companies.watch]
        )
        plan, learned = await plan_boards(
            config,
            client,
            resolved=resolved_cache,
            directory=self._directory if self._directory is not None else load_directory(),
        )
        if learned:
            await self.store.cache_put(RESOLVER_SCOPE, "resolver", list(learned.items()))
        if plan.unresolved:
            warnings.append(
                "No public job board was found for "
                + ", ".join(plan.unresolved)
                + ". Add its board under companies.watch (ats and slug) to include it."
            )
        board_state = await self.store.boards()
        companies = []
        skipped_dead = []
        for company in plan.companies:
            state = board_state.get(company.board) or {}
            dead = (state.get("consecutive_failures") or 0) >= 3 and "HTTP 404" in str(
                state.get("last_error") or ""
            )
            if dead and company.origin == "directory":
                skipped_dead.append(company.name)
                continue
            companies.append(company)
        if skipped_dead:
            notes.append(
                "Skipped directory boards that have not existed for three runs: "
                + ", ".join(skipped_dead)
                + "."
            )
        reads = await self._read_boards(ctx, config, client, companies)

        # 2. Normalize, record, infer closures -----------------------------------------
        await ctx.report_progress("Recording postings and checking for closures", step="collecting")
        failures: list[SourceFailure] = []
        checkpoints: list[SourceCheckpoint] = []
        checked: list[str] = []
        read_postings: list[Posting] = []
        mapping: dict[str, str] = {}
        newly_closed = 0
        by_board_count: dict[str, int] = {}
        for company, fetch in reads:
            if fetch.board in checked:
                continue
            checked.append(fetch.board)
            postings = [
                normalize(
                    raw, company_name=company.name if company and company.ats != "amazon" else None
                )
                for raw in fetch.postings
            ]
            postings = list({p.posting_id: p for p in postings}.values())
            if postings:
                mapping.update(await self.store.upsert_postings(postings, now))
            read_postings.extend(postings)
            by_board_count[fetch.board] = len(postings)
            failed = fetch.error is not None and not fetch.postings
            closed = await self.store.record_board(
                fetch.board,
                fetch.kind,
                now=now,
                complete=fetch.complete and not failed,
                count=len(postings),
                error=fetch.error if failed else None,
            )
            newly_closed += len(closed)
            if failed:
                failures.append(
                    SourceFailure(
                        source_id=fetch.board,
                        error=(fetch.error or "unknown error")[:500],
                        retryable="HTTP 404" not in (fetch.error or ""),
                    )
                )
            elif fetch.error:
                warnings.append(f"{fetch.board}: some searches failed ({fetch.error[:200]}).")
            if fetch.note:
                (notes if fetch.complete else warnings).append(fetch.note)
            checkpoints.append(
                SourceCheckpoint(
                    source_id=fetch.board,
                    checkpoint=f"{len(postings)} postings at {now:%Y-%m-%d %H:%M}Z"
                    if not failed
                    else "not read",
                    advanced=not failed and fetch.complete,
                )
            )
        if failures:
            names = ", ".join(f.source_id for f in failures[:6])
            more = f" and {len(failures) - 6} more" if len(failures) > 6 else ""
            notes.append(
                f"{_plural(len(failures), 'source')} could not be read this run ({names}{more}); "
                "their postings are missing here and nothing was marked closed because of it."
            )

        # 3. Canonical jobs this instance has not judged, then filters -------------------
        by_job: dict[str, Posting] = {}
        for posting in read_postings:
            job_id = mapping.get(posting.posting_id, posting.posting_id)
            current = by_job.get(job_id)
            if current is None or (not current.description and posting.description):
                by_job[job_id] = posting
        seen = await self.store.seen(ctx.instance_id, list(by_job))
        tracked_ids = {job.job_id for job in tracked}
        unseen = {jid: p for jid, p in by_job.items() if jid not in seen and jid not in tracked_ids}
        filter_counts: dict[str, int] = {}
        passed: list[tuple[Posting, str, list[str]]] = []
        for job_id, posting in unseen.items():
            decision = evaluate(posting, config, now=now)
            if decision.passed:
                passed.append((posting, job_id, decision.flags))
            else:
                filter_counts[decision.key or "other"] = (
                    filter_counts.get(decision.key or "other", 0) + 1
                )
        if len(passed) > config.search.max_postings_per_run:
            passed.sort(
                key=lambda row: (
                    row[0].posted_at or datetime.min.replace(tzinfo=now.tzinfo),
                    row[1],
                ),
                reverse=True,
            )
            dropped = len(passed) - config.search.max_postings_per_run
            passed = passed[: config.search.max_postings_per_run]
            warnings.append(
                f"{dropped:,} older postings were left for the next run to stay within "
                f"search.max_postings_per_run ({config.search.max_postings_per_run:,})."
            )

        # 4. Rank, hydrate, screen -------------------------------------------------------
        await ctx.report_progress(
            f"Ranking {len(passed):,} postings against your profile",
            step="ranking",
            total=len(passed),
        )

        async def ranking_progress(done: int, total: int) -> None:
            await ctx.report_progress(
                f"Embedded {done:,} of {total:,} postings",
                step="ranking",
                current=done,
                total=total,
            )

        watched = {company_key(ref.name) for ref in config.companies.watch}
        ranking = await rank_postings(
            [(posting, job_id) for posting, job_id, _ in passed],
            build_anchors(config, liked, disliked),
            store=self.store,
            embedder=embedder,
            keywords=list(config.profile.keywords),
            watched=watched,
            now=now,
            on_progress=ranking_progress,
        )
        if ranking.note:
            notes.append(ranking.note)
        flags_by_job = {job_id: flags for _, job_id, flags in passed}
        shortlist = ranking.ranked[: config.search.screen_limit]
        hydrated = await self._hydrate(client, [r.posting for r in shortlist], now, notes)
        hydrated_by_id = {p.posting_id: p for p in hydrated}
        shortlist = [r for r in shortlist if r.posting.posting_id in hydrated_by_id]
        context = SeekerContext(
            liked_titles=[s.title for s in liked], disliked_titles=[s.title for s in disliked]
        )
        judgments = {}
        if shortlist:
            await ctx.report_progress(
                f"Reading the {len(shortlist)} closest postings",
                step="screening",
                total=len(shortlist),
            )
            outcome = await screen_postings(
                get_model(),
                self.store,
                instance_id=ctx.instance_id,
                config=config,
                context=context,
                postings=[hydrated_by_id[r.posting.posting_id] for r in shortlist],
            )
            judgments = outcome.judgments
            if outcome.unjudged:
                warnings.append(
                    f"{len(outcome.unjudged)} of {len(shortlist)} shortlisted could not be "
                    "judged because the model failed ("
                    + "; ".join(dict.fromkeys(outcome.errors))[:200]
                    + "). They will be retried next run."
                )
        first_seen = {}
        if shortlist:
            rows = await self.store.postings_by_job([r.job_id for r in shortlist])
            for job_id, entries in rows.items():
                first_seen[job_id] = min(e["first_seen_at"] for e in entries)
                reopened = [e for e in entries if e["reopened_at"]]
                if reopened:
                    flags_by_job.setdefault(job_id, []).append("reposted")
        relevant: list[Selected] = []
        for ranked in shortlist:
            posting = hydrated_by_id[ranked.posting.posting_id]
            judgment = judgments.get(posting.posting_id)
            if judgment is None:
                continue
            pending.seen.append((ranked.job_id, "screened", judgment.fit, None))
            if judgment.fit < config.ranking.min_fit:
                continue
            relevant.append(
                Selected(
                    posting=posting,
                    job_id=ranked.job_id,
                    screening=judgment,
                    secondary=_is_secondary(config, judgment.role, ranked.matched_kind),
                    watched=ranked.watched,
                    flags=[f for f in flags_by_job.get(ranked.job_id, []) if f != "reposted"],
                    matched=ranked.matched,
                    first_seen_at=first_seen.get(ranked.job_id),
                    reposted="reposted" in flags_by_job.get(ranked.job_id, []),
                )
            )
        relevant.sort(key=lambda s: (-s.screening.fit, s.secondary, s.job_id))
        selected = select_items(
            relevant, max_items=max_items, max_secondary=config.ranking.max_secondary_items
        )

        # 5. Briefs ----------------------------------------------------------------------
        deep = [s for s in selected if not s.secondary][: config.analysis.deep_brief]
        deep += [s for s in selected if s.secondary][
            : max(0, config.analysis.deep_brief - len(deep))
        ]
        dropped_claims = 0
        if deep:
            await ctx.report_progress(
                f"Briefing the top {len(deep)} jobs in full", step="briefing", total=len(deep)
            )
            questions = await self._questions(client, config, deep)
            resume = resume_for_model(config) if config.analysis.fit_check else ""
            briefs = await brief_postings(
                get_model(),
                self.store,
                instance_id=ctx.instance_id,
                config=config,
                context=context,
                postings=[s.posting for s in deep],
                resume=resume,
                questions=questions,
            )
            for item in deep:
                item.questions = questions.get(item.posting.posting_id, [])
                brief = briefs.briefs.get(item.posting.posting_id)
                if brief is None:
                    continue
                item.brief, dropped = verify_brief(brief, item.posting, resume=resume, now=now)
                dropped_claims += dropped
            if briefs.errors:
                notes.append(
                    f"{_plural(len(briefs.errors), 'brief')} failed and show the short "
                    "assessment instead: " + "; ".join(briefs.errors)[:240]
                )
            if dropped_claims:
                notes.append(
                    f"{_plural(dropped_claims, 'model claim')} could not be matched word for "
                    "word to the posting and were left out."
                )
            if config.analysis.fit_check and not config.profile.resume.strip():
                notes.append(
                    "No résumé in your profile, so requirements were not checked against your "
                    "background. Add profile.resume in Settings."
                )

        # 6. Tracked jobs ----------------------------------------------------------------
        updates = []
        if tracked:
            await ctx.report_progress(f"Checking {len(tracked)} tracked jobs", step="tracking")
            await self._refresh_tracked(client, tracked, by_job, now)
            tracking = await check_tracked(
                self.store, instance_id=ctx.instance_id, tracked=tracked, config=config, now=now
            )
            updates = sorted(
                tracking.updates, key=lambda u: (UPDATE_ORDER.get(u.kind, 9), u.job_id)
            )
            pending.markers.extend(tracking.markers)
            if tracking.unknown:
                notes.append(
                    f"{_plural(tracking.unknown, 'tracked job')} could not be found in the "
                    "posting store and were not checked."
                )

        # 7. Report ----------------------------------------------------------------------
        await ctx.report_progress("Writing the report", step="compiling")
        ordered = [s for s in selected if s.brief] + [s for s in selected if not s.brief]
        items = [make_update_item(u) for u in updates]
        items += [make_job_item(s, now=now, pick="top" if s.brief else "more") for s in ordered]
        for s in selected:
            pending.seen.append((s.job_id, "reported", s.screening.fit, s.posting.content_hash))
        suggestions = self._suggestions(relevant, plan.companies, watched)
        items += suggestions
        collected = len(by_job)
        filter_detail = "; ".join(
            f"{count:,} {FILTER_LABELS.get(key, key)}"
            for key, count in sorted(filter_counts.items(), key=lambda kv: -kv[1])
        )
        funnel = [
            FunnelStage(
                key="collected",
                label="Open postings read",
                count=collected,
                detail=f"{len(set(checked))} sources"
                + (f"; {newly_closed:,} closed since the last read" if newly_closed else ""),
            ),
            FunnelStage(
                key="unseen",
                label="Not judged before",
                count=len(unseen),
                detail=f"{len(by_job) - len(unseen):,} already judged or tracked"
                if len(by_job) != len(unseen)
                else None,
            ),
            FunnelStage(
                key="passed",
                label="Match your constraints",
                count=len(passed),
                detail=(filter_detail or "location, level, type and dealbreakers")[:240],
            ),
            FunnelStage(
                key="shortlisted",
                label="Closest to your profile",
                count=len(shortlist),
                detail=f"ranked by {ranking.method}; the model read each",
            ),
            FunnelStage(
                key="relevant",
                label="Good fit",
                count=len(relevant),
                detail=f"fit {config.ranking.min_fit}/10 or higher",
            ),
            FunnelStage(
                key="reported",
                label="In this report",
                count=len(selected),
                detail=f"{sum(1 for s in selected if s.brief)} briefed in full",
            ),
        ]
        coverage = CoverageInfo(
            sources_checked=checked,
            sources_failed=failures,
            items_examined=collected,
            source_checkpoints=checkpoints,
            funnel=funnel,
            notes=notes,
        )
        attention = [u for u in updates if u.kind in {"deadline", "closed"}]
        parts = [f"{len(selected)} new for you out of {collected:,} open postings"]
        if attention:
            parts.append(_plural(len(attention), "tracked job") + " need attention")
        if len(updates) > len(attention):
            parts.append(_plural(len(updates) - len(attention), "other update"))
        recap = " · ".join(parts) + "."
        highlights = [
            f"{s.posting.title} at {s.posting.company} (fit {s.screening.fit}/10)"
            for s in ordered[:3]
        ]
        kinds = sorted({p.source for p in read_postings})
        report = build_report(
            run_id=ctx.run_id,
            label=config.profile.label,
            items=items,
            coverage=coverage,
            warnings=warnings,
            window=CollectionWindow(start=now - timedelta(days=1), end=now),
            generated_at=self._now(),
            recap=recap,
            highlights=highlights,
            sources=kinds,
        )
        await ctx.report_progress(
            f"Report ready: {len(selected)} jobs, {len(updates)} updates",
            step="compiling",
            current=len(items),
            total=len(items),
        )
        return report

    async def _questions(
        self, client: PoliteClient, config: JobScoutConfig, items: list[Selected]
    ) -> dict[str, list[dict[str, Any]]]:
        questions: dict[str, list[dict[str, Any]]] = {}
        if not config.analysis.application_questions:
            return questions
        for item in items:
            ref = item.posting.extra.get("questions")
            if not isinstance(ref, dict) or ref.get("kind") != "greenhouse":
                continue
            try:
                raw = await self.fetchers.greenhouse_job(client, ref["slug"], ref["job_id"])
            except SourceError:
                continue
            questions[item.posting.posting_id] = list(raw.extra.get("questions_list") or [])
        return questions

    async def _refresh_tracked(
        self,
        client: PoliteClient,
        tracked: list[Any],
        read_now: dict[str, Posting],
        now: datetime,
    ) -> None:
        """Check search-sourced tracked postings directly (search absence means nothing)."""
        rows = await self.store.postings_by_job(
            [job.job_id for job in tracked if job.job_id not in read_now]
        )
        gone: list[str] = []
        for entries in rows.values():
            for entry in entries:
                if entry["closed_at"] is not None:
                    continue
                payload = entry["payload"]
                try:
                    if payload.get("source") == "mycareersfuture":
                        alive = await self.fetchers.mycareersfuture_job(
                            client, payload["external_id"]
                        )
                        if alive is None:
                            gone.append(entry["posting_id"])
                    elif payload.get("source") == "workday" and isinstance(
                        (payload.get("extra") or {}).get("detail"), dict
                    ):
                        await self.fetchers.workday_detail(client, payload["extra"]["detail"])
                    elif payload.get("source") == "greenhouse":
                        ref = (payload.get("extra") or {}).get("questions") or {}
                        if ref.get("slug"):
                            await self.fetchers.greenhouse_job(client, ref["slug"], ref["job_id"])
                except SourceError as exc:
                    if exc.status in {404, 410}:
                        gone.append(entry["posting_id"])
        await self.store.mark_closed(gone, now)

    def _suggestions(
        self, relevant: list[Selected], companies: list[Company], watched: set[str]
    ) -> list[Any]:
        known = {c.key for c in companies} | watched
        groups: dict[str, list[Selected]] = {}
        for item in relevant:
            if (
                item.posting.company_key in known
                or item.posting.extra.get("posted_by_agency")
                or AGENCY_NAME.search(item.posting.company)
            ):
                continue
            groups.setdefault(item.posting.company_key, []).append(item)
        out = []
        for key, entries in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            if len(entries) < 2:
                continue
            out.append(
                make_suggestion_item(
                    entries[0].posting.company,
                    key,
                    entries[0].posting.url,
                    [f"{e.posting.title} (fit {e.screening.fit}/10)" for e in entries],
                )
            )
        return out[:3]

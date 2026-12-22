"""Job Scout's own pages: a desk with your applications above what just turned up.

Reports, ratings, tracked jobs and the profile come from the platform. The state of each
job board comes from this service's own database.
"""

from __future__ import annotations

import logging
from typing import Any

from agentic_sdk.contracts import ReportItem, UiRun, UiTrackedItem
from agentic_sdk.ui import Attention, Digest, Message, ServiceUI, Stage, Tab, UiContext, Widget

from ..operations import SUPPORTED_OPERATIONS
from ..store import JobStore
from . import text
from .markdown import report_markdown, salary_text
from .recap import recap

logger = logging.getLogger(__name__)

STAGES = (
    ("interested", "Interested", "Interested"),
    ("preparing", "Preparing", "Preparing"),
    ("applied", "Applied", "Applied"),
    ("interviewing", "Interviewing", "Interview"),
    ("offer", "Offer", "Offer"),
)
FINISHED = (("rejected", "Rejected"), ("withdrawn", "Withdrawn"), ("closed", "Closed"))
GROUPS = (("top", "Briefed in full"), ("more", "Rated from the posting"))
FEW_BOARDS = 12
SOON_DAYS = 3


def pick_of(item: ReportItem) -> str:
    return str(item.service_fields.get("pick") or "more")


def matches(run: UiRun) -> int:
    """New jobs in a run; tracker updates and company suggestions are not matches."""
    return run.picks.get("top", 0) + run.picks.get("more", 0) + run.picks.get("", 0)


def matches_text(count: int) -> str:
    if not count:
        return "No new matches"
    return f"{count} new match{'' if count == 1 else 'es'}"


def grouped(items: list[ReportItem]) -> list[tuple[str, list[ReportItem]]]:
    jobs = [item for item in items if item.type == "job"]
    top = [item for item in jobs if pick_of(item) == "top"]
    more = [item for item in jobs if pick_of(item) != "top"]
    found = zip((label for _, label in GROUPS), (top, more), strict=True)
    return [(label, entries) for label, entries in found if entries]


def build_board(ctx: UiContext) -> dict[str, Any]:
    """Tracked jobs by stage. A saved job joins as Interested until it is moved."""
    tracked = {entry.item_id for entry in ctx.tracking}
    stages: dict[str, list[dict[str, Any]]] = {key: [] for key, _, _ in STAGES}
    finished = []
    for entry in ctx.tracking:
        card = {"entry": entry, "saved_only": False}
        if entry.status in stages:
            stages[entry.status].append(card)
        else:
            finished.append(card)
    for entry in ctx.saved:
        if entry.saved and entry.item_id not in tracked and entry.data.get("type") == "job":
            stages["interested"].append({"entry": entry, "saved_only": True})
    active = sum(len(cards) for cards in stages.values())
    stage = ctx.query.get("stage")
    if stage not in stages:
        # On a phone one stage shows at a time: start where there is something.
        stage = next((key for key, cards in stages.items() if cards), "interested")
    return {"stages": stages, "finished": finished, "active": active, "stage": stage}


def closing_soon(ctx: UiContext, days: int = SOON_DAYS) -> list[tuple[int, UiTrackedItem]]:
    """Jobs not applied to yet whose deadline is near, the nearest first."""
    found = []
    for entry in ctx.tracking:
        left = ctx.days_until(entry.deadline_at)
        if entry.status in {"interested", "preparing"} and left is not None and 0 <= left <= days:
            found.append((left, entry))
    return sorted(found, key=lambda pair: pair[0])


def deadline_text(days: int | None) -> str:
    if days is None:
        return ""
    if days < 0:
        return "deadline passed"
    return {0: "closes today", 1: "closes tomorrow"}.get(days, f"closes in {days} days")


def role_of(entry: Any) -> str:
    return (entry.data.get("service_fields") or {}).get("role_title") or entry.title


def build_ui(store: JobStore) -> ServiceUI:
    ui = ServiceUI(
        "agentic_job_scout.ui",
        tabs=(
            Tab("desk", "Desk"),
            Tab("companies", "Companies"),
            Tab("history", "History"),
            Tab("profile", "Profile"),
        ),
        widget_sizes=("s", "m", "l"),
        stylesheet="ui.css",
        primary_operation=SUPPORTED_OPERATIONS[0],
        private_config=("profile.resume",),
        message=Message(
            operation="analyze_posting",
            help="Send a link to a job posting, or paste its full text, to analyze it.",
            started="Reading the posting. The analysis arrives here in a minute or two.",
        ),
        stages={
            "collect_and_report": (
                Stage("preparing", "Prepare", "Load your profile, watch list and tracker."),
                Stage("collecting", "Collect", "Read company job boards and search job sites."),
                Stage("ranking", "Rank", "Filter by your constraints and rank by fit."),
                Stage("screening", "Screen", "The model rates the closest postings."),
                Stage("briefing", "Brief", "The best get requirements and how to apply."),
                Stage("tracking", "Check tracker", "Closures, edits and deadlines you track."),
                Stage("compiling", "Write report", "Assemble the report and publish it."),
            ),
            "analyze_posting": (
                Stage("collecting", "Read posting", "Fetch the posting and its form."),
                Stage("screening", "Judge fit", "Rate the job against your profile."),
                Stage("briefing", "Brief", "Requirements, fit and how to apply."),
            ),
            "prepare_application": (
                Stage("collecting", "Read posting", "Fetch the posting and its form."),
                Stage("briefing", "Draft", "Write drafts from your résumé only."),
            ),
        },
    )
    ui.env.filters.update(company=text.company, salary=salary_text)
    ui.env.tests["boilerplate"] = text.is_boilerplate
    ui.env.globals.update(
        STAGES=STAGES,
        FINISHED=FINISHED,
        FLAGS=text.FLAGS,
        WORKPLACE=text.WORKPLACE,
        EMPLOYMENT=text.EMPLOYMENT,
        deadline_text=deadline_text,
        matches=matches,
        matches_text=matches_text,
        describe_run=lambda run: matches_text(matches(run)),
        role_of=role_of,
        board_label=text.board_label,
    )

    async def boards() -> dict[str, dict[str, Any]]:
        try:
            return await store.boards()
        except Exception:  # the desk is still useful without board health
            logger.exception("could not read the job boards")
            return {}

    def primary_runs(ctx: UiContext) -> list[UiRun]:
        return [run for run in ctx.runs if run.operation == ui.primary_operation]

    @ui.view("desk", needs=("report", "runs", "saved", "tracking", "config"))
    def desk(ctx: UiContext) -> str:
        report, runs = ctx.report, primary_runs(ctx)
        items = report.envelope.items if report else []
        on_demand = bool(report and report.operation != ui.primary_operation)
        groups = grouped(items)
        jobs = [item for _, found in groups for item in found]
        wanted = ctx.query.get("item")
        index = next((i for i, item in enumerate(jobs) if item.id == wanted), None)
        is_latest = bool(report and runs and runs[0].run_id == report.run_id)
        return ui.render(
            ctx,
            "desk.html",
            report=report,
            on_demand=on_demand,
            runs=runs,
            asked=[run for run in ctx.runs if run.operation != ui.primary_operation][:4],
            groups=groups,
            count=len(jobs),
            job=jobs[index or 0] if jobs else None,
            following=jobs[(index or 0) + 1] if (index or 0) + 1 < len(jobs) else None,
            opened=index is not None,
            run=None if is_latest or not report else report.run_id,
            updates=[item for item in items if item.type == "job_update"],
            kit=next((item for item in items if item.type == "application_kit"), None),
            board=build_board(ctx),
            has_resume=bool(str(ctx.cfg("profile.resume", "")).strip()),
        )

    @ui.view("companies", needs=("report", "config"))
    async def companies(ctx: UiContext) -> str:
        watch = [w for w in ctx.cfg("companies.watch", []) if isinstance(w, dict)]
        watched = {text.company_key(w.get("name", "")) for w in watch}
        items = ctx.report.envelope.items if ctx.report else []
        names = text.board_names(watch)
        rows = [
            {"name": text.board_name(board, names), "via": text.board_via(board), **state}
            for board, state in (await boards()).items()
        ]
        rows.sort(key=lambda row: (-row["consecutive_failures"], -(row["last_count"] or 0)))
        return ui.render(
            ctx,
            "companies.html",
            rows=rows if ctx.query.get("all") else rows[:FEW_BOARDS],
            total=len(rows),
            watch=watch,
            suggestions=[
                item
                for item in items
                if item.type == "company_suggestion"
                and text.company_key(item.service_fields.get("company") or item.title)
                not in watched
            ],
        )

    @ui.view("history", needs=("runs",))
    def history(ctx: UiContext) -> str:
        rows = [
            (run, {stage.key or stage.label: stage.count for stage in run.funnel})
            for run in primary_runs(ctx)
        ]
        asked = [run for run in ctx.runs if run.operation != ui.primary_operation]
        return ui.render(ctx, "history.html", rows=rows, asked=asked)

    @ui.view("profile", needs=("config",))
    def profile(ctx: UiContext) -> str:
        return ui.render(ctx, "profile.html")

    @ui.widget(needs=("filled_report", "runs", "tracking", "saved", "config"))
    def widget(ctx: UiContext, size: str) -> Widget:
        report, runs = ctx.filled_report, primary_runs(ctx)
        latest = runs[0] if runs else None
        jobs = [i for _, found in grouped(report.envelope.items if report else []) for i in found]
        soon = closing_soon(ctx, 14)
        html = ui.render(
            ctx,
            "widget.html",
            size=size,
            report=report,
            jobs=jobs,
            board=build_board(ctx),
            soon=soon[: 3 if size == "l" else 1],
            latest=latest,
            is_latest=bool(report and latest and report.run_id == latest.run_id),
        )
        return Widget(html, attention(ctx, latest))

    def attention(ctx: UiContext, latest: UiRun | None) -> list[Attention]:
        name, notes = ctx.service.display_name, []
        for left, entry in closing_soon(ctx)[:3]:
            query = {"item": entry.item_id}
            if entry.run_id:
                query["run"] = entry.run_id
            company = text.company((entry.data.get("service_fields") or {}).get("company"))
            notes.append(
                Attention(
                    text=f"{role_of(entry)[:120]} {deadline_text(left)}.",
                    detail=f"{company}, and you haven't applied yet.",
                    link="Open it",
                    query=query,
                )
            )
        if latest and latest.picks.get("update"):
            count = latest.picks["update"]
            notes.append(
                Attention(
                    text=f"{count} change{'' if count == 1 else 's'} to jobs you track,",
                    detail="found in the latest run.",
                    link="See them",
                )
            )
        if not str(ctx.cfg("profile.resume", "")).strip():
            notes.append(
                Attention(
                    text=f"{name} has no résumé yet,",
                    detail="so requirements can't be checked against your background.",
                    link="Add it",
                    tab="profile",
                )
            )
        if latest and latest.sources_failed:
            names = text.board_names([])
            missed = ", ".join(text.board_name(board, names) for board in latest.sources_failed[:4])
            notes.append(
                Attention(
                    text=f"{missed} couldn't be read in full.",
                    detail="Some postings may be missing from the latest matches.",
                    link="See boards",
                    tab="companies",
                )
            )
        return notes

    @ui.markdown
    def markdown(ctx: UiContext) -> str:
        return report_markdown(ctx.report.envelope)

    @ui.digest
    def digest(ctx: UiContext) -> Digest:
        return recap(ctx.report.envelope)

    return ui

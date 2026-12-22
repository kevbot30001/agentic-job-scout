"""Job Scout's Telegram recap: what needs attention, then the best new jobs."""

from __future__ import annotations

from agentic_sdk.contracts import ReportEnvelope, ReportItem
from agentic_sdk.ui import Digest
from agentic_sdk.ui.digest import coverage_line, esc, funnel_count, heading, link, short

UPDATE_ICONS = {"deadline": "⏰", "closed": "⊘", "reopened": "↺", "changed": "✎", "follow_up": "✉"}


def _job_line(job: ReportItem) -> str:
    fields = job.service_fields
    line = link(job.source_url, short(fields.get("role_title") or job.title, 55))
    if fields.get("company"):
        line += " · " + esc(short(fields["company"], 30))
    if fields.get("location_label"):
        line += " — " + esc(short(fields["location_label"], 30))
    score = (fields.get("fit") or {}).get("score")
    return line + (f" · {score}/10" if isinstance(score, int) else "")


def _analyzed(job: ReportItem) -> list[str]:
    """One posting the reader asked about."""
    fields, lines = job.service_fields, [_job_line(job)]
    if fields.get("filter"):
        lines.append("⚠ " + esc(short(fields["filter"].get("reason") or "", 120)))
    fit = fields.get("fit_summary") or {}
    if fit.get("must_total") and fit.get("checked_against_resume"):
        lines.append(f"Meets {fit['must_met']} of {fit['must_total']} must-haves")
    lines.append(esc(short(fields.get("tldr") or job.relevance, 240)))
    documents = [d.get("name") for d in (fields.get("process") or {}).get("documents") or []]
    if documents:
        lines.append("Submit: " + esc(", ".join(str(name) for name in documents[:5])))
    return lines


def _application_kit(kit: ReportItem) -> list[str]:
    line = "Your application kit is ready: cover letter, résumé bullets and answers."
    if flagged := kit.service_fields.get("flagged"):
        line += f" {flagged} passage{'s' if flagged != 1 else ''} to check."
    return [line]


def _update_line(update: ReportItem) -> str:
    fields = update.service_fields
    icon = UPDATE_ICONS.get(str(fields.get("kind")), "•")
    title = link(update.source_url, short(fields.get("role_title") or "", 45))
    return f"{icon} {esc(fields.get('headline') or '')}: {title}"


def _daily(report: ReportEnvelope) -> list[str]:
    updates = [item for item in report.items if item.type == "job_update"]
    jobs = report.findings
    lines = [_update_line(update) for update in updates[:3]]
    if not jobs:
        return lines or [esc(short(report.recap, 180))]
    if updates:
        lines.append("")
    read = funnel_count(report, "collected")
    lines += [f"{len(jobs)} new for you" + (f" out of {read:,} open postings" if read else ""), ""]
    lines += [f"{n}. {_job_line(job)}" for n, job in enumerate(jobs[:3], start=1)]
    if len(jobs) > 3:
        lines.append(f"+{len(jobs) - 3} more in the report")
    return lines


def recap(report: ReportEnvelope) -> Digest:
    analyzed = [i for i in report.items if i.service_fields.get("pick") == "analyzed"]
    kits = [item for item in report.items if item.type == "application_kit"]
    if analyzed:
        body = _analyzed(analyzed[0])
    elif kits:
        body = _application_kit(kits[0])
    else:
        body = _daily(report)
    gap = coverage_line(report)
    return Digest(
        [heading(report), *body, *(["", gap] if gap else [])],
        save=[item.id for item in report.findings[:3]],
    )

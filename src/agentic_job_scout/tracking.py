"""Updates on the jobs you track (sent by the platform as ``tracked``).

For each tracked job the run checks, in this order: is the deadline close, has
the posting closed (or reopened), has it changed since you last saw it, and is
a follow-up due after applying. Each update is announced once: a marker is
remembered after the report is stored, so the same news is not repeated daily.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .config import JobScoutConfig
from .normalize import Posting
from .reporting import Update, job_id_from_item
from .store import JobStore

ACTIVE = {"interested", "preparing", "applied", "interviewing"}
BEFORE_APPLYING = {"interested", "preparing"}
MAX_TRACKED = 100


@dataclass(slots=True)
class TrackedJob:
    item_id: str
    job_id: str
    status: str
    status_since: datetime | None
    deadline_at: datetime | None


@dataclass(slots=True)
class TrackingResult:
    updates: list[Update] = field(default_factory=list)
    markers: list[str] = field(default_factory=list)
    checked: int = 0
    unknown: int = 0


def _when(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def parse_tracked(raw: Any) -> list[TrackedJob]:
    jobs = []
    for entry in raw or []:
        if not isinstance(entry, dict):
            continue
        job_id = job_id_from_item(str(entry.get("item_id") or ""))
        status = str(entry.get("status") or "")
        if job_id is None or status not in ACTIVE:
            continue
        jobs.append(
            TrackedJob(
                item_id=str(entry["item_id"]),
                job_id=job_id,
                status=status,
                status_since=_when(entry.get("status_since")),
                deadline_at=_when(entry.get("deadline_at")),
            )
        )
    return jobs[:MAX_TRACKED]


def _changes(before: dict[str, Any], after: Posting) -> list[dict[str, str]]:
    changes: list[dict[str, str]] = []
    if before.get("title") != after.title:
        changes.append(
            {"field": "title", "before": before.get("title") or "", "after": after.title}
        )
    locations = [p.label for p in after.places]
    if (before.get("location") or []) != locations:
        changes.append(
            {
                "field": "location",
                "before": ", ".join(before.get("location") or []) or "not stated",
                "after": ", ".join(locations) or "not stated",
            }
        )
    old_salary = (before.get("salary") or {}).get("text") or ""
    new_salary = after.salary.text if after.salary else ""
    if (before.get("salary") or None) != (after.salary.to_json() if after.salary else None):
        changes.append({"field": "salary", "before": old_salary or "—", "after": new_salary or "—"})
    old_lines = [line for line in (before.get("description") or "").splitlines() if line.strip()]
    new_lines = [line for line in after.description.splitlines() if line.strip()]
    added = [
        line[2:]
        for line in difflib.ndiff(old_lines, new_lines)
        if line.startswith("+ ") and len(line) > 12
    ]
    removed = [
        line[2:]
        for line in difflib.ndiff(old_lines, new_lines)
        if line.startswith("- ") and len(line) > 12
    ]
    for line in added[:3]:
        changes.append({"field": "text added", "before": "", "after": line[:300]})
    for line in removed[:2]:
        changes.append({"field": "text removed", "before": line[:300], "after": ""})
    return changes


async def check_tracked(
    store: JobStore,
    *,
    instance_id: str,
    tracked: list[TrackedJob],
    config: JobScoutConfig,
    now: datetime,
) -> TrackingResult:
    result = TrackingResult()
    if not tracked:
        return result
    postings = await store.postings_by_job([job.job_id for job in tracked])
    seen = await store.seen(instance_id, [job.job_id for job in tracked])
    candidates: list[tuple[TrackedJob, str, str, Update]] = []
    for job in tracked:
        rows = postings.get(job.job_id)
        if not rows:
            result.unknown += 1
            continue
        result.checked += 1
        open_rows = [row for row in rows if row["closed_at"] is None]
        row = max(open_rows or rows, key=lambda r: r["last_seen_at"])
        posting = Posting.from_json(row["payload"])
        deadline = job.deadline_at or posting.deadline_at
        if not open_rows:
            closed_at = max(r["closed_at"] for r in rows if r["closed_at"])
            candidates.append(
                (
                    job,
                    "closed",
                    f"{closed_at:%Y-%m-%d}",
                    Update(
                        job_id=job.job_id,
                        posting=posting,
                        kind="closed",
                        headline="The posting has been taken down",
                        detail=(
                            f"It disappeared from {posting.company}'s job board around "
                            f"{closed_at:%d %b}. "
                            + (
                                "If you applied, your application usually still stands."
                                if job.status in {"applied", "interviewing"}
                                else "It can no longer be applied to."
                            )
                        ),
                        status=job.status,
                    ),
                )
            )
            continue
        if row["reopened_at"] and (
            job.status_since is None or row["reopened_at"] > job.status_since
        ):
            candidates.append(
                (
                    job,
                    "reopened",
                    f"{row['reopened_at']:%Y-%m-%d}",
                    Update(
                        job_id=job.job_id,
                        posting=posting,
                        kind="reopened",
                        headline="The posting is back after being taken down",
                        detail="Companies often repost a role they could not fill.",
                        status=job.status,
                    ),
                )
            )
        if deadline and job.status in BEFORE_APPLYING:
            days = (deadline - now).total_seconds() / 86400
            if 0 <= days <= config.tracking.deadline_warning_days:
                bucket = "2d" if days <= 2 else "week"
                candidates.append(
                    (
                        job,
                        "deadline",
                        f"{deadline:%Y-%m-%d}:{bucket}",
                        Update(
                            job_id=job.job_id,
                            posting=posting,
                            kind="deadline",
                            headline=(
                                "Applications close today"
                                if days < 1
                                else f"Applications close in {round(days)} day"
                                + ("" if round(days) == 1 else "s")
                            ),
                            detail=f"Deadline {deadline:%a %d %b %Y}. You marked it {job.status}.",
                            status=job.status,
                            deadline_at=deadline,
                        ),
                    )
                )
        shown = (seen.get(job.job_id) or {}).get("shown_hash")
        if shown and shown != row["content_hash"]:
            before = await store.version(row["posting_id"], shown)
            if before is not None:
                changes = _changes(before, posting)
                if changes:
                    candidates.append(
                        (
                            job,
                            "changed",
                            row["content_hash"],
                            Update(
                                job_id=job.job_id,
                                posting=posting,
                                kind="changed",
                                headline="The posting was edited",
                                detail="What changed since you last saw it:",
                                status=job.status,
                                changes=changes,
                            ),
                        )
                    )
        if (
            job.status == "applied"
            and job.status_since
            and now - job.status_since >= timedelta(days=config.tracking.follow_up_after_days)
        ):
            waited = (now - job.status_since).days
            candidates.append(
                (
                    job,
                    "follow_up",
                    f"{job.status_since:%Y-%m-%d}",
                    Update(
                        job_id=job.job_id,
                        posting=posting,
                        kind="follow_up",
                        headline=f"You applied {waited} days ago",
                        detail="No news yet? A short, polite follow-up is reasonable now.",
                        status=job.status,
                    ),
                )
            )
    keys = [f"update:{job.job_id}:{kind}:{marker}" for job, kind, marker, _ in candidates]
    already = await store.cache_get(instance_id, keys)
    for key, (_, _, _, update) in zip(keys, candidates, strict=True):
        if key in already:
            continue
        result.updates.append(update)
        result.markers.append(key)
    return result

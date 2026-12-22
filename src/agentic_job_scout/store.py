"""Agent-owned persistent state (tables prefixed ``js_``).

Facts about the world are shared by every instance and written during a run,
because writing them twice changes nothing:

- ``js_postings``: the latest normalized version of every posting ever read,
  with first/last seen times, closure, and its canonical job id.
- ``js_posting_versions``: earlier versions (title/description/location/salary)
  so a change to a tracked job can be summarised.
- ``js_boards``: the last complete reads of each board (drives the closure rule).
- ``js_embeddings``: embedding vectors keyed by (model, content hash).

What an instance has seen is written only in ``on_success`` (after the
platform stored the report), so a failed run never hides a posting:

- ``js_seen``: (instance, job) → screened | reported, with the fit and the
  content hash the user was shown.
- ``js_cache``: model results keyed by a hash of every input.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

import numpy as np
from agentic_sdk.contracts import as_utc, utcnow
from sqlalchemy import (
    JSON,
    DateTime,
    Integer,
    LargeBinary,
    String,
    Text,
    delete,
    select,
)
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.pool import StaticPool

from .normalize import Posting, title_key

SCHEMA_VERSION = 1
CLOSE_AFTER_MISSED = 2  # complete board reads a posting must be missing from
REPOST_GAP = timedelta(days=7)
LEGACY_TABLES = ("js_reported_jobs",)
CHUNK = 400


class Base(DeclarativeBase):
    pass


class PostingRow(Base):
    __tablename__ = "js_postings"

    posting_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    board: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    company_key: Mapped[str] = mapped_column(String(120), nullable=False)
    match_key: Mapped[str] = mapped_column(String(400), nullable=False, index=True)
    content_hash: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reopened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class VersionRow(Base):
    __tablename__ = "js_posting_versions"

    posting_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(32), primary_key=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class BoardRow(Base):
    __tablename__ = "js_boards"

    board: Mapped[str] = mapped_column(String(120), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    complete_reads: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    last_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class EmbeddingRow(Base):
    __tablename__ = "js_embeddings"

    model: Mapped[str] = mapped_column(String(80), primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(32), primary_key=True)
    vector: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class SeenRow(Base):
    __tablename__ = "js_seen"

    instance_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    fit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    shown_hash: Mapped[str | None] = mapped_column(String(32), nullable=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class CacheRow(Base):
    __tablename__ = "js_cache"

    instance_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )


class SchemaMigrationRow(Base):
    __tablename__ = "js_schema_migrations"

    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


def _migrate(conn: Any) -> None:
    from sqlalchemy import inspect, text

    existing = set(inspect(conn).get_table_names())
    for table in LEGACY_TABLES:  # the 0.2 scaffold's dedup table; it held no user data
        if table in existing:
            conn.execute(text(f"DROP TABLE {table}"))
    Base.metadata.create_all(conn)
    applied = set(conn.execute(select(SchemaMigrationRow.version)).scalars())
    if SCHEMA_VERSION not in applied:
        conn.execute(
            SchemaMigrationRow.__table__.insert().values(
                version=SCHEMA_VERSION, applied_at=utcnow()
            )
        )


def match_key(posting: Posting) -> str:
    """Postings with the same key are treated as one job across sources."""
    countries = ",".join(sorted(posting.countries)) or "?"
    return f"{posting.company_key}|{title_key(posting.title)}|{countries}"[:400]


def _snapshot(posting: Posting) -> dict[str, Any]:
    return {
        "title": posting.title,
        "description": posting.description,
        "location": [place.label for place in posting.places],
        "salary": posting.salary.to_json() if posting.salary else None,
        "deadline_at": posting.deadline_at.isoformat() if posting.deadline_at else None,
    }


class UpsertResult:
    def __init__(self) -> None:
        self.new = 0
        self.changed = 0
        self.reopened: list[str] = []
        self.closed: list[str] = []


class JobStore:
    def __init__(self, database_url: str) -> None:
        kwargs: dict[str, Any] = {"pool_pre_ping": True}
        if database_url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
            if ":memory:" in database_url:
                kwargs["poolclass"] = StaticPool
        self.engine = create_async_engine(database_url, **kwargs)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self._initialized = False
        self._lock = asyncio.Lock()

    async def initialize(self) -> None:
        if self._initialized:
            return
        async with self._lock:
            if not self._initialized:
                async with self.engine.begin() as conn:
                    await conn.run_sync(_migrate)
                self._initialized = True

    async def close(self) -> None:
        await self.engine.dispose()

    # -- postings ------------------------------------------------------------------
    async def upsert_postings(self, postings: list[Posting], now: datetime) -> dict[str, str]:
        """Record postings read now. Returns posting_id -> canonical job_id."""
        await self.initialize()
        result: dict[str, str] = {}
        async with self.sessions() as session:
            for start in range(0, len(postings), CHUNK):
                chunk = postings[start : start + CHUNK]
                ids = [p.posting_id for p in chunk]
                rows = {
                    row.posting_id: row
                    for row in (
                        await session.scalars(
                            select(PostingRow).where(PostingRow.posting_id.in_(ids))
                        )
                    ).all()
                }
                keys = {match_key(p) for p in chunk if p.posting_id not in rows}
                canonical: dict[str, str] = {}
                if keys:
                    for row in (
                        await session.scalars(
                            select(PostingRow)
                            .where(PostingRow.match_key.in_(list(keys)))
                            .order_by(PostingRow.first_seen_at)
                        )
                    ).all():
                        canonical.setdefault(row.match_key, row.job_id)
                for posting in chunk:
                    row = rows.get(posting.posting_id)
                    if row is None:
                        key = match_key(posting)
                        job_id = canonical.setdefault(key, posting.posting_id)
                        row = PostingRow(
                            posting_id=posting.posting_id,
                            job_id=job_id,
                            board=posting.board,
                            company_key=posting.company_key,
                            match_key=key,
                            content_hash=posting.content_hash,
                            payload=posting.to_json(),
                            first_seen_at=now,
                            last_seen_at=now,
                        )
                        session.add(row)
                        session.add(
                            VersionRow(
                                posting_id=posting.posting_id,
                                content_hash=posting.content_hash,
                                seen_at=now,
                                snapshot=_snapshot(posting),
                            )
                        )
                        rows[posting.posting_id] = row
                    else:
                        if row.content_hash != posting.content_hash:
                            if posting.description or not row.payload.get("description"):
                                existing = await session.get(
                                    VersionRow, (posting.posting_id, posting.content_hash)
                                )
                                if existing is None:
                                    session.add(
                                        VersionRow(
                                            posting_id=posting.posting_id,
                                            content_hash=posting.content_hash,
                                            seen_at=now,
                                            snapshot=_snapshot(posting),
                                        )
                                    )
                                row.content_hash = posting.content_hash
                                row.payload = posting.to_json()
                            else:
                                # A list read without the description must not
                                # erase one fetched earlier from the detail page.
                                kept = dict(row.payload)
                                kept.update(
                                    {
                                        k: v
                                        for k, v in posting.to_json().items()
                                        if k != "description"
                                    }
                                )
                                kept["description"] = row.payload.get("description")
                                kept["content_hash"] = row.content_hash
                                row.payload = kept
                        row.last_seen_at = now
                        if row.closed_at is not None:
                            row.reopened_at = (
                                now if now - as_utc(row.closed_at) > REPOST_GAP else None
                            )
                            row.closed_at = None
                    result[posting.posting_id] = row.job_id
            await session.commit()
        return result

    async def save_detail(self, posting: Posting, now: datetime) -> None:
        """Store a posting enriched from its detail page (Workday)."""
        await self.initialize()
        async with self.sessions() as session:
            row = await session.get(PostingRow, posting.posting_id)
            if row is None:
                return
            if row.content_hash != posting.content_hash:
                if (
                    await session.get(VersionRow, (posting.posting_id, posting.content_hash))
                    is None
                ):
                    session.add(
                        VersionRow(
                            posting_id=posting.posting_id,
                            content_hash=posting.content_hash,
                            seen_at=now,
                            snapshot=_snapshot(posting),
                        )
                    )
            row.content_hash = posting.content_hash
            row.payload = posting.to_json()
            await session.commit()

    async def postings_by_job(self, job_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        await self.initialize()
        found: dict[str, list[dict[str, Any]]] = {}
        async with self.sessions() as session:
            for start in range(0, len(job_ids), CHUNK):
                rows = await session.scalars(
                    select(PostingRow).where(PostingRow.job_id.in_(job_ids[start : start + CHUNK]))
                )
                for row in rows.all():
                    found.setdefault(row.job_id, []).append(_row_dict(row))
        return found

    async def posting(self, posting_id: str) -> dict[str, Any] | None:
        await self.initialize()
        async with self.sessions() as session:
            row = await session.get(PostingRow, posting_id)
        return _row_dict(row) if row else None

    async def version(self, posting_id: str, content_hash: str) -> dict[str, Any] | None:
        await self.initialize()
        async with self.sessions() as session:
            row = await session.get(VersionRow, (posting_id, content_hash))
        return row.snapshot if row else None

    # -- boards and closure ---------------------------------------------------------
    async def record_board(
        self,
        board: str,
        kind: str,
        *,
        now: datetime,
        complete: bool,
        count: int,
        error: str | None,
    ) -> list[str]:
        """Record a board read. Returns posting ids newly closed by this read."""
        await self.initialize()
        closed: list[str] = []
        async with self.sessions() as session:
            row = await session.get(BoardRow, board)
            if row is None:
                row = BoardRow(board=board, kind=kind, complete_reads=[], last_attempt_at=now)
                session.add(row)
            row.kind = kind
            row.last_attempt_at = now
            if error is not None:
                row.consecutive_failures = (row.consecutive_failures or 0) + 1
                row.last_error = error[:500]
            else:
                row.consecutive_failures = 0
                row.last_error = None
                row.last_count = count
            if complete and error is None:
                reads = [*list(row.complete_reads or []), now.isoformat()][-5:]
                row.complete_reads = reads
                if kind == "full_board" and len(reads) >= CLOSE_AFTER_MISSED:
                    cutoff = datetime.fromisoformat(reads[-CLOSE_AFTER_MISSED])
                    stale = await session.scalars(
                        select(PostingRow).where(
                            PostingRow.board == board,
                            PostingRow.closed_at.is_(None),
                            PostingRow.last_seen_at < cutoff,
                        )
                    )
                    for posting in stale.all():
                        posting.closed_at = now
                        closed.append(posting.posting_id)
            await session.commit()
        return closed

    async def mark_closed(self, posting_ids: list[str], now: datetime) -> None:
        """Close postings whose own page reported them gone (404/410)."""
        if not posting_ids:
            return
        await self.initialize()
        async with self.sessions() as session:
            rows = await session.scalars(
                select(PostingRow).where(PostingRow.posting_id.in_(posting_ids))
            )
            for row in rows.all():
                if row.closed_at is None:
                    row.closed_at = now
            await session.commit()

    async def boards(self) -> dict[str, dict[str, Any]]:
        await self.initialize()
        async with self.sessions() as session:
            rows = (await session.scalars(select(BoardRow))).all()
        return {
            row.board: {
                "kind": row.kind,
                "complete_reads": list(row.complete_reads or []),
                "last_attempt_at": as_utc(row.last_attempt_at),
                "last_count": row.last_count,
                "consecutive_failures": row.consecutive_failures,
                "last_error": row.last_error,
            }
            for row in rows
        }

    # -- embeddings -------------------------------------------------------------------
    async def embeddings(self, model: str, hashes: list[str]) -> dict[str, np.ndarray]:
        await self.initialize()
        found: dict[str, np.ndarray] = {}
        now = utcnow()
        async with self.sessions() as session:
            for start in range(0, len(hashes), CHUNK):
                rows = await session.scalars(
                    select(EmbeddingRow).where(
                        EmbeddingRow.model == model,
                        EmbeddingRow.content_hash.in_(hashes[start : start + CHUNK]),
                    )
                )
                for row in rows.all():
                    found[row.content_hash] = np.frombuffer(row.vector, dtype=np.float16).astype(
                        np.float32
                    )
                    row.used_at = now
            await session.commit()
        return found

    async def save_embeddings(self, model: str, vectors: dict[str, np.ndarray]) -> None:
        if not vectors:
            return
        await self.initialize()
        now = utcnow()
        async with self.sessions() as session:
            for content_hash, vector in vectors.items():
                row = await session.get(EmbeddingRow, (model, content_hash))
                data = np.asarray(vector, dtype=np.float16).tobytes()
                if row is None:
                    session.add(
                        EmbeddingRow(
                            model=model, content_hash=content_hash, vector=data, used_at=now
                        )
                    )
                else:
                    row.vector = data
                    row.used_at = now
            await session.commit()

    # -- per-instance state -------------------------------------------------------------
    async def seen(self, instance_id: str, job_ids: list[str]) -> dict[str, dict[str, Any]]:
        await self.initialize()
        found: dict[str, dict[str, Any]] = {}
        async with self.sessions() as session:
            for start in range(0, len(job_ids), CHUNK):
                rows = await session.scalars(
                    select(SeenRow).where(
                        SeenRow.instance_id == instance_id,
                        SeenRow.job_id.in_(job_ids[start : start + CHUNK]),
                    )
                )
                for row in rows.all():
                    found[row.job_id] = {
                        "status": row.status,
                        "fit": row.fit,
                        "shown_hash": row.shown_hash,
                        "seen_at": as_utc(row.seen_at),
                    }
        return found

    async def mark_seen(
        self, instance_id: str, entries: list[tuple[str, str, int | None, str | None]]
    ) -> None:
        """entries: (job_id, status, fit, shown_hash); 'reported' is never downgraded."""
        if not entries:
            return
        await self.initialize()
        rank = {"screened": 1, "reported": 2}
        now = utcnow()
        latest = {entry[0]: entry for entry in entries}
        async with self.sessions() as session:
            for job_id, status, fit, shown in latest.values():
                row = await session.get(SeenRow, (instance_id, job_id))
                if row is None:
                    session.add(
                        SeenRow(
                            instance_id=instance_id,
                            job_id=job_id,
                            status=status,
                            fit=fit,
                            shown_hash=shown,
                            seen_at=now,
                        )
                    )
                    continue
                if rank.get(status, 0) >= rank.get(row.status, 0):
                    row.status = status
                    row.fit = fit if fit is not None else row.fit
                row.shown_hash = shown or row.shown_hash
                row.seen_at = now
            await session.commit()

    async def cache_get(self, instance_id: str, keys: list[str]) -> dict[str, dict[str, Any]]:
        if not keys:
            return {}
        await self.initialize()
        async with self.sessions() as session:
            rows = await session.scalars(
                select(CacheRow).where(CacheRow.instance_id == instance_id, CacheRow.key.in_(keys))
            )
            return {row.key: row.payload for row in rows.all()}

    async def cache_put(
        self, instance_id: str, stage: str, entries: list[tuple[str, dict[str, Any]]]
    ) -> None:
        if not entries:
            return
        await self.initialize()
        now = utcnow()
        async with self.sessions() as session:
            for key, payload in entries:
                row = await session.get(CacheRow, (instance_id, key))
                if row is None:
                    session.add(
                        CacheRow(
                            instance_id=instance_id,
                            key=key,
                            stage=stage,
                            payload=payload,
                            created_at=now,
                        )
                    )
                else:
                    row.payload = payload
                    row.created_at = now
            await session.commit()

    async def prune(self, *, closed_days: int = 180, cache_days: int = 45) -> None:
        await self.initialize()
        now = utcnow()
        async with self.sessions() as session:
            await session.execute(
                delete(CacheRow).where(CacheRow.created_at < now - timedelta(days=cache_days))
            )
            await session.execute(
                delete(EmbeddingRow).where(EmbeddingRow.used_at < now - timedelta(days=cache_days))
            )
            old = select(PostingRow.posting_id).where(
                PostingRow.closed_at.is_not(None),
                PostingRow.closed_at < now - timedelta(days=closed_days),
            )
            await session.execute(delete(VersionRow).where(VersionRow.posting_id.in_(old)))
            await session.execute(
                delete(PostingRow).where(
                    PostingRow.closed_at.is_not(None),
                    PostingRow.closed_at < now - timedelta(days=closed_days),
                )
            )
            await session.commit()


def _row_dict(row: PostingRow) -> dict[str, Any]:
    return {
        "posting_id": row.posting_id,
        "job_id": row.job_id,
        "board": row.board,
        "content_hash": row.content_hash,
        "payload": row.payload,
        "first_seen_at": as_utc(row.first_seen_at),
        "last_seen_at": as_utc(row.last_seen_at),
        "closed_at": as_utc(row.closed_at) if row.closed_at else None,
        "reopened_at": as_utc(row.reopened_at) if row.reopened_at else None,
    }

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from agentic_sdk.contracts import utcnow
from sqlalchemy import DateTime, String, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.pool import StaticPool


class Base(DeclarativeBase):
    pass


class ReportedJob(Base):
    __tablename__ = "js_reported_jobs"

    instance_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    item_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class JobScoutState:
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
                    await conn.run_sync(Base.metadata.create_all)
                self._initialized = True

    async def reported_ids(self, instance_id: str, item_ids: list[str]) -> set[str]:
        if not item_ids:
            return set()
        await self.initialize()
        async with self.sessions() as session:
            result = await session.scalars(
                select(ReportedJob.item_id).where(
                    ReportedJob.instance_id == instance_id, ReportedJob.item_id.in_(item_ids)
                )
            )
            return set(result.all())

    async def mark_reported(self, instance_id: str, item_ids: list[str]) -> None:
        await self.initialize()
        async with self.sessions() as session:
            for item_id in item_ids:
                if await session.get(ReportedJob, (instance_id, item_id)) is None:
                    session.add(
                        ReportedJob(instance_id=instance_id, item_id=item_id, reported_at=utcnow())
                    )
            await session.commit()

from __future__ import annotations

import os

from agentic_sdk.wrapper import AgentSpec, create_app
from fastapi import FastAPI

from .config import CONFIG_SCHEMA
from .operations import (
    OPERATION_INPUT_SCHEMAS,
    SERVICE_ID,
    SUPPORTED_OPERATIONS,
    JobScoutAgent,
    LeverFetcher,
)
from .state import JobScoutState

IMPLEMENTATION_VERSION = "0.2.0"
DEFAULT_RUN_DATABASE_URL = "sqlite+aiosqlite:///./agent_runs.db"

spec = AgentSpec(
    service_id=SERVICE_ID,
    implementation_version=IMPLEMENTATION_VERSION,
    config_schema=CONFIG_SCHEMA,
    supported_operations=SUPPORTED_OPERATIONS,
    operation_input_schemas=OPERATION_INPUT_SCHEMAS,
)


def create_service_app(
    *, database_url: str | None = None, lever_fetcher: LeverFetcher | None = None
) -> FastAPI:
    resolved_url = (
        database_url or os.environ.get("AGENTIC_RUN_DATABASE_URL") or DEFAULT_RUN_DATABASE_URL
    )
    agent = JobScoutAgent(
        JobScoutState(resolved_url),
        **({"lever_fetcher": lever_fetcher} if lever_fetcher is not None else {}),
    )
    return create_app(
        spec,
        agent.collect_and_report,
        database_url=resolved_url,
        on_success=agent.on_success,
    )


app = create_service_app()

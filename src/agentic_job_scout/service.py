from __future__ import annotations

import os
from dataclasses import replace

from agentic_sdk.wrapper import AgentSpec, create_app
from fastapi import FastAPI

from . import __version__
from .config import CONFIG_SCHEMA, EXAMPLE_CONFIG
from .operations import OPERATION_INPUT_SCHEMAS, SERVICE_ID, SUPPORTED_OPERATIONS
from .pipeline import JobScoutAgent
from .store import JobStore
from .ui import build_ui

DEFAULT_RUN_DATABASE_URL = "sqlite+aiosqlite:///./agent_runs.db"

spec = AgentSpec(
    service_id=SERVICE_ID,
    implementation_version=__version__,
    config_schema=CONFIG_SCHEMA,
    supported_operations=SUPPORTED_OPERATIONS,
    operation_input_schemas=OPERATION_INPUT_SCHEMAS,
    title="Job Scout",
    description=(
        "Finds open roles that fit your profile across company job boards and job sites, "
        "explains each one's requirements and application process, and tracks your applications."
    ),
    config_example=EXAMPLE_CONFIG,
)


def create_service_app(
    *, database_url: str | None = None, agent: JobScoutAgent | None = None
) -> FastAPI:
    resolved_url = (
        database_url or os.environ.get("AGENTIC_RUN_DATABASE_URL") or DEFAULT_RUN_DATABASE_URL
    )
    agent = agent or JobScoutAgent(JobStore(resolved_url))
    pages = build_ui(agent.store)
    return create_app(
        replace(spec, ui=pages),
        agent.handle,
        database_url=resolved_url,
        on_success=agent.on_success,
    )


app = create_service_app()

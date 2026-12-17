from __future__ import annotations

import time
from pathlib import Path
from uuid import uuid4

import yaml
from agentic_sdk.validation import json_schema_errors
from fastapi.testclient import TestClient

from agentic_job_scout.config import CONFIG_SCHEMA
from agentic_job_scout.operations import OPERATION_INPUT_SCHEMAS
from agentic_job_scout.service import create_service_app, spec

EXAMPLE_CONFIG = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "examples" / "example-config.yaml").read_text(
        encoding="utf-8"
    )
)


def test_manifest_declares_contract_operations_and_schemas():
    manifest = spec.manifest().model_dump(mode="json")
    assert manifest["service_id"] == "job-scout"
    assert manifest["contract_version"] == "1.0"
    assert manifest["supported_operations"] == ["collect_and_report"]
    assert set(manifest["operation_input_schemas"]) == set(manifest["supported_operations"])
    assert manifest["config_schema"]["properties"]["profile"]["required"]
    assert manifest["capabilities"]["cancellation"] is True
    assert manifest["capabilities"]["checkpointing"] is True
    assert set(OPERATION_INPUT_SCHEMAS) == set(spec.supported_operations)


def test_example_config_validates_and_invalid_config_has_field_level_errors():
    assert json_schema_errors(EXAMPLE_CONFIG, CONFIG_SCHEMA) == []

    broken = {
        **EXAMPLE_CONFIG,
        "profile": {**EXAMPLE_CONFIG["profile"], "skills": []},
    }
    errors = json_schema_errors(broken, CONFIG_SCHEMA, prefix="config")
    assert any(error.field == "config.profile.skills" for error in errors)


def test_collect_and_report_returns_a_valid_scaffold_report(tmp_path):
    app = create_service_app(database_url=f"sqlite+aiosqlite:///{tmp_path / 'job_scout.db'}")
    payload = {
        "platform_run_id": f"platform-{uuid4()}",
        "instance_id": "job-scout-default",
        "operation": "collect_and_report",
        "config_revision": 1,
        "config": EXAMPLE_CONFIG,
        "operation_input": {},
        "execution_limits": {"timeout_seconds": 10, "max_attempts": 1},
        "idempotency_key": f"job-scout-test-{uuid4()}",
    }
    with TestClient(app) as client:
        accepted = client.post("/v1/runs", json=payload)
        assert accepted.status_code == 202, accepted.text
        run_id = accepted.json()["run"]["run_id"]

        deadline = time.monotonic() + 5
        status = None
        while time.monotonic() < deadline:
            response = client.get(f"/v1/runs/{run_id}")
            assert response.status_code == 200
            status = response.json()
            if status["state"] in {"succeeded", "failed", "cancelled", "timed_out"}:
                break
            time.sleep(0.02)

        assert status is not None
        assert status["state"] == "succeeded", status

        result = client.get(f"/v1/runs/{run_id}/result")
        assert result.status_code == 200
        report = result.json()["report"]
        assert report["run_id"] == run_id
        assert report["outcome"] == "partial"
        assert report["warnings"]
        assert report["items"] == []

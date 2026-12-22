from __future__ import annotations

import json

from agentic_sdk.validation import json_schema_errors

from agentic_job_scout.config import CONFIG_SCHEMA, EXAMPLE_CONFIG, SCHEMA_PATH, JobScoutConfig
from agentic_job_scout.operations import OPERATION_INPUT_SCHEMAS
from agentic_job_scout.service import spec
from agentic_job_scout.sources.directory import load_directory


def test_manifest_declares_operations_schemas_and_example():
    manifest = spec.manifest().model_dump(mode="json")
    assert manifest["service_id"] == "job-scout"
    assert manifest["title"] == "Job Scout"
    assert manifest["supported_operations"] == [
        "collect_and_report",
        "analyze_posting",
        "prepare_application",
    ]
    assert set(manifest["operation_input_schemas"]) == set(manifest["supported_operations"])
    assert set(OPERATION_INPUT_SCHEMAS) == set(spec.supported_operations)
    assert json_schema_errors(manifest["config_example"], manifest["config_schema"]) == []
    feedback = OPERATION_INPUT_SCHEMAS["collect_and_report"]["properties"]
    assert {"feedback", "tracked"} <= set(feedback)


def test_schema_file_is_generated_from_the_config_model():
    on_disk = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert on_disk == CONFIG_SCHEMA, "run: uv run python -m agentic_job_scout.config"


def test_example_config_validates_and_errors_are_field_level():
    JobScoutConfig.model_validate(EXAMPLE_CONFIG)
    assert json_schema_errors(EXAMPLE_CONFIG, CONFIG_SCHEMA) == []
    broken = {
        **EXAMPLE_CONFIG,
        "profile": {**EXAMPLE_CONFIG["profile"], "locations": {"countries": ["Singapore"]}},
    }
    errors = json_schema_errors(broken, CONFIG_SCHEMA, prefix="config")
    assert any(error.field.startswith("config.profile.locations.countries") for error in errors)


def test_directory_entries_are_well_formed():
    companies = load_directory()
    assert len(companies) >= 40
    assert len({c.board for c in companies}) == len(companies)
    for company in companies:
        assert company.ats in {"greenhouse", "lever", "ashby", "workday", "amazon"}
        if company.ats == "workday":
            assert company.host and company.site

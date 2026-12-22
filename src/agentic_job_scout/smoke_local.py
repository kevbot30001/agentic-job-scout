"""Run one real Job Scout operation locally (live job boards + model endpoint).

Example:
    AGENTIC_MODEL_BASE_URL=https://.../v1 AGENTIC_MODEL_NAME=deepseek-v4.1-flash \\
    AGENTIC_MODEL_API_KEY_FILE=/path/to/key AGENTIC_EMBEDDING_MODEL=qwen3-embedding \\
    python -m agentic_job_scout.smoke_local --out report.json

    # analyze one posting
    python -m agentic_job_scout.smoke_local --analyze https://jobs.lever.co/...

Without --config the bundled example profile is used. Uses a throwaway SQLite
database (or --db to keep state between runs); never touches deployed state.
"""

from __future__ import annotations

import argparse
import json
import logging
import tempfile
import time
from pathlib import Path
from uuid import uuid4

import yaml
from fastapi.testclient import TestClient

from .config import EXAMPLE_CONFIG
from .service import create_service_app


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--config", type=Path)
    parser.add_argument("--out", type=Path, help="Write the report JSON here")
    parser.add_argument("--db", type=Path, help="SQLite file to keep state between runs")
    parser.add_argument("--analyze", help="Analyze this posting URL instead of a full run")
    parser.add_argument("--timeout", type=int, default=3600)
    parser.add_argument("--instance", default="job-scout-local")
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING)
    config = (
        yaml.safe_load(args.config.read_text(encoding="utf-8")) if args.config else EXAMPLE_CONFIG
    )
    operation, operation_input = "collect_and_report", {}
    if args.analyze:
        operation, operation_input = "analyze_posting", {"url": args.analyze}

    with tempfile.TemporaryDirectory(prefix="job-scout-smoke-") as temp_dir:
        db_path = args.db or Path(temp_dir) / "runs.db"
        app = create_service_app(database_url=f"sqlite+aiosqlite:///{db_path}")
        with TestClient(app) as client:
            response = client.post(
                "/v1/runs",
                json={
                    "platform_run_id": f"local-{uuid4()}",
                    "instance_id": args.instance,
                    "operation": operation,
                    "config_revision": 1,
                    "config": config,
                    "operation_input": operation_input,
                    "execution_limits": {
                        "timeout_seconds": args.timeout,
                        "max_attempts": 1,
                        "max_model_calls": 300,
                    },
                    "idempotency_key": str(uuid4()),
                },
            )
            response.raise_for_status()
            run_id = response.json()["run"]["run_id"]
            started = time.monotonic()
            last = None
            while True:
                status = client.get(f"/v1/runs/{run_id}").json()
                progress = status.get("progress") or {}
                marker = (status["state"], progress.get("step"), progress.get("message"))
                if marker != last:
                    elapsed = time.monotonic() - started
                    print(
                        f"[{elapsed:6.1f}s] " + " | ".join(str(p) for p in marker if p), flush=True
                    )
                    last = marker
                if status["state"] in {"succeeded", "failed", "cancelled", "timed_out"}:
                    break
                time.sleep(2)
            if status["state"] != "succeeded":
                raise SystemExit(f"run {run_id} {status['state']}: {status.get('error')}")
            report = client.get(f"/v1/runs/{run_id}/result").json()["report"]

    if args.out:
        args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n{report['title']} — {report['outcome']}\n{report['recap']}\n")
    for stage in report["coverage"]["funnel"]:
        print(f"  {stage['count']:>6,}  {stage['label']}  ({stage.get('detail') or ''})")
    print()
    for item in report["items"]:
        fields = item["service_fields"]
        if item["type"] == "job":
            fit = fields["fit"]
            print(
                f"[{fit['score']}/10] {item['title']} — {fields['location_label']}"
                f" ({fields['source']['label']})"
            )
            print(f"   {fields.get('tldr') or fit['reason']}")
            summary = fields.get("fit_summary")
            if summary:
                print(
                    f"   must-haves: {summary['must_met']} met of {summary['must_total']};"
                    f" documents: {[d['name'] for d in fields['process']['documents']]}"
                )
        else:
            print(f"[{item['type']}] {item['title']}: {item['relevance']}")
    for warning in report["warnings"]:
        print("WARNING:", warning)
    for note in report["coverage"]["notes"]:
        print("note:", note)


if __name__ == "__main__":
    main()

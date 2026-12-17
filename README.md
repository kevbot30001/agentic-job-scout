# agentic-job-scout

Job-search agent service built on the shared `agentic-sdk` wrapper.

## Current status: first source pipeline; platform integration pending

- Manifest declares stable service ID `job-scout`, contract version `1.0`, and
  the `collect_and_report` operation.
- Machine-readable agent preferences schema:
  `src/agentic_job_scout/schemas/config.schema.json`.
- Clearly labeled example profile: `examples/example-config.yaml`.
- Explicitly configured Lever public boards, deterministic hard filters and
  transparent lexical fit scoring. No model calls are used for source collection
  or fit scoring. Reports preserve posting URLs and source-text evidence.
- Per-instance reported-item deduplication after successful wrapper result commit.
- Unknown posting age is reported as a coverage limitation; the Lever list API
  does not document a publication date.

## Multiple instances

One deployed `job-scout` container can serve several configured service
instances (for example `job-scout-research` and `job-scout-industry`) with
different profiles, schedules, reports, Telegram bots, and dedup/checkpoint
scope. Each run sends the instance's resolved config snapshot and `instance_id`;
the agent scopes its local state by that ID.

## Remaining work

- Add other explicitly chosen sources; public Lever boards alone are not a broad
  job search. Provide real board slugs and user criteria before production use.
- Improve geographic and seniority checks when source data supports them.
- Evaluate ranking against labelled postings before adding an LLM reranker.
- Track changes/deadlines where source metadata is reliable, and add versioned
  state migrations and platform feedback integration.

The platform handles scheduling, Telegram delivery, report hosting, and auth;
this service only exposes the standard private agent HTTP contract. Agents must
never mount the Docker socket or receive deployment credentials.

## Local commands

```bash
uv sync
make check
make contract-test
```

Run locally:

```bash
AGENTIC_RUN_DATABASE_URL=sqlite+aiosqlite:///./agent_runs.db \
  uv run uvicorn agentic_job_scout.service:app --port 8080
```

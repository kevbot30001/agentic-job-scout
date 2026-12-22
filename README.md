# agentic-job-scout

Job Scout finds job postings that fit you, explains what each one asks for and how
to apply, watches the jobs you act on, and drafts application material on request.
It is one agent type behind the standard agent contract (`agentic-sdk`), deployed on
the platform like Research Radar. The platform provides scheduling, the web
interface (job cards, the Applications board, Setup), Telegram, sign-in and
feedback. This service only collects, judges and reports.

Design and rationale: [docs/design.md](docs/design.md).

## What a run does

```text
collect ─▶ filter ─▶ embed-rank ─▶ quick screen ─▶ deep brief ─▶ tracked-job checks ─▶ report
 free      your       vs your       batched,        top N read     closed / reopened /
 sources   rules      profile       cheap effort    in full,       changed / deadline /
                                                    quotes checked follow-up
```

1. **Collect** from free sources only:
   - Greenhouse, Lever and Ashby public boards for the 41 companies in
     `data/companies.json`, plus any you list in `companies.watch`;
   - MyCareersFuture (Singapore's national job bank) and Amazon Jobs searches;
   - Workday career sites (for example NVIDIA and Salesforce).
   Each source is read politely (rate limited, generic User-Agent), and a failed or
   truncated read is reported as a coverage gap, never treated as "no jobs".
2. **Filter** by your hard rules: location and remote policy, seniority, employment
   type, age, dealbreakers and companies to avoid. A filter never drops a posting
   just because a field is unknown; the posting is kept and flagged instead.
3. **Rank** the survivors against your profile with embeddings (with a lexical
   fallback), then **screen** the closest `screen_limit` with a quick model pass.
4. **Brief** the best `deep_brief` jobs in full: the requirements, each with the
   posting's exact words (verified verbatim) and, if you gave a résumé, met,
   partial or gap with evidence; the documents to submit; the interview steps;
   application questions (Greenhouse); and the deadline.
5. **Track**: for jobs you mark on the Applications board, report when they
   close (after two complete board reads without them), reopen, change, near
   their deadline, or are due a follow-up.
6. **Report** with a funnel (8,599 read → 505 match → 60 shortlisted → 12
   reported in the first live run), plus companies you might watch.

Quick actions, from the web interface or by sending a link to the bot:

- `analyze_posting`: a URL (Greenhouse, Lever, Ashby, Workday, MyCareersFuture,
  or a page with JSON-LD) or pasted text. It produces the same brief, flagged when
  the job is outside your constraints. LinkedIn and Indeed block automated reads,
  so paste their text instead.
- `prepare_application`: a cover letter, résumé bullets and answers to the
  application questions for one job. Every sentence is checked against your
  résumé and the posting; anything unsupported is highlighted for you to fix.

## Configuration

Edit the profile on the platform's **Settings** page (YAML with field-level
errors). The model, API key and reasoning effort are set on the **Setup** page. The
full example, a placeholder AI scientist / engineer profile for Singapore or
remote, is
[src/agentic_job_scout/data/example-config.json](src/agentic_job_scout/data/example-config.json);
the schema is `src/agentic_job_scout/schemas/config.schema.json`.

| Section | What it controls |
| --- | --- |
| `profile` | summary, target and secondary roles, keywords, dealbreakers, seniority, employment types, locations (countries, cities, remote), work authorisation, priorities, résumé text |
| `companies` | `watch` (name, or ATS board such as `greenhouse:anthropic`) and `avoid` |
| `sources` | the company directory (and tags), MyCareersFuture, Amazon, Workday, each with limits |
| `search` | queries, maximum posting age, postings per run, how many get a model screen |
| `ranking` | minimum fit (0–10), items per report, secondary-role items |
| `analysis` | deep briefs per run, résumé fit check, contact-detail redaction, application questions |
| `tracking` | deadline warning and follow-up reminder windows |

To check requirements against your experience, paste your résumé text into
`profile.resume`. To convert a PDF:

```bash
uv run job-scout-resume my-cv.pdf          # prints the text
```

Email addresses, phone numbers and profile links are removed before any text is
sent to the model (`analysis.redact_contact_details`, on by default).

Company tools:

```bash
uv run job-scout-companies check            # probe every board in the directory
uv run job-scout-companies find "Mistral"   # find a company's ATS board
```

## Local commands

```bash
uv sync
uv run ruff check . && uv run pytest
```

One live run without the platform (reads real job boards and calls the model; the
key file is read, never printed):

```bash
AGENTIC_MODEL_BASE_URL=https://soclaas-api.comp.nus.edu.sg/v1 \
AGENTIC_MODEL_NAME=deepseek-v4.1-flash \
AGENTIC_MODEL_API_KEY_FILE=../agentic-platform/deploy/secrets/model/api_key \
AGENTIC_EMBEDDING_MODEL=qwen3-embedding \
uv run python -m agentic_job_scout.smoke_local --db /tmp/scout.db --out /tmp/jobs.json
# or analyse one posting:
uv run python -m agentic_job_scout.smoke_local --analyze https://boards.greenhouse.io/...
```

## Measured behaviour (first live run, December 2026)

- 8,599 open postings from 42 sources in 446 s (first run; later runs skip
  postings already judged). No source failures.
- 505 passed the placeholder profile's filters, 60 were screened, 22 judged
  relevant, 12 reported and 5 read in full.
- MyCareersFuture and Amazon searches use broadened queries ("machine learning"
  rather than "machine learning engineer") because exact titles returned only a
  handful of results; ranking does the narrowing.

## Its pages

`src/agentic_job_scout/ui/` draws what you see at `/s/job-scout-ai`: the **Desk** (paste a
posting, applications by stage, new matches), **Companies** (suggestions, watch list, state
of each job board), **History** and **Profile**, plus the tile on Today. The platform
sends the data and saves the forms; only the job boards come from this service's own
database. See `agentic-sdk/docs/ui.md` for how pages work.

## Known limitations

- Free sources only: no LinkedIn, Indeed or Glassdoor collection (they forbid
  automated reads). Paste such postings into Analyze instead.
- The MyCareersFuture API is public but undocumented and may change. Workday sites
  rate-limit, so each site gets a small page budget.
- Many postings do not state documents, steps or deadlines; those parts of the
  brief are then empty rather than guessed.
- Without a résumé, requirements are listed with "not checked".
- Not built yet: interview preparation, an evaluation tool for tuning
  `min_fit` and `screen_limit`, and email alerts.

## Multiple instances

One container can serve several configured instances (for example `job-scout-ai`
and `job-scout-data`), each with its own profile, schedule, reports, bot and
state. Add one on the platform's Services page; it starts from the example profile.

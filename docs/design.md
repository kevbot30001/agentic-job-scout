# Job Scout: system design and build plan

Status (21 Dec 2026): Phases 1–6 of §12 are implemented, except
`interview_prep`; Phase 7 (the `evaluate` tool) is not started. See the
implementation notes at the end (§15) for decisions that differ from this proposal.
The open questions in §14 were answered with a placeholder profile (AI scientist /
engineer at a big tech firm, Singapore or remote), free sources only, one instance,
and contact-detail redaction on.

Job Scout finds job postings that fit you, says what each one asks for and
how to apply, tracks the ones you act on, and tells you when something needs
your attention. It is one agent type behind the standard agent contract
(`agentic-sdk`), deployed on the platform the same way as Research Radar.

## 1. What carries over from Research Radar

These rules held up in the radar, and Job Scout keeps them as hard rules:

| Rule | In the radar | In Job Scout |
| --- | --- | --- |
| Platform/agent boundary | Agent collects, judges and reports; platform does scheduling, UI, Telegram, auth, feedback | Same. The application tracker is user state, so it lives on the **platform** (see §7) |
| Agent type vs instance | `research-radar-audio`, `research-radar-general-ai` | e.g. `job-scout-fulltime`, `job-scout-internships`; state scoped by `instance_id` |
| Pydantic config is the source of truth | Schema generated from `config.py`, test keeps them in sync | Same; config schema `2.0` replaces the scaffold's hand-written schema |
| Cheap → expensive cascade | harvest → filter → embed-rank → cheap screen → deep read of a few | collect → hard filters → embed-rank → cheap screen → deep brief of a few |
| Honest coverage | Funnel, warnings, `partial` outcome, failed source never advances a checkpoint | Same, plus: a failed or truncated board fetch never marks postings closed |
| Commit after success | Seen marks and checkpoint written in `on_success` | Same for seen marks; posting facts (snapshots) may be written during the run because they are idempotent |
| Never fabricate | Unjudged papers stay unseen; quotes checked word-for-word | Requirements, salary, deadlines and process steps come from structured source fields or verified quotes, otherwise "not stated" |
| Cache model work | `rr_cache` keyed by hash of every input | `js_cache` the same way, plus embeddings cached by posting content hash |
| Untrusted text | `UNTRUSTED_NOTE` in prompts; agent HTML never executed | Same; job descriptions are a known prompt-injection surface |
| Measured defaults | README "Measured behaviour", `evaluate` replay tool | Same; defaults are set only after live runs and a labelled eval set |
| Injectable fetchers, `smoke_local` | Every source/model is a constructor argument | Same |
| No side effects on the world | Read-only sources | **Never** submits applications, logs in to job sites, or scrapes sites whose terms forbid it |

## 2. How jobs differ from papers

The radar's design assumed things about papers that do not hold for jobs:

1. **Postings change and disappear.** A paper is immutable once announced. A posting
   opens, gets edited, gets reposted, and closes. The agent needs a posting
   store with snapshots and change detection, not only a seen-set.
2. **There is no "announced since" feed.** Applicant-tracking-system (ATS)
   boards return the whole current board. "New" means "this instance has not
   considered it", and "closed" is inferred from repeated complete snapshots.
3. **The same job appears in several places.** The company board, an
   aggregator and a reposted copy are one job to you. Item IDs must be stable
   and shared across sources.
4. **You act on results.** A paper gets read; a job gets applied to, followed up and
   interviewed for. The useful product is a pipeline with deadlines and
   nudges, not only a digest.
5. **The judgement is two-sided.** Relevance compares a posting with your
   interests. Fit compares its requirements with your actual
   background (résumé), requirement by requirement, with evidence on both
   sides.
6. **Personal data is involved.** A résumé, work authorisation and salary
   expectations are more sensitive than research topics (see §11).

## 3. Feature suite

Grouped by the question each one answers. The phase column refers to §12.

| # | Feature | Question it answers | Phase |
| --- | --- | --- | --- |
| F1 | Daily digest of new matching jobs | "What's new for me?" | 1 |
| F2 | Hard filters with reasons (location, authorisation, type, dealbreakers) | "Why wasn't X shown?" (funnel) | 1 |
| F3 | Requirements brief: must-haves, nice-to-haves, years, degree, visa, salary, location, with quotes | "What do they actually want?" | 2 |
| F4 | Fit check against your résumé: met / partial / gap / not stated per requirement | "Am I a real candidate?" | 2 |
| F5 | How to apply: apply URL, documents needed, form questions (from the ATS where available), assessments mentioned, deadline | "What does applying involve?" | 2 |
| F6 | Application tracker: Interested → Preparing → Applied → Interviewing → Offer / Rejected / Withdrawn | "Where do I stand?" | 3 |
| F7 | Updates on tracked jobs: closed, edited, deadline approaching, follow-up due | "What needs my attention?" | 3 |
| F8 | Paste a link (or text) and get the full brief, from Telegram or the web | "Tell me about this job I found" | 4 |
| F9 | Company watchlist with automatic ATS detection | "Watch Stripe for me" without finding board slugs | 1 (basic), 5 |
| F10 | Broader discovery: aggregator APIs, cross-source dedup, "companies hiring for your profile you don't watch" | "What am I missing?" | 5 |
| F11 | Application prep: tailored résumé bullet suggestions, cover-letter draft, draft answers to form questions, each claim traced to your résumé | "Help me apply faster" | 6 |
| F12 | Interview prep brief for tracked jobs that reach Interviewing | "What should I prepare?" | 6 |
| F13 | Recall/precision eval against your own ratings | "Is it missing good jobs?" | 7 |

Deliberately excluded: auto-apply, auto-sending email, LinkedIn/Indeed/
Glassdoor scraping, and salary *estimates* (only stated salaries are shown).

## 4. Architecture

```
                      platform (existing)
  ┌───────────────────────────────────────────────────────────────┐
  │ scheduler ─ dispatch ─ reports/items ─ feedback ─ tracker(NEW) │
  │ web: report page (+job card), Applications page (NEW)         │
  │ telegram: digest, Save/Applied buttons, URL → analyze (NEW)   │
  └──────────────┬───────────────────────────────▲────────────────┘
   POST /v1/runs │ config + operation_input:     │ report envelope
                 │ feedback, tracked jobs, url   │
  ┌──────────────▼───────────────────────────────┴────────────────┐
  │ job-scout (agent)                                              │
  │                                                                │
  │  sources/        normalize/     store (js_*)      model stages │
  │  greenhouse ─┐   location       postings          screen (low) │
  │  lever ──────┤   salary         snapshots         extract+fit  │
  │  ashby ──────┼─► seniority ──►  seen  ──► rank ─► (high)       │
  │  smartrecr. ─┤   dedup          cache             prepare      │
  │  aggregators ┘   content hash   embeddings        (on demand)  │
  │  url/jsonld                     companies                      │
  └────────────────────────────────────────────────────────────────┘
```

### Operations

| Operation | Trigger | Input (`operation_input`) | Output |
| --- | --- | --- | --- |
| `collect_and_report` | Schedule (daily) or `/run` | `max_items`, `feedback` (as radar), `tracked` (from platform tracker) | Digest: new matches + tracked-job updates |
| `analyze_posting` | URL sent to the bot, or web form | `url` or `text` (+ optional `company`, `title`) | One-item report with the full brief (F3–F5) |
| `prepare_application` | Button on a tracked job | `item_id`, `source_url`, `materials: [cover_letter, resume_bullets, question_answers]` | Report with drafts in sections, claims traced (F11) |
| `interview_prep` | Button when status = Interviewing | `item_id`, `source_url`, optional `stage` | Prep brief (F12) |

All four go through the same wrapper: idempotency, budgets, cancellation,
progress and report validation come for free. The on-demand operations are
short (one posting) and use a smaller `timeout_seconds`.

## 5. The `collect_and_report` pipeline

```
 1 prepare    load profile, résumé facts (cached by résumé hash), feedback, tracked list
 2 collect    every configured source; record complete / truncated / failed per source
 3 normalize  upsert postings + snapshots; content hash; detect new / changed / closed
 4 dedup      merge cross-source duplicates into one canonical job
 5 filter     deterministic hard filters, each counted in the funnel
 6 rank       embedding similarity to target roles, résumé, liked jobs; small boosts
 7 screen     cheap model, batched: fit 0–10, role matched, one-line reason, dealbreakers
 8 brief      top `deep_brief` jobs: extraction + fit + process (high effort)
 9 tracked    re-check tracked jobs: closed? changed? deadline? follow-up due?
10 report     sections + funnel + coverage; commit seen marks in on_success
```

Progress steps use the same keys the radar uses where they mean the same
thing (`preparing`, `collecting`, `ranking`, `screening`, `reading`→`briefing`,
`compiling`), plus `tracking`.

### 5.1 Collect

Each source connector implements one protocol (extending today's
`SourceConnector`):

```python
class BoardFetch:  # result of one source call
    source_id: str  # "greenhouse:stripe", "mycareersfuture:query:3f2a"
    postings: list[RawPosting]
    complete: bool  # True only if every page was read and nothing was truncated
    snapshot_kind: Literal["full_board", "search_window"]
    error: str | None
```

- `full_board` sources (company ATS boards) return everything currently open.
  These are the only sources from which closure can be inferred.
- `search_window` sources (aggregators, HN) return query results. Absence
  means nothing, so closure is never inferred from them.
- Per-host concurrency limit 2, bounded retries inside the attempt (as in the
  scheduling doc's retry table), timeout per request, generic User-Agent
  (`agentic-job-scout/x.y (personal job monitor)`), no personal data in requests.

### 5.2 Normalize and snapshot

`RawPosting` → `Posting` (typed): company key, title, canonical URL, apply URL,
locations parsed into `{country, city, workplace: onsite|hybrid|remote|unknown}`,
employment type, seniority guess from title (labelled as a guess), salary only
from structured fields, `posted_at` only when the source provides it, full
description as plain text, and the source's raw JSON.

`content_hash` = hash of normalized title + description + location + salary.
A changed hash writes a new row in `js_posting_versions`, so "what changed" can
be shown for tracked jobs.

**Closure rule.** A posting is `closed` when either:
- its own detail URL returns 404/410, or
- it is absent from **two consecutive complete** `full_board` fetches of its board.

A failed or truncated fetch changes nothing. A posting that reappears is
reopened (and flagged "reposted" if it was closed for more than 7 days).

### 5.3 Dedup and item identity

- Within a source: `(source_id, external_id)`.
- Across sources: same company key + normalized title + overlapping location,
  confirmed by description embedding similarity ≥ 0.92 (threshold to be
  measured). The earliest-seen posting's ID becomes the canonical job ID and is
  sticky (`js_job_aliases`), so feedback and tracker rows never orphan.
- Report item ID: `job-scout:job:<24 hex of canonical source_id:external_id>`.
  It is short enough for Telegram's 64-byte callback data (`fb:s:` + 37 bytes).

### 5.4 Hard filters

Deterministic, explainable, and each one is counted in the funnel.

| Filter | Excludes when | Unknown value |
| --- | --- | --- |
| Already considered | posting in `js_seen` for this instance (any status) | — |
| Location / workplace | stated locations and workplace type match none of `profile.locations` | **kept**, flagged "location not stated" |
| Work authorisation | posting text says no sponsorship/requires citizenship that you lack (verified quote) | kept |
| Employment type | stated type not in `profile.employment_types` | kept |
| Seniority | title clearly above/below range (e.g. "Staff", "Director", "Principal" for new-grad) | kept |
| Salary floor | stated maximum below your floor (same currency/period) | kept |
| Dealbreakers / excluded keywords | phrase present in title or description | — |
| Companies to avoid | company key matches | — |

The "unknown → kept" rule matters: it trades a little precision for not silently
losing jobs whose postings are vague.

### 5.5 Rank

Same approach as `retrieval.rank_papers`: embed `title + first 1,500 chars of
description` and compare with anchors:

- `profile.summary`, each `target_roles` entry (core), `secondary_roles`
  (weighted lower), the résumé summary, liked jobs (feedback), and disliked
  jobs (pushed down).
- Small boosts: watched company, keyword hits, freshness (`posted_at` within 7
  days when known).
- Fallback: today's `score_posting` lexical scorer, with the report saying so.

Embeddings are cached in `js_embeddings` by `(model, content_hash)`. Unchanged
postings are never re-embedded, which matters because ATS boards are re-read
in full every run.

### 5.6 Screen (cheap model, batched)

Per posting: `fit` 0–10, `role_matched` (which target role), `reason` (one
sentence), `dealbreakers` (each with a quote), `seniority_fit`
(`below|match|above|unclear`). Cached under hash of (prompt version, model,
profile hash, résumé-facts hash, posting content hash). Failures leave the
posting unseen so the next run retries it, exactly as the radar does.

### 5.7 Deep brief (high effort, top `deep_brief`)

One structured call per posting, on the full description plus any ATS
application metadata:

```yaml
requirements:
  - text: "3+ years building production ML systems"
    kind: must | nice
    category: skill | experience | education | authorization | language | other
    quote: "<verbatim from posting>"
    status: met | partial | gap | unknown
    resume_evidence: "<verbatim from résumé>" | null
compensation: {min, max, currency, period, source: structured | quoted} | null
location_terms: {workplace, relocation, travel, quote}
authorization: {statement, quote} | null
process:
  apply_url: …
  documents: [{name: résumé, required: true}, {name: cover letter, required: false}, …]
  questions: [{label, required, type}]        # from the ATS API only
  steps_mentioned: [{text: "take-home assignment", quote}]
  deadline: {date, quote} | null
summary: {tldr, team, why_it_fits_you, watch_outs}
```

**Verification** (same idea as the radar's quote check):
- Every `quote` must appear in the normalized posting text (whitespace- and
  case-insensitive), and every `resume_evidence` must appear in the résumé text.
  Unverified quotes are dropped. A requirement whose quote fails is removed,
  and `met` without verified résumé evidence is downgraded to `unknown`.
- Deadlines and salary from quotes are parsed deterministically from the
  quote, not taken from the model's paraphrase.
- The report counts what was dropped ("2 model claims could not be verified
  and were left out").

Fit summary shown on the card: "Meets 5 of 7 must-haves · 1 gap (Kubernetes) ·
1 not stated".

### 5.8 Tracked jobs

The platform sends `tracked: [{item_id, source_url, status, status_since,
deadline_at?}]` (≤ 100). For each, the agent re-checks the posting (it is
usually already in this run's board snapshot; otherwise one detail fetch) and
emits a `job_update` item when:

- the posting closed or reopened,
- its content hash changed since the version the user was last shown (the diff
  is summarised in a sentence, with the changed lines quoted),
- a deadline is within `tracking.deadline_warning_days`,
- status is Applied and `status_since` is older than
  `tracking.follow_up_after_days` (a nudge, not a judgement).

`job_update` items are what keep the daily report useful after the first
weeks, when few new jobs appear.

### 5.9 Report

Sections in order (empty ones omitted):

1. **Needs your attention** — `job_update` items (deadlines first, then closures,
   then edits, then follow-up nudges).
2. **Top matches** — deep-briefed jobs.
3. **Also worth a look** — screened above `min_fit`, not briefed.
4. **Companies you might watch** — phase 5 discovery.

Funnel: `collected` → `open & new to you` → `passed filters` (detail lists
counts per filter) → `shortlisted` → `fit ≥ N` → `in this report`.
Recap: "5 new for you out of 212 new postings · 1 deadline this week · 1 job closed".

Outcome rules are unchanged: any failed board or warning → `partial`.

## 6. Agent data model (`js_` tables, agent database)

Postings are facts about the world and are shared across instances. Whether
you have seen something is per instance.

| Table | Key | Purpose |
| --- | --- | --- |
| `js_postings` | `posting_id` | Latest normalized posting; `first_seen_at`, `last_seen_at`, `closed_at`, `content_hash`, `missed_complete_fetches` |
| `js_posting_versions` | `posting_id, content_hash` | Past versions (last 10) for change summaries |
| `js_job_aliases` | `posting_id` → `job_id` | Cross-source dedup; canonical ID is sticky |
| `js_board_fetches` | `source_id` | Last complete fetch time, count, consecutive failures (feeds coverage + closure rule) |
| `js_companies` | `company_key` | Display name, ATS type + slug (resolved, verified), careers URL, resolved_at |
| `js_seen` | `instance_id, job_id` | `excluded / ranked_out / screened / reported`, fit, `shown_content_hash` |
| `js_cache` | `instance_id, key` | Model results (screen, brief, résumé facts) |
| `js_embeddings` | `model, content_hash` | Embedding vectors |
| `js_schema_migrations` | `version` | As `rr_schema_migrations` |

The scaffold's `js_reported_jobs` is dropped in migration 1 (no production
data exists). Retention: closed postings and versions pruned after 180 days,
cache after 30, unless the job is tracked.

## 7. Platform changes

The platform is paper-shaped today (report template, run stages, Telegram
wording). Changes, smallest first:

| # | Change | Where | Phase |
| --- | --- | --- | --- |
| P1 | Render items by `item.type`: a `job` card and a `job_update` row next to the existing paper templates | `web/templates/report.html`, `_macros.html` | 1 |
| P2 | Run stages keyed by `(agent_type, operation)` instead of one global table | `web/run_view.py` | 1 |
| P3 | Telegram digest wording per agent type ("jobs", not "papers"); top-3 shows company · location · fit | `telegram.py` | 1 |
| P4 | Enable `job-scout` in Compose (drop the `jobs` profile), mount the model key and optional aggregator keys, add `deploy/configs/job-scout-*.yaml`, bootstrap + schedule | `compose.yaml`, `bootstrap.py` | 1 |
| P5 | **Application tracker**: migration `0006_item_tracking.sql`, service functions, Applications page, status buttons on job cards and in Telegram | new | 3 |
| P6 | Send `tracked` in `operation_input` alongside `feedback` (same pattern as `feedback_context`) | `services/core.py` | 3 |
| P7 | A URL sent to a job bot starts `analyze_posting {url}`; web "Analyze a posting" form (the run API already accepts `operation_input`) | `telegram_worker.py`, `web/routes.py` | 4 |
| P8 | Buttons for `prepare_application` / `interview_prep` on tracked jobs | web + Telegram | 6 |

### Tracker table (P5)

```sql
CREATE TABLE item_tracking (
    item_id     text NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    user_id     uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    service_id  text NOT NULL REFERENCES services(id),
    status      text NOT NULL CHECK (status IN ('interested','preparing','applied',
                  'interviewing','offer','rejected','withdrawn','closed')),
    status_since timestamptz NOT NULL DEFAULT now(),
    deadline_at timestamptz,
    next_action text,
    next_action_at timestamptz,
    note        text,
    updated_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (item_id, user_id)
);
CREATE TABLE item_tracking_events (      -- history, append-only
    id bigserial PRIMARY KEY, item_id text, user_id uuid,
    from_status text, to_status text, at timestamptz NOT NULL DEFAULT now()
);
```

**Decision (recommended): a job-specific status set in the platform for now.**
The alternative is a manifest-declared generic workflow, which is cleaner but has
only one user. Revisit if a second agent needs item workflows. Tracker
changes also write `item_feedback` (Interested/Applied → `saved`, Not for me →
`not_relevant`), so ranking learns from them without a second feedback path.

The agent may set `closed` only through a report (`job_update` with
`service_fields.suggested_status = "closed"`); the platform applies it when the
report is published, and the user can undo it. The agent never writes platform
state directly.

## 8. Configuration (schema 2.0)

Illustrative; field names may change during Phase 1.

```yaml
profile:
  label: "New-grad ML / SWE — Singapore"
  summary: >-
    A paragraph: what you do, what you want next, what you don't want.
    Main ranking signal, like the radar's description.
  resume: |
    Plain-text résumé (written by the import tool; see below).
  target_roles:                 # core: one role each, matched semantically
    - machine learning engineer
    - software engineer, ML infrastructure
  secondary_roles:              # wider, capped in reports
    - research engineer
  seniority: [new_grad, junior]  # intern | new_grad | junior | mid | senior | staff
  employment_types: [full_time]  # full_time | internship | contract | part_time
  earliest_start: 2027-07
  locations:
    - {country: SG}
    - {workplace: remote, countries: [SG, MY]}
  work_authorization:           # used only against explicit statements in postings
    SG: citizen_or_pr           # citizen_or_pr | work_pass_needed
    US: sponsorship_needed
  salary_floor: {amount: 5500, currency: SGD, period: month}   # optional
  dealbreakers: ["commission only", "unpaid"]
  priorities: ["strong mentorship", "ML in production, not demos"]
companies:
  watch:
    - {name: Stripe}                        # ATS resolved automatically
    - {name: Grab, ats: greenhouse, slug: grab}
  avoid: []
sources:
  ats: {enabled: true}                      # boards of watched companies
  mycareersfuture: {enabled: false, queries: []}
  adzuna: {enabled: false, country: sg, queries: []}
  hn_whos_hiring: {enabled: false}
search: {max_postings_per_run: 3000, screen_limit: 60}
ranking: {min_fit: 6, max_items: 10, max_secondary_items: 3}
analysis: {deep_brief: 5, fit_check: true, redact_contact_details: true}
tracking: {deadline_warning_days: 7, follow_up_after_days: 10}
```

Tools, mirroring the radar's `library` importer:

- `python -m agentic_job_scout.resume my-cv.pdf --config … [--write]` extracts
  text from a PDF/DOCX/Markdown résumé, shows a preview, and writes
  `profile.resume`, keeping comments.
- `python -m agentic_job_scout.companies --config … --resolve` tries each
  watched company against known ATS URL patterns, verifies that the board's
  company name matches, previews the result, and `--write` pins `ats`/`slug`.

## 9. Sources

Unverified until Phase 0 probes them. Probing means a live call with the result
written to the README, as the radar did for arXiv and OpenAlex.

| Source | Kind | Why | Notes to verify |
| --- | --- | --- | --- |
| Greenhouse job board API | full_board | Very common; public; can return application **questions** per job | `boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true`, `…/jobs/{id}?questions=true` |
| Lever postings API | full_board | Already implemented | No publication date (known limitation) |
| Ashby job board API | full_board | Common at startups; may include compensation | `api.ashbyhq.com/posting-api/job-board/{name}` |
| SmartRecruiters / Workable | full_board | Larger/older companies | Public posting endpoints |
| MyCareersFuture (SG) | search_window | Singapore government portal, wide SG coverage | Whether a public API exists and its terms |
| Adzuna API | search_window | Aggregator with a free key | Country coverage incl. SG; terms of use |
| HN "Who is hiring" | search_window | Monthly, startup-heavy, unstructured → model extraction | Algolia HN API |
| Company careers page (JSON-LD `JobPosting`) | detail only | Powers `analyze_posting` for arbitrary URLs | robots.txt respected |
| Workday | — | Common at large companies, but endpoints are undocumented | Defer; maybe "best effort" later |
| LinkedIn, Indeed, Glassdoor | **excluded** | Terms of service and login walls | Paste the text into `analyze_posting` instead |

## 10. Model use and budget

Same endpoint and models as the radar (SoCLaaS `deepseek-v4.1-flash`,
`qwen3-embedding`), read from the same environment variables, with
`AGENTIC_JOBS_SCREEN_EFFORT` (default `low`) and `AGENTIC_JOBS_BRIEF_EFFORT`
(default `high`).

Expected volume, to be replaced with measurements: 40 watched companies ×
50–500 open postings ≈ 5k–15k postings on the first run, then about 1–3% new per
day. Hard filters should remove most of them before embedding (to be measured).
At the measured 3–6 embeddings/s, a 15k first run does not fit a one-hour
timeout. So `max_postings_per_run` caps it, the rest are carried to the next
run with a warning, and the embedding cache keeps later runs to minutes.

Per daily run, about: embeddings for new/changed survivors only, 60 screens in
batches of 8 (≈ 8 calls), 5 briefs (5 calls), plus 1 call for résumé facts
when the résumé changes. On-demand operations use 1–4 calls.

## 11. Safety, privacy and trust

- **No actions on your behalf.** No form submission, no email, no logins. Drafts
  are text for you to copy.
- **Personal data.** The résumé and authorisation status are sent to the model
  endpoint. With `analysis.redact_contact_details` (default on), email, phone,
  street address and URLs are stripped from the résumé before any model call.
  Résumé facts are cached only in the agent database. Reports quote résumé
  lines only on authenticated pages. Requires your explicit OK (open question 3).
- **Grounded drafts (F11).** Every sentence of a draft is checked: named
  employers, schools, numbers and technologies must appear in the résumé or the
  posting. Sentences that fail are highlighted "not in your résumé — check",
  never silently kept.
- **Prompt injection.** Posting text is wrapped and marked untrusted, as in the
  radar. Extraction output is schema-validated and quote-verified, so injected
  claims cannot reach the report unverified.
- **Polite collection.** Per-host limits, bounded retries, cached detail
  fetches, robots.txt for generic pages, and no personal data in requests.

## 12. Build plan

Each phase ends with something usable, tests, and README updates
(configuration table, measured behaviour, known limitations), like the radar.

### Phase 0: decisions and probes (½–1 day)
- Answer the open questions (§14).
- Probe each source in §9 with a live call, and record fields, pagination,
  dates, compensation and question availability.
- Take 10 real postings and run a draft extraction prompt to check quality and
  latency on the school endpoint.
- **Exit:** source table filled with verified facts; go/no-go per source.

### Phase 1: real digest (MVP)
- `config.py` (Pydantic, schema 2.0, generated JSON Schema + sync test),
  `normalize.py`, `store.py` (`js_*` + migrations), `sources/greenhouse.py`,
  `sources/ashby.py`, existing Lever, ATS resolver + `companies` tool.
- Filters, embedding rank with lexical fallback, batched screen, report with
  funnel, `on_success` commit, `smoke_local`.
- Platform P1–P4.
- Tests: recorded source fixtures; fake model/embedder pipeline tests; a failed or
  truncated fetch never closes postings; seen marks only after success; unknown
  location kept; item IDs stable across runs.
- **Exit:** daily scheduled run on ~30 companies finishes in < 20 min after
  the first run; second run shows dedup; report and Telegram digest render.

### Phase 2: requirements, fit, how to apply
- `resume` import tool, résumé-facts extraction (cached by hash), deep brief
  (§5.7) with quote verification, Greenhouse application questions.
- Job card shows the requirement checklist, fit summary and how-to-apply box.
- **Eval:** 30 hand-labelled postings: field-level extraction accuracy, false
  "met" rate (the costliest error), dropped-quote rate.
- **Exit:** false "met" ≤ 5% on the eval set; every shown claim has a verified quote.

### Phase 3: tracker and updates
- Platform P5–P6; agent §5.8 (`job_update` items, closure, change summaries,
  deadline and follow-up nudges).
- **Exit:** marking a job Applied, then editing/closing it in a fixture board,
  produces the right update in the next report and Telegram digest.

### Phase 4: paste a link
- `analyze_posting` with ATS URL detection (Greenhouse/Lever/Ashby URLs → API),
  JSON-LD extraction for other career pages, pasted-text mode.
- Platform P7.
- **Exit:** sending a Greenhouse URL, a JSON-LD career page and pasted LinkedIn
  text to the bot each returns a brief in < 2 min.

### Phase 5: broader discovery
- Aggregator sources that passed Phase 0, cross-source dedup (§5.3), and
  "companies you might watch" suggestions (companies with ≥ 2 good-fit postings in
  aggregator results that you don't watch).
- **Exit:** duplicate rate in reports < 5% on a week of runs.

### Phase 6: application and interview prep
- `prepare_application`, `interview_prep`, grounding check (§11), platform P8.
- **Exit:** on 10 drafts, zero unflagged claims absent from the résumé/posting.

### Phase 7: evaluation and tuning
- `evaluate` tool: replay stored snapshots against the profile with jobs you
  marked Interested/Applied held out; report recall at the shortlist and report
  stages, as the radar's `evaluate` does with library papers.
- Tune `min_fit`, `screen_limit` and the filter thresholds from the numbers, and
  write them into "Measured behaviour".

Rough size: Phases 1–3 are the core (about the radar's size, ~4–5k lines incl.
tests). Phases 4–7 are independent and can be reordered by what you miss most.

## 13. Proposed module layout

```
src/agentic_job_scout/
  config.py            Pydantic config + generated schema (2.0)
  operations.py        operation names + input schemas
  service.py           AgentSpec, create_service_app (as radar)
  pipeline.py          collect_and_report orchestration
  ondemand.py          analyze_posting / prepare_application / interview_prep
  sources/             base.py, greenhouse.py, lever.py, ashby.py, smartrecruiters.py,
                       mycareersfuture.py, adzuna.py, hn.py, jsonld.py, resolver.py
  normalize.py         Posting, location/salary/seniority parsing, content hash
  dedup.py             cross-source clustering, canonical IDs
  filters.py           hard filters with reasons
  retrieval.py         embeddings, anchors, rank (lexical fallback)
  screening.py         batched screen, deep brief, caching
  verify.py            quote and résumé-evidence verification, draft grounding
  tracking.py          tracked-job checks and job_update items
  prompts.py           PROMPT_VERSION, untrusted wrapping
  reporting.py         items, sections, funnel, recap
  store.py             js_* tables, migrations, retention
  resume.py            résumé import tool (CLI)
  companies.py         watchlist resolver tool (CLI)
  evaluate.py          replay/recall tool (CLI)
  smoke_local.py       one live run without the platform
```

## 14. Open questions

1. **Target.** Roles, seniority (internship, new grad, experienced?), locations,
   earliest start date, work authorisation per country.
2. **Starting watchlist.** 20–50 companies you'd want to hear from. This drives
   Phase 1 far more than any aggregator.
3. **Résumé and the model endpoint.** OK to send a redacted résumé to the
   SoCLaaS endpoint? Without it, F4 and F11 are off and fit is judged from the
   profile summary only.
4. **Instances.** One profile, or several (e.g. internships vs full-time,
   Singapore vs remote), each with its own bot?
5. **Cadence.** Daily on weekdays (like the radars) or less often?
6. **Tracker scope.** Track only jobs the agent found, or also jobs you add by
   hand (via `analyze_posting`)? The design supports both; the second needs P7
   before P5 is useful.

## 15. Implementation notes (what changed from the proposal)

- **Sources.** Free only. Greenhouse, Lever and Ashby boards from a curated directory
  (`data/companies.json`, 41 companies, probed live) plus `companies.watch`;
  MyCareersFuture and Amazon Jobs searches; Workday career sites. Adzuna (needs a key), HN
  "Who is hiring" and SmartRecruiters are not implemented yet. `sources/url.py` reads ATS URLs through their
  APIs and other pages through schema.org JSON-LD.
- **Broadened searches.** Exact role titles returned few results on
  MyCareersFuture (75 vs 1,351) and Amazon, so search queries also use their
  two-word head ("machine learning"); embeddings and the screen do the narrowing.
  Workday keeps exact queries because its sites rate-limit.
- **Workday descriptions** are fetched only for shortlisted postings; a 404 on the
  detail page closes the posting.
- **Closure** needs two consecutive complete `full_board` reads without the
  posting; failed or truncated reads never close anything.
- **Company names** are normalised for display ("BYTEDANCE PTE. LTD." →
  "ByteDance"), and recruitment agencies are excluded from "companies you might
  watch".
- **Model settings** come from the platform's Connections page through a shared settings
  file (`AGENTIC_MODEL_SETTINGS_FILE`), re-read each run. `quick_effort` drives the
  screen and `thorough_effort` the brief and drafts.
- **Pages.** Job Scout draws its own pages (`src/agentic_job_scout/ui/`): the desk,
  companies, history, profile, the Today tile and the Markdown export. The platform frames
  and cleans them (see `agentic-sdk/docs/ui.md`). This replaced the platform plugin.
  The tracker is platform-owned (`item_tracking`, migration 0006). The queue injects
  `tracked` into `collect_and_report` when the operation schema declares it, as it
  does with `feedback`.

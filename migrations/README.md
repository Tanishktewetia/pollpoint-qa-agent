# Durable persistence integration

Apply `001_durable_queue.sql` OR the identical root `supabase_schema.sql` using
the database owner. Stop the old in-process API scheduler before migrating.
The migration supports the old `survey_accounts` and `run_logs` tables and can
be reapplied. Tables have forced RLS; table access and all new RPCs are granted
only to `service_role` (administrative database owners remain privileged).
Use the Supabase service-role key on the API and worker only.

## Cookies

Set `COOKIE_ENCRYPTION_KEY` to the same Fernet key on API and worker before
storing nonempty cookies. Empty-cookie accounts do not need a key. Generate once:

```sh
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
python -m app.workers.migrate_cookies
python -m app.workers.migrate_cookies --apply
```

The first migration command only reports counts. `--apply` encrypts each legacy
cookie array and atomically clears plaintext only if its original value still
matches and no ciphertext has been installed concurrently. Conflicts are reported
as counts without secrets. Replace conflicting accounts' cookies explicitly.
Backups and WAL can retain historical plaintext; rotate session cookies and follow
the database's secure retention policy. Keep the encryption key backed up securely.
Replacing cookies with `[]` clears both legacy plaintext and ciphertext.

## Worker and health

```sh
python -m app.workers.scheduler
python -m app.workers.health
```

The API only enqueues. Remove all scheduler lifecycle hooks from `main.py`.
Defaults: `worker_poll_seconds=15`, `worker_lease_seconds=900`,
`run_timeout_seconds=600`; lease must exceed timeout by more than 10 seconds.
The heartbeat uses `WORKER_HEARTBEAT_FILE` / `settings.worker_heartbeat_file`,
default `/tmp/survey-worker-heartbeat` (platform temp directory on Windows).
It is refreshed after a successful DB claim cycle, before execution, and after
execution returns. Health expires after run timeout + poll interval + 30 seconds.
Give each worker container its own heartbeat file. Compose can use:

```yaml
healthcheck:
  test: ["CMD", "python", "-m", "app.workers.health"]
  interval: 30s
  timeout: 10s
  retries: 3
  start_period: 30s
```

Daily times use IANA zones: ambiguous DST times choose the later occurrence;
nonexistent times shift forward by the gap. Intervals are elapsed UTC minutes.
Missed checks coalesce to one job. Manual triggers do not shift the schedule.
Concurrent triggers return the existing pending run; one partial unique index
enforces at most one queued/in-progress row per account.

Only a transient account-read preflight is retried, at most three claims. No
pipeline execution is retried. An expired lease becomes `needs_review` even if
the worker had not begun browser work. `needs_review` completion/recovery pauses
the account (`is_active=false`, `next_run_at=null`, internal review flag set).
Check the panel and run audit before explicitly PATCHing `is_active=true` to
resume scheduling, then optionally trigger a run. Triggering an inactive account
returns 409. This prevents a subsequent scheduled check from replaying an
uncertain submission. Editing cookies alone does not resume a paused account.

## Contracts

- `get_account(account_id)` is internal and returns decrypted `cookies` without
  ciphertext. `get_public_account`, `list_accounts`, create/update return masked
  account fields including `has_cookies` and `next_run_at`.
- Worker invokes `run_survey_pipeline(account_id, run_id=None,
  progress_callback=None)`. It owns the run's claim token and final persistence.
- Await `progress_callback(state)` after each answer and BEFORE every Next and
  Submit click. State supplies `run_log: list[dict]`, `questions_answered: int`,
  and `submission_attempted: bool`. Set submission intent before any click that
  can submit. Do not click after callback failure; propagate and close the browser.
- Callback calls `record_run_progress(run_id, lease_token, audit_log,
  questions_answered, submission_attempted=False)`. A stale/expired lease or
  unconfirmed write raises `LeaseLostError`. SQL preserves submission intent
  monotonically and rejects progress regressions. The pipeline must not swallow
  this error and proceed with browser actions.
- Terminal pipeline state has `status` (`success`, `no_survey`, `needs_review`,
  `failed`), `error`, `review_reason`, `questions_answered`, and `run_log`.
  `success` without persisted submission intent is downgraded to `needs_review`.
  `failed`/`no_survey` after persisted submission intent is also downgraded to review.
  Pipeline must confirm site success before reporting it. Exceptions/timeouts
  become review and preserve previously recorded progress.
- POST `/runs/{account_id}/trigger`: 202 with `run_id`, `account_id`, `status`,
  `deduplicated`, `message`, `run`; existing pending runs return the same ID.
- GET `/runs/{run_id}`, GET `/runs/{account_id}/history`, GET `/runs/` return
  masked runs. Lists accept `limit=1..1000` (default 100).
- CRUD `/accounts/` and `/accounts/{id}` uses shared account schemas. Missing
  records: 404; invalid/empty patches: 422; deleting pending accounts: 409;
  database/configuration failures: sanitized 503. Every route requires API auth.

RPCs are `survey_update_account`, `survey_delete_account`, `survey_enqueue_run`,
`survey_enqueue_due_runs`, `survey_claim_run`, `survey_begin_run`,
`survey_record_run_progress`, `survey_finish_run`, `survey_retry_prebrowser`,
`survey_recover_expired_leases`, `survey_migrate_cookies`, plus the schedule helper
`survey_next_run_at`. Run mutations check both run ID and the exact live lease
token. Account/run mutations consistently lock the account first. Recovery and
claims use `SKIP LOCKED`; mutations are atomic single RPC transactions.

## Local verification

```sh
python -m pytest tests/test_scheduler.py tests/test_persistence.py tests/test_api.py -q
node migrations/verify_queue.mjs /path/to/node_modules/@electric-sql/pglite
```

The optional SQL check runs the unchanged migration in a fresh
in-memory PGlite Postgres instance. It verifies legacy upgrade/reapplication,
queue deduplication, claim/lease fencing, retries, progress, review pause/resume,
cookie migration compare-and-swap, role privileges, RLS, and DST calculations.
It makes no Supabase connections. PGlite serializes connections, so this is not
a multi-process Postgres lock-contention stress test; run that in staging before
deployment when multiple workers are planned.

## Per-account survey knowledge base

Apply `002_survey_knowledge_base.sql` after `001_durable_queue.sql` (or the
root `supabase_schema.sql`) with the database owner. It references
`public.survey_accounts(id)` and cascades only when that account is deleted.
Forced RLS and service-role-only grants match the API/worker service-role
architecture; never add the service-role key to the frontend. The API routes
require the existing dashboard API key. Knowledge entries are saved only after
a validated answer is retained by the survey control; random fallback and human
review answers are excluded. The migration has not been applied remotely by
this code change.

## Guarded retry continuation

Apply `003_retry_run_checkpoint.sql` after migrations 001 and 002 using the database owner. It adds a self-reference from a new retry run to its prior run-history row. Retry is allowed only for a `needs_review` run and is initiated explicitly from the dashboard with a confirmation prompt. The retry row is new; the original audit remains untouched. A retry reopens the prior unfinished survey URL when available. If the previous run may have submitted, verify the site before confirming because continuing could duplicate a response. The browser process and account cookies are reloaded; no in-memory browser state is persisted.


## Knowledge-base deduplication and context display

Apply `005_knowledge_dedup_context.sql` after migrations 001–004. It consolidates
only rows with the exact same account and question fingerprint (retaining the
most recently used answer and summing usage), enforces that key with a unique
index, and stores question context so repeated generic stems are distinguishable
in the dashboard. Different contexts remain separate and are not treated as
interchangeable answers.

## Compact run-list reads

Apply `006_compact_run_summaries.sql` after the base schema and preceding
migrations. Repeated UI list requests use `survey_list_run_summaries`, which
returns run metadata and only saved-survey-link / points-balance audit events.
The full audit log (including verbose browser events and LLM prompts) is fetched
only when a user opens a run's activity panel.


## Event-driven worker wakeups

Apply `007_event_driven_worker.sql` after `001_durable_queue.sql`. It adds the
atomic `survey_worker_cycle` RPC (lease recovery, due schedule enqueue, claim,
and next local wake deadline) and publishes account/run changes to
`supabase_realtime`. The worker uses Realtime changes as wakeup hints and keeps
a five-minute fallback for missed events/reconnects. Schedule and lease deadlines
are timed locally from the RPC response. Email workflow settings are cached and
refreshed on account changes; enabled Gmail mailboxes are still checked every
20 seconds because IMAP invitation delivery has no database event source.


## Worker schedule fidelity

Apply `008_worker_cycle_schedule_fidelity.sql` after `007_event_driven_worker.sql`.
It keeps the atomic worker RPC aligned with the prior scheduler behavior: due times
aren't advanced while an account already has a queued/running job, and scheduled
run audit entries are retained. It replaces only `survey_worker_cycle`; no account
rows are rewritten.


## Automatic retry visibility

Apply `010_auto_retry_summaries.sql` after `006_compact_run_summaries.sql`. It
replaces only `survey_list_run_summaries`, so run lists also return the
automatic-retry markers ("retry 2 of 3, starts at ..."). No table changes. The
worker's automatic recovery works without it; lists then show retries without
their attempt number and start time. The desktop launcher applies the same
change from `supabase/migrations/` automatically.

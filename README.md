# PollPoint QA Agent

[![CI](https://github.com/Tanishktewetia/pollpoint-qa-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/Tanishktewetia/pollpoint-qa-agent/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-1.2-1C3C3C?logo=langchain&logoColor=white)
![Playwright](https://img.shields.io/badge/Playwright-headless%20Chromium-2EAD33?logo=playwright&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.141-009688?logo=fastapi&logoColor=white)
![Next.js 16](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white)
![Supabase](https://img.shields.io/badge/PostgreSQL-Supabase-4169E1?logo=postgresql&logoColor=white)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

An event-driven AI agent that tests [PollPoint](https://github.com/Tanishktewetia/PollPoint),
my survey and rewards platform, end to end. Synthetic participants, each with
their own persona, sign in, open assigned surveys in a headless browser,
answer every question, submit, and record how many points the ledger
credited. The agent wakes on a schedule or when an
invitation email arrives, retries what it can recover from, and hands
everything else to a person with a precise reason.

> Runs locally or in Docker. It is a portfolio project and is not deployed.
> Point it only at sites you own or operate, ideally a staging copy with its
> own database. See [Responsible use](#responsible-use).

## Why I built it

PollPoint has branching surveys, required-answer validation enforced in both
the UI and PostgreSQL, attention checks and an append-only points ledger with
idempotent awards. Clicking through every survey by hand after each change was
slow and missed edge cases. This agent takes surveys the way real participants
would, at any time of day, and records everything it saw and did.

What it catches:

- Questions that can't be read: missing labels, duplicate option labels,
  custom widgets with no accessible role.
- Navigation bugs: a Next button that never enables, pages that loop, a
  submit with no confirmation, skip logic that dead-ends.
- Validation drift: answers the site rejects after the UI accepted them.
- Ledger bugs: every run logs the balance before and after each survey, so a
  wrong or duplicate award stands out in the run history.

## Screenshots

| Overview | Run inspector, live |
| --- | --- |
| ![Overview](docs/screenshots/overview.png) | ![Live run activity](docs/screenshots/run-activity.png) |

| Test participants | Run history |
| --- | --- |
| ![Accounts](docs/screenshots/accounts.png) | ![Runs](docs/screenshots/runs.png) |

| Knowledge base | System status |
| --- | --- |
| ![Knowledge base](docs/screenshots/knowledge-base.png) | ![System](docs/screenshots/system.png) |

| Participant settings |
| --- |
| ![Edit account](docs/screenshots/edit-account.png) |

Screenshots use demo data and `example.com` addresses.

## Highlights

- **Agentic workflow:** a LangGraph state machine where an LLM handles only
  the judgement calls and deterministic code handles everything else.
- **Event-driven:** sleeps until a schedule or an incoming email wakes it,
  then works unattended in a headless browser.
- **Reliable:** durable queue, leases, crash recovery, layered retries, and a
  clear handoff to a person when retrying cannot help.
- **Tested:** about 600 tests run a real browser against local fixtures, in CI
  on every push.

## Features

- **Multi-step agent on LangGraph.** Load account → open survey → extract
  question → generate answer → fill → check next → submit, as explicit graph
  nodes with typed state. The model only answers questions; navigation,
  validation and state transitions are deterministic code.
- **Headless browser automation with Playwright.** Native radios,
  checkboxes, selects, text, numbers, dates, ranges and ARIA radio groups.
  Conditional fields are re-read after every answer, and answers that a later
  field clears are restored.
- **Event-driven wake-up.** An IMAP watcher checks a test participant's Gmail
  inbox (and Spam) every 20 seconds. A matching invitation queues a run within
  seconds; otherwise the worker sleeps until the next scheduled check.
- **Personas and a knowledge base.** Each participant has a profile and an
  answer style. Verified answers are saved per account and reused only when
  the question, options and persona all match, which cuts model calls.
- **Self-healing runs.** Retries inside a run (navigation, rejected answers,
  model errors with fallback models) and between runs (a fresh browser
  resumes the saved survey link: 30 s, 2 min, then 8 min later).
- **Human in the loop.** Captchas, rejected logins, unlabeled controls and
  unclear instructions are never retried. They go to **Needs attention** with
  the exact reason and the full step-by-step log.
- **Durable job queue in PostgreSQL.** Atomic claims, leases, one active run
  per account, crash recovery after restarts, and idempotent "Run now".
- **Dashboard.** Next.js 16 and React Query: live run inspector windows, run
  history with filters, per-account knowledge base, schedules and system health.
- **Secure by default.** Cookies and passwords are encrypted with Fernet,
  secrets are write-only through the API, the browser never leaves the
  account's own host, and the dashboard proxies the API server-side so no key
  reaches the browser.

## Architecture

```mermaid
flowchart LR
    subgraph Triggers
        S[Schedule<br/>daily / interval]
        E[Invitation email<br/>IMAP watcher]
        M[Run now /<br/>Continue link]
    end
    S & E & M --> Q[(Postgres job queue<br/>leases + one run per account)]
    Q --> W[Worker supervisor]
    W --> G

    subgraph G[LangGraph pipeline]
        direction LR
        L[load account] --> O[open survey] --> X[extract question]
        X --> A[generate answer] --> F[fill answer] --> N{check next}
        N -->|more questions| X
        N -->|done| U[submit + verify]
    end

    A -. profile / knowledge base / Gemini .-> A
    G --> B[Headless Chromium<br/>Playwright]
    B --> P[PollPoint<br/>staging]
    G --> R{Outcome}
    R -->|recoverable| Q
    R -->|needs a person| H[Needs attention]
    R -->|success| K[Run log + points check]

    D[Next.js dashboard] <--> API[FastAPI] <--> Q
```

| Layer | Technology |
| --- | --- |
| Agent orchestration | LangGraph, typed state, explicit nodes |
| Browser | Playwright (headless Chromium), injected DOM extractor |
| Answering | Gemini via `langchain-google-genai`, JSON output validated against the real options |
| API | FastAPI, Pydantic v2 |
| Queue and storage | PostgreSQL on Supabase (local CLI stack or hosted), SQL migrations and RPCs |
| Dashboard | Next.js 16, React 19, TanStack Query, Tailwind CSS |
| Desktop launcher | Windows tray app that starts Docker, the database, API, worker and UI |
| Tests | pytest with real Chromium against local HTML, Node test runner, SQL smoke test in PGlite |

## How a run works

1. **Wake up.** The worker claims a due job: a schedule tick, an invitation
   email, or a manual run. The claim is atomic, so two workers never take the
   same job.
2. **Sign in.** Saved, encrypted session cookies first, then a password or an
   emailed one-time code read over IMAP.
3. **Find a survey.** The agent opens the dashboard and picks an assigned
   survey, or resumes a saved link from an interrupted run.
4. **Answer page by page.** For each field the answer comes from, in order:
   an explicit attention instruction, the participant's profile, the
   knowledge base, then the model. Every answer is checked against the real
   options before anything is clicked.
5. **Submit and verify.** The agent waits for a confirmation and, when the
   account has a points selector, reads the balance before and after and logs
   how many points the survey earned.
6. **Report.** Every step, answer and its source go into the run log, shown
   live in the dashboard. Recoverable failures are retried automatically;
   anything else is shown under **Needs attention**.

## Getting started

Requirements: Python 3.12+, Node 22+, and Docker for the local Supabase stack.

```bash
git clone https://github.com/Tanishktewetia/pollpoint-qa-agent.git
cd pollpoint-qa-agent
python -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m playwright install chromium
cp .env.example .env
```

Fill in `.env`:

- `GOOGLE_API_KEY`: a Gemini API key.
- `API_KEY`: a long random secret shared by the dashboard and the API.
- `COOKIE_ENCRYPTION_KEY`: a Fernet key, generated with
  `.venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
- `DASHBOARD_PASSWORD`: required when the dashboard runs in Docker.

Then pick one way to run it:

- **Docker Compose** (API, worker, dashboard): `docker compose up --build`, then
  open http://127.0.0.1:3000. Database setup is in [LOCAL_DATABASE.md](LOCAL_DATABASE.md).
- **Windows desktop app**: run `.\install-desktop-shortcut.ps1` once. The
  desktop icon starts Docker, the database, API, worker and the app window;
  closing the window keeps the agent working from the tray.
  See [docs/WINDOWS_DESKTOP.md](docs/WINDOWS_DESKTOP.md).

### Try it without PollPoint

A small practice survey site is included:

```bash
python demo/panel.py   # http://localhost:8080/panel.html
```

Set `ALLOW_PRIVATE_NETWORK=true` for the worker, then add
`http://localhost:8080/panel.html` as an account with the adapter values in
[examples/README.md](examples/README.md).

### Point it at PollPoint

Create a few participant accounts on a PollPoint preview or staging
deployment, then start from [examples/pollpoint-account.json](examples/pollpoint-account.json).
Its selectors come from PollPoint's own markup (the **Take survey** link,
**Next**, **Submit & earn**, and the completion page). Add each participant in
**Accounts → Add account**, give it a persona, and press **Run now**.

## Configuration

| Setting | Default | What it does |
| --- | --- | --- |
| `LLM_MODEL` / `LLM_FALLBACK_MODELS` | `gemini-3-flash-preview` | Model used for answers, and models to fall back to on errors |
| `LLM_MAX_ATTEMPTS` | `3` | Attempts per question before a neutral or random option is chosen and labelled as such |
| `WORKER_CONCURRENCY` | `3` | Accounts run at the same time, each in its own browser |
| `AUTO_RETRY_MAX_ATTEMPTS` | `3` | Retries of a run that stopped for a recoverable reason (`0` disables) |
| `AUTO_RETRY_BASE_SECONDS` | `30` | First retry wait; each further retry waits four times longer |
| `RUN_TIMEOUT_SECONDS` | `1800` | Hard limit for one run |
| `ALLOW_PRIVATE_NETWORK` | `false` | Allow localhost or private-network sites (demo and local staging only) |

Per-account settings (schedule, persona, answer style, sign-in method,
selectors, allowed hosts and limits) are edited in the dashboard.

## Run states

| State | Meaning |
| --- | --- |
| `queued` | Waiting for a worker |
| `in_progress` | A worker holds the lease; watch it live in the run inspector |
| `success` | Confirmation observed and logged |
| `no_survey` | The dashboard reported no assigned survey |
| `needs_review` | Shown as **Needs attention**: a person must look (captcha, rejected login, unsupported control) |
| `failed` | Sign-in or configuration failure before any survey work |

## Tests

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check app main.py tests
cd frontend && npm test && npm run build
```

About 600 Python tests drive a real headless Chromium against local HTML
fixtures (login walls, OTP boxes, iframe churn, conditional fields,
screen-outs). The model and database are faked, so the suite needs no
credentials. An optional SQL smoke test runs the migrations in PGlite:

```bash
npm install --prefix .test-tools --no-audit --no-fund @electric-sql/pglite
node tests/sql_smoke.cjs
```

## Project structure

```
app/
  core/graph.py          LangGraph wiring and state
  nodes/                 one file per graph node
  browser/               Playwright session, DOM extractor, site adapter
  services/              answering, knowledge base, email workflow, OTP, secrets, DB client
  workers/               scheduler, supervisor, health check, cookie migration
  api/routes/            accounts, runs and system endpoints
  desktop/tray.py        Windows launcher
frontend/                Next.js dashboard
supabase/migrations/     schema, queue RPCs and indexes
tests/                   pytest suite (real browser, fake model and DB)
demo/                    practice survey site
deploy/                  Docker Compose and Caddy for an always-on server
```

API: all `/accounts` and `/runs` routes require the `X-API-Key` header.
`GET /health` is liveness, `GET /ready` checks configuration and the database,
and `python -m app.workers.health` checks the worker heartbeat.

## Responsible use

This agent submits answers in a real browser. Use it only on sites you own or
operate, with test accounts and test data: a PollPoint preview or staging
project, or the included demo. Do not point it at third-party survey or
rewards sites. Automated answers break their terms and corrupt their research
data. The agent never solves captchas; it stops and asks a person.

## Roadmap

See [docs/ROADMAP.md](docs/ROADMAP.md).

## License

[MIT](LICENSE)

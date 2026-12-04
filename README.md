<div align="center">

<img src="docs/assets/banner.svg" width="100%" alt="PollPoint QA Agent: synthetic participants take every PollPoint survey end to end, with self-healing retries and human-in-the-loop escalation">

<br>

<a href="https://github.com/Tanishktewetia/pollpoint-qa-agent/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/Tanishktewetia/pollpoint-qa-agent/ci.yml?branch=main&style=flat-square&label=CI&labelColor=0d1322" alt="CI status"></a>
<img src="https://img.shields.io/badge/python-3.12%2B-6384ff?style=flat-square&logo=python&logoColor=white&labelColor=0d1322" alt="Python 3.12+">
<img src="https://img.shields.io/badge/LangGraph-1.2-a78bfa?style=flat-square&labelColor=0d1322" alt="LangGraph 1.2">
<img src="https://img.shields.io/badge/Playwright-headless%20Chromium-2ead33?style=flat-square&logo=playwright&logoColor=white&labelColor=0d1322" alt="Playwright headless Chromium">
<img src="https://img.shields.io/badge/tests-611%20pytest%20%2B%20node-4cc3f0?style=flat-square&labelColor=0d1322" alt="611 pytest tests plus Node tests">
<a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-34d399?style=flat-square&labelColor=0d1322" alt="MIT License"></a>

<a href="#-getting-started"><img src="https://img.shields.io/badge/Docker-Compose%20up-2496ED?style=for-the-badge&logo=docker&logoColor=white" alt="Run with Docker Compose"></a>
<a href="#-getting-started"><img src="https://img.shields.io/badge/Windows-One--click%20desktop%20app-0078D4?style=for-the-badge&logo=windows11&logoColor=white" alt="Windows one-click desktop app"></a>
<a href="#-architecture"><img src="https://img.shields.io/badge/Architecture-How%20it%20works-6384ff?style=for-the-badge&logo=diagramsdotnet&logoColor=white" alt="Architecture"></a>

<sub><a href="https://github.com/Tanishktewetia/PollPoint">PollPoint</a> · <a href="#%EF%B8%8F-screenshots">Screenshots</a> · <a href="#-architecture">Architecture</a> · <a href="#-getting-started">Getting started</a> · <a href="docs/ROADMAP.md">Roadmap</a> · <a href="#%EF%B8%8F-responsible-use">Responsible use</a></sub>

<br>

<img src="docs/assets/screenshots/tour.webp" width="92%" alt="Animated tour of the PollPoint QA Agent dashboard: overview, test participants, run history, live run inspector, participant settings, knowledge base and system status">

</div>

An event-driven AI agent that tests [PollPoint](https://github.com/Tanishktewetia/PollPoint), my survey and rewards platform, end to end. **Synthetic participants**, each with their own persona, sign in, open assigned surveys in a headless browser, answer every question, submit, and record how many points the ledger credited. The agent wakes on a schedule or when an invitation email arrives, retries what it can recover from, and hands everything else to a person with a precise reason.

> [!NOTE]
> Runs locally or in Docker. It is a portfolio project and is not deployed. Point it only at sites you own or operate, ideally a staging copy with its own database. See [Responsible use](#%EF%B8%8F-responsible-use).

<img src="docs/assets/divider.svg" width="100%" alt="">

## 🎯 Why I built it

PollPoint has branching surveys, required-answer validation enforced in both the UI and PostgreSQL, attention checks and an append-only points ledger with idempotent awards. Clicking through every survey by hand after each change was slow and missed edge cases. This agent takes surveys the way real participants would, at any time of day, and records everything it saw and did.

<table>
<tr>
<td width="25%" valign="top">

#### 🏷️ Unreadable questions
Missing labels, duplicate option labels, custom widgets with no accessible role.

</td>
<td width="25%" valign="top">

#### 🧭 Navigation bugs
A Next button that never enables, pages that loop, a submit with no confirmation, skip logic that dead-ends.

</td>
<td width="25%" valign="top">

#### ✅ Validation drift
Answers the site rejects after the UI accepted them.

</td>
<td width="25%" valign="top">

#### 🪙 Ledger bugs
Every run logs the balance before and after each survey, so a wrong or duplicate award stands out.

</td>
</tr>
</table>

<img src="docs/assets/divider.svg" width="100%" alt="">

## ✨ Highlights

<table>
<tr>
<td width="33%" valign="top">

### 🧭 Agentic, not magic
A LangGraph state machine where the LLM handles only the judgement calls. Navigation, validation and state transitions are deterministic code.

</td>
<td width="33%" valign="top">

### 📬 Event-driven
Sleeps until a schedule fires or an invitation email arrives (Inbox and Spam, checked every 20 s), then works unattended in a headless browser.

</td>
<td width="33%" valign="top">

### 🔁 Self-healing
Retries inside a run, then fresh-browser retries at 30 s → 2 min → 8 min that resume the saved survey link. Restarts lose nothing.

</td>
</tr>
<tr>
<td valign="top">

### 🙋 Human in the loop
Captchas, rejected logins, unlabeled controls and unclear instructions are never retried. They go to **Needs attention** with the exact reason and the full log.

</td>
<td valign="top">

### 🗄️ Durable queue
PostgreSQL job queue with atomic claims, leases, one active run per account, crash recovery and an idempotent **Run now**.

</td>
<td valign="top">

### 🔐 Secure by default
Fernet-encrypted cookies and passwords, write-only secrets, a browser that never leaves the account's host, and no API key in the browser.

</td>
</tr>
</table>

<img src="docs/assets/divider.svg" width="100%" alt="">

## 🖼️ Screenshots

<p align="center"><img src="docs/assets/screenshots/overview.png" width="100%" alt="Overview: test participants, runs in progress, success rate, automatic recoveries, items needing attention, recent runs and upcoming checks"></p>
<p align="center"><sub><b>Overview</b>: what is running, what finished, and what needs you</sub></p>

<table>
<tr>
<td width="50%"><img src="docs/assets/screenshots/live-activity.png" alt="Live run inspector streaming each question, its answer and the answer's source"><p align="center"><sub><b>Run inspector</b>, live: every question, answer and source</sub></p></td>
<td width="50%"><img src="docs/assets/screenshots/runs.png" alt="Run history with status, questions answered, points earned and duration"><p align="center"><sub><b>Run history</b> with points credited per survey</sub></p></td>
</tr>
<tr>
<td><img src="docs/assets/screenshots/accounts.png" alt="Test participants with their schedules and latest runs"><p align="center"><sub><b>Test participants</b> and their schedules</sub></p></td>
<td><img src="docs/assets/screenshots/account-settings.png" alt="Participant settings: site, sign-in method, persona, answer style and schedule"><p align="center"><sub><b>Participant settings</b>: sign-in, persona, schedule</sub></p></td>
</tr>
<tr>
<td><img src="docs/assets/screenshots/knowledge-base.png" alt="Per-participant knowledge base of verified answers"><p align="center"><sub><b>Knowledge base</b> of verified, reusable answers</sub></p></td>
<td><img src="docs/assets/screenshots/system.png" alt="System status: API, database and worker health, retry policy and answering model"><p align="center"><sub><b>System</b>: service health and automation policy</sub></p></td>
</tr>
</table>

<sub>Screenshots use demo data and <code>example.com</code> addresses.</sub>

<img src="docs/assets/divider.svg" width="100%" alt="">

## 🏗️ Architecture

<p align="center"><img src="docs/assets/architecture.svg" width="100%" alt="Architecture: schedules, invitation emails, manual runs and automatic retries enqueue runs in Postgres; the FastAPI API serves the Next.js dashboard; a worker claims runs and drives headless Chromium against PollPoint staging through a seven-node LangGraph state machine"></p>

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

### The state machine, node by node

```mermaid
stateDiagram-v2
    direction LR
    [*] --> load_account
    load_account --> open_survey
    open_survey --> extract_question
    extract_question --> generate_answer: field to answer
    generate_answer --> fill_answer
    fill_answer --> extract_question: next field
    extract_question --> check_next: page done
    check_next --> extract_question: next page
    check_next --> submit_survey: ready to submit
    check_next --> open_survey: survey complete
    submit_survey --> open_survey: next survey
    open_survey --> [*]: no survey left
```

Any node can end the run with `success`, `no_survey`, `needs_review` or `failed`. Exceptions carry the name of the node they came from, so the run log shows exactly where a run stopped.

### How a run works

```mermaid
sequenceDiagram
    autonumber
    participant T as ⏰ Trigger
    participant DB as 🗄️ Postgres queue
    participant W as ⚙️ Worker
    participant B as 🌐 Headless Chromium
    participant P as 🧪 PollPoint staging
    participant M as ✨ Gemini
    T->>DB: Schedule tick, invitation email or Run now
    W->>DB: Atomically claim the job
    W->>B: Saved session, else password or emailed code
    B->>P: Open the dashboard, note the points balance
    P-->>B: Assigned survey (or the saved link of an interrupted run)
    loop Every field, page by page
        W->>W: Knowledge base → attention instruction → persona
        opt Nothing matched
            W->>M: Question, real options and persona
            M-->>W: Answer, validated against the options
        end
        W->>B: Fill, then read back to confirm
    end
    B->>P: Submit & earn
    P-->>B: Completion page, new balance
    W->>DB: Outcome, every step, points earned
```

1. **Wake up.** The worker claims a due job: a schedule tick, an invitation email, or a manual run. The claim is atomic, so two workers never take the same job.
2. **Sign in.** Saved, encrypted session cookies first, then a password or an emailed one-time code read over IMAP.
3. **Find a survey.** The agent opens the dashboard and picks an assigned survey, or resumes a saved link from an interrupted run.
4. **Answer page by page.** Each answer comes from, in order, the knowledge base, an explicit attention instruction, the participant's profile, then the model. Every answer is checked against the real options before anything is clicked.
5. **Submit and verify.** The agent waits for a confirmation and, when the account has a points selector, reads the balance before and after and logs how many points the survey earned.
6. **Report.** Every step, answer and its source go into the run log, shown live in the dashboard. Recoverable failures are retried automatically; anything else is shown under **Needs attention**.

<details>
<summary><b>Feature details: browser, personas, wake-up and recovery</b></summary>

<br>

- **Headless browser automation with Playwright.** Native radios, checkboxes, selects, text, numbers, dates, ranges and ARIA radio groups. Conditional fields are re-read after every answer, and answers that a later field clears are restored.
- **Event-driven wake-up.** An IMAP watcher checks a test participant's Gmail inbox (and Spam) every 20 seconds. A matching invitation queues a run within seconds; otherwise the worker sleeps until the next scheduled check.
- **Personas and a knowledge base.** Each participant has a profile and an answer style. Verified answers are saved per account and reused only when the question, options and persona all match, which cuts model calls.
- **Self-healing runs.** Retries inside a run (navigation, rejected answers, model errors with fallback models) and between runs (a fresh browser resumes the saved survey link: 30 s, 2 min, then 8 min later).
- **Dashboard.** Next.js 16 and React Query: live run inspector windows, run history with filters, per-account knowledge base, schedules and system health.

</details>

<img src="docs/assets/divider.svg" width="100%" alt="">

## 🚀 Getting started

Requirements: **Python 3.12+**, **Node 22+**, and **Docker** for the local Supabase stack.

```bash
git clone https://github.com/Tanishktewetia/pollpoint-qa-agent.git
cd pollpoint-qa-agent
python -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m playwright install chromium
cp .env.example .env
```

Fill in `.env`:

| Variable | Purpose |
| --- | --- |
| `GOOGLE_API_KEY` | A Gemini API key |
| `API_KEY` | A long random secret shared by the dashboard and the API |
| `COOKIE_ENCRYPTION_KEY` | A Fernet key (command below) |
| `DASHBOARD_PASSWORD` | Required when the dashboard runs in Docker |

```bash
.venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Then pick one way to run it:

<table>
<tr>
<td width="50%" valign="top">

#### 🐳 Docker Compose
API, worker and dashboard:

```bash
docker compose up --build
```

Open http://127.0.0.1:3000. Database setup is in [LOCAL_DATABASE.md](LOCAL_DATABASE.md).

</td>
<td width="50%" valign="top">

#### 🪟 Windows desktop app
Run once:

```powershell
.\install-desktop-shortcut.ps1
```

The desktop icon starts Docker, the database, API, worker and the app window; closing the window keeps the agent working from the tray. See [docs/WINDOWS_DESKTOP.md](docs/WINDOWS_DESKTOP.md).

</td>
</tr>
</table>

<details>
<summary><b>Try it without PollPoint</b></summary>

<br>

A small practice survey site is included:

```bash
python demo/panel.py   # http://localhost:8080/panel.html
```

Set `ALLOW_PRIVATE_NETWORK=true` for the worker, then add `http://localhost:8080/panel.html` as an account with the adapter values in [examples/README.md](examples/README.md).

</details>

<details>
<summary><b>Point it at PollPoint</b></summary>

<br>

Create a few participant accounts on a PollPoint preview or staging deployment, then start from [examples/pollpoint-account.json](examples/pollpoint-account.json). Its selectors come from PollPoint's own markup (the **Take survey** link, **Next**, **Submit & earn**, and the completion page). Add each participant in **Accounts → Add account**, give it a persona, and press **Run now**.

</details>

## ⚙️ Configuration

| Setting | Default | What it does |
| --- | --- | --- |
| `LLM_MODEL` / `LLM_FALLBACK_MODELS` | `gemini-3-flash-preview` | Model used for answers, and models to fall back to on errors |
| `LLM_MAX_ATTEMPTS` | `3` | Attempts per question before a neutral or random option is chosen and labelled as such |
| `WORKER_CONCURRENCY` | `3` | Accounts run at the same time, each in its own browser |
| `AUTO_RETRY_MAX_ATTEMPTS` | `3` | Retries of a run that stopped for a recoverable reason (`0` disables) |
| `AUTO_RETRY_BASE_SECONDS` | `30` | First retry wait; each further retry waits four times longer |
| `RUN_TIMEOUT_SECONDS` | `1800` | Hard limit for one run |
| `ALLOW_PRIVATE_NETWORK` | `false` | Allow localhost or private-network sites (demo and local staging only) |

Per-account settings (schedule, persona, answer style, sign-in method, selectors, allowed hosts and limits) are edited in the dashboard.

## 📊 Run states

| State | Meaning |
| --- | --- |
| 🔵 `queued` | Waiting for a worker |
| 🟣 `in_progress` | A worker holds the lease; watch it live in the run inspector |
| 🟢 `success` | Confirmation observed and logged |
| ⚪ `no_survey` | The dashboard reported no assigned survey |
| 🟡 `needs_review` | Shown as **Needs attention**: a person must look (captcha, rejected login, unsupported control) |
| 🔴 `failed` | Sign-in or configuration failure before any survey work |

<img src="docs/assets/divider.svg" width="100%" alt="">

## 🧪 Tests

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check app main.py tests
cd frontend && npm test && npm run build
```

611 Python tests drive a real headless Chromium against local HTML fixtures (login walls, OTP boxes, iframe churn, conditional fields, screen-outs). The model and database are faked, so the suite needs no credentials. CI runs ruff, pytest, the frontend tests, type checks and a production build on every push and pull request. An optional SQL smoke test runs the migrations in PGlite:

```bash
npm install --prefix .test-tools --no-audit --no-fund @electric-sql/pglite
node tests/sql_smoke.cjs
```

<details>
<summary><b>Project structure and API</b></summary>

<br>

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

All `/accounts` and `/runs` routes require the `X-API-Key` header. `GET /health` is liveness, `GET /ready` checks configuration and the database, and `python -m app.workers.health` checks the worker heartbeat.

</details>

## ⚖️ Responsible use

This agent submits answers in a real browser. Use it only on sites you own or operate, with test accounts and test data: a PollPoint preview or staging project, or the included demo. Do not point it at third-party survey or rewards sites. Automated answers break their terms and corrupt their research data. The agent never solves captchas; it stops and asks a person.

## 🗺️ Roadmap

What is built and what comes next (a QA report per run, points-ledger checks, alerts, coverage and delivery) is in [docs/ROADMAP.md](docs/ROADMAP.md).

## License

[MIT](LICENSE)

<br>

<p align="center"><img src="frontend/src/app/icon.png" width="56" alt="PollPoint QA Agent logo"></p>
<p align="center"><sub>Built so nobody has to click through every survey after every change.</sub></p>

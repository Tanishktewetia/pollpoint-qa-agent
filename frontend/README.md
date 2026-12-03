# PollPoint QA Agent frontend

The dashboard supports account creation/editing, respondent facts (including typed
extra facts), opinion preferences, daily or interval schedules, site selectors,
cookie replacement, and run history with review reasons and complete audit entries.
The frontend uses Next.js 16.3.5 and React/React DOM 19.3.0, pinned to the stable
versions reported by npm during this upgrade. Use Node.js 22 or later (Docker uses
Node 22). The existing slate/indigo styling is retained. Fonts use locally available Inter
or the system sans-serif font, so the Next build does not download fonts.

## Configuration and local development

Copy `.env.example` to `.env.local`. Set `API_URL` to the backend's HTTP(S)
origin and set `API_KEY` to its API key. No secret uses a `NEXT_PUBLIC_` variable.
The Compose setting `API_URL=http://api:8000` is supported. `BACKEND_URL` is also
accepted as a fallback when `API_URL` is unset; `API_URL` takes precedence.
Remove the previous public API-key setting and rotate any key previously shipped
in a browser bundle.

Install dependencies with `npm ci`, then run `npm run dev -- --hostname 127.0.0.1`.
Open http://127.0.0.1:3000. Only development requests on localhost/loopback may omit
both dashboard credentials. If only one credential is set, access fails closed.
Configure both credentials when accessing development through any other hostname.

Set `DASHBOARD_USERNAME` (without a colon) and `DASHBOARD_PASSWORD` to enable the
browser's Basic authentication prompt. Production always requires both; missing
credentials return HTTP 503. Serve production behind HTTPS since Basic auth must
be protected in transit. Environment values are read on the server at runtime.
The frontend does not receive backend cookies in account responses. On edit,
blank cookies omit that PATCH field; a JSON array replaces cookies; `[]` clears
them. Session values are kept only in the form while editing, never local storage.

A `needs_review` run pauses the account (`is_active=false`, `next_run_at=null`).
Read the review reason and audit, then verify the outcome on the survey site before
retrying. Use Edit to set Active and save; only then can you manually trigger a run.
Reactivating also resumes scheduled checks. Inactive accounts cannot be triggered
from the dashboard.

All browser Axios requests go through `/api/backend`. The server attaches the API
key and forwards only known account and run routes to the configured origin.
Collection routes use `/accounts/` and `/runs/`, matching the FastAPI routers.
Arbitrary paths, query overrides, upstream redirects, and cross-origin mutations
are rejected. Incoming browser authorization/cookies and upstream response headers
are not forwarded. Backend errors are sanitized to avoid echoing submitted secrets.
Account responses are restricted to the public account fields. The API handler and
server layout also check authentication independently of the Next 16 `src/proxy.ts`
request interceptor (the replacement for `middleware.ts`).

## Verification

`npm test` runs offline tests with mocked fetch; no live backend is contacted.
`npm run typecheck` checks types using the installed TypeScript compiler.
Next 16 no longer provides `next lint`; that obsolete script has been removed.
Run `npm run build` once in isolation; do not overlap Next builds in this folder.
After that build, `npm run test:smoke` starts temporary standalone servers and a
mock backend on loopback to verify authentication, page rendering, async route
params, readiness fields, and the Compose `BACKEND_URL` fallback. It stops all of
its servers when finished and makes no requests to the real backend or survey site.
`npm audit --omit=dev` reports known production dependency advisories. Review any
future findings and upgrade deliberately; do not use automatic force fixes.

The advanced site adapter accepts `readiness_selector` (optional, saved as null
when blank) and `settle_ms` (integer, default 1500, range 0–15000). The settle window
allows asynchronously revealed conditional fields to appear after an answer; an
explicit readiness selector lets the site signal when they are ready. Zero
disables the settle window. Editing an older account supplies the default, while
an existing zero or custom value is preserved. The backend browser implements the
waiting behavior; the dashboard configures and validates these settings.

## Docker

From this folder: `docker build -t survey-agent-frontend .`

Run with `docker run --rm -p 3000:3000 --env-file .env.production survey-agent-frontend`.
Prepare `.env.production` with the four settings from `.env.example`; use a backend
hostname reachable inside Docker (for example `http://api:8000` on a shared network),
not the container's loopback address. Runtime secrets must not be build arguments.
The multi-stage image runs Next standalone as a non-root user. Environment files,
local dependencies, and build output are excluded from the Docker build context.
There are currently no public assets to copy. If a `public` folder is added later,
copy it from the builder into the runner as well.

The Docker image and live backend/site integration require separate verification;
the frontend build and mocked tests do not establish deployment readiness.

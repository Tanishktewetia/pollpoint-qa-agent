# Windows desktop launcher

The **PollPoint QA Agent** desktop icon runs the whole product on this PC: the local
database, the FastAPI service, the supervised worker, the interface and the
application window. Nothing else has to be started by hand.

## Install the desktop shortcut

From PowerShell at the project root, after setting up `.venv`, `.env`, and the
frontend dependencies:

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
Set-Location frontend
npm install
Set-Location ..
.\install-desktop-shortcut.ps1
```

## What the launcher does

Start (desktop icon, or `start-project-hidden.ps1`):

1. Clears services left behind by an earlier session, so ports 8000 and 3000 are free.
2. Starts the interface and opens it in its own window, which shows the startup steps.
3. Starts Docker Desktop if the engine is not running and waits for it.
4. Starts the local database with the pinned Supabase CLI (`tools/package.json`)
   and only the services the app uses, then applies new files from `supabase/migrations/`.
5. Starts the API, waits until it reaches the database, and starts the worker.

Tray menu: **Open PollPoint QA Agent** (also a left click), **Restart services**,
**Open logs folder**, **Quit PollPoint QA Agent**.

Quit removes the icon immediately, releases any run in progress so it is
continued on the next start, stops the worker, API, interface and window, and
stops the database. It cannot hang: helper tools have deadlines, and the
launcher exits after 60 seconds whatever happens. The launcher owns a Windows
job object, so ending it from Task Manager also ends every service.

Opening the desktop icon again while the app is running shows the window. If
the previous start failed, it retries the start. If the app is shutting down,
it waits and then starts normally.

The interface runs as a production build. It is rebuilt automatically on the
first start after its source changes. If the API or the interface exits while
the app is running, the launcher starts it again.

Logs are in `.local-logs/`: `tray.log` (launcher), `database.log`,
`api.*.log`, `interface.*.log`, `interface-build.log`. The worker writes
`worker.local.log` in the project root.

The launcher uses the project's `.venv`, the installed Node.js runtime and
`frontend/node_modules`; it is a shortcut to this checkout, not a
self-contained installer. `API_KEY` and `COOKIE_ENCRYPTION_KEY` must be set in
the root `.env` first. The Supabase CLI version is pinned on purpose: every CLI
release expects different multi-gigabyte Docker images, so an unpinned CLI
turns an ordinary start into a long download. To upgrade, change the version
in `tools/package.json` and `SUPABASE_CLI_VERSION` in `app/desktop/tray.py`
together.

## Gmail invitation workflow

Each account card has its own email-invitation monitoring switch and settings
button. Set the sender address the site under test uses for "new survey"
emails and, optionally, an exact subject. Only links that point at the
account's own site (or a host in its allowed-host list) are followed.
Enabling monitoring requires the Gmail address and the
existing Gmail app password, validates IMAP access, and starts monitoring from
the latest Inbox and Spam UIDs so old invitations are not replayed. The worker
checks both folders every 20 seconds and matches the configured sender plus an
optional exact subject. The cursor and sender settings live in the existing
account adapter JSON; no new SQL column is added. If Gmail does not expose a
Spam/Junk folder, Inbox monitoring continues normally.

Each account card also offers **Continue link** to queue a user-supplied survey
URL directly, bypassing saved-link lookup while keeping the normal cookie,
login, survey, and knowledge-base pipeline. A database uniqueness guard allows
at most one queued or in-progress run per account across manual, scheduled, and
email triggers. If a message arrives while the account is busy, its cursor is
not advanced past that invitation, so it can be retried later. After a
successful email-triggered run, the worker sends a completion message to the
monitored Gmail address using the same app password over Gmail SMTP, with the
completion time, duration, question count, and run ID.

Before updating the running app, apply
`migrations/004_manual_links_sender_config_and_run_guard.sql` in Supabase. It
adds a cursor-only RPC and reasserts the one-pending-run-per-account index without adding columns.
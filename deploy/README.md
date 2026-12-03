# Deploy on an always-on Linux server

The prepared stack has three services: a dashboard, an API, and a worker.
Supabase stores the schedules/jobs, profiles and encrypted cookies. Gemini is
called while answering questions; no model runs while waiting for a schedule.

## What you need to choose

Start with a small Linux VPS (Ubuntu LTS, approximately 2 CPU / 4 GB RAM).
One headless Chromium worker can be memory intensive; monitor actual usage.
Any provider offering Docker-compatible VPS hosting is suitable. The server,
Gemini usage and Supabase plan can incur charges. No server has been purchased
or provisioned by this repository.

Point the agent at a PollPoint preview or staging deployment with its own
Supabase project, never at production data. Confirm the target is reachable
from your chosen server.

## Prepare the server

1. Create the VPS in your chosen provider and log in using SSH.
2. Install Docker Engine and the Docker Compose plugin using Docker's official
   Ubuntu instructions. Check `docker --version` and `docker compose version`.
3. Copy the project source to a folder on that server. Exclude `.venv`,
   `frontend/node_modules`, `.next`, `.test-tools`, and local caches. Transfer
   secrets separately and privately. If using Git, never commit `.env`.
4. Copy `.env.example` to `.env`; enter your Gemini key, Supabase project URL and
   **service-role** key, a random API key, and a Fernet encryption key. Set a
   dashboard username and strong password. Apply `chmod 600 .env` on Linux.
5. Back up an existing database and apply `supabase_schema.sql` in Supabase's
   SQL editor. Do this before starting the new worker. Stop any older scheduler.

Generate the Fernet key on your development computer using the README command,
then copy it into the server's private `.env`. API and worker receive the same
file. Save a separate backup of the key.

If upgrading old plaintext cookies, build the API image and migrate them before
starting the worker:

```sh
docker compose build api
docker compose run --rm api python -m app.workers.migrate_cookies
docker compose run --rm api python -m app.workers.migrate_cookies --apply
```

## Start and inspect

From the repository root on the server:

```sh
docker compose up --build -d
docker compose ps
docker compose logs --tail=100 api worker frontend
```

The dashboard binds to server loopback by default, and the API is internal.
Use an SSH tunnel from your laptop to open it privately:

```sh
ssh -L 3000:127.0.0.1:3000 YOUR_USER@YOUR_SERVER_IP
```

Open http://localhost:3000 and enter the dashboard credentials from `.env`.
Closing the tunnel closes your access to the UI, but the server worker continues.

To make the dashboard accessible at your own HTTPS hostname:

1. Point the hostname's DNS record at the server's public IP.
2. Set `DOMAIN=surveys.example.com` in `.env`.
3. Permit inbound TCP 80/443 on the server firewall.
4. Start the HTTPS overlay:

```sh
docker compose -f compose.yml -f deploy/public.compose.yml up --build -d
```

Caddy obtains and renews TLS certificates. Keep the API and database service key
private. Retain the Caddy volumes when updating the stack.

## Make it autonomous

1. Add the panel dashboard URL in the app and paste the valid cookie JSON there.
2. Enter your actual profile and opinion preferences. Profile fields are saved
   per account; only choose fields that describe you.
3. Fill the site adapter selectors using your panel's HTML. Prefer stable IDs
   such as `#assignment`, `#survey-form`, `#next`, `#submit`, and `#success`.
   If your panel loads conditional fields asynchronously, expose a readiness
   marker and set `readiness_selector` to match only after updates finish.
4. Trigger one manual run. Read its audit and verify the submitted response on
   your panel. Test no-assignment and expired-cookie cases too.
5. Set the account active and choose Daily with your local timezone, or Interval
   with `120` minutes for roughly 12 checks/day. The saved next run is visible.
6. Leave the server running. Check history and container health regularly.

When a run needs review, scheduling pauses for that account. Read the reason,
verify whether the website received a submission, fix the profile/session/site
configuration, and reactivate the account. Replacing cookies does not silently
resume an uncertain submission.

## Local demo in Docker

For a trusted local development environment only:

```sh
docker compose -f compose.yml -f deploy/demo.compose.yml up --build -d
```

Set the account URL to `http://demo-panel:8080/panel.html` (the worker's address).
Your own browser can view it at http://localhost:8080/panel.html. This overlay
allows private-network browser requests because the demo is another container.
Do not use that setting for arbitrary untrusted targets.

## Operations and limits

- Exited containers restart automatically; an unhealthy heartbeat alone does
  not trigger a Docker restart. Add provider monitoring for unhealthy services.
- Jobs/schedules survive API or worker restarts in Supabase. Interrupted jobs
  become review items after their lease expires; they are not replayed blindly.
- Keep `WORKER_LEASE_SECONDS` greater than `RUN_TIMEOUT_SECONDS + 10`.
- A worker handles one run at a time. Multiple worker containers can share the
  queue; verify throughput/locking on your real database before scaling.
- Preserve `.env`, the Fernet key, and database backups during upgrades.
- To update, back up, review migrations, then run `docker compose up --build -d`.
- Outbound email/Slack alerts and automatic session renewal are not configured.
- The Dockerfiles are supplied, but container startup remains unverified until
  Docker is available.

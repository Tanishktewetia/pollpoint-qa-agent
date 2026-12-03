# Orchestrator

The orchestrator is the durable worker in `app/workers/scheduler.py`.
It is deterministic orchestration, not a second LLM personality.

It enqueues due accounts, atomically claims a job, reads/decrypts account data,
starts the LangGraph workflow, persists fenced progress and records the terminal
result. API processes only enqueue jobs; they do not start browser tasks.

A job lease is owned by one worker. Safe pre-browser transport failures can be
retried up to three times. Browser execution is never automatically replayed.
Expired leases and uncertain outcomes become `needs_review` and pause the
account until the user verifies the site and reactivates it.

See `migrations/README.md` for SQL contracts.

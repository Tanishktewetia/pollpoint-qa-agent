"""API process. Scheduled work runs in the separate durable worker."""

import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import accounts, runs, system
from app.core.config import settings
from app.services.supabase import client as db


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Local setups (start-local-api.ps1) keep a supervised worker running with the API.
    watchdog = None
    if os.environ.get("WORKER_AUTOSTART", "").lower() == "true" and not system.in_container():
        if system.desired_running():
            try:
                result = await system.start_worker()
                logging.getLogger(__name__).info("Worker autostart: %s", result["message"])
            except Exception:
                logging.getLogger(__name__).exception("Worker autostart failed")
        # Brings the worker back if anything outside the dashboard terminates it.
        watchdog = asyncio.create_task(system.watchdog())
    yield
    if watchdog:
        watchdog.cancel()


app = FastAPI(title="PollPoint QA Agent API", version="2.0.0", lifespan=lifespan)
if settings.cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
        allow_credentials=False,
    )
app.include_router(accounts.router, prefix="/accounts", tags=["Accounts"])
app.include_router(runs.router, prefix="/runs", tags=["Runs"])
app.include_router(system.router, prefix="/system", tags=["System"])


@app.get("/health")
async def health_check():
    return {"status": "ok"}


@app.get("/ready")
async def readiness():
    if not all((settings.api_key, settings.supabase_url, settings.supabase_key)):
        raise HTTPException(status_code=503, detail="Service configuration is incomplete.")
    try:
        async with asyncio.timeout(5):
            client = await db.get_supabase()
            await (
                client.table("survey_accounts")
                .select("id,next_run_at,review_required")
                .limit(1)
                .execute()
            )
    except Exception:
        raise HTTPException(status_code=503, detail="Database is not ready.") from None
    return {"status": "ready"}

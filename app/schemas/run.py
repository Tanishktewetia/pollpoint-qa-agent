import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class RunStatus(StrEnum):
    QUEUED = "queued"
    IN_PROGRESS = "in_progress"
    SUCCESS = "success"
    FAILED = "failed"
    NO_SURVEY = "no_survey"
    NEEDS_REVIEW = "needs_review"


class RunLog(BaseModel):
    id: uuid.UUID
    account_id: uuid.UUID
    status: RunStatus
    questions_answered: int = Field(default=0, ge=0)
    error: str | None = None
    review_reason: str | None = None
    ran_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    audit_log: list[dict[str, Any]] = Field(default_factory=list)
    attempts: int = 0
    retry_of_run_id: uuid.UUID | None = None
    submission_attempted: bool = False


class RunLogCreate(BaseModel):
    account_id: uuid.UUID
    status: RunStatus
    questions_answered: int = 0
    error: str | None = None

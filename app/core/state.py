"""State passed between the explicit LangGraph workflow nodes."""

from typing import Any, TypedDict


class SurveyAgentState(TypedDict, total=False):
    account_id: str
    run_id: str | None
    account: dict
    session: Any
    status: str
    error: str | None
    review_reason: str | None
    # Whether a failed run may be retried automatically in a fresh browser.
    retryable: bool | None
    profile: dict
    answer_policy: dict
    current_question: dict
    current_answer: Any
    answer_source: str
    knowledge_entry_id: str | None
    _random_fallback_pending: bool
    # In-run memoization avoids repeated LLM calls for repeated matrix prompts.
    answer_cache: dict[str, dict]
    answered_ids: list[str]
    answers_on_page: dict
    page_questions: list[dict]
    page_done: bool
    questions_answered: int
    pages_visited: int
    survey_start_page: int
    max_questions: int
    max_pages: int
    run_log: list[dict]
    activity_log: list[dict]
    ready_to_submit: bool
    submission_attempted: bool
    survey_complete: bool
    surveys_completed: int
    # Dashboard points bookkeeping: balance when the run began, balance before
    # the current survey, and how many completions that balance already covers.
    points_run_start: int | None
    points_before_survey: int | None
    points_surveys_counted: int
    # Survey link bookkeeping (see app/services/survey_links.py)
    survey_url: str | None
    saved_survey_url: str | None
    resume_survey_url: str | None
    direct_survey_url: str | None
    manual_link_mode: bool
    manual_link_tried: bool
    saved_link_tried: bool
    # Error recovery state
    _page_errors: str | None
    _next_retries: int
    _last_completed_page_signature: tuple | None
    _identical_page_visits: int
    _frame_rereads: int
    # LangGraph execution metadata used for durable progress/recovery diagnostics.
    graph_steps: int
    last_checkpoint_at: str | None

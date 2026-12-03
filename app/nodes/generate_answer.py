"""LangGraph adapter for profile, account-scoped memory and model answers."""
from __future__ import annotations

import json
import logging

from app.core.run_events import run_event
from app.core.state import SurveyAgentState
from app.services.answering import answer_question, validate_answer
from app.services.knowledge_base import (
    context_fingerprint,
    options_fingerprint,
    question_fingerprint,
)
from app.services.supabase import client as db

logger = logging.getLogger(__name__)

async def generate_answer_node(state: SurveyAgentState) -> SurveyAgentState:
    if state.get("error") or state.get("status") == "needs_review":
        return state
    question = state.get("current_question")
    page_errors = state.get("_page_errors")
    if page_errors and isinstance(question, dict):
        question = dict(question)
        question["text"] = (
            f"{question['text']}\n\n"
            f"[IMPORTANT: A previous answer to this question was rejected by the website. "
            f"The site showed these errors: {page_errors[:300]}. "
            f"Please provide a valid answer that the form will accept. "
            f"For number fields, use only digits (e.g. 35000, not '35,000' or '35000-50000'). "
            f"For dropdowns, pick EXACTLY one of the available options.]"
        )
    if not isinstance(question, dict):
        return {**state, "status": "needs_review", "current_answer": None, "answer_source": None,
                "review_reason": "Current question is missing or invalid."}
    account_id = state.get("account_id")
    profile = state.get("profile", {})
    policy = state.get("answer_policy", {})
    qfp = question_fingerprint(question.get("text", ""), question.get("context_text", ""))
    ofp = options_fingerprint(question.get("options", []))
    cfp = context_fingerprint(profile, policy)
    events = [*state.get("activity_log", []), run_event("Checking saved profile and account knowledge.")]
    cache_key = json.dumps({"text": question.get("text"), "context_text": question.get("context_text"),
        "type": question.get("type"), "options": question.get("options", []),
        "required": question.get("required", False), "profile": profile, "policy": policy},
        sort_keys=True, ensure_ascii=False, default=str)
    cached = state.get("answer_cache", {}).get(cache_key)
    # An exact in-run result avoids both a database read and another model call.
    # Recovery/correction questions may contain transient site errors; do not reuse persistent memory.
    if account_id and not page_errors and not cached:
        try:
            entry = await db.get_knowledge_entry(account_id, qfp)
            if (entry and entry.get("options_fingerprint") == ofp
                    and entry.get("context_fingerprint") == cfp
                    and entry.get("answer_source") in {"profile", "attention", "llm_persona", "llm_plausible", "llm_missing_fact", "llm_autonomous", "llm_correction"}):
                answer = validate_answer(question, entry.get("answer"))
                events.append(run_event("Exact account knowledge match found; verifying the saved answer in the browser.",
                                        kind="success", source="knowledge_base", question_id=question.get("id")))
                return {**state, "current_question": question, "current_answer": answer,
                        "answer_source": "knowledge_base", "knowledge_entry_id": entry["id"],
                        "activity_log": events}
        except Exception as exc:
            logger.warning("Knowledge lookup failed (%s), account=%s", type(exc).__name__, account_id)
            events.append(run_event("Knowledge lookup failed; continuing with normal answer generation.", kind="warning"))
    llm_events = []
    session = state.get("session")

    async def capture_prompt(prompt, attempt):
        if attempt not in (2, 3):
            return
        event = run_event(f"LLM prompt captured for attempt {attempt}.", kind="llm_prompt",
            run_id=state.get("run_id"), question_id=question.get("id"), attempt=attempt, prompt=prompt)
        events.append(event)
        if session:
            await session.checkpoint({**state, "activity_log": events})

    if cached:
        result = {**cached, "answer_source": "cache"}
    else:
        result = await answer_question(question, profile, policy, state.get("run_log", []),
            on_llm_attempt=llm_events.append,
            on_llm_prompt=capture_prompt)
    events.extend(run_event(message, kind="warning" if "refusal" in message or "needs review" in message else "info")
                  for message in llm_events)
    if result.get("llm_attempts_exhausted"):
        options = question.get("options")
        if isinstance(options, list) and options and all(isinstance(option, str) and option.strip() for option in options):
            result = {**result, "current_answer": None, "answer_source": "random_fallback",
                      "_random_fallback_pending": True, "status": "running"}
            events.append(run_event("All configured LLM attempts failed; a random option will be selected and verified.",
                                    kind="warning", source="random_fallback", question_id=question.get("id"),
                                    reason="all_llm_attempts_failed", option_count=len(options)))
        else:
            result = {**result, "status": "needs_review", "current_answer": None, "answer_source": None,
                      "review_reason": "LLM attempts were exhausted and no valid answer options are available.",
                      "_random_fallback_pending": False, "retryable": True}
    if result.get("status") == "needs_review":
        events.append(run_event(result.get("review_reason", "Unknown reason"), kind="warning", source="human_review"))
    elif result.get("current_answer") is not None:
        source = result.get("answer_source", "model")
        events.append(run_event(f"Answer prepared by {source.replace('_', ' ')} and validated against the control options.",
                                kind="success", source=source, question_id=question.get("id")))
    cache = dict(state.get("answer_cache", {}))
    if result.get("current_answer") is not None and result.get("status") != "needs_review":
        cache[cache_key] = {"current_answer": result["current_answer"], "review_reason": None, "status": result.get("status"), "answer_source": result.get("answer_source")}
    # Stream prompt metadata and decisions immediately, before the browser action.
    if session:
        await session.checkpoint({**state, "activity_log": events})
    return {**state, **result, "current_question": question, "answer_cache": cache, "activity_log": events}

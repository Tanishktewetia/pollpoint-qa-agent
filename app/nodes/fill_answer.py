"""Fill answers into the browser form with error recovery and retry."""
import logging
from datetime import UTC, datetime

from app.browser.adapter import FrameChanged, ReviewRequired
from app.core.run_events import run_event
from app.services.answering import answer_question
from app.services.knowledge_base import (
    context_fingerprint,
    options_fingerprint,
    question_fingerprint,
)
from app.services.random_fallback import selectRandomFallbackOption
from app.services.supabase import client as db


def _short(exc):
    lines = str(exc).strip().splitlines()
    return (lines[0] if lines else type(exc).__name__)[:200]

logger = logging.getLogger(__name__)

MAX_FILL_RETRIES = 2
MAX_FRAME_REREADS = 3


async def fill_answer_node(state):
    session = state["session"]
    question, answer = state["current_question"], state["current_answer"]
    source = state.get("answer_source", "model")

    # Track correction attempts per question to prevent infinite loops
    correction_key = f"_corrections:{question['id']}"
    attempts = state.get(correction_key, 0)

    # An input/change listener can submit immediately, so fence the mutation too.
    await session.checkpoint({**state, "submission_attempted": True})
    session.submission_attempted = True

    fallback_result = None
    try:
        if state.get("_random_fallback_pending"):
            fallback_result = await selectRandomFallbackOption(question, session)
            if not fallback_result["success"]:
                raise ReviewRequired("Random fallback selection could not be verified; question requires human review.")
            answer = fallback_result["answer"]
        else:
            await session.fill(question, answer)
    except FrameChanged as exc:
        # Nothing was recorded for this question; extract_question reads the
        # page again and the question is answered in its new frame.
        rereads = state.get("_frame_rereads", 0) + 1
        if rereads > MAX_FRAME_REREADS:
            raise ReviewRequired(
                f"The page kept reloading while answering '{question['text'][:80]}'."
            ) from exc
        return {
            "_frame_rereads": rereads,
            "current_question": {},
            "activity_log": [
                *state.get("activity_log", []),
                run_event("The page reloaded part of the survey; reading the question again.", kind="warning"),
            ],
        }
    except (ReviewRequired, Exception) as fill_exc:
        if source == "random_fallback":
            raise ReviewRequired(f"Random fallback could not be applied safely: {_short(fill_exc)}") from fill_exc
        # Fill failed — try to correct the answer
        if attempts >= MAX_FILL_RETRIES:
            raise ReviewRequired(
                f"Could not fill '{question['text'][:80]}' after {MAX_FILL_RETRIES} correction attempts: {_short(fill_exc)}"
            ) from fill_exc

        # Read any page errors for context
        page_errors = []
        try:
            page_errors = await session.read_page_errors()
        except Exception:
            pass

        error_context = _short(fill_exc)
        if page_errors:
            error_context += " | Site errors: " + "; ".join(page_errors[:3])

        # Ask Gemini for a corrected answer
        events = [
            *state.get("activity_log", []),
            run_event(
                f"Fill error for '{question['text'][:60]}': {_short(fill_exc)[:100]}. Attempting correction.",
                kind="warning",
            ),
        ]

        async def capture_correction_prompt(prompt, attempt):
            if attempt not in (2, 3):
                return
            event = run_event(f"LLM correction prompt captured for attempt {attempt}.",
                kind="llm_prompt", run_id=state.get("run_id"), question_id=question.get("id"),
                attempt=attempt, prompt=prompt)
            events.append(event)
            await session.checkpoint({**state, "activity_log": events})

        correction_result = await _ask_correction(
            question, answer, error_context,
            state.get("profile", {}),
            state.get("answer_policy", {}),
            state.get("run_log", []),
            on_llm_prompt=capture_correction_prompt,
        )

        if correction_result.get("status") == "needs_review" or correction_result.get("current_answer") is None:
            raise ReviewRequired(
                f"Could not correct answer for '{question['text'][:80]}': {error_context}"
            ) from fill_exc

        corrected_answer = correction_result["current_answer"]
        corrected_source = correction_result.get("answer_source", "llm_correction")

        events.append(
            run_event(
                f"Corrected answer: {corrected_answer} (was: {answer})",
                kind="info",
            )
        )

        # Try filling with the corrected answer
        try:
            await session.fill(question, corrected_answer)
            answer = corrected_answer
            source = corrected_source
            events.append(run_event("Corrected answer filled successfully.", kind="success"))
        except FrameChanged:
            return {
                "_frame_rereads": state.get("_frame_rereads", 0) + 1,
                "current_question": {},
                "activity_log": [
                    *events,
                    run_event("The page reloaded part of the survey; reading the question again.", kind="warning"),
                ],
            }
        except (ReviewRequired, Exception) as retry_exc:
            raise ReviewRequired(
                f"Correction also failed for '{question['text'][:80]}': {_short(retry_exc)}"
            ) from retry_exc

        # Update state with correction tracking
        await session.settle()
        event = {
            "question": question["text"],
            "context": question.get("context_text", ""),
            "type": question["type"],
            "answer": answer,
            "source": source,
            "question_id": question.get("id"),
            "corrected": True,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        activity = run_event("Random fallback selected (not verified as correct)." if source == "random_fallback" else "Answer filled and verified in the browser.", kind="warning" if source == "random_fallback" else "success", source=source, question_id=question.get("id"), **({"option_count": fallback_result["option_count"], "selected_index": fallback_result["index"], "selected_index_base": 0, "selected_option": answer, "reason": "all_llm_attempts_failed"} if fallback_result else {}))
        update = {
            "answered_ids": [*state.get("answered_ids", []), question["id"]],
            "answers_on_page": {
                **state.get("answers_on_page", {}),
                question["id"]: {
                    "signature": (question["text"], question["type"], question["options"]),
                    "answer": answer,
                },
            },
            "submission_attempted": True,
            "questions_answered": state.get("questions_answered", 0) + 1,
            "_frame_rereads": 0,
            "run_log": [*state.get("run_log", []), event],
            "activity_log": [*events, activity],
            correction_key: attempts + 1,
        }
        await session.checkpoint({**state, **update})
        await _update_knowledge(state, question, answer, source)
        return update

    # Normal successful fill (no error)
    await session.settle()
    event = {
        "question": question["text"],
        "context": question.get("context_text", ""),
        "type": question["type"],
        "answer": answer,
        "source": source,
        "question_id": question.get("id"),
        **({"selected_index": fallback_result["index"], "selected_index_base": 0,
            "selected_option": answer, "reason": "all_llm_attempts_failed"} if fallback_result else {}),
        "timestamp": datetime.now(UTC).isoformat(),
    }
    activity = run_event("Random fallback selected (not verified as correct)." if source == "random_fallback" else "Answer filled and verified in the browser.", kind="warning" if source == "random_fallback" else "success", source=source, question_id=question.get("id"), **({"option_count": fallback_result["option_count"], "selected_index": fallback_result["index"], "selected_index_base": 0, "selected_option": answer, "reason": "all_llm_attempts_failed"} if fallback_result else {}))
    update = {
        "answered_ids": [*state.get("answered_ids", []), question["id"]],
        "answers_on_page": {
            **state.get("answers_on_page", {}),
            question["id"]: {
                "signature": (question["text"], question["type"], question["options"]),
                "answer": answer,
            },
        },
        "submission_attempted": True,
        "questions_answered": state.get("questions_answered", 0) + 1,
        "_frame_rereads": 0,
        "run_log": [*state.get("run_log", []), event],
        "activity_log": [*state.get("activity_log", []), activity],
    }
    await session.checkpoint({**state, **update})
    await _update_knowledge(state, question, answer, source)
    return update


async def _update_knowledge(state, question, answer, source):
    account_id = state.get("account_id")
    if not account_id:
        return
    if source == "knowledge_base":
        try:
            if not await db.record_knowledge_use(state.get("knowledge_entry_id"), account_id):
                raise RuntimeError("Knowledge use update was not confirmed.")
        except Exception:
            await state["session"].emit("Knowledge usage metadata could not be updated.", kind="warning")
        return
    trusted = {"profile", "attention", "llm_persona", "llm_plausible", "llm_missing_fact", "llm_autonomous", "llm_correction"}
    if source not in trusted:
        return
    try:
        await db.save_knowledge_entry(account_id=account_id,
            question_fingerprint=question_fingerprint(question["text"], question.get("context_text", "")), question_text=question["text"], context_text=question.get("context_text", ""),
            options_fingerprint=options_fingerprint(question.get("options", [])),
            context_fingerprint=context_fingerprint(state.get("profile", {}), state.get("answer_policy", {})),
            answer=answer, answer_source=source)
    except Exception as exc:
        logger.warning("Knowledge save failed (%s), account=%s", type(exc).__name__, account_id)
        await state["session"].emit(
            f"Verified answer was applied but knowledge save failed ({type(exc).__name__}).",
            kind="warning", source="knowledge_base", question_id=question.get("id"))
        return

    # Keep activity reporting outside the persistence handler. If this event's
    # checkpoint fails after the upsert commits, do not claim the save failed.
    await state["session"].emit(
        "Verified answer saved to this account's knowledge base.", kind="success",
        source="knowledge_base", question_id=question.get("id"))


async def _ask_correction(question, failed_answer, error_context, profile, answer_policy, run_log, *, on_llm_prompt=None):
    """Ask the answering service for a corrected answer given an error."""
    # Build a modified question with error context in the text
    correction_question = dict(question)
    original_text = question.get("text", "")
    correction_question["text"] = (
        f"{original_text}\n\n"
        f"[CORRECTION NEEDED: The previous answer '{failed_answer}' was rejected. "
        f"Error: {error_context[:200]}. "
        f"Provide a different, valid answer that the form will accept.]"
    )

    return await answer_question(
        correction_question,
        profile=profile,
        answer_policy=answer_policy,
        run_log=run_log,
        on_llm_prompt=on_llm_prompt,
    )

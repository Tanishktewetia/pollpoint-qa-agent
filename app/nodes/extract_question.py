from app.browser.adapter import ReviewRequired
from app.core.run_events import run_event


async def extract_question_node(state):
    session = state["session"]
    await session.check_access()
    questions = await session.extract()
    unanswered = []
    for question in questions:
        saved = state.get("answers_on_page", {}).get(question["id"])
        signature = (question["text"], question["type"], question["options"])
        if (
            not saved
            or saved["signature"] != signature
            or not await session.matches(question, saved["answer"])
        ):
            unanswered.append(question)
    if not unanswered:
        return {
            "page_done": True,
            "page_questions": questions,
            "current_question": {},
            "activity_log": [
                *state.get("activity_log", []),
                run_event("All fields on this page are answered; checking the next action."),
            ],
        }
    if state.get("questions_answered", 0) >= state["max_questions"]:
        raise ReviewRequired(
            "Question budget reached. Increase the account limit after checking the form.",
            permanent=True,
        )
    question = unanswered[0]
    if not question.get("text"):
        raise ReviewRequired(
            "A field has no readable label. Add labels on the site or refine its adapter."
        )
    if question["type"] == "unsupported":
        raise ReviewRequired("Unsupported field: " + question["text"][:120], permanent=True)
    if len(question["options"]) != len(set(question["options"])):
        raise ReviewRequired(
            "Options have duplicate labels; configure the site with distinct accessible labels.",
            permanent=True,
        )
    return {
        "current_question": question,
        "page_done": False,
        "page_questions": questions,
        "activity_log": [
            *state.get("activity_log", []),
            run_event(
                f"Question detected: {question['text']}",
                kind="question",
                control=question.get("type"),
                option_count=len(question.get("options", [])),
            ),
        ],
    }

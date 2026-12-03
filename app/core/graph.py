"""Explicit routing keeps discovery, answering and submission separate."""

from langgraph.graph import END, StateGraph

from app.core.state import SurveyAgentState
from app.nodes.check_next import check_next_node
from app.nodes.extract_question import extract_question_node
from app.nodes.fill_answer import fill_answer_node
from app.nodes.generate_answer import generate_answer_node
from app.nodes.load_account import load_account_node
from app.nodes.open_survey import open_survey_node
from app.nodes.submit_survey import submit_survey_node

TERMINAL = {"success", "no_survey", "needs_review", "failed"}


def stopped(state):
    return state.get("status") in TERMINAL or bool(state.get("error"))


def build_graph():
    graph = StateGraph(SurveyAgentState)
    nodes = {
        "load_account": load_account_node,
        "open_survey": open_survey_node,
        "extract_question": extract_question_node,
        "generate_answer": generate_answer_node,
        "fill_answer": fill_answer_node,
        "check_next": check_next_node,
        "submit_survey": submit_survey_node,
    }
    for name, fn in nodes.items():
        async def run_node(state, *, _name=name, _fn=fn):
            try:
                return await _fn(state)
            except Exception as exc:
                # Preserve exception class/args for the pipeline's safe classifier,
                # while attaching the exact stage without logging survey contents.
                exc.add_note(f"survey_node:{_name}")
                raise

        graph.add_node(name, run_node)
    graph.set_entry_point("load_account")
    for source, target in [
        ("load_account", "open_survey"),
        ("open_survey", "extract_question"),
        ("generate_answer", "fill_answer"),
        ("fill_answer", "extract_question"),
    ]:
        graph.add_conditional_edges(source, lambda s, t=target: END if stopped(s) else t)
    graph.add_conditional_edges(
        "extract_question",
        lambda s: (
            END if stopped(s) else ("check_next" if s.get("page_done") else "generate_answer")
        ),
    )
    graph.add_conditional_edges(
        "check_next",
        lambda s: (
            END
            if stopped(s)
            else "open_survey"
            if s.get("survey_complete")
            else ("submit_survey" if s.get("ready_to_submit") else "extract_question")
        ),
    )
    # After a confirmed submission, return to the dashboard for the next survey.
    graph.add_conditional_edges("submit_survey", lambda s: END if stopped(s) else "open_survey")
    return graph.compile()

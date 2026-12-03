import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.nodes import generate_answer as generate_module
from app.services.answering import _history, answer_question
from app.services.knowledge_base import (
    context_fingerprint,
    normalize_question,
    options_fingerprint,
    question_fingerprint,
)
from app.services.random_fallback import selectRandomFallbackOption


def test_question_normalization_is_stable_and_preserves_semantics():
    assert normalize_question("  How   are YOU? ") == "how are you"
    assert question_fingerprint("How are you?") == question_fingerprint(" HOW   ARE YOU. ")
    assert question_fingerprint("What do you think?", "For this new product") != question_fingerprint("What do you think?", "For the previous product")
    assert question_fingerprint("Do you have a car?") != question_fingerprint("Do you not have a car?")
    assert question_fingerprint("Income 10,000 INR") != question_fingerprint("Income 100,000 INR")
    assert options_fingerprint(["Yes", "No"]) != options_fingerprint(["No", "Yes"])


def test_answer_history_preserves_context_for_repeated_generic_stems():
    history = _history([
        {"question": "Do you agree or disagree with the following statement?",
         "context": "I enjoy spending time outdoors.", "answer": "Agree"},
        {"question": "Do you agree or disagree with the following statement?",
         "context": "I prefer staying indoors.", "answer": "Disagree"},
    ])
    assert history[0]["question"] == history[1]["question"]
    assert history[0]["context"] != history[1]["context"]
    assert [item["answer"] for item in history] == ["Agree", "Disagree"]


class FakeSession:
    def __init__(self, verified=True, fail=False):
        self.verified, self.fail, self.selected = verified, fail, None
    async def fill(self, question, answer):
        if self.fail:
            raise RuntimeError("click failed")
        self.selected = answer

    async def matches(self, question, answer):
        return self.verified and self.selected == answer


@pytest.mark.asyncio
async def test_random_fallback_selects_only_valid_index():
    session = FakeSession()
    result = await selectRandomFallbackOption({"options": ["A", "B", "C"]}, session, randbelow=lambda n: 1)
    assert result == {"success": True, "index": 1, "option_count": 3, "answer": "B"}
    assert session.selected == "B"


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [[], [" "]])
async def test_random_fallback_empty_or_invalid_options_does_not_select(options):
    session = FakeSession()
    result = await selectRandomFallbackOption({"options": options}, session)
    assert result["success"] is False
    assert session.selected is None


@pytest.mark.asyncio
async def test_random_fallback_failed_or_unverified_selection_is_not_success():
    assert not (await selectRandomFallbackOption({"options": ["A"]}, FakeSession(fail=True), lambda n: 0))["success"]
    assert not (await selectRandomFallbackOption({"options": ["A"]}, FakeSession(verified=False), lambda n: 0))["success"]


@pytest.mark.asyncio
async def test_random_index_out_of_range_is_rejected():
    result = await selectRandomFallbackOption({"options": ["A"]}, FakeSession(), lambda n: n)
    assert result == {"success": False, "reason": "invalid_random_index"}


def test_prompt_capture_contains_actual_attempt_variants_only_from_two_and_three():
    client = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content='{"answer":null}')))
    prompts = []
    result = asyncio.run(answer_question(
        {"id": "q42", "text": "What do you prefer?", "type": "radio", "options": ["A", "B"], "required": True},
        answer_policy={"opinion_mode": "plausible"}, llm=client,
        on_llm_prompt=lambda prompt, attempt: prompts.append((prompt, attempt)),
    ))
    assert result["llm_attempts_exhausted"] is True
    assert len(prompts) == 3
    assert [n for _, n in prompts] == [1, 2, 3]
    assert "Answer as a regular survey respondent" in prompts[1][0]
    assert "Make your best supported choice" in prompts[2][0]
    assert "What do you prefer?" in prompts[1][0]


@pytest.mark.asyncio
async def test_exact_account_knowledge_hit_skips_llm_and_validates_options():
    question = {"id": "q42", "text": "Which do you prefer?", "type": "radio", "options": ["A", "B"], "required": True}
    profile, policy = {"country": "IN"}, {"opinion_mode": "plausible"}
    entry = {"id": "entry-a", "answer": "B", "answer_source": "llm_plausible",
        "options_fingerprint": options_fingerprint(question["options"]),
        "context_fingerprint": context_fingerprint(profile, policy)}
    session = SimpleNamespace(checkpoint=AsyncMock())
    state = {"account_id": "account-a", "current_question": question, "profile": profile,
             "answer_policy": policy, "session": session, "activity_log": [], "answer_cache": {}}
    with patch.object(generate_module.db, "get_knowledge_entry", new=AsyncMock(return_value=entry)), \
         patch.object(generate_module, "answer_question", new=AsyncMock(side_effect=AssertionError("LLM should not run"))):
        result = await generate_module.generate_answer_node(state)
    assert result["current_answer"] == "B"
    assert result["answer_source"] == "knowledge_base"
    assert result["knowledge_entry_id"] == "entry-a"


@pytest.mark.asyncio
async def test_changed_options_invalidate_knowledge_hit():
    question = {"id": "q42", "text": "Which do you prefer?", "type": "radio", "options": ["A", "C"], "required": True}
    profile, policy = {}, {"opinion_mode": "plausible"}
    entry = {"id": "entry-a", "answer": "B", "answer_source": "llm_plausible",
        "options_fingerprint": options_fingerprint(["A", "B"]),
        "context_fingerprint": context_fingerprint(profile, policy)}
    session = SimpleNamespace(checkpoint=AsyncMock())
    state = {"account_id": "account-a", "current_question": question, "profile": profile,
             "answer_policy": policy, "session": session, "activity_log": [], "answer_cache": {}}
    with patch.object(generate_module.db, "get_knowledge_entry", new=AsyncMock(return_value=entry)), \
         patch.object(generate_module, "answer_question", new=AsyncMock(return_value={"current_answer": "C", "answer_source": "llm_plausible"})) as llm:
        result = await generate_module.generate_answer_node(state)
    llm.assert_awaited_once()
    assert result["current_answer"] == "C"
    assert result.get("answer_source") == "llm_plausible"


@pytest.mark.asyncio
async def test_generate_node_logs_only_retry_prompts_with_run_and_question_identity():
    question = {"id": "frame:q7", "text": "Choose?", "type": "radio", "options": ["A", "B"]}
    async def answer(*args, on_llm_prompt=None, **kwargs):
        for attempt in (1, 2, 3):
            await on_llm_prompt(f"actual prompt {attempt}", attempt)
        return {"current_answer": "A", "answer_source": "llm_plausible"}
    state = {"run_id": "run-123", "account_id": "account-1", "current_question": question,
             "profile": {}, "answer_policy": {}, "activity_log": [], "answer_cache": {},
             "session": SimpleNamespace(checkpoint=AsyncMock())}
    with patch.object(generate_module, "answer_question", side_effect=answer):
        result = await generate_module.generate_answer_node(state)
    prompts = [event for event in result["activity_log"] if event["event"] == "llm_prompt"]
    assert [event["attempt"] for event in prompts] == [2, 3]
    assert all(event["run_id"] == "run-123" and event["question_id"] == "frame:q7" for event in prompts)
    assert [event["prompt"] for event in prompts] == ["actual prompt 2", "actual prompt 3"]


@pytest.mark.asyncio
async def test_random_fallback_is_not_armed_without_exhausted_llm_attempts():
    question = {"id": "q", "text": "Choose?", "type": "radio", "options": ["A", "B"]}
    state = {"account_id": "account-1", "current_question": question, "profile": {},
             "answer_policy": {}, "activity_log": [], "answer_cache": {},
             "session": SimpleNamespace(checkpoint=AsyncMock())}
    with patch.object(generate_module.db, "get_knowledge_entry", new=AsyncMock(return_value=None)), \
         patch.object(generate_module, "answer_question", new=AsyncMock(return_value={"status": "needs_review", "review_reason": "policy rejected"})):
        result = await generate_module.generate_answer_node(state)
    assert not result.get("_random_fallback_pending")


@pytest.mark.asyncio
async def test_random_fallback_source_is_never_saved_to_trusted_knowledge():
    state = {"account_id": "acct", "profile": {}, "answer_policy": {},
             "session": SimpleNamespace(emit=AsyncMock())}
    with patch.object(generate_module.db, "save_knowledge_entry", new=AsyncMock()) as save:
        from app.nodes.fill_answer import _update_knowledge
        await _update_knowledge(state, {"text": "Question?", "options": ["A"]}, "A", "random_fallback")
    save.assert_not_awaited()


def test_knowledge_migration_is_account_scoped_compact_and_service_role_only():
    from pathlib import Path
    sql = Path("migrations/002_survey_knowledge_base.sql").read_text(encoding="utf-8-sig").lower()
    assert "references public.survey_accounts(id) on delete cascade" in sql
    assert "unique (account_id, question_fingerprint)" in sql
    assert "enable row level security" in sql and "force row level security" in sql
    assert "to service_role" in sql
    assert "browser_dom" not in sql and "full_prompt" not in sql

@pytest.mark.asyncio
async def test_exhausted_llm_with_no_options_requires_review_without_fabrication():
    state = {"account_id": "acct", "current_question": {"id": "q", "text": "Choose?", "type": "text", "options": []},
             "profile": {}, "answer_policy": {}, "activity_log": [], "answer_cache": {},
             "session": SimpleNamespace(checkpoint=AsyncMock())}
    with patch.object(generate_module.db, "get_knowledge_entry", new=AsyncMock(return_value=None)), \
         patch.object(generate_module, "answer_question", new=AsyncMock(return_value={"status": "needs_review", "llm_attempts_exhausted": True, "llm_attempt_count": 3, "review_reason": "exhausted"})):
        result = await generate_module.generate_answer_node(state)
    assert result["status"] == "needs_review"
    assert result["current_answer"] is None
    assert not result.get("_random_fallback_pending")


@pytest.mark.asyncio
async def test_clear_knowledge_base_deletes_only_the_requested_account(monkeypatch):
    from app.services.supabase import client as db
    class Query:
        def __init__(self):
            self.filters = []
        def delete(self):
            return self
        def select(self, fields):
            return self
        def eq(self, key, value):
            self.filters.append((key, value))
            return self
        async def execute(self):
            return SimpleNamespace(data=[{"id": "entry-a"}])
    query = Query()
    class Client:
        def table(self, name):
            assert name == "survey_knowledge_base"
            return query
    monkeypatch.setattr(db, "get_supabase", AsyncMock(return_value=Client()))
    assert await db.clear_knowledge_base("account-a") == 1
    assert query.filters == [("account_id", "account-a")]


@pytest.mark.asyncio
async def test_knowledge_lookup_filters_by_account_and_fingerprint(monkeypatch):
    from app.services.supabase import client as db

    class Query:
        def __init__(self):
            self.filters = []
        def select(self, fields):
            return self
        def eq(self, key, value):
            self.filters.append((key, value))
            return self
        def limit(self, count):
            return self
        async def execute(self):
            return SimpleNamespace(data=[])
    query = Query()
    class Client:
        def table(self, name):
            assert name == "survey_knowledge_base"
            return query
    monkeypatch.setattr(db, "get_supabase", AsyncMock(return_value=Client()))
    assert await db.get_knowledge_entry("account-a", "f" * 64) is None
    assert query.filters == [("account_id", "account-a"), ("question_fingerprint", "f" * 64)]


@pytest.mark.asyncio
async def test_prompt_persistence_failure_propagates_without_retry():
    class LeaseLostError(RuntimeError):
        pass
    async def broken_capture(prompt, attempt):
        raise LeaseLostError("lease lost")
    client = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content='{"answer":"A"}')))
    with pytest.raises(LeaseLostError):
        await answer_question(
            {"id": "q", "text": "What do you prefer?", "type": "radio", "options": ["A", "B"], "required": True},
            answer_policy={"opinion_mode": "plausible"}, llm=client, on_llm_prompt=broken_capture)
    client.ainvoke.assert_not_awaited()

@pytest.mark.asyncio
async def test_random_fallback_arms_only_after_answer_service_exhaustion():
    question = {"id": "q", "text": "Choose?", "type": "radio", "options": ["A", "B", "C"]}
    state = {"account_id": "acct", "current_question": question, "profile": {},
             "answer_policy": {}, "activity_log": [], "answer_cache": {},
             "session": SimpleNamespace(checkpoint=AsyncMock())}
    with patch.object(generate_module.db, "get_knowledge_entry", new=AsyncMock(return_value=None)), \
         patch.object(generate_module, "answer_question", new=AsyncMock(return_value={"status": "needs_review", "llm_attempts_exhausted": True, "llm_attempt_count": 3, "review_reason": "exhausted"})):
        result = await generate_module.generate_answer_node(state)
    assert result["_random_fallback_pending"] is True
    assert result["answer_source"] == "random_fallback"
    assert result["current_answer"] is None

@pytest.mark.asyncio
async def test_trusted_answer_is_saved_immediately_after_verified_fill_path():
    from app.nodes.fill_answer import _update_knowledge
    session = SimpleNamespace(emit=AsyncMock())
    state = {"account_id": "account-a", "profile": {}, "answer_policy": {}, "session": session}
    question = {"id": "q1", "text": "What do you prefer?", "context_text": "Product X", "options": ["A", "B"]}
    with patch.object(generate_module.db, "save_knowledge_entry", new=AsyncMock(return_value={"id": "entry"})) as save:
        await _update_knowledge(state, question, "A", "llm_plausible")
    save.assert_awaited_once()
    assert save.await_args.kwargs["account_id"] == "account-a"
    assert save.await_args.kwargs["answer"] == "A"
    assert save.await_args.kwargs["context_text"] == "Product X"
    assert save.await_args.kwargs["answer_source"] == "llm_plausible"
    session.emit.assert_awaited_once()


@pytest.mark.asyncio
async def test_knowledge_save_success_is_not_mislabeled_when_activity_checkpoint_fails():
    from app.nodes.fill_answer import _update_knowledge

    state = {
        "account_id": "acct",
        "profile": {},
        "answer_policy": {},
        "session": SimpleNamespace(emit=AsyncMock(side_effect=RuntimeError("progress checkpoint rejected"))),
    }
    question = {"id": "q1", "text": "Question?", "options": ["A", "B"]}

    with patch.object(generate_module.db, "save_knowledge_entry", new=AsyncMock()) as save:
        with pytest.raises(RuntimeError, match="progress checkpoint rejected"):
            await _update_knowledge(state, question, "A", "llm_plausible")

    save.assert_awaited_once()
    assert state["session"].emit.await_count == 1
    assert "saved" in state["session"].emit.await_args.args[0].lower()
    assert "save failed" not in state["session"].emit.await_args.args[0].lower()

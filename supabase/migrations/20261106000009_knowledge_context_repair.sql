-- Safe, non-destructive repair for the account-scoped survey knowledge base.
-- Adds the question-context field and installs the save RPC expected by the API.
-- This intentionally does not deduplicate or delete any existing knowledge rows.
BEGIN;

ALTER TABLE public.survey_knowledge_base
    ADD COLUMN IF NOT EXISTS context_text text NOT NULL DEFAULT '';

-- Remove the older seven-argument signature if migration 005 was only partially applied.
DROP FUNCTION IF EXISTS public.survey_knowledge_save(uuid, text, text, text, text, jsonb, text);

CREATE OR REPLACE FUNCTION public.survey_knowledge_save(
    p_account_id uuid,
    p_question_fingerprint text,
    p_question_text text,
    p_context_text text,
    p_options_fingerprint text,
    p_context_fingerprint text,
    p_answer jsonb,
    p_answer_source text
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = public
AS $$
DECLARE
    saved public.survey_knowledge_base;
BEGIN
    INSERT INTO public.survey_knowledge_base (
        account_id,
        question_fingerprint,
        question_text,
        context_text,
        options_fingerprint,
        context_fingerprint,
        answer,
        answer_source
    )
    VALUES (
        p_account_id,
        p_question_fingerprint,
        p_question_text,
        p_context_text,
        p_options_fingerprint,
        p_context_fingerprint,
        p_answer,
        p_answer_source
    )
    ON CONFLICT (account_id, question_fingerprint) DO UPDATE SET
        question_text = EXCLUDED.question_text,
        context_text = EXCLUDED.context_text,
        options_fingerprint = EXCLUDED.options_fingerprint,
        context_fingerprint = EXCLUDED.context_fingerprint,
        answer = EXCLUDED.answer,
        answer_source = EXCLUDED.answer_source,
        last_used_at = clock_timestamp(),
        usage_count = public.survey_knowledge_base.usage_count + 1
    RETURNING * INTO saved;

    RETURN to_jsonb(saved);
END;
$$;

REVOKE ALL ON FUNCTION public.survey_knowledge_save(uuid, text, text, text, text, text, jsonb, text)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.survey_knowledge_save(uuid, text, text, text, text, text, jsonb, text)
    TO service_role;

COMMIT;

-- Expected result: has_context_text = true, has_expected_save_rpc = true.
SELECT
    EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'survey_knowledge_base'
          AND column_name = 'context_text'
    ) AS has_context_text,
    to_regprocedure('public.survey_knowledge_save(uuid,text,text,text,text,text,jsonb,text)') IS NOT NULL
        AS has_expected_save_rpc;
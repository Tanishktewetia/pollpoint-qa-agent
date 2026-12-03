-- Compact, service-role-only answer memory, isolated by survey account.
BEGIN;
CREATE TABLE IF NOT EXISTS public.survey_knowledge_base (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 account_id uuid NOT NULL REFERENCES public.survey_accounts(id) ON DELETE CASCADE,
 question_fingerprint text NOT NULL CHECK (question_fingerprint ~ '^[0-9a-f]{64}$'),
 question_text text NOT NULL CHECK (char_length(question_text) <= 2000),
 options_fingerprint text NOT NULL CHECK (options_fingerprint ~ '^[0-9a-f]{64}$'),
 context_fingerprint text NOT NULL CHECK (context_fingerprint ~ '^[0-9a-f]{64}$'),
 answer jsonb NOT NULL,
 answer_source text NOT NULL CHECK (answer_source IN ('profile','attention','llm_persona','llm_plausible','llm_missing_fact','llm_autonomous','llm_correction')),
 created_at timestamptz NOT NULL DEFAULT now(), last_used_at timestamptz NOT NULL DEFAULT now(),
 usage_count bigint NOT NULL DEFAULT 1 CHECK (usage_count > 0),
 UNIQUE (account_id, question_fingerprint)
);
CREATE INDEX IF NOT EXISTS idx_survey_knowledge_account_used ON public.survey_knowledge_base(account_id,last_used_at DESC);
ALTER TABLE public.survey_knowledge_base ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.survey_knowledge_base FORCE ROW LEVEL SECURITY;
REVOKE ALL ON public.survey_knowledge_base FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.survey_knowledge_base TO service_role;
CREATE OR REPLACE FUNCTION public.survey_knowledge_touch(p_entry_id uuid,p_account_id uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY INVOKER SET search_path=public AS $$
DECLARE changed integer;
BEGIN
 UPDATE public.survey_knowledge_base SET last_used_at=clock_timestamp(),usage_count=usage_count+1
 WHERE id=p_entry_id AND account_id=p_account_id;
 GET DIAGNOSTICS changed=ROW_COUNT; RETURN changed=1;
END;
$$;
REVOKE ALL ON FUNCTION public.survey_knowledge_touch(uuid,uuid) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.survey_knowledge_touch(uuid,uuid) TO service_role;

CREATE OR REPLACE FUNCTION public.survey_knowledge_save(
 p_account_id uuid,p_question_fingerprint text,p_question_text text,
 p_options_fingerprint text,p_context_fingerprint text,p_answer jsonb,p_answer_source text)
RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path=public AS $$
DECLARE saved public.survey_knowledge_base;
BEGIN
 INSERT INTO public.survey_knowledge_base(account_id,question_fingerprint,question_text,
  options_fingerprint,context_fingerprint,answer,answer_source)
 VALUES(p_account_id,p_question_fingerprint,p_question_text,p_options_fingerprint,
  p_context_fingerprint,p_answer,p_answer_source)
 ON CONFLICT(account_id,question_fingerprint) DO UPDATE SET
  question_text=EXCLUDED.question_text, options_fingerprint=EXCLUDED.options_fingerprint,
  context_fingerprint=EXCLUDED.context_fingerprint, answer=EXCLUDED.answer,
  answer_source=EXCLUDED.answer_source, last_used_at=clock_timestamp(),
  usage_count=survey_knowledge_base.usage_count+1
 RETURNING * INTO saved;
 RETURN to_jsonb(saved);
END;
$$;
REVOKE ALL ON FUNCTION public.survey_knowledge_save(uuid,text,text,text,text,jsonb,text) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.survey_knowledge_save(uuid,text,text,text,text,jsonb,text) TO service_role;

COMMIT;

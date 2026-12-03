-- Repair pre-existing duplicate rows with the same account/question fingerprint,
-- preserve aggregate usage, and expose the context that distinguishes repeated stems.
BEGIN;
ALTER TABLE public.survey_knowledge_base
 ADD COLUMN IF NOT EXISTS context_text text NOT NULL DEFAULT '';

WITH ranked AS (
 SELECT ctid, account_id, question_fingerprint, usage_count,
        row_number() OVER (PARTITION BY account_id,question_fingerprint
                           ORDER BY last_used_at DESC,created_at DESC,id DESC) AS rn,
        sum(usage_count) OVER (PARTITION BY account_id,question_fingerprint) AS total_usage
 FROM public.survey_knowledge_base
), kept AS (
 UPDATE public.survey_knowledge_base kb SET usage_count=ranked.total_usage
 FROM ranked WHERE kb.ctid=ranked.ctid AND ranked.rn=1
 RETURNING kb.ctid
)
DELETE FROM public.survey_knowledge_base kb USING ranked
WHERE kb.ctid=ranked.ctid AND ranked.rn>1;

DO $$
BEGIN
 IF NOT EXISTS (
   SELECT 1 FROM pg_constraint
   WHERE conrelid='public.survey_knowledge_base'::regclass AND contype='u'
     AND pg_get_constraintdef(oid)='UNIQUE (account_id, question_fingerprint)'
 ) AND NOT EXISTS (
   SELECT 1 FROM pg_indexes
   WHERE schemaname='public' AND tablename='survey_knowledge_base'
     AND indexdef ILIKE '%UNIQUE% (account_id, question_fingerprint)%'
 ) THEN
   CREATE UNIQUE INDEX idx_survey_knowledge_account_question
    ON public.survey_knowledge_base(account_id,question_fingerprint);
 END IF;
END;
$$;

DROP FUNCTION IF EXISTS public.survey_knowledge_save(uuid,text,text,text,text,jsonb,text);
CREATE OR REPLACE FUNCTION public.survey_knowledge_save(
 p_account_id uuid,p_question_fingerprint text,p_question_text text,p_context_text text,
 p_options_fingerprint text,p_context_fingerprint text,p_answer jsonb,p_answer_source text)
RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path=public AS $$
DECLARE saved public.survey_knowledge_base;
BEGIN
 INSERT INTO public.survey_knowledge_base(account_id,question_fingerprint,question_text,context_text,
  options_fingerprint,context_fingerprint,answer,answer_source)
 VALUES(p_account_id,p_question_fingerprint,p_question_text,p_context_text,p_options_fingerprint,
  p_context_fingerprint,p_answer,p_answer_source)
 ON CONFLICT(account_id,question_fingerprint) DO UPDATE SET
  question_text=EXCLUDED.question_text, context_text=EXCLUDED.context_text,
  options_fingerprint=EXCLUDED.options_fingerprint,context_fingerprint=EXCLUDED.context_fingerprint,
  answer=EXCLUDED.answer,answer_source=EXCLUDED.answer_source,
  last_used_at=clock_timestamp(),usage_count=survey_knowledge_base.usage_count+1
 RETURNING * INTO saved;
 RETURN to_jsonb(saved);
END;
$$;
REVOKE ALL ON FUNCTION public.survey_knowledge_save(uuid,text,text,text,text,text,jsonb,text) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.survey_knowledge_save(uuid,text,text,text,text,text,jsonb,text) TO service_role;
COMMIT;

-- Automatic retry visibility for run lists.
-- Compact run summaries keep only the audit entries the dashboard needs. Add the
-- automatic-retry markers so lists can show "retry 2 of 3, starts at ..." without
-- loading each run's full activity log. No table or column changes.
CREATE OR REPLACE FUNCTION public.survey_list_run_summaries(
    p_account_id uuid DEFAULT NULL,
    p_limit integer DEFAULT 100
)
RETURNS TABLE (
    id uuid,
    account_id uuid,
    status text,
    questions_answered integer,
    error text,
    review_reason text,
    audit_log jsonb,
    ran_at timestamptz,
    started_at timestamptz,
    finished_at timestamptz,
    attempts integer,
    submission_attempted boolean,
    retry_of_run_id uuid
)
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
    SELECT
        r.id,
        r.account_id,
        r.status,
        r.questions_answered,
        r.error,
        r.review_reason,
        COALESCE((
            SELECT jsonb_agg(item.value ORDER BY item.ordinality)
            FROM jsonb_array_elements(COALESCE(r.audit_log, '[]'::jsonb))
                 WITH ORDINALITY AS item(value, ordinality)
            WHERE item.value ? 'survey_link' OR item.value ? 'points_balance'
               OR item.value ? 'auto_retry' OR item.value ? 'auto_retry_scheduled'
        ), '[]'::jsonb) AS audit_log,
        r.ran_at,
        r.started_at,
        r.finished_at,
        r.attempts,
        r.submission_attempted,
        r.retry_of_run_id
    FROM public.run_logs AS r
    WHERE p_account_id IS NULL OR r.account_id = p_account_id
    ORDER BY r.ran_at DESC
    LIMIT LEAST(GREATEST(COALESCE(p_limit, 100), 1), 1000);
$$;

REVOKE ALL ON FUNCTION public.survey_list_run_summaries(uuid, integer) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.survey_list_run_summaries(uuid, integer) TO service_role;

NOTIFY pgrst, 'reload schema';

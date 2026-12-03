-- Apply this migration in Supabase before running the matching application update.
-- Invitation configuration is stored in the existing adapter JSONB column; no
-- table column is added. The partial unique index from migration 001 is the
-- database-wide one-active-run-per-account fence across all trigger sources.
BEGIN;

-- Keep pausing scheduled checks from cancelling queued manual/email/link runs.
-- In-progress runs are never altered here. Unknown legacy queue records retain
-- the previous behavior and are treated as scheduled unless clearly marked manual.
CREATE OR REPLACE FUNCTION public.survey_update_account(p_account_id uuid, p_patch jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, public AS $$
DECLARE a public.survey_accounts; cfg jsonb; active boolean;
BEGIN
    SELECT * INTO a FROM public.survey_accounts WHERE id = p_account_id FOR UPDATE;
    IF NOT FOUND THEN RETURN NULL; END IF;
    cfg := CASE WHEN p_patch ? 'schedule' THEN
        '{"mode":"daily","timezone":"Asia/Kolkata","hour":9,"minute":0,"interval_minutes":120}'::jsonb || (p_patch->'schedule')
        ELSE a.schedule END;
    active := COALESCE((p_patch->>'is_active')::boolean,a.is_active);
    UPDATE public.survey_accounts SET
        url = COALESCE(p_patch->>'url',a.url), is_active = active,
        review_required = CASE WHEN p_patch->>'is_active' = 'true' THEN false ELSE a.review_required END,
        profile = COALESCE(p_patch->'profile',a.profile),
        answer_policy = COALESCE(p_patch->'answer_policy',a.answer_policy),
        adapter = COALESCE(p_patch->'adapter',a.adapter), schedule = cfg,
        max_questions = COALESCE((p_patch->>'max_questions')::integer,a.max_questions),
        max_pages = COALESCE((p_patch->>'max_pages')::integer,a.max_pages),
        cookies_ciphertext = CASE WHEN p_patch ? 'cookies_ciphertext' THEN p_patch->>'cookies_ciphertext' ELSE a.cookies_ciphertext END,
        cookies = CASE WHEN p_patch ? 'cookies_ciphertext' THEN '[]'::jsonb ELSE a.cookies END,
        has_cookies = CASE WHEN p_patch ? 'cookies_ciphertext' THEN COALESCE((p_patch->>'has_cookies')::boolean,false) ELSE a.has_cookies END,
        next_run_at = CASE WHEN NOT active THEN NULL
            WHEN p_patch ? 'schedule' OR NOT a.is_active OR a.next_run_at IS NULL
            THEN public.survey_next_run_at(cfg,clock_timestamp()) ELSE a.next_run_at END
    WHERE id = p_account_id RETURNING * INTO a;
    IF NOT active THEN
        UPDATE public.run_logs AS r
        SET status = 'failed', error = 'Scheduled check cancelled because scheduled checks were turned off.',
            finished_at = clock_timestamp()
        WHERE r.account_id = p_account_id
          AND r.status = 'queued'
          AND NOT EXISTS (
              SELECT 1
              FROM jsonb_array_elements(
                  CASE WHEN jsonb_typeof(r.audit_log) = 'array' THEN r.audit_log ELSE '[]'::jsonb END
              ) AS entries(item)
              WHERE item->>'trigger' IN ('email','manual_link','manual')
                 OR item->>'message' = 'Manual run triggered'
          );
    END IF;
    RETURN to_jsonb(a) - 'cookies' - 'cookies_ciphertext';
END $$;

-- Cursor writes must not call survey_update_account (which processes the
-- schedule toggle). jsonb_set merges against the currently locked row, avoiding
-- lost updates if mailbox settings are edited while a poll is saving progress.
CREATE OR REPLACE FUNCTION public.survey_update_email_monitor_state(p_account_id uuid, p_state jsonb)
RETURNS void LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, public AS $$
BEGIN
    UPDATE public.survey_accounts
       SET adapter = jsonb_set(COALESCE(adapter, '{}'::jsonb), '{email_monitor_state}', p_state, true)
     WHERE id = p_account_id;
END $$;
REVOKE ALL ON FUNCTION public.survey_update_email_monitor_state(uuid,jsonb) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.survey_update_email_monitor_state(uuid,jsonb) TO service_role;

-- Reassert the already-established invariant for deployments that have only
-- partially applied older queue scripts. This fails safely if duplicate pending
-- rows need operator review rather than silently discarding a run.
CREATE UNIQUE INDEX IF NOT EXISTS survey_one_pending_run
    ON public.run_logs(account_id) WHERE status IN ('queued','in_progress');

COMMIT;

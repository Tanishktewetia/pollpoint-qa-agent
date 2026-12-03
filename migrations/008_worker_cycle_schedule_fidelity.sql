-- Preserve the pre-event worker's scheduling semantics inside one atomic RPC.
BEGIN;

CREATE OR REPLACE FUNCTION public.survey_worker_cycle(p_worker_id text, p_lease_seconds integer DEFAULT 900)
RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, public AS $$
DECLARE
    account uuid;
    due_account public.survey_accounts;
    chosen uuid;
    r public.run_logs;
    t timestamptz := clock_timestamp();
    wake_at timestamptz;
BEGIN
    IF p_lease_seconds NOT BETWEEN 30 AND 86400 THEN RAISE EXCEPTION 'Invalid lease seconds'; END IF;

    -- Recover expired executions conservatively; a potentially submitted run is never replayed.
    FOR account IN
        SELECT a.id FROM public.survey_accounts a JOIN public.run_logs q ON q.account_id = a.id
        WHERE q.status = 'in_progress' AND q.lease_expires_at <= t
        ORDER BY a.id FOR UPDATE OF a SKIP LOCKED
    LOOP
        UPDATE public.run_logs SET status = 'needs_review', finished_at = t,
            review_reason = 'Worker lease expired; submission may have occurred. Verify outcome before a manual retry.',
            lease_token = NULL, lease_expires_at = NULL, worker_id = NULL
        WHERE account_id = account AND status = 'in_progress' AND lease_expires_at <= t;
        IF FOUND THEN
            UPDATE public.survey_accounts SET review_required = true, is_active = false, next_run_at = NULL WHERE id = account;
        END IF;
    END LOOP;

    -- Match the old scheduler semantics: don't advance a due time while the
    -- account already has work, and preserve the scheduled-start audit event.
    FOR due_account IN
        SELECT * FROM public.survey_accounts
        WHERE is_active AND NOT review_required AND next_run_at <= t AND cookies = '[]'::jsonb
        ORDER BY next_run_at,id LIMIT 100 FOR UPDATE SKIP LOCKED
    LOOP
        IF EXISTS (SELECT 1 FROM public.run_logs q WHERE q.account_id = due_account.id
                   AND q.status IN ('queued','in_progress')) THEN
            CONTINUE;
        END IF;
        INSERT INTO public.run_logs(account_id,status,audit_log) VALUES(
            due_account.id, 'queued',
            jsonb_build_array(jsonb_build_object(
                'event','info','message','Scheduled check started','timestamp',t
            ))
        ) ON CONFLICT (account_id) WHERE status IN ('queued','in_progress') DO NOTHING;
        IF FOUND THEN
            UPDATE public.survey_accounts
                SET next_run_at = public.survey_next_run_at(due_account.schedule,t)
                WHERE id = due_account.id AND is_active;
        END IF;
    END LOOP;

    -- Scheduled work requires an enabled account; explicitly manual/email/link jobs may run while paused.
    SELECT q.id INTO chosen FROM public.run_logs q
    JOIN public.survey_accounts a ON a.id = q.account_id
    WHERE q.status = 'queued' AND q.available_at <= clock_timestamp() AND q.attempts < 3
      AND ((a.is_active AND NOT a.review_required) OR EXISTS (
          SELECT 1 FROM jsonb_array_elements(CASE WHEN jsonb_typeof(q.audit_log) = 'array' THEN q.audit_log ELSE '[]'::jsonb END) e
          WHERE e->>'message' = 'Manual run triggered' OR e->>'trigger' IN ('email','manual_link','manual')
      ))
    ORDER BY q.ran_at,q.id LIMIT 1 FOR UPDATE OF a SKIP LOCKED;
    IF FOUND THEN
        UPDATE public.run_logs SET status = 'in_progress', lease_token = gen_random_uuid(),
            lease_expires_at = clock_timestamp() + make_interval(secs => p_lease_seconds),
            worker_id = p_worker_id, attempts = attempts + 1, started_at = clock_timestamp()
        WHERE id = chosen AND status = 'queued' RETURNING * INTO r;
    END IF;

    SELECT min(wake_time) INTO wake_at FROM (
        SELECT next_run_at AS wake_time FROM public.survey_accounts
          WHERE is_active AND NOT review_required AND next_run_at IS NOT NULL
        UNION ALL
        SELECT available_at FROM public.run_logs WHERE status = 'queued' AND available_at IS NOT NULL
        UNION ALL
        SELECT lease_expires_at FROM public.run_logs WHERE status = 'in_progress' AND lease_expires_at IS NOT NULL
    ) pending;
    RETURN jsonb_build_object('run', CASE WHEN r.id IS NULL THEN NULL ELSE to_jsonb(r) END,
        'wake_at', COALESCE(wake_at, clock_timestamp() + interval '5 minutes'));
END $$;

NOTIFY pgrst, 'reload schema';
COMMIT;

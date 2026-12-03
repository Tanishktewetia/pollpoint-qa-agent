-- Atomic worker pass and Realtime publication for queue/config wakeups.
BEGIN;

CREATE OR REPLACE FUNCTION public.survey_worker_cycle(p_worker_id text, p_lease_seconds integer DEFAULT 900)
RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, public AS $$
DECLARE
    account uuid; chosen uuid; r public.run_logs;
    t timestamptz := clock_timestamp();
    wake_at timestamptz;
BEGIN
    IF p_lease_seconds NOT BETWEEN 30 AND 86400 THEN RAISE EXCEPTION 'Invalid lease seconds'; END IF;

    -- Each step remains inside this RPC transaction. Expired executions are never replayed.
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

    PERFORM public.survey_enqueue_due_runs(100);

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

REVOKE ALL ON FUNCTION public.survey_worker_cycle(text,integer) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.survey_worker_cycle(text,integer) TO service_role;

-- Postgres Changes is used only as a wakeup hint; the atomic RPC remains authoritative.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_publication WHERE pubname = 'supabase_realtime') THEN
        IF NOT EXISTS (SELECT 1 FROM pg_publication_tables WHERE pubname='supabase_realtime' AND schemaname='public' AND tablename='run_logs') THEN
            ALTER PUBLICATION supabase_realtime ADD TABLE public.run_logs;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM pg_publication_tables WHERE pubname='supabase_realtime' AND schemaname='public' AND tablename='survey_accounts') THEN
            ALTER PUBLICATION supabase_realtime ADD TABLE public.survey_accounts;
        END IF;
    END IF;
END $$;

NOTIFY pgrst, 'reload schema';
COMMIT;

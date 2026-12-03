-- Link a guarded retry history row to the needs-review run it continues.
-- The retry worker still requires a fresh browser process; it uses the prior
-- run's durable survey-link audit to reopen the last unfinished survey page.
ALTER TABLE public.run_logs
    ADD COLUMN IF NOT EXISTS retry_of_run_id uuid
        REFERENCES public.run_logs(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS run_logs_retry_of_run_id_idx
    ON public.run_logs(retry_of_run_id)
    WHERE retry_of_run_id IS NOT NULL;

-- Keep direct access aligned with existing run_logs service-role-only policy.
REVOKE ALL ON TABLE public.run_logs FROM PUBLIC, anon, authenticated;
GRANT ALL ON TABLE public.run_logs TO service_role;

-- Durable survey queue migration. Apply once (safe to reapply), using a DB owner.
-- Stop old API schedulers first. Then explicitly migrate legacy cookies with
-- python -m app.workers.migrate_cookies --apply. Never run this against a live
-- database without reviewing deployment/backups. All client access is service-role.
BEGIN;
-- gen_random_uuid() is built into PostgreSQL 13+ (including Supabase).
CREATE TABLE IF NOT EXISTS public.survey_accounts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), url text NOT NULL,
    cookies jsonb NOT NULL DEFAULT '[]', is_active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE public.survey_accounts
    ADD COLUMN IF NOT EXISTS cookies_ciphertext text,
    ADD COLUMN IF NOT EXISTS has_cookies boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS profile jsonb NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS answer_policy jsonb NOT NULL DEFAULT '{"opinion_mode":"persona","missing_fact_mode":"plausible","preferences":""}',
    ADD COLUMN IF NOT EXISTS schedule jsonb NOT NULL DEFAULT '{"mode":"daily","timezone":"Asia/Kolkata","hour":9,"minute":0,"interval_minutes":120}',
    ADD COLUMN IF NOT EXISTS adapter jsonb NOT NULL DEFAULT '{"allowed_hosts":[]}',
    ADD COLUMN IF NOT EXISTS max_questions integer NOT NULL DEFAULT 100,
    ADD COLUMN IF NOT EXISTS max_pages integer NOT NULL DEFAULT 30,
    ADD COLUMN IF NOT EXISTS email text,
    ADD COLUMN IF NOT EXISTS password text,
    ADD COLUMN IF NOT EXISTS requires_otp boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS next_run_at timestamptz,
    ADD COLUMN IF NOT EXISTS review_required boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS public.run_logs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    account_id uuid NOT NULL REFERENCES public.survey_accounts(id) ON DELETE CASCADE,
    status text NOT NULL,
    questions_answered integer NOT NULL DEFAULT 0 CHECK (questions_answered >= 0),
    error text, ran_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE public.run_logs
    ADD COLUMN IF NOT EXISTS audit_log jsonb NOT NULL DEFAULT '[]',
    ADD COLUMN IF NOT EXISTS review_reason text,
    ADD COLUMN IF NOT EXISTS started_at timestamptz,
    ADD COLUMN IF NOT EXISTS finished_at timestamptz,
    ADD COLUMN IF NOT EXISTS available_at timestamptz NOT NULL DEFAULT now(),
    ADD COLUMN IF NOT EXISTS lease_token uuid,
    ADD COLUMN IF NOT EXISTS lease_expires_at timestamptz,
    ADD COLUMN IF NOT EXISTS worker_id text,
    ADD COLUMN IF NOT EXISTS attempts integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS execution_started_at timestamptz,
    ADD COLUMN IF NOT EXISTS submission_attempted boolean NOT NULL DEFAULT false;
-- Old installations may have differently named status checks.
DO $$
DECLARE c record;
BEGIN
    FOR c IN SELECT conname FROM pg_constraint
        WHERE conrelid = 'public.run_logs'::regclass AND contype = 'c'
        AND pg_get_constraintdef(oid) ~ '\mstatus\M'
    LOOP
        EXECUTE format('ALTER TABLE public.run_logs DROP CONSTRAINT %I', c.conname);
    END LOOP;
END $$;
ALTER TABLE public.run_logs ADD CONSTRAINT run_logs_status_check
    CHECK (status IN ('queued','in_progress','success','no_survey','needs_review','failed'));
-- Upgrade interrupted old runs and preexisting duplicate pending jobs conservatively.
WITH changed AS (
    UPDATE public.run_logs SET status = 'needs_review', finished_at = now(),
        review_reason = 'Legacy execution has no durable lease; verify outcome before retrying.'
    WHERE status = 'in_progress' AND (lease_token IS NULL OR lease_expires_at IS NULL)
    RETURNING account_id
) UPDATE public.survey_accounts SET review_required = true, is_active = false, next_run_at = NULL
  WHERE id IN (SELECT account_id FROM changed);
WITH ranked AS (
    SELECT id, row_number() OVER (PARTITION BY account_id ORDER BY ran_at,id) AS n
    FROM public.run_logs WHERE status IN ('queued','in_progress')
), changed AS (
    UPDATE public.run_logs SET status = 'needs_review', finished_at = now(),
        lease_token = NULL, lease_expires_at = NULL,
        review_reason = 'Duplicate legacy pending run requires review.'
    WHERE id IN (SELECT id FROM ranked WHERE n > 1) RETURNING account_id
) UPDATE public.survey_accounts SET review_required = true, is_active = false, next_run_at = NULL
  WHERE id IN (SELECT account_id FROM changed);
CREATE UNIQUE INDEX IF NOT EXISTS survey_one_pending_run
    ON public.run_logs(account_id) WHERE status IN ('queued','in_progress');
CREATE INDEX IF NOT EXISTS idx_run_logs_account_id ON public.run_logs(account_id);
CREATE INDEX IF NOT EXISTS idx_run_logs_ran_at ON public.run_logs(ran_at DESC);
CREATE INDEX IF NOT EXISTS survey_queue_ready ON public.run_logs(available_at,ran_at) WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS survey_due_accounts ON public.survey_accounts(next_run_at) WHERE is_active AND NOT review_required;
UPDATE public.survey_accounts SET has_cookies =
    (cookies_ciphertext IS NOT NULL OR COALESCE(cookies,'[]'::jsonb) <> '[]'::jsonb)
    WHERE has_cookies IS DISTINCT FROM
    (cookies_ciphertext IS NOT NULL OR COALESCE(cookies,'[]'::jsonb) <> '[]'::jsonb);
-- NOT VALID permits existing plaintext until explicit migration, but rejects NEW plaintext.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'public.survey_accounts'::regclass
                   AND conname = 'survey_no_new_plaintext_cookies') THEN
        ALTER TABLE public.survey_accounts ADD CONSTRAINT survey_no_new_plaintext_cookies
            CHECK (cookies = '[]'::jsonb) NOT VALID;
    END IF;
END $$;

CREATE OR REPLACE FUNCTION public.survey_next_run_at(p_schedule jsonb, p_after timestamptz)
RETURNS timestamptz LANGUAGE plpgsql STABLE SECURITY INVOKER SET search_path = pg_catalog, public AS $$
DECLARE
    cfg jsonb := '{"mode":"daily","timezone":"Asia/Kolkata","hour":9,"minute":0,"interval_minutes":120}'::jsonb || p_schedule;
    tz text; local_day date; candidate timestamptz; offset_days integer;
BEGIN
    IF cfg->>'mode' = 'interval' THEN
        IF (cfg->>'interval_minutes')::integer NOT BETWEEN 1 AND 525600 THEN
            RAISE EXCEPTION 'Invalid interval_minutes';
        END IF;
        RETURN p_after + make_interval(mins => (cfg->>'interval_minutes')::integer);
    END IF;
    IF cfg->>'mode' <> 'daily' OR (cfg->>'hour')::integer NOT BETWEEN 0 AND 23
        OR (cfg->>'minute')::integer NOT BETWEEN 0 AND 59 THEN
        RAISE EXCEPTION 'Invalid daily schedule';
    END IF;
    tz := cfg->>'timezone';
    local_day := (p_after AT TIME ZONE tz)::date;
    FOR offset_days IN 0..2 LOOP
        -- PostgreSQL chooses standard/later time at a fold and shifts gaps forward.
        candidate := ((local_day + offset_days) + make_time(
            (cfg->>'hour')::integer,(cfg->>'minute')::integer,0)) AT TIME ZONE tz;
        IF candidate > p_after THEN RETURN candidate; END IF;
    END LOOP;
    RAISE EXCEPTION 'Unable to calculate next run';
END $$;
-- Legacy plaintext rows are left unchanged until the explicit encryption migration.
UPDATE public.survey_accounts SET next_run_at = public.survey_next_run_at(schedule,now())
    WHERE is_active AND next_run_at IS NULL AND cookies = '[]'::jsonb;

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
        UPDATE public.run_logs SET status = 'failed', error = 'Account deactivated before execution.',
            finished_at = clock_timestamp() WHERE account_id = p_account_id AND status = 'queued';
    END IF;
    RETURN to_jsonb(a) - 'cookies' - 'cookies_ciphertext';
END $$;

CREATE OR REPLACE FUNCTION public.survey_delete_account(p_account_id uuid)
RETURNS text LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, public AS $$
BEGIN
    PERFORM 1 FROM public.survey_accounts WHERE id = p_account_id FOR UPDATE;
    IF NOT FOUND THEN RETURN 'not_found'; END IF;
    IF EXISTS (SELECT 1 FROM public.run_logs WHERE account_id = p_account_id
               AND status IN ('queued','in_progress')) THEN RETURN 'busy'; END IF;
    DELETE FROM public.survey_accounts WHERE id = p_account_id;
    RETURN 'deleted';
END $$;

CREATE OR REPLACE FUNCTION public.survey_enqueue_run(p_account_id uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, public AS $$
DECLARE a public.survey_accounts; r public.run_logs;
BEGIN
    SELECT * INTO a FROM public.survey_accounts WHERE id = p_account_id FOR UPDATE;
    IF NOT FOUND THEN RETURN jsonb_build_object('outcome','not_found'); END IF;
    IF NOT a.is_active THEN RETURN jsonb_build_object('outcome','inactive'); END IF;
    SELECT * INTO r FROM public.run_logs WHERE account_id = p_account_id AND status IN ('queued','in_progress');
    IF FOUND THEN RETURN jsonb_build_object('outcome','existing','run',to_jsonb(r)); END IF;
    -- A manual trigger explicitly resumes an account paused for review.
    UPDATE public.survey_accounts SET review_required = false WHERE id = p_account_id;
    INSERT INTO public.run_logs(account_id,status) VALUES (p_account_id,'queued') RETURNING * INTO r;
    RETURN jsonb_build_object('outcome','created','run',to_jsonb(r));
END $$;

CREATE OR REPLACE FUNCTION public.survey_enqueue_due_runs(p_limit integer DEFAULT 100)
RETURNS integer LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, public AS $$
DECLARE a public.survey_accounts; total integer := 0; t timestamptz := clock_timestamp();
BEGIN
    FOR a IN SELECT * FROM public.survey_accounts
        WHERE is_active AND NOT review_required AND next_run_at <= t AND cookies = '[]'::jsonb
        ORDER BY next_run_at,id LIMIT LEAST(GREATEST(p_limit,1),1000) FOR UPDATE SKIP LOCKED
    LOOP
        INSERT INTO public.run_logs(account_id,status) VALUES(a.id,'queued')
            ON CONFLICT (account_id) WHERE status IN ('queued','in_progress') DO NOTHING;
        IF FOUND THEN total := total + 1; END IF;
        -- Coalesce a missed check even if another manual/scheduled job is pending.
        UPDATE public.survey_accounts SET next_run_at = public.survey_next_run_at(a.schedule,t) WHERE id = a.id;
    END LOOP;
    RETURN total;
END $$;

CREATE OR REPLACE FUNCTION public.survey_claim_run(p_worker_id text, p_lease_seconds integer DEFAULT 900)
RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, public AS $$
DECLARE chosen uuid; r public.run_logs;
BEGIN
    IF p_lease_seconds NOT BETWEEN 30 AND 86400 THEN RAISE EXCEPTION 'Invalid lease seconds'; END IF;
    SELECT q.id INTO chosen FROM public.run_logs q JOIN public.survey_accounts a ON a.id = q.account_id
        WHERE q.status = 'queued' AND q.available_at <= clock_timestamp() AND q.attempts < 3
            AND a.is_active AND NOT a.review_required
        ORDER BY q.ran_at,q.id LIMIT 1 FOR UPDATE OF a SKIP LOCKED;
    IF NOT FOUND THEN RETURN NULL; END IF;
    UPDATE public.run_logs SET status = 'in_progress', lease_token = gen_random_uuid(),
        lease_expires_at = clock_timestamp() + make_interval(secs => p_lease_seconds),
        worker_id = p_worker_id, attempts = attempts + 1, started_at = clock_timestamp()
        WHERE id = chosen AND status = 'queued' RETURNING * INTO r;
    IF NOT FOUND THEN RETURN NULL; END IF;
    RETURN to_jsonb(r);
END $$;

CREATE OR REPLACE FUNCTION public.survey_begin_run(p_run_id uuid,p_lease_token uuid,p_lease_seconds integer)
RETURNS boolean LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, public AS $$
DECLARE account uuid;
BEGIN
    IF p_lease_seconds NOT BETWEEN 30 AND 86400 THEN RAISE EXCEPTION 'Invalid lease seconds'; END IF;
    SELECT account_id INTO account FROM public.run_logs WHERE id = p_run_id;
    PERFORM 1 FROM public.survey_accounts WHERE id = account FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    UPDATE public.run_logs SET execution_started_at = clock_timestamp(),
        lease_expires_at = clock_timestamp() + make_interval(secs => p_lease_seconds)
        WHERE id = p_run_id AND lease_token = p_lease_token AND status = 'in_progress'
        AND lease_expires_at > clock_timestamp() AND execution_started_at IS NULL;
    RETURN FOUND;
END $$;

CREATE OR REPLACE FUNCTION public.survey_record_run_progress(
    p_run_id uuid,p_lease_token uuid,p_audit_log jsonb,p_questions_answered integer,
    p_submission_attempted boolean DEFAULT false)
RETURNS boolean LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, public AS $$
BEGIN
    IF jsonb_typeof(p_audit_log) <> 'array' OR p_questions_answered < 0 THEN
        RAISE EXCEPTION 'Invalid progress';
    END IF;
    UPDATE public.run_logs SET audit_log = p_audit_log, questions_answered = p_questions_answered,
        submission_attempted = submission_attempted OR p_submission_attempted
        WHERE id = p_run_id AND lease_token = p_lease_token AND status = 'in_progress'
        AND lease_expires_at > clock_timestamp() AND execution_started_at IS NOT NULL
        AND p_questions_answered >= questions_answered
        AND jsonb_array_length(p_audit_log) >= jsonb_array_length(audit_log);
    RETURN FOUND;
END $$;

CREATE OR REPLACE FUNCTION public.survey_finish_run(
    p_run_id uuid,p_lease_token uuid,p_status text,p_questions_answered integer DEFAULT 0,
    p_error text DEFAULT NULL,p_review_reason text DEFAULT NULL,p_audit_log jsonb DEFAULT '[]')
RETURNS boolean LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, public AS $$
DECLARE account uuid; r public.run_logs; terminal text := p_status; reason text := p_review_reason;
BEGIN
    IF p_status NOT IN ('success','no_survey','needs_review','failed')
        OR p_questions_answered < 0 OR jsonb_typeof(p_audit_log) <> 'array' THEN
        RAISE EXCEPTION 'Invalid terminal result';
    END IF;
    SELECT account_id INTO account FROM public.run_logs WHERE id = p_run_id;
    -- All multi-row mutations lock account before run to avoid lock inversion.
    PERFORM 1 FROM public.survey_accounts WHERE id = account FOR UPDATE;
    SELECT * INTO r FROM public.run_logs WHERE id = p_run_id FOR UPDATE;
    IF NOT FOUND OR r.status <> 'in_progress' OR r.lease_token IS DISTINCT FROM p_lease_token
        OR r.lease_expires_at IS NULL OR r.lease_expires_at <= clock_timestamp() THEN RETURN false; END IF;
    IF p_status = 'success' AND NOT r.submission_attempted THEN
        terminal := 'needs_review'; reason := 'Success was reported without persisted submission intent; verify outcome.';
    END IF;
    IF r.submission_attempted AND p_status IN ('failed','no_survey') THEN
        terminal := 'needs_review'; reason := 'Submission intent was persisted but success is unconfirmed; verify outcome.';
    END IF;
    UPDATE public.run_logs SET status = terminal,
        questions_answered = GREATEST(r.questions_answered,p_questions_answered),
        audit_log = CASE WHEN jsonb_array_length(p_audit_log) >= jsonb_array_length(r.audit_log)
                        THEN p_audit_log ELSE r.audit_log END,
        error = p_error, review_reason = reason, finished_at = clock_timestamp(),
        lease_token = NULL, lease_expires_at = NULL, worker_id = NULL WHERE id = p_run_id;
    IF terminal = 'needs_review' THEN
        UPDATE public.survey_accounts SET review_required = true, is_active = false, next_run_at = NULL WHERE id = account;
    END IF;
    RETURN true;
END $$;

CREATE OR REPLACE FUNCTION public.survey_retry_prebrowser(
    p_run_id uuid,p_lease_token uuid,p_delay_seconds integer DEFAULT 15)
RETURNS boolean LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, public AS $$
BEGIN
    UPDATE public.run_logs SET status = CASE WHEN attempts >= 3 THEN 'failed' ELSE 'queued' END,
        error = CASE WHEN attempts >= 3 THEN 'Account preflight failed after three safe attempts.' ELSE NULL END,
        finished_at = CASE WHEN attempts >= 3 THEN clock_timestamp() ELSE NULL END,
        available_at = clock_timestamp() + make_interval(secs => LEAST(GREATEST(p_delay_seconds,1),300)),
        lease_token = NULL, lease_expires_at = NULL, worker_id = NULL
        WHERE id = p_run_id AND lease_token = p_lease_token AND status = 'in_progress'
        AND lease_expires_at > clock_timestamp() AND execution_started_at IS NULL AND NOT submission_attempted;
    RETURN FOUND;
END $$;

CREATE OR REPLACE FUNCTION public.survey_recover_expired_leases()
RETURNS integer LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, public AS $$
DECLARE account uuid; total integer := 0;
BEGIN
    FOR account IN SELECT a.id FROM public.survey_accounts a JOIN public.run_logs r ON r.account_id = a.id
        WHERE r.status = 'in_progress' AND r.lease_expires_at <= clock_timestamp()
        ORDER BY a.id FOR UPDATE OF a SKIP LOCKED
    LOOP
        UPDATE public.run_logs SET status = 'needs_review', finished_at = clock_timestamp(),
            review_reason = 'Worker lease expired; submission may have occurred. Verify outcome before a manual retry.',
            lease_token = NULL, lease_expires_at = NULL, worker_id = NULL
            WHERE account_id = account AND status = 'in_progress' AND lease_expires_at <= clock_timestamp();
        IF FOUND THEN
            UPDATE public.survey_accounts SET review_required = true, is_active = false, next_run_at = NULL WHERE id = account;
            total := total + 1;
        END IF;
    END LOOP;
    RETURN total;
END $$;

CREATE OR REPLACE FUNCTION public.survey_migrate_cookies(
    p_account_id uuid,p_expected_cookies jsonb,p_ciphertext text)
RETURNS boolean LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, public AS $$
BEGIN
    IF p_ciphertext IS NULL OR length(p_ciphertext) < 40 OR jsonb_typeof(p_expected_cookies) <> 'array'
        OR p_expected_cookies = '[]'::jsonb THEN RAISE EXCEPTION 'Invalid cookie migration'; END IF;
    UPDATE public.survey_accounts SET cookies_ciphertext = p_ciphertext, cookies = '[]'::jsonb,
        has_cookies = true, next_run_at = CASE WHEN is_active AND next_run_at IS NULL
            THEN public.survey_next_run_at(schedule,clock_timestamp()) ELSE next_run_at END
        WHERE id = p_account_id AND cookies = p_expected_cookies AND cookies_ciphertext IS NULL;
    RETURN FOUND;
END $$;

-- Drop old permissive policies as well as revoking table privileges.
DO $$ DECLARE p record; f record; BEGIN
    FOR p IN SELECT tablename,policyname FROM pg_policies WHERE schemaname = 'public'
        AND tablename IN ('survey_accounts','run_logs')
    LOOP EXECUTE format('DROP POLICY %I ON public.%I',p.policyname,p.tablename); END LOOP;
    FOR f IN SELECT oid::regprocedure AS signature FROM pg_proc
        WHERE pronamespace = 'public'::regnamespace AND proname IN (
            'survey_next_run_at','survey_update_account','survey_delete_account','survey_enqueue_run',
            'survey_enqueue_due_runs','survey_claim_run','survey_begin_run','survey_record_run_progress',
            'survey_finish_run','survey_retry_prebrowser','survey_recover_expired_leases','survey_migrate_cookies')
    LOOP
        EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC, anon, authenticated',f.signature);
        EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO service_role',f.signature);
    END LOOP;
END $$;
ALTER TABLE public.survey_accounts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.survey_accounts FORCE ROW LEVEL SECURITY;
ALTER TABLE public.run_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.run_logs FORCE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.survey_accounts,public.run_logs FROM PUBLIC,anon,authenticated;
GRANT ALL ON TABLE public.survey_accounts,public.run_logs TO service_role;
NOTIFY pgrst, 'reload schema';
COMMIT;

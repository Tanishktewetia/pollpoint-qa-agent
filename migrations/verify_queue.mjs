// Local SQL regression check, no network or external database.
// node migrations/verify_queue.mjs /path/to/node_modules/@electric-sql/pglite
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const packageDir = resolve(process.argv[2]);
const { PGlite } = await import(pathToFileURL(resolve(packageDir, 'dist/index.js')));
const database = new PGlite();
const migration = await readFile(new URL('./001_durable_queue.sql', import.meta.url), 'utf8');
const workerMigration = await readFile(new URL('./007_event_driven_worker.sql', import.meta.url), 'utf8');
const scheduleMigration = await readFile(new URL('./008_worker_cycle_schedule_fidelity.sql', import.meta.url), 'utf8');
let checks = 0;
function eq(actual, expected) { assert.deepEqual(actual, expected); checks++; }
async function scalar(sql, params = []) { return Object.values((await database.query(sql, params)).rows[0])[0]; }
async function rpc(name, args = []) {
  return scalar(`select public.${name}(${args.map((_, i) => '$' + (i + 1)).join(',')})`, args);
}
try {
  await database.exec(`CREATE ROLE anon; CREATE ROLE authenticated; CREATE ROLE service_role BYPASSRLS;
    CREATE TABLE public.survey_accounts(id uuid PRIMARY KEY DEFAULT gen_random_uuid(),url text NOT NULL,
      cookies jsonb NOT NULL DEFAULT '[]',is_active boolean NOT NULL DEFAULT true,created_at timestamptz NOT NULL DEFAULT now());
    CREATE TABLE public.run_logs(id uuid PRIMARY KEY DEFAULT gen_random_uuid(),account_id uuid REFERENCES survey_accounts(id) ON DELETE CASCADE,
      status text NOT NULL CHECK(status IN ('in_progress','success','no_survey','failed')),
      questions_answered integer NOT NULL DEFAULT 0,error text,ran_at timestamptz NOT NULL DEFAULT now());
    INSERT INTO survey_accounts(id,url,cookies) VALUES('11111111-1111-1111-1111-111111111111','https://example.test','[{"name":"sid","value":"old-cookie"}]');
    INSERT INTO run_logs(account_id,status) VALUES('11111111-1111-1111-1111-111111111111','in_progress');`);
  await database.exec(migration);
  await database.exec(migration); // Idempotent even before legacy cookies are converted.
  await database.exec(workerMigration);
  await database.exec(workerMigration); // RPC grants and Realtime table entries are repeatable.
  await database.exec(scheduleMigration);
  eq(await scalar("select status from run_logs limit 1"), 'needs_review');
  const oldId = '11111111-1111-1111-1111-111111111111';
  const ciphertext = 'encrypted-placeholder-long-enough-for-the-cas-rpc';
  eq(await rpc('survey_migrate_cookies', [oldId, [{ name: 'sid', value: 'wrong' }], ciphertext]), false);
  eq(await rpc('survey_migrate_cookies', [oldId, [{ name: 'sid', value: 'old-cookie' }], ciphertext]), true);
  eq(await scalar('select cookies from survey_accounts where id=$1', [oldId]), []);
  eq(await rpc('survey_migrate_cookies', [oldId, [{ name: 'sid', value: 'old-cookie' }], ciphertext]), false);
  await database.exec(migration);
  const aid = await scalar("insert into survey_accounts(url,next_run_at) values('https://example.test',now()-interval '1 hour') returning id");
  const first = await rpc('survey_enqueue_run', [aid]);
  const duplicate = await rpc('survey_enqueue_run', [aid]);
  eq(first.outcome, 'created'); eq(duplicate.outcome, 'existing'); eq(first.run.id, duplicate.run.id);
  eq(await rpc('survey_enqueue_due_runs'), 0);
  eq(await scalar('select next_run_at > now() from survey_accounts where id=$1', [aid]), true);
  const claimed = await rpc('survey_claim_run', ['worker-a', 900]);
  eq(claimed.id, first.run.id); eq(claimed.attempts, 1);
  eq(await rpc('survey_claim_run', ['worker-b', 900]), null);
  eq(await rpc('survey_delete_account', [aid]), 'busy');
  const badToken = '00000000-0000-0000-0000-000000000000';
  eq(await rpc('survey_begin_run', [claimed.id, badToken, 900]), false);
  eq(await rpc('survey_begin_run', [claimed.id, claimed.lease_token, 900]), true);
  eq(await rpc('survey_begin_run', [claimed.id, claimed.lease_token, 900]), false);
  const audit = [{ question: 'q', answer: 'a' }];
  eq(await rpc('survey_record_run_progress', [claimed.id, badToken, audit, 1, true]), false);
  eq(await rpc('survey_record_run_progress', [claimed.id, claimed.lease_token, audit, 1, true]), true);
  eq(await rpc('survey_retry_prebrowser', [claimed.id, claimed.lease_token, 1]), false);
  eq(await rpc('survey_record_run_progress', [claimed.id, claimed.lease_token, [], 0, false]), false);
  eq(await rpc('survey_record_run_progress', [claimed.id, claimed.lease_token, audit, 1, false]), true);
  eq(await scalar('select submission_attempted from run_logs where id=$1', [claimed.id]), true);
  eq(await rpc('survey_finish_run', [claimed.id, badToken, 'success']), false);
  eq(await rpc('survey_finish_run', [claimed.id, claimed.lease_token, 'success']), true);
  eq(await scalar('select audit_log from run_logs where id=$1', [claimed.id]), audit);
  eq(await scalar('select questions_answered from run_logs where id=$1', [claimed.id]), 1);

  await rpc('survey_enqueue_run', [aid]);
  const expired = await rpc('survey_claim_run', ['worker-a', 900]);
  await rpc('survey_begin_run', [expired.id, expired.lease_token, 900]);
  await rpc('survey_record_run_progress', [expired.id, expired.lease_token, audit, 1, true]);
  await database.query("update run_logs set lease_expires_at=now()-interval '1 second' where id=$1", [expired.id]);
  eq(await rpc('survey_finish_run', [expired.id, expired.lease_token, 'success']), false);
  eq(await rpc('survey_recover_expired_leases'), 1);
  eq(await scalar('select status from run_logs where id=$1', [expired.id]), 'needs_review');
  eq(await scalar('select audit_log from run_logs where id=$1', [expired.id]), audit);
  eq(await scalar('select is_active from survey_accounts where id=$1', [aid]), false);
  eq(await scalar('select next_run_at from survey_accounts where id=$1', [aid]), null);

  await rpc('survey_update_account', [aid, { is_active: true }]);
  await rpc('survey_enqueue_run', [aid]);
  const unconfirmed = await rpc('survey_claim_run', ['worker-a', 900]);
  await rpc('survey_begin_run', [unconfirmed.id, unconfirmed.lease_token, 900]);
  await rpc('survey_record_run_progress', [unconfirmed.id, unconfirmed.lease_token, audit, 1, true]);
  eq(await rpc('survey_finish_run', [unconfirmed.id, unconfirmed.lease_token, 'failed']), true);
  eq(await scalar('select status from run_logs where id=$1', [unconfirmed.id]), 'needs_review');
  eq(await scalar('select is_active from survey_accounts where id=$1', [aid]), false);
  eq((await rpc('survey_enqueue_run', [aid])).outcome, 'inactive');
  eq(await rpc('survey_enqueue_due_runs'), 0);
  await rpc('survey_update_account', [aid, { is_active: true }]);
  eq(await scalar('select review_required from survey_accounts where id=$1', [aid]), false);
  await rpc('survey_enqueue_run', [aid]);
  for (let attempt = 1; attempt <= 3; attempt++) {
    const job = await rpc('survey_claim_run', ['worker-b', 900]);
    eq(job.attempts, attempt);
    eq(await rpc('survey_retry_prebrowser', [job.id, job.lease_token, 1]), true);
    eq(await rpc('survey_begin_run', [job.id, job.lease_token, 900]), false);
    await database.query("update run_logs set available_at=now()-interval '1 second' where id=$1", [job.id]);
    if (attempt === 3) eq(await scalar('select status from run_logs where id=$1', [job.id]), 'failed');
  }
  eq(await rpc('survey_claim_run', ['worker-b', 900]), null);
  await rpc('survey_enqueue_run', [aid]);
  const noIntent = await rpc('survey_claim_run', ['worker-a', 900]);
  await rpc('survey_begin_run', [noIntent.id, noIntent.lease_token, 900]);
  eq(await rpc('survey_finish_run', [noIntent.id, noIntent.lease_token, 'success']), true);
  eq(await scalar('select status from run_logs where id=$1', [noIntent.id]), 'needs_review');
  eq(await scalar('select is_active from survey_accounts where id=$1', [aid]), false);
  eq(await scalar('select next_run_at from survey_accounts where id=$1', [aid]), null);

  const cycleAccount = '22222222-2222-2222-2222-222222222222';
  await database.query(
    "insert into survey_accounts(id,url,is_active,next_run_at,cookies) values($1,'https://cycle.test',true,now()-interval '1 minute','[]'::jsonb)",
    [cycleAccount],
  );
  const cycleResult = await rpc('survey_worker_cycle', ['worker-cycle', 900]);
  eq(cycleResult.run.account_id, cycleAccount);
  eq(cycleResult.run.status, 'in_progress');
  eq(cycleResult.run.audit_log[0].message, 'Scheduled check started');
  eq(typeof cycleResult.wake_at, 'string');

  const pausedAccount = '33333333-3333-3333-3333-333333333333';
  await database.query(
    "insert into survey_accounts(id,url,is_active,next_run_at,cookies) values($1,'https://paused.test',false,null,'[]'::jsonb)",
    [pausedAccount],
  );
  await database.query(
    "insert into run_logs(account_id,status,audit_log) values($1,'queued','[{\"trigger\":\"manual\"}]'::jsonb)",
    [pausedAccount],
  );
  const manualResult = await rpc('survey_worker_cycle', ['worker-cycle', 900]);
  eq(manualResult.run.account_id, pausedAccount);
  eq(manualResult.run.status, 'in_progress');

  const pendingAccount = '55555555-5555-5555-5555-555555555555';
  await database.query(
    "insert into survey_accounts(id,url,is_active,next_run_at,cookies) values($1,'https://pending.test',true,now()-interval '1 minute','[]'::jsonb)",
    [pendingAccount],
  );
  await database.query(
    "insert into run_logs(account_id,status,audit_log) values($1,'queued','[{\"message\":\"Manual run triggered\"}]'::jsonb)",
    [pendingAccount],
  );
  const pendingResult = await rpc('survey_worker_cycle', ['worker-cycle', 900]);
  eq(pendingResult.run.account_id, pendingAccount);
  eq(await scalar('select next_run_at < now() from survey_accounts where id=$1', [pendingAccount]), true);

  const expiredAccount = '44444444-4444-4444-4444-444444444444';
  await database.query(
    "insert into survey_accounts(id,url,is_active,next_run_at,cookies) values($1,'https://expired.test',true,null,'[]'::jsonb)",
    [expiredAccount],
  );
  await database.query(
    "insert into run_logs(account_id,status,lease_expires_at,worker_id) values($1,'in_progress',now()-interval '1 second','worker-dead')",
    [expiredAccount],
  );
  const recoveryResult = await rpc('survey_worker_cycle', ['worker-cycle', 900]);
  eq(recoveryResult.run, null);
  eq(await scalar('select status from run_logs where account_id=$1', [expiredAccount]), 'needs_review');
  eq(await scalar('select is_active from survey_accounts where id=$1', [expiredAccount]), false);

  for (const role of ['anon', 'authenticated']) {
    eq(await scalar("select has_table_privilege($1,'survey_accounts','SELECT')", [role]), false);
    eq(await scalar("select has_table_privilege($1,'run_logs','INSERT')", [role]), false);
    const permissions = (await database.query("select has_function_privilege($1,oid,'EXECUTE') as allowed from pg_proc where pronamespace='public'::regnamespace and proname like 'survey_%'", [role])).rows;
    eq(permissions.every(p => !p.allowed), true);
  }
  eq(await scalar("select bool_and(relrowsecurity and relforcerowsecurity) from pg_class where oid in ('survey_accounts'::regclass,'run_logs'::regclass)"), true);
  await database.exec('SET ROLE service_role');
  eq(await scalar('select count(*)::int from survey_accounts'), 6);
  await database.exec('RESET ROLE');
  for (const [cfg, after, expected] of [
    [{}, '2026-09-13T03:30:00Z', '2026-09-14T03:30:00.000Z'],
    [{ timezone: 'America/New_York', hour: 2, minute: 30 }, '2026-03-08T06:00:00Z', '2026-03-08T07:30:00.000Z'],
    [{ timezone: 'America/New_York', hour: 1, minute: 30 }, '2026-11-01T04:00:00Z', '2026-11-01T06:30:00.000Z'],
    [{ mode: 'interval', interval_minutes: 120 }, '2026-03-08T06:30:00Z', '2026-03-08T08:30:00.000Z'],
  ]) eq((await rpc('survey_next_run_at', [cfg, after])).toISOString(), expected);
  await database.exec(migration);
  eq(await rpc('survey_delete_account', [aid]), 'deleted');
  eq(await rpc('survey_delete_account', [aid]), 'not_found');
  console.log('SQL regression checks passed:', checks);
} finally {
  await database.close();
}

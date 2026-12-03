// Real PostgreSQL semantics in a disposable in-memory PGlite instance.
// npm install --prefix .test-tools --no-audit --no-fund @electric-sql/pglite
// node tests/sql_smoke.cjs
const { PGlite } = require('../.test-tools/node_modules/@electric-sql/pglite');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

async function main() {
  const db = new PGlite();
  try {
    await db.exec('CREATE ROLE anon; CREATE ROLE authenticated; CREATE ROLE service_role BYPASSRLS;');
    const migration = fs.readFileSync(path.join(__dirname, '../supabase_schema.sql'), 'utf8');
    await db.exec(migration);
    await db.exec(migration); // migration must be repeatable
    const q = async (sql, params = []) => (await db.query(sql, params)).rows;
    const invoke = async (name, args = []) => (await q(`SELECT ${name}(${args.map((_, i) => '$' + (i + 1)).join(',')}) AS value`, args))[0].value;
    const [account] = await q(`INSERT INTO survey_accounts (url, next_run_at) VALUES ('https://panel.test', now() - interval '1 minute') RETURNING id`);
    const first = await invoke('survey_enqueue_run', [account.id]);
    const duplicate = await invoke('survey_enqueue_run', [account.id]);
    assert.equal(first.outcome, 'created');
    assert.equal(duplicate.run.id, first.run.id);
    assert.equal(await invoke('survey_enqueue_due_runs'), 0);
    const claim = await invoke('survey_claim_run', ['worker-a', 900]);
    assert.equal(claim.id, first.run.id);
    assert.equal(await invoke('survey_claim_run', ['worker-b', 900]), null);
    assert.equal(await invoke('survey_begin_run', [claim.id, claim.lease_token, 900]), true);
    assert.equal(await invoke('survey_begin_run', [claim.id, claim.lease_token, 900]), false);
    assert.equal(await invoke('survey_record_run_progress', [claim.id, claim.lease_token, JSON.stringify([{ question: 'Name', answer: 'Asha' }]), 1, true]), true);
    assert.equal(await invoke('survey_retry_prebrowser', [claim.id, claim.lease_token, 15]), false);
    assert.equal(await invoke('survey_finish_run', [claim.id, '00000000-0000-0000-0000-000000000000', 'success']), false);
    assert.equal(await invoke('survey_finish_run', [claim.id, claim.lease_token, 'success', 1, null, null, '[]']), true);
    const [done] = await q('SELECT * FROM run_logs WHERE id=$1', [claim.id]);
    assert.equal(done.status, 'success');
    assert.equal(done.audit_log.length, 1); // completion never erases durable progress

    const second = await invoke('survey_enqueue_run', [account.id]);
    const interrupted = await invoke('survey_claim_run', ['worker-a', 900]);
    await q("UPDATE run_logs SET lease_expires_at=now()-interval '1 second' WHERE id=$1", [interrupted.id]);
    assert.equal(await invoke('survey_recover_expired_leases'), 1);
    const [paused] = await q('SELECT is_active,next_run_at FROM survey_accounts WHERE id=$1', [account.id]);
    assert.equal(paused.is_active, false);
    assert.equal(paused.next_run_at, null);
    assert.equal((await invoke('survey_enqueue_run', [account.id])).outcome, 'inactive');
    assert.equal(await invoke('survey_finish_run', [second.run.id, interrupted.lease_token, 'success']), false);

    await invoke('survey_update_account', [account.id, JSON.stringify({ is_active: true, schedule: {mode:'interval',interval_minutes:120} })]);
    const [resumed] = await q('SELECT is_active,review_required,next_run_at FROM survey_accounts WHERE id=$1', [account.id]);
    assert.equal(resumed.is_active, true);
    assert.equal(resumed.review_required, false);
    assert.ok(resumed.next_run_at);
    assert.equal(await invoke('survey_enqueue_due_runs'), 0);
    // New York 01:30 on fall-back day: choose the standard-time occurrence.
    const dst = await invoke('survey_next_run_at', [JSON.stringify({mode:'daily',timezone:'America/New_York',hour:1,minute:30}), '2026-11-01T05:45:00Z']);
    assert.equal(new Date(dst).toISOString(), '2026-11-01T06:30:00.000Z');

    await db.exec('SET ROLE anon');
    await assert.rejects(q('SELECT * FROM survey_accounts'), /permission denied/);
    await assert.rejects(invoke('survey_enqueue_run', [account.id]), /permission denied/);
    await db.exec('RESET ROLE');
    console.log('SQL integration PASS: repeatable migration, duplicate exclusion, claims, fencing, progress, expiry pause, resume, timezone, privileges.');
  } finally {
    await db.close();
  }
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });

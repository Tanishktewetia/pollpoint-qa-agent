const { test } = require("node:test");
const assert = require("node:assert/strict");
const { loadTS } = require("./load-ts.cjs");
const runs = loadTS("src/lib/runs.ts");
const { initialDraft, accountPayload, scheduleSummary } = loadTS("src/lib/account-form.ts");

const now = Date.parse("2026-11-14T10:00:00Z");
const at = (seconds) => new Date(now + seconds * 1000).toISOString();
const run = (id, status, extra = {}) => ({ id, account_id: "a", status, questions_answered: 0, error: null, ran_at: at(-600), audit_log: [], ...extra });
const retryEvent = (attempt, notBefore) => ({ auto_retry: { attempt, max_attempts: 3, not_before: notBefore, reason: "Page did not load" } });

test("automatic retry marker is read from the run's activity", () => {
  assert.equal(runs.autoRetry(run("r", "queued")), null);
  assert.deepEqual(runs.autoRetry(run("r", "queued", { audit_log: [{ message: "x" }, retryEvent(2, at(90))] })), {
    attempt: 2, maxAttempts: 3, notBefore: now + 90000, reason: "Page did not load",
  });
});

test("run state separates waiting retries, live work and stops that were already continued", () => {
  const stopped = run("r1", "needs_review");
  const waiting = run("r2", "queued", { retry_of_run_id: "r1", audit_log: [retryEvent(1, at(60))] });
  const due = run("r3", "queued", { retry_of_run_id: "r1", audit_log: [retryEvent(1, at(-5))] });
  assert.equal(runs.runState(stopped, [stopped], now), "needs_review");
  assert.equal(runs.runState(stopped, [stopped, waiting], now), "retried");
  assert.equal(runs.runState(waiting, [stopped, waiting], now), "retry_scheduled");
  assert.equal(runs.runState(due, [stopped, due], now), "queued");
  assert.equal(runs.retryCountdown(runs.autoRetry(waiting), now), "in 1m 00s");
  assert.equal(runs.retryCountdown(runs.autoRetry(due), now), "");
});

test("only the latest stopped run of an account asks for attention", () => {
  const list = [
    run("old", "needs_review", { ran_at: at(-3000) }),
    run("new", "success", { ran_at: at(-100) }),
    run("b1", "failed", { account_id: "b", ran_at: at(-50) }),
    run("c1", "needs_review", { account_id: "c", ran_at: at(-900) }),
    run("c2", "queued", { account_id: "c", ran_at: at(-10), retry_of_run_id: "c1", audit_log: [retryEvent(1, at(20))] }),
  ];
  assert.deepEqual(runs.attentionRuns(list).map((item) => item.id), ["b1"]);
  assert.equal(runs.latestRuns(list).a.id, "new");
});

test("durations and triggers are readable", () => {
  assert.equal(runs.formatDuration(42), "42s");
  assert.equal(runs.formatDuration(125), "2m 05s");
  assert.equal(runs.formatDuration(3720), "1h 02m");
  assert.equal(runs.runDuration(run("r", "success", { started_at: at(-120), finished_at: at(-60) }), now), 60);
  assert.equal(runs.runDuration(run("r", "in_progress", { started_at: at(-30) }), now), 30);
  assert.equal(runs.runTrigger(run("r", "queued", { audit_log: [retryEvent(2, at(0))] })), "Automatic retry 2 of 3");
  assert.equal(runs.runTrigger(run("r", "success", { audit_log: [{ message: "Scheduled check started" }] })), "Schedule");
  assert.equal(runs.runTrigger(run("r", "success", { audit_log: [{ trigger: "email" }] })), "Email invitation");
});

test("a new account needs only its address and sign-in email; session cookies are optional", () => {
  const draft = initialDraft();
  draft.url = "https://pollpoint.example/dashboard";
  draft.adapter.email = "me@gmail.com";
  const payload = accountPayload(draft);
  assert.deepEqual(payload.cookies, []);
  assert.deepEqual(payload.profile, {});
  assert.equal(payload.is_active, true);
  assert.equal(scheduleSummary({ ...payload.schedule, mode: "interval", interval_minutes: 120 }), "Every 2 hours · Asia/Kolkata");
  assert.equal(scheduleSummary({ ...payload.schedule, mode: "interval", interval_minutes: 60 }), "Every 1 hour · Asia/Kolkata");
});

const { test } = require("node:test");
const assert = require("node:assert/strict");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");
const { QueryClient, QueryClientProvider } = require("@tanstack/react-query");
const { loadTS } = require("./load-ts.cjs");
const { AccountRow, AccountPanel } = loadTS("src/components/account-row.tsx");
const { RunDetails } = loadTS("src/components/run-details.tsx");
const { RunStatusBadge } = loadTS("src/components/run-status.tsx");
const { initialDraft, accountPayload } = loadTS("src/lib/account-form.ts");

const pausedDraft = initialDraft();
pausedDraft.adapter.email = "tanishk@example.com";
const paused = {
  ...accountPayload({ ...pausedDraft, url: "https://survey.example/", cookies: "[]" }),
  id: "account-1", has_cookies: true, is_active: false, next_run_at: null, profile: { full_name: "Tanishk" },
};
const reviewRun = {
  id: "run-1", account_id: "account-1", status: "needs_review", questions_answered: 2,
  ran_at: "2026-09-13T09:00:00Z", error: null, review_reason: "Submission was not confirmed",
  attempts: 1, audit_log: [{ question: "Age?", answer: 37, source: "profile" }],
};
function render(component, props) {
  const client = new QueryClient();
  const html = renderToStaticMarkup(React.createElement(QueryClientProvider, { client }, React.createElement(component, props)));
  client.clear();
  return html;
}
const row = (account, lastRun, extra = {}) => render(AccountRow, { account, lastRun, ...extra });
const triggerButton = (html) => html.match(/<button\b[^>]*>[\s\S]*?<\/button>/g).find((button) => /Run now|Retry now|Resume survey/.test(button));

test("run now stays available when scheduled checks are off, without changing the toggle", () => {
  for (const lastRun of [undefined, reviewRun]) {
    const html = row(paused, lastRun);
    assert.doesNotMatch(triggerButton(html), /disabled=""/);
    assert.match(triggerButton(html), lastRun ? /Retry now/ : /Run now/);
    assert.match(triggerButton(html), /does not change the schedule toggle/);
    assert.equal(html.includes("Next check:"), false);
    assert.match(html, /Scheduled checks off \(Run now still works\)/);
  }
  assert.match(triggerButton(row(paused, reviewRun)), /continues from the last saved survey page/);
});

test("account row identifies the account by its sign-in email, not the profile name", () => {
  const html = row(paused, undefined);
  assert.match(html, /tanishk@example\.com/);
  assert.doesNotMatch(html, />Tanishk</);
  assert.match(html, /Never run/);
});

test("schedule on shows the next check; an active run offers Stop instead of Run", () => {
  const edit = initialDraft(paused);
  edit.isActive = true;
  const changes = accountPayload(edit, paused);
  assert.equal(changes.is_active, true);
  assert.equal(Object.hasOwn(changes, "cookies"), false);
  const active = { ...paused, ...changes, next_run_at: "2026-09-14T03:30:00Z" };
  assert.match(row(active, undefined), /Next check:/);
  assert.match(triggerButton(row(active, reviewRun)), /Retry now/);
  assert.match(triggerButton(row(active, undefined)), /Run now/);
  const running = row(active, { ...reviewRun, status: "in_progress", review_reason: null });
  assert.equal(triggerButton(running), undefined);
  assert.match(running, /Stop the active run/);
});

test("a stopped run that a retry continued is shown as retried, not as a problem", () => {
  const retryRun = {
    id: "run-2", account_id: "account-1", status: "queued", questions_answered: 0, ran_at: "2026-09-13T09:01:00Z", error: null,
    retry_of_run_id: "run-1",
    audit_log: [{ auto_retry: { attempt: 1, max_attempts: 3, not_before: "2999-01-01T00:00:00Z", reason: "Page did not load" } }],
  };
  const all = [reviewRun, retryRun];
  assert.match(renderToStaticMarkup(React.createElement(RunStatusBadge, { run: reviewRun, runs: all })), />Retried</);
  assert.match(renderToStaticMarkup(React.createElement(RunStatusBadge, { run: retryRun, runs: all })), /Retry scheduled · retry 1\/3/);
  assert.match(renderToStaticMarkup(React.createElement(RunStatusBadge, { run: reviewRun, runs: [reviewRun] })), /Needs attention/);
});

test("run details explain what needs attention, link to edit, and keep the full log", () => {
  const html = renderToStaticMarkup(React.createElement(RunDetails, { run: reviewRun }));
  assert.match(html, /This run needs attention/);
  assert.match(html, /Recoverable stops are retried automatically/);
  assert.match(html, /schedule is not changed/);
  assert.match(html, /href="\/accounts\/account-1\/edit"/);
  assert.match(html, /Submission was not confirmed/);
  assert.match(html, /Age\?/);
  assert.match(html, /37/);
  const continued = renderToStaticMarkup(React.createElement(RunDetails, { run: reviewRun, continued: true }));
  assert.doesNotMatch(continued, /This run needs attention/);
});

test("saved survey link: newest unfinished link is shown for the account", () => {
  const { pendingSurveyLink, accountLabels, latestPoints } = loadTS("src/lib/utils.ts");
  const now = Date.parse("2026-09-17T12:00:00Z");
  const at = (minutes) => new Date(now - minutes * 60000).toISOString();
  const link = "https://survey2.example/abc";
  assert.equal(pendingSurveyLink([{ audit_log: [{ timestamp: at(5), survey_url: link, survey_link: "opened" }] }], now), link);
  assert.equal(pendingSurveyLink([{ audit_log: [
    { timestamp: at(10), survey_url: link, survey_link: "opened" },
    { timestamp: at(2), survey_url: link, survey_link: "finished" },
  ] }], now), null);
  assert.equal(pendingSurveyLink([{ audit_log: [{ timestamp: at(60 * 24 * 8), survey_url: link, survey_link: "opened" }] }], now), null);
  for (const status of ["success", "no_survey", "failed"]) {
    assert.equal(pendingSurveyLink([{ status, ran_at: at(0), finished_at: at(0), audit_log: [{ timestamp: at(5), survey_url: link, survey_link: "opened" }] }], now), null);
  }
  assert.equal(pendingSurveyLink([
    { status: "success", ran_at: at(20), finished_at: at(20), audit_log: [] },
    { status: "needs_review", ran_at: at(5), audit_log: [{ timestamp: at(4), survey_url: link, survey_link: "opened" }] },
  ], now), link);
  assert.equal(latestPoints([{ audit_log: [{ timestamp: at(2), points_balance: 9950 }] }]), 9950);

  assert.doesNotMatch(row(paused, reviewRun), /unfinished survey/i);
  const props = { account: paused, lastRun: reviewRun, savedSurveyUrl: link, pointsBalance: 9950, label: accountLabels([paused])[paused.id] };
  const withLink = row(paused, reviewRun, props);
  assert.match(withLink, /unfinished survey saved/);
  assert.match(withLink, /#1/);
  assert.match(withLink, /9,950/);
  const panel = render(AccountPanel, { ...props, onClose() {} });
  assert.match(panel, /Unfinished survey available/);
  assert.match(panel, /href="https:\/\/survey2\.example\/abc"/);
  assert.match(panel, /Points ledger/);
  assert.match(panel, /9,950/);
  assert.match(panel, /Latest balance read/);
});

test("account labels number accounts oldest first with per-site headings", () => {
  const { accountLabels, siteName } = loadTS("src/lib/utils.ts");
  const labels = accountLabels([
    { id: "b", url: "https://surveys.acme.test/dashboard", created_at: "2026-09-17T00:00:00Z" },
    { id: "a", url: "https://pollpoint.vercel.app/dashboard", created_at: "2026-09-15T00:00:00Z" },
    { id: "c", url: "https://surveys.acme.test/dashboard", created_at: "2026-09-18T00:00:00Z" },
  ]);
  assert.deepEqual(labels.a, { serial: 1, site: "PollPoint", title: "PollPoint 1" });
  assert.deepEqual(labels.b, { serial: 2, site: "Acme", title: "Acme 1" });
  assert.deepEqual(labels.c, { serial: 3, site: "Acme", title: "Acme 2" });
  assert.equal(siteName("https://www.newpanel.io/x"), "Newpanel");
});

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { loadTS } = require("./load-ts.cjs");
const { initialDraft, accountPayload, scheduleSummary } = loadTS("src/lib/account-form.ts");

function draft() { const value = initialDraft(); value.adapter.email = "tanishk@example.com"; return { ...value, url: "https://survey.example/dashboard", cookies: "[]" }; }
function account() {
  return {
    ...accountPayload(draft()), id: "account-1", has_cookies: true,
    profile: { full_name: "A Person", age: 37, children: [{ age: 5 }], interests: ["reading"], subscribed: false, score: 0, unknown: null },
  };
}

test("create payload includes the contract defaults and explicit empty cookies", () => {
  const payload = accountPayload(draft());
  assert.deepEqual(payload.schedule, { mode: "daily", timezone: "Asia/Kolkata", hour: 9, minute: 0, interval_minutes: 120, days: [], dates: [], months: [] });
  assert.deepEqual(payload.answer_policy, { opinion_mode: "persona", missing_fact_mode: "plausible", preferences: "" });
  assert.deepEqual(payload.cookies, []);
  assert.equal(payload.max_questions, 100);
  assert.equal(payload.max_pages, 30);
  assert.equal(payload.adapter.form_selector, null);
  assert.equal(payload.adapter.readiness_selector, null);
  assert.equal(payload.adapter.settle_ms, 1500);
  assert.deepEqual(payload.profile, {});
});

test("new accounts require a valid fallback-login email while existing accounts may omit it", () => {
  const fresh = draft();
  fresh.adapter.email = "";
  assert.throws(() => accountPayload(fresh), /email address for fallback login/);
  fresh.adapter.email = "not-an-email";
  assert.throws(() => accountPayload(fresh), /valid email address/);
  fresh.adapter.email = "new@example.com";
  assert.equal(accountPayload(fresh).adapter.email, "new@example.com");

  const saved = account();
  const edit = initialDraft(saved);
  edit.adapter.email = "";
  assert.equal(accountPayload(edit, saved).adapter.email, null);
});
test("edit leaves cookies blank, omits them from PATCH, and preserves typed profile facts", () => {
  const original = account();
  const edit = initialDraft(original);
  assert.equal(edit.cookies, "");
  edit.cookies = "  \n ";
  const payload = accountPayload(edit, original);
  assert.equal(Object.hasOwn(payload, "cookies"), false);
  assert.deepEqual(payload.profile, original.profile);
  assert.equal(Object.hasOwn(payload, "id"), false);
  assert.equal(Object.hasOwn(payload, "has_cookies"), false);
});

test("edit supports cookie replacement, explicit clearing, and rejecting invalid cookies", () => {
  const original = account();
  const edit = initialDraft(original);
  const cookies = [{ name: "session", value: "test-only", domain: "survey.example", path: "/" }];
  edit.cookies = JSON.stringify(cookies);
  assert.deepEqual(accountPayload(edit, original).cookies, cookies);
  edit.cookies = "[]";
  assert.deepEqual(accountPayload(edit, original).cookies, []);
  for (const invalid of ["{}", "[null]", '[{"name":"session"}]', '[{"name":"session","value":"test"}]', "not JSON"]) {
    edit.cookies = invalid;
    assert.throws(() => accountPayload(edit, original), /Cookies/);
  }
});

test("extra facts support text and structured values, updates and removals", () => {
  const original = account();
  const edit = initialDraft(original);
  edit.profile.full_name = "";
  edit.profile.age = "38";
  edit.extraFacts = [{ key: "languages", type: "json", value: '["English","Hindi"]' }, { key: "postcode", type: "text", value: "00100" }];
  const payload = accountPayload(edit, original);
  assert.equal(Object.hasOwn(payload.profile, "full_name"), false);
  assert.equal(payload.profile.age, 38);
  assert.deepEqual(payload.profile.languages, ["English", "Hindi"]);
  assert.equal(payload.profile.postcode, "00100");
  assert.equal(Object.hasOwn(payload.profile, "interests"), false);
});

test("duplicate, conflicting and unsafe extra fact names cannot overwrite profile fields", () => {
  for (const key of ["age", "__proto__", "constructor"]) {
    const edit = draft();
    edit.extraFacts = [{ key, type: "text", value: "x" }];
    assert.throws(() => accountPayload(edit), /Extra fact names/);
  }
  const edit = draft();
  edit.extraFacts = [{ key: "hobby", type: "text", value: "x" }, { key: "hobby", type: "text", value: "y" }];
  assert.throws(() => accountPayload(edit), /unique/);
});

test("interval schedule, opinion mode, adapter fields, limits and inactivity round trip", () => {
  const edit = draft();
  edit.isActive = false;
  edit.schedule = { ...edit.schedule, mode: "interval", timezone: "Europe/London" };
  edit.interval = "45";
  edit.time = "17:35";
  edit.policy = { opinion_mode: "review", preferences: "Ask about opinions." };
  edit.adapter.success_selector = "  .confirmed  ";
  edit.allowedHosts = "survey.example, forms.example\nsurvey.example";
  edit.maxQuestions = "50";
  edit.maxPages = "10";
  const payload = accountPayload(edit);
  assert.equal(payload.is_active, false);
  assert.deepEqual(payload.schedule, { mode: "interval", timezone: "Europe/London", interval_minutes: 45, hour: 17, minute: 35, days: [], dates: [], months: [] });
  assert.deepEqual(payload.adapter.allowed_hosts, ["survey.example", "forms.example"]);
  assert.equal(payload.adapter.success_selector, ".confirmed");
  assert.equal(payload.answer_policy.opinion_mode, "review");
  assert.equal(payload.max_questions, 50);
  assert.equal(payload.max_pages, 10);
  assert.match(scheduleSummary(payload.schedule), /Every 45 minutes/);
  assert.match(scheduleSummary(draft().schedule), /Daily at 09:00/);
});

test("invalid schedules, URLs, host overrides and out-of-contract limits fail before submission", () => {
  const cases = [
    ["url", "javascript:alert(1)"], ["url", "https://user:secret@survey.example"],
    ["time", "24:10"], ["interval", "0"], ["interval", "525601"],
    ["maxQuestions", "1001"], ["maxPages", "501"], ["maxPages", "1.5"],
    ["allowedHosts", "https://survey.example/path"],
  ];
  for (const [key, value] of cases) assert.throws(() => accountPayload({ ...draft(), [key]: value }));
  const edit = draft();
  edit.schedule.timezone = "Mars/Olympus";
  assert.throws(() => accountPayload(edit), /timezone/);
});

test("readiness selector and settle window round trip on create and edit, including zero", () => {
  for (const settle of [0, 1500, 15000]) {
    const edit = draft();
    edit.settleMs = String(settle);
    edit.adapter.readiness_selector = '  [data-fields-ready="true"]  ';
    const payload = accountPayload(edit);
    assert.equal(payload.adapter.settle_ms, settle);
    assert.equal(payload.adapter.readiness_selector, '[data-fields-ready="true"]');
    const saved = { ...account(), ...payload };
    const reopened = initialDraft(saved);
    assert.equal(reopened.settleMs, String(settle));
    const patch = accountPayload(reopened, saved);
    assert.equal(patch.adapter.settle_ms, settle);
    assert.equal(Object.hasOwn(patch, "cookies"), false);
    reopened.adapter.readiness_selector = "  ";
    assert.equal(accountPayload(reopened, saved).adapter.readiness_selector, null);
  }
});

test("older accounts without readiness settings receive backward-compatible defaults", () => {
  const original = account();
  delete original.adapter.readiness_selector;
  delete original.adapter.settle_ms;
  const edit = initialDraft(original);
  const patch = accountPayload(edit, original);
  assert.equal(patch.adapter.readiness_selector, null);
  assert.equal(patch.adapter.settle_ms, 1500);
});

test("settle window rejects missing, negative, fractional and oversized values", () => {
  for (const settleMs of ["", "-1", "0.5", "15001", "NaN", "Infinity", "1e3"]) {
    assert.throws(() => accountPayload({ ...draft(), settleMs }), /Settle window.*between 0 and 15000/);
  }
  const edit = draft();
  edit.adapter.readiness_selector = "x".repeat(1001);
  assert.throws(() => accountPayload(edit), /selector must be at most 1,000 characters/);
});

test("fallback login: secrets are write-only and emailed-code login needs an app password", () => {
  const { initialDraft, accountPayload, appPasswordGuideFor } = loadTS("src/lib/account-form.ts");
  const createDraft = initialDraft();
  createDraft.adapter.email = "me@gmail.com";
  const saved = {
    ...accountPayload({ ...createDraft, url: "https://pollpoint.example/dashboard", cookies: "[]" }),
    id: "acc", has_cookies: true, next_run_at: null,
  };
  saved.adapter = { ...saved.adapter, email: "me@gmail.com", requires_otp: true, has_email_app_password: true, has_password: false };

  const draft = initialDraft(saved);
  assert.equal(draft.adapter.email_app_password, null);
  const kept = accountPayload({ ...draft, adapter: { ...draft.adapter, login_url: " https://pollpoint.example/login/email " } }, saved);
  assert.equal(kept.adapter.email_app_password, null, "blank keeps the saved app password");
  assert.equal("has_email_app_password" in kept.adapter, false);
  assert.equal(kept.adapter.login_url, "https://pollpoint.example/login/email");

  const replaced = accountPayload({ ...draft, adapter: { ...draft.adapter, email_app_password: "abcd efgh ijkl mnop" } }, saved);
  assert.equal(replaced.adapter.email_app_password, "abcdefghijklmnop");

  const fresh = initialDraft();
  assert.throws(() => accountPayload({ ...fresh, url: "https://x.example/", cookies: "[]", adapter: { ...fresh.adapter, email: "me@gmail.com", requires_otp: true } }), /app password/);
  assert.throws(() => accountPayload({ ...fresh, url: "https://x.example/", cookies: "[]", adapter: { ...fresh.adapter, email: "me@gmail.com", login_url: "javascript:alert(1)" } }), /login URL/);
  assert.equal(appPasswordGuideFor("Me@Gmail.com").provider, "Gmail / Google Workspace");
  assert.equal(appPasswordGuideFor("me@company.org"), null);
});

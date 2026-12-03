const { test } = require("node:test");
const assert = require("node:assert/strict");
const axios = require("axios");
const { loadTS } = require("./load-ts.cjs");
const calls = [];
// The Axios adapter is replaced before creating the API client. No HTTP is used.
axios.defaults.adapter = async (config) => {
  calls.push(config);
  return { data: { id: "account-1", account_id: "account-1", run_id: "run-1", status: "queued", message: "Queued" }, status: 200, statusText: "OK", headers: {}, config };
};
const api = loadTS("src/lib/api.ts");

test("every account/run request uses the same-origin proxy and never sends an API key", async () => {
  await api.getAccounts();
  await api.getAccount("account-1");
  await api.createAccount({ url: "https://survey.example", cookies: [] });
  await api.updateAccount("account-1", { is_active: false });
  await api.updateEmailWorkflow("account-1", {
    enabled: true, email: "person@gmail.com", email_app_password: "test-only",
    invitation_sender: "surveys@pollpoint.example", invitation_subject: "A new survey is waiting",
  });
  await api.deleteAccount("account-1");
  await api.getRuns();
  await api.getRunHistory("account-1");
  await api.deleteRun("run-1");
  const triggered = await api.triggerRun("account-1");
  assert.equal(triggered.run_id, "run-1");
  await api.continueRunFromLink("account-1", "https://survey.example/continue/abc");
  assert.deepEqual(calls.map((call) => [call.method, call.url]), [
    ["get", "/accounts"], ["get", "/accounts/account-1"], ["post", "/accounts"],
    ["patch", "/accounts/account-1"], ["put", "/accounts/account-1/email-workflow"],
    ["delete", "/accounts/account-1"],
    ["get", "/runs"], ["get", "/runs/account-1/history"], ["delete", "/runs/run-1"], ["post", "/runs/account-1/trigger"], ["post", "/runs/account-1/continue-link"],
  ]);
  for (const call of calls) {
    assert.equal(call.baseURL, "/api/backend");
    assert.equal(call.headers.get("x-api-key"), undefined);
    assert.equal(call.headers.get("authorization"), undefined);
  }
  // Explicit {} keeps Axios' browser adapter from dropping the JSON Content-Type.
  assert.equal(calls[calls.length - 2].data, "{}");
  assert.equal(calls[calls.length - 2].headers.get("content-type"), "application/json");
  assert.deepEqual(JSON.parse(calls[3].data), { is_active: false });
  assert.deepEqual(JSON.parse(calls[4].data), {
    enabled: true, email: "person@gmail.com", email_app_password: "test-only",
    invitation_sender: "surveys@pollpoint.example", invitation_subject: "A new survey is waiting",
  });
  assert.deepEqual(JSON.parse(calls.at(-1).data), { url: "https://survey.example/continue/abc" });
});

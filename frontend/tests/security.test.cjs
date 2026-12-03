const { test, beforeEach, afterEach } = require("node:test");
const assert = require("node:assert/strict");
const { loadTS } = require("./load-ts.cjs");
const { dashboardAuth } = loadTS("src/lib/server/dashboard-auth.ts");
const { proxyBackend } = loadTS("src/lib/server/backend-proxy.ts");
const route = loadTS("src/app/api/backend/[...path]/route.ts");
const { proxy } = loadTS("src/proxy.ts");

const originalEnv = { ...process.env };
const originalFetch = global.fetch;
const envKeys = ["NODE_ENV", "DASHBOARD_USERNAME", "DASHBOARD_PASSWORD", "API_KEY", "API_URL", "BACKEND_URL"];
const authorization = "Basic " + Buffer.from("operator:test-password").toString("base64");
beforeEach(() => {
  process.env.NODE_ENV = "production";
  process.env.DASHBOARD_USERNAME = "operator";
  process.env.DASHBOARD_PASSWORD = "test-password";
  process.env.API_KEY = "server-only-test-key";
  process.env.API_URL = "http://backend.invalid:8000";
  delete process.env.BACKEND_URL;
  global.fetch = async () => { throw new Error("Unexpected fetch: tests must explicitly mock every upstream request"); };
});
afterEach(() => {
  global.fetch = originalFetch;
  for (const key of envKeys) {
    if (originalEnv[key] === undefined) delete process.env[key];
    else process.env[key] = originalEnv[key];
  }
});
const request = (path = "accounts", method = "GET", extraHeaders = {}, body) => new Request(`http://localhost:3000/api/backend/${path}`, {
  method, headers: { authorization, "Content-Type": "application/json", ...extraHeaders }, body,
});

test("production fails closed for missing and partial credentials", async () => {
  delete process.env.DASHBOARD_PASSWORD;
  assert.equal((await dashboardAuth(request())).status, 503);
  delete process.env.DASHBOARD_USERNAME;
  assert.equal((await dashboardAuth(request())).status, 503);
});

test("only local development with both credentials absent can bypass login", async () => {
  delete process.env.DASHBOARD_PASSWORD;
  delete process.env.DASHBOARD_USERNAME;
  process.env.NODE_ENV = "development";
  assert.equal(await dashboardAuth(request()), null);
  assert.equal((await dashboardAuth(new Request("http://dashboard.example/"))).status, 503);
  process.env.DASHBOARD_USERNAME = "operator";
  assert.equal((await dashboardAuth(request())).status, 503);
});

test("valid credentials pass; absent, wrong and malformed credentials receive Basic challenges", async () => {
  assert.equal(await dashboardAuth(request()), null);
  for (const value of ["", "Bearer token", "Basic !!!", "Basic " + Buffer.from("operator:wrong").toString("base64")]) {
    const response = await dashboardAuth(request("accounts", "GET", { authorization: value }));
    assert.equal(response.status, 401);
    assert.match(response.headers.get("www-authenticate"), /^Basic/);
    assert.equal(response.headers.get("cache-control"), "no-store");
  }
});

test("proxy independently requires authentication, including middleware bypass headers", async () => {
  let called = false;
  global.fetch = async () => { called = true; return Response.json([]); };
  const response = await proxyBackend(request("accounts", "GET", { authorization: "", "x-middleware-subrequest": "middleware:middleware:middleware:middleware:middleware" }), ["accounts"]);
  assert.equal(response.status, 401);
  assert.equal(called, false);
});

test("Next 16 request proxy enforces Basic authentication before continuing", async () => {
  const denied = await proxy(request("accounts", "GET", { authorization: "" }));
  assert.equal(denied.status, 401);
  const allowed = await proxy(request());
  assert.equal(allowed.headers.get("x-middleware-next"), "1");
});

test("Next 16 route handlers resolve async params and retain the adapter contract", async () => {
  const adapter = { readiness_selector: '[data-ready="true"]', settle_ms: 0 };
  let seen;
  global.fetch = async (url, options) => {
    seen = { url: url.href, body: options.body };
    return Response.json({ id: "account-1", adapter, has_cookies: true });
  };
  const result = await route.PATCH(request("accounts/account-1", "PATCH", {}, JSON.stringify({ adapter })), {
    params: Promise.resolve({ path: ["accounts", "account-1"] }),
  });
  assert.equal(result.status, 200);
  assert.equal(seen.url, "http://backend.invalid:8000/accounts/account-1");
  assert.deepEqual(JSON.parse(seen.body), { adapter });
  assert.deepEqual((await result.json()).adapter, adapter);
});

test("allowlist rejects URLs, encoded traversal, backslashes, unknown routes and methods before fetch", async () => {
  let called = false;
  global.fetch = async () => { called = true; return Response.json([]); };
  const paths = [["https:", "evil.example"], ["accounts", ".."], ["accounts", "%2e%2e"],
    ["accounts", "a/b"], ["accounts", "a\\b"], ["accounts", "x?url=evil"], ["admin"], ["runs", "x", "delete"], ["accounts", "x", "extra"]];
  for (const path of paths) assert.equal((await proxyBackend(request(), path)).status, 404);
  assert.equal((await proxyBackend(request("accounts", "PUT"), ["accounts"])).status, 404);
  assert.equal((await proxyBackend(request("accounts?url=https://evil.example"), ["accounts"])).status, 400);
  assert.equal(called, false);
});

test("all contract endpoints go only to the configured backend with server-owned headers", async () => {
  const routes = [
    ["GET", ["accounts"], "/accounts/"], ["POST", ["accounts"], "/accounts/"],
    ["GET", ["accounts", "account-1"], "/accounts/account-1"], ["PATCH", ["accounts", "account-1"], "/accounts/account-1"],
    ["PUT", ["accounts", "account-1", "email-workflow"], "/accounts/account-1/email-workflow"],
    ["DELETE", ["accounts", "account-1"], "/accounts/account-1"],
    ["GET", ["accounts", "account-1", "knowledge-base"], "/accounts/account-1/knowledge-base"],
    ["DELETE", ["accounts", "account-1", "knowledge-base"], "/accounts/account-1/knowledge-base"],
    ["DELETE", ["accounts", "account-1", "knowledge-base", "entry-1"], "/accounts/account-1/knowledge-base/entry-1"],
    ["GET", ["runs"], "/runs/"], ["GET", ["runs", "events"], "/runs/events"],
    ["DELETE", ["runs", "run-1"], "/runs/run-1"],
    ["GET", ["runs", "account-1", "history"], "/runs/account-1/history"],
    ["POST", ["runs", "account-1", "trigger"], "/runs/account-1/trigger"],
    ["POST", ["runs", "account-1", "fresh-start"], "/runs/account-1/fresh-start"],
    ["POST", ["runs", "account-1", "continue-link"], "/runs/account-1/continue-link"],
    ["POST", ["runs", "run-1", "retry"], "/runs/run-1/retry"],
  ];
  for (const [method, path, upstream] of routes) {
    let seen;
    global.fetch = async (url, options) => {
      seen = { url: url.href, options };
      if (method === "DELETE") return new Response(null, { status: 204 });
      return Response.json(path[0] === "accounts" && path[2] === "knowledge-base" ? [{ id: "entry-1", question_text: "Question", answer: "A" }] : path[0] === "accounts" ? { id: "account-1", has_cookies: true, cookies: ["private"], encrypted_cookies: "private" } : { message: "Queued", run_id: "run-1", account_id: "account-1", status: "queued" }, { headers: { "set-cookie": "private", "x-api-key": "private" } });
    };
    const body = ["PATCH", "POST", "PUT"].includes(method) ? '{"url":"https://survey.example"}' : undefined;
    const response = await proxyBackend(request(path.join("/"), method, { cookie: "browser-session", "x-api-key": "attacker", origin: "http://localhost:3000" }, body), path);
    assert.equal(response.status, method === "DELETE" ? 204 : 200);
    assert.equal(seen.url, "http://backend.invalid:8000" + upstream);
    assert.equal(seen.options.headers["x-api-key"], "server-only-test-key");
    assert.equal(seen.options.headers.authorization, undefined);
    assert.equal(seen.options.headers.cookie, undefined);
    assert.equal(seen.options.body, body);
    assert.equal(seen.options.redirect, "manual");
    assert.equal(seen.options.cache, "no-store");
    assert.equal(response.headers.get("set-cookie"), null);
    assert.equal(response.headers.get("x-api-key"), null);
    const output = await response.text();
    assert.equal(output.includes("private"), false);
  }
});

test("redirects cannot forward the API key or a Location header", async () => {
  let calls = 0;
  global.fetch = async (_, options) => {
    calls++;
    assert.equal(options.redirect, "manual");
    return new Response(null, { status: 307, headers: { location: "https://evil.example/collect" } });
  };
  const response = await proxyBackend(request(), ["accounts"]);
  assert.equal(response.status, 502);
  assert.equal(response.headers.get("location"), null);
  assert.equal(calls, 1);
});

test("cross-origin mutations and non-JSON bodies are rejected without contacting backend", async () => {
  let called = false;
  global.fetch = async () => { called = true; return Response.json({}); };
  for (const headers of [{ origin: "https://evil.example" }, { "sec-fetch-site": "cross-site" }]) {
    assert.equal((await proxyBackend(request("accounts", "POST", headers, "{}"), ["accounts"])).status, 403);
  }
  assert.equal((await proxyBackend(request("accounts", "POST", { "Content-Type": "text/plain" }, "{}"), ["accounts"])).status, 415);
  assert.equal(called, false);
});

test("missing API key and unsafe backend configuration fail without fetch", async () => {
  let called = false;
  global.fetch = async () => { called = true; return Response.json({}); };
  delete process.env.API_KEY;
  assert.equal((await proxyBackend(request(), ["accounts"])).status, 503);
  process.env.API_KEY = "server-only-test-key";
  for (const url of ["file:///etc/passwd", "https://user:password@host.example", "https://host.example/path", "https://host.example/?target=evil", "not a URL"]) {
    process.env.API_URL = url;
    assert.equal((await proxyBackend(request(), ["accounts"])).status, 503);
  }
  assert.equal(called, false);
});

test("standalone mutations use public Host without trusting forwarded-host overrides", async () => {
  let calls = 0;
  global.fetch = async () => { calls++; return Response.json({ id: "account-1" }); };
  const fromProxy = new Request("http://internal-container:3000/api/backend/accounts/account-1", {
    method: "PATCH", headers: { authorization, "content-type": "application/json",
      host: "surveys.example", origin: "https://surveys.example" }, body: "{}",
  });
  assert.equal((await proxyBackend(fromProxy, ["accounts", "account-1"])).status, 200);
  const forged = new Request("http://internal-container:3000/api/backend/accounts/account-1", {
    method: "PATCH", headers: { authorization, "content-type": "application/json",
      host: "surveys.example", origin: "https://evil.example", "x-forwarded-host": "evil.example" }, body: "{}",
  });
  assert.equal((await proxyBackend(forged, ["accounts", "account-1"])).status, 403);
  assert.equal(calls, 1);
});

test("Compose API_URL is primary and BACKEND_URL remains a fallback", async () => {
  let target;
  global.fetch = async (url) => { target = url.href; return Response.json([]); };
  process.env.API_URL = "http://api:8000";
  process.env.BACKEND_URL = "http://fallback.invalid:8000";
  assert.equal((await proxyBackend(request(), ["accounts"])).status, 200);
  assert.equal(target, "http://api:8000/accounts/");
  delete process.env.API_URL;
  assert.equal((await proxyBackend(request(), ["accounts"])).status, 200);
  assert.equal(target, "http://fallback.invalid:8000/accounts/");
});

test("upstream validation input, network exceptions and non-JSON responses are not exposed", async () => {
  global.fetch = async () => Response.json({ detail: [{ input: { cookies: "private-session" } }] }, { status: 422 });
  const response = await proxyBackend(request(), ["accounts"]);
  assert.equal(response.status, 422);
  assert.equal((await response.text()).includes("private-session"), false);
  global.fetch = async () => { throw new Error("secret in upstream error"); };
  const failed = await proxyBackend(request(), ["accounts"]);
  assert.equal(failed.status, 502);
  assert.equal((await failed.text()).includes("secret"), false);
  global.fetch = async () => new Response("<html>not JSON</html>");
  assert.equal((await proxyBackend(request(), ["accounts"])).status, 502);
});



test("knowledge-base search is allowlisted and remains account-scoped", async () => {
  let seen;
  global.fetch = async (url) => { seen = url.href; return Response.json([]); };
  const response = await proxyBackend(request("accounts/account-1/knowledge-base?search=monthly%20income"),
    ["accounts", "account-1", "knowledge-base"]);
  assert.equal(response.status, 200);
  assert.equal(seen, "http://backend.invalid:8000/accounts/account-1/knowledge-base?search=monthly+income");
  let called = false;
  global.fetch = async () => { called = true; return Response.json([]); };
  const rejected = await proxyBackend(request("accounts/account-1/knowledge-base?account_id=account-2"),
    ["accounts", "account-1", "knowledge-base"]);
  assert.equal(rejected.status, 400);
  assert.equal(called, false);
});

test("catch-all route exports PUT for Gmail invitation monitoring", async () => {
  assert.equal(typeof route.PUT, "function");
  let seen;
  global.fetch = async (url, options) => {
    seen = { url: url.href, method: options.method, body: options.body };
    return Response.json({ id: "account-1", adapter: { email_workflow_enabled: true }, has_cookies: true });
  };
  const body = JSON.stringify({ enabled: true, email: "person@gmail.com" });
  const response = await route.PUT(request("accounts/account-1/email-workflow", "PUT", {}, body), {
    params: Promise.resolve({ path: ["accounts", "account-1", "email-workflow"] }),
  });
  assert.equal(response.status, 200);
  assert.deepEqual(seen, {
    url: "http://backend.invalid:8000/accounts/account-1/email-workflow",
    method: "PUT",
    body,
  });
});

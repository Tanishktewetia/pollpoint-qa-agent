// Run after one production build. Every HTTP request stays on loopback.
const { spawn } = require("node:child_process");
const http = require("node:http");
const net = require("node:net");
const path = require("node:path");
const assert = require("node:assert/strict");

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const root = path.resolve(__dirname, "..");
const authorization = "Basic " + Buffer.from("smoke-user:smoke-password").toString("base64");
const fixture = {
  id: "account-1", url: "https://survey.example/", is_active: false, has_cookies: true,
  next_run_at: null, profile: {}, adapter: { readiness_selector: '[data-ready="true"]', settle_ms: 0 },
};

async function listen(server) {
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  return server.address().port;
}
async function close(server) {
  server.closeAllConnections?.();
  await new Promise((resolve) => server.close(resolve));
}
async function smoke(configured, backendPort, seen) {
  const probe = net.createServer();
  const port = await listen(probe);
  await close(probe);
  const child = spawn(process.execPath, [path.join(root, ".next/standalone/server.js")], {
    cwd: root, windowsHide: true, stdio: ["ignore", "pipe", "pipe"],
    env: { ...process.env, NODE_ENV: "production", NEXT_TELEMETRY_DISABLED: "1", HOSTNAME: "127.0.0.1", PORT: String(port),
      DASHBOARD_USERNAME: configured ? "smoke-user" : "", DASHBOARD_PASSWORD: configured ? "smoke-password" : "",
      API_KEY: "smoke-only-api-key", API_URL: "", BACKEND_URL: `http://127.0.0.1:${backendPort}` },
  });
  let output = "";
  child.stdout.on("data", (chunk) => { output += chunk; });
  child.stderr.on("data", (chunk) => { output += chunk; });
  const base = `http://127.0.0.1:${port}`;
  const get = (route, headers = {}) => fetch(base + route, { headers, signal: AbortSignal.timeout(10000) });
  try {
    let ready = false;
    for (let i = 0; i < 100; i++) {
      if (child.exitCode !== null) throw new Error("Standalone startup failed: " + output);
      try { await get("/"); ready = true; break; } catch { await delay(100); }
    }
    assert.equal(ready, true, "Standalone server started");
    const denied = await get("/accounts/new");
    assert.equal(denied.status, configured ? 401 : 503);
    if (!configured) {
      assert.equal((await get("/api/backend/accounts")).status, 503);
      console.log("PASS: production pages and API fail closed without credentials");
      return;
    }
    assert.match(denied.headers.get("www-authenticate"), /^Basic/);
    const bypass = { "x-middleware-subrequest": "src/proxy:src/proxy:src/proxy:src/proxy:src/proxy" };
    assert.equal((await get("/api/backend/accounts", bypass)).status, 401);
    assert.equal((await (await get("/accounts/new", bypass)).text()).includes("Dashboard address"), false);
    const headers = { authorization };
    const page = await get("/accounts/new", headers);
    assert.equal(page.status, 200);
    const html = await page.text();
    assert.match(html, /Conditional fields ready/);
    assert.match(html, /id="settle-ms"/);
    assert.match(html, /aria-describedby="settle-help"/);
    assert.match(html, /value="1500"/);
    assert.equal(html.includes("smoke-only-api-key"), false);
    assert.equal(html.includes("smoke-password"), false);
    assert.equal((await get("/accounts/account-1/edit", headers)).status, 200);
    assert.equal((await get("/runs", headers)).status, 200);
    assert.equal((await get("/api/backend/admin", headers)).status, 404);
    const account = await get("/api/backend/accounts/account-1", headers);
    assert.equal(account.status, 200);
    assert.deepEqual((await account.json()).adapter, fixture.adapter);
    const patch = await fetch(base + "/api/backend/accounts/account-1", {
      method: "PATCH", headers: { ...headers, "Content-Type": "application/json", Origin: base },
      body: JSON.stringify({ adapter: fixture.adapter }), signal: AbortSignal.timeout(10000),
    });
    assert.equal(patch.status, 200, await patch.text());
    assert.deepEqual(JSON.parse(seen.at(-1).body), { adapter: fixture.adapter });
    for (const request of seen) {
      assert.equal(request.headers["x-api-key"], "smoke-only-api-key");
      assert.equal(request.headers.authorization, undefined);
      assert.equal(request.headers.cookie, undefined);
    }
    console.log("PASS: protected pages, async edit/API params, readiness controls, BACKEND_URL fallback, and authenticated proxy forwarding");
  } finally {
    child.kill();
    await new Promise((resolve) => { if (child.exitCode !== null) resolve(); else child.once("exit", resolve); });
  }
}

(async () => {
  const seen = [];
  const backend = http.createServer(async (request, response) => {
    let body = "";
    for await (const chunk of request) body += chunk;
    seen.push({ headers: request.headers, body });
    response.writeHead(200, { "Content-Type": "application/json" });
    response.end(JSON.stringify(fixture));
  });
  const port = await listen(backend);
  try { await smoke(false, port, seen); await smoke(true, port, seen); }
  finally { await close(backend); }
})().catch((error) => { console.error(error); process.exitCode = 1; });

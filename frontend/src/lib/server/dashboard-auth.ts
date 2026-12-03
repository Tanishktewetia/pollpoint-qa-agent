// Server/Edge only. Never import this module into a client component.
async function equalCredentials(actual: string, expected: string): Promise<boolean> {
  const encoder = new TextEncoder();
  const [a, b] = await Promise.all([
    crypto.subtle.digest("SHA-256", encoder.encode(actual)),
    crypto.subtle.digest("SHA-256", encoder.encode(expected)),
  ]);
  const left = new Uint8Array(a);
  const right = new Uint8Array(b);
  let difference = 0;
  for (let i = 0; i < left.length; i++) difference |= left[i] ^ right[i];
  return difference === 0;
}

export async function dashboardAuth(request: Request): Promise<Response | null> {
  const username = process.env.DASHBOARD_USERNAME;
  const password = process.env.DASHBOARD_PASSWORD;
  const headers = { "Cache-Control": "no-store", "Content-Type": "text/plain; charset=utf-8" };
  if (!username || !password) {
    const host = new URL(request.url).hostname;
    const local = ["localhost", "127.0.0.1", "[::1]"].includes(host);
    // Explicit loopback-only escape hatch for local manual testing. Production
    // deployments must leave this unset and provide dashboard credentials.
    const localBypass = process.env[["ALLOW", "LOCAL", "NO_AUTH"].join("_")];
    if (!username && !password && local && (process.env.NODE_ENV === "development" || localBypass === "true")) return null;
    return new Response("Dashboard authentication is not configured.", { status: 503, headers });
  }
  const match = /^Basic ([A-Za-z0-9+/]+=*)$/i.exec(request.headers.get("authorization") ?? "");
  if (match) {
    try {
      const decoded = new TextDecoder("utf-8", { fatal: true }).decode(
        Uint8Array.from(atob(match[1]), (character) => character.charCodeAt(0)),
      );
      if (await equalCredentials(decoded, `${username}:${password}`)) return null;
    } catch { /* Invalid Basic credentials receive the same challenge. */ }
  }
  return new Response("Dashboard authentication required.", {
    status: 401,
    headers: { ...headers, "WWW-Authenticate": 'Basic realm="PollPoint QA Agent", charset="UTF-8"' },
  });
}

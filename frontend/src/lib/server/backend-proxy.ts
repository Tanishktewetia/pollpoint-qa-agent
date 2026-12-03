import { dashboardAuth } from "./dashboard-auth";

const failure = (status: number, message: string) => Response.json(
  { message }, { status, headers: { "Cache-Control": "no-store" } },
);

function permittedPath(path: string[], method: string): string | null {
  if (!path.every((part) => /^[A-Za-z0-9_-]+$/.test(part))) return null;
  const [resource, id, action] = path;
  if (path.length === 1) {
    if (resource === "accounts" && ["GET", "POST"].includes(method)) return "/accounts/";
    if (resource === "runs" && method === "GET") return "/runs/";
  }
  if (resource === "accounts" && path.length === 2 && id && ["GET", "PATCH", "DELETE"].includes(method)) {
    return `/accounts/${id}`;
  }
  if (resource === "accounts" && path.length === 3 && id && action === "email-workflow" && method === "PUT") {
    return `/accounts/${id}/email-workflow`;
  }
  if (resource === "accounts" && id && action === "knowledge-base" && path.length === 3 && ["GET", "DELETE"].includes(method)) {
    return `/accounts/${id}/knowledge-base`;
  }
  if (resource === "accounts" && id && action === "knowledge-base" && path.length === 4 && method === "DELETE") {
    return `/accounts/${id}/knowledge-base/${path[3]}`;
  }
  if (resource === "runs" && id === "events" && path.length === 2 && method === "GET") {
    return "/runs/events";
  }
  if (resource === "runs" && path.length === 3 && id && action === "continue-link" && method === "POST") {
    return `/runs/${id}/continue-link`;
  }
  if (resource === "runs" && path.length === 2 && id && ["GET", "DELETE"].includes(method)) {
    return `/runs/${id}`;
  }
  if (resource === "runs" && path.length === 3 && id) {
    if (action === "history" && method === "GET") return `/runs/${id}/history`;
    if (action === "trigger" && method === "POST") return `/runs/${id}/trigger`;
    if (action === "fresh-start" && method === "POST") return `/runs/${id}/fresh-start`;
    if (action === "retry" && method === "POST") return `/runs/${id}/retry`;
    if (action === "cancel" && method === "POST") return `/runs/${id}/cancel`;
  }
  if (resource === "system" && path.length === 2) {
    if (["worker-status", "overview"].includes(id) && method === "GET") return `/system/${id}`;
    if (["kill-workers", "start-worker", "restart-worker"].includes(id) && method === "POST") {
      return `/system/${id}`;
    }
  }
  return null;
}

export async function proxyBackend(request: Request, path: string[]): Promise<Response> {
  // Recheck here so API protection does not depend only on middleware execution.
  const denied = await dashboardAuth(request);
  if (denied) return denied;
  const route = permittedPath(path, request.method);
  if (!route) return failure(404, "Unknown backend endpoint.");
  const requestUrl = new URL(request.url);
  const knowledgeSearch = path[0] === "accounts" && path[2] === "knowledge-base" && path.length === 3 && request.method === "GET";
  if (requestUrl.search && (!knowledgeSearch || [...requestUrl.searchParams.keys()].some((key) => key !== "search"))) {
    return failure(400, "Query parameters are not supported.");
  }
  const searchTerm = requestUrl.searchParams.get("search");
  if (searchTerm && searchTerm.length > 200) return failure(400, "Search term is too long.");
  if (request.method !== "GET") {
    const origin = request.headers.get("origin");
    // Next standalone may construct request.url with its internal bind hostname.
    // Host is the browser-facing authority (also preserved by the Caddy proxy).
    // Do not trust a caller-supplied X-Forwarded-Host to authorize mutations.
    const publicHost = request.headers.get("host") || requestUrl.host;
    let sameOrigin = !origin;
    if (origin) {
      try {
        const source = new URL(origin);
        sameOrigin = ["http:", "https:"].includes(source.protocol) && source.host === publicHost &&
          !source.username && !source.password;
      } catch { sameOrigin = false; }
    }
    if (!sameOrigin || request.headers.get("sec-fetch-site") === "cross-site") {
      return failure(403, "Cross-origin requests are not permitted.");
    }
    if (request.method !== "DELETE" && !request.headers.get("content-type")?.toLowerCase().startsWith("application/json")) {
      return failure(415, "Use application/json.");
    }
  }
  const apiKey = process.env.API_KEY;
  if (!apiKey) return failure(503, "Backend authentication is not configured.");
  let target: URL;
  try {
    const base = new URL(process.env.API_URL || process.env.BACKEND_URL || "http://127.0.0.1:8000");
    if (!["http:", "https:"].includes(base.protocol) || base.username || base.password ||
        base.search || base.hash || base.pathname !== "/") throw new Error("Invalid backend origin");
    target = new URL(route, base.origin);
    if (searchTerm) target.searchParams.set("search", searchTerm);
  } catch {
    return failure(503, "Backend address is not configured correctly.");
  }
  try {
    const body = ["POST", "PATCH", "PUT"].includes(request.method) ? await request.text() : undefined;
    const response = await fetch(target, {
      method: request.method,
      headers: { "x-api-key": apiKey, "Content-Type": "application/json", Accept: "application/json" },
      body: body || undefined,
      redirect: "manual", // Never forward the secret to a redirect destination.
      cache: "no-store",
      ...(path[0] === "runs" && path[1] === "events" ? {} : { signal: AbortSignal.timeout(30_000) }),
    });
    if (response.status >= 300 && response.status < 400) return failure(502, "Unexpected backend redirect.");
    // Never relay upstream headers or validation errors containing secret inputs.
    if (!response.ok) return failure(response.status, response.status === 503
      ? "Backend not ready; check the database migration, service-role credentials and cookie encryption key."
      : "The backend could not complete this request.");
    if (response.status === 204) return new Response(null, { status: 204, headers: { "Cache-Control": "no-store" } });
    if (path[0] === "runs" && path[1] === "events") {
      return new Response(response.body, { status: response.status, headers: {
        "Content-Type": "text/event-stream", "Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no",
      } });
    }
    let data: unknown = await response.json();
    if (path[0] === "accounts" && (path.length <= 2 || path[2] === "email-workflow")) {
      const accountKeys = ["id", "url", "is_active", "profile", "profile_context", "answer_policy", "schedule", "adapter",
        "max_questions", "max_pages", "has_cookies", "next_run_at", "created_at"];
      const publicAccount = (value: unknown) => {
        if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("Invalid account response");
        return Object.fromEntries(Object.entries(value).filter(([key]) => accountKeys.includes(key)));
      };
      data = Array.isArray(data) ? data.map(publicAccount) : publicAccount(data);
    }
    return Response.json(data, { status: response.status, headers: { "Cache-Control": "no-store" } });
  } catch {
    return failure(502, "The backend is unavailable or returned an invalid response.");
  }
}

import { readFile } from "node:fs/promises";
import { dashboardAuth } from "@/lib/server/dashboard-auth";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const headers = { "Cache-Control": "no-store" };

/**
 * Startup and health state published by the Windows desktop launcher.
 * It contains step names and plain status text only, never configuration.
 * Server deployments have no launcher and always report "ready".
 */
export async function GET(request: Request): Promise<Response> {
  const denied = await dashboardAuth(request);
  if (denied) return denied;
  const file = process.env.SURVEY_AGENT_STATUS_FILE;
  if (!file) return Response.json({ desktop: false, phase: "ready", message: "", error: null, steps: [] }, { headers });
  try {
    const status = JSON.parse(await readFile(file, "utf8"));
    const steps = Array.isArray(status.steps) ? status.steps : [];
    return Response.json({
      desktop: true,
      phase: typeof status.phase === "string" ? status.phase : "starting",
      message: typeof status.message === "string" ? status.message : "",
      error: typeof status.error === "string" ? status.error : null,
      steps: steps.map((step: Record<string, unknown>) => ({
        key: String(step.key ?? ""),
        label: String(step.label ?? ""),
        state: String(step.state ?? "pending"),
        detail: String(step.detail ?? ""),
      })),
    }, { headers });
  } catch {
    // The launcher replaces the file atomically; a missing file means it is still starting.
    return Response.json({ desktop: true, phase: "starting", message: "Starting PollPoint QA Agent", error: null, steps: [] }, { headers });
  }
}

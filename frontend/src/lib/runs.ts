import type { RunLog, RunStatus } from "./api";
import type { Tone } from "@/components/ui/primitives";
import { timeValue } from "./utils";

/** What a run means to the operator, which is more specific than its stored status. */
export type RunState = RunStatus | "retry_scheduled" | "retried";

export interface AutoRetry {
  attempt: number;
  maxAttempts: number;
  notBefore: number;
  reason: string;
}

/** The automatic-retry marker carried by a run that is itself a retry. */
export function autoRetry(run: Pick<RunLog, "audit_log">): AutoRetry | null {
  for (const entry of run.audit_log ?? []) {
    const info = entry?.auto_retry;
    if (info && typeof info === "object" && !Array.isArray(info)) {
      const data = info as Record<string, unknown>;
      return {
        attempt: Number(data.attempt) || 1,
        maxAttempts: Number(data.max_attempts) || 0,
        notBefore: timeValue(data.not_before),
        reason: typeof data.reason === "string" ? data.reason : "",
      };
    }
  }
  return null;
}

/** A stopped run that a later run continues no longer needs anyone's attention. */
export function isContinued(run: RunLog, runs: RunLog[]): boolean {
  return runs.some((other) => other.retry_of_run_id === run.id);
}

export function runState(run: RunLog, runs: RunLog[] = [], now = Date.now()): RunState {
  if (run.status === "queued") {
    const retry = autoRetry(run);
    if (retry && retry.notBefore > now) return "retry_scheduled";
  }
  if ((run.status === "needs_review" || run.status === "failed") && isContinued(run, runs)) return "retried";
  return run.status;
}

export const runStateLabels: Record<RunState, string> = {
  queued: "Queued",
  in_progress: "Running",
  success: "Completed",
  no_survey: "No survey",
  needs_review: "Needs attention",
  failed: "Failed",
  retry_scheduled: "Retry scheduled",
  retried: "Retried",
};

export const runStateTones: Record<RunState, Tone> = {
  queued: "info",
  in_progress: "primary",
  success: "success",
  no_survey: "neutral",
  needs_review: "warning",
  failed: "danger",
  retry_scheduled: "info",
  retried: "neutral",
};

export const isActive = (run?: Pick<RunLog, "status"> | null) =>
  run?.status === "queued" || run?.status === "in_progress";

/** Newest run per account. */
export function latestRuns(runs: RunLog[]): Record<string, RunLog> {
  const latest: Record<string, RunLog> = {};
  for (const run of runs) {
    const current = latest[run.account_id];
    if (!current || timeValue(run.ran_at) > timeValue(current.ran_at)) latest[run.account_id] = run;
  }
  return latest;
}

/** Accounts whose most recent run stopped and nothing is retrying it. */
export function attentionRuns(runs: RunLog[]): RunLog[] {
  return Object.values(latestRuns(runs))
    .filter((run) => run.status === "needs_review" || run.status === "failed")
    .sort((a, b) => timeValue(b.ran_at) - timeValue(a.ran_at));
}

export function formatDuration(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  if (hours) return `${hours}h ${String(minutes).padStart(2, "0")}m`;
  if (minutes) return `${minutes}m ${String(rest).padStart(2, "0")}s`;
  return `${rest}s`;
}

export function runDuration(run: RunLog, now = Date.now()): number | null {
  const start = timeValue(run.started_at);
  if (!start) return null;
  const end = isActive(run) ? now : timeValue(run.finished_at);
  return end ? (end - start) / 1000 : null;
}

/** "in 2m 05s" until the retry may start; empty once it is due. */
export function retryCountdown(retry: AutoRetry, now = Date.now()): string {
  const remaining = (retry.notBefore - now) / 1000;
  return remaining > 0 ? `in ${formatDuration(remaining)}` : "";
}

/** How a run was started, from the first entry of its activity log. */
export function runTrigger(run: Pick<RunLog, "audit_log" | "retry_of_run_id">): string {
  const retry = autoRetry(run);
  if (retry) return `Automatic retry ${retry.attempt}${retry.maxAttempts ? ` of ${retry.maxAttempts}` : ""}`;
  for (const entry of run.audit_log ?? []) {
    if (entry?.trigger === "email") return "Email invitation";
    if (entry?.trigger === "manual_link") return "Survey link";
    if (entry?.message === "Scheduled check started") return "Schedule";
    if (entry?.message === "Manual run triggered") return run.retry_of_run_id ? "Manual retry" : "Manual";
  }
  return run.retry_of_run_id ? "Retry" : "—";
}

/** Points a run earned: the run total when it finished, else the sum of per-survey gains. */
export function runPointsEarned(run: Pick<RunLog, "audit_log">): number | null {
  let total: number | null = null;
  let sum: number | null = null;
  for (const entry of run.audit_log ?? []) {
    if (Number.isSafeInteger(entry?.points_earned_total)) total = Number(entry.points_earned_total);
    else if (Number.isSafeInteger(entry?.points_earned)) sum = (sum ?? 0) + Number(entry.points_earned);
  }
  return total ?? sum;
}

export function formatPoints(points: number): string {
  return `${points > 0 ? "+" : ""}${points.toLocaleString()}`;
}

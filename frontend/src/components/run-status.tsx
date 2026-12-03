import { Pill } from "@/components/ui/primitives";
import type { RunLog } from "@/lib/api";
import { autoRetry, runState, runStateLabels, runStateTones } from "@/lib/runs";

export { runStateLabels as runStatusLabels };

/** Status pill for a run. Pass the surrounding runs so retried runs read as "Retried". */
export function RunStatusBadge({ run, runs, now }: { run: RunLog; runs?: RunLog[]; now?: number }) {
  const state = runState(run, runs ?? [], now);
  const retry = autoRetry(run);
  const suffix = retry && (state === "retry_scheduled" || state === "queued" || state === "in_progress")
    ? ` · retry ${retry.attempt}${retry.maxAttempts ? `/${retry.maxAttempts}` : ""}` : "";
  return (
    <Pill tone={runStateTones[state]} pulse={state === "in_progress"} title={run.review_reason || run.error || undefined}>
      {runStateLabels[state]}{suffix}
    </Pill>
  );
}

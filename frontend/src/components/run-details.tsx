import Link from "next/link";
import type { RunLog } from "@/lib/api";
import { formatDate } from "@/lib/utils";

const value = (entry: unknown) => (typeof entry === "string" ? entry : JSON.stringify(entry, null, 2));

/** Identifiers, outcome explanation and the complete recorded log of one run. */
export function RunDetails({ run, continued = false }: { run: RunLog; continued?: boolean }) {
  const audit = run.audit_log ?? [];
  return (
    <div className="space-y-4 text-sm">
      <dl className="rounded-md border bg-field px-3 py-1.5">
        <div className="kv"><dt>Run ID</dt><dd className="font-mono text-xs">{run.id}</dd></div>
        <div className="kv"><dt>Account ID</dt><dd className="font-mono text-xs">{run.account_id}</dd></div>
        <div className="kv"><dt>Queued</dt><dd>{formatDate(run.ran_at, "MMM d, yyyy · HH:mm:ss")}</dd></div>
        <div className="kv"><dt>Started</dt><dd>{formatDate(run.started_at, "MMM d, yyyy · HH:mm:ss")}</dd></div>
        <div className="kv"><dt>Finished</dt><dd>{formatDate(run.finished_at, "MMM d, yyyy · HH:mm:ss")}</dd></div>
        <div className="kv"><dt>Worker claims</dt><dd>{run.attempts ?? "Not reported"}</dd></div>
        {run.retry_of_run_id && <div className="kv"><dt>Continues run</dt><dd className="font-mono text-xs">{run.retry_of_run_id}</dd></div>}
      </dl>

      {run.status === "needs_review" && !continued && (
        <div className="space-y-2 rounded-md border border-warning/30 bg-warning/10 p-3 text-xs leading-[18px]">
          <p className="text-sm font-semibold text-warning">This run needs attention</p>
          <p className="text-foreground/90">
            Recoverable stops are retried automatically. This one was not, or its retries were used up, so check the reason
            below and the survey site, then fix the account or retry. The account&apos;s schedule is not changed by this result.
          </p>
          <Link className="inline-block font-medium text-primary hover:underline" href={`/accounts/${encodeURIComponent(run.account_id)}/edit`}>Edit account</Link>
        </div>
      )}
      {run.review_reason && (
        <div className="rounded-md border bg-field p-3">
          <p className="eyebrow mb-1">Reason</p>
          <p className="whitespace-pre-wrap break-words text-foreground">{run.review_reason}</p>
        </div>
      )}
      {run.error && (
        <div className="rounded-md border border-danger/30 bg-danger/10 p-3">
          <p className="eyebrow mb-1 text-danger">Error</p>
          <p className="whitespace-pre-wrap break-words text-foreground">{run.error}</p>
        </div>
      )}

      <div>
        <p className="eyebrow mb-2">Recorded log · {audit.length} entries</p>
        {audit.length === 0 ? <p className="text-xs text-muted-foreground">Nothing has been recorded for this run.</p> : (
          <ol className="space-y-1.5">
            {audit.map((entry, index) => (
              <li key={index} className="rounded-md border bg-field">
                <details>
                  <summary className="flex cursor-pointer items-center gap-2 px-3 py-2 text-xs hover:bg-accent/40">
                    <span className="w-6 shrink-0 text-right font-mono text-muted-foreground">{index + 1}</span>
                    <span className="min-w-0 flex-1 truncate text-foreground">{value(entry.message ?? entry.question ?? "Entry")}</span>
                    {entry.answer !== undefined && <span className="max-w-[40%] shrink-0 truncate font-mono text-primary">{value(entry.answer)}</span>}
                  </summary>
                  <dl className="space-y-1.5 border-t px-3 py-2">
                    {Object.entries(entry).map(([key, item]) => (
                      <div key={key}>
                        <dt className="text-2xs font-medium uppercase tracking-wide text-muted-foreground">{key.replace(/_/g, " ")}</dt>
                        <dd className="whitespace-pre-wrap break-words font-mono text-xs text-foreground/90">{value(item)}</dd>
                      </div>
                    ))}
                  </dl>
                </details>
              </li>
            ))}
          </ol>
        )}
      </div>
    </div>
  );
}

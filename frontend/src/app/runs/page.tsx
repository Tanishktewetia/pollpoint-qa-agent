"use client";

import { useEffect, useMemo, useState } from "react";
import { Activity, AlertTriangle, ChevronLeft, ChevronRight, Eraser, Loader2, Trash2 } from "lucide-react";
import { apiErrorMessage, deleteRun, type RunLog } from "@/lib/api";
import { useAccounts, useNow, useRuns } from "@/lib/queries";
import { autoRetry, formatDuration, formatPoints, isActive, retryCountdown, runDuration, runPointsEarned, runState, runStateLabels, type RunState } from "@/lib/runs";
import { accountLabels, formatDate, timeValue } from "@/lib/utils";
import { useActivityWindows } from "@/components/activity-windows";
import { RunStatusBadge } from "@/components/run-status";
import { Button } from "@/components/ui/button";
import { NativeSelect } from "@/components/ui/form";
import { useConfirm } from "@/components/ui/overlay";
import { EmptyState, Notice, PageHeader, Skeleton } from "@/components/ui/primitives";
import { useToast } from "@/components/ui/use-toast";

const PAGE_SIZE = 25;
const FILTERS: Array<"all" | RunState> = ["all", "in_progress", "queued", "retry_scheduled", "success", "no_survey", "needs_review", "failed", "retried"];

export default function RunsPage() {
  const runs = useRuns();
  const accounts = useAccounts();
  const confirm = useConfirm();
  const { toast } = useToast();
  const [stateFilter, setStateFilter] = useState<"all" | RunState>("all");
  const [accountFilter, setAccountFilter] = useState("all");
  const { openActivity, closeActivity, isOpen } = useActivityWindows();
  const [page, setPage] = useState(1);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [clearing, setClearing] = useState(false);

  useEffect(() => { const account = new URLSearchParams(window.location.search).get("account"); if (account) setAccountFilter(account); }, []);
  const allRuns = useMemo(() => runs.data ?? [], [runs.data]);
  const labels = useMemo(() => accountLabels(accounts.data ?? []), [accounts.data]);
  const byId = useMemo(() => Object.fromEntries((accounts.data ?? []).map((account) => [account.id, account])), [accounts.data]);
  const live = allRuns.filter(isActive).length;
  const now = useNow(live > 0);
  const filtered = useMemo(() => allRuns
    .filter((run) => accountFilter === "all" || run.account_id === accountFilter)
    .filter((run) => stateFilter === "all" || runState(run, allRuns, now) === stateFilter)
    .sort((a, b) => timeValue(b.ran_at) - timeValue(a.ran_at)),
  // The clock only matters for the "retry scheduled" boundary; avoid re-sorting every second.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  [allRuns, accountFilter, stateFilter]);
  const pages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  useEffect(() => setPage((current) => Math.min(current, pages)), [pages]);
  const visible = filtered.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);
  const finished = allRuns.filter((run) => !isActive(run));
  const accountName = (id: string) => labels[id]?.title ?? "Deleted account";

  const remove = async (run: RunLog) => {
    if (!(await confirm({ title: "Delete this run?", confirmLabel: "Delete run", tone: "danger", description: "The run and its activity log are removed permanently." }))) return;
    setBusyId(run.id);
    try { await deleteRun(run.id); closeActivity(run.id); await runs.refetch(); }
    catch (error) { toast({ title: "The run could not be deleted", description: apiErrorMessage(error), variant: "destructive" }); }
    finally { setBusyId(null); }
  };
  const clearFinished = async () => {
    if (!(await confirm({ title: `Delete ${finished.length} finished run${finished.length === 1 ? "" : "s"}?`, confirmLabel: "Delete history", tone: "danger", description: "Run history and activity logs are removed permanently. Active runs, accounts and knowledge bases are kept." }))) return;
    setClearing(true);
    try { await Promise.all(finished.map((run) => deleteRun(run.id))); finished.forEach((run) => closeActivity(run.id)); toast({ title: "Run history cleared" }); }
    catch { toast({ title: "Some runs could not be deleted", variant: "destructive" }); }
    finally { await runs.refetch(); setClearing(false); }
  };

  return (
    <div className="page">
      <PageHeader title="Runs" subtitle="Every check and survey the agent ran, live and past. Select a run to inspect it."
        actions={<>
          <NativeSelect aria-label="Filter by status" value={stateFilter} onChange={(event) => { setStateFilter(event.target.value as "all" | RunState); setPage(1); }} className="w-44">
            {FILTERS.map((value) => <option key={value} value={value}>{value === "all" ? "All statuses" : runStateLabels[value]}</option>)}
          </NativeSelect>
          <NativeSelect aria-label="Filter by account" value={accountFilter} onChange={(event) => { setAccountFilter(event.target.value); setPage(1); }} className="w-60">
            <option value="all">All accounts</option>
            {(accounts.data ?? []).map((account) => <option key={account.id} value={account.id}>{labels[account.id]?.title} · {account.adapter?.email ?? ""}</option>)}
          </NativeSelect>
          <Button variant="secondary" onClick={clearFinished} disabled={clearing || !finished.length}>{clearing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Eraser className="h-3.5 w-3.5" />}Clear history</Button>
        </>} />
      <div className="min-h-0 flex-1 overflow-auto">
        {runs.isError && <div className="p-6"><Notice tone="danger" icon={AlertTriangle}>Runs could not be loaded. Check System to see whether the API and database are running.</Notice></div>}
        {runs.isLoading ? <div className="space-y-2 p-6">{Array.from({ length: 8 }).map((_, index) => <Skeleton key={index} className="h-10 w-full" />)}</div>
          : filtered.length === 0 ? (
            <EmptyState icon={Activity} title={allRuns.length ? "No runs match these filters" : "No runs yet"}
              description={allRuns.length ? "Change the status or account filter to see more." : "Start a run from Accounts, or wait for a schedule to fire."}
              action={allRuns.length ? <Button variant="secondary" onClick={() => { setStateFilter("all"); setAccountFilter("all"); }}>Clear filters</Button> : undefined} />
          ) : (
            <table className="data-table">
              <thead><tr><th>Queued</th><th>Account</th><th>Status</th><th className="text-right">Answered</th><th className="text-right">Points</th><th className="text-right">Duration</th><th>Outcome</th><th /></tr></thead>
              <tbody>
                {visible.map((run) => {
                  const state = runState(run, allRuns, now);
                  const retryInfo = autoRetry(run);
                  const duration = runDuration(run, now);
                  const outcome = state === "retry_scheduled" && retryInfo ? `Starts ${retryCountdown(retryInfo, now) || "now"}`
                    : state === "retried" ? "Continued by a later run" : run.review_reason || run.error || "";
                  return (
                    <tr key={run.id} tabIndex={0} data-selected={isOpen(run.id)} className="cursor-pointer focus-visible:bg-accent/50"
                      onClick={() => openActivity(run)} onKeyDown={(event) => { if (event.key === "Enter") openActivity(run); }}>
                      <td className="whitespace-nowrap font-mono text-xs tabular text-muted-foreground">{formatDate(run.ran_at, "MMM d · HH:mm:ss")}</td>
                      <td className="max-w-[240px]"><p className="truncate text-foreground">{accountName(run.account_id)}</p><p className="truncate text-2xs text-muted-foreground">{byId[run.account_id]?.adapter?.email ?? ""}</p></td>
                      <td><RunStatusBadge run={run} runs={allRuns} now={now} /></td>
                      <td className="text-right font-mono text-xs tabular">{run.questions_answered}</td>
                      <td className="text-right font-mono text-xs tabular">{(() => { const points = runPointsEarned(run); return points == null ? <span className="text-muted-foreground">—</span> : formatPoints(points); })()}</td>
                      <td className="whitespace-nowrap text-right font-mono text-xs tabular text-muted-foreground">{duration == null ? "—" : formatDuration(duration)}</td>
                      <td className="max-w-[360px]"><span className="block truncate text-xs text-muted-foreground" title={outcome}>{outcome || "—"}</span></td>
                      <td className="w-[1%]" onClick={(event) => event.stopPropagation()}>
                        <Button variant="ghost" size="icon-sm" aria-label="Delete run" title={isActive(run) ? "Active runs cannot be deleted" : "Delete run"} disabled={isActive(run) || busyId === run.id || clearing} onClick={() => remove(run)}>
                          {busyId === run.id ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Trash2 className="h-3.5 w-3.5" />}
                        </Button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
      </div>
      <div className="flex h-10 shrink-0 items-center justify-between border-t bg-panel px-6 text-xs text-muted-foreground">
        <span>{filtered.length} run{filtered.length === 1 ? "" : "s"}{live > 0 ? ` · ${live} active` : ""}</span>
        <div className="flex items-center gap-2">
          <span>Page {page} of {pages}</span>
          <Button variant="ghost" size="icon-sm" aria-label="Previous page" disabled={page === 1} onClick={() => setPage(page - 1)}><ChevronLeft className="h-4 w-4" /></Button>
          <Button variant="ghost" size="icon-sm" aria-label="Next page" disabled={page === pages} onClick={() => setPage(page + 1)}><ChevronRight className="h-4 w-4" /></Button>
        </div>
      </div>
    </div>
  );
}

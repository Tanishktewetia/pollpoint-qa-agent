"use client";

import { useMemo, type ElementType, type ReactNode } from "react";
import Link from "next/link";
import { Activity, AlertTriangle, ArrowRight, CalendarClock, CheckCircle2, Clock, Plus, RefreshCcw, ShieldCheck, Users } from "lucide-react";
import { useAccounts, useNow, useRuns, useSystemOverview } from "@/lib/queries";
import { attentionRuns, autoRetry, isActive, retryCountdown, runState } from "@/lib/runs";
import { accountLabels, cn, timeAgo, timeValue } from "@/lib/utils";
import { formatNextCheck } from "@/components/account-row";
import { useActivityWindows } from "@/components/activity-windows";
import { RunStatusBadge } from "@/components/run-status";
import { Button } from "@/components/ui/button";
import { EmptyState, Notice, PageHeader, Skeleton } from "@/components/ui/primitives";

function Kpi({ label, value, detail, icon: Icon, tone }: { label: string; value: ReactNode; detail: string; icon: ElementType; tone?: "warning" | "primary" | "success" }) {
  return (
    <div className="panel px-4 py-3">
      <div className="flex items-center justify-between">
        <p className="text-xs text-muted-foreground">{label}</p>
        <Icon className={cn("h-4 w-4", tone === "warning" ? "text-warning" : tone === "primary" ? "text-primary" : tone === "success" ? "text-success" : "text-muted-foreground")} />
      </div>
      <p className={cn("mt-1.5 text-[22px] font-semibold leading-7 tabular", tone === "warning" ? "text-warning" : "text-foreground")}>{value}</p>
      <p className="mt-0.5 truncate text-2xs text-muted-foreground">{detail}</p>
    </div>
  );
}

export default function OverviewPage() {
  const accounts = useAccounts();
  const runs = useRuns();
  const overview = useSystemOverview();
  const { openActivity: setInspected, isOpen } = useActivityWindows();

  const allRuns = useMemo(() => runs.data ?? [], [runs.data]);
  const labels = useMemo(() => accountLabels(accounts.data ?? []), [accounts.data]);
  const byId = useMemo(() => Object.fromEntries((accounts.data ?? []).map((account) => [account.id, account])), [accounts.data]);
  const active = allRuns.filter(isActive);
  const now = useNow(active.length > 0);
  const attention = attentionRuns(allRuns);
  const recent = useMemo(() => [...allRuns].sort((a, b) => timeValue(b.ran_at) - timeValue(a.ran_at)).slice(0, 9), [allRuns]);
  const finished = allRuns.filter((run) => ["success", "needs_review", "failed"].includes(run.status)).slice(0, 50);
  const succeeded = finished.filter((run) => run.status === "success").length;
  const recovered = allRuns.filter((run) => run.status === "success" && autoRetry(run)).length;
  const upcoming = (accounts.data ?? []).filter((account) => account.is_active && account.next_run_at)
    .sort((a, b) => timeValue(a.next_run_at) - timeValue(b.next_run_at)).slice(0, 6);
  const name = (accountId: string) => labels[accountId] ? `${labels[accountId].title}` : "Account";
  const email = (accountId: string) => byId[accountId]?.adapter?.email ?? "";
  const maxRetries = overview.data?.automation.auto_retry_max_attempts;

  if (accounts.isLoading) {
    return <div className="page"><PageHeader title="Overview" /><div className="page-body space-y-4"><div className="grid grid-cols-5 gap-3">{Array.from({ length: 5 }).map((_, index) => <Skeleton key={index} className="h-[92px]" />)}</div><Skeleton className="h-64" /></div></div>;
  }

  return (
    <div className="page">
      <PageHeader title="Overview" subtitle="What the agent is doing, what finished, and what needs you."
        actions={<Button asChild><Link href="/accounts/new"><Plus className="h-4 w-4" />Add account</Link></Button>} />
      <div className="page-body space-y-4">
        {accounts.isError && <Notice tone="danger" icon={AlertTriangle} action={<Button asChild variant="secondary" size="sm"><Link href="/system">Open System</Link></Button>}>The API is not answering, so nothing can be shown yet.</Notice>}

        {accounts.data?.length === 0 ? (
          <div className="panel"><EmptyState icon={Users} title="Connect your first survey account" description="Add an account once. The agent then checks it on your schedule, answers surveys from the respondent profile you give it, and retries by itself when a page or the network misbehaves."
            action={<Button asChild><Link href="/accounts/new"><Plus className="h-4 w-4" />Add account</Link></Button>} /></div>
        ) : (
          <>
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
              <Kpi label="Accounts" value={accounts.data?.length ?? 0} detail={`${(accounts.data ?? []).filter((account) => account.is_active).length} on a schedule`} icon={Users} />
              <Kpi label="Running now" value={active.length} detail={active.length ? "Live in the run inspector" : "Idle"} icon={Activity} tone={active.length ? "primary" : undefined} />
              <Kpi label="Success rate" value={finished.length ? `${Math.round((succeeded / finished.length) * 100)}%` : "—"} detail={`Last ${finished.length} finished runs`} icon={CheckCircle2} tone="success" />
              <Kpi label="Recovered automatically" value={recovered} detail="Runs completed after a retry" icon={RefreshCcw} />
              <Kpi label="Needs attention" value={attention.length} detail={attention.length ? "Accounts waiting on you" : "Nothing is waiting"} icon={attention.length ? AlertTriangle : ShieldCheck} tone={attention.length ? "warning" : undefined} />
            </div>

            <div className="grid gap-4 xl:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
              <div className="space-y-4">
                <section className="panel">
                  <div className="panel-header">
                    <h2 className="panel-title">Needs attention</h2>
                    <span className="text-xs text-muted-foreground">{maxRetries ? `Recoverable errors are retried up to ${maxRetries} times first` : "Automatic retry is off"}</span>
                  </div>
                  {attention.length === 0 ? (
                    <div className="flex items-center gap-2.5 px-4 py-4 text-sm text-muted-foreground"><ShieldCheck className="h-4 w-4 text-success" />Every account&apos;s latest run finished or is being handled automatically.</div>
                  ) : (
                    <ul className="divide-y">
                      {attention.map((run) => (
                        <li key={run.id} className="flex items-start gap-3 px-4 py-3">
                          <AlertTriangle className={cn("mt-0.5 h-4 w-4 shrink-0", run.status === "failed" ? "text-danger" : "text-warning")} />
                          <div className="min-w-0 flex-1">
                            <p className="truncate text-sm font-medium text-foreground">{name(run.account_id)} <span className="font-normal text-muted-foreground">· {email(run.account_id)}</span></p>
                            <p className="mt-0.5 line-clamp-2 text-xs leading-[18px] text-muted-foreground">{run.review_reason || run.error || "The run stopped without a recorded reason."}</p>
                          </div>
                          <span className="shrink-0 whitespace-nowrap text-2xs text-muted-foreground">{timeAgo(run.ran_at)}</span>
                          <Button variant="secondary" size="sm" onClick={() => setInspected(run)}>Inspect</Button>
                        </li>
                      ))}
                    </ul>
                  )}
                </section>

                <section className="panel overflow-hidden">
                  <div className="panel-header"><h2 className="panel-title">Recent runs</h2><Link href="/runs" className="flex items-center gap-1 text-xs text-primary hover:underline">All runs<ArrowRight className="h-3 w-3" /></Link></div>
                  {runs.isLoading ? <div className="space-y-2 p-4">{Array.from({ length: 4 }).map((_, index) => <Skeleton key={index} className="h-8" />)}</div>
                    : recent.length === 0 ? <EmptyState icon={Clock} title="No runs yet" description="Runs appear here as soon as a schedule fires or you start one from Accounts." className="py-10" />
                      : (
                        <table className="data-table">
                          <thead><tr><th>Account</th><th>Status</th><th className="text-right">Answered</th><th className="text-right">When</th></tr></thead>
                          <tbody>
                            {recent.map((run) => {
                              const retry = autoRetry(run);
                              const waiting = runState(run, allRuns, now) === "retry_scheduled" && retry;
                              return (
                                <tr key={run.id} onClick={() => setInspected(run)} className="cursor-pointer" data-selected={isOpen(run.id)}>
                                  <td className="max-w-[240px]"><p className="truncate text-foreground">{name(run.account_id)}</p><p className="truncate text-2xs text-muted-foreground">{email(run.account_id)}</p></td>
                                  <td><div className="flex items-center gap-2"><RunStatusBadge run={run} runs={allRuns} now={now} />{waiting && <span className="text-2xs text-muted-foreground">{retryCountdown(waiting, now)}</span>}</div></td>
                                  <td className="text-right font-mono text-xs tabular">{run.questions_answered}</td>
                                  <td className="whitespace-nowrap text-right text-xs text-muted-foreground">{timeAgo(run.ran_at)}</td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      )}
                </section>
              </div>

              <div className="space-y-4">
                <section className="panel">
                  <div className="panel-header"><h2 className="panel-title">Upcoming checks</h2><CalendarClock className="h-4 w-4 text-muted-foreground" /></div>
                  {upcoming.length === 0 ? <p className="px-4 py-4 text-xs leading-[18px] text-muted-foreground">No account is on a schedule. Turn a schedule on from Accounts, or start runs manually.</p> : (
                    <ul className="divide-y">
                      {upcoming.map((account) => (
                        <li key={account.id} className="flex items-center justify-between gap-3 px-4 py-2.5">
                          <div className="min-w-0"><p className="truncate text-sm text-foreground">{labels[account.id]?.title}</p><p className="truncate text-2xs text-muted-foreground">{account.adapter?.email}</p></div>
                          <span className="shrink-0 whitespace-nowrap text-xs text-muted-foreground">{formatNextCheck(account.next_run_at!, account.schedule?.timezone)}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </section>
                <section className="panel">
                  <div className="panel-header"><h2 className="panel-title">How recovery works</h2><RefreshCcw className="h-4 w-4 text-muted-foreground" /></div>
                  <ol className="space-y-2.5 px-4 py-3.5 text-xs leading-[18px] text-muted-foreground">
                    <li><span className="font-medium text-foreground">Inside a run</span> — slow pages, rejected answers and model errors are retried on the spot.</li>
                    <li><span className="font-medium text-foreground">Between runs</span> — if a run still stops (timeout, browser crash, lost connection), a new run starts in a fresh browser and resumes the saved survey{maxRetries ? `, up to ${maxRetries} times with growing pauses` : ""}.</li>
                    <li><span className="font-medium text-foreground">After a restart</span> — a run cut off by closing the app continues when the app starts again.</li>
                    <li><span className="font-medium text-foreground">Only then you</span> — captchas, rejected logins and unsupported questions are shown under Needs attention.</li>
                  </ol>
                </section>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

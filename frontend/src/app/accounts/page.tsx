"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { AlertTriangle, Plus, Search, Users } from "lucide-react";
import { useAccounts, useRuns } from "@/lib/queries";
import { latestRuns } from "@/lib/runs";
import { accountLabels, latestPoints, pendingSurveyLink } from "@/lib/utils";
import { AccountPanel, AccountRow } from "@/components/account-row";
import { useActivityWindows } from "@/components/activity-windows";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/form";
import { EmptyState, Notice, PageHeader, Skeleton } from "@/components/ui/primitives";

export default function AccountsPage() {
  const accounts = useAccounts();
  const runs = useRuns();
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const { openActivity: setInspected } = useActivityWindows();

  const allRuns = useMemo(() => runs.data ?? [], [runs.data]);
  const labels = useMemo(() => accountLabels(accounts.data ?? []), [accounts.data]);
  const latest = useMemo(() => latestRuns(allRuns), [allRuns]);
  const rows = useMemo(() => {
    const text = query.trim().toLowerCase();
    return [...(accounts.data ?? [])]
      .sort((a, b) => (labels[a.id]?.serial ?? 0) - (labels[b.id]?.serial ?? 0))
      .filter((account) => !text || `${account.adapter?.email ?? ""} ${account.url} ${labels[account.id]?.title ?? ""}`.toLowerCase().includes(text));
  }, [accounts.data, labels, query]);
  const view = (accountId: string) => {
    const accountRuns = allRuns.filter((run) => run.account_id === accountId);
    return {
      lastRun: latest[accountId], runs: allRuns, label: labels[accountId],
      savedSurveyUrl: pendingSurveyLink(accountRuns),
      pointsBalance: latestPoints(accountRuns),
      onOpenLogs: setInspected,
    };
  };
  const selected = accounts.data?.find((account) => account.id === selectedId);

  return (
    <div className="page">
      <PageHeader title="Accounts" subtitle="Test participant accounts, their schedules and what each one is doing now."
        actions={<>
          <div className="relative"><Search className="pointer-events-none absolute left-2.5 top-2 h-4 w-4 text-muted-foreground" /><Input aria-label="Search accounts" placeholder="Search accounts" value={query} onChange={(event) => setQuery(event.target.value)} className="w-56 pl-8" /></div>
          <Button asChild><Link href="/accounts/new"><Plus className="h-4 w-4" />Add account</Link></Button>
        </>} />
      <div className="flex min-h-0 flex-1">
        <div className="min-w-0 flex-1 overflow-auto">
          {accounts.isError && <div className="p-6"><Notice tone="danger" icon={AlertTriangle}>Accounts could not be loaded. Check System to see whether the API and database are running.</Notice></div>}
          {runs.isError && <div className="px-6 pt-4"><Notice tone="warning" icon={AlertTriangle}>Run history could not be loaded, so latest-run information may be missing.</Notice></div>}
          {accounts.isLoading ? (
            <div className="space-y-2 p-6">{Array.from({ length: 4 }).map((_, index) => <Skeleton key={index} className="h-11 w-full" />)}</div>
          ) : accounts.data?.length === 0 ? (
            <EmptyState icon={Users} title="No accounts yet" description="Add a test participant account and the agent checks it on a schedule, answers its surveys and recovers from errors on its own."
              action={<Button asChild><Link href="/accounts/new"><Plus className="h-4 w-4" />Add your first account</Link></Button>} />
          ) : accounts.data ? (
            <table className="data-table">
              {/* The detail panel shows invitations and points, so the table drops them to stay readable. */}
              <thead><tr><th>#</th><th>Account</th><th>Latest run</th><th>Schedule</th>{!selected && <><th>Invitations</th><th className="text-right">Points</th></>}<th /></tr></thead>
              <tbody>
                {rows.map((account) => (
                  <AccountRow key={account.id} account={account} {...view(account.id)} selected={account.id === selectedId} compact={!!selected}
                    onSelect={() => setSelectedId(account.id === selectedId ? null : account.id)} />
                ))}
                {rows.length === 0 && <tr><td colSpan={7} className="py-10 text-center text-xs text-muted-foreground">No account matches “{query}”.</td></tr>}
              </tbody>
            </table>
          ) : null}
        </div>
        {selected && <AccountPanel key={selected.id} account={selected} {...view(selected.id)} onClose={() => setSelectedId(null)} />}
      </div>
    </div>
  );
}

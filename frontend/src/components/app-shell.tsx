"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ElementType, ReactNode } from "react";
import { Activity, ChevronRight, LayoutDashboard, RefreshCcw, ServerCog, Users } from "lucide-react";
import { AppMark } from "@/components/app-mark";
import { StatusDot, type Tone } from "@/components/ui/primitives";
import type { WorkerState } from "@/lib/api";
import { useAccounts, useRunEvents, useRuns, useSystemOverview, useWorkerStatus } from "@/lib/queries";
import { attentionRuns, isActive } from "@/lib/runs";
import { cn } from "@/lib/utils";

export const workerStates: Record<WorkerState, { label: string; tone: Tone }> = {
  running: { label: "Worker running", tone: "success" },
  restarting: { label: "Worker restarting", tone: "warning" },
  stopped: { label: "Worker stopped", tone: "danger" },
  stuck: { label: "Worker not responding", tone: "danger" },
  duplicate: { label: "Duplicate workers", tone: "warning" },
  unmanaged: { label: "Worker managed by host", tone: "info" },
  unknown: { label: "Worker status unknown", tone: "neutral" },
};

const sections: Record<string, string> = { accounts: "Accounts", runs: "Runs", system: "System" };

function useBreadcrumb(): string[] {
  const pathname = usePathname();
  const parts = pathname.split("/").filter(Boolean);
  if (!parts.length) return ["Overview"];
  const crumbs = [sections[parts[0]] ?? parts[0]];
  if (parts[0] === "accounts" && parts[1] === "new") crumbs.push("New account");
  else if (parts[0] === "accounts" && parts[2] === "edit") crumbs.push("Edit account");
  else if (parts[0] === "accounts" && parts[2] === "knowledge-base") crumbs.push("Knowledge base");
  return crumbs;
}

function NavItem({ href, label, icon: Icon, active, badge }: { href: string; label: string; icon: ElementType; active: boolean; badge?: ReactNode }) {
  return (
    <Link href={href} aria-current={active ? "page" : undefined}
      className={cn(
        "group relative flex h-8 items-center gap-2.5 rounded-md px-2.5 text-sm transition-colors focus-visible:ring-2 focus-visible:ring-ring/70",
        active ? "bg-accent font-medium text-foreground" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
      )}>
      {active && <span className="absolute -left-2 top-1.5 h-5 w-0.5 rounded-full bg-primary" />}
      <Icon className={cn("h-4 w-4", active ? "text-primary" : "text-muted-foreground group-hover:text-foreground")} />
      <span className="flex-1 truncate">{label}</span>
      {badge}
    </Link>
  );
}

const Count = ({ children, tone = "neutral" }: { children: ReactNode; tone?: "neutral" | "live" | "warning" }) => (
  <span className={cn(
    "min-w-[20px] rounded px-1.5 text-center text-2xs font-medium tabular",
    tone === "live" && "bg-primary/15 text-primary",
    tone === "warning" && "bg-warning/15 text-warning",
    tone === "neutral" && "bg-muted text-muted-foreground",
  )}>{children}</span>
);

export function AppShell({ children }: { children: ReactNode }) {
  useRunEvents();
  const pathname = usePathname();
  const crumbs = useBreadcrumb();
  const accounts = useAccounts();
  const runs = useRuns();
  const worker = useWorkerStatus();
  const overview = useSystemOverview();

  const allRuns = runs.data ?? [];
  const live = allRuns.filter(isActive).length;
  const attention = attentionRuns(allRuns).length;
  const workerState = workerStates[worker.data?.state ?? "unknown"];
  const database = overview.data?.services.database;
  const degraded = worker.isError || accounts.isError || (worker.data && !["running", "unmanaged"].includes(worker.data.state)) || database?.state === "down";
  const health: { label: string; tone: Tone } = worker.isLoading ? { label: "Checking services", tone: "neutral" }
    : accounts.isError ? { label: "API unreachable", tone: "danger" }
      : degraded ? { label: "Attention needed", tone: "warning" } : { label: "All systems operational", tone: "success" };
  const retries = overview.data?.automation.auto_retry_max_attempts;

  return (
    <div className="grid h-dvh grid-cols-[212px_minmax(0,1fr)] grid-rows-[44px_minmax(0,1fr)_26px] bg-background">
      {/* Title bar */}
      <header className="col-span-2 flex items-center justify-between gap-4 border-b bg-chrome pl-3.5 pr-4">
        <div className="flex min-w-0 items-center gap-3">
          <Link href="/" className="flex items-center gap-2.5 rounded focus-visible:ring-2 focus-visible:ring-ring/70">
            <AppMark className="h-6 w-6" />
            <span className="text-sm font-semibold tracking-[-.01em] text-foreground">PollPoint QA Agent</span>
          </Link>
          <span className="h-4 w-px bg-border" />
          <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-1 text-xs text-muted-foreground">
            {crumbs.map((crumb, index) => (
              <span key={crumb} className="flex items-center gap-1">
                {index > 0 && <ChevronRight className="h-3 w-3" />}
                <span className={cn("truncate", index === crumbs.length - 1 && "text-foreground")}>{crumb}</span>
              </span>
            ))}
          </nav>
        </div>
        <Link href="/system" title="Open system status"
          className="flex h-7 items-center gap-2 rounded-md border bg-panel px-2.5 text-xs text-muted-foreground transition-colors hover:border-input hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/70">
          <StatusDot tone={health.tone} pulse={health.tone === "success"} />
          {health.label}
        </Link>
      </header>

      {/* Navigation */}
      <aside className="flex min-h-0 flex-col border-r bg-chrome">
        <nav aria-label="Primary" className="flex-1 space-y-5 overflow-y-auto px-3 py-4">
          <div className="space-y-0.5">
            <p className="eyebrow mb-1.5 px-2.5">Workspace</p>
            <NavItem href="/" label="Overview" icon={LayoutDashboard} active={pathname === "/"} badge={attention > 0 ? <Count tone="warning">{attention}</Count> : undefined} />
            <NavItem href="/accounts" label="Accounts" icon={Users} active={pathname.startsWith("/accounts")} badge={accounts.data ? <Count>{accounts.data.length}</Count> : undefined} />
            <NavItem href="/runs" label="Runs" icon={Activity} active={pathname.startsWith("/runs")} badge={live > 0 ? <Count tone="live">{live}</Count> : undefined} />
          </div>
          <div className="space-y-0.5">
            <p className="eyebrow mb-1.5 px-2.5">Administration</p>
            <NavItem href="/system" label="System" icon={ServerCog} active={pathname.startsWith("/system")} />
          </div>
        </nav>
        <div className="border-t px-5 py-3">
          <p className="text-2xs text-muted-foreground">Local workspace</p>
          <p className="mt-0.5 font-mono text-2xs text-muted-foreground/70">127.0.0.1 · this PC only</p>
        </div>
      </aside>

      <main className="min-h-0 min-w-0 overflow-hidden">{children}</main>

      {/* Status bar */}
      <footer className="col-span-2 flex items-center justify-between gap-4 border-t bg-chrome px-3.5 text-2xs text-muted-foreground">
        <div className="flex min-w-0 items-center gap-4">
          <Link href="/system" className="flex items-center gap-1.5 hover:text-foreground" title={worker.data?.message}>
            <StatusDot tone={worker.isLoading ? "neutral" : workerState.tone} className="h-1.5 w-1.5" />
            {worker.isLoading ? "Checking worker" : worker.isError ? "Worker status unavailable" : workerState.label}
          </Link>
          <Link href="/runs" className={cn("flex items-center gap-1.5 hover:text-foreground", live > 0 && "text-primary")}>
            <Activity className="h-3 w-3" />{live} running
          </Link>
          {attention > 0 && <Link href="/" className="text-warning hover:underline">{attention} need{attention === 1 ? "s" : ""} attention</Link>}
        </div>
        <div className="flex shrink-0 items-center gap-4">
          {retries != null && <span className="flex items-center gap-1.5"><RefreshCcw className="h-3 w-3" />{retries > 0 ? `Auto-retry: up to ${retries} attempts` : "Auto-retry off"}</span>}
          {database && <span>Database: {database.mode === "hosted" ? "hosted" : "local"}</span>}
        </div>
      </footer>
    </div>
  );
}

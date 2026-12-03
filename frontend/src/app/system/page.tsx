"use client";

import type { ElementType, ReactNode } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Bot, Cpu, Database, Loader2, Play, RefreshCw, RotateCw, Server, Square } from "lucide-react";
import { apiErrorMessage, killWorkers, restartWorker, startWorker } from "@/lib/api";
import { useSystemOverview } from "@/lib/queries";
import { formatDuration } from "@/lib/runs";
import { workerStates } from "@/components/app-shell";
import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/overlay";
import { Notice, PageHeader, Pill, Skeleton, type Tone } from "@/components/ui/primitives";
import { useToast } from "@/components/ui/use-toast";

function ServiceCard({ icon: Icon, name, role, tone, state, children, actions }: {
  icon: ElementType; name: string; role: string; tone: Tone; state: string; children: ReactNode; actions?: ReactNode;
}) {
  return (
    <section className="panel flex flex-col">
      <div className="flex items-start gap-3 border-b px-4 py-3.5">
        <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md border bg-muted text-muted-foreground"><Icon className="h-4 w-4" /></div>
        <div className="min-w-0 flex-1"><h2 className="text-sm font-semibold text-foreground">{name}</h2><p className="text-xs text-muted-foreground">{role}</p></div>
        <Pill tone={tone} pulse={tone === "success"}>{state}</Pill>
      </div>
      <dl className="flex-1 px-4 py-2">{children}</dl>
      {actions && <div className="flex flex-wrap gap-2 border-t px-4 py-3">{actions}</div>}
    </section>
  );
}

const Row = ({ label, children }: { label: string; children: ReactNode }) => <div className="kv"><dt>{label}</dt><dd>{children}</dd></div>;

export default function SystemPage() {
  const overview = useSystemOverview();
  const queryClient = useQueryClient();
  const confirm = useConfirm();
  const { toast } = useToast();

  const done = (title: string) => (result: { status: string; message: string }) => {
    const ok = result.status !== "error";
    toast({ title: ok ? title : `${title} failed`, description: result.message, variant: ok ? "default" : "destructive" });
    for (const key of ["system-overview", "worker-status", "runs", "accounts"]) void queryClient.invalidateQueries({ queryKey: [key] });
  };
  const failed = (title: string) => (error: unknown) => toast({ title: `${title} failed`, description: apiErrorMessage(error), variant: "destructive" });
  const start = useMutation({ mutationFn: startWorker, onSuccess: done("Worker started"), onError: failed("Start worker") });
  const restart = useMutation({
    mutationFn: async () => {
      if (!(await confirm({ title: "Restart the worker?", confirmLabel: "Restart worker", description: "The worker and its browser are stopped and a fresh worker starts. A run in progress is interrupted and continues automatically in a new run." }))) throw new Error("Cancelled");
      return restartWorker();
    },
    onSuccess: done("Worker restarted"), onError: (error) => { if ((error as Error).message !== "Cancelled") failed("Restart worker")(error); },
  });
  const stop = useMutation({
    mutationFn: async () => {
      if (!(await confirm({ title: "Stop the worker?", confirmLabel: "Stop worker", tone: "danger", description: "Scheduled checks, retries and email-triggered runs pause until the worker is started again. A run in progress is interrupted." }))) throw new Error("Cancelled");
      return killWorkers();
    },
    onSuccess: done("Worker stopped"), onError: (error) => { if ((error as Error).message !== "Cancelled") failed("Stop worker")(error); },
  });
  const busy = start.isPending || restart.isPending || stop.isPending;

  const services = overview.data?.services;
  const automation = overview.data?.automation;
  const worker = services?.worker;
  const workerView = workerStates[worker?.state ?? "unknown"];
  const database = services?.database;
  const base = automation?.auto_retry_base_seconds ?? 30;
  const delays = Array.from({ length: automation?.auto_retry_max_attempts ?? 0 }, (_, index) => formatDuration(Math.min(900, base * 4 ** index)));

  return (
    <div className="page">
      <PageHeader title="System" subtitle="Local services that run the agent, and the automation policy in effect."
        actions={<Button variant="secondary" onClick={() => overview.refetch()} disabled={overview.isFetching}><RefreshCw className={overview.isFetching ? "h-3.5 w-3.5 animate-spin" : "h-3.5 w-3.5"} />Refresh</Button>} />
      <div className="page-body space-y-4">
        {overview.isError && <Notice tone="danger" icon={AlertTriangle}>The API is not answering. If this stays, right-click the PollPoint QA Agent tray icon and choose Restart services.</Notice>}
        {overview.isLoading ? <div className="grid gap-4 lg:grid-cols-3">{Array.from({ length: 3 }).map((_, index) => <Skeleton key={index} className="h-48" />)}</div> : services && automation && (
          <>
            <div className="grid gap-4 lg:grid-cols-3">
              <ServiceCard icon={Server} name="API service" role="Serves this interface and queues runs" tone="success" state="Running">
                <Row label="Address">127.0.0.1:8000</Row>
                <Row label="Access">This PC only</Row>
              </ServiceCard>
              <ServiceCard icon={Database} name="Database" role="Accounts, runs and knowledge bases" tone={database?.state === "running" ? "success" : "danger"} state={database?.state === "running" ? "Connected" : "Not answering"}>
                <Row label="Location">{database?.mode === "hosted" ? "Hosted Supabase" : "Local (Docker)"}</Row>
                <Row label="Response time">{database?.latency_ms != null ? `${database.latency_ms} ms` : "—"}</Row>
              </ServiceCard>
              <ServiceCard icon={Cpu} name="Automation worker" role="Runs schedules, surveys and retries" tone={workerView.tone} state={workerView.label.replace(/^Worker /, "").replace(/^\w/, (c) => c.toUpperCase())}
                actions={worker?.can_manage ? (
                  worker.state === "stopped"
                    ? <Button size="sm" onClick={() => start.mutate()} disabled={busy}>{start.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3 w-3 fill-current" />}Start worker</Button>
                    : <>
                      <Button variant="secondary" size="sm" onClick={() => restart.mutate()} disabled={busy}>{restart.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RotateCw className="h-3.5 w-3.5" />}Restart</Button>
                      <Button variant="destructive-ghost" size="sm" onClick={() => stop.mutate()} disabled={busy}>{stop.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Square className="h-3 w-3 fill-current" />}Stop</Button>
                    </>
                ) : undefined}>
                <Row label="Processes">{worker?.workers ?? 0}</Row>
                <Row label="Last check-in">{worker?.heartbeat_age_seconds != null ? `${formatDuration(worker.heartbeat_age_seconds)} ago` : "—"}</Row>
                <p className="py-1.5 text-xs leading-[18px] text-muted-foreground">{worker?.message}</p>
              </ServiceCard>
            </div>

            <div className="grid gap-4 lg:grid-cols-2">
              <section className="panel">
                <div className="panel-header"><h2 className="panel-title">Automatic recovery</h2><Pill tone={automation.auto_retry_max_attempts > 0 ? "success" : "neutral"}>{automation.auto_retry_max_attempts > 0 ? "On" : "Off"}</Pill></div>
                <dl className="px-4 py-2">
                  <Row label="Retries per run">{automation.auto_retry_max_attempts}</Row>
                  <Row label="Wait before each retry">{delays.length ? delays.join(" → ") : "—"}</Row>
                  <Row label="Run time limit">{formatDuration(automation.run_timeout_seconds)}</Row>
                  <Row label="Page action time limit">{formatDuration(automation.browser_timeout_ms / 1000)}</Row>
                </dl>
                <p className="border-t px-4 py-3 text-xs leading-[18px] text-muted-foreground">
                  A run that stops for a recoverable reason is retried in a fresh browser and resumes the saved survey. Captchas, rejected
                  logins and unsupported questions are never retried; they appear under Needs attention. Change the limits with
                  <span className="font-mono text-foreground"> AUTO_RETRY_MAX_ATTEMPTS</span> and <span className="font-mono text-foreground">AUTO_RETRY_BASE_SECONDS</span> in the project&apos;s .env file.
                </p>
              </section>
              <section className="panel">
                <div className="panel-header"><h2 className="panel-title">Answering model</h2><Pill tone={automation.llm_configured ? "success" : "danger"}>{automation.llm_configured ? "API key set" : "API key missing"}</Pill></div>
                <dl className="px-4 py-2">
                  <Row label="Model"><span className="font-mono text-xs">{automation.llm_model}</span></Row>
                  <Row label="Fallback models"><span className="font-mono text-xs">{automation.llm_fallback_models.join(", ") || "None"}</span></Row>
                  <Row label="Attempts per question">{automation.llm_max_attempts}</Row>
                  <Row label="Browser">{automation.browser_headless ? "Hidden (headless)" : "Visible"}</Row>
                </dl>
                <p className="flex items-start gap-2 border-t px-4 py-3 text-xs leading-[18px] text-muted-foreground"><Bot className="mt-0.5 h-3.5 w-3.5 shrink-0" />Answers come from the respondent profile and each account&apos;s knowledge base first; the model is asked only when neither has the answer.</p>
              </section>
            </div>

            <section className="panel">
              <div className="panel-header"><h2 className="panel-title">Desktop app</h2></div>
              <div className="grid gap-x-8 gap-y-1 px-4 py-3 text-xs leading-[18px] text-muted-foreground md:grid-cols-3">
                <p><span className="font-medium text-foreground">Start</span> — the PollPoint QA Agent desktop icon starts the database, API, worker and this window.</p>
                <p><span className="font-medium text-foreground">Close</span> — closing this window keeps the agent working. Reopen it from the tray icon beside the clock.</p>
                <p><span className="font-medium text-foreground">Quit</span> — right-click the tray icon and choose Quit PollPoint QA Agent to stop every service.</p>
              </div>
            </section>
          </>
        )}
      </div>
    </div>
  );
}

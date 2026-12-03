"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { AlertTriangle, Check, Loader2, Power } from "lucide-react";
import { getDesktopStatus, type DesktopStatus, type DesktopStep } from "@/lib/api";
import { AppMark } from "@/components/app-mark";
import { cn } from "@/lib/utils";

function StepRow({ step }: { step: DesktopStep }) {
  return (
    <li className="flex items-center gap-3 py-2">
      <span className={cn(
        "flex h-5 w-5 shrink-0 items-center justify-center rounded-full border",
        step.state === "done" && "border-success/40 bg-success/15 text-success",
        step.state === "running" && "border-primary/40 bg-primary/15 text-primary",
        step.state === "error" && "border-danger/40 bg-danger/15 text-danger",
        step.state === "pending" && "border-border text-transparent",
      )}>
        {step.state === "done" && <Check className="h-3 w-3" strokeWidth={3} />}
        {step.state === "running" && <Loader2 className="h-3 w-3 animate-spin" />}
        {step.state === "error" && <AlertTriangle className="h-3 w-3" />}
      </span>
      <span className={cn("flex-1 text-sm", step.state === "pending" ? "text-muted-foreground" : "text-foreground")}>{step.label}</span>
      <span className={cn("max-w-[220px] truncate text-xs", step.state === "error" ? "text-danger" : "text-muted-foreground")} title={step.detail}>
        {step.state === "pending" ? "Waiting" : step.detail || (step.state === "done" ? "Running" : "")}
      </span>
    </li>
  );
}

function Screen({ status, offline }: { status: DesktopStatus | null; offline: boolean }) {
  const failed = status?.phase === "error";
  const stopping = status?.phase === "stopping" || status?.phase === "stopped";
  const heading = offline ? "PollPoint QA Agent is not running"
    : failed ? "Startup could not finish"
      : stopping ? (status?.message || "Shutting down") : "Starting PollPoint QA Agent";
  const detail = offline ? "Start it again from the PollPoint QA Agent desktop icon."
    : failed ? status?.error
      : stopping ? "Services are being stopped. This window can be closed."
        : "Services start in the background. This takes about a minute after a full shutdown.";
  return (
    <div className="flex h-dvh items-center justify-center bg-chrome p-6">
      <div className="w-full max-w-[440px]">
        <div className="mb-6 flex items-center gap-3">
          <AppMark className="h-9 w-9" />
          <div>
            <p className="text-base font-semibold text-foreground">PollPoint QA Agent</p>
            <p className="text-xs text-muted-foreground">Automation workspace</p>
          </div>
        </div>
        <div className="panel overflow-hidden">
          <div className="border-b px-5 py-4">
            <div className="flex items-center gap-2.5">
              {offline || stopping ? <Power className="h-4 w-4 text-muted-foreground" />
                : failed ? <AlertTriangle className="h-4 w-4 text-danger" />
                  : <Loader2 className="h-4 w-4 animate-spin text-primary" />}
              <h1 className="text-sm font-semibold text-foreground">{heading}</h1>
            </div>
            {detail && <p className={cn("mt-1.5 text-xs leading-[18px]", failed ? "text-danger" : "text-muted-foreground")}>{detail}</p>}
          </div>
          {!offline && !stopping && !!status?.steps.length && <ul className="divide-y divide-border/60 px-5 py-1">{status.steps.map((step) => <StepRow key={step.key} step={step} />)}</ul>}
          {!offline && !stopping && !failed && (
            <div className="relative h-0.5 overflow-hidden bg-muted"><div className="absolute inset-y-0 w-2/5 animate-indeterminate bg-primary" /></div>
          )}
          {failed && (
            <p className="border-t px-5 py-3 text-xs leading-[18px] text-muted-foreground">
              Fix the issue above, then right-click the PollPoint QA Agent tray icon and choose <span className="text-foreground">Restart services</span>,
              or open the desktop icon again. Logs are in the project&apos;s <span className="font-mono text-foreground">.local-logs</span> folder.
            </p>
          )}
        </div>
      </div>
    </div>
  );
}

/**
 * On the desktop the window opens before the database and API are up. Show the
 * launcher's progress until every service is ready, and say so plainly when the
 * app has been shut down, instead of rendering pages full of request errors.
 */
export function BootGate({ children, desktop }: { children: ReactNode; desktop: boolean }) {
  const [status, setStatus] = useState<DesktopStatus | null>(null);
  const [offline, setOffline] = useState(false);
  const failures = useRef(0);
  const wasDesktop = useRef(false);

  useEffect(() => {
    if (!desktop) return; // Server deployment: no launcher to wait for.
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      let next = 1000;
      try {
        const current = await getDesktopStatus();
        if (cancelled) return;
        failures.current = 0;
        wasDesktop.current = current.desktop;
        setOffline(false);
        setStatus(current);
        next = current.phase === "ready" ? 5000 : 1000;
      } catch {
        if (cancelled) return;
        failures.current += 1;
        // The interface server itself is gone: the app was quit.
        if (failures.current >= 3 && wasDesktop.current) setOffline(true);
        next = 2000;
      }
      timer = setTimeout(poll, next);
    };
    void poll();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [desktop]);

  if (!desktop) return <>{children}</>;
  if (offline) return <Screen status={status} offline />;
  if (status === null) return <div className="h-dvh bg-chrome" />;
  if (status.desktop && status.phase !== "ready") return <Screen status={status} offline={false} />;
  return <>{children}</>;
}

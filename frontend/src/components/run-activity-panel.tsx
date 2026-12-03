"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle, ArrowDownToLine, Check, CircleDot, Copy, ExternalLink, HelpCircle, Info, Link2,
  Loader2, RefreshCcw, X,
} from "lucide-react";
import { getRun, type RunLog } from "@/lib/api";
import { RunDetails } from "@/components/run-details";
import { RunStatusBadge } from "@/components/run-status";
import { Button } from "@/components/ui/button";
import { Notice, Tabs } from "@/components/ui/primitives";
import { useNow } from "@/lib/queries";
import { autoRetry, formatDuration, formatPoints, isContinued, retryCountdown, runDuration, runPointsEarned, runState, runTrigger } from "@/lib/runs";
import { cn, formatDate, timeValue } from "@/lib/utils";

type Entry = Record<string, unknown>;
type Tab = "activity" | "answers" | "prompts" | "details";

// A healthy worker claims queued work within seconds.
const STALE_QUEUE_MS = 60_000;

const text = (value: unknown): string => (typeof value === "string" ? value : value == null ? "—" : JSON.stringify(value));
const answerText = (value: unknown): string => (Array.isArray(value) ? value.join(", ") : text(value));

function normalize(entry: Entry) {
  const question = typeof entry.question === "string" ? entry.question : null;
  return {
    event: typeof entry.event === "string" ? entry.event : question ? "answer" : "info",
    message: typeof entry.message === "string" ? entry.message : question ? question : "Activity recorded",
    question,
    timestamp: typeof entry.timestamp === "string" ? entry.timestamp : null,
    answer: entry.answer,
    source: typeof entry.source === "string" ? entry.source : null,
    control: typeof entry.control === "string" ? entry.control : typeof entry.type === "string" ? entry.type : null,
    prompt: typeof entry.prompt === "string" ? entry.prompt : null,
    attempt: typeof entry.attempt === "number" ? entry.attempt : null,
    questionId: typeof entry.question_id === "string" ? entry.question_id : null,
    selectedOption: typeof entry.selected_option === "string" ? entry.selected_option : null,
    surveyUrl: typeof entry.survey_url === "string" && /^https?:\/\//i.test(entry.survey_url) ? entry.survey_url : null,
  };
}
type Item = ReturnType<typeof normalize>;

const sourceLabels: Record<string, string> = {
  profile: "Profile", knowledge_base: "Knowledge base", attention: "Attention check", cache: "Earlier in this run",
  random_fallback: "Random fallback", neutral_opinion_fallback: "Neutral fallback", human_review: "Needs a person",
};
const sourceLabel = (source: string) => sourceLabels[source] ?? (source.startsWith("llm_") ? "AI model" : source.replaceAll("_", " "));

function EventIcon({ item, live }: { item: Item; live: boolean }) {
  const base = "h-3.5 w-3.5";
  if (live) return <Loader2 className={cn(base, "animate-spin text-primary")} />;
  if (item.event === "success") return <Check className={cn(base, "text-success")} strokeWidth={2.5} />;
  if (item.event === "warning") return <AlertTriangle className={cn(base, "text-warning")} />;
  if (item.event === "question") return <HelpCircle className={cn(base, "text-info")} />;
  if (item.event === "answer") return <CircleDot className={cn(base, "text-primary")} />;
  if (item.surveyUrl) return <Link2 className={cn(base, "text-muted-foreground")} />;
  return <Info className={cn(base, "text-muted-foreground/70")} />;
}

export function RunActivityPanel({
  run, runs = [], accountUrl, accountName, onClose, onRetry, layout = "drawer",
}: {
  run: RunLog;
  /** All known runs, used to tell whether this run was continued by a retry. */
  runs?: RunLog[];
  accountUrl?: string;
  accountName?: string;
  onClose: () => void;
  onRetry?: (run: RunLog) => void;
  /** "window": fills a floating window whose header is the drag handle. */
  layout?: "drawer" | "window";
}) {
  const floating = layout === "window";
  // List endpoints return compact summaries. Fetch the full audit log when the
  // inspector opens, then refresh while the run is active.
  const detailQuery = useQuery({
    queryKey: ["run-detail", run.id],
    queryFn: () => getRun(run.id),
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    refetchOnReconnect: true,
    refetchInterval: (query) => {
      const latest = query.state.data as RunLog | undefined;
      return latest && (latest.status === "queued" || latest.status === "in_progress") ? 5000 : false;
    },
    refetchIntervalInBackground: false,
  });
  const activityRun = detailQuery.data ?? run;
  const items = useMemo(() => (activityRun.audit_log ?? []).map(normalize), [activityRun.audit_log]);
  const live = activityRun.status === "queued" || activityRun.status === "in_progress";
  const now = useNow(live);
  const [tab, setTab] = useState<Tab>("activity");
  const [follow, setFollow] = useState(true);
  const [copied, setCopied] = useState(false);
  const log = useRef<HTMLDivElement>(null);

  const timeline = items.filter((item) => item.event !== "llm_prompt");
  const answers = items.filter((item) => item.question && item.answer !== undefined);
  const prompts = items.filter((item) => item.event === "llm_prompt" && item.prompt);
  const state = runState(activityRun, runs, now);
  const retry = autoRetry(activityRun);
  const continued = isContinued(activityRun, runs);
  const successor = runs.find((other) => other.retry_of_run_id === activityRun.id);
  const duration = runDuration(activityRun, now);
  const workerMissing = activityRun.status === "queued" && state !== "retry_scheduled"
    && now - Math.max(timeValue(activityRun.ran_at), retry?.notBefore ?? 0) > STALE_QUEUE_MS;

  useEffect(() => {
    if (follow && tab === "activity" && log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [timeline.length, follow, tab]);
  useEffect(() => {
    // A floating window handles Escape itself, so it closes only the focused window.
    if (floating) return;
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose, floating]);

  const copyLog = async () => {
    const content = timeline.map((item) => `[${formatDate(item.timestamp, "HH:mm:ss", "--:--:--")}] ${item.message}${item.answer !== undefined ? ` -> ${answerText(item.answer)}` : ""}`).join("\n");
    try { await navigator.clipboard.writeText(content); setCopied(true); window.setTimeout(() => setCopied(false), 1500); } catch { setCopied(false); }
  };

  return (
    <aside aria-label="Run inspector"
      className={floating
        ? "relative flex h-full w-full flex-col bg-panel"
        : "fixed bottom-[26px] right-0 top-[44px] z-40 flex w-[min(560px,calc(100vw-212px))] animate-slide-in flex-col border-l bg-panel shadow-2xl shadow-black/50"}>
      <div data-window-drag={floating ? "" : undefined} title={floating ? "Drag to move" : undefined}
        className={cn("flex items-start justify-between gap-3 border-b px-4 py-3", floating && "cursor-move select-none bg-chrome")}>
        <div className="min-w-0">
          <p className="eyebrow">{floating ? "Live activity" : "Run inspector"}</p>
          <h2 className="mt-0.5 truncate text-base font-semibold text-foreground">{accountName ?? accountUrl ?? "Run"}</h2>
          <p className="mt-0.5 truncate font-mono text-2xs text-muted-foreground">{activityRun.id}</p>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          {accountUrl && <Button asChild variant="ghost" size="icon-sm" title="Open survey site"><a href={accountUrl} target="_blank" rel="noreferrer" aria-label="Open survey site"><ExternalLink className="h-4 w-4" /></a></Button>}
          <Button variant="ghost" size="icon-sm" onClick={copyLog} title={copied ? "Copied" : "Copy activity log"} aria-label="Copy activity log">{copied ? <Check className="h-4 w-4 text-success" /> : <Copy className="h-4 w-4" />}</Button>
          <Button variant="ghost" size="icon-sm" onClick={onClose} aria-label={floating ? "Close window" : "Close run inspector"}><X className="h-4 w-4" /></Button>
        </div>
      </div>

      <dl className="grid grid-cols-[minmax(0,1.5fr)_minmax(0,.8fr)_minmax(0,.8fr)_minmax(0,.8fr)_minmax(0,1.4fr)] divide-x border-b text-xs">
        <div className="px-4 py-2.5"><dt className="text-muted-foreground">Status</dt><dd className="mt-1"><RunStatusBadge run={activityRun} runs={runs} now={now} /></dd></div>
        <div className="px-4 py-2.5"><dt className="text-muted-foreground">Duration</dt><dd className="mt-1 font-mono text-sm tabular text-foreground">{duration == null ? "—" : formatDuration(duration)}</dd></div>
        <div className="px-4 py-2.5"><dt className="text-muted-foreground">Questions</dt><dd className="mt-1 font-mono text-sm tabular text-foreground">{activityRun.questions_answered}</dd></div>
        <div className="px-4 py-2.5"><dt className="text-muted-foreground">Points</dt><dd className="mt-1 font-mono text-sm tabular text-foreground">{(() => { const points = runPointsEarned(activityRun); return points == null ? "—" : formatPoints(points); })()}</dd></div>
        <div className="px-4 py-2.5"><dt className="text-muted-foreground">Started by</dt><dd className="mt-1 truncate text-sm text-foreground" title={runTrigger(activityRun)}>{runTrigger(activityRun)}</dd></div>
      </dl>

      <div className="space-y-2 empty:hidden px-4 pt-3">
        {state === "retry_scheduled" && retry && (
          <Notice tone="info" icon={RefreshCcw}>
            <span className="font-medium text-foreground">Automatic retry {retry.attempt}{retry.maxAttempts ? ` of ${retry.maxAttempts}` : ""} starts {retryCountdown(retry, now) || "now"}.</span>{" "}
            It opens a fresh browser and resumes the saved survey. {retry.reason && <span className="text-muted-foreground">Previous stop: {retry.reason}</span>}
          </Notice>
        )}
        {continued && (
          <Notice tone="neutral" icon={RefreshCcw}>
            This run stopped and was continued by a later run{successor ? "" : "."}
            {successor && <> (<span className="font-mono">{successor.id.slice(0, 8)}</span>). Nothing needs to be done here.</>}
          </Notice>
        )}
        {workerMissing && (
          <Notice tone="warning" icon={AlertTriangle} action={<Button asChild variant="secondary" size="sm"><Link href="/system">Open System</Link></Button>}>
            Queued for over a minute. The automation worker is probably not running; it starts this run as soon as it is back.
          </Notice>
        )}
        {(activityRun.status === "needs_review" || activityRun.status === "failed") && !continued && (
          <Notice tone={activityRun.status === "failed" ? "danger" : "warning"} icon={AlertTriangle}
            action={onRetry && activityRun.status === "needs_review" ? <Button variant="secondary" size="sm" onClick={() => onRetry(activityRun)}>Retry now</Button> : undefined}>
            <span className="font-medium text-foreground">{activityRun.status === "failed" ? "Run failed." : "Needs attention."}</span>{" "}
            {activityRun.review_reason || activityRun.error || "See the activity log for the last step."}
          </Notice>
        )}
      </div>

      <Tabs value={tab} onChange={setTab} className="mt-1" tabs={[
        { value: "activity", label: "Activity", count: timeline.length },
        { value: "answers", label: "Answers", count: answers.length },
        ...(prompts.length ? [{ value: "prompts" as const, label: "AI prompts", count: prompts.length }] : []),
        { value: "details", label: "Details" },
      ]} />

      <div ref={log} className="min-h-0 flex-1 overflow-y-auto bg-background" role={tab === "activity" ? "log" : undefined} aria-live={tab === "activity" ? "polite" : undefined}
        onScroll={(event) => { const el = event.currentTarget; setFollow(el.scrollHeight - el.scrollTop - el.clientHeight < 40); }}>
        {detailQuery.isPending ? (
          <div className="flex items-center gap-2 px-4 py-6 text-xs text-muted-foreground"><Loader2 className="h-3.5 w-3.5 animate-spin" /> Loading full run activity…</div>
        ) : detailQuery.isError ? (
          <div className="px-4 py-6 text-xs text-warning" role="alert">
            The activity log could not be loaded. <button className="underline" onClick={() => void detailQuery.refetch()}>Try again</button>
          </div>
        ) : tab === "activity" ? (
          timeline.length === 0 ? <p className="px-4 py-6 text-xs text-muted-foreground">{live ? "Waiting for the first step…" : "No activity was recorded."}</p> : (
            <ol className="px-4 py-3">
              {timeline.map((item, index) => {
                const last = index === timeline.length - 1;
                return (
                  <li key={`${item.timestamp ?? "entry"}-${index}`} className="relative flex gap-3 pb-3 last:pb-1">
                    {!last && <span className="absolute left-[6.5px] top-5 h-[calc(100%-14px)] w-px bg-border" />}
                    <span className="relative z-10 mt-[3px] flex h-3.5 w-3.5 shrink-0 items-center justify-center bg-background"><EventIcon item={item} live={last && live && activityRun.status === "in_progress"} /></span>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-baseline justify-between gap-3">
                        <p className={cn("min-w-0 break-words text-sm leading-5", item.event === "warning" ? "text-warning" : item.event === "question" || item.event === "answer" ? "font-medium text-foreground" : "text-foreground/90")}>{item.message}</p>
                        <time className="shrink-0 font-mono text-2xs tabular text-muted-foreground">{formatDate(item.timestamp, "HH:mm:ss", "")}</time>
                      </div>
                      {item.answer !== undefined && <p className="mt-1 break-words rounded border bg-panel px-2 py-1 font-mono text-xs text-primary">{answerText(item.answer)}</p>}
                      {(item.source || (item.control && item.event === "question")) && (
                        <p className="mt-0.5 text-2xs text-muted-foreground">{[item.event === "question" ? item.control : null, item.source ? sourceLabel(item.source) : null].filter(Boolean).join(" · ")}</p>
                      )}
                      {item.surveyUrl && <a href={item.surveyUrl} target="_blank" rel="noopener noreferrer" className="mt-0.5 inline-flex max-w-full items-center gap-1 text-xs text-primary hover:underline"><span className="truncate">{item.surveyUrl}</span><ExternalLink className="h-3 w-3 shrink-0" /></a>}
                    </div>
                  </li>
                );
              })}
            </ol>
          )
        ) : tab === "answers" ? (
          answers.length === 0 ? <p className="px-4 py-6 text-xs text-muted-foreground">No answers were recorded in this run.</p> : (
            <table className="data-table">
              <thead><tr><th className="w-10">#</th><th>Question</th><th>Answer</th><th>Source</th></tr></thead>
              <tbody>
                {answers.map((item, index) => (
                  <tr key={index}>
                    <td className="font-mono text-xs text-muted-foreground">{index + 1}</td>
                    <td className="max-w-[220px] py-2 text-foreground"><span className="line-clamp-3">{item.question}</span></td>
                    <td className="max-w-[160px] py-2 font-mono text-xs text-primary"><span className="line-clamp-3 break-words">{answerText(item.answer)}</span></td>
                    <td className="whitespace-nowrap text-xs text-muted-foreground">{item.source ? sourceLabel(item.source) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )
        ) : tab === "prompts" ? (
          <div className="space-y-3 p-4">
            <p className="text-xs text-muted-foreground">Prompts are recorded only when the model needed a second or third attempt for a question.</p>
            {prompts.map((item, index) => (
              <details key={index} className="rounded-md border bg-panel">
                <summary className="cursor-pointer px-3 py-2 text-xs font-medium text-foreground hover:bg-accent/40">Attempt {item.attempt}{item.questionId ? ` · ${item.questionId}` : ""} <span className="font-normal text-muted-foreground">· {formatDate(item.timestamp, "HH:mm:ss", "")}</span></summary>
                <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words border-t bg-field p-3 font-mono text-2xs leading-[18px] text-foreground/90">{item.prompt}</pre>
              </details>
            ))}
          </div>
        ) : (
          <div className="p-4"><RunDetails run={activityRun} continued={continued} /></div>
        )}
      </div>

      {tab === "activity" && !follow && timeline.length > 0 && (
        <button onClick={() => { setFollow(true); if (log.current) log.current.scrollTop = log.current.scrollHeight; }}
          className="absolute bottom-12 left-1/2 flex h-7 -translate-x-1/2 items-center gap-1.5 rounded-full border border-input bg-raised px-3 text-xs text-foreground shadow-lg hover:bg-accent">
          <ArrowDownToLine className="h-3.5 w-3.5" /> Jump to latest
        </button>
      )}
      <div className="flex items-center justify-between border-t bg-chrome px-4 py-2 text-2xs text-muted-foreground">
        <span>{live ? <span className="flex items-center gap-1.5"><span className="h-1.5 w-1.5 animate-pulse rounded-full bg-success" />Live · refreshes every 5 seconds</span> : `Queued ${formatDate(activityRun.ran_at, "MMM d, yyyy · HH:mm")}`}</span>
        <span>{activityRun.submission_attempted ? "Answers were entered on the site" : "Nothing was entered on the site"}</span>
      </div>
    </aside>
  );
}

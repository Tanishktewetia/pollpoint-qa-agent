import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";
import { format, formatDistanceToNow } from "date-fns";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

function validDate(value: unknown): Date | null {
  if (typeof value !== "string" && typeof value !== "number" && !(value instanceof Date)) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

/** Format a date, falling back instead of throwing on a missing or malformed value. */
export function formatDate(value: unknown, pattern: string, fallback = "—"): string {
  const date = validDate(value);
  return date ? format(date, pattern) : fallback;
}

export function timeAgo(value: unknown, fallback = "—"): string {
  const date = validDate(value);
  return date ? formatDistanceToNow(date, { addSuffix: true }) : fallback;
}

export function timeValue(value: unknown): number {
  return validDate(value)?.getTime() ?? 0;
}

const KNOWN_SITES: Array<[RegExp, string]> = [
  [/(^|\.)pollpoint\./i, "PollPoint"],
];

/** Friendly site name from an account URL, e.g. pollpoint.vercel.app -> PollPoint. */
export function siteName(url: string): string {
  let host = "";
  try {
    host = new URL(url).hostname;
  } catch {
    host = url.replace(/^https?:\/\//, "").split("/")[0] ?? "";
  }
  for (const [pattern, name] of KNOWN_SITES) if (pattern.test(host)) return name;
  const parts = host.replace(/^www\./, "").split(".").filter(Boolean);
  const base = parts.length > 1 ? parts[parts.length - 2] : parts[0] ?? "";
  return base ? base.charAt(0).toUpperCase() + base.slice(1) : "Account";
}

export interface AccountLabel {
  /** 1-based position across all accounts, oldest first. */
  serial: number;
  site: string;
  /** Heading such as "PollPoint 2": the site name plus its count within that site. */
  title: string;
}

/** Stable serial numbers and site headings, ordered by creation time. */
export function accountLabels<T extends { id: string; url: string; created_at?: string }>(
  accounts: T[],
): Record<string, AccountLabel> {
  const ordered = [...accounts].sort(
    (a, b) => timeValue(a.created_at) - timeValue(b.created_at) || a.id.localeCompare(b.id),
  );
  const perSite: Record<string, number> = {};
  const labels: Record<string, AccountLabel> = {};
  ordered.forEach((account, index) => {
    const site = siteName(account.url);
    perSite[site] = (perSite[site] ?? 0) + 1;
    labels[account.id] = { serial: index + 1, site, title: `${site} ${perSite[site]}` };
  });
  return labels;
}

const SURVEY_LINK_STATES = new Set(["opened", "finished", "expired"]);
const MAX_LINK_AGE_MS = 7 * 24 * 60 * 60 * 1000;

/**
 * The newest unfinished survey link recorded in these runs' activity logs.
 * Mirrors app/services/survey_links.py: the latest event for a URL decides.
 */
export function pendingSurveyLink(
  runs: Array<{ status?: string; ran_at?: string; finished_at?: string | null; audit_log?: Record<string, unknown>[] | null }>,
  now = Date.now(),
): string | null {
  const events: Array<{ time: number; url: string; state: string }> = [];
  for (const run of runs) {
    for (const entry of run.audit_log ?? []) {
      const url = entry?.survey_url;
      const state = entry?.survey_link;
      const time = timeValue(entry?.timestamp);
      if (typeof url === "string" && typeof state === "string" && SURVEY_LINK_STATES.has(state) && time) {
        events.push({ time, url, state });
      }
    }
  }
  // A completed, empty, or manually stopped run is authoritative: the link
  // was either consumed/expired during that run, or the user explicitly ended
  // the session. Never revive older OPENED audit entries as a dashboard CTA.
  const terminalBarrier = runs.reduce((latest, run) => {
    if (!(run.status === "success" || run.status === "no_survey" || run.status === "failed")) return latest;
    const time = timeValue(run.finished_at) || timeValue(run.ran_at);
    return Math.max(latest, time);
  }, 0);
  events.sort((a, b) => b.time - a.time);
  const decided = new Set<string>();
  for (const { time, url, state } of events) {
    if (decided.has(url)) continue;
    decided.add(url);
    if (state === "opened" && time > terminalBarrier && now - time <= MAX_LINK_AGE_MS) return url;
  }
  return null;
}


/** Newest points balance read from the dashboard (adapter points_selector) in run activity. */
export function latestPoints(runs: Array<{ audit_log?: Record<string, unknown>[] | null }>): number | null {
  const events = runs.flatMap((run) => run.audit_log ?? [])
    .filter((entry) => Number.isSafeInteger(entry?.points_balance) && Number(entry.points_balance) >= 0)
    .sort((a, b) => timeValue(b.timestamp) - timeValue(a.timestamp));
  return events.length ? Number(events[0].points_balance) : null;
}

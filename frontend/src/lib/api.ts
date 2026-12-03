import axios from "axios";

export interface AnswerPolicy {
  opinion_mode: "persona" | "plausible" | "review";
  missing_fact_mode: "review" | "plausible";
  preferences: string;
}
export interface Schedule {
  mode: "daily" | "interval";
  timezone: string;
  hour: number;
  minute: number;
  interval_minutes: number;
  days?: number[];
  dates?: number[];
  months?: number[];
}
export interface SiteAdapter {
  form_selector: string | null;
  assignment_selector: string | null;
  next_selector: string | null;
  submit_selector: string | null;
  success_selector: string | null;
  no_survey_selector: string | null;
  login_selector: string | null;
  readiness_selector: string | null;
  points_selector?: string | null;
  /** Fallback login page opened when cookies fail. */
  login_url?: string | null;
  email?: string | null;
  /** Write-only: never returned. Leave blank to keep the saved password. */
  password?: string | null;
  /** The site logs in with a code sent to `email`. */
  requires_otp?: boolean;
  /** Write-only email app password used to read the login code over IMAP. */
  email_app_password?: string | null;
  /** Monitors the same Gmail inbox used for OTP fallback. */
  email_workflow_enabled?: boolean;
  /** Visible invitation sender used to match incoming survey mail. */
  invitation_sender?: string;
  /** Optional exact subject; blank accepts any subject from this sender. */
  invitation_subject?: string;
  imap_host?: string | null;
  otp_sender?: string | null;
  clear_password?: boolean;
  clear_email_app_password?: boolean;
  /** Read-only flags reported by the API. */
  has_password?: boolean;
  has_email_app_password?: boolean;
  settle_ms: number;
  allowed_hosts: string[];
}
export interface AccountSettings {
  url: string;
  is_active: boolean;
  profile: Record<string, unknown>;
  profile_context: string;
  answer_policy: AnswerPolicy;
  schedule: Schedule;
  adapter: SiteAdapter;
  max_questions: number;
  max_pages: number;
}
export interface SurveyAccount extends AccountSettings {
  id: string;
  has_cookies: boolean;
  next_run_at?: string | null;
  created_at?: string;
}
export interface AccountCreate extends AccountSettings {
  cookies: Record<string, unknown>[];
}
export type AccountUpdate = Partial<AccountCreate>;
export type RunStatus = "queued" | "in_progress" | "success" | "no_survey" | "needs_review" | "failed";
export interface RunLog {
  id: string;
  account_id: string;
  status: RunStatus;
  questions_answered: number;
  error: string | null;
  ran_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  audit_log: Record<string, unknown>[];
  review_reason?: string | null;
  attempts?: number;
  submission_attempted?: boolean;
  retry_of_run_id?: string | null;
}
export interface KnowledgeEntry {
  id: string; account_id: string; question_text: string; context_text: string; answer: string | string[];
  answer_source: string; created_at: string; last_used_at: string; usage_count: number;
}
export interface TriggerResult {
  account_id: string;
  run_id: string;
  status: RunStatus;
  message: string;
  deduplicated: boolean;
  run: RunLog;
}

// Browser requests are same-origin. The API key exists only on the Next server.
const api = axios.create({
  baseURL: "/api/backend",
  headers: { "Content-Type": "application/json" },
});
const segment = (id: string) => encodeURIComponent(id);
export const getAccounts = (): Promise<SurveyAccount[]> =>
  api.get<SurveyAccount[]>("/accounts").then((r) => r.data);
export const getAccount = (id: string): Promise<SurveyAccount> =>
  api.get<SurveyAccount>(`/accounts/${segment(id)}`).then((r) => r.data);
export const createAccount = (data: AccountCreate): Promise<SurveyAccount> =>
  api.post<SurveyAccount>("/accounts", data).then((r) => r.data);
export const updateAccount = (id: string, data: AccountUpdate): Promise<SurveyAccount> =>
  api.patch<SurveyAccount>(`/accounts/${segment(id)}`, data).then((r) => r.data);
export const updateEmailWorkflow = (
  id: string,
  data: {
    enabled: boolean;
    email: string;
    email_app_password?: string | null;
    invitation_sender: string;
    invitation_subject: string;
  },
): Promise<SurveyAccount> =>
  api.put<SurveyAccount>(`/accounts/${segment(id)}/email-workflow`, data).then((r) => r.data);
export const getKnowledgeBase = (id: string, search = ""): Promise<KnowledgeEntry[]> =>
  api.get<KnowledgeEntry[]>(`/accounts/${segment(id)}/knowledge-base`, { params: search ? { search } : {} }).then((r) => r.data);
export const deleteKnowledgeEntry = (accountId: string, entryId: string): Promise<void> =>
  api.delete(`/accounts/${segment(accountId)}/knowledge-base/${segment(entryId)}`).then(() => undefined);
export const clearKnowledgeBase = (id: string): Promise<number> =>
  api.delete<{ deleted: number }>(`/accounts/${segment(id)}/knowledge-base`).then((r) => r.data.deleted);
export const deleteAccount = (id: string): Promise<void> =>
  api.delete(`/accounts/${segment(id)}`).then(() => undefined);
export const getRuns = (): Promise<RunLog[]> =>
  api.get<RunLog[]>("/runs").then((r) => r.data);
export const getRun = (runId: string): Promise<RunLog> =>
  api.get<RunLog>(`/runs/${segment(runId)}`).then((r) => r.data);
export const getRunHistory = (accountId: string): Promise<RunLog[]> =>
  api.get<RunLog[]>(`/runs/${segment(accountId)}/history`).then((r) => r.data);
export const deleteRun = (runId: string): Promise<void> =>
  api.delete(`/runs/${segment(runId)}`).then(() => undefined);
export const cancelRun = (runId: string): Promise<void> =>
  api.post(`/runs/${segment(runId)}/cancel`, {}).then(() => undefined);
export const triggerRun = (accountId: string): Promise<TriggerResult> =>
  api.post<TriggerResult>(`/runs/${segment(accountId)}/trigger`, {}).then((r) => r.data);
export const retryRun = (runId: string): Promise<TriggerResult> =>
  api.post<TriggerResult>(`/runs/${segment(runId)}/retry`, {}).then((r) => r.data);
export const freshStartRun = (accountId: string): Promise<TriggerResult> =>
  api.post<TriggerResult>(`/runs/${segment(accountId)}/fresh-start`, {}).then((r) => r.data);
export const continueRunFromLink = (accountId: string, url: string): Promise<TriggerResult> =>
  api.post<TriggerResult>(`/runs/${segment(accountId)}/continue-link`, { url }).then((r) => r.data);
export interface KillWorkersResult {
  status: "success" | "error";
  workers: number;
  child_processes: number;
  released_runs: number;
  message: string;
}
export const killWorkers = (): Promise<KillWorkersResult> =>
  api.post<KillWorkersResult>("/system/kill-workers", {}).then((r) => r.data);
export type WorkerState = "running" | "restarting" | "stopped" | "stuck" | "duplicate" | "unmanaged" | "unknown";
export interface WorkerStatus {
  state: WorkerState;
  workers: number;
  heartbeat_age_seconds: number | null;
  can_manage: boolean;
  message: string;
}
export interface WorkerActionResult {
  status: "success" | "already_running" | "error";
  message: string;
}
export const getWorkerStatus = (): Promise<WorkerStatus> =>
  api.get<WorkerStatus>("/system/worker-status").then((r) => r.data);
export const startWorker = (): Promise<WorkerActionResult> =>
  api.post<WorkerActionResult>("/system/start-worker", {}).then((r) => r.data);
export const restartWorker = (): Promise<WorkerActionResult> =>
  api.post<WorkerActionResult>("/system/restart-worker", {}).then((r) => r.data);

// Never echo backend validation input: it may contain replacement cookies.
export function apiErrorMessage(error: unknown): string {
  if (axios.isAxiosError(error)) {
    const status = error.response?.status;
    if (status === 401) return "Dashboard authentication is required. Reload to sign in.";
    if (status === 404) return "The requested account or API resource was not found. Refresh the page; if the account exists, restart the API server with the latest routes.";
    if (status === 409) return "Retry could not be queued because another run is already active, or this run is no longer eligible. Refresh the run history and try again.";
    if (status === 422 || status === 400) return "The server rejected these settings. Check the fields and try again.";
    if (status === 503) return "The dashboard server is not fully configured or a required database migration is missing. Check the setup instructions.";
  }
  return "The request failed. Check the connection and try again.";
}

export interface ServiceHealth {
  state: string;
  message: string;
  latency_ms?: number | null;
  mode?: "local" | "hosted";
}
export interface SystemOverview {
  services: { api: ServiceHealth; database: ServiceHealth; worker: WorkerStatus };
  automation: {
    auto_retry_max_attempts: number;
    auto_retry_base_seconds: number;
    llm_model: string;
    llm_fallback_models: string[];
    llm_max_attempts: number;
    llm_configured: boolean;
    run_timeout_seconds: number;
    browser_timeout_ms: number;
    browser_headless: boolean;
  };
}
export const getSystemOverview = (): Promise<SystemOverview> =>
  api.get<SystemOverview>("/system/overview").then((r) => r.data);

export type DesktopPhase = "starting" | "ready" | "stopping" | "stopped" | "error";
export interface DesktopStep {
  key: string;
  label: string;
  state: "pending" | "running" | "done" | "error";
  detail: string;
}
export interface DesktopStatus {
  /** False on server deployments, which have no launcher. */
  desktop: boolean;
  phase: DesktopPhase;
  message: string;
  error: string | null;
  steps: DesktopStep[];
}
/** Launcher state; served by the interface itself, so it works before the API is up. */
export async function getDesktopStatus(): Promise<DesktopStatus> {
  const response = await fetch("/api/desktop/status", { cache: "no-store" });
  if (!response.ok) throw new Error(`Status ${response.status}`);
  return response.json();
}

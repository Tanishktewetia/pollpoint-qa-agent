import type { AccountCreate, AccountUpdate, AnswerPolicy, Schedule, SiteAdapter, SurveyAccount } from "./api";

export const profileFields = [
  ["full_name", "Full name", "text"],
  ["date_of_birth", "Date of birth", "date"],
  ["age", "Age", "number"],
  ["marital_status", "Marital status", "text"],
  ["children", "Children (count or description)", "text"],
  ["income_bracket", "Income bracket", "text"],
  ["occupation", "Occupation", "text"],
  ["country", "Country", "text"],
  ["gender", "Gender", "text"],
  ["state", "State", "text"],
  ["city", "City", "text"],
  ["postal_code", "PIN / postal code", "text"],
] as const;

export const adapterFields = [
  ["form_selector", "Form root", "Container around the survey questions."],
  ["assignment_selector", "Assignment link", "Available assignment on the dashboard."],
  ["next_selector", "Next page", "Control that advances to the next page."],
  ["submit_selector", "Final submit", "Control that submits the completed survey."],
  ["success_selector", "Confirmed success", "Visible confirmation after a successful submission."],
  ["no_survey_selector", "No survey available", "Message shown when no assignment is available."],
  ["login_selector", "Login required", "Login form or expired-session indicator."],
  ["points_selector", "Points balance", "Optional element on the dashboard that shows the points balance. Read before and after each survey to log the points credited."],
  ["readiness_selector", "Conditional fields ready", "Optional selector that signals async conditional fields are ready to read. Leave blank to use the settle window alone."],
] as const;

export const defaultSchedule: Schedule = {
  mode: "daily", timezone: "Asia/Kolkata", hour: 9, minute: 0, interval_minutes: 120,
  days: [], dates: [], months: [],
};
export const defaultAdapter: SiteAdapter = {
  form_selector: null, assignment_selector: null, next_selector: null,
  submit_selector: null, success_selector: null, no_survey_selector: null,
  login_selector: null, readiness_selector: null, points_selector: null, settle_ms: 1500, allowed_hosts: [],
  login_url: null, email: null, password: null, requires_otp: false,
  email_app_password: null, invitation_sender: "", invitation_subject: "",
  imap_host: null, otp_sender: null,
};

/** Where to create an app password, keyed by email domain. */
export const appPasswordGuides: Array<{ provider: string; domains: string[]; url: string; steps: string[] }> = [
  {
    provider: "Gmail / Google Workspace",
    domains: ["gmail.com", "googlemail.com"],
    url: "https://support.google.com/accounts/answer/185833",
    steps: [
      "Turn on 2-Step Verification for the Google account (myaccount.google.com → Security).",
      "Open myaccount.google.com/apppasswords.",
      "Enter a name such as \"PollPoint QA Agent\" and click Create.",
      "Copy the 16-character password and paste it here (spaces are fine).",
    ],
  },
  {
    provider: "Outlook / Hotmail / Microsoft",
    domains: ["outlook.com", "hotmail.com", "live.com", "msn.com"],
    url: "https://support.microsoft.com/en-us/account-billing/how-to-get-and-use-app-passwords-5896ed9b-4263-e681-128a-a6f2979a7944",
    steps: [
      "Turn on two-step verification at account.microsoft.com/security.",
      "Open Advanced security options → App passwords → Create a new app password.",
      "Copy the generated password and paste it here.",
    ],
  },
  {
    provider: "Yahoo Mail",
    domains: ["yahoo.com", "yahoo.co.in", "ymail.com"],
    url: "https://help.yahoo.com/kb/SLN15241.html",
    steps: [
      "Open Yahoo Account Info → Account security.",
      "Click Generate app password (or Manage app passwords), name it, and click Generate.",
      "Copy the password and paste it here.",
    ],
  },
  {
    provider: "iCloud Mail",
    domains: ["icloud.com", "me.com", "mac.com"],
    url: "https://support.apple.com/en-us/102654",
    steps: [
      "Sign in at account.apple.com with two-factor authentication on.",
      "Go to Sign-In and Security → App-Specific Passwords → Generate.",
      "Copy the password and paste it here.",
    ],
  },
  {
    provider: "Zoho Mail",
    domains: ["zoho.com", "zohomail.in"],
    url: "https://www.zoho.com/mail/help/adminconsole/two-factor-authentication.html",
    steps: [
      "In Zoho Accounts open Security → App Passwords.",
      "Click Generate New Password, name it, and copy the password here.",
      "Make sure IMAP access is enabled in Zoho Mail settings.",
    ],
  },
];

export function appPasswordGuideFor(email: string | null | undefined) {
  const domain = (email ?? "").split("@")[1]?.trim().toLowerCase() ?? "";
  return appPasswordGuides.find((guide) => guide.domains.includes(domain)) ?? null;
}
export interface ExtraFact { key: string; value: string; type: "text" | "json" }
export interface AccountDraft {
  url: string;
  cookies: string;
  isActive: boolean;
  profile: Record<string, string>;
  profileContext: string;
  extraFacts: ExtraFact[];
  policy: AnswerPolicy;
  schedule: Schedule;
  time: string;
  interval: string;
  adapter: SiteAdapter;
  settleMs: string;
  allowedHosts: string;
  maxQuestions: string;
  maxPages: string;
}

const display = (value: unknown): string => value == null ? "" : typeof value === "string" ? value : JSON.stringify(value);
export function initialDraft(account?: SurveyAccount): AccountDraft {
  const profile = account?.profile ?? {};
  const schedule = { ...defaultSchedule, ...account?.schedule };
  const known = new Set<string>(profileFields.map(([key]) => key));
  return {
    url: account?.url ?? "", cookies: "", isActive: account?.is_active ?? true,
    profile: Object.fromEntries(profileFields.map(([key]) => [key, display(profile[key])])),
    profileContext: account?.profile_context ?? "",
    extraFacts: Object.entries(profile).filter(([key]) => !known.has(key)).map(([key, value]) => ({
      key, value: value === null ? "null" : display(value), type: typeof value === "string" ? "text" : "json",
    })),
    policy: { opinion_mode: "persona", missing_fact_mode: "plausible", preferences: "", ...account?.answer_policy },
    schedule,
    time: `${String(schedule.hour).padStart(2, "0")}:${String(schedule.minute).padStart(2, "0")}`,
    interval: String(schedule.interval_minutes),
    // Secrets are never returned; the form starts them blank ("keep saved").
    adapter: { ...defaultAdapter, ...account?.adapter, password: null, email_app_password: null, clear_password: false, clear_email_app_password: false },
    settleMs: String(account?.adapter?.settle_ms ?? 1500),
    allowedHosts: (account?.adapter?.allowed_hosts ?? []).join("\n"),
    maxQuestions: String(account?.max_questions ?? 100), maxPages: String(account?.max_pages ?? 30),
  };
}

function integer(value: string, label: string, minimum = 1, maximum = Number.MAX_SAFE_INTEGER): number {
  if (!/^\d+$/.test(value) || !Number.isSafeInteger(Number(value)) || Number(value) < minimum || Number(value) > maximum) {
    throw new Error(`${label} must be a whole number ${maximum === Number.MAX_SAFE_INTEGER ? `of at least ${minimum}` : `between ${minimum} and ${maximum}`}.`);
  }
  return Number(value);
}
function parseJSON(value: string, label: string): unknown {
  try { return JSON.parse(value); } catch { throw new Error(`${label} must contain valid JSON.`); }
}

export function accountPayload(draft: AccountDraft, account?: SurveyAccount): AccountCreate | AccountUpdate {
  let url: URL;
  try { url = new URL(draft.url.trim()); } catch { throw new Error("Enter a valid survey URL."); }
  if (!["https:", "http:"].includes(url.protocol) || url.username || url.password) {
    throw new Error("Survey URL must use HTTP or HTTPS and must not contain credentials.");
  }
  const profile: Record<string, unknown> = {};
  for (const [key] of profileFields) {
    const value = draft.profile[key].trim();
    // Preserve existing typed values when untouched, including structured children facts.
    if (account && draft.profile[key] === display(account.profile?.[key]) && key in (account.profile ?? {})) {
      profile[key] = account.profile[key];
    } else if (value) {
      profile[key] = key === "age" ? integer(value, "Age", 0)
        : key === "children" && /^\d+$/.test(value) ? integer(value, "Children", 0) : value;
    }
  }
  const used = new Set<string>(profileFields.map(([key]) => key));
  for (const fact of draft.extraFacts) {
    const key = fact.key.trim();
    if (!key) throw new Error("Give each extra fact a name, or remove the empty row.");
    if (used.has(key) || ["__proto__", "constructor", "prototype"].includes(key)) {
      throw new Error("Extra fact names must be unique and must not replace the standard profile fields.");
    }
    used.add(key);
    profile[key] = fact.type === "json" ? parseJSON(fact.value, "Extra fact") : fact.value;
  }
  const timezone = draft.schedule.timezone.trim();
  try {
    if (!timezone) throw new Error();
    new Intl.DateTimeFormat("en", { timeZone: timezone }).format();
  } catch { throw new Error("Enter a valid IANA timezone, such as Asia/Kolkata."); }
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(draft.time)) throw new Error("Choose a valid daily time.");
  const [hour, minute] = draft.time.split(":").map(Number);
  const allowedHosts = Array.from(new Set(draft.allowedHosts.split(/[\s,]+/).filter(Boolean)));
  if (allowedHosts.length > 30) throw new Error("Use no more than 30 allowed hosts.");
  if (allowedHosts.some((host) => !/^(?=.{1,253}$)[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?$/.test(host) || host.includes(".."))) {
    throw new Error("Allowed hosts must be hostnames only, without a scheme, path, port, or wildcard.");
  }
  const fallbackEmail = draft.adapter.email?.trim() || "";
  if (!account && !fallbackEmail) throw new Error("Enter an email address for fallback login.");
  if (!account && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(fallbackEmail)) throw new Error("Enter a valid email address for fallback login.");
  const adapter = { ...draft.adapter, allowed_hosts: allowedHosts, settle_ms: integer(draft.settleMs, "Settle window", 0, 15000) };
  // Read-only flags never go back to the API; blank secrets keep the saved ones.
  delete adapter.has_password;
  delete adapter.has_email_app_password;
  adapter.email = draft.adapter.email?.trim() || null;
  adapter.password = draft.adapter.password || null;
  adapter.email_app_password = draft.adapter.email_app_password?.replace(/\s+/g, "") || null;
  adapter.imap_host = draft.adapter.imap_host?.trim().toLowerCase() || null;
  adapter.otp_sender = draft.adapter.otp_sender?.trim() || null;
  adapter.login_url = draft.adapter.login_url?.trim() || null;
  if (adapter.login_url) {
    let login: URL;
    try { login = new URL(adapter.login_url); } catch { throw new Error("Enter a valid fallback login URL, or leave it blank."); }
    if (!["https:", "http:"].includes(login.protocol) || login.username || login.password) {
      throw new Error("Fallback login URL must use HTTP or HTTPS and must not contain credentials.");
    }
  }
  if (adapter.imap_host && !/^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$/.test(adapter.imap_host)) {
    throw new Error("IMAP server must be a hostname such as imap.gmail.com.");
  }
  if (adapter.requires_otp && !adapter.email) {
    throw new Error("Enter the email address that receives the login code.");
  }
  if (adapter.requires_otp && !adapter.email_app_password && !account?.adapter?.has_email_app_password) {
    throw new Error("Add the email app password so the agent can read the login code from the inbox.");
  }
  if (adapter.email_workflow_enabled) {
    if (!fallbackEmail || !/^[^\s@]+@(?:gmail\.com|googlemail\.com)$/i.test(fallbackEmail)) {
      throw new Error("Email invitation monitoring requires a Gmail address.");
    }
    if (adapter.clear_email_app_password || (!adapter.email_app_password && !account?.adapter?.has_email_app_password)) {
      throw new Error("Disable email invitation monitoring before removing its Gmail app password.");
    }
  }
  for (const [key, label] of adapterFields) {
    adapter[key] = draft.adapter[key]?.trim() || null;
    if ((adapter[key]?.length ?? 0) > 1000) throw new Error(`${label} selector must be at most 1,000 characters.`);
  }
  if (draft.policy.preferences.length > 12000) throw new Error("Preferences must be at most 12,000 characters.");
  const result: AccountUpdate = {
    url: draft.url.trim(), is_active: draft.isActive, profile, profile_context: draft.profileContext.trim(), answer_policy: { ...draft.policy },
    schedule: { ...draft.schedule, timezone, hour, minute, interval_minutes: integer(draft.interval, "Interval", 1, 525600) },
    adapter, max_questions: integer(draft.maxQuestions, "Question limit", 1, 1000), max_pages: integer(draft.maxPages, "Page limit", 1, 500),
  };
  if (!account && !draft.cookies.trim()) {
    // A new account may sign in with its saved credentials alone.
    result.cookies = [];
  } else if (draft.cookies.trim()) {
    const cookies = parseJSON(draft.cookies, "Cookies");
    if (!Array.isArray(cookies) || cookies.length > 500 || cookies.some((cookie) => !cookie || typeof cookie !== "object" ||
        Array.isArray(cookie) || typeof cookie.name !== "string" || !cookie.name || typeof cookie.value !== "string" ||
        (!cookie.url && !cookie.domain))) {
      throw new Error("Cookies must be a JSON array of up to 500 objects with a name, string value, and domain or URL. Use [] for no cookies.");
    }
    result.cookies = cookies;
  }
  if (draft.profileContext.length > 20000) throw new Error("Generic profile text must be at most 20,000 characters.");
  return result;
}

export function scheduleSummary(schedule?: Schedule): string {
  if (!schedule) return "Schedule not configured";
  if (schedule.mode === "interval") {
    const minutes = schedule.interval_minutes;
    const every = minutes >= 60 && minutes % 60 === 0 ? `${minutes / 60} hour${minutes === 60 ? "" : "s"}` : `${minutes} minutes`;
    return `Every ${every} · ${schedule.timezone}`;
  }
  return `Daily at ${String(schedule.hour).padStart(2, "0")}:${String(schedule.minute).padStart(2, "0")} · ${schedule.timezone}`;
}

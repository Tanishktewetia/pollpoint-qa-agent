"use client";

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft, BookOpen, ChevronRight, ExternalLink, KeyRound, Loader2, Mail, Plus, Cookie, Trash2 } from "lucide-react";
import { apiErrorMessage, createAccount, updateAccount, type AccountCreate, type SiteAdapter, type SurveyAccount } from "@/lib/api";
import { accountPayload, adapterFields, appPasswordGuideFor, appPasswordGuides, initialDraft, scheduleSummary, type ExtraFact } from "@/lib/account-form";
import { cn, siteName } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Field, Input, NativeSelect, Segmented, Switch, Textarea } from "@/components/ui/form";
import { Notice, PageHeader } from "@/components/ui/primitives";
import { useToast } from "@/components/ui/use-toast";

type SignIn = "otp" | "password" | "session";
type Unit = "minutes" | "hours";

const sections = [
  ["site", "Survey site"], ["sign-in", "Sign-in"], ["profile", "Respondent profile"],
  ["answers", "Answer style"], ["schedule", "Schedule"], ["advanced", "Advanced"],
] as const;

const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const SUGGESTIONS: Record<string, string[]> = {
  gender: ["Male", "Female", "Non-binary", "Prefer not to say"],
  marital_status: ["Single", "Married", "Living with partner", "Separated", "Divorced", "Widowed"],
  income_bracket: [],
};

function Section({ id, title, description, children }: { id: string; title: string; description: ReactNode; children: ReactNode }) {
  return (
    <section id={id} aria-labelledby={`${id}-title`} className="scroll-mt-4 grid gap-x-8 gap-y-4 border-b py-6 first:pt-1 last:border-b-0 lg:grid-cols-[220px_minmax(0,1fr)]">
      <div>
        <h2 id={`${id}-title`} className="text-sm font-semibold text-foreground">{title}</h2>
        <p className="mt-1 text-xs leading-[18px] text-muted-foreground">{description}</p>
      </div>
      <div className="min-w-0 space-y-4">{children}</div>
    </section>
  );
}

function Chip({ active, onClick, children }: { active: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <button type="button" aria-pressed={active} onClick={onClick}
      className={cn("h-7 min-w-[40px] rounded-md border px-2 text-xs font-medium transition-colors focus-visible:ring-2 focus-visible:ring-ring/70",
        active ? "border-primary/50 bg-primary/15 text-foreground" : "border-input bg-field text-muted-foreground hover:text-foreground")}>
      {children}
    </button>
  );
}

function ageFrom(dateOfBirth: string): number | null {
  const born = new Date(dateOfBirth);
  if (!dateOfBirth || Number.isNaN(born.getTime())) return null;
  const today = new Date();
  const age = today.getFullYear() - born.getFullYear() - (today < new Date(today.getFullYear(), born.getMonth(), born.getDate()) ? 1 : 0);
  return age >= 0 && age < 130 ? age : null;
}

export function AccountForm({ account }: { account?: SurveyAccount }) {
  const [draft, setDraft] = useState(() => initialDraft(account));
  const [signIn, setSignIn] = useState<SignIn>(() => account
    ? (account.adapter?.requires_otp ? "otp" : account.adapter?.has_password ? "password" : "session") : "otp");
  const [signInTouched, setSignInTouched] = useState(false);
  const [unit, setUnit] = useState<Unit>(() => Number(draft.interval) >= 60 && Number(draft.interval) % 60 === 0 ? "hours" : "minutes");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [showGuide, setShowGuide] = useState(false);
  const [zones, setZones] = useState<string[]>([]);
  const submitting = useRef(false);
  const errorRef = useRef<HTMLDivElement>(null);
  const router = useRouter();
  const queryClient = useQueryClient();
  const { toast } = useToast();

  const set = <K extends keyof typeof draft>(key: K, value: (typeof draft)[K]) => setDraft((old) => ({ ...old, [key]: value }));
  const setAdapter = (change: Partial<SiteAdapter>) => setDraft((old) => ({ ...old, adapter: { ...old.adapter, ...change } }));
  const setProfile = (key: string, value: string) => setDraft((old) => ({ ...old, profile: { ...old.profile, [key]: value } }));
  const setSchedule = (change: Partial<typeof draft.schedule>) => setDraft((old) => ({ ...old, schedule: { ...old.schedule, ...change } }));
  const updateFact = (index: number, change: Partial<ExtraFact>) => set("extraFacts", draft.extraFacts.map((fact, i) => i === index ? { ...fact, ...change } : fact));

  useEffect(() => {
    try { setZones(Intl.supportedValuesOf("timeZone")); } catch { /* The field still accepts a typed zone. */ }
    // Older versions saved the new-account form, including the site password, to session storage.
    try {
      for (const key of Object.keys(window.sessionStorage)) if (key.startsWith("survey-agent-account-draft:")) window.sessionStorage.removeItem(key);
    } catch { /* Storage may be unavailable. */ }
  }, []);

  const site = useMemo(() => { try { return siteName(new URL(draft.url.trim()).href); } catch { return ""; } }, [draft.url]);
  // Most sites sign in with a password; suggest that until the user chooses.
  useEffect(() => {
    if (!account && !signInTouched && site) setSignIn("password");
  }, [account, signInTouched, site]);

  const guide = appPasswordGuideFor(draft.adapter.email);
  const hasSavedAppPassword = !!account?.adapter?.has_email_app_password && !draft.adapter.clear_email_app_password;
  const hasSavedPassword = !!account?.adapter?.has_password && !draft.adapter.clear_password;
  const computedAge = ageFrom(draft.profile.date_of_birth);
  const intervalShown = unit === "hours" ? String(Math.max(1, Math.round(Number(draft.interval) / 60) || 1)) : draft.interval;
  const settleError = !/^\d+$/.test(draft.settleMs) || Number(draft.settleMs) > 15000 ? "Enter a whole number from 0 to 15,000." : "";

  const fail = (message: string) => { setError(message); requestAnimationFrame(() => errorRef.current?.focus()); };

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (submitting.current) return;
    setError("");
    const adapter = { ...draft.adapter, requires_otp: signIn === "otp" };
    if (signIn === "password" && !adapter.password && !hasSavedPassword) return fail("Enter the survey site password, or choose another sign-in method.");
    if (signIn === "session" && !account?.has_cookies && !draft.cookies.trim()) return fail("Paste the browser session cookies, or choose another sign-in method.");
    let payload;
    try { payload = accountPayload({ ...draft, adapter }, account); }
    catch (cause) { return fail(cause instanceof Error ? cause.message : "Check the account settings."); }
    submitting.current = true;
    setSaving(true);
    try {
      const saved = account ? await updateAccount(account.id, payload) : await createAccount(payload as AccountCreate);
      set("cookies", "");
      queryClient.setQueryData(["account", saved.id], saved);
      await queryClient.invalidateQueries({ queryKey: ["accounts"] });
      toast({ title: account ? "Account saved" : "Account added", description: account ? undefined : "Start its first run from Accounts to check that sign-in works." });
      router.push("/accounts");
    } catch (cause) { fail(apiErrorMessage(cause)); }
    finally { setSaving(false); submitting.current = false; }
  }

  return (
    <form onSubmit={submit} className="page" noValidate>
      <PageHeader
        leading={<Button asChild variant="ghost" size="icon" aria-label="Back to accounts"><Link href="/accounts"><ArrowLeft className="h-4 w-4" /></Link></Button>}
        title={account ? "Edit account" : "New account"}
        subtitle={account ? (account.adapter?.email || account.url) : "Only the site address and sign-in are required. Everything else has a working default."}
        actions={<>
          {account && <Button asChild variant="secondary"><Link href={`/accounts/${encodeURIComponent(account.id)}/knowledge-base`}><BookOpen className="h-3.5 w-3.5" />Knowledge base</Link></Button>}
          <Button variant="ghost" onClick={() => router.push("/accounts")} disabled={saving}>Cancel</Button>
          <Button type="submit" disabled={saving}>{saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}{saving ? "Saving" : account ? "Save changes" : "Add account"}</Button>
        </>} />
      <div className="flex min-h-0 flex-1">
        <nav aria-label="Form sections" className="hidden w-48 shrink-0 border-r px-3 py-5 xl:block">
          <p className="eyebrow mb-2 px-2.5">Sections</p>
          {sections.map(([id, label]) => (
            <a key={id} href={`#${id}`} className="flex h-8 items-center justify-between rounded-md px-2.5 text-sm text-muted-foreground hover:bg-accent/60 hover:text-foreground">{label}<ChevronRight className="h-3.5 w-3.5 opacity-50" /></a>
          ))}
        </nav>
        <fieldset disabled={saving} className="min-w-0 flex-1 overflow-y-auto px-8 py-5 disabled:opacity-70">
          <div className="mx-auto max-w-[900px]">
            {error && <div ref={errorRef} tabIndex={-1} className="mb-4 outline-none"><Notice tone="danger" icon={AlertTriangle}>{error}</Notice></div>}

            <Section id="site" title="Survey site" description="The page you land on after signing in, where the site lists the participant's surveys.">
              <Field label="Dashboard address" hint={site ? `Recognised as ${site}.` : "Copy it from the browser address bar while signed in."}>
                <Input type="url" required autoFocus={!account} placeholder="https://pollpoint.vercel.app/dashboard" value={draft.url} onChange={(event) => set("url", event.target.value)} />
              </Field>
            </Section>

            <Section id="sign-in" title="Sign-in" description="How the agent signs in to the survey site. Secrets are encrypted on this PC and never shown again.">
              <Field label="Account email" hint="The email address you use on the survey site.">
                <Input type="email" required inputMode="email" autoComplete="off" placeholder="you@example.com" value={draft.adapter.email ?? ""} onChange={(event) => setAdapter({ email: event.target.value })} />
              </Field>
              <div>
                <p className="mb-1.5 text-xs font-medium text-foreground">Sign-in method</p>
                <Segmented label="Sign-in method" value={signIn} onChange={(value) => { setSignIn(value); setSignInTouched(true); }} options={[
                  { value: "otp", label: "Emailed code", icon: <Mail className="h-3.5 w-3.5" /> },
                  { value: "password", label: "Password", icon: <KeyRound className="h-3.5 w-3.5" /> },
                  { value: "session", label: "Browser session only", icon: <Cookie className="h-3.5 w-3.5" /> },
                ]} />
                <p className="mt-1.5 text-xs leading-[18px] text-muted-foreground">
                  {signIn === "otp" ? "The site emails a one-time login code. The agent requests the code, reads it from the inbox and types it in."
                    : signIn === "password" ? "The site signs in with the email above and a password."
                      : "The agent uses cookies copied from your browser. When they expire, the run stops until you paste new ones."}
                </p>
              </div>

              {signIn === "otp" && (
                <div className="space-y-3 rounded-md border bg-panel p-4">
                  <Field label="Email app password" hint={hasSavedAppPassword ? "One is saved. Leave blank to keep it." : "Lets the agent read the login code from this inbox. It is not your normal email password."}>
                    <Input type="password" autoComplete="new-password" spellCheck={false} placeholder={hasSavedAppPassword ? "Saved" : "16-character app password"}
                      value={draft.adapter.email_app_password ?? ""} onChange={(event) => setAdapter({ email_app_password: event.target.value, clear_email_app_password: false })} />
                  </Field>
                  <button type="button" aria-expanded={showGuide} onClick={() => setShowGuide(!showGuide)} className="text-xs font-medium text-primary hover:underline">{showGuide ? "Hide" : "How do I get"} an app password{showGuide ? " steps" : "?"}</button>
                  {showGuide && (
                    <div className="space-y-3 rounded-md border bg-field p-3 text-xs leading-[18px]">
                      <p className="text-muted-foreground">Providers offer app passwords once two-step verification is on. Create one for PollPoint QA Agent; you can revoke it from the same page at any time.</p>
                      {(guide ? [guide] : appPasswordGuides).map((item) => (
                        <div key={item.provider}>
                          <p className="font-medium text-foreground">{item.provider}</p>
                          <ol className="mt-1 list-decimal space-y-0.5 pl-5 text-muted-foreground">{item.steps.map((step) => <li key={step}>{step}</li>)}</ol>
                          <a href={item.url} target="_blank" rel="noopener noreferrer" className="mt-1 inline-flex items-center gap-1 text-primary hover:underline">Official guide<ExternalLink className="h-3 w-3" /></a>
                        </div>
                      ))}
                    </div>
                  )}
                  {account?.adapter?.has_email_app_password && (
                    <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" className="h-3.5 w-3.5 accent-[hsl(var(--primary))]" checked={draft.adapter.clear_email_app_password ?? false} onChange={(event) => setAdapter({ clear_email_app_password: event.target.checked, email_app_password: null })} />Remove the saved app password</label>
                  )}
                </div>
              )}
              {signIn === "password" && (
                <div className="space-y-3 rounded-md border bg-panel p-4">
                  <Field label="Survey site password" hint={hasSavedPassword ? "One is saved. Leave blank to keep it." : undefined}>
                    <Input type="password" autoComplete="new-password" placeholder={hasSavedPassword ? "Saved" : ""} value={draft.adapter.password ?? ""} onChange={(event) => setAdapter({ password: event.target.value, clear_password: false })} />
                  </Field>
                  {account?.adapter?.has_password && (
                    <label className="flex items-center gap-2 text-xs text-muted-foreground"><input type="checkbox" className="h-3.5 w-3.5 accent-[hsl(var(--primary))]" checked={draft.adapter.clear_password ?? false} onChange={(event) => setAdapter({ clear_password: event.target.checked, password: null })} />Remove the saved password</label>
                  )}
                </div>
              )}
              <details className="rounded-md border bg-panel" open={signIn === "session"}>
                <summary className="flex cursor-pointer items-center justify-between px-4 py-2.5 text-sm text-foreground hover:bg-accent/40">
                  <span>Browser session cookies {signIn !== "session" && <span className="text-xs text-muted-foreground">· optional, skips the first sign-in</span>}</span>
                  <span className="text-xs text-muted-foreground">{draft.cookies.trim() ? "New cookies entered" : account?.has_cookies ? "Saved" : "None"}</span>
                </summary>
                <div className="space-y-2 border-t p-4">
                  <Textarea rows={4} autoComplete="off" spellCheck={false} aria-label="Session cookies (JSON)" className="font-mono text-xs" value={draft.cookies} onChange={(event) => set("cookies", event.target.value)}
                    placeholder={'[{"name":"session","value":"…","domain":"example.com","path":"/"}]'} />
                  <p className="text-xs leading-[18px] text-muted-foreground">
                    Sign in to the site in your browser, export its cookies as JSON with a cookie-export extension, and paste them here.
                    {account ? " Leave blank to keep the saved session; enter [] to remove it." : ""} Cookies are encrypted and never shown again.
                  </p>
                </div>
              </details>
            </Section>

            <Section id="profile" title="Respondent profile" description="Facts the agent uses to answer questions about you. Fill in what you know; anything left blank is answered plausibly unless you change that under Answer style.">
              <div className="grid gap-4 sm:grid-cols-2">
                <Field label="Full name" optional><Input value={draft.profile.full_name} onChange={(event) => setProfile("full_name", event.target.value)} /></Field>
                <Field label="Date of birth" optional hint={computedAge != null ? `Age ${computedAge}.` : undefined}><Input type="date" value={draft.profile.date_of_birth} onChange={(event) => setProfile("date_of_birth", event.target.value)} /></Field>
                {(!draft.profile.date_of_birth || draft.profile.age) && (
                  <Field label="Age" optional hint="Only needed if you leave the date of birth blank."><Input type="number" min={0} step={1} value={draft.profile.age} onChange={(event) => setProfile("age", event.target.value)} /></Field>
                )}
                <Field label="Gender" optional><Input list="gender-options" value={draft.profile.gender} onChange={(event) => setProfile("gender", event.target.value)} /></Field>
                <Field label="Marital status" optional><Input list="marital_status-options" value={draft.profile.marital_status} onChange={(event) => setProfile("marital_status", event.target.value)} /></Field>
                <Field label="Children" optional hint="A number, or a short description."><Input value={draft.profile.children} onChange={(event) => setProfile("children", event.target.value)} placeholder="0" /></Field>
                <Field label="Occupation" optional><Input value={draft.profile.occupation} onChange={(event) => setProfile("occupation", event.target.value)} /></Field>
                <Field label="Income" optional hint="As you would state it in a survey."><Input value={draft.profile.income_bracket} onChange={(event) => setProfile("income_bracket", event.target.value)} placeholder="₹50,000 per month" /></Field>
                <Field label="Country" optional><Input value={draft.profile.country} onChange={(event) => setProfile("country", event.target.value)} /></Field>
                <Field label="State or region" optional><Input value={draft.profile.state} onChange={(event) => setProfile("state", event.target.value)} /></Field>
                <Field label="City" optional><Input value={draft.profile.city} onChange={(event) => setProfile("city", event.target.value)} /></Field>
                <Field label="Postal code" optional><Input value={draft.profile.postal_code} onChange={(event) => setProfile("postal_code", event.target.value)} /></Field>
              </div>
              {Object.entries(SUGGESTIONS).map(([key, values]) => <datalist key={key} id={`${key}-options`}>{values.map((value) => <option key={value} value={value} />)}</datalist>)}

              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <p className="text-xs font-medium text-foreground">Other facts <span className="font-normal text-muted-foreground">Optional</span></p>
                  <Button variant="secondary" size="sm" onClick={() => set("extraFacts", [...draft.extraFacts, { key: "", value: "", type: "text" }])}><Plus className="h-3.5 w-3.5" />Add fact</Button>
                </div>
                {draft.extraFacts.length === 0 && <p className="text-xs text-muted-foreground">Anything surveys often ask that is not listed above, for example education, car owned or mobile network.</p>}
                {draft.extraFacts.map((fact, index) => (
                  <div key={index} className="grid grid-cols-[minmax(0,180px)_minmax(0,1fr)_auto] items-start gap-2">
                    <Input required aria-label={`Fact ${index + 1} name`} placeholder="Name, e.g. education" value={fact.key} onChange={(event) => updateFact(index, { key: event.target.value })} />
                    <Input aria-label={`Fact ${index + 1} value`} placeholder="Value" value={fact.value} spellCheck={fact.type === "text"} className={fact.type === "json" ? "font-mono text-xs" : undefined} onChange={(event) => updateFact(index, { value: event.target.value })} />
                    <Button variant="ghost" size="icon" aria-label={`Remove fact ${index + 1}`} onClick={() => set("extraFacts", draft.extraFacts.filter((_, i) => i !== index))}><Trash2 className="h-4 w-4" /></Button>
                  </div>
                ))}
              </div>
              <Field label="Notes about you" optional hint="Free text the model reads as background: interests, habits, brands you use. It is treated as information, never as instructions.">
                <Textarea rows={4} maxLength={20000} value={draft.profileContext} onChange={(event) => set("profileContext", event.target.value)} placeholder="I live in a metro city, cook at home most days, prefer practical products and follow cricket." />
              </Field>
            </Section>

            <Section id="answers" title="Answer style" description="How opinion questions are answered, and what happens when a fact is missing from the profile.">
              <Field label="Your views and preferences" optional hint="Used for opinion questions so answers stay consistent with you.">
                <Textarea rows={3} maxLength={12000} value={draft.policy.preferences} onChange={(event) => set("policy", { ...draft.policy, preferences: event.target.value })} placeholder="Moderate on politics, positive about technology, price-conscious shopper." />
              </Field>
              <div className="grid gap-4 sm:grid-cols-2">
                <Field label="Opinion questions">
                  <NativeSelect value={draft.policy.opinion_mode} onChange={(event) => set("policy", { ...draft.policy, opinion_mode: event.target.value as typeof draft.policy.opinion_mode })}>
                    <option value="persona">Answer from my profile and views</option>
                    <option value="plausible">Answer with any plausible opinion</option>
                    <option value="review">Stop and ask me</option>
                  </NativeSelect>
                </Field>
                <Field label="When a profile fact is missing">
                  <NativeSelect value={draft.policy.missing_fact_mode} onChange={(event) => set("policy", { ...draft.policy, missing_fact_mode: event.target.value as typeof draft.policy.missing_fact_mode })}>
                    <option value="plausible">Answer plausibly and continue</option>
                    <option value="review">Stop and ask me</option>
                  </NativeSelect>
                </Field>
              </div>
            </Section>

            <Section id="schedule" title="Schedule" description="When the agent checks this account for surveys. You can always start a run by hand, whatever is set here.">
              <label className="flex items-center gap-2.5 text-sm text-foreground"><Switch label="Check automatically" checked={draft.isActive} onCheckedChange={(checked) => set("isActive", checked)} />Check automatically</label>
              <div className={cn("space-y-4", !draft.isActive && "opacity-60")}>
                <Segmented label="Frequency" value={draft.schedule.mode} onChange={(mode) => setSchedule({ mode })} options={[{ value: "daily", label: "At a set time" }, { value: "interval", label: "Repeatedly" }]} />
                <div className="grid gap-4 sm:grid-cols-2">
                  {draft.schedule.mode === "daily" ? (
                    <Field label="Time"><Input required type="time" value={draft.time} onChange={(event) => set("time", event.target.value)} /></Field>
                  ) : (
                    <Field label="Check every">
                      <div className="flex gap-2">
                        <Input required type="number" min={1} step={1} value={intervalShown} className="w-24"
                          onChange={(event) => set("interval", unit === "hours" ? String(Number(event.target.value) * 60) : event.target.value)} />
                        <NativeSelect aria-label="Interval unit" value={unit} className="w-28" onChange={(event) => {
                          const next = event.target.value as Unit;
                          set("interval", next === "hours" ? String(Math.max(1, Math.round(Number(draft.interval) / 60) || 1) * 60) : draft.interval);
                          setUnit(next);
                        }}><option value="minutes">minutes</option><option value="hours">hours</option></NativeSelect>
                      </div>
                    </Field>
                  )}
                  <Field label="Timezone"><Input required list="timezone-options" value={draft.schedule.timezone} onChange={(event) => setSchedule({ timezone: event.target.value })} /></Field>
                  <datalist id="timezone-options">{zones.map((zone) => <option key={zone} value={zone} />)}</datalist>
                </div>
                {draft.schedule.mode === "daily" && (
                  <div>
                    <p className="mb-1.5 text-xs font-medium text-foreground">Days <span className="font-normal text-muted-foreground">None selected means every day</span></p>
                    <div className="flex flex-wrap gap-1.5">
                      {DAYS.map((day, index) => {
                        const days = draft.schedule.days ?? [];
                        return <Chip key={day} active={days.includes(index)} onClick={() => setSchedule({ days: days.includes(index) ? days.filter((value) => value !== index) : [...days, index].sort() })}>{day}</Chip>;
                      })}
                    </div>
                  </div>
                )}
                <p className="text-xs text-muted-foreground">{draft.isActive ? scheduleSummary({ ...draft.schedule, interval_minutes: Number(draft.interval) || draft.schedule.interval_minutes, hour: Number(draft.time.split(":")[0]) || 0, minute: Number(draft.time.split(":")[1]) || 0 }) : "Automatic checks are off. Run now on the Accounts page still works."}</p>
              </div>
            </Section>

            <section id="advanced" className="scroll-mt-4 py-6">
              <details className="rounded-md border bg-panel">
                <summary className="flex cursor-pointer items-center justify-between px-4 py-3 hover:bg-accent/40">
                  <span><span className="text-sm font-semibold text-foreground">Advanced</span><span className="ml-2 text-xs text-muted-foreground">Site selectors, limits and login overrides. Most sites need none of these.</span></span>
                  <ChevronRight className="h-4 w-4 text-muted-foreground" />
                </summary>
                <div className="space-y-6 border-t p-4">
                  <div className="space-y-3">
                    <p className="eyebrow">Sign-in overrides</p>
                    <div className="grid gap-4 sm:grid-cols-2">
                      <Field label="Login page address" optional hint="Blank uses the page the site redirects to."><Input type="url" autoComplete="off" placeholder="https://survey.example.com/login" value={draft.adapter.login_url ?? ""} onChange={(event) => setAdapter({ login_url: event.target.value })} /></Field>
                      <Field label="Mail server (IMAP)" optional hint="Detected for Gmail, Outlook, Yahoo, iCloud and Zoho."><Input autoComplete="off" spellCheck={false} placeholder="imap.gmail.com" value={draft.adapter.imap_host ?? ""} onChange={(event) => setAdapter({ imap_host: event.target.value })} /></Field>
                      <Field label="Code email sender" optional hint="Text in the sender or subject of the login-code email. Blank uses the site name."><Input autoComplete="off" spellCheck={false} placeholder="pollpoint" value={draft.adapter.otp_sender ?? ""} onChange={(event) => setAdapter({ otp_sender: event.target.value })} /></Field>
                    </div>
                  </div>
                  <div className="space-y-3">
                    <p className="eyebrow">Run limits</p>
                    <div className="grid gap-4 sm:grid-cols-3">
                      <Field label="Questions per run"><Input required type="number" min={1} max={1000} step={1} value={draft.maxQuestions} onChange={(event) => set("maxQuestions", event.target.value)} /></Field>
                      <Field label="Pages per survey"><Input required type="number" min={1} max={500} step={1} value={draft.maxPages} onChange={(event) => set("maxPages", event.target.value)} /></Field>
                      <Field label="Settle time (ms)" htmlFor="settle-ms" error={settleError || undefined}>
                        <Input id="settle-ms" type="number" min={0} max={15000} step={1} required value={draft.settleMs} onChange={(event) => set("settleMs", event.target.value)} aria-invalid={Boolean(settleError)} aria-describedby="settle-help" />
                      </Field>
                    </div>
                    <p id="settle-help" className="text-xs leading-[18px] text-muted-foreground">Settle time is how long the agent waits after each answer for follow-up fields to appear. Default 1,500 ms; 0 turns the wait off.</p>
                    {draft.schedule.mode === "daily" && (
                      <div>
                        <p className="mb-1.5 text-xs font-medium text-foreground">Only in these months <span className="font-normal text-muted-foreground">None selected means every month</span></p>
                        <div className="flex flex-wrap gap-1.5">
                          {MONTHS.map((month, index) => {
                            const months = draft.schedule.months ?? [];
                            return <Chip key={month} active={months.includes(index + 1)} onClick={() => setSchedule({ months: months.includes(index + 1) ? months.filter((value) => value !== index + 1) : [...months, index + 1].sort((a, b) => a - b) })}>{month}</Chip>;
                          })}
                        </div>
                      </div>
                    )}
                  </div>
                  <div className="space-y-3">
                    <p className="eyebrow">Site selectors</p>
                    <p className="text-xs leading-[18px] text-muted-foreground">CSS selectors for a site the agent does not read correctly on its own. Leave blank to detect automatically.</p>
                    <div className="grid gap-4 sm:grid-cols-2">
                      {adapterFields.map(([key, label, hint]) => (
                        <Field key={key} label={label} hint={hint}><Input value={draft.adapter[key] ?? ""} spellCheck={false} className="font-mono text-xs" onChange={(event) => setAdapter({ [key]: event.target.value })} /></Field>
                      ))}
                    </div>
                    <Field label="Additional allowed hosts" optional hint="Surveys hosted on another domain: one hostname per line, without https:// or a path.">
                      <Textarea rows={2} spellCheck={false} className="font-mono text-xs" placeholder="survey.example.com" value={draft.allowedHosts} onChange={(event) => set("allowedHosts", event.target.value)} />
                    </Field>
                  </div>
                </div>
              </details>
            </section>
          </div>
        </fieldset>
      </div>
    </form>
  );
}

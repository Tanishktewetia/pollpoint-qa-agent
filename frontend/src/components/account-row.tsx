"use client";

import { useState, type ReactNode } from "react";
import Link from "next/link";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  BookOpen, ExternalLink, Link2, Loader2, Mail, MoreHorizontal, Pencil, Play, RotateCcw, ScrollText,
  Settings2, Square, Trash2, X,
} from "lucide-react";
import {
  apiErrorMessage, cancelRun, continueRunFromLink, deleteAccount, freshStartRun, retryRun, triggerRun,
  updateAccount, updateEmailWorkflow, type RunLog, type SurveyAccount, type TriggerResult,
} from "@/lib/api";
import { scheduleSummary } from "@/lib/account-form";
import { isActive } from "@/lib/runs";
import { siteName, timeAgo, type AccountLabel } from "@/lib/utils";
import { RunStatusBadge } from "@/components/run-status";
import { Button } from "@/components/ui/button";
import { Field, Input, Switch } from "@/components/ui/form";
import { Dialog, Menu, MenuItem, MenuSeparator, useConfirm } from "@/components/ui/overlay";
import { Notice, Pill } from "@/components/ui/primitives";
import { useToast } from "@/components/ui/use-toast";

export function formatNextCheck(value: string, timezone: string | undefined): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  const options: Intl.DateTimeFormatOptions = { dateStyle: "medium", timeStyle: "short" };
  try {
    return new Intl.DateTimeFormat("en-IN", { ...options, timeZone: timezone || "Asia/Kolkata" }).format(date);
  } catch {
    return new Intl.DateTimeFormat("en-IN", options).format(date);
  }
}

export interface AccountViewProps {
  account: SurveyAccount;
  lastRun?: RunLog;
  /** Every known run, so a stopped run that was retried is not shown as a problem. */
  runs?: RunLog[];
  label?: AccountLabel;
  /** Unfinished survey the agent resumes before it looks for new ones. */
  savedSurveyUrl?: string | null;
  pointsBalance?: number | null;
  onOpenLogs?: (run: RunLog) => void;
}

/** Every action an operator can take on one account, plus the dialogs they need. */
export function useAccountActions({ account, lastRun, label }: AccountViewProps) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const confirm = useConfirm();
  const name = label?.title ?? siteName(account.url);
  const running = isActive(lastRun);
  const needsAttention = lastRun?.status === "needs_review";

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ["runs"] });
    void queryClient.invalidateQueries({ queryKey: ["accounts"] });
  };
  const queued = (result: TriggerResult, title: string) => {
    toast({ title, description: result.message });
    // Show the queued run at once; the next list refresh replaces it.
    queryClient.setQueryData<RunLog[]>(["runs"], (old = []) => old.some((run) => run.id === result.run_id) ? old : [{
      id: result.run_id, account_id: result.account_id, status: result.status,
      ran_at: new Date().toISOString(), questions_answered: 0, error: null, audit_log: [],
    }, ...old]);
    refresh();
  };
  const failed = (title: string) => (error: unknown) => {
    if (error instanceof Error && error.message === "Cancelled") return;
    toast({ title, description: apiErrorMessage(error), variant: "destructive" });
  };

  const run = useMutation({
    mutationFn: async () => {
      if (!needsAttention || !lastRun) return triggerRun(account.id);
      const ok = await confirm({
        title: `Retry ${name}?`,
        confirmLabel: "Retry now",
        description: "A new run opens a fresh browser with this account's saved session and continues from the last saved survey page when one exists. If the earlier run may already have submitted, the survey site will show it as complete.",
      });
      if (!ok) throw new Error("Cancelled");
      return retryRun(lastRun.id);
    },
    onSuccess: (result) => queued(result, result.deduplicated ? "A run is already active" : needsAttention ? "Retry queued" : "Run queued"),
    onError: failed("The run could not be started"),
  });
  const fresh = useMutation({
    mutationFn: async () => {
      const ok = await confirm({
        title: `Start a fresh run for ${name}?`,
        confirmLabel: "Start fresh run",
        description: "This creates a new run entry and opens a new browser. A saved unfinished survey is resumed first; after that the dashboard is checked for new surveys.",
      });
      if (!ok) throw new Error("Cancelled");
      return freshStartRun(account.id);
    },
    onSuccess: (result) => queued(result, result.deduplicated ? "A run is already active" : "Fresh run queued"),
    onError: failed("The fresh run could not be started"),
  });
  const stop = useMutation({
    mutationFn: async () => {
      if (!lastRun || !(await confirm({ title: "Stop this run?", confirmLabel: "Stop run", tone: "danger", description: "The browser is closed and the run is marked as cancelled. A cancelled run is not retried automatically." }))) throw new Error("Cancelled");
      await cancelRun(lastRun.id);
    },
    onSuccess: () => { toast({ title: "Run stopped" }); refresh(); },
    onError: failed("The run could not be stopped"),
  });
  const schedule = useMutation({
    mutationFn: () => updateAccount(account.id, { is_active: !account.is_active }),
    onSuccess: (updated) => {
      queryClient.setQueryData<SurveyAccount[]>(["accounts"], (old) => old?.map((item) => item.id === updated.id ? updated : item));
      void queryClient.invalidateQueries({ queryKey: ["accounts"] });
    },
    onError: failed("The schedule could not be changed"),
  });
  const remove = useMutation({
    mutationFn: async () => {
      const ok = await confirm({
        title: `Delete ${name}?`, confirmLabel: "Delete account", tone: "danger",
        description: <>This permanently deletes <span className="font-medium text-foreground">{account.adapter?.email || account.url}</span>, its run history and its knowledge base. It cannot be undone.</>,
      });
      if (!ok) throw new Error("Cancelled");
      await deleteAccount(account.id);
    },
    onSuccess: () => { toast({ title: "Account deleted" }); refresh(); },
    onError: failed("The account could not be deleted"),
  });

  // Email invitation monitoring
  const [emailOpen, setEmailOpen] = useState(false);
  const [email, setEmail] = useState({ address: "", password: "", sender: "", subject: "", enabled: true });
  const [emailError, setEmailError] = useState("");
  const emailValues = (enabled: boolean) => ({
    address: account.adapter?.email ?? "", password: "", enabled,
    sender: account.adapter?.invitation_sender || "",
    subject: account.adapter?.invitation_subject ?? "",
  });
  const saveEmail = useMutation({
    mutationFn: (values: typeof email) => updateEmailWorkflow(account.id, {
      enabled: values.enabled, email: values.address.trim(), email_app_password: values.password || undefined,
      invitation_sender: values.sender.trim(), invitation_subject: values.subject.trim(),
    }),
    onSuccess: (updated, values) => {
      queryClient.setQueryData<SurveyAccount[]>(["accounts"], (old) => old?.map((item) => item.id === updated.id ? updated : item));
      void queryClient.invalidateQueries({ queryKey: ["accounts"] });
      setEmailOpen(false);
      toast({ title: values.enabled ? "Invitation monitoring is on" : "Invitation monitoring is off" });
    },
    onError: (error) => {
      setEmailError("Gmail did not accept these settings. Check the address, the app password and the internet connection.");
      toast({ title: "Invitation settings were not changed", description: apiErrorMessage(error), variant: "destructive" });
    },
  });
  const openEmail = (enabled = !!account.adapter?.email_workflow_enabled) => { setEmail(emailValues(enabled)); setEmailError(""); setEmailOpen(true); };
  const toggleEmail = () => {
    if (!account.adapter?.email_workflow_enabled) { openEmail(true); return; }
    saveEmail.mutate(emailValues(false));
  };

  // Continue from a pasted survey link
  const [linkOpen, setLinkOpen] = useState(false);
  const [link, setLink] = useState("");
  const [linkError, setLinkError] = useState("");
  const submitLink = useMutation({
    mutationFn: () => continueRunFromLink(account.id, link.trim()),
    onSuccess: (result) => { setLinkOpen(false); setLink(""); queued(result, "Survey link queued"); },
    onError: (error) => setLinkError(apiErrorMessage(error)),
  });

  const dialogs: ReactNode = (
    <>
      <Dialog open={emailOpen} onClose={() => setEmailOpen(false)} busy={saveEmail.isPending} title="Email invitations"
        description="When the site emails this test participant a matching invitation (Inbox or Spam), a run starts for this account. Only links to this account's site are followed; older mail is ignored."
        footer={<>
          <Button variant="secondary" onClick={() => setEmailOpen(false)} disabled={saveEmail.isPending}>Cancel</Button>
          <Button onClick={() => saveEmail.mutate(email)} disabled={saveEmail.isPending || !email.address.trim()}>
            {saveEmail.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}{saveEmail.isPending ? "Checking Gmail" : email.enabled ? "Save and turn on" : "Save"}
          </Button>
        </>}>
        <Field label="Gmail address"><Input type="email" autoComplete="email" placeholder="you@gmail.com" value={email.address} onChange={(event) => setEmail({ ...email, address: event.target.value })} /></Field>
        <Field label="Gmail app password" hint={account.adapter?.has_email_app_password ? "One is saved. Leave blank to keep it." : "A 16-character app password, not the normal Gmail password. Stored encrypted."}>
          <Input type="password" autoComplete="new-password" placeholder={account.adapter?.has_email_app_password ? "Saved" : "xxxx xxxx xxxx xxxx"} value={email.password} onChange={(event) => setEmail({ ...email, password: event.target.value })} />
        </Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Sender address"><Input type="email" autoComplete="off" placeholder="surveys@pollpoint.example" value={email.sender} onChange={(event) => setEmail({ ...email, sender: event.target.value })} /></Field>
          <Field label="Subject" optional hint="Blank matches any subject."><Input autoComplete="off" value={email.subject} onChange={(event) => setEmail({ ...email, subject: event.target.value })} /></Field>
        </div>
        <label className="flex items-center gap-2.5 text-sm"><Switch label="Monitor this inbox" checked={email.enabled} onCheckedChange={(enabled) => setEmail({ ...email, enabled })} /> Monitor this inbox</label>
        {emailError && <Notice tone="danger">{emailError}</Notice>}
      </Dialog>
      <Dialog open={linkOpen} onClose={() => setLinkOpen(false)} busy={submitLink.isPending} title="Continue from a survey link" width="max-w-lg"
        description="The agent opens this link directly with the account's saved session, instead of looking for surveys on the dashboard."
        footer={<>
          <Button variant="secondary" onClick={() => setLinkOpen(false)} disabled={submitLink.isPending}>Cancel</Button>
          <Button onClick={() => submitLink.mutate()} disabled={submitLink.isPending || !link.trim()}>{submitLink.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}Start run</Button>
        </>}>
        <Field label="Survey link">
          <Input type="url" autoFocus autoComplete="off" placeholder="https://survey.example.com/continue/…" value={link}
            onChange={(event) => setLink(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter" && link.trim()) submitLink.mutate(); }} />
        </Field>
        {linkError && <Notice tone="danger">{linkError}</Notice>}
      </Dialog>
    </>
  );

  return {
    name, running, needsAttention, dialogs, run, fresh, stop, schedule, remove, toggleEmail, openEmail,
    emailBusy: saveEmail.isPending,
    openLink: () => { setLink(""); setLinkError(""); setLinkOpen(true); },
    busy: run.isPending || fresh.isPending || remove.isPending,
  };
}

type Actions = ReturnType<typeof useAccountActions>;

function PrimaryAction({ actions, savedSurveyUrl, size = "sm" }: { actions: Actions; savedSurveyUrl?: string | null; size?: "sm" | "default" }) {
  if (actions.running) {
    return <Button variant="secondary" size={size} onClick={() => actions.stop.mutate()} disabled={actions.stop.isPending} title="Stop the active run"><Square className="h-3 w-3 fill-current" />Stop</Button>;
  }
  const label = actions.run.isPending ? "Starting" : actions.needsAttention ? "Retry now" : savedSurveyUrl ? "Resume survey" : "Run now";
  const title = actions.needsAttention
    ? "Start a new run that continues from the last saved survey page. It does not change the schedule toggle."
    : "Start a run now. It ignores the schedule and does not change the schedule toggle.";
  return (
    <Button size={size} variant={actions.needsAttention ? "default" : "secondary"} onClick={() => actions.run.mutate()} disabled={actions.busy} title={title}>
      {actions.run.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : actions.needsAttention ? <RotateCcw className="h-3.5 w-3.5" /> : <Play className="h-3 w-3 fill-current" />}{label}
    </Button>
  );
}

function AccountMenu({ account, actions, lastRun, onOpenLogs }: { account: SurveyAccount; actions: Actions; lastRun?: RunLog; onOpenLogs?: (run: RunLog) => void }) {
  const id = encodeURIComponent(account.id);
  return (
    <Menu label="Account actions" trigger={<Button variant="ghost" size="icon-sm" aria-label="Account actions"><MoreHorizontal className="h-4 w-4" /></Button>}>
      <MenuItem icon={<ScrollText />} disabled={!lastRun || !onOpenLogs} onSelect={() => lastRun && onOpenLogs?.(lastRun)}>View latest run</MenuItem>
      <MenuItem icon={<Play />} disabled={actions.running || actions.busy} onSelect={() => actions.fresh.mutate()}>Start fresh run</MenuItem>
      <MenuItem icon={<Link2 />} disabled={actions.running} onSelect={actions.openLink}>Continue from link…</MenuItem>
      <MenuSeparator />
      <Link role="menuitem" href={`/accounts/${id}/edit`} className="flex h-8 items-center gap-2 rounded px-2.5 text-sm text-foreground hover:bg-accent"><Pencil className="h-4 w-4 text-muted-foreground" />Edit account</Link>
      <Link role="menuitem" href={`/accounts/${id}/knowledge-base`} className="flex h-8 items-center gap-2 rounded px-2.5 text-sm text-foreground hover:bg-accent"><BookOpen className="h-4 w-4 text-muted-foreground" />Knowledge base</Link>
      <MenuItem icon={<Mail />} onSelect={() => actions.openEmail()}>Email invitations…</MenuItem>
      <MenuSeparator />
      <MenuItem icon={<Trash2 />} tone="danger" disabled={actions.running} onSelect={() => actions.remove.mutate()}>Delete account</MenuItem>
    </Menu>
  );
}

/** One account as a table row. Click selects it; controls act without selecting. */
export function AccountRow(props: AccountViewProps & { selected?: boolean; onSelect?: () => void; compact?: boolean }) {
  const { account, lastRun, runs, label, savedSurveyUrl, pointsBalance, selected, onSelect, onOpenLogs, compact } = props;
  const actions = useAccountActions(props);
  const stopClick = (event: React.MouseEvent) => event.stopPropagation();
  return (
    <tr data-selected={selected} onClick={onSelect} className={onSelect ? "cursor-pointer" : undefined}>
      <td className="w-10 font-mono text-xs text-muted-foreground">{label ? `#${label.serial}` : ""}</td>
      <td className="max-w-[260px]">
        <p className="truncate font-medium text-foreground" title={account.adapter?.email || undefined}>{account.adapter?.email || "Account email not set"}</p>
        <p className="truncate text-xs text-muted-foreground">{actions.name}{savedSurveyUrl ? " · unfinished survey saved" : ""}</p>
      </td>
      <td>
        {lastRun ? (
          <div className="flex items-center gap-2">
            <RunStatusBadge run={lastRun} runs={runs} />
            <span className="whitespace-nowrap text-xs text-muted-foreground">{timeAgo(lastRun.ran_at)}</span>
          </div>
        ) : <Pill>Never run</Pill>}
      </td>
      <td onClick={stopClick}>
        <div className="flex items-center gap-2.5">
          <Switch label={account.is_active ? "Turn schedule off" : "Turn schedule on"} checked={account.is_active} disabled={actions.schedule.isPending} onCheckedChange={() => actions.schedule.mutate()} />
          <div className="min-w-0">
            <p className="truncate text-xs text-foreground">{scheduleSummary(account.schedule).split(" · ")[0]}</p>
            <p className="truncate text-2xs text-muted-foreground">
              {account.is_active && account.next_run_at ? `Next check: ${formatNextCheck(account.next_run_at, account.schedule?.timezone)}` : account.is_active ? "Scheduled" : "Scheduled checks off (Run now still works)"}
            </p>
          </div>
        </div>
      </td>
      {!compact && <td onClick={stopClick}>
        <div className="flex items-center gap-1.5">
          <Switch label="Monitor Gmail survey invitations" checked={!!account.adapter?.email_workflow_enabled} disabled={actions.emailBusy} onCheckedChange={actions.toggleEmail} />
          <Button variant="ghost" size="icon-sm" aria-label="Invitation settings" title="Invitation settings" onClick={() => actions.openEmail()}><Settings2 className="h-3.5 w-3.5" /></Button>
        </div>
      </td>}
      {!compact && <td className="text-right font-mono text-xs tabular text-foreground">{pointsBalance != null ? pointsBalance.toLocaleString() : <span className="text-muted-foreground">—</span>}</td>}
      <td onClick={stopClick} className="w-[1%] whitespace-nowrap">
        <div className="flex items-center justify-end gap-1">
          <PrimaryAction actions={actions} savedSurveyUrl={savedSurveyUrl} />
          <AccountMenu account={account} actions={actions} lastRun={lastRun} onOpenLogs={onOpenLogs} />
        </div>
        {actions.dialogs}
      </td>
    </tr>
  );
}

const Section = ({ title, children, action }: { title: string; children: ReactNode; action?: ReactNode }) => (
  <section className="border-b px-4 py-3.5 last:border-b-0">
    <div className="mb-2 flex items-center justify-between gap-2"><h3 className="eyebrow">{title}</h3>{action}</div>
    {children}
  </section>
);

/** Detail panel for the selected account. */
export function AccountPanel(props: AccountViewProps & { onClose: () => void }) {
  const { account, lastRun, runs, savedSurveyUrl, pointsBalance, onClose, onOpenLogs } = props;
  const actions = useAccountActions(props);
  const adapter = account.adapter ?? {};
  const login = adapter.requires_otp ? "Emailed login code" : adapter.has_password ? "Password" : "Saved session only";
  return (
    <aside aria-label="Account details" className="flex w-[340px] shrink-0 flex-col border-l bg-panel">
      <div className="flex items-start justify-between gap-2 border-b px-4 py-3">
        <div className="min-w-0">
          <p className="eyebrow">{actions.name}</p>
          <h2 className="mt-0.5 break-all text-base font-semibold text-foreground">{adapter.email || "Account email not set"}</h2>
          <a href={account.url} target="_blank" rel="noreferrer" className="mt-0.5 inline-flex max-w-full items-center gap-1 text-xs text-muted-foreground hover:text-primary"><span className="truncate">{account.url.replace(/^https?:\/\//, "").replace(/\/$/, "")}</span><ExternalLink className="h-3 w-3 shrink-0" /></a>
        </div>
        <Button variant="ghost" size="icon-sm" onClick={onClose} aria-label="Close account details"><X className="h-4 w-4" /></Button>
      </div>
      <div className="flex items-center gap-2 border-b px-4 py-3">
        <PrimaryAction actions={actions} savedSurveyUrl={savedSurveyUrl} size="default" />
        <Button variant="secondary" disabled={!lastRun || !onOpenLogs} onClick={() => lastRun && onOpenLogs?.(lastRun)}><ScrollText className="h-3.5 w-3.5" />Latest run</Button>
        <span className="flex-1" />
        <AccountMenu account={account} actions={actions} lastRun={lastRun} onOpenLogs={onOpenLogs} />
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        <Section title="Latest run">
          {lastRun ? (
            <>
              <div className="flex items-center justify-between gap-2"><RunStatusBadge run={lastRun} runs={runs} /><span className="text-xs text-muted-foreground">{timeAgo(lastRun.ran_at)} · {lastRun.questions_answered} answered</span></div>
              {(lastRun.review_reason || lastRun.error) && lastRun.status !== "success" && <p className="mt-2 line-clamp-4 text-xs leading-[18px] text-muted-foreground">{lastRun.review_reason || lastRun.error}</p>}
            </>
          ) : <p className="text-xs text-muted-foreground">This account has not run yet.</p>}
        </Section>
        {savedSurveyUrl && (
          <Section title="Unfinished survey">
            <p className="text-xs leading-[18px] text-muted-foreground">Unfinished survey available. The next run resumes it before looking for new surveys.</p>
            <a href={savedSurveyUrl} target="_blank" rel="noreferrer" title={savedSurveyUrl} className="mt-1.5 flex items-center gap-1 text-xs text-primary hover:underline"><span className="truncate">{savedSurveyUrl}</span><ExternalLink className="h-3 w-3 shrink-0" /></a>
          </Section>
        )}
        <Section title="Schedule" action={<Switch label={account.is_active ? "Turn schedule off" : "Turn schedule on"} checked={account.is_active} disabled={actions.schedule.isPending} onCheckedChange={() => actions.schedule.mutate()} />}>
          <dl>
            <div className="kv"><dt>Frequency</dt><dd>{scheduleSummary(account.schedule).split(" · ")[0]}</dd></div>
            <div className="kv"><dt>Timezone</dt><dd>{account.schedule?.timezone}</dd></div>
            <div className="kv"><dt>Next check</dt><dd>{account.is_active && account.next_run_at ? formatNextCheck(account.next_run_at, account.schedule?.timezone) : "Off"}</dd></div>
          </dl>
        </Section>
        <Section title="Email invitations" action={<Switch label="Monitor Gmail survey invitations" checked={!!adapter.email_workflow_enabled} disabled={actions.emailBusy} onCheckedChange={actions.toggleEmail} />}>
          <p className="text-xs leading-[18px] text-muted-foreground">
            {adapter.email_workflow_enabled ? <>Watching for mail from <span className="text-foreground">{adapter.invitation_sender || "the configured sender"}</span>. A new invitation starts a run.</> : "Off. Turn on to start a run as soon as a survey invitation arrives."}
          </p>
          <Button variant="link" size="sm" className="mt-1 h-auto px-0" onClick={() => actions.openEmail()}>Invitation settings</Button>
        </Section>
        <Section title="Sign-in">
          <dl>
            <div className="kv"><dt>Method</dt><dd>{login}</dd></div>
            <div className="kv"><dt>Saved session</dt><dd>{account.has_cookies ? "Yes" : "No"}</dd></div>
          </dl>
        </Section>
        {pointsBalance != null && (
          <Section title="Points ledger">
            <div className="flex items-baseline justify-between"><span className="font-mono text-lg font-semibold tabular text-foreground">{pointsBalance.toLocaleString()}</span><span className="text-xs text-muted-foreground">Latest balance read</span></div>
            <p className="mt-1 text-xs leading-[18px] text-muted-foreground">Points credited by each survey are logged in its run.</p>
          </Section>
        )}
      </div>
      {actions.dialogs}
    </aside>
  );
}

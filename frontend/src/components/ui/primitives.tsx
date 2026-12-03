import type { ElementType, HTMLAttributes, ReactNode } from "react";
import { cn } from "@/lib/utils";

export function Skeleton({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("skeleton-shimmer rounded", className)} {...props} />;
}

const tones = {
  neutral: "border-border bg-muted text-muted-foreground",
  primary: "border-primary/30 bg-primary/10 text-primary",
  success: "border-success/30 bg-success/10 text-success",
  warning: "border-warning/30 bg-warning/10 text-warning",
  danger: "border-danger/30 bg-danger/10 text-danger",
  info: "border-info/30 bg-info/10 text-info",
} as const;
export type Tone = keyof typeof tones;

const dots: Record<Tone, string> = {
  neutral: "bg-muted-foreground", primary: "bg-primary", success: "bg-success",
  warning: "bg-warning", danger: "bg-danger", info: "bg-info",
};

/** Compact status label: coloured dot plus text, optionally pulsing while live. */
export function Pill({
  tone = "neutral", pulse = false, children, className, title,
}: {
  tone?: Tone; pulse?: boolean; children: ReactNode; className?: string; title?: string;
}) {
  return (
    <span title={title} className={cn("inline-flex h-[22px] max-w-full items-center gap-1.5 whitespace-nowrap rounded-full border px-2 text-2xs font-medium", tones[tone], className)}>
      <span className={cn("h-1.5 w-1.5 shrink-0 rounded-full", dots[tone], pulse && "animate-pulse")} />
      <span className="truncate">{children}</span>
    </span>
  );
}

export function StatusDot({ tone = "neutral", pulse = false, className }: { tone?: Tone; pulse?: boolean; className?: string }) {
  return <span className={cn("inline-block h-2 w-2 shrink-0 rounded-full", dots[tone], pulse && "animate-pulse", className)} />;
}

export function EmptyState({
  icon: Icon, title, description, action, className,
}: {
  icon: ElementType; title: string; description?: ReactNode; action?: ReactNode; className?: string;
}) {
  return (
    <div className={cn("flex flex-col items-center justify-center px-6 py-14 text-center", className)}>
      <div className="mb-3 flex h-10 w-10 items-center justify-center rounded-lg border bg-muted text-muted-foreground"><Icon className="h-5 w-5" /></div>
      <p className="text-sm font-semibold text-foreground">{title}</p>
      {description && <p className="mt-1 max-w-sm text-xs leading-[18px] text-muted-foreground">{description}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

export function Notice({
  tone = "info", icon: Icon, children, action, className,
}: {
  tone?: Tone; icon?: ElementType; children: ReactNode; action?: ReactNode; className?: string;
}) {
  return (
    <div role={tone === "danger" ? "alert" : "status"}
      className={cn("flex items-start gap-2.5 rounded-md border px-3 py-2.5 text-xs leading-[18px]", tones[tone], className)}>
      {Icon && <Icon className="mt-px h-4 w-4 shrink-0" />}
      <div className="min-w-0 flex-1 text-foreground/90">{children}</div>
      {action}
    </div>
  );
}

export function PageHeader({
  title, subtitle, actions, leading,
}: {
  title: ReactNode; subtitle?: ReactNode; actions?: ReactNode; leading?: ReactNode;
}) {
  return (
    <header className="page-header">
      <div className="flex min-w-0 items-center gap-3">
        {leading}
        <div className="min-w-0">
          <h1 className="page-title truncate">{title}</h1>
          {subtitle && <p className="page-subtitle truncate">{subtitle}</p>}
        </div>
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </header>
  );
}

export function Tabs<T extends string>({
  value, onChange, tabs, className,
}: {
  value: T; onChange: (value: T) => void; className?: string;
  tabs: Array<{ value: T; label: string; count?: number }>;
}) {
  return (
    <div role="tablist" className={cn("flex gap-5 border-b px-4", className)}>
      {tabs.map((tab) => (
        <button key={tab.value} type="button" role="tab" aria-selected={value === tab.value} onClick={() => onChange(tab.value)}
          className={cn(
            "-mb-px flex h-9 items-center gap-1.5 border-b-2 text-xs font-medium transition-colors focus-visible:text-foreground",
            value === tab.value ? "border-primary text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
          )}>
          {tab.label}
          {tab.count != null && <span className="rounded bg-muted px-1.5 text-2xs tabular text-muted-foreground">{tab.count}</span>}
        </button>
      ))}
    </div>
  );
}

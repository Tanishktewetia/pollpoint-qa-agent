import { cn } from "@/lib/utils";

/** The product mark, matching the desktop and tray icon. */
export function AppMark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 64 64" aria-hidden="true" className={cn("shrink-0", className)}>
      <rect width="64" height="64" rx="16" fill="#101828" />
      <rect x="0.5" y="0.5" width="63" height="63" rx="15.5" fill="none" stroke="#ffffff" strokeOpacity=".08" />
      <rect x="17" y="18" width="30" height="7" rx="3.5" fill="#6384ff" />
      <rect x="17" y="29" width="21.5" height="7" rx="3.5" fill="#cbd5e1" />
      <rect x="17" y="40" width="13" height="7" rx="3.5" fill="#cbd5e1" />
      <circle cx="49" cy="49" r="10" fill="#34d399" stroke="#101828" strokeWidth="3" />
    </svg>
  );
}

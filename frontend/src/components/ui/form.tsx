import * as React from "react";
import { cn } from "@/lib/utils";

const control =
  "w-full rounded-md border border-input bg-field px-2.5 text-sm text-foreground placeholder:text-muted-foreground/70 transition-colors hover:border-muted-foreground/50 focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40 disabled:cursor-not-allowed disabled:opacity-50 aria-[invalid=true]:border-danger";

export const Input = React.forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(
  ({ className, type, ...props }, ref) => (
    <input ref={ref} type={type} className={cn(control, "h-8", className)} {...props} />
  ),
);
Input.displayName = "Input";

export const Textarea = React.forwardRef<HTMLTextAreaElement, React.TextareaHTMLAttributes<HTMLTextAreaElement>>(
  ({ className, ...props }, ref) => (
    <textarea ref={ref} className={cn(control, "min-h-[72px] resize-y py-2 leading-5", className)} {...props} />
  ),
);
Textarea.displayName = "Textarea";

export const NativeSelect = React.forwardRef<HTMLSelectElement, React.SelectHTMLAttributes<HTMLSelectElement>>(
  ({ className, children, ...props }, ref) => (
    <select ref={ref} className={cn(control, "h-8 cursor-pointer appearance-none pr-8", className)}
      style={{ backgroundRepeat: "no-repeat", backgroundPosition: "right 8px center", backgroundSize: "14px", backgroundImage: "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%238b93a5' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m6 9 6 6 6-6'/%3E%3C/svg%3E\")" }}
      {...props}>{children}</select>
  ),
);
NativeSelect.displayName = "NativeSelect";

/** Label, control, and one line of help or error, with consistent spacing. */
export function Field({
  label, hint, error, optional, htmlFor, className, children,
}: {
  label: string; hint?: React.ReactNode; error?: string; optional?: boolean; htmlFor?: string;
  className?: string; children: React.ReactNode;
}) {
  const Wrapper = htmlFor ? "div" : "label";
  return (
    <Wrapper className={cn("block min-w-0", className)}>
      <span className="mb-1.5 flex items-baseline gap-1.5 text-xs font-medium text-foreground">
        {htmlFor ? <label htmlFor={htmlFor}>{label}</label> : label}
        {optional && <span className="font-normal text-muted-foreground">Optional</span>}
      </span>
      {children}
      {error ? <span role="alert" className="mt-1 block text-xs text-danger">{error}</span>
        : hint ? <span className="mt-1 block text-xs leading-[18px] text-muted-foreground">{hint}</span> : null}
    </Wrapper>
  );
}

export function Switch({
  checked, onCheckedChange, disabled, label, className,
}: {
  checked: boolean; onCheckedChange: (checked: boolean) => void; disabled?: boolean; label: string; className?: string;
}) {
  return (
    <button type="button" role="switch" aria-checked={checked} aria-label={label} disabled={disabled}
      onClick={(event) => { event.stopPropagation(); onCheckedChange(!checked); }}
      className={cn(
        "relative inline-flex h-[18px] w-8 shrink-0 items-center rounded-full transition-colors focus-visible:ring-2 focus-visible:ring-ring/70 disabled:cursor-not-allowed disabled:opacity-50",
        checked ? "bg-primary" : "bg-input", className,
      )}>
      <span className={cn("h-3.5 w-3.5 rounded-full bg-white shadow transition-transform", checked ? "translate-x-4" : "translate-x-0.5")} />
    </button>
  );
}

/** Two or three mutually exclusive choices shown side by side. */
export function Segmented<T extends string>({
  value, onChange, options, label, className,
}: {
  value: T; onChange: (value: T) => void; label: string; className?: string;
  options: Array<{ value: T; label: string; icon?: React.ReactNode }>;
}) {
  return (
    <div role="radiogroup" aria-label={label} className={cn("inline-flex rounded-md border border-input bg-field p-0.5", className)}>
      {options.map((option) => (
        <button key={option.value} type="button" role="radio" aria-checked={value === option.value}
          onClick={() => onChange(option.value)}
          className={cn(
            "inline-flex h-7 items-center gap-1.5 rounded px-3 text-xs font-medium transition-colors focus-visible:ring-2 focus-visible:ring-ring/70",
            value === option.value ? "bg-secondary text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
          )}>
          {option.icon}{option.label}
        </button>
      ))}
    </div>
  );
}

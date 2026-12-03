"use client";

import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { AlertTriangle, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/** Modal dialog with a title bar, scrollable body and a right-aligned action row. */
export function Dialog({
  open, onClose, title, description, children, footer, width = "max-w-md", busy = false,
}: {
  open: boolean; onClose: () => void; title: string; description?: ReactNode; children?: ReactNode;
  footer?: ReactNode; width?: string; busy?: boolean;
}) {
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape" && !busy) onClose(); };
    document.addEventListener("keydown", onKey);
    const focusable = panel.current?.querySelector<HTMLElement>("[autofocus], input, textarea, select, button:not([data-dialog-close])");
    focusable?.focus();
    return () => document.removeEventListener("keydown", onKey);
  }, [open, busy, onClose]);
  if (!open || typeof document === "undefined") return null;
  return createPortal(
    <div className="fixed inset-0 z-[80] flex animate-fade-in items-center justify-center bg-black/60 p-4"
      onMouseDown={(event) => { if (event.target === event.currentTarget && !busy) onClose(); }}>
      <div ref={panel} role="dialog" aria-modal="true" aria-label={title}
        className={cn("flex max-h-[calc(100dvh-2rem)] w-full animate-pop-in flex-col rounded-lg border border-input bg-raised shadow-2xl shadow-black/50", width)}>
        <div className="flex items-start justify-between gap-4 border-b px-5 py-3.5">
          <div className="min-w-0">
            <h2 className="text-base font-semibold text-foreground">{title}</h2>
            {description && <p className="mt-1 text-xs leading-[18px] text-muted-foreground">{description}</p>}
          </div>
          <Button variant="ghost" size="icon-sm" data-dialog-close onClick={onClose} disabled={busy} aria-label="Close"><X className="h-4 w-4" /></Button>
        </div>
        {children && <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-5 py-4">{children}</div>}
        {footer && <div className="flex justify-end gap-2 border-t px-5 py-3">{footer}</div>}
      </div>
    </div>,
    document.body,
  );
}

interface ConfirmOptions {
  title: string;
  description?: ReactNode;
  confirmLabel?: string;
  tone?: "default" | "danger";
}

const ConfirmContext = createContext<(options: ConfirmOptions) => Promise<boolean>>(async () => false);

/** `const confirm = useConfirm(); if (await confirm({...})) ...` — an in-app replacement for window.confirm. */
export const useConfirm = () => useContext(ConfirmContext);

export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [request, setRequest] = useState<(ConfirmOptions & { resolve: (value: boolean) => void }) | null>(null);
  const confirm = useCallback((options: ConfirmOptions) => new Promise<boolean>((resolve) => setRequest({ ...options, resolve })), []);
  const answer = (value: boolean) => { request?.resolve(value); setRequest(null); };
  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      <Dialog open={!!request} onClose={() => answer(false)} title={request?.title ?? ""}
        footer={<>
          <Button variant="secondary" onClick={() => answer(false)}>Cancel</Button>
          <Button variant={request?.tone === "danger" ? "destructive" : "default"} autoFocus onClick={() => answer(true)}>{request?.confirmLabel ?? "Confirm"}</Button>
        </>}>
        {request?.description && (
          <div className="flex gap-3 text-sm leading-5 text-muted-foreground">
            {request.tone === "danger" && <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-danger" />}
            <div>{request.description}</div>
          </div>
        )}
      </Dialog>
    </ConfirmContext.Provider>
  );
}

/** Popup menu anchored to its trigger and rendered above everything else. */
export function Menu({
  label, trigger, children, align = "end",
}: {
  label: string; trigger: ReactNode; children: ReactNode; align?: "start" | "end";
}) {
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<{ top: number; left: number } | null>(null);
  const anchor = useRef<HTMLSpanElement>(null);
  const menu = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    if (!open) { setPosition(null); return; }
    const rect = anchor.current?.getBoundingClientRect();
    const size = menu.current?.getBoundingClientRect();
    if (!rect || !size) return;
    const left = align === "end" ? rect.right - size.width : rect.left;
    const below = rect.bottom + 4;
    const top = below + size.height > window.innerHeight - 8 ? rect.top - size.height - 4 : below;
    setPosition({ top: Math.max(8, top), left: Math.max(8, Math.min(left, window.innerWidth - size.width - 8)) });
  }, [open, align]);

  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent | KeyboardEvent) => {
      if (event instanceof KeyboardEvent) { if (event.key === "Escape") setOpen(false); return; }
      const target = event.target as Node;
      if (!menu.current?.contains(target) && !anchor.current?.contains(target)) setOpen(false);
    };
    const dismiss = () => setOpen(false);
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", close);
    window.addEventListener("resize", dismiss);
    window.addEventListener("scroll", dismiss, true);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", close);
      window.removeEventListener("resize", dismiss);
      window.removeEventListener("scroll", dismiss, true);
    };
  }, [open]);

  return (
    <>
      <span ref={anchor} className="inline-flex" onClick={(event) => { event.stopPropagation(); setOpen((value) => !value); }}>{trigger}</span>
      {open && typeof document !== "undefined" && createPortal(
        <div ref={menu} role="menu" aria-label={label}
          onClick={(event) => { event.stopPropagation(); if ((event.target as HTMLElement).closest('[role="menuitem"]')) setOpen(false); }}
          className="fixed z-[90] min-w-[190px] rounded-md border border-input bg-raised p-1 shadow-xl shadow-black/40"
          style={{ top: position?.top ?? 0, left: position?.left ?? 0, visibility: position ? "visible" : "hidden" }}>
          {children}
        </div>,
        document.body,
      )}
    </>
  );
}

export function MenuItem({
  children, onSelect, disabled, tone, icon,
}: {
  children: ReactNode; onSelect?: () => void; disabled?: boolean; tone?: "danger"; icon?: ReactNode;
}) {
  return (
    <button type="button" role="menuitem" disabled={disabled} onClick={onSelect}
      className={cn(
        "flex h-8 w-full items-center gap-2 rounded px-2.5 text-left text-sm transition-colors focus-visible:bg-accent disabled:pointer-events-none disabled:opacity-45",
        tone === "danger" ? "text-danger hover:bg-danger/10" : "text-foreground hover:bg-accent",
      )}>
      {icon && <span className="flex h-4 w-4 items-center justify-center text-muted-foreground [&_svg]:h-4 [&_svg]:w-4">{icon}</span>}
      {children}
    </button>
  );
}

export const MenuSeparator = () => <div role="separator" className="my-1 h-px bg-border" />;

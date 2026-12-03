"use client";

import {
  Toast,
  ToastClose,
  ToastDescription,
  ToastProvider,
  ToastTitle,
  ToastViewport,
} from "@/components/ui/toast";
import { useToast } from "@/components/ui/use-toast";

export function Toaster() {
  const { toasts } = useToast();

  return (
    // The store closes each toast on its own timer; Radix's timer is disabled
    // because it pauses while the window is unfocused.
    <ToastProvider duration={Infinity}>
      {toasts.map(function ({ id, title, description, action, duration, ...props }) {
        return (
          <Toast key={id} duration={Infinity} {...props}>
            <div className="grid gap-1">
              {title && <ToastTitle>{title}</ToastTitle>}
              {description && <ToastDescription>{description}</ToastDescription>}
            </div>
            {action}
            <ToastClose />
            {duration != null && Number.isFinite(duration) && (
              <span
                aria-hidden
                data-toast-timer=""
                className="absolute inset-x-0 bottom-0 h-0.5 origin-left animate-toast-timer bg-primary/60 group-[.destructive]:bg-danger/70"
                style={{ animationDuration: `${duration}ms` }}
              />
            )}
          </Toast>
        );
      })}
      <ToastViewport />
    </ToastProvider>
  );
}

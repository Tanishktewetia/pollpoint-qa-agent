"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { ActivityWindowsProvider } from "@/components/activity-windows";
import { AppShell } from "@/components/app-shell";
import { BootGate } from "@/components/boot-gate";
import { ConfirmProvider } from "@/components/ui/overlay";
import { Toaster } from "@/components/ui/toaster";

export function Providers({ children, desktop = false }: { children: ReactNode; desktop?: boolean }) {
  const [queryClient] = useState(() => new QueryClient({ defaultOptions: { queries: { staleTime: 30_000, retry: 1 } } }));
  return (
    <QueryClientProvider client={queryClient}>
      <ConfirmProvider>
        <BootGate desktop={desktop}>
          <ActivityWindowsProvider>
            <AppShell>{children}</AppShell>
          </ActivityWindowsProvider>
        </BootGate>
        <Toaster />
      </ConfirmProvider>
    </QueryClientProvider>
  );
}

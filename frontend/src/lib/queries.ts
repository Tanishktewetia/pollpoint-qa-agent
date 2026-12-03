"use client";

import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { getAccounts, getRuns, getSystemOverview, getWorkerStatus, type RunLog } from "./api";
import { isActive } from "./runs";

// Lists are refreshed by server events (see useRunEvents), not by short polling.
const passive = { staleTime: Infinity, refetchOnWindowFocus: false, refetchOnReconnect: false } as const;

export function useAccounts() {
  return useQuery({ queryKey: ["accounts"], queryFn: getAccounts, ...passive });
}

export function useRuns() {
  return useQuery({
    queryKey: ["runs"], queryFn: getRuns, ...passive,
    // Safety net while something is running, in case an event is missed.
    refetchInterval: (query) => ((query.state.data as RunLog[] | undefined)?.some(isActive) ? 15_000 : false),
    refetchIntervalInBackground: false,
  });
}

export function useWorkerStatus() {
  return useQuery({ queryKey: ["worker-status"], queryFn: getWorkerStatus, ...passive, refetchInterval: 60_000, refetchIntervalInBackground: false });
}

export function useSystemOverview() {
  return useQuery({ queryKey: ["system-overview"], queryFn: getSystemOverview, ...passive, refetchInterval: 60_000, refetchIntervalInBackground: false });
}

/** Invalidate run queries on backend change events. Mounted once by the app shell. */
export function useRunEvents() {
  const queryClient = useQueryClient();
  useEffect(() => {
    const source = new EventSource("/api/backend/runs/events");
    const refresh = () => {
      void queryClient.invalidateQueries({ queryKey: ["runs"] });
      void queryClient.invalidateQueries({ queryKey: ["run-detail"] });
    };
    source.addEventListener("change", refresh);
    source.addEventListener("open", refresh);
    return () => {
      source.removeEventListener("change", refresh);
      source.removeEventListener("open", refresh);
      source.close();
    };
  }, [queryClient]);
}

/** Re-render on an interval, for countdowns and live durations. */
export function useNow(active: boolean, intervalMs = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(timer);
  }, [active, intervalMs]);
  return now;
}

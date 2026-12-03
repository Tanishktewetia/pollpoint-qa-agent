"use client";

import { createContext, memo, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Loader2, X } from "lucide-react";
import { apiErrorMessage, retryRun, type RunLog } from "@/lib/api";
import { useAccounts, useRuns } from "@/lib/queries";
import { accountLabels } from "@/lib/utils";
import { RunActivityPanel } from "@/components/run-activity-panel";
import { Button } from "@/components/ui/button";
import { useToast } from "@/components/ui/use-toast";

/**
 * Floating live-activity windows. Each run opens in its own window that can be
 * dragged by its header and resized from any edge or corner, so several
 * surveys can be watched side by side. Windows stay open across pages and are
 * remembered in this browser.
 */

export type Geometry = { x: number; y: number; w: number; h: number };
// `z` only orders stacking; the render order never changes, so focusing a
// window does not move DOM nodes (which would reset scroll positions).
type OpenWindow = { runId: string; geometry: Geometry; z: number };

export const MIN_WIDTH = 360;
export const MIN_HEIGHT = 260;
const DEFAULT_WIDTH = 520;
const DEFAULT_HEIGHT = 620;
const CASCADE = 32;
// Part of the header that always stays on screen, so a window can be dragged back.
const KEEP_VISIBLE = 96;
const HEADER_HEIGHT = 44;
const STORAGE_KEY = "survey-agent.activity-windows.v1";
// Above the page, below dialogs (z-80/90) and toasts (z-100).
const Z_BASE = 40;
const Z_MAX = 70;

type Edge = "n" | "s" | "e" | "w" | "ne" | "nw" | "se" | "sw";
const EDGES: Edge[] = ["n", "s", "e", "w", "ne", "nw", "se", "sw"];

/** Keep a window at least minimum size and its header reachable inside the viewport. */
export function clampGeometry(g: Geometry, viewport: { width: number; height: number }): Geometry {
  const w = Math.max(MIN_WIDTH, Math.min(g.w, viewport.width));
  const h = Math.max(MIN_HEIGHT, Math.min(g.h, viewport.height));
  const x = Math.min(Math.max(g.x, KEEP_VISIBLE - w), viewport.width - KEEP_VISIBLE);
  const y = Math.min(Math.max(g.y, 0), viewport.height - HEADER_HEIGHT);
  return { x: Math.round(x), y: Math.round(y), w: Math.round(w), h: Math.round(h) };
}

/** Geometry after dragging the window (`move`) or one of its edges by (dx, dy). */
export function applyGesture(start: Geometry, mode: "move" | Edge, dx: number, dy: number): Geometry {
  if (mode === "move") return { ...start, x: start.x + dx, y: start.y + dy };
  let { x, y, w, h } = start;
  if (mode.includes("e")) w = Math.max(MIN_WIDTH, start.w + dx);
  if (mode.includes("s")) h = Math.max(MIN_HEIGHT, start.h + dy);
  if (mode.includes("w")) { w = Math.max(MIN_WIDTH, start.w - dx); x = start.x + (start.w - w); }
  if (mode.includes("n")) { h = Math.max(MIN_HEIGHT, start.h - dy); y = start.y + (start.h - h); }
  return { x, y, w, h };
}

/** Where a new window opens: on the right, cascading so windows do not cover each other exactly. */
export function initialGeometry(index: number, viewport: { width: number; height: number }): Geometry {
  const step = (index % 6) * CASCADE;
  const w = Math.min(DEFAULT_WIDTH, viewport.width - 48);
  const h = Math.min(DEFAULT_HEIGHT, viewport.height - 96);
  return clampGeometry({ x: viewport.width - w - 24 - step, y: 56 + step, w, h }, viewport);
}

const viewportSize = () => ({ width: window.innerWidth, height: window.innerHeight });

function readStored(): OpenWindow[] {
  try {
    const parsed = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? "[]");
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter((item) => typeof item?.runId === "string" && ["x", "y", "w", "h"].every((key) => Number.isFinite(item?.geometry?.[key])))
      .map((item, index): OpenWindow => ({ runId: item.runId, geometry: item.geometry, z: Number.isFinite(item.z) ? item.z : index }));
  } catch {
    return [];
  }
}

type ActivityWindowsApi = {
  openActivity: (run: Pick<RunLog, "id">) => void;
  closeActivity: (runId: string) => void;
  isOpen: (runId: string) => boolean;
};

const ActivityWindowsContext = createContext<ActivityWindowsApi | null>(null);

export function useActivityWindows(): ActivityWindowsApi {
  const api = useContext(ActivityWindowsContext);
  if (!api) throw new Error("useActivityWindows must be used inside ActivityWindowsProvider");
  return api;
}

export function ActivityWindowsProvider({ children }: { children: ReactNode }) {
  const [windows, setWindows] = useState<OpenWindow[]>([]);
  const restored = useRef(false);
  const runs = useRuns();
  const accounts = useAccounts();
  const queryClient = useQueryClient();
  const { toast } = useToast();

  useEffect(() => {
    const saved = readStored();
    if (saved.length) setWindows(saved.map((item) => ({ ...item, geometry: clampGeometry(item.geometry, viewportSize()) })));
    restored.current = true;
  }, []);
  useEffect(() => {
    if (!restored.current) return;
    try { window.localStorage.setItem(STORAGE_KEY, JSON.stringify(windows)); } catch { /* storage is optional */ }
  }, [windows]);
  // Keep windows reachable when the app window shrinks.
  useEffect(() => {
    const onResize = () => setWindows((current) => current.map((item) => ({ ...item, geometry: clampGeometry(item.geometry, viewportSize()) })));
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  const focus = useCallback((runId: string) => setWindows((current) => raise(current, runId)), []);
  const openActivity = useCallback((run: Pick<RunLog, "id">) => setWindows((current) => {
    if (current.some((item) => item.runId === run.id)) return raise(current, run.id);
    return [...current, { runId: run.id, geometry: initialGeometry(current.length, viewportSize()), z: topZ(current) + 1 }];
  }), []);
  const closeActivity = useCallback((runId: string) => setWindows((current) => current.filter((item) => item.runId !== runId)), []);
  const setGeometry = useCallback((runId: string, geometry: Geometry) => setWindows((current) => current.map((item) => (item.runId === runId ? { ...item, geometry } : item))), []);
  const openIds = useMemo(() => new Set(windows.map((item) => item.runId)), [windows]);
  const isOpen = useCallback((runId: string) => openIds.has(runId), [openIds]);

  const retry = useCallback(async (run: RunLog) => {
    try {
      const result = await retryRun(run.id);
      toast({ title: result.deduplicated ? "A run is already active" : "Retry queued", description: result.message });
      await queryClient.invalidateQueries({ queryKey: ["runs"] });
      if (result.run_id) openActivity({ id: result.run_id });
    } catch (error) {
      toast({ title: "Retry could not be queued", description: apiErrorMessage(error), variant: "destructive" });
    }
  }, [openActivity, queryClient, toast]);

  const allRuns = useMemo(() => runs.data ?? [], [runs.data]);
  const byId = useMemo(() => Object.fromEntries((accounts.data ?? []).map((account) => [account.id, account])), [accounts.data]);
  const labels = useMemo(() => accountLabels(accounts.data ?? []), [accounts.data]);
  const api = useMemo(() => ({ openActivity, closeActivity, isOpen }), [openActivity, closeActivity, isOpen]);
  // Rank by z so the stacking stays within the reserved z-index band.
  const rank = useMemo(() => new Map([...windows].sort((a, b) => a.z - b.z).map((item, index) => [item.runId, index])), [windows]);
  const frontId = windows.length ? [...windows].sort((a, b) => b.z - a.z)[0].runId : null;

  return (
    <ActivityWindowsContext.Provider value={api}>
      {children}
      {windows.map((item) => {
        const run = allRuns.find((candidate) => candidate.id === item.runId);
        const account = run ? byId[run.account_id] : undefined;
        const title = run
          ? `${labels[run.account_id]?.title ?? "Deleted account"}${account?.adapter?.email ? ` · ${account.adapter.email}` : ""}`
          : "Run";
        return (
          <FloatingWindow key={item.runId} runId={item.runId} title={title} geometry={item.geometry}
            zIndex={Math.min(Z_MAX, Z_BASE + (rank.get(item.runId) ?? 0))} front={item.runId === frontId}
            onFocus={focus} onClose={closeActivity} onGeometry={setGeometry}>
            {run ? (
              <RunActivityPanel layout="window" run={run} runs={allRuns} accountUrl={account?.url} accountName={title}
                onClose={() => closeActivity(item.runId)} onRetry={retry} />
            ) : (
              <MissingRun loading={runs.isPending} onClose={() => closeActivity(item.runId)} />
            )}
          </FloatingWindow>
        );
      })}
    </ActivityWindowsContext.Provider>
  );
}

function topZ(windows: OpenWindow[]): number {
  return windows.reduce((max, item) => Math.max(max, item.z), 0);
}

/** Bring one window to the front. */
export function raise(windows: OpenWindow[], runId: string): OpenWindow[] {
  const top = topZ(windows);
  const target = windows.find((item) => item.runId === runId);
  if (!target || (target.z === top && windows.filter((item) => item.z === top).length === 1)) return windows;
  return windows.map((item) => (item.runId === runId ? { ...item, z: top + 1 } : item));
}

function MissingRun({ loading, onClose }: { loading: boolean; onClose: () => void }) {
  return (
    <div className="flex h-full flex-col bg-panel">
      <div data-window-drag="" className="flex cursor-move items-center justify-between border-b px-4 py-3">
        <p className="text-sm font-semibold text-foreground">Run</p>
        <Button variant="ghost" size="icon-sm" onClick={onClose} aria-label="Close window"><X className="h-4 w-4" /></Button>
      </div>
      <div className="flex flex-1 items-center justify-center gap-2 p-6 text-xs text-muted-foreground">
        {loading ? <><Loader2 className="h-3.5 w-3.5 animate-spin" /> Loading run…</> : "This run is no longer in the run history."}
      </div>
    </div>
  );
}

// Generous grab areas: 8px edges and 16px corners.
const edgeClass: Record<Edge, string> = {
  n: "left-4 right-4 top-0 h-2 cursor-ns-resize",
  s: "bottom-0 left-4 right-4 h-2 cursor-ns-resize",
  e: "bottom-4 right-0 top-4 w-2 cursor-ew-resize",
  w: "bottom-4 left-0 top-4 w-2 cursor-ew-resize",
  ne: "right-0 top-0 h-4 w-4 cursor-nesw-resize",
  sw: "bottom-0 left-0 h-4 w-4 cursor-nesw-resize",
  nw: "left-0 top-0 h-4 w-4 cursor-nwse-resize",
  se: "bottom-0 right-0 h-4 w-4 cursor-nwse-resize",
};

const FloatingWindow = memo(function FloatingWindow({
  runId, title, geometry, zIndex, front, onFocus, onClose, onGeometry, children,
}: {
  runId: string;
  title: string;
  geometry: Geometry;
  zIndex: number;
  front: boolean;
  onFocus: (runId: string) => void;
  onClose: (runId: string) => void;
  onGeometry: (runId: string, geometry: Geometry) => void;
  children: ReactNode;
}) {
  // Geometry is local while dragging, so only this window re-renders per pointer move.
  const [live, setLive] = useState<Geometry | null>(null);
  const shown = live ?? geometry;
  const frame = useRef<HTMLElement>(null);
  const gesture = useRef<{ mode: "move" | Edge; startX: number; startY: number; start: Geometry; last: Geometry } | null>(null);

  const begin = (event: React.PointerEvent, mode: "move" | Edge) => {
    if (event.button !== 0) return;
    event.preventDefault();
    gesture.current = { mode, startX: event.clientX, startY: event.clientY, start: geometry, last: geometry };
    document.body.style.userSelect = "none";
    document.body.style.cursor = mode === "move" ? "move" : getComputedStyle(event.currentTarget).cursor;

    const onMove = (move: PointerEvent) => {
      const current = gesture.current;
      if (!current) return;
      const next = clampGeometry(applyGesture(current.start, current.mode, move.clientX - current.startX, move.clientY - current.startY), viewportSize());
      current.last = next;
      setLive(next);
    };
    const onUp = () => {
      const current = gesture.current;
      gesture.current = null;
      document.body.style.userSelect = "";
      document.body.style.cursor = "";
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
      if (current) onGeometry(runId, current.last);
      setLive(null);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
  };

  return (
    <section ref={frame} tabIndex={-1} role="dialog" aria-modal="false" aria-label={`Live activity: ${title}`}
      data-activity-window={runId}
      className={`fixed flex flex-col overflow-hidden rounded-lg border outline-none bg-panel shadow-2xl shadow-black/50 ${front ? "border-primary/40" : ""}`}
      style={{ left: shown.x, top: shown.y, width: shown.w, height: shown.h, zIndex }}
      onPointerDownCapture={() => {
        if (!front) onFocus(runId);
        // Keyboard focus follows the click, so Escape closes this window only.
        if (!frame.current?.contains(document.activeElement)) frame.current?.focus({ preventScroll: true });
      }}
      onKeyDown={(event) => { if (event.key === "Escape") { event.stopPropagation(); onClose(runId); } }}
      onPointerDown={(event) => {
        const target = event.target as HTMLElement;
        if (target.closest("[data-window-drag]") && !target.closest("button, a, input, select, textarea, [role=tab]")) begin(event, "move");
      }}>
      {children}
      {EDGES.map((edge) => (
        <div key={edge} aria-hidden data-resize={edge} className={`absolute z-10 ${edgeClass[edge]}`} onPointerDown={(event) => { event.stopPropagation(); onFocus(runId); begin(event, edge); }} />
      ))}
    </section>
  );
});

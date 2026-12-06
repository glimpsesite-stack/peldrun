// frontend/src/features/automation/editor/components/ExecutionPanel.tsx

"use client";

/**
 * Bottom drawer summarising an execution.
 *
 * Layout
 * ------
 *   [ lifecycle status · duration · run id · failure ]   [X]
 *   ┌──────────────┬────────────────────────────────┐
 *   │  Timeline    │  DebugPanel                    │
 *   │  (nodes)     │  (input/output/error of the    │
 *   │              │   selected node)               │
 *   └──────────────┴────────────────────────────────┘
 *
 * The panel renders `null` when `isPanelOpen` is false so that
 * closing it restores the full canvas height without any layout
 * jump.
 *
 * Closing the panel does NOT clear the run state — the user can
 * reopen it later (or, in a future iteration, from a run-history
 * menu) without re-running the workflow.
 */

import {
  AlertCircle,
  CheckCircle2,
  Clock,
  Loader2,
  StopCircle,
  X,
  XCircle,
} from "lucide-react";

import { useCallback, useState } from "react";

import { showToast } from "@/components/ui/ToastNotification";

import { runsApi } from "../api/client";
import { useExecutionStore } from "../store/execution-store";
import { DebugPanel } from "./DebugPanel";
import { ExecutionTimeline } from "./ExecutionTimeline";

interface LifecycleMeta {
  icon: typeof CheckCircle2;
  iconClass: string;
  label: string;
  bg: string;
}

const LIFECYCLE_META: Record<string, LifecycleMeta> = {
  idle: {
    icon: Clock,
    iconClass: "text-muted-foreground",
    label: "Idle",
    bg: "bg-muted/30",
  },
  testing: {
    icon: Loader2,
    iconClass: "text-blue-500 animate-spin",
    label: "Testing…",
    bg: "bg-blue-500/10",
  },
  running: {
    icon: Loader2,
    iconClass: "text-blue-500 animate-spin",
    label: "Running",
    bg: "bg-blue-500/10",
  },
  succeeded: {
    icon: CheckCircle2,
    iconClass: "text-emerald-500",
    label: "Succeeded",
    bg: "bg-emerald-500/10",
  },
  failed: {
    icon: XCircle,
    iconClass: "text-destructive",
    label: "Failed",
    bg: "bg-destructive/10",
  },
  stalled: {
    icon: AlertCircle,
    iconClass: "text-amber-500",
    label: "Stalled",
    bg: "bg-amber-500/10",
  },
  cancelled: {
    icon: XCircle,
    iconClass: "text-muted-foreground",
    label: "Cancelled",
    bg: "bg-muted/30",
  },
};

export function ExecutionPanel() {
  const isPanelOpen = useExecutionStore((s) => s.isPanelOpen);
  const lifecycle = useExecutionStore((s) => s.lifecycle);
  const runId = useExecutionStore((s) => s.runId);
  const startedAt = useExecutionStore((s) => s.startedAt);
  const finishedAt = useExecutionStore((s) => s.finishedAt);
  const failureReason = useExecutionStore((s) => s.failureReason);
  const setPanelOpen = useExecutionStore((s) => s.setPanelOpen);

  if (!isPanelOpen) return null;

  const meta = LIFECYCLE_META[lifecycle] ?? LIFECYCLE_META.idle;
  const Icon = meta.icon;

  const durationLabel = formatDuration(startedAt, finishedAt);
  const failureMessage =
    failureReason && typeof failureReason.message === "string"
      ? failureReason.message
      : null;

  return (
    <div className="shrink-0 h-[45vh] min-h-[280px] max-h-[520px] border-t border-border bg-background flex flex-col">
      <header
        className={`h-10 shrink-0 flex items-center gap-2 px-3 border-b border-border ${meta.bg}`}
      >
        <Icon size={14} className={meta.iconClass} />
        <div className="text-xs font-semibold text-foreground">
          {meta.label}
        </div>
        {durationLabel && (
          <div className="text-[11px] text-muted-foreground">
            · {durationLabel}
          </div>
        )}
        {runId && (
          <div className="text-[10px] text-muted-foreground font-mono hidden sm:block">
            · {runId.slice(0, 8)}
          </div>
        )}
        <div className="flex-1" />
        {failureMessage && (
          <div
            className="text-[11px] text-destructive truncate max-w-md"
            title={failureMessage}
          >
            {failureMessage}
          </div>
        )}

        {/* Cancel — only meaningful while a live run is active. The
            "testing" pseudo-lifecycle represents a synchronous
            `/test` request, which cannot be cancelled. */}
        {runId && lifecycle === "running" && (
          <CancelButton runId={runId} />
        )}

        <button
          type="button"
          onClick={() => setPanelOpen(false)}
          className="text-muted-foreground hover:text-foreground shrink-0"
          aria-label="Close execution panel"
        >
          <X size={14} />
        </button>
      </header>

      <div className="flex-1 flex min-h-0">
        <aside className="w-64 shrink-0 border-r border-border overflow-hidden">
          <ExecutionTimeline />
        </aside>
        <main className="flex-1 min-w-0 overflow-hidden">
          <DebugPanel />
        </main>
      </div>
    </div>
  );
}

function formatDuration(
  startedAt: number | null,
  finishedAt: number | null,
): string | null {
  if (!startedAt) return null;
  if (!finishedAt) return null;
  const seconds = (finishedAt - startedAt) / 1000;
  if (seconds < 1) return `${Math.round(seconds * 1000)}ms`;
  return `${seconds.toFixed(2)}s`;
}

/**
 * Cancel action for a live run. Only rendered while
 * `lifecycle === "running"` — the button is gone once the run
 * reaches a terminal state, so the user never sees a stale action.
 */
function CancelButton({ runId }: { runId: string }) {
  const [pending, setPending] = useState(false);

  const handleCancel = useCallback(async () => {
    if (pending) return;
    setPending(true);
    try {
      const result = await runsApi.cancel(runId);
      showToast.warning(
        "Run cancelled",
        result.message || "The run has been marked as failed (cancelled).",
      );
    } catch (err) {
      showToast.error(
        "Failed to cancel",
        err instanceof Error ? err.message : "Unknown error",
      );
    } finally {
      setPending(false);
    }
  }, [runId, pending]);

  return (
    <button
      type="button"
      onClick={handleCancel}
      disabled={pending}
      className="text-[11px] text-destructive hover:underline inline-flex items-center gap-1 disabled:opacity-50 shrink-0"
      title="Mark the run as cancelled (best-effort; an in-flight node may still complete)"
    >
      <StopCircle size={12} />
      {pending ? "Cancelling…" : "Cancel Run"}
    </button>
  );
}

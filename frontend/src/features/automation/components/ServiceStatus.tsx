// frontend/src/features/automation/components/ServiceStatus.tsx

"use client";

/**
 * Live health indicator for the automation backend.
 *
 * Displays the two probes the backend exposes:
 *   * `/healthz` — process is alive.
 *   * `/readyz`  — automation.db is reachable and migrated.
 *
 * Polls every 30 s (`useHealthz` / `useReadyz` set `refetchInterval`
 * in `hooks.ts`). A single dot + label collapses both states:
 *
 *   green  — both probes returned 200
 *   amber  — healthz up, readyz failing (partial startup)
 *   red    — healthz failing (backend down / unreachable)
 *   grey   — no data yet (first load)
 *
 * This is a leaf component: it holds no state of its own beyond the
 * hooks, and consumes no props. Drop it anywhere in the automation
 * UI that needs a "backend is live" indicator.
 */

import { CheckCircle2, AlertCircle, XCircle, Loader2 } from "lucide-react";
import { useHealthz, useReadyz } from "../api/hooks";

type Level = "green" | "amber" | "red" | "grey";

const STYLES: Record<
  Level,
  { dot: string; text: string; label: string }
> = {
  green: {
    dot: "bg-emerald-500",
    text: "text-emerald-600 dark:text-emerald-400",
    label: "Online",
  },
  amber: {
    dot: "bg-amber-500",
    text: "text-amber-600 dark:text-amber-400",
    label: "Degraded",
  },
  red: {
    dot: "bg-rose-500",
    text: "text-rose-600 dark:text-rose-400",
    label: "Offline",
  },
  grey: {
    dot: "bg-muted-foreground",
    text: "text-muted-foreground",
    label: "Checking…",
  },
};

interface Props {
  /** Show a secondary line with the readyz payload (for debug views). */
  verbose?: boolean;
  className?: string;
}

export function ServiceStatus({ verbose = false, className }: Props) {
  const healthz = useHealthz();
  const readyz = useReadyz();

  const healthzOk = healthz.isSuccess && !healthz.isError;
  const readyzOk = readyz.isSuccess && !readyz.isError;
  const anyLoading = healthz.isLoading || readyz.isLoading;

  let level: Level;
  if (anyLoading && !healthzOk && !readyzOk) {
    level = "grey";
  } else if (healthzOk && readyzOk) {
    level = "green";
  } else if (healthzOk && !readyzOk) {
    level = "amber";
  } else {
    level = "red";
  }

  const style = STYLES[level];

  return (
    <div className={className}>
      <div className="inline-flex items-center gap-2 px-2.5 py-1 rounded-md border border-border bg-card">
        <span className="relative flex h-2 w-2 shrink-0">
          {level === "green" && (
            <span
              className={`animate-ping absolute inline-flex h-full w-full rounded-full ${style.dot} opacity-75`}
            />
          )}
          <span
            className={`relative inline-flex rounded-full h-2 w-2 ${style.dot}`}
          />
        </span>
        <span className={`text-xs font-medium ${style.text}`}>
          {style.label}
        </span>
        {anyLoading && level === "grey" && (
          <Loader2 size={10} className="animate-spin text-muted-foreground" />
        )}
        {level === "green" && (
          <CheckCircle2 size={10} className="text-emerald-500" />
        )}
        {level === "amber" && (
          <AlertCircle size={10} className="text-amber-500" />
        )}
        {level === "red" && <XCircle size={10} className="text-rose-500" />}
      </div>

      {verbose && (
        <div className="mt-2 grid grid-cols-2 gap-2 text-xs">
          <div className="border border-border rounded-md p-2 bg-card">
            <div className="font-medium text-muted-foreground mb-1">
              /healthz
            </div>
            <pre className="text-[10px] whitespace-pre-wrap break-words">
              {healthz.data
                ? JSON.stringify(healthz.data, null, 2)
                : healthz.error
                  ? `error: ${(healthz.error as Error).message}`
                  : "—"}
            </pre>
          </div>
          <div className="border border-border rounded-md p-2 bg-card">
            <div className="font-medium text-muted-foreground mb-1">
              /readyz
            </div>
            <pre className="text-[10px] whitespace-pre-wrap break-words">
              {readyz.data
                ? JSON.stringify(readyz.data, null, 2)
                : readyz.error
                  ? `error: ${(readyz.error as Error).message}`
                  : "—"}
            </pre>
          </div>
        </div>
      )}
    </div>
  );
}

// frontend/src/features/automation/components/RunLiveStatus.tsx

"use client";

/**
 * Compact "live" run status badge with an animated indicator for
 * non-terminal states.
 *
 * Unlike `RunStatusBadge` (which shows the label + colour only),
 * this component:
 *   * animates the dot while the run is pending / running / waiting,
 *   * shows elapsed time on the live states so the operator can tell
 *     "this is a fresh run" from "this has been stuck for 10 min",
 *   * collapses to a static badge once the run reaches a terminal
 *     state (the animation stops, the elapsed timer stops).
 *
 * The elapsed timer is derived from `created_at` on every render,
 * NOT from a `useEffect` + interval. The parent already re-renders
 * this component every time `useRun` polls (see the polling config
 * in `hooks.ts`), so the number updates on its own schedule without
 * an extra tick loop that would fight the polling for CPU.
 */

import { Badge } from "@/components/ui/badge";
import { Loader2 } from "lucide-react";
import { formatDuration } from "../lib/format";

type BadgeVariant =
  | "success"
  | "warning"
  | "neutral"
  | "danger"
  | "running"
  | "thought";

const VARIANT: Record<string, BadgeVariant> = {
  pending: "neutral",
  running: "running",
  waiting_approval: "warning",
  waiting_delay: "warning",
  succeeded: "success",
  failed: "danger",
  cancelled: "neutral",
};

const LABEL: Record<string, string> = {
  pending: "Pending",
  running: "Running",
  waiting_approval: "Waiting approval",
  waiting_delay: "Waiting delay",
  succeeded: "Succeeded",
  failed: "Failed",
  cancelled: "Cancelled",
};

const LIVE_STATUSES = new Set([
  "pending",
  "running",
  "waiting_approval",
  "waiting_delay",
]);

interface Props {
  status: string;
  startedAt: string; // ISO UTC — the run's created_at
  endedAt?: string | null; // ISO UTC — only present for terminal runs
}

export function RunLiveStatus({ status, startedAt, endedAt }: Props) {
  const isLive = LIVE_STATUSES.has(status);

  const startMs = new Date(startedAt).getTime();
  const endMs = endedAt ? new Date(endedAt).getTime() : Date.now();
  const elapsedSec =
    Number.isFinite(startMs) && Number.isFinite(endMs)
      ? Math.max(0, (endMs - startMs) / 1000)
      : null;

  return (
    <span className="inline-flex items-center gap-2">
      <Badge variant={VARIANT[status] ?? "neutral"}>
        <span className="inline-flex items-center gap-1">
          {isLive && <Loader2 size={9} className="animate-spin" />}
          {LABEL[status] ?? status}
        </span>
      </Badge>
      {elapsedSec !== null && (
        <span className="text-[10px] text-muted-foreground font-mono">
          {formatDuration(elapsedSec)}
          {isLive ? "…" : ""}
        </span>
      )}
    </span>
  );
}

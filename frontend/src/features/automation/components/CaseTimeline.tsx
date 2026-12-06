// frontend/src/features/automation/components/CaseTimeline.tsx

"use client";

/**
 * Chronological view of a support case.
 *
 * Reads `GET /cases/{id}/timeline`. The backend already projects
 * every message row into a normalized shape (`kind` ∈ inbound /
 * outbound / draft / internal_note / system_event), so this
 * component is purely presentational — no enum decoding, no
 * "who said this" inference.
 *
 * The query polls every 10 s while the case is open (see
 * `useCaseTimeline`), so an operator sees new inbound messages
 * without a manual refresh.
 */

import { AlertCircle, Loader2 } from "lucide-react";
import { useCaseTimeline } from "../api/hooks";
import {
  formatDateTime,
  formatRelativeTime,
} from "../lib/format";
import type { CaseTimelineEntry } from "../types";

interface Props {
  caseId: string;
}

const KIND_STYLES: Record<
  CaseTimelineEntry["kind"],
  { label: string; dot: string; bg: string; border: string }
> = {
  inbound: {
    label: "Inbound",
    dot: "bg-blue-500",
    bg: "bg-blue-500/5",
    border: "border-blue-500/30",
  },
  outbound: {
    label: "Outbound",
    dot: "bg-emerald-500",
    bg: "bg-emerald-500/5",
    border: "border-emerald-500/30",
  },
  draft: {
    label: "Draft",
    dot: "bg-amber-500",
    bg: "bg-amber-500/5",
    border: "border-amber-500/30",
  },
  internal_note: {
    label: "Note",
    dot: "bg-violet-500",
    bg: "bg-violet-500/5",
    border: "border-violet-500/30",
  },
  system_event: {
    label: "System",
    dot: "bg-neutral-400",
    bg: "bg-muted/30",
    border: "border-border",
  },
};

export function CaseTimeline({ caseId }: Props) {
  const { data, isLoading, error, refetch } = useCaseTimeline(caseId);

  if (isLoading) {
    return (
      <div className="flex items-center gap-2 text-xs text-muted-foreground p-3">
        <Loader2 size={12} className="animate-spin" />
        Loading timeline…
      </div>
    );
  }

  if (error) {
    return (
      <div className="p-3 bg-destructive/10 border border-destructive/30 rounded-md text-xs flex items-start gap-2">
        <AlertCircle
          size={12}
          className="text-destructive shrink-0 mt-0.5"
        />
        <div className="flex-1 min-w-0">
          <p className="text-destructive font-medium">
            Failed to load timeline.
          </p>
          <p className="text-muted-foreground mt-0.5">
            {error instanceof Error ? error.message : "Unknown error"}
          </p>
          <button
            type="button"
            onClick={() => refetch()}
            className="text-primary hover:underline mt-1"
          >
            Retry
          </button>
        </div>
      </div>
    );
  }

  const entries = data?.entries ?? [];

  if (entries.length === 0) {
    return (
      <div className="text-center py-8 text-xs text-muted-foreground">
        No messages yet.
      </div>
    );
  }

  return (
    <ol className="space-y-2">
      {entries.map((entry) => {
        const style = KIND_STYLES[entry.kind] ?? KIND_STYLES.system_event;
        return (
          <li
            key={entry.message_id}
            className={`border ${style.border} ${style.bg} rounded-md p-3`}
          >
            <div className="flex items-center justify-between gap-2 mb-1.5">
              <div className="flex items-center gap-1.5 min-w-0">
                <span
                  className={`inline-block w-1.5 h-1.5 rounded-full ${style.dot} shrink-0`}
                />
                <span className="text-[10px] font-semibold uppercase tracking-wider text-muted-foreground">
                  {style.label}
                </span>
                <span className="text-xs text-muted-foreground truncate">
                  · {entry.actor}
                </span>
              </div>
              <span
                className="text-[10px] text-muted-foreground shrink-0"
                title={formatDateTime(entry.at)}
              >
                {formatRelativeTime(entry.at)}
              </span>
            </div>
            <p className="text-sm whitespace-pre-wrap break-words">
              {entry.text}
            </p>
            {(entry.delivery_status || entry.related_run_id) && (
              <div className="mt-1.5 text-[10px] text-muted-foreground flex items-center gap-3 flex-wrap">
                {entry.delivery_status && (
                  <span>
                    delivery: <span className="font-mono">{entry.delivery_status}</span>
                  </span>
                )}
                {entry.related_run_id && (
                  <span>
                    run: <span className="font-mono">{entry.related_run_id.slice(0, 10)}…</span>
                  </span>
                )}
              </div>
            )}
          </li>
        );
      })}
    </ol>
  );
}

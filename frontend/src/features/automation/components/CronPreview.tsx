// frontend/src/features/automation/components/CronPreview.tsx

"use client";

/**
 * Preview the next N fire times for a schedule.
 *
 * Calls `POST /schedules/{id}/preview?count=N`. The endpoint is a
 * pure computation on the backend (no mutation), so it is safe to
 * call repeatedly — e.g. as the user edits a cron expression.
 *
 * While the schedule is being edited but not yet saved, the id does
 * not exist. The caller handles that case by not mounting this
 * component; here we assume a persisted schedule.
 */

import { useQuery } from "@tanstack/react-query";
import { CalendarClock, Loader2, AlertCircle } from "lucide-react";
import { automationApi } from "../api/client";
import { automationKeys } from "../api/query-keys";
import { formatDateTime, formatRelativeTime } from "../lib/format";

interface Props {
  scheduleId: string;
  count?: number;
  className?: string;
}

export function CronPreview({ scheduleId, count = 5, className }: Props) {
  const { data, isLoading, error } = useQuery({
    queryKey: automationKeys.schedules.preview(scheduleId, count),
    queryFn: () => automationApi.schedules.preview(scheduleId, count),
    staleTime: 30_000,
    retry: false,
  });

  return (
    <div
      className={`border border-border rounded-md p-3 bg-muted/30 ${className ?? ""}`}
    >
      <div className="flex items-center gap-1.5 mb-2 text-xs font-medium text-muted-foreground">
        <CalendarClock size={12} />
        Next {count} fires
      </div>

      {isLoading && (
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          <Loader2 size={12} className="animate-spin" />
          Computing next fire times…
        </div>
      )}

      {error && (
        <div className="flex items-start gap-2 text-xs text-destructive">
          <AlertCircle size={12} className="shrink-0 mt-0.5" />
          <span>
            {error instanceof Error ? error.message : "Preview failed"}
          </span>
        </div>
      )}

      {!isLoading && !error && data && (
        <>
          {data.next_fires.length === 0 ? (
            <p className="text-xs text-muted-foreground">
              No upcoming fires — the expression may be exhausted or
              misconfigured.
            </p>
          ) : (
            <ul className="space-y-1">
              {data.next_fires.map((iso, i) => (
                <li
                  key={i}
                  className="flex items-center justify-between text-xs"
                >
                  <span className="font-mono text-muted-foreground">
                    {formatDateTime(iso)}
                  </span>
                  <span className="text-muted-foreground">
                    {formatRelativeTime(iso)}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </div>
  );
}

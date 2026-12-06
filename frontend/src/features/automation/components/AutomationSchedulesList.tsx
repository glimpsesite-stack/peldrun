// frontend/src/features/automation/components/AutomationSchedulesList.tsx

"use client";

/**
 * Schedules list scoped to one automation.
 *
 * Shows every schedule the automation owns, with pause/resume and a
 * deep link to the schedule's detail page (cron preview + edit).
 * Creating a new schedule happens from the automation editor
 * (`/automations/{id}/edit` -> triggers section) — not here — because
 * a schedule is a projection of a trigger, not an independent
 * resource the user invents from a list view.
 */

import Link from "next/link";
import {
  CalendarClock,
  ChevronRight,
  Pause,
  Play,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { showToast } from "@/components/ui/ToastNotification";
import {
  usePauseSchedule,
  useResumeSchedule,
  useSchedules,
} from "../api/hooks";
import {
  formatDateTime,
  formatRelativeTime,
} from "../lib/format";

interface Props {
  automationId: string;
}

export function AutomationSchedulesList({ automationId }: Props) {
  const { data, isLoading, error, refetch } = useSchedules({
    automation_id: automationId,
    state: "all",
    limit: 100,
  });

  const pause = usePauseSchedule();
  const resume = useResumeSchedule();
  const busy = pause.isPending || resume.isPending;

  const schedules = data?.items ?? [];

  const handlePause = async (id: string) => {
    try {
      await pause.mutateAsync(id);
      showToast.success("Schedule paused", id.slice(0, 8));
    } catch (err) {
      showToast.error(
        "Failed to pause",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleResume = async (id: string) => {
    try {
      await resume.mutateAsync(id);
      showToast.success("Schedule resumed", id.slice(0, 8));
    } catch (err) {
      showToast.error(
        "Failed to resume",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <p className="text-xs text-muted-foreground">
          Schedules are derived from the automation&apos;s schedule
          triggers. Edit them in the workflow editor.
        </p>
        <span className="text-xs text-muted-foreground">
          {schedules.length} schedule{schedules.length === 1 ? "" : "s"}
        </span>
      </div>

      {isLoading && (
        <div className="space-y-2">
          {Array.from({ length: 2 }).map((_, i) => (
            <Skeleton key={i} className="h-16 w-full" />
          ))}
        </div>
      )}

      {error && (
        <div className="p-3 bg-destructive/10 border border-destructive/30 rounded-md text-sm">
          <strong className="text-destructive">
            Failed to load schedules.
          </strong>
          <p className="text-muted-foreground mt-1 text-xs">
            {error instanceof Error ? error.message : "Unknown error"}
          </p>
          <Button
            size="sm"
            variant="outline"
            onClick={() => refetch()}
            className="mt-2"
          >
            Retry
          </Button>
        </div>
      )}

      {!isLoading && !error && schedules.length === 0 && (
        <div className="text-center py-12 bg-muted/30 border border-border rounded-lg">
          <CalendarClock
            size={32}
            className="mx-auto text-muted-foreground mb-2 opacity-50"
          />
          <p className="text-sm font-medium mb-1">No schedules</p>
          <p className="text-xs text-muted-foreground">
            Add a schedule trigger from the automation editor to create one.
          </p>
        </div>
      )}

      {!isLoading && !error && schedules.length > 0 && (
        <div className="border border-border rounded-lg divide-y divide-border">
          {schedules.map((s) => {
            const isPaused = s.state === "paused";
            return (
              <div
                key={s.schedule_id}
                className="flex items-center gap-3 px-3 py-2.5 hover:bg-muted/30 transition-colors"
              >
                <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-2 mb-0.5 flex-wrap">
                    <span className="font-mono text-xs text-muted-foreground">
                      {s.schedule_id.slice(0, 8)}…
                    </span>
                    <Badge
                      variant={
                        s.state === "paused"
                          ? "warning"
                          : s.state === "completed"
                            ? "neutral"
                            : "success"
                      }
                    >
                      {s.state}
                    </Badge>
                    <span className="text-xs text-muted-foreground">
                      {s.kind}
                    </span>
                  </div>
                  <div className="text-xs text-muted-foreground flex items-center gap-3 flex-wrap">
                    {s.cron_expression && (
                      <span className="font-mono">{s.cron_expression}</span>
                    )}
                    {s.interval_seconds && (
                      <span>every {s.interval_seconds}s</span>
                    )}
                    {s.one_shot_at && (
                      <span>at {formatDateTime(s.one_shot_at)}</span>
                    )}
                    <span>tz: {s.timezone}</span>
                    <span>
                      next:{" "}
                      {s.next_fire_at
                        ? formatRelativeTime(s.next_fire_at)
                        : "—"}
                    </span>
                  </div>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  {isPaused ? (
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => handleResume(s.schedule_id)}
                      disabled={busy}
                      className="gap-1.5"
                    >
                      <Play size={11} /> Resume
                    </Button>
                  ) : (
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => handlePause(s.schedule_id)}
                      disabled={busy || s.state === "completed"}
                      className="gap-1.5"
                    >
                      <Pause size={11} /> Pause
                    </Button>
                  )}
                  <Link
                    href={`/automations/schedules/${s.schedule_id}`}
                    className="inline-flex items-center justify-center p-1 rounded text-muted-foreground hover:text-foreground"
                    title="Open schedule"
                  >
                    <ChevronRight size={14} />
                  </Link>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

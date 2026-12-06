// frontend/src/app/automations/schedules/page.tsx

"use client";

/**
 * Global schedules list.
 *
 * The backend requires `automation_id` to list schedules, so this
 * page offers the same "pick an automation" flow as the executions
 * page. Once an automation is selected, every schedule is shown
 * with pause/resume, and a link opens the detail page where the
 * cron preview and edit form live.
 */

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  CalendarClock,
  ChevronRight,
  Filter,
  Pause,
  Play,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { showToast } from "@/components/ui/ToastNotification";
import {
  useAutomations,
  usePauseSchedule,
  useResumeSchedule,
  useSchedules,
} from "@/features/automation/api/hooks";
import type { ScheduleListQuery } from "@/features/automation/api/client";
import { Badge } from "@/components/ui/badge";
import {
  formatDateTime,
  formatRelativeTime,
} from "@/features/automation/lib/format";

type StateFilter = ScheduleListQuery["state"];

export default function SchedulesPage() {
  const { data: automationsData, isLoading: loadingAutomations } =
    useAutomations({ status: "all", include_deleted: false });

  const automations = automationsData?.items ?? [];

  const [automationId, setAutomationId] = useState<string>("");
  const [state, setState] = useState<StateFilter>("all");

  useEffect(() => {
    if (!automationId && automations.length > 0) {
      setAutomationId(automations[0].automation_id);
    }
  }, [automations, automationId]);

  const query: ScheduleListQuery = useMemo(
    () => ({
      automation_id: automationId,
      state,
      limit: 100,
    }),
    [automationId, state],
  );

  const { data, isLoading, error, refetch } = useSchedules(query);

  const pause = usePauseSchedule();
  const resume = useResumeSchedule();

  const busy = pause.isPending || resume.isPending;

  const schedules = data?.items ?? [];

  const handlePause = async (id: string, label: string) => {
    try {
      await pause.mutateAsync(id);
      showToast.success("Schedule paused", label);
    } catch (err) {
      showToast.error(
        "Failed to pause",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleResume = async (id: string, label: string) => {
    try {
      await resume.mutateAsync(id);
      showToast.success("Schedule resumed", label);
    } catch (err) {
      showToast.error(
        "Failed to resume",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  return (
    <div className="container mx-auto px-4 py-8 max-w-6xl">
      <div className="mb-6">
        <h1 className="text-2xl font-bold flex items-center gap-2">
          <CalendarClock className="text-primary" size={22} />
          Schedules
        </h1>
        <p className="text-muted-foreground text-sm mt-1">
          Every schedule that fires an automation, newest first.
        </p>
      </div>

      <div className="flex items-center gap-3 mb-4 flex-wrap">
        <div className="flex items-center gap-2">
          <span className="text-xs text-muted-foreground">Automation:</span>
          <select
            value={automationId}
            onChange={(e) => setAutomationId(e.target.value)}
            disabled={loadingAutomations || automations.length === 0}
            className="h-8 px-2 bg-background border border-border rounded-md text-sm min-w-[220px]"
          >
            {automations.length === 0 && (
              <option value="">No automations</option>
            )}
            {automations.map((a) => (
              <option key={a.automation_id} value={a.automation_id}>
                {a.name}
              </option>
            ))}
          </select>
        </div>
        <div className="flex items-center gap-2">
          <Filter size={12} className="text-muted-foreground" />
          <select
            value={state ?? "all"}
            onChange={(e) => setState(e.target.value as StateFilter)}
            className="h-8 px-2 bg-background border border-border rounded-md text-sm"
          >
            <option value="all">All states</option>
            <option value="pending">Pending</option>
            <option value="paused">Paused</option>
            <option value="claimed">Claimed</option>
            <option value="completed">Completed</option>
          </select>
        </div>
        <div className="ml-auto text-xs text-muted-foreground">
          {schedules.length} schedule{schedules.length === 1 ? "" : "s"}
        </div>
      </div>

      {isLoading && automationId && (
        <div className="space-y-2">
          {Array.from({ length: 3 }).map((_, i) => (
            <Skeleton key={i} className="h-16 w-full" />
          ))}
        </div>
      )}

      {error && (
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">Failed to load schedules.</strong>
          <p className="text-muted-foreground mt-1">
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

      {!isLoading && !error && automationId && schedules.length === 0 && (
        <div className="text-center py-16 bg-muted/30 border border-border rounded-lg">
          <CalendarClock
            size={40}
            className="mx-auto text-muted-foreground mb-3 opacity-50"
          />
          <h3 className="text-lg font-semibold mb-1">No schedules yet</h3>
          <p className="text-sm text-muted-foreground">
            Add a schedule trigger from the automation editor to see it here.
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
                  <div className="flex items-center gap-2 mb-0.5">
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
                      onClick={() => handleResume(s.schedule_id, s.schedule_id)}
                      disabled={busy}
                      className="gap-1.5"
                    >
                      <Play size={11} /> Resume
                    </Button>
                  ) : (
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => handlePause(s.schedule_id, s.schedule_id)}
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

// frontend/src/app/automations/schedules/[id]/page.tsx

"use client";

/**
 * Schedule detail + editor.
 *
 * The cron preview sits above the edit form so the user can see
 * when the schedule will fire before and after saving a new
 * expression. Pause/resume/delete operate on the schedule itself.
 */

import { useEffect, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import Link from "next/link";
import {
  ArrowLeft,
  CalendarClock,
  Pause,
  Play,
  Trash2,
  Save,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { showToast } from "@/components/ui/ToastNotification";
import { useConfirmModal } from "@/components/ui/ConfirmModal";
import {
  useSchedule,
  useUpdateSchedule,
  usePauseSchedule,
  useResumeSchedule,
  useDeleteSchedule,
} from "@/features/automation/api/hooks";
import { CronPreview } from "@/features/automation/components/CronPreview";
import {
  formatDateTime,
  formatRelativeTime,
} from "@/features/automation/lib/format";
import type { PatchScheduleRequest } from "@/features/automation/types";

type MisfirePolicy = NonNullable<PatchScheduleRequest["misfire_policy"]>;

export default function ScheduleDetailPage() {
  const params = useParams();
  const router = useRouter();
  const scheduleId = params.id as string;

  const { data: schedule, isLoading, error } = useSchedule(scheduleId);
  const update = useUpdateSchedule();
  const pause = usePauseSchedule();
  const resume = useResumeSchedule();
  const del = useDeleteSchedule();
  const { confirm, ConfirmDialog } = useConfirmModal();

  const [expression, setExpression] = useState("");
  const [timezone, setTimezone] = useState("UTC");
  const [misfirePolicy, setMisfirePolicy] = useState<MisfirePolicy>("skip");
  const [maxCatchUp, setMaxCatchUp] = useState(10);

  useEffect(() => {
    if (!schedule) return;
    setExpression(schedule.cron_expression ?? "");
    setTimezone(schedule.timezone);
    setMisfirePolicy(schedule.misfire_policy as MisfirePolicy);
    setMaxCatchUp(schedule.max_catch_up);
  }, [schedule]);

  if (isLoading) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-3xl space-y-3">
        <Skeleton className="h-6 w-40" />
        <Skeleton className="h-20 w-full" />
        <Skeleton className="h-40 w-full" />
      </div>
    );
  }

  if (error || !schedule) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-3xl">
        <Link
          href="/automations/schedules"
          className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
        >
          <ArrowLeft size={12} /> Back to schedules
        </Link>
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">Failed to load schedule.</strong>
          <p className="text-muted-foreground mt-1">
            {error instanceof Error ? error.message : "Not found"}
          </p>
        </div>
      </div>
    );
  }

  const handleSave = async () => {
    const body: PatchScheduleRequest = {
      timezone,
      misfire_policy: misfirePolicy,
      max_catch_up: maxCatchUp,
    };
    if (schedule.kind === "cron") {
      body.expression = expression || null;
    }
    try {
      await update.mutateAsync({ id: scheduleId, body });
      showToast.success("Schedule updated", scheduleId.slice(0, 8));
    } catch (err) {
      showToast.error(
        "Failed to save",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handlePause = async () => {
    try {
      await pause.mutateAsync(scheduleId);
      showToast.success("Schedule paused", scheduleId.slice(0, 8));
    } catch (err) {
      showToast.error(
        "Failed to pause",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleResume = async () => {
    try {
      await resume.mutateAsync(scheduleId);
      showToast.success("Schedule resumed", scheduleId.slice(0, 8));
    } catch (err) {
      showToast.error(
        "Failed to resume",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleDelete = async () => {
    const ok = await confirm({
      title: "Delete schedule?",
      description: "This schedule will be permanently removed.",
      confirmText: "Delete",
      variant: "danger",
    });
    if (!ok) return;
    try {
      await del.mutateAsync(scheduleId);
      showToast.success("Schedule deleted", scheduleId.slice(0, 8));
      router.push("/automations/schedules");
    } catch (err) {
      showToast.error(
        "Failed to delete",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const busy =
    pause.isPending || resume.isPending || del.isPending || update.isPending;

  return (
    <div className="container mx-auto px-4 py-8 max-w-3xl">
      <Link
        href="/automations/schedules"
        className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
      >
        <ArrowLeft size={12} /> Back to schedules
      </Link>

      <div className="flex items-start justify-between gap-3 mb-6">
        <div>
          <h1 className="text-xl font-bold flex items-center gap-2">
            <CalendarClock className="text-primary" size={20} />
            <span className="font-mono">{scheduleId.slice(0, 12)}…</span>
            <Badge
              variant={schedule.state === "paused" ? "warning" : "success"}
            >
              {schedule.state}
            </Badge>
          </h1>
          <p className="text-sm text-muted-foreground mt-1">
            Automation:{" "}
            <Link
              href={`/automations/${schedule.automation_id}`}
              className="hover:underline font-mono"
            >
              {schedule.automation_id.slice(0, 12)}…
            </Link>
          </p>
        </div>
        <div className="flex items-center gap-2">
          {schedule.state === "paused" ? (
            <Button
              size="sm"
              variant="outline"
              onClick={handleResume}
              disabled={busy}
              className="gap-1.5"
            >
              <Play size={12} /> Resume
            </Button>
          ) : (
            <Button
              size="sm"
              variant="outline"
              onClick={handlePause}
              disabled={busy || schedule.state === "completed"}
              className="gap-1.5"
            >
              <Pause size={12} /> Pause
            </Button>
          )}
          <Button
            size="sm"
            variant="ghost"
            onClick={handleDelete}
            disabled={busy}
            className="text-destructive hover:text-destructive gap-1.5"
          >
            <Trash2 size={12} /> Delete
          </Button>
        </div>
      </div>

      <div className="grid grid-cols-3 gap-3 mb-6 text-sm">
        <InfoCard label="Kind" value={schedule.kind} />
        <InfoCard
          label="Next fire"
          value={
            <span title={formatDateTime(schedule.next_fire_at)}>
              {schedule.next_fire_at
                ? formatRelativeTime(schedule.next_fire_at)
                : "—"}
            </span>
          }
        />
        <InfoCard
          label="Last fire"
          value={
            <span title={formatDateTime(schedule.last_fire_at)}>
              {schedule.last_fire_at
                ? formatRelativeTime(schedule.last_fire_at)
                : "Never"}
            </span>
          }
        />
      </div>

      <section className="mb-6">
        <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider mb-2">
          Next fires
        </h2>
        <CronPreview scheduleId={scheduleId} count={5} />
      </section>

      <section className="border border-border rounded-lg p-4 space-y-3">
        <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider">
          Edit
        </h2>

        {schedule.kind === "cron" && (
          <div>
            <label className="block text-xs font-medium mb-1">
              Cron expression
            </label>
            <input
              type="text"
              value={expression}
              onChange={(e) => setExpression(e.target.value)}
              className="w-full px-2 py-1.5 bg-background border border-border rounded-md text-sm font-mono"
            />
          </div>
        )}

        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="block text-xs font-medium mb-1">Timezone</label>
            <input
              type="text"
              value={timezone}
              onChange={(e) => setTimezone(e.target.value)}
              className="w-full px-2 py-1.5 bg-background border border-border rounded-md text-sm"
            />
          </div>
          <div>
            <label className="block text-xs font-medium mb-1">
              Misfire policy
            </label>
            <select
              value={misfirePolicy}
              onChange={(e) =>
                setMisfirePolicy(e.target.value as MisfirePolicy)
              }
              className="w-full px-2 py-1.5 bg-background border border-border rounded-md text-sm"
            >
              <option value="skip">Skip</option>
              <option value="run_once">Run once</option>
              <option value="catch_up">Catch up</option>
            </select>
          </div>
        </div>

        <div>
          <label className="block text-xs font-medium mb-1">
            Max catch up
          </label>
          <input
            type="number"
            min={0}
            value={maxCatchUp}
            onChange={(e) => setMaxCatchUp(Number(e.target.value))}
            className="w-32 px-2 py-1.5 bg-background border border-border rounded-md text-sm"
          />
        </div>

        <div className="pt-2 border-t border-border">
          <Button
            size="sm"
            onClick={handleSave}
            disabled={update.isPending}
            className="gap-1.5"
          >
            <Save size={12} />
            {update.isPending ? "Saving…" : "Save changes"}
          </Button>
        </div>
      </section>

      <ConfirmDialog />
    </div>
  );
}

function InfoCard({
  label,
  value,
}: {
  label: string;
  value: React.ReactNode;
}) {
  return (
    <div className="border border-border rounded-md p-3">
      <div className="text-xs text-muted-foreground mb-1">{label}</div>
      <div className="font-medium">{value}</div>
    </div>
  );
}

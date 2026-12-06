// frontend/src/app/automations/events/[eventId]/page.tsx

"use client";

/**
 * Event detail page.
 *
 * Splits the payload into:
 *   * a rendered "message card" (sender + content + timestamp),
 *   * a raw JSON tree (collapsed by default) for debugging.
 *
 * This separation matters because the message card is what an
 * operator wants to see 95% of the time, while the raw JSON is
 * what they need on the other 5% — mixing them makes both useless.
 */

import { useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import {
  ArrowLeft,
  Inbox,
  RotateCw,
  AlertCircle,
  ChevronDown,
  ChevronUp,
  Plug,
  Clock,
  Hash,
  ChevronRight,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { showToast } from "@/components/ui/ToastNotification";
import { useEvent, useReplayEvent } from "@/features/automation/api/hooks";
import { EventPreview } from "@/features/automation/components/EventPreview";
import {
  formatDateTime,
  formatRelativeTime,
  truncateId,
} from "@/features/automation/lib/format";

const STATUS_VARIANT: Record<
  string,
  "success" | "warning" | "danger" | "neutral" | "running"
> = {
  pending: "neutral",
  processing: "running",
  done: "success",
  dead: "danger",
};

export default function EventDetailPage() {
  const params = useParams();
  const eventId = params.eventId as string;

  const { data: event, isLoading, error, refetch } = useEvent(eventId);
  const replay = useReplayEvent();

  const [replaying, setReplaying] = useState(false);
  const [mode, setMode] = useState<"requeue" | "rerun">("requeue");
  const [replayKey, setReplayKey] = useState("");
  const [showRaw, setShowRaw] = useState(false);

  if (isLoading) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-3xl space-y-3">
        <Skeleton className="h-6 w-40" />
        <Skeleton className="h-20 w-full" />
        <Skeleton className="h-40 w-full" />
      </div>
    );
  }

  if (error || !event) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-3xl">
        <Link
          href="/automations/events"
          className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
        >
          <ArrowLeft size={12} /> Back to inbox
        </Link>
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">Failed to load event.</strong>
          <p className="text-muted-foreground mt-1">
            {error instanceof Error ? error.message : "Not found"}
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
      </div>
    );
  }

  const handleReplay = async () => {
    if (mode === "rerun" && !replayKey.trim()) {
      showToast.warning(
        "Replay key required",
        "Rerun mode requires an idempotency key.",
      );
      return;
    }
    setReplaying(true);
    try {
      await replay.mutateAsync({
        id: eventId,
        body: {
          mode,
          replay_key: mode === "rerun" ? replayKey.trim() : null,
          reset_attempts: true,
        },
      });
      showToast.success(
        mode === "rerun" ? "Rerun queued" : "Event requeued",
        eventId.slice(0, 8),
      );
      setReplayKey("");
    } catch (err) {
      showToast.error(
        "Failed to replay",
        err instanceof Error ? err.message : "Unknown error",
      );
    } finally {
      setReplaying(false);
    }
  };

  return (
    <div className="container mx-auto px-4 py-8 max-w-3xl">
      <Link
        href="/automations/events"
        className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
      >
        <ArrowLeft size={12} /> Back to inbox
      </Link>

      {/* Header */}
      <div className="flex items-start justify-between gap-3 mb-6 flex-wrap">
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 mb-1 flex-wrap">
            <Inbox size={18} className="text-primary shrink-0" />
            <h1 className="text-xl font-bold font-mono truncate">
              {truncateId(event.event_id, 12)}
            </h1>
            <Badge variant={STATUS_VARIANT[event.status] ?? "neutral"}>
              {event.status}
            </Badge>
          </div>
          <p className="text-sm text-muted-foreground">
            {event.event_type}
          </p>
        </div>
      </div>

      {/* Message card */}
      <section className="mb-6 border border-border rounded-lg p-4 bg-card">
        <h2 className="text-xs font-semibold text-muted-foreground uppercase tracking-wider mb-3">
          Message
        </h2>
        <EventPreview event={event} />
      </section>

      {/* Info grid */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3 mb-6">
        <Info icon={<Hash size={13} />} label="Event ID">
          <span className="font-mono text-xs break-all">
            {event.event_id}
          </span>
        </Info>
        <Info icon={<Plug size={13} />} label="Connection">
          <Link
            href={`/automations/connections/${event.connection_id}`}
            className="font-mono text-xs hover:underline inline-flex items-center gap-1"
          >
            {truncateId(event.connection_id, 10)}
            <ChevronRight size={10} />
          </Link>
        </Info>
        <Info icon={<Clock size={13} />} label="Attempt">
          <span>
            {event.attempt} / {event.max_attempts}
          </span>
        </Info>
        <Info icon={<Clock size={13} />} label="Received">
          <span title={formatDateTime(event.created_at)}>
            {formatRelativeTime(event.created_at)}
          </span>
        </Info>
        {event.processed_at && (
          <Info icon={<Clock size={13} />} label="Processed">
            <span title={formatDateTime(event.processed_at)}>
              {formatRelativeTime(event.processed_at)}
            </span>
          </Info>
        )}
        {event.lease_owner && (
          <Info icon={<Hash size={13} />} label="Lease owner">
            <span className="font-mono text-xs">{event.lease_owner}</span>
          </Info>
        )}
      </div>

      {/* Error */}
      {event.error && (
        <div className="mb-4 p-3 bg-destructive/10 border border-destructive/30 rounded-md">
          <div className="flex items-center gap-2 text-sm font-medium text-destructive mb-1">
            <AlertCircle size={14} />
            Last error
          </div>
          <pre className="text-xs text-muted-foreground overflow-x-auto whitespace-pre-wrap break-words">
            {JSON.stringify(event.error, null, 2)}
          </pre>
        </div>
      )}

      {/* Raw payload (collapsible) */}
      <section className="mb-6 border border-border rounded-lg bg-card">
        <button
          type="button"
          onClick={() => setShowRaw((v) => !v)}
          className="w-full flex items-center justify-between px-3 py-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground hover:text-foreground"
        >
          <span>Raw payload</span>
          {showRaw ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
        </button>
        {showRaw && (
          <pre className="px-3 pb-3 text-[11px] overflow-x-auto max-h-96">
            {JSON.stringify(event.payload, null, 2)}
          </pre>
        )}
      </section>

      {/* Replay */}
      <section className="border border-border rounded-lg p-4 bg-card">
        <h2 className="text-sm font-semibold mb-3 flex items-center gap-1.5">
          <RotateCw size={13} /> Replay
        </h2>
        <div className="space-y-3">
          <div>
            <label className="block text-xs font-medium mb-1">Mode</label>
            <select
              value={mode}
              onChange={(e) => setMode(e.target.value as "requeue" | "rerun")}
              className="w-full px-2 py-1.5 bg-background border border-border rounded-md text-sm"
            >
              <option value="requeue">
                Requeue — safe re-dispatch
              </option>
              <option value="rerun">
                Rerun — new run (requires key)
              </option>
            </select>
          </div>

          {mode === "rerun" && (
            <div>
              <label className="block text-xs font-medium mb-1">
                Replay key *
              </label>
              <input
                type="text"
                value={replayKey}
                onChange={(e) => setReplayKey(e.target.value)}
                placeholder="e.g. manual-rerun-2026-12-06"
                className="w-full px-2 py-1.5 bg-background border border-border rounded-md text-sm font-mono"
              />
            </div>
          )}

          <Button
            size="sm"
            onClick={handleReplay}
            disabled={replaying || event.status === "processing"}
            className="gap-1.5"
          >
            <RotateCw
              size={12}
              className={replaying ? "animate-spin" : ""}
            />
            {replaying
              ? "Replaying…"
              : event.status === "processing"
                ? "Cannot replay while processing"
                : "Replay event"}
          </Button>
        </div>
      </section>
    </div>
  );
}

function Info({
  icon,
  label,
  children,
}: {
  icon: React.ReactNode;
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="border border-border rounded-md p-3 bg-card">
      <div className="flex items-center gap-1.5 text-xs text-muted-foreground mb-1">
        {icon}
        <span>{label}</span>
      </div>
      <div className="text-sm">{children}</div>
    </div>
  );
}

// frontend/src/app/automations/events/page.tsx

"use client";

/**
 * Inbox events list.
 *
 * Auto-refreshes every 5 seconds because the connector poller
 * (`workers/connector_poller.py`) inserts new events on the same
 * cadence. A manual refresh is still available via the Retry button
 * when the query has errored.
 *
 * Each row renders `EventPreview` so the operator sees WHO sent WHAT
 * — not just the truncated event id and the event_type tag.
 */

import { useState } from "react";
import Link from "next/link";
import {
  Inbox,
  RotateCw,
  Filter,
  ChevronRight,
  RefreshCw,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { showToast } from "@/components/ui/ToastNotification";
import {
  useEvents,
  useReplayEvent,
} from "@/features/automation/api/hooks";
import type { EventListQuery } from "@/features/automation/api/client";
import { EventPreview } from "@/features/automation/components/EventPreview";
import {
  formatRelativeTime,
  truncateId,
} from "@/features/automation/lib/format";

type StatusFilter = EventListQuery["status"];

const VARIANT: Record<
  string,
  "success" | "warning" | "danger" | "neutral" | "running"
> = {
  pending: "neutral",
  processing: "running",
  done: "success",
  dead: "danger",
};

const STATUS_LABEL: Record<string, string> = {
  pending: "Pending",
  processing: "Processing",
  done: "Done",
  dead: "Dead",
};

export default function EventsPage() {
  const [status, setStatus] = useState<StatusFilter>("all");
  const [isRefreshing, setIsRefreshing] = useState(false);

  const { data, isLoading, error, refetch } = useEvents(
    { status, limit: 100 },
    // Pass an options arg so the hook can poll. If your
    // `useEvents` doesn't support options yet, add it below.
    { refetchInterval: 5000 },
  );

  const replay = useReplayEvent();
  const items = data?.items ?? [];

  const handleManualRefresh = async () => {
    setIsRefreshing(true);
    try {
      await refetch();
    } finally {
      setIsRefreshing(false);
    }
  };

  const handleReplay = async (id: string) => {
    try {
      await replay.mutateAsync({
        id,
        body: { mode: "requeue", reset_attempts: true },
      });
      showToast.success("Event requeued", id.slice(0, 8));
    } catch (err) {
      showToast.error(
        "Failed to replay",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  return (
    <div className="container mx-auto px-4 py-8 max-w-6xl">
      <div className="mb-6 flex items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold flex items-center gap-2">
            <Inbox className="text-primary" size={22} />
            Inbox
          </h1>
          <p className="text-muted-foreground text-sm mt-1">
            Messages received from connectors. Auto-refreshes every
            5 seconds.
          </p>
        </div>
        <Button
          size="sm"
          variant="ghost"
          onClick={handleManualRefresh}
          disabled={isRefreshing}
          className="gap-1.5"
        >
          <RefreshCw
            size={12}
            className={isRefreshing ? "animate-spin" : ""}
          />
          {isRefreshing ? "Refreshing…" : "Refresh"}
        </Button>
      </div>

      <div className="flex items-center gap-2 mb-4">
        <Filter size={12} className="text-muted-foreground" />
        <select
          value={status}
          onChange={(e) => setStatus(e.target.value as StatusFilter)}
          className="h-8 px-2 bg-background border border-border rounded-md text-sm"
        >
          <option value="all">All</option>
          <option value="pending">Pending</option>
          <option value="processing">Processing</option>
          <option value="done">Done</option>
          <option value="dead">Dead</option>
        </select>
        <div className="ml-auto text-xs text-muted-foreground">
          {items.length} event{items.length === 1 ? "" : "s"}
        </div>
      </div>

      {isLoading && items.length === 0 && (
        <div className="space-y-2">
          {Array.from({ length: 3 }).map((_, i) => (
            <Skeleton key={i} className="h-20 w-full" />
          ))}
        </div>
      )}

      {error && (
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">Failed to load events.</strong>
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

      {!isLoading && !error && items.length === 0 && (
        <div className="text-center py-16 bg-muted/30 border border-border rounded-lg">
          <Inbox
            size={40}
            className="mx-auto text-muted-foreground mb-3 opacity-50"
          />
          <h3 className="text-lg font-semibold mb-1">No events yet</h3>
          <p className="text-sm text-muted-foreground max-w-md mx-auto">
            Events appear here when a connector receives a message.
            Send one from your Telegram bot to test.
          </p>
        </div>
      )}

      {items.length > 0 && (
        <div className="space-y-2">
          {items.map((ev) => (
            <div
              key={ev.event_id}
              className="border border-border rounded-lg p-3 bg-card hover:border-rb/40 transition-colors"
            >
              <div className="flex items-start gap-3">
                <Link
                  href={`/automations/events/${ev.event_id}`}
                  className="flex-1 min-w-0 hover:opacity-90 transition-opacity"
                >
                  <div className="flex items-center gap-2 mb-2 flex-wrap">
                    <Badge variant={VARIANT[ev.status] ?? "neutral"}>
                      {STATUS_LABEL[ev.status] ?? ev.status}
                    </Badge>
                    <span className="text-xs text-muted-foreground">
                      {ev.event_type}
                    </span>
                    {ev.attempt > 0 && (
                      <span className="text-[10px] text-muted-foreground">
                        attempt {ev.attempt}/{ev.max_attempts}
                      </span>
                    )}
                    <span className="text-[10px] text-muted-foreground font-mono ml-auto">
                      {truncateId(ev.event_id, 6)}
                    </span>
                  </div>
                  <EventPreview event={ev} />
                  {ev.error && (
                    <p className="text-xs text-destructive mt-2 truncate">
                      {JSON.stringify(ev.error).slice(0, 120)}
                    </p>
                  )}
                </Link>
                <div className="flex items-center gap-1 shrink-0">
                  {ev.status === "dead" && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => handleReplay(ev.event_id)}
                      disabled={replay.isPending}
                      className="gap-1.5"
                    >
                      <RotateCw size={12} /> Requeue
                    </Button>
                  )}
                  <Link
                    href={`/automations/events/${ev.event_id}`}
                    className="inline-flex items-center justify-center p-1 rounded text-muted-foreground hover:text-foreground"
                    title="View details"
                  >
                    <ChevronRight size={14} />
                  </Link>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

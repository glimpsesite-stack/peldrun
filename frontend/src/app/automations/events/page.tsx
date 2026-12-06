// frontend/src/app/automations/events/page.tsx

"use client";

/**
 * Inbox events list.
 *
 * Shows every event received from connectors. Each card links to
 * the event's detail page, which exposes the full payload and the
 * replay controls (requeue / rerun).
 *
 * Dead events have exhausted their retry budget. The "Requeue"
 * button on the list calls the same endpoint as the detail page's
 * "Replay" button (mode=requeue) — it exists here so an operator
 * can unclog several dead events in one pass without opening each.
 */

import { useState } from "react";
import Link from "next/link";
import { Inbox, RotateCw, Filter, ChevronRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { showToast } from "@/components/ui/ToastNotification";
import { useEvents, useReplayEvent } from "@/features/automation/api/hooks";
import type { EventListQuery } from "@/features/automation/api/client";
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

export default function EventsPage() {
  const [status, setStatus] = useState<StatusFilter>("all");
  const { data, isLoading, error, refetch } = useEvents({
    status,
    limit: 100,
  });
  const replay = useReplayEvent();

  const items = data?.items ?? [];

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
      <div className="mb-6">
        <h1 className="text-2xl font-bold flex items-center gap-2">
          <Inbox className="text-primary" size={22} />
          Inbox
        </h1>
        <p className="text-muted-foreground text-sm mt-1">
          Events received from connectors. Dead events have exhausted
          their retry budget.
        </p>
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

      {isLoading && (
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
          <h3 className="text-lg font-semibold mb-1">No events</h3>
          <p className="text-sm text-muted-foreground">
            Events appear here when a connector receives a message.
          </p>
        </div>
      )}

      {!isLoading && !error && items.length > 0 && (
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
                  <div className="flex items-center gap-2 mb-1 flex-wrap">
                    <Badge variant={VARIANT[ev.status] ?? "neutral"}>
                      {ev.status}
                    </Badge>
                    <span className="font-mono text-xs text-muted-foreground">
                      {truncateId(ev.event_id)}
                    </span>
                    <span className="text-xs font-medium">
                      {ev.event_type}
                    </span>
                  </div>
                  <div className="text-xs text-muted-foreground space-y-0.5">
                    <div>
                      Connection:{" "}
                      <span className="font-mono">
                        {truncateId(ev.connection_id)}
                      </span>
                    </div>
                    <div>
                      Received {formatRelativeTime(ev.created_at)} ·
                      Attempts {ev.attempt}/{ev.max_attempts}
                    </div>
                    {ev.error && (
                      <div className="text-destructive">
                        Error: {JSON.stringify(ev.error).slice(0, 120)}
                      </div>
                    )}
                  </div>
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

// frontend/src/features/automation/components/ConnectionEventsSummary.tsx

"use client";

/**
 * Compact "recent inbound messages" card for a connection.
 *
 * Shows the last N events this connection has received. Backed by
 * `useEvents({ connection_id })` so it stays in sync with the
 * main inbox page — no separate query key, no double-fetching.
 *
 * Purpose: on the connection detail page, the operator needs a
 * one-glance answer to "is this connection actually receiving
 * messages?" without navigating to /automations/events.
 */

import Link from "next/link";
import { Inbox, ExternalLink, ChevronRight } from "lucide-react";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { useEvents } from "../api/hooks";
import { EventPreview } from "./EventPreview";
import { truncateId } from "../lib/format";

interface Props {
  connectionId: string;
  limit?: number;
}

const STATUS_VARIANT: Record<
  string,
  "success" | "warning" | "danger" | "neutral" | "running"
> = {
  pending: "neutral",
  processing: "running",
  done: "success",
  dead: "danger",
};

export function ConnectionEventsSummary({
  connectionId,
  limit = 5,
}: Props) {
  const { data, isLoading, error } = useEvents({
    connection_id: connectionId,
    status: "all",
    limit,
  });

  const items = data?.items ?? [];
  const total = data?.count ?? 0;

  return (
    <section className="border border-border rounded-lg bg-card">
      <div className="flex items-center justify-between px-4 py-2.5 border-b border-border">
        <h2 className="text-sm font-semibold flex items-center gap-1.5">
          <Inbox size={13} /> Recent inbound
          {total > 0 && (
            <Badge variant="neutral" className="ml-1">
              {total}
            </Badge>
          )}
        </h2>
        <Link
          href={`/automations/events?connection_id=${connectionId}`}
          className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1"
        >
          View all <ExternalLink size={10} />
        </Link>
      </div>

      {isLoading && (
        <div className="p-3 space-y-2">
          {Array.from({ length: 2 }).map((_, i) => (
            <Skeleton key={i} className="h-12 w-full" />
          ))}
        </div>
      )}

      {error && (
        <p className="p-3 text-xs text-destructive">
          Failed to load events:{" "}
          {error instanceof Error ? error.message : "Unknown error"}
        </p>
      )}

      {!isLoading && !error && items.length === 0 && (
        <div className="p-6 text-center text-xs text-muted-foreground">
          No messages received yet. Send one from the connected
          channel to test.
        </div>
      )}

      {!isLoading && !error && items.length > 0 && (
        <ul className="divide-y divide-border">
          {items.map((ev) => (
            <li key={ev.event_id}>
              <Link
                href={`/automations/events/${ev.event_id}`}
                className="flex items-center gap-2 px-3 py-2 hover:bg-muted/30 transition-colors"
              >
                <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-2 mb-0.5">
                    <Badge variant={STATUS_VARIANT[ev.status] ?? "neutral"}>
                      {ev.status}
                    </Badge>
                    <span className="text-[10px] text-muted-foreground font-mono">
                      {truncateId(ev.event_id, 6)}
                    </span>
                  </div>
                  <EventPreview event={ev} compact />
                </div>
                <ChevronRight
                  size={12}
                  className="text-muted-foreground shrink-0"
                />
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

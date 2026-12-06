// frontend/src/features/automation/components/ProjectAutomationStats.tsx

"use client";

/**
 * Three-card stats strip shown above the project automations list.
 *
 * Pulls from the existing list hooks — no new endpoints. Each card
 * uses the response's own `count` field so the network cost stays
 * O(1) regardless of how many automations/cases a project holds.
 *
 *   Automations — count of non-deleted automations + enabled subset.
 *   Cases       — count of every case (status filter = "all").
 *   Service     — health badge (from `ServiceStatus`).
 *
 * Deliberately NOT shown:
 *   * Pending approvals — not filterable by project on the backend
 *     today; showing the global number here would mislead the user.
 *   * Dead events — same reason (filter is by connection_id, which
 *     is not derivable from a project in one call).
 */

import { Bot, LifeBuoy, Activity } from "lucide-react";
import { Skeleton } from "@/components/ui/skeleton";
import {
  useAutomations,
  useCases,
} from "../api/hooks";
import { ServiceStatus } from "./ServiceStatus";

interface Props {
  projectId: string;
}

export function ProjectAutomationStats({ projectId }: Props) {
  const automations = useAutomations({
    project_id: projectId,
    status: "all",
    include_deleted: false,
    limit: 1,
  });
  const cases = useCases({
    project_id: projectId,
    status: "all",
    limit: 1,
  });

  // Second query for the "enabled" count. The backend does not
  // return a status breakdown in a single response, so we run one
  // more cheap query rather than iterate an unbounded list.
  const enabled = useAutomations({
    project_id: projectId,
    status: "enabled",
    include_deleted: false,
    limit: 1,
  });

  const loading =
    automations.isLoading || cases.isLoading || enabled.isLoading;

  return (
    <div className="grid grid-cols-1 md:grid-cols-3 gap-3 mb-4">
      {/* Automations */}
      <div className="border border-border rounded-lg bg-card p-3">
        <div className="flex items-center gap-1.5 text-xs text-muted-foreground mb-2">
          <Bot size={12} />
          <span>Automations</span>
        </div>
        {loading ? (
          <Skeleton className="h-7 w-20" />
        ) : (
          <div className="flex items-baseline gap-2">
            <span className="text-2xl font-bold">
              {automations.data?.count ?? 0}
            </span>
            <span className="text-xs text-muted-foreground">
              ({enabled.data?.count ?? 0} enabled)
            </span>
          </div>
        )}
      </div>

      {/* Cases */}
      <div className="border border-border rounded-lg bg-card p-3">
        <div className="flex items-center gap-1.5 text-xs text-muted-foreground mb-2">
          <LifeBuoy size={12} />
          <span>Support cases</span>
        </div>
        {loading ? (
          <Skeleton className="h-7 w-20" />
        ) : (
          <div className="flex items-baseline gap-2">
            <span className="text-2xl font-bold">
              {cases.data?.count ?? 0}
            </span>
          </div>
        )}
      </div>

      {/* Service health */}
      <div className="border border-border rounded-lg bg-card p-3">
        <div className="flex items-center gap-1.5 text-xs text-muted-foreground mb-2">
          <Activity size={12} />
          <span>Service</span>
        </div>
        <ServiceStatus />
      </div>
    </div>
  );
}

// frontend/src/app/automations/executions/page.tsx

"use client";

/**
 * Global executions (runs) list.
 *
 * The backend requires either `automation_id` or `project_id` to
 * bound the query. This page lets the user pick one automation
 * from a dropdown; the query runs only after a selection is made.
 * The default is the newest automation so a fresh visit is not
 * empty when automations exist.
 */

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  Activity,
  Loader2,
  ChevronRight,
  Filter,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import {
  useAutomations,
  useRuns,
} from "@/features/automation/api/hooks";
import type { RunListQuery } from "@/features/automation/api/client";
import { RunStatusBadge } from "@/features/automation/components/RunStatusBadge";
import {
  formatDateTime,
  formatRelativeTime,
  truncateId,
} from "@/features/automation/lib/format";

type StatusFilter = RunListQuery["status"];

export default function ExecutionsPage() {
  const { data: automationsData, isLoading: loadingAutomations } =
    useAutomations({ status: "all", include_deleted: false });

  const automations = automationsData?.items ?? [];

  const [selectedAutomationId, setSelectedAutomationId] = useState<string>("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");

  // Default to the first automation once the list arrives.
  useEffect(() => {
    if (!selectedAutomationId && automations.length > 0) {
      setSelectedAutomationId(automations[0].automation_id);
    }
  }, [automations, selectedAutomationId]);

  const query: RunListQuery = useMemo(
    () => ({
      automation_id: selectedAutomationId || undefined,
      status: statusFilter,
      limit: 100,
    }),
    [selectedAutomationId, statusFilter],
  );

  const { data: runsData, isLoading, error, refetch } = useRuns(query);

  const runs = runsData?.items ?? [];

  return (
    <div className="container mx-auto px-4 py-8 max-w-6xl">
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-2xl font-bold flex items-center gap-2">
            <Activity className="text-primary" size={22} />
            Executions
          </h1>
          <p className="text-muted-foreground text-sm mt-1">
            Every run of the selected automation, newest first.
          </p>
        </div>
      </div>

      {/* Selector */}
      <div className="flex items-center gap-3 mb-4 flex-wrap">
        <div className="flex items-center gap-2">
          <span className="text-xs text-muted-foreground">Automation:</span>
          <select
            value={selectedAutomationId}
            onChange={(e) => setSelectedAutomationId(e.target.value)}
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
            value={statusFilter ?? "all"}
            onChange={(e) => setStatusFilter(e.target.value as StatusFilter)}
            className="h-8 px-2 bg-background border border-border rounded-md text-sm"
          >
            <option value="all">All statuses</option>
            <option value="pending">Pending</option>
            <option value="running">Running</option>
            <option value="waiting_approval">Waiting approval</option>
            <option value="waiting_delay">Waiting delay</option>
            <option value="succeeded">Succeeded</option>
            <option value="failed">Failed</option>
            <option value="cancelled">Cancelled</option>
          </select>
        </div>
        <div className="ml-auto text-xs text-muted-foreground">
          {runs.length} run{runs.length === 1 ? "" : "s"}
        </div>
      </div>

      {!selectedAutomationId && !loadingAutomations && (
        <div className="text-center py-16 bg-muted/30 border border-border rounded-lg">
          <Activity
            size={40}
            className="mx-auto text-muted-foreground mb-3 opacity-50"
          />
          <h3 className="text-lg font-semibold mb-1">No automations yet</h3>
          <p className="text-sm text-muted-foreground mb-4 max-w-md mx-auto">
            Create an automation first, then its executions will appear here.
          </p>
          <Link href="/automations/new">
            <Button>New Automation</Button>
          </Link>
        </div>
      )}

      {isLoading && selectedAutomationId && (
        <div className="space-y-2">
          {Array.from({ length: 3 }).map((_, i) => (
            <Skeleton key={i} className="h-16 w-full" />
          ))}
        </div>
      )}

      {error && (
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">Failed to load runs.</strong>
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

      {!isLoading &&
        !error &&
        selectedAutomationId &&
        runs.length === 0 && (
          <div className="text-center py-16 bg-muted/30 border border-border rounded-lg">
            <Activity
              size={40}
              className="mx-auto text-muted-foreground mb-3 opacity-50"
            />
            <h3 className="text-lg font-semibold mb-1">No runs yet</h3>
            <p className="text-sm text-muted-foreground">
              Trigger this automation manually from its detail page, or
              wait for one of its triggers to fire.
            </p>
          </div>
        )}

      {!isLoading && !error && runs.length > 0 && (
        <div className="border border-border rounded-lg overflow-hidden">
          <table className="w-full text-sm">
            <thead className="bg-muted/40 text-xs uppercase tracking-wider text-muted-foreground">
              <tr>
                <th className="text-left px-3 py-2 font-medium">Run</th>
                <th className="text-left px-3 py-2 font-medium">Status</th>
                <th className="text-left px-3 py-2 font-medium">Trigger</th>
                <th className="text-left px-3 py-2 font-medium">Started</th>
                <th className="text-left px-3 py-2 font-medium">v</th>
                <th className="w-8"></th>
              </tr>
            </thead>
            <tbody>
              {runs.map((run) => (
                <tr
                  key={run.run_id}
                  className="border-t border-border hover:bg-muted/30 transition-colors"
                >
                  <td className="px-3 py-2 font-mono text-xs">
                    {truncateId(run.run_id, 8)}
                  </td>
                  <td className="px-3 py-2">
                    <RunStatusBadge status={run.status} />
                  </td>
                  <td className="px-3 py-2 text-xs text-muted-foreground">
                    {run.trigger_kind}
                  </td>
                  <td
                    className="px-3 py-2 text-xs text-muted-foreground"
                    title={formatDateTime(run.created_at)}
                  >
                    {formatRelativeTime(run.created_at)}
                  </td>
                  <td className="px-3 py-2 font-mono text-xs">
                    v{run.workflow_version}
                  </td>
                  <td className="px-1 py-2">
                    <Link
                      href={`/automations/${run.automation_id}/runs/${run.run_id}`}
                      className="inline-flex items-center justify-center p-1 rounded text-muted-foreground hover:text-foreground"
                      title="Open run"
                    >
                      <ChevronRight size={14} />
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

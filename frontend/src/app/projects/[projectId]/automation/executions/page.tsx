// frontend/src/app/projects/[projectId]/automation/executions/page.tsx

"use client";

/**
 * Project-scoped executions list.
 *
 * Runs filtered by `project_id`. Every run inherits the project
 * scope from its automation, so this view covers runs of BOTH:
 *   * project automations (created inside this project),
 *   * global automations that were triggered against this project
 *     (which the backend records as project-linked runs).
 *
 * The user can narrow by status and by a specific automation. The
 * automation filter is intentionally optional — with many automations
 * in a project, the default "All automations" view is often the
 * quickest way to spot what's happening.
 */

import { useMemo, useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import {
  Activity,
  ChevronRight,
  Filter,
  Play,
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

export default function ProjectExecutionsPage() {
  const params = useParams();
  const projectId = params.projectId as string;

  const [automationFilter, setAutomationFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");

  // Fetch the project's automations for the filter dropdown. Uses
  // the same hook as the main list; the response is shared via the
  // React Query cache so this adds no network cost.
  const { data: automationsData } = useAutomations({
    project_id: projectId,
    status: "all",
    include_deleted: false,
    limit: 100,
  });
  const automations = automationsData?.items ?? [];

  const query: RunListQuery = useMemo(
    () => ({
      project_id: projectId,
      automation_id: automationFilter || undefined,
      status: statusFilter,
      limit: 100,
    }),
    [projectId, automationFilter, statusFilter],
  );

  const { data, isLoading, error, refetch } = useRuns(query);
  const runs = data?.items ?? [];

  return (
    <div className="container mx-auto px-4 py-6 max-w-6xl">
      <div className="mb-6">
        <h1 className="text-xl font-bold flex items-center gap-2">
          <Activity className="text-primary" size={20} />
          Executions
        </h1>
        <p className="text-muted-foreground text-sm mt-1">
          Runs triggered within this project, newest first.
        </p>
      </div>

      <div className="flex items-center gap-2 mb-4 flex-wrap">
        <div className="flex items-center gap-2">
          <span className="text-xs text-muted-foreground">Automation:</span>
          <select
            value={automationFilter}
            onChange={(e) => setAutomationFilter(e.target.value)}
            className="h-8 px-2 bg-background border border-border rounded-md text-sm min-w-[180px]"
          >
            <option value="">All automations</option>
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

      {isLoading && (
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

      {!isLoading && !error && runs.length === 0 && (
        <div className="text-center py-16 bg-muted/30 border border-border rounded-lg">
          <Activity
            size={40}
            className="mx-auto text-muted-foreground mb-3 opacity-50"
          />
          <h3 className="text-lg font-semibold mb-1">No runs yet</h3>
          <p className="text-sm text-muted-foreground">
            Runs appear here once an automation in this project fires.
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

// frontend/src/features/automation/components/AutomationRunsList.tsx

"use client";

/**
 * Runs list scoped to one automation.
 *
 * Shows every execution of the automation with a manual "Trigger
 * run" button above. The Trigger flow opens a small inline form for
 * an optional idempotency key and input payload; both are optional
 * — sending `{}` produces a valid manual run.
 */

import { useState } from "react";
import Link from "next/link";
import {
  Activity,
  ChevronRight,
  Filter,
  Play,
  X,
  Loader2,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { showToast } from "@/components/ui/ToastNotification";
import {
  useCreateRun,
  useRuns,
} from "../api/hooks";
import type { RunListQuery } from "../api/client";
import { RunStatusBadge } from "./RunStatusBadge";
import {
  formatDateTime,
  formatRelativeTime,
  truncateId,
} from "../lib/format";

type StatusFilter = RunListQuery["status"];

interface Props {
  automationId: string;
}

export function AutomationRunsList({ automationId }: Props) {
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [showTrigger, setShowTrigger] = useState(false);
  const [inputPayload, setInputPayload] = useState("{}");
  const [payloadError, setPayloadError] = useState<string | null>(null);

  const { data, isLoading, error, refetch } = useRuns({
    automation_id: automationId,
    status: statusFilter,
    limit: 100,
  });

  const createRun = useCreateRun();
  const runs = data?.items ?? [];

  const handleTrigger = async () => {
    setPayloadError(null);

    let parsedPayload: Record<string, unknown> = {};
    try {
      const raw = inputPayload.trim();
      const parsed = raw ? JSON.parse(raw) : {};
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        parsedPayload = parsed as Record<string, unknown>;
      } else {
        setPayloadError("Payload must be a JSON object.");
        return;
      }
    } catch {
      setPayloadError("Invalid JSON. Fix the syntax and try again.");
      return;
    }

    try {
      await createRun.mutateAsync({
        automation_id: automationId,
        input_payload: parsedPayload,
      });
      showToast.success("Run triggered");
      setShowTrigger(false);
      setInputPayload("{}");
      refetch();
    } catch (err) {
      showToast.error(
        "Failed to trigger run",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  return (
    <div className="space-y-3">
      <div className="flex items-center gap-2 flex-wrap">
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
        <div className="ml-auto flex items-center gap-2">
          <span className="text-xs text-muted-foreground">
            {runs.length} run{runs.length === 1 ? "" : "s"}
          </span>
          <Button
            size="sm"
            onClick={() => setShowTrigger((v) => !v)}
            className="gap-1.5"
          >
            {showTrigger ? <X size={12} /> : <Play size={12} />}
            {showTrigger ? "Cancel" : "Trigger run"}
          </Button>
        </div>
      </div>

      {showTrigger && (
        <div className="border border-border rounded-md p-3 bg-card space-y-2">
          <div>
            <label className="block text-xs font-medium mb-1">
              Input payload (JSON, optional)
            </label>
            <textarea
              value={inputPayload}
              onChange={(e) => {
                setInputPayload(e.target.value);
                setPayloadError(null);
              }}
              rows={4}
              className="w-full px-2 py-1.5 bg-background border border-border rounded-md text-xs font-mono"
            />
            {payloadError && (
              <p className="text-xs text-destructive mt-1">{payloadError}</p>
            )}
          </div>
          <Button
            size="sm"
            onClick={handleTrigger}
            disabled={createRun.isPending}
            className="gap-1.5"
          >
            {createRun.isPending ? (
              <Loader2 size={12} className="animate-spin" />
            ) : (
              <Play size={12} />
            )}
            {createRun.isPending ? "Triggering…" : "Trigger now"}
          </Button>
        </div>
      )}

      {isLoading && (
        <div className="space-y-2">
          {Array.from({ length: 2 }).map((_, i) => (
            <Skeleton key={i} className="h-12 w-full" />
          ))}
        </div>
      )}

      {error && (
        <div className="p-3 bg-destructive/10 border border-destructive/30 rounded-md text-sm">
          <strong className="text-destructive">Failed to load runs.</strong>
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

      {!isLoading && !error && runs.length === 0 && (
        <div className="text-center py-12 bg-muted/30 border border-border rounded-lg">
          <Activity
            size={32}
            className="mx-auto text-muted-foreground mb-2 opacity-50"
          />
          <p className="text-sm font-medium mb-1">No runs yet</p>
          <p className="text-xs text-muted-foreground">
            Trigger manually above, or wait for a schedule / event to fire.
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

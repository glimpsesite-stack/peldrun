// frontend/src/app/automations/[id]/runs/[runId]/page.tsx

"use client";

/**
 * Run detail page.
 *
 * Read-only for now — the backend has no `GET /runs/{id}/steps`
 * endpoint, so per-step timings and inputs are not shown. What we
 * CAN show is the run's identity, status, timing, and payloads.
 *
 * The live status badge (`RunLiveStatus`) animates while the run is
 * active and stops on terminal states. Combined with the polling
 * configured on `useRun` in `hooks.ts`, the page updates itself
 * during execution without requiring a manual refresh.
 *
 * Cancellation is offered when the run's `allowed_transitions`
 * includes "cancelled".
 */

import { useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import {
  ArrowLeft,
  Ban,
  Clock,
  Cpu,
  Hash,
  GitBranch,
  AlertCircle,
  Play,
  ChevronDown,
  ChevronUp,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useConfirmModal } from "@/components/ui/ConfirmModal";
import { showToast } from "@/components/ui/ToastNotification";
import { useCancelRun, useRun } from "@/features/automation/api/hooks";
import { RunLiveStatus } from "@/features/automation/components/RunLiveStatus";
import {
  formatDateTime,
  formatRelativeTime,
  truncateId,
} from "@/features/automation/lib/format";

function safeJSONStringify(value: unknown): string {
  try {
    return JSON.stringify(value ?? {}, null, 2);
  } catch {
    return String(value);
  }
}

export default function RunDetailPage() {
  const params = useParams();
  const automationId = params.id as string;
  const runId = params.runId as string;

  const { data: run, isLoading, error, refetch } = useRun(runId);
  const cancel = useCancelRun();
  const { confirm, ConfirmDialog } = useConfirmModal();

  const [cancelReason, setCancelReason] = useState("Cancelled by operator");
  const [showInput, setShowInput] = useState(true);
  const [showOutput, setShowOutput] = useState(true);

  if (isLoading) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-4xl space-y-3">
        <Skeleton className="h-6 w-40" />
        <Skeleton className="h-10 w-full" />
        <Skeleton className="h-40 w-full" />
      </div>
    );
  }

  if (error || !run) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-4xl">
        <Link
          href={`/automations/${automationId}`}
          className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
        >
          <ArrowLeft size={12} /> Back to automation
        </Link>
        <div className="bg-destructive/10 border border-destructive/30 rounded-lg p-6 text-sm">
          <strong className="text-destructive">Failed to load run.</strong>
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

  const canCancel = (run.allowed_transitions ?? []).includes("cancelled");

  const handleCancel = async () => {
    const ok = await confirm({
      title: "Cancel this run?",
      description:
        "Cancellation is cooperative — the currently executing step " +
        "completes before the run stops.",
      confirmText: "Cancel run",
      cancelText: "Keep running",
      variant: "warning",
    });
    if (!ok) return;

    try {
      await cancel.mutateAsync({
        id: run.run_id,
        body: {
          reason: cancelReason.trim() || "Cancelled by operator",
          actor: "operator",
        },
      });
      showToast.success("Run cancelled", truncateId(run.run_id, 8));
    } catch (err) {
      showToast.error(
        "Failed to cancel",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const isTerminal =
    run.status === "succeeded" ||
    run.status === "failed" ||
    run.status === "cancelled";

  return (
    <div className="container mx-auto px-4 py-8 max-w-4xl">
      <Link
        href={`/automations/${automationId}`}
        className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
      >
        <ArrowLeft size={12} /> Back to automation
      </Link>

      <div className="flex items-start justify-between gap-3 mb-6 flex-wrap">
        <div>
          <div className="flex items-center gap-2 mb-1 flex-wrap">
            <Play size={18} className="text-primary shrink-0" />
            <h1 className="text-xl font-bold font-mono">
              {truncateId(run.run_id, 10)}
            </h1>
            <RunLiveStatus
              status={run.status}
              startedAt={run.created_at}
              endedAt={isTerminal ? run.updated_at : null}
            />
          </div>
          <p className="text-sm text-muted-foreground">
            Started {formatRelativeTime(run.created_at)}
          </p>
        </div>
        {canCancel && (
          <div className="flex items-center gap-2">
            <input
              type="text"
              value={cancelReason}
              onChange={(e) => setCancelReason(e.target.value)}
              className="h-8 px-2 bg-background border border-border rounded-md text-xs w-56"
              placeholder="Reason (optional)"
            />
            <Button
              size="sm"
              variant="ghost"
              onClick={handleCancel}
              disabled={cancel.isPending}
              className="text-destructive hover:text-destructive gap-1.5"
            >
              <Ban size={13} /> Cancel
            </Button>
          </div>
        )}
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-3 mb-6">
        <Info icon={<Hash size={13} />} label="Run ID">
          <span className="font-mono text-xs break-all">{run.run_id}</span>
        </Info>
        <Info icon={<GitBranch size={13} />} label="Workflow version">
          <span className="font-mono">v{run.workflow_version}</span>
        </Info>
        <Info icon={<Cpu size={13} />} label="Trigger">
          <span>{run.trigger_kind}</span>
        </Info>
        <Info icon={<Clock size={13} />} label="Created">
          <span title={formatDateTime(run.created_at)}>
            {formatDateTime(run.created_at)}
          </span>
        </Info>
        <Info icon={<Clock size={13} />} label="Updated">
          <span title={formatDateTime(run.updated_at)}>
            {formatRelativeTime(run.updated_at)}
          </span>
        </Info>
        {run.scheduled_for && (
          <Info icon={<Clock size={13} />} label="Scheduled for">
            <span>{formatDateTime(run.scheduled_for)}</span>
          </Info>
        )}
      </div>

      {run.error && (
        <div className="mb-4 p-3 bg-destructive/10 border border-destructive/30 rounded-md">
          <div className="flex items-center gap-2 text-sm font-medium text-destructive mb-1">
            <AlertCircle size={14} />
            Run failed
          </div>
          <pre className="text-xs text-muted-foreground overflow-x-auto whitespace-pre-wrap break-words">
            {safeJSONStringify(run.error)}
          </pre>
        </div>
      )}

      {/* Input payload */}
      <section className="mb-4 border border-border rounded-lg bg-card">
        <button
          type="button"
          onClick={() => setShowInput((v) => !v)}
          className="w-full flex items-center justify-between px-3 py-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground hover:text-foreground"
        >
          <span>Input payload</span>
          {showInput ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
        </button>
        {showInput && (
          <pre className="px-3 pb-3 text-xs overflow-x-auto max-h-96">
            {safeJSONStringify(run.input_payload)}
          </pre>
        )}
      </section>

      {/* Output payload */}
      <section className="border border-border rounded-lg bg-card">
        <button
          type="button"
          onClick={() => setShowOutput((v) => !v)}
          className="w-full flex items-center justify-between px-3 py-2 text-xs font-semibold uppercase tracking-wider text-muted-foreground hover:text-foreground"
        >
          <span>Output payload</span>
          {showOutput ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
        </button>
        {showOutput && (
          <pre className="px-3 pb-3 text-xs overflow-x-auto max-h-96">
            {run.output_payload
              ? safeJSONStringify(run.output_payload)
              : "— (no output yet)"}
          </pre>
        )}
      </section>

      <ConfirmDialog />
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

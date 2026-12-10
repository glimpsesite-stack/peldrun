// frontend/src/app/projects/[projectId]/automation/cases/[caseId]/page.tsx

"use client";

/**
 * Case detail page.
 *
 * Shows the case header (subject, status, contact, assignment),
 * the full message timeline, and a composer for drafts / replies.
 * Escalation, status transitions, and linked-task creation live
 * inline as small action buttons in the header.
 */

import { useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import {
  ArrowLeft,
  LifeBuoy,
  Clock,
  User,
  ShieldAlert,
  CheckCircle2,
  Plus,
  Bot,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { showToast } from "@/components/ui/ToastNotification";
import {
  useCase,
  useEscalateCase,
  useSetCaseStatus,
  useCreateCaseTask,
  useHandbackCase,
} from "@/features/automation/api/hooks";
import { CaseTimeline } from "@/features/automation/components/CaseTimeline";
import { ReplyComposer } from "@/features/automation/components/ReplyComposer";
import {
  formatDateTime,
  formatRelativeTime,
  truncateId,
} from "@/features/automation/lib/format";
import type { StatusRequest } from "@/features/automation/types";

type StatusTarget = StatusRequest["target_status"];

const STATUS_VARIANTS: Record<
  string,
  "success" | "warning" | "danger" | "neutral" | "running"
> = {
  open: "running",
  waiting_customer: "warning",
  waiting_human: "warning",
  waiting_approval: "warning",
  resolved: "success",
  closed: "neutral",
};

export default function CaseDetailPage() {
  const params = useParams();
  const projectId = params.projectId as string;
  const caseId = params.caseId as string;

  const { data, isLoading, error, refetch } = useCase(caseId);
  const escalate = useEscalateCase();
  const setStatus = useSetCaseStatus();
  const createTask = useCreateCaseTask();
  const handback = useHandbackCase();

  const [taskOpen, setTaskOpen] = useState(false);
  const [taskTitle, setTaskTitle] = useState("");
  const [escalateOpen, setEscalateOpen] = useState(false);
  const [escalateReason, setEscalateReason] = useState("");

  if (isLoading) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-3xl space-y-3">
        <Skeleton className="h-6 w-40" />
        <Skeleton className="h-20 w-full" />
        <Skeleton className="h-40 w-full" />
      </div>
    );
  }

  if (error || !data) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-3xl">
        <Link
          href={`/projects/${projectId}/automation/cases`}
          className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
        >
          <ArrowLeft size={12} /> Back to cases
        </Link>
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">Failed to load case.</strong>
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

  const c = data.case;
  const allowedStatuses = new Set(c.allowed_transitions ?? []);

  const handleStatusChange = async (target: StatusTarget) => {
    try {
      await setStatus.mutateAsync({
        id: caseId,
        body: { target_status: target, actor: "operator", reason: null },
      });
      showToast.success("Status updated", target);
    } catch (err) {
      showToast.error(
        "Failed to update status",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleEscalate = async () => {
    if (!escalateReason.trim()) {
      showToast.warning("Reason required", "Explain why you are escalating.");
      return;
    }
    try {
      await escalate.mutateAsync({
        id: caseId,
        body: { reason: escalateReason.trim(), actor: "operator" },
      });
      showToast.success("Escalated", "Case moved to waiting_human.");
      setEscalateOpen(false);
      setEscalateReason("");
    } catch (err) {
      showToast.error(
        "Failed to escalate",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleCreateTask = async () => {
    if (!taskTitle.trim()) return;
    try {
      const result = await createTask.mutateAsync({
        id: caseId,
        body: {
          title: taskTitle.trim(),
          actor: "operator",
          priority: "medium",
        },
      });
      showToast.success("Task created", result.task_id.slice(0, 8));
      setTaskOpen(false);
      setTaskTitle("");
    } catch (err) {
      showToast.error(
        "Failed to create task",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleHandback = async () => {
    try {
      await handback.mutateAsync({
        id: caseId,
        body: { actor: "operator" },
      });
      showToast.success(
        "Case returned to AI",
        "The bot will answer the next inbound message.",
      );
    } catch (err) {
      showToast.error(
        "Failed to hand back",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  return (
    <div className="container mx-auto px-4 py-8 max-w-3xl">
      <Link
        href={`/projects/${projectId}/automation/cases`}
        className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
      >
        <ArrowLeft size={12} /> Back to cases
      </Link>

      {/* Header */}
      <div className="mb-6">
        <div className="flex items-start justify-between gap-3 flex-wrap">
          <div className="flex-1 min-w-0">
            <div className="flex items-center gap-2 mb-1 flex-wrap">
              <LifeBuoy size={18} className="text-primary shrink-0" />
              <h1 className="text-xl font-bold truncate">
                {(c as any).display_subject ?? c.subject ?? "(no subject)"}
              </h1>
              <Badge variant={STATUS_VARIANTS[c.status] ?? "neutral"}>
                {c.status}
              </Badge>
              <Badge variant="neutral">{c.priority}</Badge>
              {(c as any).connection_channel_kind && (
                <Badge variant="neutral">
                  via {(c as any).connection_channel_kind}
                  {(c as any).connection_name
                    ? ` · ${(c as any).connection_name}`
                    : ""}
                </Badge>
              )}
              {(c as any).handling_mode === "human" ? (
                <Badge variant="warning">Human handling</Badge>
              ) : (
                <Badge variant="neutral">Bot handling</Badge>
              )}
            </div>
            {((c as any).contact_display_name ||
              (c as any).contact_identities?.length > 0) && (
              <div className="text-xs text-muted-foreground mt-1 mb-1">
                {(c as any).contact_display_name && (
                  <span className="font-medium text-foreground mr-2">
                    {(c as any).contact_display_name}
                  </span>
                )}
                {((c as any).contact_identities ?? []).map((id: any, idx: number) => (
                  <span
                    key={`${id.kind}-${id.value}-${idx}`}
                    className="font-mono mr-2"
                  >
                    {id.kind}:{id.value}
                  </span>
                ))}
              </div>
            )}
            <div className="text-xs text-muted-foreground flex items-center gap-3 flex-wrap">
              <span className="font-mono">{truncateId(c.case_id, 10)}</span>
              <span className="flex items-center gap-1">
                <Clock size={10} />
                <span title={formatDateTime(c.created_at)}>
                  opened {formatRelativeTime(c.created_at)}
                </span>
              </span>
              {c.assigned_to && (
                <span className="flex items-center gap-1">
                  <User size={10} />
                  {c.assigned_to}
                </span>
              )}
              {(c as any).handling_mode === "human" &&
                (c as any).sla_expires_at && (
                  <span className="flex items-center gap-1 text-amber-600">
                    <Bot size={10} />
                    AI resumes{" "}
                    {formatDateTime((c as any).sla_expires_at)}
                  </span>
                )}
            </div>
          </div>
        </div>

        {/* Action strip */}
        <div className="flex items-center gap-1 flex-wrap mt-3 pt-3 border-t border-border">
          {(c as any).handling_mode === "human" && (
            <Button
              size="sm"
              variant="ghost"
              onClick={handleHandback}
              disabled={handback.isPending}
              className="gap-1.5 text-blue-600 hover:text-blue-600"
            >
              <Bot size={12} />
              Return to AI
            </Button>
          )}
          {c.status !== "waiting_human" && (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setEscalateOpen(!escalateOpen)}
              className="gap-1.5 text-amber-600 hover:text-amber-600"
            >
              <ShieldAlert size={12} />
              Escalate
            </Button>
          )}
          {c.status !== "resolved" && allowedStatuses.has("resolved") && (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => handleStatusChange("resolved")}
              disabled={setStatus.isPending}
              className="gap-1.5 text-emerald-600 hover:text-emerald-600"
            >
              <CheckCircle2 size={12} />
              Resolve
            </Button>
          )}
          <Button
            size="sm"
            variant="ghost"
            onClick={() => setTaskOpen(!taskOpen)}
            className="gap-1.5"
          >
            <Plus size={12} />
            Create task
          </Button>
        </div>

        {escalateOpen && (
          <div className="mt-2 p-3 border border-amber-500/30 bg-amber-500/5 rounded-md space-y-2">
            <label className="block text-xs font-medium">
              Escalation reason *
            </label>
            <input
              type="text"
              value={escalateReason}
              onChange={(e) => setEscalateReason(e.target.value)}
              placeholder="e.g. Policy dispute requiring manager review"
              className="w-full px-2 py-1.5 bg-background border border-border rounded-md text-sm"
            />
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                onClick={handleEscalate}
                disabled={escalate.isPending}
              >
                Confirm escalation
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={() => setEscalateOpen(false)}
              >
                Cancel
              </Button>
            </div>
          </div>
        )}

        {taskOpen && (
          <div className="mt-2 p-3 border border-border bg-muted/30 rounded-md space-y-2">
            <label className="block text-xs font-medium">Task title *</label>
            <input
              type="text"
              value={taskTitle}
              onChange={(e) => setTaskTitle(e.target.value)}
              placeholder="e.g. Follow up with shipping team"
              className="w-full px-2 py-1.5 bg-background border border-border rounded-md text-sm"
            />
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                onClick={handleCreateTask}
                disabled={createTask.isPending}
              >
                Create task
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={() => setTaskOpen(false)}
              >
                Cancel
              </Button>
            </div>
          </div>
        )}
      </div>

      {/* Timeline */}
      <section className="mb-4">
        <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider mb-2">
          Timeline
        </h2>
        <CaseTimeline caseId={caseId} />
      </section>

      {/* Composer */}
      <ReplyComposer caseId={caseId} caseStatus={c.status} />
    </div>
  );
}

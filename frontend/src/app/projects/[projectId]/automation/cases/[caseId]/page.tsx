// frontend/src/app/projects/[projectId]/automation/cases/[caseId]/page.tsx

"use client";

import { useState, useRef, useEffect } from "react";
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
  ChevronDown,
  MessageSquare,
  Activity,
} from "lucide-react";
import { motion, AnimatePresence } from "motion/react";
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

const STATUS_VARIANTS: Record<string, "success" | "warning" | "danger" | "neutral" | "running"> = {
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

  // UI State
  const [taskOpen, setTaskOpen] = useState(false);
  const [taskTitle, setTaskTitle] = useState("");
  const [escalateOpen, setEscalateOpen] = useState(false);
  const [escalateReason, setEscalateReason] = useState("");

  // Scroll State
  const scrollRef = useRef<HTMLDivElement>(null);
  const [showScrollButton, setShowScrollButton] = useState(false);

  // Auto-scroll to bottom on initial load
  useEffect(() => {
    if (data && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [data]);

  const handleScroll = () => {
    if (!scrollRef.current) return;
    const { scrollTop, scrollHeight, clientHeight } = scrollRef.current;
    // Show button if scrolled up more than 200px from bottom
    const isScrolledUp = scrollHeight - scrollTop - clientHeight > 200;
    setShowScrollButton(isScrolledUp);
  };

  const scrollToBottom = () => {
    if (scrollRef.current) {
      scrollRef.current.scrollTo({
        top: scrollRef.current.scrollHeight,
        behavior: "smooth",
      });
    }
  };

  if (isLoading) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-6xl space-y-3 h-screen flex flex-col">
        <Skeleton className="h-10 w-40" />
        <div className="flex-1 flex gap-4">
          <Skeleton className="h-full flex-1" />
          <Skeleton className="h-full w-80" />
        </div>
      </div>
    );
  }

  if (error || !data) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-3xl">
        <Link href={`/projects/${projectId}/automation/cases`} className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4">
          <ArrowLeft size={12} /> Back to cases
        </Link>
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">Failed to load case.</strong>
          <p className="text-muted-foreground mt-1">
            {error instanceof Error ? error.message : "Not found"}
          </p>
          <Button size="sm" variant="outline" onClick={() => refetch()} className="mt-2">
            Retry
          </Button>
        </div>
      </div>
    );
  }

  const c = data.case;
  const allowedStatuses = new Set(c.allowed_transitions ?? []);

  // Handlers (kept exactly as original)
  const handleStatusChange = async (target: StatusTarget) => {
    try {
      await setStatus.mutateAsync({ id: caseId, body: { target_status: target, actor: "operator", reason: null } });
      showToast.success("Status updated", target);
    } catch (err) {
      showToast.error("Failed to update status", err instanceof Error ? err.message : "Unknown error");
    }
  };

  const handleEscalate = async () => {
    if (!escalateReason.trim()) {
      showToast.warning("Reason required", "Explain why you are escalating.");
      return;
    }
    try {
      await escalate.mutateAsync({ id: caseId, body: { reason: escalateReason.trim(), actor: "operator" } });
      showToast.success("Escalated", "Case moved to waiting_human.");
      setEscalateOpen(false);
      setEscalateReason("");
    } catch (err) {
      showToast.error("Failed to escalate", err instanceof Error ? err.message : "Unknown error");
    }
  };

  const handleCreateTask = async () => {
    if (!taskTitle.trim()) return;
    try {
      const result = await createTask.mutateAsync({ id: caseId, body: { title: taskTitle.trim(), actor: "operator", priority: "medium" } });
      showToast.success("Task created", result.task_id.slice(0, 8));
      setTaskOpen(false);
      setTaskTitle("");
    } catch (err) {
      showToast.error("Failed to create task", err instanceof Error ? err.message : "Unknown error");
    }
  };

  const handleHandback = async () => {
    try {
      await handback.mutateAsync({ id: caseId, body: { actor: "operator" } });
      showToast.success("Case returned to AI", "The bot will answer the next inbound message.");
    } catch (err) {
      showToast.error("Failed to hand back", err instanceof Error ? err.message : "Unknown error");
    }
  };

  return (
    <div className="flex flex-col h-[calc(100vh-60px)] overflow-hidden bg-background">

      {/* Top Navigation (Fixed) */}
      <div className="shrink-0 px-4 py-2 border-b border-border bg-card flex items-center justify-between">
        <Link href={`/projects/${projectId}/automation/cases`} className="text-xs font-medium text-muted-foreground hover:text-foreground inline-flex items-center gap-1">
          <ArrowLeft size={14} /> Back to cases
        </Link>
        <div className="flex items-center gap-2">
          <LifeBuoy size={16} className="text-primary" />
          <span className="text-sm font-bold truncate max-w-[300px]">
            {(c as any).display_subject ?? c.subject ?? "(no subject)"}
          </span>
          <Badge variant={STATUS_VARIANTS[c.status] ?? "neutral"}>{c.status}</Badge>
        </div>
        <div className="text-xs text-muted-foreground font-mono">{truncateId(c.case_id, 8)}</div>
      </div>

      {/* Main Content Area */}
      <div className="flex-1 flex min-h-0">

        {/* Left Column: Chat Area */}
        <div className="flex-1 flex flex-col min-w-0  border-r border-border relative bg-muted/10">

          {/* Scrollable Timeline */}
          <div
            ref={scrollRef}
            onScroll={handleScroll}
            className="flex-1 overflow-y-auto"
          >
            <div className="max-w-7xl mx-auto w-full">
              <CaseTimeline caseId={caseId} />
            </div>
          </div>

          {/* Scroll to Bottom Button */}
          <AnimatePresence>
            {showScrollButton && (
              <motion.button
                initial={{ opacity: 0, y: 10 }}
                animate={{ opacity: 1, y: 0 }}
                exit={{ opacity: 0, y: 10 }}
                onClick={scrollToBottom}
                className="absolute bottom-24 right-6 p-2 bg-primary text-primary-foreground rounded-full shadow-lg hover:bg-primary/90 z-10"
                title="Scroll to latest"
              >
                <ChevronDown size={20} />
              </motion.button>
            )}
          </AnimatePresence>

          {/* Fixed Composer */}
          <div className="shrink-0 p-3 bg-card border-t border-border shadow-[0_-4px_6px_-1px_rgba(0,0,0,0.05)]">
            <div className="max-w-7xl mx-auto w-full">
              <ReplyComposer caseId={caseId} caseStatus={c.status} />
            </div>
          </div>
        </div>

        {/* Right Column: Sidebar (Info & Actions) */}
        <aside className="w-80 shrink-0 bg-card overflow-y-auto hidden lg:flex flex-col">

          {/* Contact Info */}
          <div className="p-4 border-b border-border">
            <h3 className="text-xs font-semibold text-muted-foreground uppercase tracking-wider mb-3">Customer Details</h3>
            <div className="flex items-center gap-3 mb-3">
              <div className="w-10 h-10 rounded-full bg-primary/10 flex items-center justify-center text-primary">
                <User size={20} />
              </div>
              <div>
                <div className="font-semibold text-sm">{(c as any).contact_display_name || "Unknown Contact"}</div>
                {((c as any).contact_identities ?? []).map((id: any, idx: number) => (
                  <div key={idx} className="text-xs text-muted-foreground font-mono">{id.kind}: {id.value}</div>
                ))}
              </div>
            </div>
          </div>

          {/* Case Metadata */}
          <div className="p-4 border-b border-border space-y-3">
            <h3 className="text-xs font-semibold text-muted-foreground uppercase tracking-wider">Case Info</h3>
            <div className="flex items-center justify-between text-sm">
              <span className="text-muted-foreground flex items-center gap-1"><Activity size={12}/> Priority</span>
              <Badge variant="neutral">{c.priority}</Badge>
            </div>
            <div className="flex items-center justify-between text-sm">
              <span className="text-muted-foreground flex items-center gap-1"><Clock size={12}/> Opened</span>
              <span title={formatDateTime(c.created_at)}>{formatRelativeTime(c.created_at)}</span>
            </div>
            {(c as any).handling_mode === "human" && (c as any).sla_expires_at && (
              <div className="flex items-center justify-between text-sm text-amber-600 bg-amber-500/10 p-2 rounded-md">
                <span className="flex items-center gap-1"><Bot size={12}/> AI Resumes</span>
                <span className="font-medium text-xs">{formatDateTime((c as any).sla_expires_at)}</span>
              </div>
            )}
          </div>

          {/* Actions */}
          <div className="p-4 space-y-2 flex-1">
            <h3 className="text-xs font-semibold text-muted-foreground uppercase tracking-wider mb-2">Actions</h3>

            {(c as any).handling_mode === "human" && (
              <Button size="sm" variant="outline" onClick={handleHandback} disabled={handback.isPending} className="w-full justify-start gap-2 text-blue-600 border-blue-200 hover:bg-blue-50">
                <Bot size={14} /> Return to AI
              </Button>
            )}

            {c.status !== "waiting_human" && (
              <Button size="sm" variant="outline" onClick={() => setEscalateOpen(!escalateOpen)} className="w-full justify-start gap-2 text-amber-600 border-amber-200 hover:bg-amber-50">
                <ShieldAlert size={14} /> Escalate Case
              </Button>
            )}

            {c.status !== "resolved" && allowedStatuses.has("resolved") && (
              <Button size="sm" variant="outline" onClick={() => handleStatusChange("resolved")} disabled={setStatus.isPending} className="w-full justify-start gap-2 text-emerald-600 border-emerald-200 hover:bg-emerald-50">
                <CheckCircle2 size={14} /> Resolve Case
              </Button>
            )}

            <Button size="sm" variant="outline" onClick={() => setTaskOpen(!taskOpen)} className="w-full justify-start gap-2">
              <Plus size={14} /> Create Task
            </Button>

            {/* Inline Forms for Sidebar */}
            {escalateOpen && (
              <div className="mt-2 p-3 border border-amber-500/30 bg-amber-500/5 rounded-md space-y-2">
                <input
                  type="text"
                  value={escalateReason}
                  onChange={(e) => setEscalateReason(e.target.value)}
                  placeholder="Escalation reason *"
                  className="w-full px-2 py-1.5 bg-background border border-border rounded-md text-xs"
                />
                <div className="flex items-center gap-2">
                  <Button size="sm" onClick={handleEscalate} disabled={escalate.isPending} className="flex-1">Confirm</Button>
                  <Button size="sm" variant="ghost" onClick={() => setEscalateOpen(false)}>Cancel</Button>
                </div>
              </div>
            )}

            {taskOpen && (
              <div className="mt-2 p-3 border border-border bg-muted/30 rounded-md space-y-2">
                <input
                  type="text"
                  value={taskTitle}
                  onChange={(e) => setTaskTitle(e.target.value)}
                  placeholder="Task title *"
                  className="w-full px-2 py-1.5 bg-background border border-border rounded-md text-xs"
                />
                <div className="flex items-center gap-2">
                  <Button size="sm" onClick={handleCreateTask} disabled={createTask.isPending} className="flex-1">Create</Button>
                  <Button size="sm" variant="ghost" onClick={() => setTaskOpen(false)}>Cancel</Button>
                </div>
              </div>
            )}
          </div>
        </aside>
      </div>
    </div>
  );
}

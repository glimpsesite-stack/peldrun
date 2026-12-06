// frontend/src/app/automations/approvals/page.tsx

"use client";

/**
 * Approvals queue.
 *
 * Every approval card links to the automation that owns the run, to
 * the run itself, and (when `action_ref` points at a known UI
 * resource) to that resource. This lets an operator trace an
 * approval end-to-end without copy-pasting ids.
 *
 * The default view shows `status=pending` — only actionable items.
 * Switching to `approved` / `denied` / `expired` surfaces historical
 * decisions.
 *
 * On approve/deny, the mutation invalidates the approvals queue AND
 * the runs cache (`useDecideApproval` in `hooks.ts`), so the run's
 * status updates on the linked detail page automatically.
 */

import { useState } from "react";
import Link from "next/link";
import {
  ShieldCheck,
  CheckCircle2,
  XCircle,
  ChevronDown,
  ChevronUp,
  ExternalLink,
  Bot,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { showToast } from "@/components/ui/ToastNotification";
import {
  useApprovals,
  useDecideApproval,
} from "@/features/automation/api/hooks";
import type { ApprovalListQuery } from "@/features/automation/api/client";
import {
  formatDateTime,
  formatRelativeTime,
  truncateId,
} from "@/features/automation/lib/format";
import type { Approval } from "@/features/automation/types";

type StatusFilter = ApprovalListQuery["status"];

const VARIANT: Record<string, "success" | "warning" | "danger" | "neutral"> = {
  pending: "warning",
  approved: "success",
  denied: "danger",
  expired: "neutral",
};

export default function ApprovalsPage() {
  const [status, setStatus] = useState<StatusFilter>("pending");
  const { data, isLoading, error, refetch } = useApprovals({
    status,
    limit: 100,
  });
  const decide = useDecideApproval();

  const items = data?.items ?? [];

  const handle = async (id: string, approved: boolean) => {
    try {
      await decide.mutateAsync({
        id,
        body: { approved, decided_by: "operator", reason: null },
      });
      showToast.success(approved ? "Approved" : "Denied", id.slice(0, 8));
    } catch (err) {
      showToast.error(
        "Failed",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  return (
    <div className="container mx-auto px-4 py-8 max-w-5xl">
      <div className="mb-6">
        <h1 className="text-2xl font-bold flex items-center gap-2">
          <ShieldCheck className="text-primary" size={22} />
          Approvals
        </h1>
        <p className="text-muted-foreground text-sm mt-1">
          Runs waiting for a human decision. Approving resumes the run;
          denying fails it.
        </p>
      </div>

      <div className="flex items-center gap-2 mb-4">
        <select
          value={status}
          onChange={(e) => setStatus(e.target.value as StatusFilter)}
          className="h-8 px-2 bg-background border border-border rounded-md text-sm"
        >
          <option value="pending">Pending</option>
          <option value="approved">Approved</option>
          <option value="denied">Denied</option>
          <option value="expired">Expired</option>
          <option value="all">All</option>
        </select>
        <div className="ml-auto text-xs text-muted-foreground">
          {items.length} item{items.length === 1 ? "" : "s"}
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
          <strong className="text-destructive">Failed to load approvals.</strong>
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
          <ShieldCheck
            size={40}
            className="mx-auto text-muted-foreground mb-3 opacity-50"
          />
          <h3 className="text-lg font-semibold mb-1">No approvals</h3>
          <p className="text-sm text-muted-foreground">
            Approvals appear here when a run reaches an approval step.
          </p>
        </div>
      )}

      {!isLoading && !error && items.length > 0 && (
        <div className="space-y-2">
          {items.map((a) => (
            <ApprovalCard
              key={a.approval_id}
              approval={a}
              deciding={decide.isPending}
              onApprove={() => handle(a.approval_id, true)}
              onDeny={() => handle(a.approval_id, false)}
            />
          ))}
        </div>
      )}
    </div>
  );
}

function ApprovalCard({
  approval,
  deciding,
  onApprove,
  onDeny,
}: {
  approval: Approval;
  deciding: boolean;
  onApprove: () => void;
  onDeny: () => void;
}) {
  const [showPayload, setShowPayload] = useState(false);
  const isPending = approval.status === "pending";
  const hasPayload =
    approval.payload && Object.keys(approval.payload).length > 0;

  const expiresAt = new Date(approval.expires_at).getTime();
  const now = Date.now();
  const expiresSoon = isPending && expiresAt - now < 3600_000;
  const expired = isPending && expiresAt < now;

  return (
    <div className="border border-border rounded-lg p-3 bg-card">
      <div className="flex items-start gap-3">
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 mb-1 flex-wrap">
            <Badge variant={VARIANT[approval.status] ?? "neutral"}>
              {approval.status}
            </Badge>
            <span className="text-xs font-mono text-muted-foreground">
              {truncateId(approval.approval_id)}
            </span>
            <span className="text-xs text-muted-foreground">
              action: <span className="font-mono">{approval.action_type}</span>
            </span>
            {approval.action_ref && (
              <span className="text-xs text-muted-foreground">
                ref:{" "}
                <span className="font-mono">{approval.action_ref}</span>
              </span>
            )}
          </div>

          <div className="text-xs text-muted-foreground space-y-1">
            <div className="flex items-center gap-2 flex-wrap">
              <Bot size={10} />
              <Link
                href={`/automations/${approval.automation_id}`}
                className="hover:underline hover:text-foreground inline-flex items-center gap-0.5"
              >
                automation <span className="font-mono">{truncateId(approval.automation_id)}</span>
                <ExternalLink size={9} />
              </Link>
              <span className="text-muted-foreground/40">·</span>
              <Link
                href={`/automations/${approval.automation_id}/runs/${approval.run_id}`}
                className="hover:underline hover:text-foreground inline-flex items-center gap-0.5"
              >
                run <span className="font-mono">{truncateId(approval.run_id)}</span>
                <ExternalLink size={9} />
              </Link>
            </div>
            <div>
              Requested {formatRelativeTime(approval.requested_at)} ·
              Expires{" "}
              <span
                className={
                  expired
                    ? "text-destructive font-medium"
                    : expiresSoon
                      ? "text-amber-600 dark:text-amber-400 font-medium"
                      : ""
                }
                title={formatDateTime(approval.expires_at)}
              >
                {formatRelativeTime(approval.expires_at)}
              </span>
            </div>
            {approval.reason && (
              <div className="italic">"{approval.reason}"</div>
            )}
          </div>

          {hasPayload && (
            <div className="mt-2">
              <button
                type="button"
                onClick={() => setShowPayload((v) => !v)}
                className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1"
              >
                {showPayload ? (
                  <ChevronUp size={11} />
                ) : (
                  <ChevronDown size={11} />
                )}
                {showPayload ? "Hide" : "Show"} payload
              </button>
              {showPayload && (
                <pre className="mt-1 p-2 bg-muted/30 rounded text-[10px] overflow-x-auto max-h-60">
                  {JSON.stringify(approval.payload, null, 2)}
                </pre>
              )}
            </div>
          )}
        </div>

        <div className="shrink-0">
          {isPending && !expired && (
            <div className="flex items-center gap-1">
              <Button
                size="sm"
                variant="outline"
                onClick={onDeny}
                disabled={deciding}
                className="gap-1.5 text-destructive hover:text-destructive"
              >
                <XCircle size={12} /> Deny
              </Button>
              <Button
                size="sm"
                onClick={onApprove}
                disabled={deciding}
                className="gap-1.5"
              >
                <CheckCircle2 size={12} /> Approve
              </Button>
            </div>
          )}
          {!isPending && approval.decided_by && (
            <div className="text-right text-xs text-muted-foreground">
              <div>
                by <span className="font-mono">{approval.decided_by}</span>
              </div>
              {approval.decided_at && (
                <div
                  title={formatDateTime(approval.decided_at)}
                  className="text-[10px]"
                >
                  {formatRelativeTime(approval.decided_at)}
                </div>
              )}
            </div>
          )}
          {isPending && expired && (
            <span className="text-[10px] text-destructive font-medium">
              Expired
            </span>
          )}
        </div>
      </div>
    </div>
  );
}

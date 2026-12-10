// frontend/src/app/projects/[projectId]/automation/cases/page.tsx

"use client";

/**
 * Project-scoped support cases.
 *
 * Shows every case that belongs to the current project, filtered
 * by status. The detail view lives at
 * `/projects/[projectId]/automation/cases/[caseId]`.
 */

import { useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import { LifeBuoy, ChevronRight, Filter } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { useCases } from "@/features/automation/api/hooks";
import { EmptyState } from "@/features/automation/components/EmptyState";
import type { CaseListQuery } from "@/features/automation/api/client";
import {
  formatRelativeTime,
  truncateId,
} from "@/features/automation/lib/format";

type StatusFilter = CaseListQuery["status"];

const VARIANT: Record<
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

export default function ProjectCasesPage() {
  const params = useParams();
  const projectId = params.projectId as string;

  const [status, setStatus] = useState<StatusFilter>("all");
  const [channel, setChannel] = useState<string>("");
  const [search, setSearch] = useState<string>("");

  const query: any = {
    project_id: projectId,
    status,
    limit: 100,
    ...(channel ? { channel } : {}),
    ...(search.trim() ? { q: search.trim() } : {}),
  };

  const { data, isLoading, error, refetch } = useCases(query);

  const items = data?.items ?? [];

  return (
    <div className="container mx-auto px-4 py-8 max-w-5xl">
      <div className="mb-6">
        <h1 className="text-2xl font-bold flex items-center gap-2">
          <LifeBuoy className="text-primary" size={22} />
          Support Cases
        </h1>
        <p className="text-muted-foreground text-sm mt-1">
          Customer conversations handled by this project&apos;s automations.
        </p>
      </div>

      <div className="flex items-center gap-2 mb-4 flex-wrap">
        <Filter size={12} className="text-muted-foreground" />
        <select
          value={status}
          onChange={(e) => setStatus(e.target.value as StatusFilter)}
          className="h-8 px-2 bg-background border border-border rounded-md text-sm"
        >
          <option value="all">All statuses</option>
          <option value="open">Open</option>
          <option value="waiting_customer">Waiting customer</option>
          <option value="waiting_human">Waiting human</option>
          <option value="waiting_approval">Waiting approval</option>
          <option value="resolved">Resolved</option>
          <option value="closed">Closed</option>
        </select>
        <select
          value={channel}
          onChange={(e) => setChannel(e.target.value)}
          className="h-8 px-2 bg-background border border-border rounded-md text-sm"
        >
          <option value="">All channels</option>
          <option value="telegram">Telegram</option>
          <option value="email">Email</option>
          <option value="max">MAX</option>
        </select>
        <input
          type="text"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search contact name or ID…"
          className="h-8 px-2 bg-background border border-border rounded-md text-sm flex-1 min-w-[180px]"
        />
        <div className="ml-auto text-xs text-muted-foreground">
          {items.length} case{items.length === 1 ? "" : "s"}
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
          <strong className="text-destructive">Failed to load cases.</strong>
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
        <EmptyState
          icon={LifeBuoy}
          title="No cases yet"
          description={
            <>
              Cases appear here when an automation&apos;s inbound pipeline
              matches a message to a support thread.
            </>
          }
        />
      )}

      {!isLoading && !error && items.length > 0 && (
        <div className="border border-border rounded-lg divide-y divide-border">
          {items.map((c) => (
            <Link
              key={c.case_id}
              href={`/projects/${projectId}/automation/cases/${c.case_id}`}
              className="flex items-center gap-3 px-3 py-2.5 hover:bg-muted/30 transition-colors"
            >
              <div className="flex-1 min-w-0">
                <div className="flex items-center gap-2 mb-0.5 flex-wrap">
                  <span className="font-medium text-sm truncate">
                    {(c as any).display_subject ?? c.subject ?? "(no subject)"}
                  </span>
                  <Badge variant={VARIANT[c.status] ?? "neutral"}>
                    {c.status}
                  </Badge>
                  <Badge variant="neutral">{c.priority}</Badge>
                  {(c as any).connection_channel_kind && (
                    <Badge variant="neutral">
                      {(c as any).connection_channel_kind}
                    </Badge>
                  )}
                </div>
                <div className="text-xs text-muted-foreground space-x-3">
                  <span className="font-mono">
                    {truncateId(c.case_id, 8)}
                  </span>
                  {(c as any).contact_display_name && (
                    <span className="font-medium text-foreground">
                      {(c as any).contact_display_name}
                    </span>
                  )}
                  {(c as any).contact_identities?.length > 0 && (
                    <span className="font-mono">
                      {(c as any).contact_identities[0].value}
                    </span>
                  )}
                  <span>
                    updated {formatRelativeTime(c.updated_at)}
                  </span>
                  {c.assigned_to && <span>→ {c.assigned_to}</span>}
                </div>
              </div>
              <ChevronRight
                size={14}
                className="text-muted-foreground shrink-0"
              />
            </Link>
          ))}
        </div>
      )}
    </div>
  );
}

// frontend/src/features/automation/components/AutomationsPageShell.tsx

"use client";

/**
 * Shared shell for both the global and project-scoped automations
 * list pages.
 *
 * The only behavioral difference between the two contexts is the
 * `projectId` prop:
 *
 *   * undefined -> show global automations only (backend behaviour:
 *     omitting `project_id` restricts the query to global rows).
 *   * string    -> show automations belonging to that project only.
 *
 * The "New automation" button routes to `/automations/new` in both
 * cases. The new-automation form reads `?project_id=` from the URL
 * to pre-select `scope_type=project`, so we never duplicate the form
 * for the two contexts.
 */

import { useState } from "react";
import Link from "next/link";
import { Plus, Bot, Filter } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useConfirmModal } from "@/components/ui/ConfirmModal";
import { showToast } from "@/components/ui/ToastNotification";
import {
  useAutomations,
  useTransitionAutomation,
} from "../api/hooks";
import type { AutomationListQuery } from "../api/client";
import { AutomationCard } from "./AutomationCard";
import { EmptyState } from "./EmptyState";
import type { Automation } from "../types";

type StatusFilter = "enabled" | "paused" | "disabled" | "all";

interface Props {
  projectId?: string;
  title?: string;
  description?: string;
}

export function AutomationsPageShell({
  projectId,
  title = "Automations",
  description = "Create, monitor, and control your automations.",
}: Props) {
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");

  const query: AutomationListQuery = {
    status: statusFilter,
    include_deleted: false,
    ...(projectId ? { project_id: projectId } : {}),
  };

  const { data, isLoading, error, refetch } = useAutomations(query);

  const pause = useTransitionAutomation("pause");
  const resume = useTransitionAutomation("resume");
  const enable = useTransitionAutomation("enable");
  const disable = useTransitionAutomation("disable");

  const { confirm, ConfirmDialog } = useConfirmModal();

  const mutationBusy =
    pause.isPending ||
    resume.isPending ||
    enable.isPending ||
    disable.isPending;

  const handleTransition = async (
    action: "pause" | "resume" | "enable" | "disable",
    automation: Automation,
  ) => {
    if (action === "disable") {
      const ok = await confirm({
        title: "Disable automation?",
        description:
          `"${automation.name}" will stop accepting new runs. ` +
          "Existing runs are not affected.",
        confirmText: "Disable",
        variant: "warning",
      });
      if (!ok) return;
    }

    const mutation =
      action === "pause"
        ? pause
        : action === "resume"
          ? resume
          : action === "enable"
            ? enable
            : disable;

    try {
      await mutation.mutateAsync({
        id: automation.automation_id,
        body: { expected_revision: automation.revision },
      });
      showToast.success(`Automation ${action}d`, automation.name);
    } catch (err) {
      showToast.error(
        `Failed to ${action}`,
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const newHref = projectId
    ? `/automations/new?project_id=${encodeURIComponent(projectId)}`
    : `/automations/new`;

  const items = data?.items ?? [];

  return (
    <div className="container mx-auto px-4 py-8 max-w-7xl">
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-2xl font-bold flex items-center gap-2">
            <Bot className="text-primary" size={24} />
            {title}
          </h1>
          <p className="text-muted-foreground text-sm mt-1">{description}</p>
        </div>
        <Link href={newHref}>
          <Button className="gap-2">
            <Plus size={16} />
            New Automation
          </Button>
        </Link>
      </div>

      <div className="flex items-center gap-3 mb-4">
        <div className="flex items-center gap-2">
          <Filter size={14} className="text-muted-foreground" />
          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value as StatusFilter)}
            className="h-8 px-2 bg-background border border-border rounded-md text-sm"
          >
            <option value="all">All statuses</option>
            <option value="enabled">Enabled</option>
            <option value="paused">Paused</option>
            <option value="disabled">Disabled</option>
          </select>
        </div>
        <div className="ml-auto text-xs text-muted-foreground">
          {items.length} automation{items.length === 1 ? "" : "s"}
        </div>
      </div>

      {isLoading && (
        <div className="space-y-3">
          {Array.from({ length: 3 }).map((_, i) => (
            <Skeleton key={i} className="h-28 w-full" />
          ))}
        </div>
      )}

      {error && (
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">Failed to load automations.</strong>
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
          icon={Bot}
          title="No automations yet"
          description={
            projectId
              ? "This project has no automations yet. Create one to respond to events, schedules, or manual runs."
              : "Create your first global automation to trigger workflows from events, schedules, or manual runs."
          }
          action={
            <Link href={newHref}>
              <Button className="gap-2">
                <Plus size={16} /> Create First Automation
              </Button>
            </Link>
          }
        />
      )}

      {!isLoading && !error && items.length > 0 && (
        <div className="space-y-3">
          {items.map((a) => (
            <AutomationCard
              key={a.automation_id}
              automation={a}
              context={projectId ? "project" : "global"}
              onPause={() => handleTransition("pause", a)}
              onResume={() => handleTransition("resume", a)}
              onEnable={() => handleTransition("enable", a)}
              onDisable={() => handleTransition("disable", a)}
              actionsDisabled={mutationBusy}
            />
          ))}
        </div>
      )}

      <ConfirmDialog />
    </div>
  );
}

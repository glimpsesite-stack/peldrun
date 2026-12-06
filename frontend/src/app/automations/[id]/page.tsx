// frontend/src/app/automations/[id]/page.tsx

"use client";

/**
 * Automation detail page with three tabs:
 *
 *   Overview  — identity, model, scope, actions (existing).
 *   Runs      — this automation's execution history with a manual
 *               trigger button.
 *   Schedules — this automation's schedules with pause/resume.
 *
 * Tabs are rendered client-side; there is no route change when the
 * user switches between Overview and Runs. This is deliberate: the
 * three views share the same automation identity and mounting a
 * fresh page for each would drop the fetched automation record,
 * forcing three redundant `GET /automations/{id}` calls per visit.
 *
 * Runs and Schedules are delegated to dedicated components
 * (`AutomationRunsList` / `AutomationSchedulesList`) so the detail
 * page itself stays readable and the list views can be reused
 * elsewhere later.
 */

import { useState } from "react";
import { useParams, useRouter } from "next/navigation";
import Link from "next/link";
import {
  ArrowLeft,
  Bot,
  Edit,
  Globe,
  FolderKanban,
  Clock,
  Cpu,
  Hash,
  GitBranch,
  Trash2,
  Activity,
  CalendarClock,
  Info,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useConfirmModal } from "@/components/ui/ConfirmModal";
import { showToast } from "@/components/ui/ToastNotification";
import {
  useAutomation,
  useDeleteAutomation,
  useTransitionAutomation,
} from "@/features/automation/api/hooks";
import { AutomationStatusBadge } from "@/features/automation/components/AutomationStatusBadge";
import { AutomationActions } from "@/features/automation/components/AutomationActions";
import { AutomationRunsList } from "@/features/automation/components/AutomationRunsList";
import { AutomationSchedulesList } from "@/features/automation/components/AutomationSchedulesList";
import {
  formatDateTime,
  formatRelativeTime,
  truncateId,
} from "@/features/automation/lib/format";

type Tab = "overview" | "runs" | "schedules";

const TABS: Array<{
  id: Tab;
  label: string;
  icon: React.ComponentType<{ size?: number }>;
}> = [
  { id: "overview", label: "Overview", icon: Info },
  { id: "runs", label: "Runs", icon: Activity },
  { id: "schedules", label: "Schedules", icon: CalendarClock },
];

export default function AutomationDetailPage() {
  const params = useParams();
  const router = useRouter();
  const automationId = params.id as string;

  const { data: automation, isLoading, error, refetch } =
    useAutomation(automationId);

  const pause = useTransitionAutomation("pause");
  const resume = useTransitionAutomation("resume");
  const enable = useTransitionAutomation("enable");
  const disable = useTransitionAutomation("disable");
  const del = useDeleteAutomation();

  const { confirm, ConfirmDialog } = useConfirmModal();
  const [tab, setTab] = useState<Tab>("overview");

  const mutationBusy =
    pause.isPending ||
    resume.isPending ||
    enable.isPending ||
    disable.isPending ||
    del.isPending;

  if (isLoading) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-4xl">
        <Skeleton className="h-6 w-32 mb-4" />
        <Skeleton className="h-10 w-full mb-3" />
        <Skeleton className="h-32 w-full" />
      </div>
    );
  }

  if (error || !automation) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-4xl">
        <Link
          href="/automations"
          className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
        >
          <ArrowLeft size={12} /> Back to Automations
        </Link>
        <div className="bg-destructive/10 border border-destructive/30 rounded-lg p-6 text-sm">
          <strong className="text-destructive">
            Failed to load automation.
          </strong>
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

  const handleTransition = async (
    action: "pause" | "resume" | "enable" | "disable",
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

  const handleDelete = async () => {
    const ok = await confirm({
      title: "Delete automation?",
      description:
        `"${automation.name}" will be soft-deleted. Historical runs ` +
        "and events remain queryable.",
      confirmText: "Delete",
      variant: "danger",
    });
    if (!ok) return;

    try {
      await del.mutateAsync({
        id: automation.automation_id,
        expectedRevision: automation.revision,
      });
      showToast.success("Automation deleted", automation.name);
      router.push("/automations");
    } catch (err) {
      showToast.error(
        "Failed to delete",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const isProject = automation.scope_type === "project";

  return (
    <div className="container mx-auto px-4 py-8 max-w-4xl">
      <Link
        href={
          isProject && automation.project_id
            ? `/projects/${automation.project_id}/automation`
            : "/automations"
        }
        className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
      >
        <ArrowLeft size={12} /> Back to{" "}
        {isProject ? "project automations" : "Automations"}
      </Link>

      {/* Header */}
      <div className="flex items-start justify-between gap-4 mb-6">
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 mb-1">
            <Bot size={20} className="text-primary shrink-0" />
            <h1 className="text-2xl font-bold truncate">{automation.name}</h1>
            <AutomationStatusBadge status={automation.status} />
          </div>
          {automation.description && (
            <p className="text-sm text-muted-foreground">
              {automation.description}
            </p>
          )}
        </div>
        <div className="flex items-center gap-2 shrink-0">
          <Link href={`/automations/${automation.automation_id}/edit`}>
            <Button size="sm" variant="outline" className="gap-1.5">
              <Edit size={13} /> Edit
            </Button>
          </Link>
          <Button
            size="sm"
            variant="ghost"
            onClick={handleDelete}
            disabled={mutationBusy}
            className="text-destructive hover:text-destructive gap-1.5"
          >
            <Trash2 size={13} /> Delete
          </Button>
        </div>
      </div>

      {/* Actions strip */}
      <div className="border border-border rounded-lg p-3 mb-4 flex items-center justify-between bg-muted/30">
        <div className="text-xs text-muted-foreground">
          Actions available from current status
        </div>
        <AutomationActions
          automation={automation}
          onPause={() => handleTransition("pause")}
          onResume={() => handleTransition("resume")}
          onEnable={() => handleTransition("enable")}
          onDisable={() => handleTransition("disable")}
          disabled={mutationBusy}
        />
      </div>

      {/* Tabs */}
      <nav className="border-b border-border mb-4 flex items-center gap-0.5">
        {TABS.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            type="button"
            onClick={() => setTab(id)}
            className={`flex items-center gap-1.5 px-3 py-2 text-sm border-b-2 transition-colors ${
              tab === id
                ? "border-primary text-foreground font-medium"
                : "border-transparent text-muted-foreground hover:text-foreground"
            }`}
          >
            <Icon size={13} />
            <span>{label}</span>
          </button>
        ))}
      </nav>

      {/* Tab content */}
      {tab === "overview" && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <InfoCard
            icon={<Hash size={13} />}
            label="Automation ID"
            value={
              <span className="font-mono text-xs">
                {truncateId(automation.automation_id, 12)}
              </span>
            }
          />
          <InfoCard
            icon={<GitBranch size={13} />}
            label="Revision"
            value={<span className="font-mono">{automation.revision}</span>}
          />
          <InfoCard
            icon={isProject ? <FolderKanban size={13} /> : <Globe size={13} />}
            label="Scope"
            value={
              isProject ? (
                <Link
                  href={`/projects/${automation.project_id}/automation`}
                  className="hover:underline"
                >
                  Project {truncateId(automation.project_id, 10)}
                </Link>
              ) : (
                "Global"
              )
            }
          />
          <InfoCard
            icon={<Cpu size={13} />}
            label="Model"
            value={
              <span className="font-mono text-xs">
                {automation.model.provider_id} / {automation.model.model_id}
              </span>
            }
          />
          <InfoCard
            icon={<GitBranch size={13} />}
            label="Workflow version"
            value={
              <span className="font-mono">v{automation.workflow_version}</span>
            }
          />
          <InfoCard
            icon={<Clock size={13} />}
            label="Updated"
            value={
              <span title={formatDateTime(automation.updated_at)}>
                {formatRelativeTime(automation.updated_at)}
              </span>
            }
          />
        </div>
      )}

      {tab === "runs" && (
        <AutomationRunsList automationId={automation.automation_id} />
      )}

      {tab === "schedules" && (
        <AutomationSchedulesList automationId={automation.automation_id} />
      )}

      <ConfirmDialog />
    </div>
  );
}

function InfoCard({
  icon,
  label,
  value,
}: {
  icon: React.ReactNode;
  label: string;
  value: React.ReactNode;
}) {
  return (
    <div className="border border-border rounded-md p-3 bg-card">
      <div className="flex items-center gap-1.5 text-xs text-muted-foreground mb-1">
        {icon}
        <span>{label}</span>
      </div>
      <div className="text-sm">{value}</div>
    </div>
  );
}

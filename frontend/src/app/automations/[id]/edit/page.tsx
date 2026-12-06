// frontend/src/app/automations/[id]/edit/page.tsx

"use client";

/**
 * Edit-automation page.
 *
 * Two stacked editors:
 *   1. Identity/metadata form (AutomationForm in `edit` mode) — name,
 *      description, model. Scope and project stay locked.
 *   2. Workflow editor — the ordered list of steps the automation
 *      executes.
 *
 * Each section has its own save button; they hit different
 * endpoints (`PATCH /automations/{id}` and
 * `POST /workflows/by-automation/{id}`) and invalidate different
 * query keys. Keeping them separate avoids a mega-form that has to
 * track which fields changed.
 */

import { useParams, useRouter } from "next/navigation";
import Link from "next/link";
import { ArrowLeft, Bot, Workflow, Trash2 } from "lucide-react";
import { Skeleton } from "@/components/ui/skeleton";
import { Button } from "@/components/ui/button";
import { showToast } from "@/components/ui/ToastNotification";
import { useConfirmModal } from "@/components/ui/ConfirmModal";
import {
  useAutomation,
  useDeleteAutomation,
  useUpdateAutomation,
} from "@/features/automation/api/hooks";
import {
  AutomationForm,
  type AutomationFormValues,
} from "@/features/automation/components/AutomationForm";
import { WorkflowEditor } from "@/features/automation/components/WorkflowEditor";
import type { UpdateAutomationRequest } from "@/features/automation/types";

export default function EditAutomationPage() {
  const params = useParams();
  const router = useRouter();
  const automationId = params.id as string;

  const { data: automation, isLoading, error } = useAutomation(automationId);
  const updateMutation = useUpdateAutomation();
  const deleteMutation = useDeleteAutomation();
  const { confirm, ConfirmDialog } = useConfirmModal();

  if (isLoading) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-4xl space-y-3">
        <Skeleton className="h-6 w-40" />
        <Skeleton className="h-10 w-full" />
        <Skeleton className="h-64 w-full" />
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
          <strong className="text-destructive">Failed to load automation.</strong>
          <p className="text-muted-foreground mt-1">
            {error instanceof Error ? error.message : "Not found"}
          </p>
        </div>
      </div>
    );
  }

  const handleDelete = async () => {
    const ok = await confirm({
      title: "Delete automation?",
      description:
        `"${automation.name}" will be soft-deleted. Historical runs ` +
        "and events remain queryable, but the automation will stop " +
        "accepting new runs.",
      confirmText: "Delete",
      variant: "danger",
    });
    if (!ok) return;
    try {
      await deleteMutation.mutateAsync({
        id: automationId,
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

  const handleSubmit = async (values: AutomationFormValues) => {
    // Scope and project are locked in edit mode; the backend rejects
    // attempts to change them anyway. Send only the mutable fields.
    const body: UpdateAutomationRequest = {
      expected_revision: automation.revision,
      name: values.name,
      description: values.description || null,
      triggers: values.triggers,
      context_config: values.context_config,
      policies: values.policies,
      budgets: values.budgets,
      concurrency: values.concurrency,
      failure_policy: values.failure_policy,
      retention_policy: values.retention_policy,
      provider_id: values.provider_id,
      model_id: values.model_id,
      connection_id: values.connection_id,
    };

    await updateMutation.mutateAsync({ id: automationId, body });
    showToast.success("Automation updated", values.name);
  };

  return (
    <div className="container mx-auto px-4 py-8 max-w-4xl space-y-8">
      <Link
        href={`/automations/${automationId}`}
        className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1"
      >
        <ArrowLeft size={12} /> Back to automation
      </Link>

      {/* Section 1: Metadata */}
      <section>
        <div className="flex items-start justify-between gap-3 mb-4">
          <div className="flex-1 min-w-0">
            <h1 className="text-2xl font-bold flex items-center gap-2">
              <Bot className="text-primary" size={22} />
              {automation.name}
            </h1>
            <p className="text-sm text-muted-foreground">
              Edit metadata, model, and triggers. Use the workflow editor
              below to change what the automation actually does.
            </p>
          </div>
          <Button
            variant="ghost"
            size="sm"
            onClick={handleDelete}
            disabled={deleteMutation.isPending}
            className="text-destructive hover:text-destructive gap-1.5 shrink-0"
          >
            <Trash2 size={13} />
            {deleteMutation.isPending ? "Deleting…" : "Delete"}
          </Button>
        </div>

        <div className="bg-card border border-border rounded-lg p-6">
          <AutomationForm
            mode="edit"
            initialValues={{
              name: automation.name,
              description: automation.description ?? "",
              scope_type: automation.scope_type as "global" | "project",
              project_id: automation.project_id,
              workflow_version: automation.workflow_version,
              provider_id: automation.model.provider_id,
              model_id: automation.model.model_id,
              connection_id: automation.model.connection_id ?? null,
              triggers: automation.triggers,
              context_config: automation.context_config,
              policies: automation.policies,
              budgets: automation.budgets,
              concurrency: automation.concurrency,
              failure_policy: automation.failure_policy,
              retention_policy: automation.retention_policy,
            }}
            submitting={updateMutation.isPending}
            onSubmit={handleSubmit}
            onCancel={() => router.push(`/automations/${automationId}`)}
          />
        </div>
      </section>

      {/* Section 2: Workflow */}
      <section>
        <div className="mb-4">
          <h2 className="text-xl font-bold flex items-center gap-2">
            <Workflow className="text-primary" size={20} />
            Workflow
          </h2>
          <p className="text-sm text-muted-foreground">
            Each save creates a new immutable version. Runs pin to the
            version that was active when they started.
          </p>
        </div>

        <div className="bg-card border border-border rounded-lg p-4">
          <WorkflowEditor automationId={automationId} />
        </div>
      </section>

      <ConfirmDialog />
    </div>
  );
}

// frontend/src/app/automations/new/page.tsx

"use client";

/**
 * Create-automation page.
 *
 * Reads an optional `?project_id=` from the URL so the
 * "New Automation" button on the project automation tab opens this
 * same form pre-scoped to that project.
 *
 * Uses `useSearchParams()` (not `window.location.search` inside a
 * `useEffect`) so `project_id` is available on the VERY FIRST
 * render. The earlier effect-based approach returned `null` on the
 * first render, causing `AutomationForm` to lock its state into
 * `scope_type = "global"` before the query parameter arrived — the
 * bug that made project automations appear in the global list.
 *
 * `useSearchParams` requires a `Suspense` boundary per Next.js 15.
 * The fallback is a lightweight skeleton; in practice it is never
 * seen because the page is tiny and the query is resolved
 * synchronously on the client.
 */

import { Suspense } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import { ArrowLeft, Bot } from "lucide-react";
import { Skeleton } from "@/components/ui/skeleton";
import { showToast } from "@/components/ui/ToastNotification";
import { useCreateAutomation } from "@/features/automation/api/hooks";
import {
  AutomationForm,
  type AutomationFormValues,
} from "@/features/automation/components/AutomationForm";
import type { CreateAutomationRequest } from "@/features/automation/types";

function NewAutomationSkeleton() {
  return (
    <div className="container mx-auto px-4 py-8 max-w-3xl space-y-3">
      <Skeleton className="h-6 w-40" />
      <Skeleton className="h-32 w-full" />
      <Skeleton className="h-40 w-full" />
    </div>
  );
}

function NewAutomationContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const createMutation = useCreateAutomation();

  // Synchronous on first render — no flash, no null default.
  const prefillProjectId = searchParams.get("project_id");

  const handleSubmit = async (values: AutomationFormValues) => {
    const body: CreateAutomationRequest = {
      name: values.name,
      description: values.description || null,
      scope_type: values.scope_type,
      project_id: values.project_id,
      workflow_version: values.workflow_version,
      provider_id: values.provider_id,
      model_id: values.model_id,
      connection_id: values.connection_id,
      triggers: values.triggers,
      context_config: values.context_config,
      policies: values.policies,
      budgets: values.budgets,
      concurrency: values.concurrency,
      failure_policy: values.failure_policy,
      retention_policy: values.retention_policy,
    };

    const created = await createMutation.mutateAsync(body);

    // Verify the backend honoured the scope we sent. A mismatch here
    // means the backend is ignoring either `scope_type` or
    // `project_id` — surface it rather than silently landing on a
    // detail page that contradicts what the user asked for.
    if (
      values.scope_type === "project" &&
      created.scope_type !== "project"
    ) {
      showToast.warning(
        "Automation created as global",
        "The backend did not apply the project scope. Edit it manually " +
          "or contact support.",
      );
    } else {
      showToast.success("Automation created", created.name);
    }

    router.push(`/automations/${created.automation_id}/edit`);
  };

  return (
    <div className="container mx-auto px-4 py-8 max-w-3xl">
      <Link
        href={
          prefillProjectId
            ? `/projects/${prefillProjectId}/automation`
            : "/automations"
        }
        className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
      >
        <ArrowLeft size={12} /> Back to{" "}
        {prefillProjectId ? "project automations" : "automations"}
      </Link>

      <div className="mb-6">
        <h1 className="text-2xl font-bold flex items-center gap-2">
          <Bot className="text-primary" size={24} />
          New Automation
        </h1>
        <p className="text-muted-foreground text-sm mt-1">
          Configure the identity, scope, model, and triggers. You will
          define the workflow steps on the next screen.
        </p>
      </div>

      <div className="bg-card border border-border rounded-lg p-6">
        <AutomationForm
          mode="create"
          defaultProjectId={prefillProjectId}
          submitting={createMutation.isPending}
          onSubmit={handleSubmit}
          onCancel={() =>
            router.push(
              prefillProjectId
                ? `/projects/${prefillProjectId}/automation`
                : "/automations",
            )
          }
        />
      </div>
    </div>
  );
}

export default function NewAutomationPage() {
  return (
    <Suspense fallback={<NewAutomationSkeleton />}>
      <NewAutomationContent />
    </Suspense>
  );
}

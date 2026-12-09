// frontend/src/features/automation/components/WorkflowEditor.tsx

"use client";

/**
 * Structured workflow editor.
 *
 * Deliberately a list, not a graph. Each step is independent; the
 * ordering is preserved for readability but does not affect
 * execution (the backend follows `next_on_*` links). This keeps the
 * editor usable without a drag-and-drop library and gives the user
 * a clear, editable text representation of the workflow.
 *
 * Validation flow
 * ---------------
 * "Validate" runs `POST /workflows/by-automation/{id}/validate`
 * before any save. Findings are shown inline; the user can fix
 * them without losing the draft. "Save" itself also validates on
 * the server — we surface any errors that slip through.
 */

import { useState, useEffect } from "react";
import { AlertCircle, CheckCircle2, Plus, Save, RotateCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { showToast } from "@/components/ui/ToastNotification";
import {
  useCreateWorkflow,
  useValidateWorkflow,
  useWorkflow,
} from "../api/hooks";
import {
  WorkflowStepEditor,
  emptyStep,
  type EditableStep,
  type StepType,
} from "./WorkflowStepEditor";
import type {
  StepResponse,
  ValidateWorkflowResult,
  WorkflowVersion,
} from "../types";

interface Props {
  automationId: string;
}

const STARTER_STEPS: StepType[] = ["trigger", "ai_task", "end"];

function coerceSteps(
  raw: StepResponse[] | undefined,
): EditableStep[] {
  if (!raw || raw.length === 0) {
    return STARTER_STEPS.map((type, index) => ({
      id: type === "trigger" ? "start" : type === "end" ? "end" : `step_${index}`,
      type,
      inputs: {},
      settings: {},
      output_schema: null,
      next_on_success: null,
      next_on_failure: null,
      branches: {},
      retry: null,
      timeout_seconds: 60,
      permission: null,
    }));
  }
  return raw.map((s) => ({
    id: s.id,
    type: s.type as StepType,
    inputs: s.inputs ?? {},
    settings: s.settings ?? {},
    output_schema: s.output_schema,
    next_on_success: s.next_on_success,
    next_on_failure: s.next_on_failure,
    branches: s.branches ?? {},
    retry: s.retry,
    timeout_seconds: s.timeout_seconds,
    permission: s.permission,
  }));
}

function toPayload(steps: EditableStep[]): Record<string, unknown>[] {
  return steps.map((s) => ({
    id: s.id,
    type: s.type,
    inputs: s.inputs,
    settings: s.settings,
    output_schema: s.output_schema,
    next_on_success: s.next_on_success,
    next_on_failure: s.next_on_failure,
    branches: s.branches,
    retry: s.retry,
    timeout_seconds: s.timeout_seconds,
    permission: s.permission,
  }));
}

export function WorkflowEditor({ automationId }: Props) {
  const { data: workflow, isLoading, error } = useWorkflow(automationId);
  const validateMutation = useValidateWorkflow();
  const createMutation = useCreateWorkflow();

  const [steps, setSteps] = useState<EditableStep[] | null>(null);
  const [validation, setValidation] = useState<ValidateWorkflowResult | null>(
    null,
  );

  // Reset local state if automationId changes (e.g., navigating between automations)
  useEffect(() => {
    setSteps(null);
    setValidation(null);
  }, [automationId]);

  // Properly initialize the state only after data is successfully fetched
  useEffect(() => {
    if (automationId && !isLoading && !error && steps === null) {
      setSteps(coerceSteps(workflow?.version?.steps));
    }
  }, [automationId, isLoading, error, workflow, steps]);

  const currentSteps = steps ?? [];

  const existingIds = new Set(currentSteps.map((s) => s.id));

  const updateStep = (index: number, next: EditableStep) => {
    const copy = currentSteps.slice();
    copy[index] = next;
    setSteps(copy);
    setValidation(null);
  };

  const removeStep = (index: number) => {
    setSteps(currentSteps.filter((_, i) => i !== index));
    setValidation(null);
  };

  const moveStep = (index: number, direction: "up" | "down") => {
    const target = direction === "up" ? index - 1 : index + 1;
    if (target < 0 || target >= currentSteps.length) return;
    const copy = currentSteps.slice();
    [copy[index], copy[target]] = [copy[target], copy[index]];
    setSteps(copy);
    setValidation(null);
  };

  const addStep = (type: StepType) => {
    const step = emptyStep(type, existingIds);
    setSteps([...currentSteps, step]);
    setValidation(null);
  };

  const handleValidate = async () => {
    setValidation(null);
    try {
      const result = await validateMutation.mutateAsync({
        automationId,
        body: {
          steps: toPayload(currentSteps) as unknown as StepResponse[],
          actor: "operator",
        },
      });
      setValidation(result);
      if (result.valid) {
        showToast.success("Workflow valid", "No errors found.");
      } else {
        showToast.warning(
          "Workflow has errors",
          `${result.findings.length} finding(s) need attention.`,
        );
      }
    } catch (err) {
      showToast.error(
        "Validation failed",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleSave = async () => {
    try {
      const result = await createMutation.mutateAsync({
        automationId,
        body: {
          steps: toPayload(currentSteps) as unknown as StepResponse[],
          actor: "operator",
        },
      });
      showToast.success(
        "Workflow saved",
        `Version ${result.version.version} is now active.`,
      );
      setValidation(null);
    } catch (err) {
      showToast.error(
        "Failed to save",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  // Show skeleton if loading, OR if steps haven't been initialized yet
  if (isLoading || (steps === null && !error)) {
    return (
      <div className="space-y-2">
        {[0, 1, 2].map((i) => (
          <div key={i} className="h-24 bg-muted rounded-md animate-pulse" />
        ))}
      </div>
    );
  }

  if (error) {
    return (
      <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-md text-sm">
        <strong className="text-destructive">Failed to load workflow.</strong>
        <p className="text-muted-foreground mt-1">
          {error instanceof Error ? error.message : "Unknown error"}
        </p>
      </div>
    );
  }

  const currentVersion: WorkflowVersion | undefined = workflow?.version;

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-2 border border-border rounded-md p-3 bg-muted/30">
        <div className="text-xs text-muted-foreground">
          {currentVersion ? (
            <>
              Active version{" "}
              <span className="font-mono font-medium text-foreground">
                v{currentVersion.version}
              </span>
              {" · "}created by{" "}
              <span className="font-mono">{currentVersion.created_by}</span>
            </>
          ) : (
            "No saved workflow yet — define the first version below."
          )}
        </div>
        <div className="flex items-center gap-2">
          <Button
            size="sm"
            variant="outline"
            onClick={handleValidate}
            disabled={validateMutation.isPending || currentSteps.length === 0}
            className="gap-1.5"
          >
            <RotateCw
              size={12}
              className={validateMutation.isPending ? "animate-spin" : ""}
            />
            Validate
          </Button>
          <Button
            size="sm"
            onClick={handleSave}
            disabled={createMutation.isPending || currentSteps.length === 0}
            className="gap-1.5"
          >
            <Save size={12} />
            {createMutation.isPending ? "Saving…" : "Save new version"}
          </Button>
        </div>
      </div>

      {validation && (
        <ValidationPanel result={validation} />
      )}

      <div className="space-y-2">
        {currentSteps.map((step, index) => (
          <WorkflowStepEditor
            key={`${step.id}-${index}`}
            step={step}
            index={index}
            total={currentSteps.length}
            existingIds={existingIds}
            onChange={(next) => updateStep(index, next)}
            onRemove={() => removeStep(index)}
            onMoveUp={() => moveStep(index, "up")}
            onMoveDown={() => moveStep(index, "down")}
          />
        ))}
      </div>

      <div className="flex items-center gap-1 flex-wrap pt-1 border-t border-border">
        <span className="text-xs text-muted-foreground mr-1">Add step:</span>
        {(
          [
            "trigger",
            "ai_task",
            "action",
            "condition",
            "transform",
            "delay",
            "approval",
            "parallel",
            "merge",
            "loop",
            "end",
          ] as StepType[]
        ).map((type) => (
          <Button
            key={type}
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => addStep(type)}
          >
            <Plus size={11} className="mr-1" />
            {type}
          </Button>
        ))}
      </div>
    </div>
  );
}

function ValidationPanel({ result }: { result: ValidateWorkflowResult }) {
  if (result.valid && result.findings.length === 0) {
    return (
      <div className="flex items-center gap-2 p-3 bg-emerald-500/10 border border-emerald-500/25 rounded-md text-sm">
        <CheckCircle2 size={15} className="text-emerald-500 shrink-0" />
        <span>Workflow is valid.</span>
      </div>
    );
  }

  return (
    <div className="p-3 bg-destructive/10 border border-destructive/30 rounded-md text-sm space-y-1.5">
      <div className="flex items-center gap-2 font-medium text-destructive">
        <AlertCircle size={15} className="shrink-0" />
        <span>
          {result.valid
            ? `${result.findings.length} warning(s)`
            : `${result.findings.length} error(s)`}
        </span>
      </div>
      <ul className="space-y-1 pl-5 list-disc text-xs">
        {result.findings.map((f, i) => {
          const obj = f as Record<string, unknown>;
          const message =
            typeof obj.message === "string"
              ? obj.message
              : typeof obj.code === "string"
                ? obj.code
                : JSON.stringify(obj);
          const path = typeof obj.path === "string" ? obj.path : null;
          return (
            <li key={i}>
              {path && (
                <span className="font-mono text-muted-foreground mr-1">
                  [{path}]
                </span>
              )}
              {message}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

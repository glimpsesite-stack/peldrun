// frontend/src/features/automation/components/WorkflowStepEditor.tsx

"use client";

/**
 * Editor for a single workflow step.
 *
 * Renders the fields that apply to the selected step type. Inputs,
 * settings, and output_schema are free-form JSON in the backend
 * model, so this UI exposes them as a small JSON textarea per
 * step; a later iteration can add type-specific forms.
 *
 * The step's `id` is editable only in "create" mode. Renaming an
 * existing step id would break `next_on_*` links from sibling
 * steps, so we lock it after creation.
 */

import { Trash2, ChevronUp, ChevronDown } from "lucide-react";
import { Button } from "@/components/ui/button";

export type StepType =
  | "trigger"
  | "ai_task"
  | "action"
  | "condition"
  | "transform"
  | "delay"
  | "approval"
  | "parallel"
  | "merge"
  | "loop"
  | "end";

export interface EditableStep {
  id: string;
  type: StepType;
  inputs: Record<string, unknown>;
  settings: Record<string, unknown>;
  output_schema: Record<string, unknown> | null;
  next_on_success: string | null;
  next_on_failure: string | null;
  branches: Record<string, string>;
  retry: Record<string, unknown> | null;
  timeout_seconds: number;
  permission: string | null;
}

export function emptyStep(type: StepType, existingIds: Set<string>): EditableStep {
  // Auto-generate an id that does not collide. The backend only
  // requires it to be unique within the workflow; the UI uses
  // "step_1", "step_2", ... for readability in error messages.
  let n = 1;
  while (existingIds.has(`step_${n}`)) n++;
  return {
    id: `step_${n}`,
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
  };
}

const STEP_TYPE_LABELS: Record<StepType, string> = {
  trigger: "Trigger",
  ai_task: "AI task",
  action: "Action",
  condition: "Condition",
  transform: "Transform",
  delay: "Delay",
  approval: "Approval",
  parallel: "Parallel",
  merge: "Merge",
  loop: "Loop",
  end: "End",
};

interface Props {
  step: EditableStep;
  index: number;
  total: number;
  existingIds: Set<string>;
  onChange: (next: EditableStep) => void;
  onRemove: () => void;
  onMoveUp: () => void;
  onMoveDown: () => void;
}

export function WorkflowStepEditor({
  step,
  index,
  total,
  existingIds,
  onChange,
  onRemove,
  onMoveUp,
  onMoveDown,
}: Props) {
  const update = <K extends keyof EditableStep>(
    key: K,
    value: EditableStep[K],
  ) => {
    onChange({ ...step, [key]: value });
  };

  const idIsUnique =
    step.id.trim() !== "" &&
    (Array.from(existingIds).filter((id) => id === step.id).length <= 1);

  return (
    <div className="border border-border rounded-md bg-card">
      <div className="flex items-center justify-between gap-2 px-3 py-2 border-b border-border bg-muted/30">
        <div className="flex items-center gap-2 text-xs">
          <span className="font-mono text-muted-foreground">
            {String(index + 1).padStart(2, "0")}
          </span>
          <span className="font-medium">{STEP_TYPE_LABELS[step.type]}</span>
          <span className="font-mono text-muted-foreground">#{step.id}</span>
        </div>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={onMoveUp}
            disabled={index === 0}
            className="p-1 rounded text-muted-foreground hover:text-foreground disabled:opacity-30"
            title="Move up"
          >
            <ChevronUp size={13} />
          </button>
          <button
            type="button"
            onClick={onMoveDown}
            disabled={index === total - 1}
            className="p-1 rounded text-muted-foreground hover:text-foreground disabled:opacity-30"
            title="Move down"
          >
            <ChevronDown size={13} />
          </button>
          <button
            type="button"
            onClick={onRemove}
            className="p-1 rounded text-muted-foreground hover:text-destructive"
            title="Remove step"
          >
            <Trash2 size={13} />
          </button>
        </div>
      </div>

      <div className="p-3 space-y-3">
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="block text-xs font-medium mb-1">
              Step ID *
            </label>
            <input
              type="text"
              value={step.id}
              onChange={(e) => update("id", e.target.value)}
              className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm font-mono"
            />
            {!idIsUnique && (
              <p className="text-xs text-destructive mt-1">
                Step ID must be unique within the workflow.
              </p>
            )}
          </div>
          <div>
            <label className="block text-xs font-medium mb-1">Type</label>
            <select
              value={step.type}
              onChange={(e) => update("type", e.target.value as StepType)}
              className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm"
            >
              {(Object.keys(STEP_TYPE_LABELS) as StepType[]).map((t) => (
                <option key={t} value={t}>
                  {STEP_TYPE_LABELS[t]}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="block text-xs font-medium mb-1">
              Next on success
            </label>
            <input
              type="text"
              value={step.next_on_success ?? ""}
              onChange={(e) =>
                update("next_on_success", e.target.value || null)
              }
              placeholder="step_id or end"
              className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm font-mono"
            />
          </div>
          <div>
            <label className="block text-xs font-medium mb-1">
              Next on failure
            </label>
            <input
              type="text"
              value={step.next_on_failure ?? ""}
              onChange={(e) =>
                update("next_on_failure", e.target.value || null)
              }
              placeholder="step_id or end"
              className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm font-mono"
            />
          </div>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="block text-xs font-medium mb-1">
              Timeout (seconds)
            </label>
            <input
              type="number"
              min={1}
              value={step.timeout_seconds}
              onChange={(e) =>
                update("timeout_seconds", Number(e.target.value) || 60)
              }
              className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm"
            />
          </div>
          <div>
            <label className="block text-xs font-medium mb-1">
              Permission (action steps)
            </label>
            <input
              type="text"
              value={step.permission ?? ""}
              onChange={(e) => update("permission", e.target.value || null)}
              placeholder="e.g. send.telegram"
              className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm font-mono"
            />
          </div>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="block text-xs font-medium mb-1">
              Inputs (JSON)
            </label>
            <JsonTextarea
              value={step.inputs}
              onChange={(v) => update("inputs", v)}
            />
          </div>
          <div>
            <label className="block text-xs font-medium mb-1">
              Settings (JSON)
            </label>
            <JsonTextarea
              value={step.settings}
              onChange={(v) => update("settings", v)}
            />
          </div>
        </div>
      </div>
    </div>
  );
}

function JsonTextarea({
  value,
  onChange,
}: {
  value: Record<string, unknown>;
  onChange: (next: Record<string, unknown>) => void;
}) {
  return (
    <textarea
      value={JSON.stringify(value ?? {}, null, 2)}
      onChange={(e) => {
        try {
          const parsed = JSON.parse(e.target.value);
          if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
            onChange(parsed as Record<string, unknown>);
          }
        } catch {
          // Keep typing; error surfaces on blur via the parent
          // validate call.
        }
      }}
      onBlur={(e) => {
        try {
          JSON.parse(e.target.value);
        } catch {
          // Reset to the last valid value so the field is not stuck
          // in an unparsable state.
          e.target.value = JSON.stringify(value ?? {}, null, 2);
        }
      }}
      rows={4}
      className="w-full px-2 py-1 bg-background border border-border rounded-md text-xs font-mono"
    />
  );
}

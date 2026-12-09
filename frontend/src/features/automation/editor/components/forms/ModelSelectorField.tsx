// frontend/src/features/automation/editor/components/forms/ModelSelectorField.tsx

"use client";

/**
 * Widget for the `model_selector` field type.
 *
 * Bridges the node parameter shape used by executors
 * (`{ provider_id, model_id, connection_id }`) and the flat
 * `{ providerId, modelId }` contract exposed by the shared
 * `ModelSelector` component (which is also used by the chat
 * engine selector — same data source, same visual language).
 *
 * Two modes are available:
 *
 *   * "picker" (default) — dropdown-driven provider + model
 *     selection. Matches what the user sees under
 *     Settings → Models, so there is no risk of picking a
 *     combination that would not be usable at run time.
 *
 *   * "expression" — plain templated inputs for each
 *     identifier. This preserves the executor's ability to
 *     resolve per-run routes, e.g.:
 *
 *         provider_id: "{{trigger.provider}}"
 *         model_id:    "{{trigger.model}}"
 *
 * The mode is inferred once on mount from the current value
 * (any identifier containing `{{` selects expression mode);
 * afterwards the user can toggle freely. The panel itself is
 * keyed by node id upstream, so switching nodes resets the
 * mode cleanly.
 */

import { Variable as VariableIcon } from "lucide-react";
import { useState } from "react";

import { ModelSelector } from "@/features/automation/components/ModelSelector";

import { TemplatedInput } from "./TemplatedInput";

export interface ModelSelectorFieldProps {
  nodeId: string;
  value: unknown;
  onChange: (value: unknown) => void;
}

interface ModelValue {
  provider_id?: string;
  model_id?: string;
  connection_id?: string;
}

type Mode = "picker" | "expression";

function readValue(value: unknown): ModelValue {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return {};
  }
  const v = value as Record<string, unknown>;
  return {
    provider_id: typeof v.provider_id === "string" ? v.provider_id : "",
    model_id: typeof v.model_id === "string" ? v.model_id : "",
    connection_id:
      typeof v.connection_id === "string" ? v.connection_id : "",
  };
}

function containsTemplate(value: string | undefined): boolean {
  return typeof value === "string" && value.includes("{{");
}

function inferMode(current: ModelValue): Mode {
  return containsTemplate(current.provider_id) ||
    containsTemplate(current.model_id) ||
    containsTemplate(current.connection_id)
    ? "expression"
    : "picker";
}

export function ModelSelectorField({
  nodeId,
  value,
  onChange,
}: ModelSelectorFieldProps) {
  const current = readValue(value);
  const [mode, setMode] = useState<Mode>(() => inferMode(current));

  // Drop empty keys so the executor's `_coerce_model_selection`
  // sees clean `None` for omitted fields and falls back to the
  // automation default model.
  const emit = (next: ModelValue) => {
    const cleaned: ModelValue = { ...next };
    if (!cleaned.provider_id) delete cleaned.provider_id;
    if (!cleaned.model_id) delete cleaned.model_id;
    if (!cleaned.connection_id) delete cleaned.connection_id;
    onChange(cleaned);
  };

  const update = (patch: Partial<ModelValue>) => {
    emit({ ...current, ...patch });
  };

  const handlePickerChange = (next: {
    providerId: string;
    modelId: string;
  }) => {
    update({
      provider_id: next.providerId,
      model_id: next.modelId,
    });
  };

  const handleClear = () => {
    emit({});
  };

  const isExpression = mode === "expression";
  const hasSelection = Boolean(
    current.provider_id || current.model_id,
  );

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <span className="text-[10px] uppercase tracking-wide font-semibold text-muted-foreground">
          {isExpression ? "Expression model" : "Pick model"}
        </span>
        <button
          type="button"
          onClick={() =>
            setMode(isExpression ? "picker" : "expression")
          }
          className="inline-flex items-center gap-1 text-[10px] underline text-muted-foreground hover:text-foreground"
        >
          <VariableIcon size={10} />
          {isExpression ? "Use picker" : "Use expression"}
        </button>
      </div>

      {isExpression ? (
        <div className="space-y-2">
          <div>
            <label className="block text-[10px] font-medium text-foreground mb-0.5">
              Provider ID
            </label>
            <TemplatedInput
              nodeId={nodeId}
              value={current.provider_id ?? ""}
              onChange={(v) => update({ provider_id: v })}
              placeholder="{{trigger.provider}}"
            />
          </div>
          <div>
            <label className="block text-[10px] font-medium text-foreground mb-0.5">
              Model ID
            </label>
            <TemplatedInput
              nodeId={nodeId}
              value={current.model_id ?? ""}
              onChange={(v) => update({ model_id: v })}
              placeholder="{{trigger.model}}"
            />
          </div>
          <div>
            <label className="block text-[10px] font-medium text-foreground mb-0.5">
              Connection ID (optional)
            </label>
            <TemplatedInput
              nodeId={nodeId}
              value={current.connection_id ?? ""}
              onChange={(v) => update({ connection_id: v })}
              placeholder="{{trigger.connection_id}}"
            />
            <div className="text-[10px] text-muted-foreground mt-0.5 italic">
              Leave empty to use the default connection.
            </div>
          </div>
        </div>
      ) : (
        <div className="space-y-2">
          <ModelSelector
            providerId={current.provider_id ?? ""}
            modelId={current.model_id ?? ""}
            onChange={handlePickerChange}
            compact
          />

          {hasSelection && (
            <>
              <div>
                <label className="block text-[10px] font-medium text-muted-foreground mb-0.5">
                  Connection override (optional)
                </label>
                <TemplatedInput
                  nodeId={nodeId}
                  value={current.connection_id ?? ""}
                  onChange={(v) => update({ connection_id: v })}
                  placeholder="Leave empty to use the default connection"
                />
              </div>
              <div className="flex items-center justify-between text-[10px]">
                <span className="text-muted-foreground italic">
                  Overrides the automation default model.
                </span>
                <button
                  type="button"
                  onClick={handleClear}
                  className="underline text-muted-foreground hover:text-foreground"
                >
                  Use default
                </button>
              </div>
            </>
          )}

          {!hasSelection && (
            <div className="text-[10px] text-muted-foreground italic leading-tight">
              When empty, the automation's default model is used.
            </div>
          )}
        </div>
      )}
    </div>
  );
}

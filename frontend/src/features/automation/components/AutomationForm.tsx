// frontend/src/features/automation/components/AutomationForm.tsx

"use client";

/**
 * Shared form for creating and editing automations.
 *
 * The form is API-agnostic: it collects values and hands them to
 * `onSubmit`. The parent decides whether to call `create` or
 * `update`, and whether to send `expected_revision`.
 *
 * In edit mode `initialValues` must be populated from the existing
 * automation. The scope and project stay locked — changing scope
 * would orphan historical runs and schedules.
 *
 * `defaultProjectId` may arrive AFTER the first render (e.g. when a
 * caller reads a query parameter inside a `useEffect`). The form
 * synchronises to any late-arriving value via `useEffect`, and
 * snaps into "project" scope automatically. Without this effect,
 * the initial `scope_type` would lock to "global" before the
 * project id is known — exactly the bug that made automations
 * created from `/projects/<id>/automation` show up in the global
 * list instead of under the project.
 */

import { useEffect, useState } from "react";
import { Save, X, Globe, FolderKanban } from "lucide-react";
import { Button } from "@/components/ui/button";
import { ModelSelector } from "./ModelSelector";
import {
  TriggerEditor,
  type Trigger,
} from "./TriggerEditor";
import { useProjectOptions } from "../lib/use-project-options";

export interface AutomationFormValues {
  name: string;
  description: string;
  scope_type: "global" | "project";
  project_id: string | null;
  workflow_version: number;
  provider_id: string;
  model_id: string;
  connection_id: string | null;
  triggers: Record<string, unknown>[];
  context_config: Record<string, unknown>;
  policies: Record<string, unknown>;
  budgets: Record<string, unknown>;
  concurrency: Record<string, unknown>;
  failure_policy: Record<string, unknown>;
  retention_policy: Record<string, unknown>;
}

interface Props {
  mode: "create" | "edit";
  initialValues?: Partial<AutomationFormValues>;
  defaultProjectId?: string | null;
  submitting?: boolean;
  onSubmit: (values: AutomationFormValues) => void | Promise<void>;
  onCancel: () => void;
}

function coerceTriggers(raw: unknown): Trigger[] {
  if (!Array.isArray(raw)) return [];
  const out: Trigger[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const t = item as Record<string, unknown>;
    const type = t.type;

    if (type === "manual") {
      out.push({ type: "manual" });
      continue;
    }

    if (type === "schedule") {
      const kind = t.kind;
      if (kind !== "cron" && kind !== "interval" && kind !== "one_time") {
        continue;
      }
      const misfire = t.misfire_policy;
      out.push({
        type: "schedule",
        kind,
        expression:
          typeof t.expression === "string" ? t.expression : undefined,
        timezone: typeof t.timezone === "string" ? t.timezone : undefined,
        interval_seconds:
          typeof t.interval_seconds === "number" ? t.interval_seconds : undefined,
        one_shot_at:
          typeof t.one_shot_at === "string" ? t.one_shot_at : undefined,
        misfire_policy:
          misfire === "skip" || misfire === "run_once" || misfire === "catch_up"
            ? misfire
            : undefined,
        max_catch_up:
          typeof t.max_catch_up === "number" ? t.max_catch_up : undefined,
      });
      continue;
    }

    if (type === "event") {
      out.push({
        type: "event",
        event_type: typeof t.event_type === "string" ? t.event_type : "",
        connection_id:
          typeof t.connection_id === "string" ? t.connection_id : null,
      });
      continue;
    }

    if (type === "condition") {
      out.push({
        type: "condition",
        expression: typeof t.expression === "string" ? t.expression : "",
        condition: typeof t.condition === "string" ? t.condition : "",
        timezone: typeof t.timezone === "string" ? t.timezone : undefined,
      });
    }
  }
  return out;
}

export function AutomationForm({
  mode,
  initialValues,
  defaultProjectId,
  submitting,
  onSubmit,
  onCancel,
}: Props) {
  const projects = useProjectOptions();

  const [name, setName] = useState(initialValues?.name ?? "");
  const [description, setDescription] = useState(
    initialValues?.description ?? "",
  );
  const [scopeType, setScopeType] = useState<"global" | "project">(
    initialValues?.scope_type ??
      (defaultProjectId ? "project" : "global"),
  );
  const [projectId, setProjectId] = useState<string | null>(
    initialValues?.project_id ?? defaultProjectId ?? null,
  );
  const [workflowVersion, setWorkflowVersion] = useState(
    initialValues?.workflow_version ?? 1,
  );
  const [providerId, setProviderId] = useState(
    initialValues?.provider_id ?? "",
  );
  const [modelId, setModelId] = useState(initialValues?.model_id ?? "");
  const [triggers, setTriggers] = useState<Trigger[]>(
    coerceTriggers(initialValues?.triggers),
  );

  const [error, setError] = useState<string | null>(null);

  // Sync late-arriving `defaultProjectId`.
  //
  // The initial useState above only runs on mount. If the parent
  // discovers the project id AFTER mount (query param read in a
  // useEffect, Suspense resolution, etc.), the form has already
  // committed to "global" scope and would create an unscoped
  // automation. This effect fixes that.
  //
  // Guards:
  //   * `mode === "edit"` — scope is immutable in edit mode.
  //   * `initialValues?.project_id` — an explicit initial value is
  //     authoritative and must not be overwritten.
  //   * `!defaultProjectId` — nothing to sync to.
  //
  // The effect is a no-op on the happy path where `defaultProjectId`
  // is available on first render.
  useEffect(() => {
    if (mode !== "create") return;
    if (!defaultProjectId) return;
    if (initialValues?.project_id) return;
    setScopeType("project");
    setProjectId(defaultProjectId);
  }, [defaultProjectId, mode, initialValues?.project_id]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);

    if (!name.trim()) {
      setError("Name is required.");
      return;
    }
    if (scopeType === "project" && !projectId) {
      setError("Project is required when scope is 'project'.");
      return;
    }
    if (!providerId || !modelId) {
      setError("Provider and model are required.");
      return;
    }

    const values: AutomationFormValues = {
      name: name.trim(),
      description: description.trim(),
      scope_type: scopeType,
      project_id: scopeType === "project" ? projectId : null,
      workflow_version: workflowVersion,
      provider_id: providerId,
      model_id: modelId,
      connection_id: initialValues?.connection_id ?? null,
      triggers: triggers as unknown as Record<string, unknown>[],
      context_config: initialValues?.context_config ?? {},
      policies: initialValues?.policies ?? {},
      budgets: initialValues?.budgets ?? {},
      concurrency: initialValues?.concurrency ?? {},
      failure_policy: initialValues?.failure_policy ?? {},
      retention_policy: initialValues?.retention_policy ?? {},
    };

    try {
      await onSubmit(values);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save");
    }
  };

  return (
    <form onSubmit={handleSubmit} className="space-y-6">
      {/* Identity */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider">
          Identity
        </h2>
        <div>
          <label className="block text-xs font-medium mb-1">Name *</label>
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            className="w-full px-3 py-2 bg-background border border-border rounded-md text-sm"
            autoFocus
          />
        </div>
        <div>
          <label className="block text-xs font-medium mb-1">Description</label>
          <textarea
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            rows={2}
            className="w-full px-3 py-2 bg-background border border-border rounded-md text-sm"
          />
        </div>
      </section>

      {/* Scope */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider">
          Scope
        </h2>
        <div className="grid grid-cols-2 gap-3">
          <button
            type="button"
            disabled={mode === "edit"}
            onClick={() => setScopeType("global")}
            className={`flex items-center gap-2 p-3 border rounded-md text-left transition-colors ${
              scopeType === "global"
                ? "border-primary bg-primary/5"
                : "border-border hover:border-rb/40"
            } ${mode === "edit" ? "opacity-60 cursor-not-allowed" : ""}`}
          >
            <Globe size={16} className="text-muted-foreground shrink-0" />
            <div>
              <div className="text-sm font-medium">Global</div>
              <div className="text-xs text-muted-foreground">
                Not tied to any project
              </div>
            </div>
          </button>
          <button
            type="button"
            disabled={mode === "edit"}
            onClick={() => setScopeType("project")}
            className={`flex items-center gap-2 p-3 border rounded-md text-left transition-colors ${
              scopeType === "project"
                ? "border-primary bg-primary/5"
                : "border-border hover:border-rb/40"
            } ${mode === "edit" ? "opacity-60 cursor-not-allowed" : ""}`}
          >
            <FolderKanban
              size={16}
              className="text-muted-foreground shrink-0"
            />
            <div>
              <div className="text-sm font-medium">Project</div>
              <div className="text-xs text-muted-foreground">
                Scoped to one project
              </div>
            </div>
          </button>
        </div>

        {scopeType === "project" && (
          <div>
            <label className="block text-xs font-medium mb-1">Project *</label>
            <select
              value={projectId ?? ""}
              onChange={(e) => setProjectId(e.target.value || null)}
              disabled={mode === "edit"}
              className="w-full px-3 py-2 bg-background border border-border rounded-md text-sm disabled:opacity-60"
            >
              <option value="">— select project —</option>
              {projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </div>
        )}
      </section>

      {/* Model */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider">
          Model
        </h2>
        <ModelSelector
          providerId={providerId}
          modelId={modelId}
          onChange={({ providerId: p, modelId: m }) => {
            setProviderId(p);
            setModelId(m);
          }}
        />
      </section>

      {/* Triggers */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider">
          Triggers
        </h2>
        <TriggerEditor triggers={triggers} onChange={setTriggers} />
      </section>

      {/* Workflow version (create only) */}
      {mode === "create" && (
        <section className="space-y-3">
          <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider">
            Workflow
          </h2>
          <div>
            <label className="block text-xs font-medium mb-1">
              Initial workflow version
            </label>
            <input
              type="number"
              min={1}
              value={workflowVersion}
              onChange={(e) => setWorkflowVersion(Number(e.target.value) || 1)}
              className="w-32 px-3 py-2 bg-background border border-border rounded-md text-sm"
            />
            <p className="text-xs text-muted-foreground mt-1">
              You will define the steps on the next screen.
            </p>
          </div>
        </section>
      )}

      {error && (
        <div className="p-3 bg-destructive/10 border border-destructive/30 rounded-md text-sm text-destructive">
          {error}
        </div>
      )}

      <div className="flex items-center gap-2 pt-2 border-t border-border">
        <Button type="submit" disabled={submitting} className="gap-2">
          <Save size={14} />
          {submitting
            ? "Saving…"
            : mode === "create"
              ? "Create Automation"
              : "Save Changes"}
        </Button>
        <Button
          type="button"
          variant="outline"
          onClick={onCancel}
          disabled={submitting}
          className="gap-2"
        >
          <X size={14} />
          Cancel
        </Button>
      </div>
    </form>
  );
}

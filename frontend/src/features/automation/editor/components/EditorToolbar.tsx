// frontend/src/features/automation/editor/components/EditorToolbar.tsx

"use client";

/**
 * Top toolbar of the workflow editor.
 *
 * Contains every imperative action the user needs while editing:
 *
 *   [↶ Undo] [↷ Redo] │ [Auto Layout] │ [Validate] │ [Save]
 *
 * The toolbar is also the single place that owns the last validation
 * result — the parent passes an `onValidateResult` callback so the
 * drawer can render it. That keeps `GraphWorkflowEditor` from
 * needing its own validation state.
 *
 * Keyboard shortcuts (Cmd/Ctrl+S for save, Cmd/Ctrl+Z for undo) are
 * registered here so they work anywhere on the canvas or config
 * panel — not just when the toolbar has focus.
 */

import {
  AlertCircle,
  CheckCircle2,
  LayoutGrid,
  Loader2,
  Play,
  Redo2,
  RotateCw,
  Rocket,
  Save,
  Undo2,
} from "lucide-react";

import { useEffect, useMemo, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { showToast } from "@/components/ui/ToastNotification";

import { computeLayout } from "../lib/graph-layout";
import { useEditorStore } from "../store/editor-store";
import type { ValidateResponse } from "../types";
import { usePublishGraph } from "../hooks/use-publish-graph";
import { usePublishStatus } from "../hooks/use-publish-status";
import { useSaveGraph } from "../hooks/use-save-graph";
import { useTestGraph } from "../hooks/use-test-graph";
import { useValidateGraph } from "../hooks/use-validate-graph";

/**
 * Nodes whose execution requires backend services that are not
 * wired into the synchronous `/test` endpoint. Testing a workflow
 * that contains any of these returns `missing_services`, which
 * looks like a failure but is really a limitation of `/test`.
 *
 * The correct way to exercise them is via a real run: save the
 * graph, then `POST /api/automation/v1/runs`. The toolbar reflects
 * this by disabling Test and explaining why in a tooltip.
 */
const RUNTIME_ONLY_NODE_TYPES = new Set<string>([
  "telegram.sendMessage",
  "email.send",
  "ai.task",
]);

export interface EditorToolbarProps {
  automationId: string;
  /** Result of the last validation, or null if never run. */
  validation: ValidateResponse | null;
  /** Called with each validation result — parent stores and renders. */
  onValidateResult: (result: ValidateResponse) => void;
}

export function EditorToolbar({
  automationId,
  validation,
  onValidateResult,
}: EditorToolbarProps) {
  const nodes = useEditorStore((s) => s.nodes);
  const edges = useEditorStore((s) => s.edges);
  const dirty = useEditorStore((s) => s.dirty);
  const saving = useEditorStore((s) => s.saving);
  const onNodesChange = useEditorStore((s) => s.onNodesChange);
  const undo = useEditorStore((s) => s.undo);
  const redo = useEditorStore((s) => s.redo);
  const canUndo = useEditorStore((s) => s.canUndo());
  const canRedo = useEditorStore((s) => s.canRedo());

  const saveMutation = useSaveGraph(automationId);
  const validateMutation = useValidateGraph(automationId);
  const testMutation = useTestGraph(automationId);

  const [layingOut, setLayingOut] = useState(false);

  // True when the graph contains at least one node whose execution
  // requires services not available in `/test`. Computed on every
  // render — cheap because `nodes` is already in the store.
  const hasRuntimeOnlyNodes = useMemo(
    () =>
      nodes.some((n) => RUNTIME_ONLY_NODE_TYPES.has(n.type ?? "")),
    [nodes],
  );

  // ── Keyboard shortcuts ─────────────────────────────────────────────
  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      const mod = event.metaKey || event.ctrlKey;
      if (!mod) return;

      if (event.key === "s" || event.key === "S") {
        event.preventDefault();
        if (!saving && dirty) {
          saveMutation.mutate({});
        }
        return;
      }
      if (event.key === "z" || event.key === "Z") {
        event.preventDefault();
        if (event.shiftKey) redo();
        else undo();
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dirty, saving, undo, redo]);

  // ── Actions ────────────────────────────────────────────────────────
  const handleSave = () => {
    if (saving || !dirty) return;
    saveMutation.mutate({});
  };

  const handleValidate = async () => {
    if (validateMutation.isPending) return;
    try {
      const result = await validateMutation.mutateAsync();
      onValidateResult(result);
      if (result.valid && result.findings.length === 0) {
        showToast.success("Workflow valid", "No issues found.");
      } else if (!result.valid) {
        showToast.warning(
          "Workflow has errors",
          `${result.findings.filter((f) => f.severity === "error").length} error(s) must be fixed before saving.`,
        );
      }
    } catch (err) {
      showToast.error(
        "Validation failed",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleAutoLayout = async () => {
    if (nodes.length === 0 || layingOut) return;
    setLayingOut(true);
    try {
      const positions = await computeLayout(nodes, edges);
      onNodesChange(
        positions.map(({ id, position }) => ({
          type: "position" as const,
          id,
          position,
          dragging: false,
        })),
      );
    } catch (err) {
      showToast.error(
        "Auto layout failed",
        err instanceof Error ? err.message : "Unknown error",
      );
    } finally {
      setLayingOut(false);
    }
  };

  const handleTest = async () => {
    if (testMutation.isPending || nodes.length === 0) return;
    try {
      const result = await testMutation.mutateAsync({});
      if (result.status === "succeeded") {
        showToast.success(
          "Test passed",
          "Workflow completed without errors.",
        );
      } else if (result.status === "failed") {
        showToast.warning(
          "Test failed",
          "Open the execution panel for details.",
        );
      } else if (result.status === "validation_failed") {
        showToast.error(
          "Validation failed",
          `${result.findings.length} issue(s) — cannot test.`,
        );
      }
    } catch (err) {
      // HTTP-level failure (timeout, 500, network). The mutation's
      // `onError` already populated the store with a failure state,
      // so the panel (if open) is consistent.
      showToast.error(
        "Test request failed",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  return (
    <div className="h-11 shrink-0 border-b border-border bg-background flex items-center gap-1.5 px-2">
      {/* Undo / Redo */}
      <ToolbarIconButton
        onClick={undo}
        disabled={!canUndo}
        title="Undo (Ctrl+Z)"
      >
        <Undo2 size={13} />
      </ToolbarIconButton>
      <ToolbarIconButton
        onClick={redo}
        disabled={!canRedo}
        title="Redo (Ctrl+Shift+Z)"
      >
        <Redo2 size={13} />
      </ToolbarIconButton>

      <div className="h-5 w-px bg-border mx-0.5" />

      {/* Auto Layout */}
      <Button
        size="sm"
        variant="ghost"
        onClick={handleAutoLayout}
        disabled={layingOut || nodes.length === 0}
        className="h-8 gap-1.5 text-xs"
        title="Auto-arrange nodes (left → right)"
      >
        <LayoutGrid size={13} className={layingOut ? "animate-pulse" : ""} />
        <span className="hidden md:inline">
          {layingOut ? "Laying out…" : "Layout"}
        </span>
      </Button>

      <div className="h-5 w-px bg-border mx-0.5" />

      {/* Validate */}
      <Button
        size="sm"
        variant="outline"
        onClick={handleValidate}
        disabled={validateMutation.isPending || nodes.length === 0}
        className="h-8 gap-1.5 text-xs"
        title="Check the graph without saving"
      >
        {validateMutation.isPending ? (
          <Loader2 size={13} className="animate-spin" />
        ) : (
          <RotateCw size={13} />
        )}
        <span className="hidden sm:inline">
          {validateMutation.isPending ? "Validating…" : "Validate"}
        </span>
      </Button>

      {/* Test — disabled when the graph needs services unavailable in /test */}
      <Button
        size="sm"
        variant="outline"
        onClick={handleTest}
        disabled={
          testMutation.isPending ||
          nodes.length === 0 ||
          hasRuntimeOnlyNodes
        }
        className="h-8 gap-1.5 text-xs"
        title={
          hasRuntimeOnlyNodes
            ? "Contains nodes that require the full runtime (Telegram / Email / AI). Save the graph and run the automation instead."
            : "Run the workflow once and inspect results"
        }
      >
        {testMutation.isPending ? (
          <Loader2 size={13} className="animate-spin" />
        ) : (
          <Play size={13} />
        )}
        <span className="hidden sm:inline">
          {testMutation.isPending ? "Testing…" : "Test"}
        </span>
      </Button>

      {/* Activate — promotes the latest draft to the version triggers
          execute. Only meaningful when a newer version exists than
          the one currently active, and never while dirty edits are
          pending (the user must save those first). */}
      <ActivateButton automationId={automationId} disabled={dirty} />

      {/* Spacer + status area */}
      <div className="flex-1 flex items-center justify-center gap-2 min-w-0">
        <StatusIndicator
          dirty={dirty}
          saving={saving}
          validation={validation}
        />
      </div>

      {/* Save */}
      <Button
        size="sm"
        onClick={handleSave}
        disabled={saving || !dirty}
        className="h-8 gap-1.5 text-xs"
        title="Save (Ctrl+S)"
      >
        {saving ? (
          <Loader2 size={13} className="animate-spin" />
        ) : (
          <Save size={13} />
        )}
        <span className="hidden sm:inline">
          {saving ? "Saving…" : "Save"}
        </span>
      </Button>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function ToolbarIconButton({
  onClick,
  disabled,
  title,
  children,
}: {
  onClick: () => void;
  disabled?: boolean;
  title: string;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      title={title}
      className="h-8 w-8 inline-flex items-center justify-center rounded-md text-muted-foreground hover:text-foreground hover:bg-muted/50 disabled:opacity-30 disabled:hover:bg-transparent disabled:hover:text-muted-foreground transition-colors"
    >
      {children}
    </button>
  );
}

function StatusIndicator({
  dirty,
  saving,
  validation,
}: {
  dirty: boolean;
  saving: boolean;
  validation: ValidateResponse | null;
}) {
  if (saving) {
    return (
      <span className="text-[11px] text-muted-foreground inline-flex items-center gap-1.5">
        <Loader2 size={11} className="animate-spin" />
        Saving…
      </span>
    );
  }

  if (dirty) {
    return (
      <span className="text-[11px] text-amber-600 dark:text-amber-400 inline-flex items-center gap-1.5">
        <span className="h-1.5 w-1.5 rounded-full bg-amber-500" />
        Unsaved changes
      </span>
    );
  }

  if (validation) {
    if (!validation.valid) {
      const errorCount = validation.findings.filter(
        (f) => f.severity === "error",
      ).length;
      return (
        <span className="text-[11px] text-destructive inline-flex items-center gap-1.5">
          <AlertCircle size={11} />
          {errorCount} error{errorCount === 1 ? "" : "s"}
        </span>
      );
    }
    if (validation.findings.length > 0) {
      return (
        <span className="text-[11px] text-amber-600 dark:text-amber-400 inline-flex items-center gap-1.5">
          <AlertCircle size={11} />
          {validation.findings.length} warning
          {validation.findings.length === 1 ? "" : "s"}
        </span>
      );
    }
    return (
      <span className="text-[11px] text-emerald-600 dark:text-emerald-400 inline-flex items-center gap-1.5">
        <CheckCircle2 size={11} />
        Valid
      </span>
    );
  }

  return (
    <span className="text-[11px] text-muted-foreground inline-flex items-center gap-1.5">
      <CheckCircle2 size={11} />
      All changes saved
    </span>
  );
}

/**
 * "Activate" action. Renders only when publish-status reports a
 * draft newer than the active version. Uses the latest-version
 * behavior of the endpoint (no explicit target) so the button is a
 * single click — no picker needed until multi-version history UI
 * lands.
 */
function ActivateButton({
  automationId,
  disabled,
}: {
  automationId: string;
  disabled: boolean;
}) {
  const { status, isSupported } = usePublishStatus(automationId);
  const publishMutation = usePublishGraph(automationId);

  // Hide entirely when the backend does not expose publish-status
  // (older deployments). The status badge falls back to the plain
  // version label; no Activate means no confusion.
  if (!isSupported || !status) return null;

  const { active_version, latest_version, is_published } = status;

  // Nothing to activate — either nothing saved, or the latest is
  // already active.
  if (latest_version === null || is_published) return null;

  return (
    <Button
      size="sm"
      onClick={() => publishMutation.mutate({})}
      disabled={disabled || publishMutation.isPending}
      className="h-8 gap-1.5 text-xs bg-amber-600 hover:bg-amber-700 text-white"
      title={
        disabled
          ? "Save your changes first, then activate."
          : `Activate v${latest_version} (currently active: v${active_version ?? "?"})`
      }
    >
      {publishMutation.isPending ? (
        <Loader2 size={13} className="animate-spin" />
      ) : (
        <Rocket size={13} />
      )}
      <span className="hidden sm:inline">
        {publishMutation.isPending
          ? "Activating…"
          : `Activate v${latest_version}`}
      </span>
    </Button>
  );
}

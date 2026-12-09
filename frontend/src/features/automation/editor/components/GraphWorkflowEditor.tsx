// frontend/src/features/automation/editor/components/GraphWorkflowEditor.tsx

"use client";

/**
 * Top-level graph editor container.
 *
 * Layout
 * ------
 *   ┌───────────────┬──────────────────────────────┬──────────────┐
 *   │  (future)     │  WorkflowCanvas              │  (future)    │
 *   │  NodeLibrary  │                              │  ConfigPanel │
 *   └───────────────┴──────────────────────────────┴──────────────┘
 *
 * In F2 the side panels are placeholders showing their eventual
 * purpose. F3–F4 will fill them in. The container already handles:
 *   * Wrapping the tree in `<ReactFlowProvider>`.
 *   * Loading the graph from `GET /workflows/{id}/graph` and
 *     hydrating the editor store (once, per automationId).
 *   * Setting the viewport from the saved graph.
 *   * Rendering a top-level loading / error state.
 *
 * The component does NOT save. Saving, validation, and autosave are
 * added in F6; the toolbar that drives them is added at the same
 * time. F2 is purely "read + render + local editing".
 */

import { ReactFlowProvider } from "@xyflow/react";

import { useEffect, useLayoutEffect, useRef, useState } from "react";

import { AlertTriangle } from "lucide-react";

import { useMemo } from "react";

import { graphToReactFlow } from "../adapters/graph-to-react-flow";
import { hasAllCredentials } from "./forms/CredentialSection";
import { useWorkflowAutosave } from "../hooks/use-workflow-autosave";
import { useEditorStore } from "../store/editor-store";
import type { ValidateResponse, WorkflowGraphResponse } from "../types";
import { EditorToolbar } from "./EditorToolbar";
import { ExecutionPanel } from "./ExecutionPanel";
import { NodeConfigPanel } from "./NodeConfigPanel";
import { NodeLibrary } from "./NodeLibrary";
import { PublishStatusBadge } from "./PublishStatusBadge";
import { ValidationPanel } from "./ValidationPanel";
import { WorkflowCanvas } from "./WorkflowCanvas";

/**
 * Data-fetching contract. The parent page is expected to pass a
 * graph and a loading/error pair. Keeping this component pure from
 * React Query makes it trivially testable in isolation.
 */
export interface GraphWorkflowEditorProps {
  automationId: string;
  /**
   * `null` means "no graph saved yet" (e.g. fresh automation).
   * Rendered as an empty canvas — the user can start building.
   */
  graph: WorkflowGraphResponse | null;
  loading?: boolean;
  error?: Error | null;
}

export function GraphWorkflowEditor({
  automationId,
  graph,
  loading,
  error,
}: GraphWorkflowEditorProps) {
  const setGraph = useEditorStore((s) => s.setGraph);
  const loadedForRef = useRef<string | null>(null);

  // ── All hooks MUST be declared before any early return. ────────────
  // React's Rules of Hooks forbid conditional hook calls, and an
  // early `return` in one render path makes every hook declared
  // after it "conditional" from React's point of view. The fix is
  // to hoist every hook above the loading/error branches, even
  // though that means the toolbar's validation state exists while
  // the graph is still loading — harmless, because `setValidation`
  // is only reachable through the toolbar which only renders once
  // the graph is ready.

  const [validation, setValidation] = useState<ValidateResponse | null>(
    null,
  );

  // Autosave is a no-op while `enabled` is false. The hook itself
  // always runs (its internal useEffect fires but returns early),
  // which is what keeps the hook order stable across renders.
  useWorkflowAutosave(automationId, {
    enabled: graph !== null,
  });

  // Subscribe to the raw `nodes` array — its reference only changes
  // when a node is added, removed, or edited. Do NOT compute a
  // filtered array inside the selector: `Array.prototype.filter`
  // returns a fresh reference on every call, which makes the store
  // report a "change" on every render and triggers an infinite
  // update loop in React (via useSyncExternalStore's getSnapshot
  // check). Derive the filtered list OUTSIDE the selector with
  // useMemo so the reference only changes when `nodes` does.
  const nodes = useEditorStore((s) => s.nodes);

  const nodesWithoutCredentials = useMemo(
    () =>
      nodes.filter(
        (n) =>
          hasAllCredentials({
            typeId: (n.data as { typeId?: string }).typeId ?? n.type,
            credentialRefs:
              (n.data as { credentialRefs?: Record<string, string> })
                .credentialRefs ?? {},
          }) === false,
      ),
    [nodes],
  );

  // 1. Clear the canvas BEFORE the data arrives or renders.
  // We use useLayoutEffect so it runs synchronously before the browser paints,
  // preventing the flash of old nodes from a previous automation.
  useLayoutEffect(() => {
    useEditorStore.getState().reset();
    loadedForRef.current = null;
  }, [automationId]);

  // 2. Hydrate the editor store once per automationId. Re-running on
  // every `graph` reference change would wipe in-progress edits when
  // React Query refetches in the background.
  useEffect(() => {
    if (!graph) return;
    if (loadedForRef.current === automationId) return;

    const rf = graphToReactFlow({ nodes: graph.nodes, edges: graph.edges });
    setGraph(rf.nodes, rf.edges, graph.ui?.viewport);
    loadedForRef.current = automationId;
  }, [automationId, graph, setGraph]);

  if (loading) {
    return (
      <div className="h-full flex items-center justify-center text-sm text-muted-foreground">
        Loading workflow graph…
      </div>
    );
  }

  if (error) {
    return (
      <div className="h-full flex items-center justify-center p-6">
        <div className="max-w-md w-full rounded-md border border-destructive/30 bg-destructive/5 p-4 text-sm">
          <div className="font-semibold text-destructive">
            Failed to load workflow graph
          </div>
          <div className="text-muted-foreground mt-1">
            {error.message || "Unknown error"}
          </div>
        </div>
      </div>
    );
  }

  return (
    <ReactFlowProvider>
      <div className="h-full w-full flex flex-col">
        <div className="flex items-center gap-2 shrink-0 border-b border-border bg-background px-3 h-9">
          <span className="text-[10px] uppercase tracking-wide font-semibold text-muted-foreground">
            Version
          </span>
          <PublishStatusBadge
            automationId={automationId}
            fallbackVersion={graph?.version ?? null}
          />
        </div>
        <EditorToolbar
          automationId={automationId}
          validation={validation}
          onValidateResult={setValidation}
        />

        <div className="flex-1 flex min-h-0">
          {/* Left panel — node library with drag-and-drop */}
          <aside className="w-64 shrink-0 border-r border-border bg-background p-3 overflow-hidden">
            <NodeLibrary />
          </aside>

          {/* Center — the canvas */}
          <main className="flex-1 relative bg-muted/20">
            <WorkflowCanvas />

            {nodesWithoutCredentials.length > 0 && (
              <div className="absolute top-3 left-3 right-3 z-10 flex items-start gap-2 rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs shadow-sm backdrop-blur-sm">
                <AlertTriangle
                  size={14}
                  className="text-amber-500 shrink-0 mt-0.5"
                />
                <div className="flex-1 min-w-0 text-amber-700 dark:text-amber-300">
                  <span className="font-semibold">
                    {nodesWithoutCredentials.length} node
                    {nodesWithoutCredentials.length === 1 ? "" : "s"}{" "}
                    missing a required connection.
                  </span>{" "}
                  Select each one and choose a connection in the panel
                  on the right before saving.
                </div>
              </div>
            )}

            {validation && (
              <ValidationPanel
                result={validation}
                onClose={() => setValidation(null)}
              />
            )}
          </main>

          {/* Right panel — dynamic config form for the selected node */}
          <aside className="w-72 shrink-0 border-l border-border bg-background p-3 overflow-hidden">
            <NodeConfigPanel />
          </aside>
        </div>

        {/* Bottom drawer — renders null when closed */}
        <ExecutionPanel />
      </div>
    </ReactFlowProvider>
  );
}

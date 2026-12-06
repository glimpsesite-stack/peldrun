// frontend/src/features/automation/editor/store/execution-store.ts

"use client";

/**
 * Local state for a workflow execution — whether it is a manual
 * test (synchronous, `POST /test`) or a live run streamed over SSE.
 *
 * Lifecycle values
 * ----------------
 *   * `idle`      — nothing tracked; initial state.
 *   * `testing`   — `/test` request is in flight; nodes not yet known.
 *   * `running`   — SSE has confirmed the run started.
 *   * terminal    — `succeeded` / `failed` / `stalled` / `cancelled`.
 *
 * The store is intentionally independent from React Query: it is
 * mutated only by the test mutation and by the SSE handler, never
 * by background refetches. This keeps execution state consistent
 * even if the graph itself is being edited at the same time.
 */

import { create } from "zustand";

import type {
  EdgeStatus,
  NodeState,
  RunLifecycle,
  RunState,
  SSEEventNodeStatus,
  SSEEventRunLifecycle,
  TestResponse,
  ValidationFinding,
} from "../types";

export type ExecutionLifecycle = RunLifecycle | "idle" | "testing";

export interface ExecutionStoreState {
  // ── Run metadata ─────────────────────────────────────────────────
  runId: string | null;
  lifecycle: ExecutionLifecycle;
  failureReason: Record<string, unknown> | null;
  startedAt: number | null;
  finishedAt: number | null;

  // ── Per-node / per-edge state ────────────────────────────────────
  nodeStates: Record<string, NodeState>;
  edgeStatus: Record<string, EdgeStatus>;

  // ── Validation findings returned by /test ────────────────────────
  findings: ValidationFinding[];

  // ── UI ───────────────────────────────────────────────────────────
  isPanelOpen: boolean;
  selectedNodeId: string | null;

  // ── Actions ──────────────────────────────────────────────────────
  startTest: () => void;
  applyTestResult: (response: TestResponse) => void;
  applyTestFailure: (message: string) => void;
  applySnapshot: (run: RunState) => void;
  applyNodeStatus: (event: SSEEventNodeStatus) => void;
  applyRunLifecycle: (event: SSEEventRunLifecycle) => void;
  setPanelOpen: (open: boolean) => void;
  selectNode: (nodeId: string | null) => void;
  reset: () => void;
}

const INITIAL: Omit<
  ExecutionStoreState,
  | "startTest"
  | "applyTestResult"
  | "applyTestFailure"
  | "applySnapshot"
  | "applyNodeStatus"
  | "applyRunLifecycle"
  | "setPanelOpen"
  | "selectNode"
  | "reset"
> = {
  runId: null,
  lifecycle: "idle",
  failureReason: null,
  startedAt: null,
  finishedAt: null,
  nodeStates: {},
  edgeStatus: {},
  findings: [],
  isPanelOpen: false,
  selectedNodeId: null,
};

export const useExecutionStore = create<ExecutionStoreState>((set) => ({
  ...INITIAL,

  startTest: () =>
    set({
      ...INITIAL,
      lifecycle: "testing",
      startedAt: Date.now(),
      // Open immediately so the user sees the spinner in context.
      isPanelOpen: true,
    }),

  applyTestResult: (response) =>
    set((state) => {
      const hasExecutedNodes = Object.keys(response.node_states).length > 0;

      // "validation_failed" has no lifecycle and no node states — the
      // graph was rejected before execution. Keep the panel closed and
      // let the toolbar toast the error; reopening with nothing to show
      // would confuse the user.
      const lifecycle: ExecutionLifecycle =
        response.status === "validation_failed"
          ? "failed"
          : ((response.lifecycle as RunLifecycle | null) ?? "failed");

      return {
        runId: response.run_id,
        lifecycle,
        failureReason: response.failure_reason,
        nodeStates: response.node_states,
        findings: response.findings,
        finishedAt: Date.now(),
        isPanelOpen: hasExecutedNodes,
        // Preserve the selection if the node is still present in the
        // new run — useful when re-running a test after an edit.
        selectedNodeId:
          state.selectedNodeId &&
          response.node_states[state.selectedNodeId]
            ? state.selectedNodeId
            : null,
      };
    }),

  applyTestFailure: (message) =>
    set({
      lifecycle: "failed",
      failureReason: { message },
      finishedAt: Date.now(),
    }),

  applySnapshot: (run) =>
    set({
      runId: run.run_id,
      lifecycle: run.lifecycle,
      failureReason: run.failure_reason,
      nodeStates: run.node_states,
      edgeStatus: run.edge_status,
      findings: [],
      startedAt: new Date(run.created_at).getTime(),
      finishedAt: run.lifecycle === "running" ? null : Date.now(),
      isPanelOpen: true,
    }),

  applyNodeStatus: (event) =>
    set((state) => {
      const current = state.nodeStates[event.node_id];
      return {
        nodeStates: {
          ...state.nodeStates,
          [event.node_id]: {
            status: event.status,
            attempt: event.attempt,
            output: current?.output ?? null,
            selected_outputs: current?.selected_outputs ?? [],
            error: current?.error ?? null,
          },
        },
      };
    }),

  applyRunLifecycle: (event) =>
    set({
      lifecycle: event.lifecycle,
      failureReason: event.failure_reason,
      finishedAt: event.lifecycle === "running" ? null : Date.now(),
    }),

  setPanelOpen: (open) => set({ isPanelOpen: open }),

  selectNode: (nodeId) => set({ selectedNodeId: nodeId }),

  reset: () => set(INITIAL),
}));

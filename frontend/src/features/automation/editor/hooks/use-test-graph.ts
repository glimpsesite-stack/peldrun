// frontend/src/features/automation/editor/hooks/use-test-graph.ts

"use client";

/**
 * Mutation for executing the current graph via `POST /test`.
 *
 * The endpoint is synchronous — the response carries the full result
 * (every node's status, output, error, and the selected output
 * handles). This hook pipes that result straight into the execution
 * store, so the UI updates without extra plumbing in the caller.
 *
 * Side-effects caveat
 * -------------------
 * The test endpoint performs real side effects on action nodes (e.g.
 * a Telegram node will actually send the message). There is no
 * dry-run yet. Today the catalog contains only pure nodes
 * (`core.condition`, `core.end`), so testing is safe — this comment
 * will be revisited when integration nodes ship.
 */

import { useMutation } from "@tanstack/react-query";

import { reactFlowToGraph } from "../adapters/react-flow-to-graph";
import { graphApi, GraphApiError } from "../api/client";
import { useEditorStore } from "../store/editor-store";
import { useExecutionStore } from "../store/execution-store";
import type { TestResponse } from "../types";

export interface TestGraphOptions {
  /** Free-form initial data exposed to the trigger node's output. */
  inputData?: Record<string, unknown>;
  /** Server-side timeout. Keep under 30 s in development. */
  timeoutSeconds?: number;
}

export function useTestGraph(automationId: string) {
  return useMutation<TestResponse, GraphApiError, TestGraphOptions | void>({
    mutationFn: async (rawOptions) => {
      const options: TestGraphOptions = rawOptions ?? {};
      const state = useEditorStore.getState();
      const graph = reactFlowToGraph(state.nodes, state.edges, {
        viewport: state.viewport,
      });
      return graphApi.test(
        automationId,
        graph,
        options.inputData ?? {},
        options.timeoutSeconds ?? 60,
      );
    },

    onMutate: () => {
      // Reset previous results and mark the run as in-flight. This
      // opens the panel immediately so the user sees "Testing…".
      useExecutionStore.getState().startTest();
    },

    onSuccess: (response) => {
      useExecutionStore.getState().applyTestResult(response);
    },

    onError: (error) => {
      useExecutionStore.getState().applyTestFailure(
        error.message || "Test request failed",
      );
    },
  });
}

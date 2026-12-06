// frontend/src/features/automation/editor/hooks/use-validate-graph.ts

"use client";

/**
 * Mutation for validating the current graph without saving.
 *
 * `POST /workflows/{id}/validate` runs the same semantic validation
 * as `PUT` but persists nothing — that makes it safe to call on a
 * debounce while the user is editing.
 *
 * Unlike save, this hook accepts no options: every call returns a
 * `ValidateResponse` and the caller decides what to do with it. The
 * component (typically `EditorToolbar`) keeps the last result in
 * local state and passes it to `ValidationPanel`.
 */

import { useMutation } from "@tanstack/react-query";

import { reactFlowToGraph } from "../adapters/react-flow-to-graph";
import { graphApi, GraphApiError } from "../api/client";
import { useEditorStore } from "../store/editor-store";
import type { ValidateResponse } from "../types";

export function useValidateGraph(automationId: string) {
  return useMutation<ValidateResponse, GraphApiError, void>({
    mutationFn: async () => {
      const state = useEditorStore.getState();
      const graph = reactFlowToGraph(state.nodes, state.edges, {
        viewport: state.viewport,
      });
      return graphApi.validate(automationId, graph);
    },
  });
}

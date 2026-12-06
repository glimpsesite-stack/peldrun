// frontend/src/features/automation/editor/hooks/use-save-graph.ts

"use client";

/**
 * Mutation for persisting the editor's current nodes+edges to the
 * backend via `PUT /workflows/{id}/graph`.
 *
 * Flow
 * ----
 *   1. Read nodes/edges/viewport from the editor store.
 *   2. Convert to `WorkflowGraph` via the reverse adapter.
 *   3. Call `graphApi.save()`.
 *   4. On success: mark store as clean, cache the response under the
 *      graph query key (avoids a redundant refetch), toast (unless
 *      the caller requested `silent: true` — used by autosave).
 *   5. On failure: keep the store dirty so the user can retry, and
 *      surface a toast.
 *
 * The store is the source of truth for what to save — this hook
 * deliberately takes no arguments beyond options, so a manual click
 * and an autosave tick produce byte-identical requests.
 */

import { useMutation, useQueryClient } from "@tanstack/react-query";

import { showToast } from "@/components/ui/ToastNotification";

import { reactFlowToGraph } from "../adapters/react-flow-to-graph";
import {
  graphApi,
  GraphApiError,
  type PublishStatusResponse,
} from "../api/client";
import { editorKeys } from "../api/query-keys";
import { useEditorStore } from "../store/editor-store";
import type { WorkflowGraphResponse } from "../types";

export interface SaveGraphOptions {
  /**
   * When `true`, skip the success toast. Used by autosave to keep
   * the UX quiet. Failures still toast — the user must know when
   * their work was not persisted.
   */
  silent?: boolean;
  /** Actor recorded on the version row. Defaults to "operator". */
  actor?: string;
}

interface SaveResult {
  options: SaveGraphOptions;
  data: WorkflowGraphResponse;
}

export function useSaveGraph(automationId: string) {
  const queryClient = useQueryClient();

  return useMutation<SaveResult, GraphApiError, SaveGraphOptions | void>({
    mutationFn: async (rawOptions) => {
      const options: SaveGraphOptions = rawOptions ?? {};
      const state = useEditorStore.getState();
      const graph = reactFlowToGraph(state.nodes, state.edges, {
        viewport: state.viewport,
      });
      const data = await graphApi.save(automationId, graph, options.actor);
      return { options, data };
    },

    onMutate: () => {
      useEditorStore.getState().setSaving(true);
    },

    onSuccess: ({ options, data }) => {
      useEditorStore.getState().markSaved();

      // Sync the React Query cache so any component observing the
      // graph (launcher counts, version badge) sees the new version
      // immediately without a refetch.
      queryClient.setQueryData(
        editorKeys.graph.byAutomation(automationId),
        data,
      );

      // Save creates a NEW draft version but does NOT change the
      // active version. The publish-status query must be told that
      // `latest_version` advanced; otherwise the toolbar's Activate
      // button stays hidden until the user reloads the page.
      //
      // We do this in two steps:
      //   1. setQueryData — instant, optimistic. Gives the toolbar
      //      the button immediately (no network round-trip).
      //   2. invalidateQueries — background refetch. Catches any
      //      drift between the local guess and the server's truth
      //      (e.g. a concurrent publish by another session).
      queryClient.setQueryData(
        editorKeys.publishStatus.byAutomation(automationId),
        (previous: PublishStatusResponse | undefined) => {
          if (!previous) return previous;
          return {
            ...previous,
            latest_version: data.version,
            // Save always creates a version at or above the active
            // one. If somehow the save landed on the exact same
            // version as active (idempotent save with no changes),
            // reflect that too — otherwise the UI would show an
            // Activate button that does nothing.
            is_published: previous.active_version === data.version,
          };
        },
      );
      void queryClient.invalidateQueries({
        queryKey: editorKeys.publishStatus.byAutomation(automationId),
      });

      if (!options.silent) {
        // The version saved is a DRAFT — not "active" until the user
        // presses Activate. Say so explicitly, otherwise users think
        // the new version is what triggers will execute.
        showToast.success(
          "Draft saved",
          `Version v${data.version} saved. Press Activate to run it.`,
        );
      }
    },

    onError: (error) => {
      // Keep `dirty = true` — the user's edits are not on the server.
      useEditorStore.getState().setSaving(false);
      showToast.error(
        "Failed to save workflow",
        error.message || "Unknown error",
      );
    },
  });
}

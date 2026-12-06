// frontend/src/features/automation/editor/hooks/use-publish-graph.ts

"use client";

/**
 * Mutation hook for the "Activate" action.
 *
 * On success:
 *   * Updates the cached publish-status query so the badge reflects
 *     the new active version without a refetch.
 *   * Invalidates the graph query — the response contains a fresh
 *     version, but the graph itself is unchanged. We invalidate
 *     anyway so the version badge picks up the new value if the
 *     backend reports it on the graph response.
 *   * Invalidates the automation detail query so /edit shows the
 *     updated `workflow_version`.
 *   * Toasts success with the version number.
 *
 * The caller is expected to pass `expectedRevision` when it has an
 * up-to-date view of the automation — this activates the optimistic
 * concurrency guard on the backend and prevents two people from
 * publishing conflicting versions at the same time.
 */

import { useMutation, useQueryClient } from "@tanstack/react-query";

import { showToast } from "@/components/ui/ToastNotification";

import { graphApi, GraphApiError } from "../api/client";
import type { PublishResponse } from "../api/client";
import { editorKeys } from "../api/query-keys";

export interface PublishGraphOptions {
  /** Publish a specific version. Omit to publish the latest. */
  targetVersion?: number;
  /**
   * Reject the publish if the automation revision has changed since
   * this value was read. Recommended when the caller has a fresh
   * automation object.
   */
  expectedRevision?: number;
}

export function usePublishGraph(automationId: string) {
  const queryClient = useQueryClient();

  return useMutation<PublishResponse, GraphApiError, PublishGraphOptions | void>(
    {
      mutationFn: async (rawOptions) => {
        const options: PublishGraphOptions = rawOptions ?? {};
        return graphApi.publish(
          automationId,
          options.targetVersion,
          options.expectedRevision,
        );
      },

      onSuccess: (data) => {
        // Refresh the status query (drives the badge).
        void queryClient.invalidateQueries({
          queryKey: editorKeys.publishStatus.byAutomation(automationId),
        });

        // Refresh the graph query so the version label reflects the
        // fact that v{latest} is now the active one.
        void queryClient.invalidateQueries({
          queryKey: editorKeys.graph.byAutomation(automationId),
        });

        // Refresh the automation detail so /edit shows the new
        // workflow_version on the automation object itself.
        void queryClient.invalidateQueries({
          queryKey: ["automation", "automations", "detail", automationId],
        });

        const previous =
          data.published_version === data.previous_version
            ? "Already active"
            : `v${data.previous_version} → v${data.published_version}`;

        showToast.success("Workflow activated", previous);
      },

      onError: (error) => {
        const detail = error.detail;
        showToast.error(
          "Activation failed",
          detail?.message ||
            error.message ||
            "Unknown error",
        );
      },
    },
  );
}

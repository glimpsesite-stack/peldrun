// frontend/src/features/automation/editor/components/MigrationBanner.tsx

"use client";

/**
 * Banner shown when the loaded graph is in legacy V1 format.
 *
 * UX contract
 * -----------
 *   * Clean state → active "Migrate to V2" button.
 *   * Dirty state (unsaved edits) → button disabled with an explicit
 *     explanation. Migration always operates on the SERVER's version,
 *     so running it with local edits would discard them. Saving the
 *     workflow first is a strict improvement: it creates a fresh V2
 *     version and the banner disappears on its own.
 *
 * The banner owns the preview → confirm flow end-to-end. Parent
 * components only need to render it when `graph.is_v1_migrated` is
 * true — after the commit, the cache is replaced with a non-V1 graph
 * and the parent re-renders without the banner.
 */

import { AlertTriangle, Loader2 } from "lucide-react";

import { useState } from "react";

import { Button } from "@/components/ui/button";
import { showToast } from "@/components/ui/ToastNotification";

import {
  useMigrateCommit,
  useMigratePreview,
} from "../hooks/use-migrate-workflow";
import { useEditorStore } from "../store/editor-store";
import type { WorkflowGraphResponse } from "../types";
import { MigrationPreviewModal } from "./MigrationPreviewModal";

export interface MigrationBannerProps {
  automationId: string;
}

export function MigrationBanner({ automationId }: MigrationBannerProps) {
  const [preview, setPreview] = useState<WorkflowGraphResponse | null>(null);
  const [commitError, setCommitError] = useState<Error | null>(null);

  const dirty = useEditorStore((s) => s.dirty);
  const previewMutation = useMigratePreview(automationId);
  const commitMutation = useMigrateCommit(automationId);

  const busy = previewMutation.isPending || commitMutation.isPending;

  const handlePreview = async () => {
    setCommitError(null);
    try {
      const result = await previewMutation.mutateAsync();
      setPreview(result);
    } catch (err) {
      showToast.error(
        "Cannot preview migration",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleConfirm = async () => {
    setCommitError(null);
    try {
      await commitMutation.mutateAsync();
      setPreview(null);
    } catch (err) {
      // Keep the modal open so the user can read the error and
      // retry without re-running the preview.
      setCommitError(err instanceof Error ? err : new Error("Unknown error"));
    }
  };

  const handleCancel = () => {
    setPreview(null);
    setCommitError(null);
  };

  return (
    <>
      <div className="shrink-0 flex items-center gap-2 px-3 py-2 border-b border-amber-500/40 bg-amber-500/10 text-xs">
        <AlertTriangle size={13} className="text-amber-500 shrink-0" />
        <div className="flex-1 min-w-0 text-amber-700 dark:text-amber-300">
          <span className="font-semibold">Legacy V1 workflow.</span>{" "}
          {dirty ? (
            <>
              Save your changes first — saving converts the workflow to
              V2 automatically.
            </>
          ) : (
            <>
              Migrate to the graph format to unlock parallel execution
              and versioned runs.
            </>
          )}
        </div>
        <Button
          size="sm"
          variant="outline"
          onClick={handlePreview}
          disabled={busy || dirty}
          title={
            dirty
              ? "Save your changes first; saving converts to V2"
              : "Preview and confirm V1 → V2 migration"
          }
          className="h-7 gap-1.5 text-xs border-amber-500/40 hover:bg-amber-500/20"
        >
          {previewMutation.isPending && (
            <Loader2 size={11} className="animate-spin" />
          )}
          {previewMutation.isPending ? "Preparing…" : "Migrate to V2"}
        </Button>
      </div>

      {preview && (
        <MigrationPreviewModal
          preview={preview}
          committing={commitMutation.isPending}
          commitError={commitError}
          onConfirm={handleConfirm}
          onCancel={handleCancel}
        />
      )}
    </>
  );
}

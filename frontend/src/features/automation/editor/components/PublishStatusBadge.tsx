// frontend/src/features/automation/editor/components/PublishStatusBadge.tsx

"use client";

/**
 * Small status chip that tells the user which workflow version the
 * automation is currently executing.
 *
 * Three states
 * ------------
 *   * "v3 active" — the version being executed is the latest saved
 *     one. Green. No action needed.
 *   * "v3 draft · v2 active" — a newer version has been saved but
 *     not published. Amber. The Activate button (in the toolbar)
 *     promotes it.
 *   * Hidden — the backend does not expose publish-status (older
 *     deployment) or the automation has no graph yet.
 *
 * Reads from `usePublishStatus`, which caches for 15 s and refreshes
 * on save + activate. The badge never triggers a network call on
 * its own.
 */

import { CheckCircle2, GitBranch } from "lucide-react";

import { usePublishStatus } from "../hooks/use-publish-status";

export interface PublishStatusBadgeProps {
  automationId: string;
  /** Fallback version shown when publish-status is not available. */
  fallbackVersion?: number | null;
}

export function PublishStatusBadge({
  automationId,
  fallbackVersion,
}: PublishStatusBadgeProps) {
  const { status, isSupported } = usePublishStatus(automationId);

  // Not supported by this backend — render the plain version label
  // so the user at least sees the graph version.
  if (!isSupported) {
    if (typeof fallbackVersion !== "number") return null;
    return (
      <span className="text-[10px] px-1.5 py-0.5 rounded bg-muted text-muted-foreground font-mono">
        v{fallbackVersion}
      </span>
    );
  }

  if (!status) return null;

  const { active_version, latest_version, is_published } = status;

  // Case 1: No V2 graph saved yet (latest_version === null).
  //
  // This is the state right after creating an automation — the row
  // has `workflow_version = 1` (the V1 default) but no V2 versions
  // exist. Showing "v draft · v1 active" would be confusing. Instead
  // show a neutral "not built" chip that tells the user what to do.
  if (latest_version === null) {
    return (
      <span
        className="text-[10px] px-1.5 py-0.5 rounded bg-muted text-muted-foreground font-medium inline-flex items-center gap-1"
        title="Build the workflow on the canvas, then press Ctrl+S to save the first version."
      >
        <GitBranch size={9} />
        Not built yet
      </span>
    );
  }

  // Case 2: Latest version is the active one — published and clean.
  if (is_published && active_version !== null) {
    return (
      <span
        className="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 font-medium inline-flex items-center gap-1"
        title="This is the version triggers execute."
      >
        <CheckCircle2 size={9} />
        v{active_version} active
      </span>
    );
  }

  // Case 3: A newer version exists than the one being executed.
  // The Activate button (in the toolbar) will promote it.
  return (
    <span
      className="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-700 dark:text-amber-300 font-medium inline-flex items-center gap-1"
      title={`Saved: v${latest_version} · Active: v${active_version ?? "?"}`}
    >
      <GitBranch size={9} />
      {active_version !== null ? (
        <>
          v{latest_version} draft · v{active_version} active
        </>
      ) : (
        <>v{latest_version} draft</>
      )}
    </span>
  );
}

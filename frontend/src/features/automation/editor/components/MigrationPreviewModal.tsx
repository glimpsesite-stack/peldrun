// frontend/src/features/automation/editor/components/MigrationPreviewModal.tsx

"use client";

/**
 * Confirmation dialog for the V1 → V2 migration.
 *
 * Shows a summary of what will be created (node count, edge count,
 * target version) and — most importantly — the distinct node types
 * present in the converted graph. That last detail is what allows a
 * user to sanity-check the conversion before committing: if a V1
 * "parallel" step was silently dropped, it becomes visible here as
 * a missing type.
 *
 * The modal renders in a fixed overlay so it works regardless of
 * the surrounding layout. Pressing Escape or clicking the backdrop
 * cancels, matching the browser-native dialog convention.
 */

import { AlertCircle, ArrowRight, Loader2 } from "lucide-react";

import { useEffect } from "react";

import { Button } from "@/components/ui/button";

import type { WorkflowGraphResponse } from "../types";

export interface MigrationPreviewModalProps {
  preview: WorkflowGraphResponse;
  committing: boolean;
  commitError: Error | null;
  onConfirm: () => void;
  onCancel: () => void;
}

export function MigrationPreviewModal({
  preview,
  committing,
  commitError,
  onConfirm,
  onCancel,
}: MigrationPreviewModalProps) {
  // Escape cancels — but not while the commit is in flight, since
  // the mutation cannot be cancelled mid-request.
  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !committing) {
        event.preventDefault();
        onCancel();
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [committing, onCancel]);

  const typeCounts = new Map<string, number>();
  for (const node of preview.nodes) {
    typeCounts.set(node.type_id, (typeCounts.get(node.type_id) ?? 0) + 1);
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="migration-modal-title"
      onClick={(e) => {
        if (e.target === e.currentTarget && !committing) onCancel();
      }}
    >
      <div className="bg-background rounded-lg shadow-xl max-w-md w-full border border-border">
        <div className="p-4 border-b border-border">
          <h2
            id="migration-modal-title"
            className="text-base font-semibold text-foreground"
          >
            Migrate to Graph Format V2
          </h2>
          <p className="text-xs text-muted-foreground mt-1 leading-relaxed">
            Your V1 workflow will be converted to a new V2 version. The
            original V1 version is preserved and remains queryable but
            will no longer be active.
          </p>
        </div>

        <div className="p-4 space-y-4">
          <div>
            <div className="text-[10px] uppercase font-semibold text-muted-foreground tracking-wide mb-1.5">
              Will create
            </div>
            <div className="flex items-center gap-2 text-sm">
              <span>
                <span className="font-semibold text-foreground">
                  {preview.nodes.length}
                </span>{" "}
                <span className="text-muted-foreground">
                  node{preview.nodes.length === 1 ? "" : "s"}
                </span>
              </span>
              <span className="text-muted-foreground">·</span>
              <span>
                <span className="font-semibold text-foreground">
                  {preview.edges.length}
                </span>{" "}
                <span className="text-muted-foreground">
                  edge{preview.edges.length === 1 ? "" : "s"}
                </span>
              </span>
              <ArrowRight
                size={12}
                className="text-muted-foreground mx-1"
              />
              <span className="font-mono text-xs text-foreground">
                v{preview.version}
              </span>
            </div>
          </div>

          {typeCounts.size > 0 && (
            <div>
              <div className="text-[10px] uppercase font-semibold text-muted-foreground tracking-wide mb-1.5">
                Node types
              </div>
              <ul className="text-xs space-y-0.5 max-h-32 overflow-y-auto rounded border border-border/60 bg-muted/30 p-2">
                {Array.from(typeCounts.entries()).map(
                  ([typeId, count]) => (
                    <li
                      key={typeId}
                      className="flex items-center justify-between gap-2"
                    >
                      <span className="font-mono text-muted-foreground truncate">
                        {typeId}
                      </span>
                      <span className="text-foreground shrink-0 tabular-nums">
                        ×{count}
                      </span>
                    </li>
                  ),
                )}
              </ul>
            </div>
          )}

          {commitError && (
            <div className="flex items-start gap-1.5 rounded border border-destructive/30 bg-destructive/5 p-2 text-xs text-destructive">
              <AlertCircle size={12} className="mt-0.5 shrink-0" />
              <span className="break-words">{commitError.message}</span>
            </div>
          )}
        </div>

        <div className="p-4 border-t border-border flex justify-end gap-2">
          <Button
            variant="ghost"
            size="sm"
            onClick={onCancel}
            disabled={committing}
          >
            Cancel
          </Button>
          <Button
            size="sm"
            onClick={onConfirm}
            disabled={committing}
            className="gap-1.5"
          >
            {committing && <Loader2 size={12} className="animate-spin" />}
            {committing ? "Migrating…" : "Confirm Migration"}
          </Button>
        </div>
      </div>
    </div>
  );
}

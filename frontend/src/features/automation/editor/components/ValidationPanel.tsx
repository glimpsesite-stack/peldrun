// frontend/src/features/automation/editor/components/ValidationPanel.tsx

"use client";

/**
 * Bottom-anchored drawer that lists validation findings.
 *
 * Rendering rule
 * --------------
 *   * `result.valid && result.findings.length === 0` — thin green
 *     banner that auto-dismisses on next edit (the parent closes it
 *     when it calls `onClose`; this component just renders).
 *   * Otherwise — expandable panel with severity colouring and
 *     clickable `node_id` that selects the offending node.
 *
 * The panel floats above the canvas (`absolute bottom-3 left-3
 * right-3`) so that opening it does not shift the canvas layout —
 * zoom and pan are preserved while the user investigates findings.
 */

import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  Info,
  X,
} from "lucide-react";

import { useEditorStore } from "../store/editor-store";
import type {
  Severity,
  ValidateResponse,
  ValidationFinding,
} from "../types";

const SEVERITY_META: Record<
  Severity,
  {
    icon: typeof AlertCircle;
    iconClass: string;
    bg: string;
    border: string;
    label: string;
  }
> = {
  error: {
    icon: AlertCircle,
    iconClass: "text-destructive",
    bg: "bg-destructive/10",
    border: "border-destructive/40",
    label: "Error",
  },
  warning: {
    icon: AlertTriangle,
    iconClass: "text-amber-500",
    bg: "bg-amber-500/10",
    border: "border-amber-500/40",
    label: "Warning",
  },
  info: {
    icon: Info,
    iconClass: "text-blue-500",
    bg: "bg-blue-500/10",
    border: "border-blue-500/40",
    label: "Info",
  },
};

export interface ValidationPanelProps {
  result: ValidateResponse;
  onClose: () => void;
}

export function ValidationPanel({ result, onClose }: ValidationPanelProps) {
  const selectNode = useEditorStore((s) => s.selectNode);
  const selectEdge = useEditorStore((s) => s.selectEdge);

  if (result.valid && result.findings.length === 0) {
    return (
      <div className="absolute bottom-3 left-3 right-3 z-20 flex items-center gap-2 rounded-md border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs shadow-sm backdrop-blur-sm">
        <CheckCircle2 size={14} className="text-emerald-500 shrink-0" />
        <span className="text-emerald-700 dark:text-emerald-300 flex-1">
          Workflow is valid — no issues found.
        </span>
        <button
          type="button"
          onClick={onClose}
          className="text-muted-foreground hover:text-foreground"
          aria-label="Dismiss"
        >
          <X size={13} />
        </button>
      </div>
    );
  }

  const errors = result.findings.filter((f) => f.severity === "error");
  const warnings = result.findings.filter((f) => f.severity === "warning");
  const infos = result.findings.filter((f) => f.severity === "info");

  const handleJump = (finding: ValidationFinding) => {
    if (finding.node_id) {
      selectNode(finding.node_id);
    } else if (finding.edge_id) {
      selectEdge(finding.edge_id);
    }
  };

  const headerBg =
    errors.length > 0
      ? SEVERITY_META.error.bg
      : warnings.length > 0
        ? SEVERITY_META.warning.bg
        : SEVERITY_META.info.bg;
  const headerBorder =
    errors.length > 0
      ? SEVERITY_META.error.border
      : warnings.length > 0
        ? SEVERITY_META.warning.border
        : SEVERITY_META.info.border;

  return (
    <div
      className={`absolute bottom-3 left-3 right-3 z-20 max-h-[45vh] flex flex-col rounded-md border ${headerBorder} bg-background shadow-md overflow-hidden`}
    >
      <div className={`shrink-0 flex items-center gap-2 px-3 py-2 ${headerBg}`}>
        {errors.length > 0 ? (
          <AlertCircle size={14} className="text-destructive shrink-0" />
        ) : warnings.length > 0 ? (
          <AlertTriangle size={14} className="text-amber-500 shrink-0" />
        ) : (
          <Info size={14} className="text-blue-500 shrink-0" />
        )}
        <div className="flex-1 text-xs font-semibold">
          {errors.length > 0 && (
            <span className="text-destructive">
              {errors.length} error{errors.length === 1 ? "" : "s"}
            </span>
          )}
          {errors.length > 0 && (warnings.length > 0 || infos.length > 0) && (
            <span className="text-muted-foreground mx-1.5">·</span>
          )}
          {warnings.length > 0 && (
            <span className="text-amber-600 dark:text-amber-400">
              {warnings.length} warning{warnings.length === 1 ? "" : "s"}
            </span>
          )}
          {warnings.length > 0 && infos.length > 0 && (
            <span className="text-muted-foreground mx-1.5">·</span>
          )}
          {infos.length > 0 && (
            <span className="text-blue-600 dark:text-blue-400">
              {infos.length} info
            </span>
          )}
        </div>
        <button
          type="button"
          onClick={onClose}
          className="text-muted-foreground hover:text-foreground shrink-0"
          aria-label="Close"
        >
          <X size={13} />
        </button>
      </div>

      <div className="flex-1 overflow-y-auto min-h-0">
        {result.findings.map((finding, idx) => {
          const meta = SEVERITY_META[finding.severity];
          const Icon = meta.icon;
          const interactive = Boolean(finding.node_id || finding.edge_id);
          return (
            <button
              key={`${finding.code}-${idx}`}
              type="button"
              onClick={() => handleJump(finding)}
              disabled={!interactive}
              className={`w-full text-left flex items-start gap-2 px-3 py-2 border-t border-border/50 ${
                interactive
                  ? "hover:bg-muted/50 cursor-pointer"
                  : "cursor-default"
              }`}
            >
              <Icon size={13} className={`${meta.iconClass} shrink-0 mt-0.5`} />
              <div className="flex-1 min-w-0">
                <div className="text-xs text-foreground leading-snug">
                  {finding.message}
                </div>
                <div className="text-[10px] text-muted-foreground font-mono mt-0.5 flex items-center gap-2">
                  <span>{finding.code}</span>
                  {finding.node_id && (
                    <span className="text-muted-foreground/70">
                      node: {finding.node_id}
                    </span>
                  )}
                  {finding.edge_id && (
                    <span className="text-muted-foreground/70">
                      edge: {finding.edge_id}
                    </span>
                  )}
                </div>
              </div>
              {interactive && (
                <span className="text-[10px] text-muted-foreground shrink-0 self-center">
                  jump →
                </span>
              )}
            </button>
          );
        })}
      </div>
    </div>
  );
}

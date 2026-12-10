// frontend/src/features/automation/editor/components/nodes/NodeShell.tsx

"use client";

/**
 * Shared visual wrapper for every node component.
 *
 * Handles (inputs/outputs) are placed by each node individually —
 * they must be siblings of `<NodeShell>`, not children — because
 * React Flow positions them absolutely relative to the node's
 * outermost container. Putting a `<Handle>` inside the shell would
 * attach it to the shell's inner padding box instead of the node
 * border, which produces a visually offset connector.
 *
 * The shell is intentionally minimal: an icon, a label, an optional
 * subtitle, and a slot for extra content. Specific node types
 * (Condition, Action, …) customise via these props — they should
 * not fork the shell.
 */

import type { ComponentType, ReactNode, SVGProps } from "react";

export type NodeIconComponent = ComponentType<
  SVGProps<SVGSVGElement> & { size?: number | string }
>;

export interface NodeShellProps {
  icon: NodeIconComponent;
  /** Primary label shown in the header, e.g. "Send Telegram Message". */
  label: string;
  /**
   * Short summary shown below the header (e.g. the configured field
   * or message preview). Keep it to a single line — long text is
   * clamped with a CSS ellipsis.
   */
  subtitle?: string;
  /** Whether the node is currently selected on the canvas. */
  selected?: boolean;
  /** Whether the node is disabled — dimmed but still selectable. */
  disabled?: boolean;
  /** Extra content rendered below the header/subtitle row. */
  children?: ReactNode;
  /** Optional className for one-off overrides (use sparingly). */
  className?: string;
}

export function NodeShell({
  icon: Icon,
  label,
  subtitle,
  selected,
  disabled,
  children,
  className,
}: NodeShellProps) {
  return (
    <div
      className={[
        "rounded-lg border bg-card shadow-md",
        "min-w-[180px] max-w-[260px]",
        selected ? "ring-1 ring-muted border-rb/30" : "border-card",
        disabled ? "opacity-50" : "",
        className ?? "",
      ]
        .filter(Boolean)
        .join(" ")}
    >
      <div className="flex items-center gap-2 px-3 py-2">
        <Icon size={14} className="text-muted-foreground shrink-0" />
        <span className="text-xs font-semibold truncate text-black">{label}</span>
      </div>
      {subtitle && (
        <div className="px-3 pb-2 text-[11px] text-muted-foreground leading-tight truncate">
          {subtitle}
        </div>
      )}
      {children}
    </div>
  );
}

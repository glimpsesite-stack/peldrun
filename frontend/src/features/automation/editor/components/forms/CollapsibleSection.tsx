// frontend/src/features/automation/editor/components/forms/CollapsibleSection.tsx

"use client";

/**
 * Small collapsible container used to tuck "advanced" fields
 * below the primary parameters.
 *
 * Deliberately dependency-free (no Radix) — the semantics are
 * identical to a plain <details>/<summary>, and pulling Radix in
 * here would mean another imported primitive for zero user
 * benefit. State is local so the panel can reset it when the
 * selected node changes (the parent keys `NodeForm` on node id).
 */

import { ChevronRight } from "lucide-react";
import { useState, type ReactNode } from "react";

export interface CollapsibleSectionProps {
  title: string;
  count: number;
  defaultOpen?: boolean;
  children: ReactNode;
}

export function CollapsibleSection({
  title,
  count,
  defaultOpen = false,
  children,
}: CollapsibleSectionProps) {
  const [open, setOpen] = useState(defaultOpen);

  return (
    <div className="rounded-md border border-border">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        className="w-full flex items-center gap-1.5 px-2 py-1.5 text-left hover:bg-muted/40 rounded-t-md"
        aria-expanded={open}
      >
        <ChevronRight
          size={11}
          className={`shrink-0 text-muted-foreground transition-transform ${
            open ? "rotate-90" : ""
          }`}
        />
        <span className="text-[11px] font-semibold text-foreground uppercase tracking-wide">
          {title}
        </span>
        <span className="flex-1" />
        <span className="text-[10px] text-muted-foreground">{count}</span>
      </button>
      {open && (
        <div className="px-2 pb-2 pt-2 space-y-3 border-t border-border">
          {children}
        </div>
      )}
    </div>
  );
}

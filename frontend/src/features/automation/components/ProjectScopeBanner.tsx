// frontend/src/features/automation/components/ProjectScopeBanner.tsx

"use client";

/**
 * Explains the project scope boundary.
 *
 * Shown at the top of every project automation page. Users
 * switching from the global Automations section often wonder why
 * Schedules/Approvals/Inbox live elsewhere; this banner answers
 * that once, above the tabs, and links directly to the global
 * version of each.
 *
 * Rendered with `role="note"` for assistive tech; visually muted so
 * it never competes with the page content.
 */

import Link from "next/link";
import { Info, ArrowUpRight } from "lucide-react";

interface Props {
  projectName?: string | null;
}

export function ProjectScopeBanner({ projectName }: Props) {
  return (
    <div
      role="note"
      className="border-b border-border bg-muted/30 px-4 py-2 text-xs text-muted-foreground flex items-center gap-2 flex-wrap"
    >
      <Info size={12} className="shrink-0" />
      <span>
        Showing automations scoped to{" "}
        <strong className="text-foreground">
          {projectName ?? "this project"}
        </strong>
        . Schedules, approvals, and inbox events are cross-project and
        live under the global Automations menu.
      </span>
      <Link
        href="/automations"
        className="ml-auto inline-flex items-center gap-0.5 text-primary hover:underline"
      >
        Global Automations <ArrowUpRight size={10} />
      </Link>
    </div>
  );
}

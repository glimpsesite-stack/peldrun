// frontend/src/app/projects/[projectId]/automation/page.tsx

"use client";

/**
 * Project automations landing page.
 *
 * Layout: stats strip (three cards from `ProjectAutomationStats`)
 * followed by the shared automations list shell scoped to this
 * project. Both sections live on the same route so the user sees
 * "how is this project doing?" and "what automations does it have?"
 * without navigating.
 *
 * The list itself is unchanged from the pre-stats version — the
 * `AutomationsPageShell` is the same component used on the global
 * `/automations` page, so the two views stay visually and
 * behaviorally identical (only the `projectId` prop differs).
 */

import { useParams } from "next/navigation";
import { AutomationsPageShell } from "@/features/automation/components/AutomationsPageShell";
import { ProjectAutomationStats } from "@/features/automation/components/ProjectAutomationStats";
import { useProjectStore } from "@/stores/project-store";

export default function ProjectAutomationsPage() {
  const params = useParams();
  const projectId = params.projectId as string;
  const projectName = useProjectStore((s) => s.projectsById[projectId]?.name);

  return (
    <div>
      <div className="container mx-auto px-4 pt-6 max-w-6xl">
        <ProjectAutomationStats projectId={projectId} />
      </div>
      <AutomationsPageShell
        projectId={projectId}
        title={
          projectName ? `${projectName} — Automations` : "Project Automations"
        }
        description="Automations scoped to this project. Global automations live under the main Automations menu."
      />
    </div>
  );
}

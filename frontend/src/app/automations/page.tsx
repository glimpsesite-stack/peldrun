// frontend/src/app/automations/page.tsx

"use client";

/**
 * Global automations list.
 *
 * The backend scopes this query to global automations because we
 * do NOT pass `project_id`. Project-scoped automations live under
 * `/projects/[projectId]/automation`.
 */

import { AutomationsPageShell } from "@/features/automation/components/AutomationsPageShell";

export default function AutomationsPage() {
  return <AutomationsPageShell />;
}

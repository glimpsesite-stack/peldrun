// frontend/src/features/automation/lib/use-project-options.ts

"use client";

/**
 * Normalised project options for pickers inside the automation UI.
 *
 * The project store exposes its data via `projectsById` +
 * `projectOrder` (the project's real shape, seen in
 * `frontend/src/stores/project-store.ts`). This hook derives a
 * stable, ordered list of `{ id, name }` tuples.
 *
 * IMPORTANT: We subscribe to the two primitive store slices
 * separately and derive the array with `useMemo`. Returning a fresh
 * array directly from a Zustand selector makes React's
 * `useSyncExternalStore` see a new reference on every render,
 * which caused an infinite loop. The pattern here is the canonical
 * fix — stable inputs, memoized output.
 *
 * The reserved `default_project` is excluded by default — it is a
 * backend-internal container and does not belong in a scope picker.
 * Pass `includeDefault = true` if a caller really needs it.
 */

import { useMemo } from "react";

import {
  DEFAULT_PROJECT_ID,
  useProjectStore,
} from "@/stores/project-store";

export interface ProjectOption {
  id: string;
  name: string;
}

export function useProjectOptions(
  includeDefault = false,
): ProjectOption[] {
  const projectsById = useProjectStore((s) => s.projectsById);
  const projectOrder = useProjectStore((s) => s.projectOrder);

  return useMemo(() => {
    const out: ProjectOption[] = [];
    for (const id of projectOrder) {
      if (!includeDefault && id === DEFAULT_PROJECT_ID) continue;
      const project = projectsById[id];
      if (project) {
        out.push({ id: project.id, name: project.name });
      }
    }
    return out;
  }, [projectsById, projectOrder, includeDefault]);
}

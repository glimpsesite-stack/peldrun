// frontend/src/features/automation/editor/api/query-keys.ts

/**
 * Centralized React Query keys for the Automation V2 editor.
 *
 * Keeping every key in one place prevents accidental duplicate
 * caches and makes bulk invalidation (e.g. after a save) a one-line
 * change.
 *
 * Hierarchy
 * ---------
 *   ["automation-v2"]                           — root
 *     ["automation-v2", "nodes"]                 — full catalog
 *     ["automation-v2", "nodes", typeId]         — one node
 *     ["automation-v2", "nodes", "categories"]   — category list
 *     ["automation-v2", "graph", automationId]   — one graph
 *     ["automation-v2", "run", runId]            — one run state
 */

import type { NodeListQuery } from "./client";

export const editorKeys = {
  all: ["automation-v2"] as const,

  nodes: {
    root: () => [...editorKeys.all, "nodes"] as const,
    list: (params: NodeListQuery = {}) =>
      [...editorKeys.nodes.root(), "list", params] as const,
    detail: (typeId: string, version?: number) =>
      [...editorKeys.nodes.root(), "detail", typeId, version ?? null] as const,
    categories: () => [...editorKeys.nodes.root(), "categories"] as const,
  },

  graph: {
    root: () => [...editorKeys.all, "graph"] as const,
    byAutomation: (automationId: string) =>
      [...editorKeys.graph.root(), automationId] as const,
  },

  run: {
    root: () => [...editorKeys.all, "run"] as const,
    byId: (runId: string) => [...editorKeys.run.root(), runId] as const,
  },

  publishStatus: {
    byAutomation: (automationId: string) =>
      [...editorKeys.graph.byAutomation(automationId), "publish-status"] as const,
  },
};

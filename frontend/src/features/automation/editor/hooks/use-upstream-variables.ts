// frontend/src/features/automation/editor/hooks/use-upstream-variables.ts

"use client";

/**
 * React wrapper around `computeUpstreamVariables`.
 *
 * Memoized so the picker does not recompute the BFS on every
 * keystroke. The dependency set covers every input the computation
 * consumes: the node being edited, the graph topology, and the
 * catalog definitions.
 */

import { useMemo } from "react";

import { computeUpstreamVariables } from "../lib/upstream-variables";
import { useEditorStore } from "../store/editor-store";
import { useNodeCatalog } from "./use-node-catalog";
import type { VariableGroup } from "../lib/upstream-variables";

export function useUpstreamVariables(
  nodeId: string | null,
): VariableGroup[] {
  const nodes = useEditorStore((s) => s.nodes);
  const edges = useEditorStore((s) => s.edges);
  const { nodesByTypeId } = useNodeCatalog();

  return useMemo(() => {
    if (!nodeId) return [];
    return computeUpstreamVariables(nodeId, nodes, edges, nodesByTypeId);
  }, [nodeId, nodes, edges, nodesByTypeId]);
}

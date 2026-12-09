// frontend/src/features/automation/editor/hooks/use-connected-ports.ts

"use client";

/**
 * Returns the set of input-port handles that currently have at
 * least one incoming edge on the given node.
 *
 * Used by `NodeConfigPanel` to render a "from port" badge on
 * parameters whose executor honours the port over the parameter
 * (e.g. `agent.run.allowed_tools` is overridden by the `tools`
 * port when connected).
 *
 * Computing from `edges` rather than from node data keeps the UI
 * in sync with what the graph compiler will actually see at
 * execution time — the widget does not need to duplicate the
 * override rule.
 */

import { useMemo } from "react";

import { useEditorStore } from "../store/editor-store";

export function useConnectedTargetPorts(nodeId: string): Set<string> {
  const edges = useEditorStore((s) => s.edges);
  return useMemo(() => {
    const ports = new Set<string>();
    for (const edge of edges) {
      if (
        edge.target === nodeId &&
        typeof edge.targetHandle === "string"
      ) {
        ports.add(edge.targetHandle);
      }
    }
    return ports;
  }, [edges, nodeId]);
}

// frontend/src/features/automation/editor/lib/graph-layout.ts

"use client";

/**
 * Auto-layout for the workflow graph using ELK.js.
 *
 * Strategy
 * --------
 * ELK is a large library (~500 KB), so it is loaded lazily the first
 * time `computeLayout` runs. Users who never click "Auto Layout"
 * never download it, keeping the initial editor bundle lean.
 *
 * Layout semantics
 * ----------------
 *   * Direction is `RIGHT` (left → right), matching the visual
 *     convention used by n8n, Zapier, Make, etc.
 *   * Node dimensions come from React Flow's measurement data
 *     (`node.measured`) when available; otherwise, a conservative
 *     default is used so that unmeasured nodes still get a
 *     non-overlapping position.
 *   * The graph is NOT modified — only positions are returned. The
 *     caller decides how to apply them (in our case, via the
 *     editor store's `onNodesChange`, so the change is undoable).
 */

import type { Edge, Node } from "@xyflow/react";

const DEFAULT_NODE_WIDTH = 220;
const DEFAULT_NODE_HEIGHT = 90;

export interface LayoutPosition {
  id: string;
  position: { x: number; y: number };
}

interface ElkChild {
  id: string;
  width: number;
  height: number;
  x?: number;
  y?: number;
}

interface ElkLayoutResult {
  children?: ElkChild[];
}

interface ElkInstance {
  layout: (graph: unknown) => Promise<ElkLayoutResult>;
}

let elkInstancePromise: Promise<ElkInstance> | null = null;

async function getElk(): Promise<ElkInstance> {
  if (!elkInstancePromise) {
    elkInstancePromise = import("elkjs/lib/elk.bundled.js").then(
      (mod) => {
        // The bundled build ships the class as the default export in
        // both CJS and ESM — access accordingly.
        const Ctor =
          (mod as { default?: unknown }).default ??
          (mod as unknown as { ELK?: unknown }).ELK;
        if (typeof Ctor !== "function") {
          throw new Error("ELK constructor not found in bundled module.");
        }
        return new (Ctor as new () => ElkInstance)();
      },
    );
  }
  return elkInstancePromise;
}

/**
 * Computes a left-to-right layered layout for the given nodes/edges.
 *
 * Returns an array of `{ id, position }` pairs to be applied to the
 * editor store. Preserves node identity — does not add, remove, or
 * reorder nodes.
 *
 * Throws if the layout engine fails. Callers are expected to catch
 * and surface a toast; failure is non-fatal (the graph simply keeps
 * its current positions).
 */
export async function computeLayout(
  nodes: Node[],
  edges: Edge[],
): Promise<LayoutPosition[]> {
  if (nodes.length === 0) return [];

  const elk = await getElk();

  const children = nodes.map((node) => {
    const measured = node.measured as
      | { width?: number; height?: number }
      | undefined;
    return {
      id: node.id,
      width: measured?.width ?? node.width ?? DEFAULT_NODE_WIDTH,
      height: measured?.height ?? node.height ?? DEFAULT_NODE_HEIGHT,
    };
  });

  const elkEdges = edges.map((edge) => ({
    id: edge.id,
    sources: [edge.source],
    targets: [edge.target],
  }));

  const result = await elk.layout({
    id: "root",
    layoutOptions: {
      "elk.algorithm": "layered",
      "elk.direction": "RIGHT",
      "elk.spacing.nodeNode": "48",
      "elk.layered.spacing.nodeNodeBetweenLayers": "96",
      "elk.layered.spacing.edgeNodeBetweenLayers": "24",
      "elk.layered.nodePlacement.strategy": "NETWORK_SIMPLEX",
      "elk.layered.considerModelOrder.strategy": "NODES_AND_EDGES",
    },
    children,
    edges: elkEdges,
  });

  const childrenById = new Map<string, ElkChild>();
  for (const child of result.children ?? []) {
    childrenById.set(child.id, child);
  }

  const positions: LayoutPosition[] = [];
  for (const node of nodes) {
    const el = childrenById.get(node.id);
    if (!el) continue;
    positions.push({
      id: node.id,
      position: { x: el.x ?? 0, y: el.y ?? 0 },
    });
  }

  return positions;
}

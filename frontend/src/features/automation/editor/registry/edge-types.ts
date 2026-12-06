// frontend/src/features/automation/editor/registry/edge-types.ts

/**
 * React Flow edge type registry.
 *
 * Module-scope constant — MUST NOT be defined inside a React
 * component. React Flow compares `edgeTypes` by reference on every
 * render; a fresh object each render causes edges to remount,
 * losing animation state and (for custom edges) local component
 * state.
 */

import type { EdgeTypes } from "@xyflow/react";

import { WorkflowEdge } from "../components/edges/WorkflowEdge";

export const edgeTypes: EdgeTypes = {
  workflow: WorkflowEdge,
};

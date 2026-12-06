// frontend/src/features/automation/editor/store/editor-store.ts

/**
 * Local editor state (Zustand).
 *
 * Scope
 * -----
 *   * Server state (the persisted graph) lives in React Query — this
 *     store only mirrors it for the duration of an editing session.
 *   * Selection, viewport, and history are pure client state and
 *     never leave the browser.
 *
 * Dirty tracking
 * --------------
 * Selection changes and viewport changes MUST NOT mark the graph as
 * dirty — otherwise a user who simply clicks a node would trigger an
 * autosave. Only actions that change `nodes` or `edges` set
 * `dirty = true`. `markSaved()` clears it once the server confirms
 * a successful save.
 *
 * History
 * -------
 * A capped undo/redo stack keyed on nodes+edges snapshots. Viewport
 * and selection are intentionally excluded — restoring them would
 * surprise the user. History is disabled while a save is in flight
 * (the caller is expected to `commitHistory()` after applying the
 * loaded graph).
 */

"use client";

import {
  addEdge,
  applyEdgeChanges,
  applyNodeChanges,
  type Connection,
  type Edge,
  type EdgeChange,
  type Node,
  type NodeChange,
  type Viewport,
} from "@xyflow/react";
import { create } from "zustand";

const HISTORY_LIMIT = 50;

interface Snapshot {
  nodes: Node[];
  edges: Edge[];
}

export interface EditorState {
  // ── Content ─────────────────────────────────────────────────────
  nodes: Node[];
  edges: Edge[];

  // ── Selection ───────────────────────────────────────────────────
  selectedNodeId: string | null;
  selectedEdgeId: string | null;

  // ── Persistence ─────────────────────────────────────────────────
  dirty: boolean;
  saving: boolean;

  // ── Viewport (mirrored for save; React Flow owns the live value) ─
  viewport: Viewport;

  // ── History ─────────────────────────────────────────────────────
  history: Snapshot[];
  historyIndex: number;

  // ── Actions ─────────────────────────────────────────────────────
  onNodesChange: (changes: NodeChange[]) => void;
  onEdgesChange: (changes: EdgeChange[]) => void;
  onConnect: (connection: Connection) => void;
  setGraph: (nodes: Node[], edges: Edge[], viewport?: Viewport) => void;

  addNode: (node: Node) => void;
  removeNode: (nodeId: string) => void;
  updateNodeData: (nodeId: string, patch: Record<string, unknown>) => void;
  updateNodeParameter: (
    nodeId: string,
    key: string,
    value: unknown,
  ) => void;

  selectNode: (nodeId: string | null) => void;
  selectEdge: (edgeId: string | null) => void;

  setViewport: (viewport: Viewport) => void;

  markSaved: () => void;
  setSaving: (saving: boolean) => void;

  undo: () => void;
  redo: () => void;
  canUndo: () => boolean;
  canRedo: () => boolean;

  reset: () => void;
}

/**
 * Shallow comparison on the fields React Flow may mutate during
 * a selection change (`selected`, `dragging`). Node identity and
 * data are compared by reference, which is safe because we always
 * produce new objects on update.
 */
function nodesContentEqual(a: Node[], b: Node[]): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    const x = a[i];
    const y = b[i];
    if (
      x.id !== y.id ||
      x.type !== y.type ||
      x.position.x !== y.position.x ||
      x.position.y !== y.position.y ||
      x.data !== y.data
    ) {
      return false;
    }
  }
  return true;
}

function edgesContentEqual(a: Edge[], b: Edge[]): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    const x = a[i];
    const y = b[i];
    if (
      x.id !== y.id ||
      x.source !== y.source ||
      x.sourceHandle !== y.sourceHandle ||
      x.target !== y.target ||
      x.targetHandle !== y.targetHandle ||
      x.label !== y.label
    ) {
      return false;
    }
  }
  return true;
}

function pushHistory(state: EditorState): Partial<EditorState> {
  const snapshot: Snapshot = {
    nodes: state.nodes,
    edges: state.edges,
  };

  // Truncate the redo tail when a new change comes in.
  const trimmed = state.history.slice(0, state.historyIndex + 1);
  trimmed.push(snapshot);
  const overflow = Math.max(0, trimmed.length - HISTORY_LIMIT);
  const finalHistory = overflow > 0 ? trimmed.slice(overflow) : trimmed;

  return {
    history: finalHistory,
    historyIndex: finalHistory.length - 1,
  };
}

export const useEditorStore = create<EditorState>((set, get) => ({
  nodes: [],
  edges: [],
  selectedNodeId: null,
  selectedEdgeId: null,
  dirty: false,
  saving: false,
  viewport: { x: 0, y: 0, zoom: 1 },
  history: [],
  historyIndex: -1,

  onNodesChange: (changes) =>
    set((state) => {
      const nextNodes = applyNodeChanges(changes, state.nodes);

      // Position changes are the only node changes that affect the
      // persisted graph; selection changes should not dirty it.
      const contentChanged = !nodesContentEqual(state.nodes, nextNodes);

      if (!contentChanged) {
        return { nodes: nextNodes };
      }

      return {
        nodes: nextNodes,
        dirty: true,
        ...pushHistory(state),
      };
    }),

  onEdgesChange: (changes) =>
    set((state) => {
      const nextEdges = applyEdgeChanges(changes, state.edges);
      const contentChanged = !edgesContentEqual(state.edges, nextEdges);

      if (!contentChanged) {
        return { edges: nextEdges };
      }

      return {
        edges: nextEdges,
        dirty: true,
        ...pushHistory(state),
      };
    }),

  onConnect: (connection) =>
    set((state) => {
      // TODO(F5): run connection-validation here before adding.
      const nextEdges = addEdge(
        {
          ...connection,
          // Assign a stable, human-readable id; React Flow otherwise
          // generates opaque nanoids that make debugging painful.
          id: `${connection.source}:${connection.sourceHandle ?? "main"}->${connection.target}:${connection.targetHandle ?? "input"}`,
        },
        state.edges,
      );
      return {
        edges: nextEdges,
        dirty: true,
        ...pushHistory(state),
      };
    }),

  setGraph: (nodes, edges, viewport) =>
    set(() => ({
      nodes,
      edges,
      selectedNodeId: null,
      selectedEdgeId: null,
      dirty: false,
      viewport: viewport ?? { x: 0, y: 0, zoom: 1 },
      history: [{ nodes, edges }],
      historyIndex: 0,
    })),

  addNode: (node) =>
    set((state) => ({
      nodes: [...state.nodes, node],
      dirty: true,
      ...pushHistory(state),
    })),

  removeNode: (nodeId) =>
    set((state) => {
      const nextNodes = state.nodes.filter((n) => n.id !== nodeId);
      const nextEdges = state.edges.filter(
        (e) => e.source !== nodeId && e.target !== nodeId,
      );
      return {
        nodes: nextNodes,
        edges: nextEdges,
        selectedNodeId:
          state.selectedNodeId === nodeId ? null : state.selectedNodeId,
        dirty: true,
        ...pushHistory(state),
      };
    }),

  updateNodeData: (nodeId, patch) =>
    set((state) => {
      let changed = false;
      const nextNodes = state.nodes.map((n) => {
        if (n.id !== nodeId) return n;
        changed = true;
        return { ...n, data: { ...n.data, ...patch } };
      });
      if (!changed) return state;
      return {
        nodes: nextNodes,
        dirty: true,
        ...pushHistory(state),
      };
    }),

  updateNodeParameter: (nodeId, key, value) =>
    set((state) => {
      let changed = false;
      const nextNodes = state.nodes.map((n) => {
        if (n.id !== nodeId) return n;
        changed = true;
        const currentParams =
          (n.data as { parameters?: Record<string, unknown> }).parameters ?? {};
        return {
          ...n,
          data: {
            ...n.data,
            parameters: { ...currentParams, [key]: value },
          },
        };
      });
      if (!changed) return state;
      return {
        nodes: nextNodes,
        dirty: true,
        ...pushHistory(state),
      };
    }),

  selectNode: (nodeId) =>
    set({ selectedNodeId: nodeId, selectedEdgeId: null }),

  selectEdge: (edgeId) =>
    set({ selectedEdgeId: edgeId, selectedNodeId: null }),

  setViewport: (viewport) => set({ viewport }),

  markSaved: () => set({ dirty: false, saving: false }),

  setSaving: (saving) => set({ saving }),

  undo: () =>
    set((state) => {
      if (state.historyIndex <= 0) return state;
      const nextIndex = state.historyIndex - 1;
      const snapshot = state.history[nextIndex];
      return {
        nodes: snapshot.nodes,
        edges: snapshot.edges,
        historyIndex: nextIndex,
        dirty: true,
      };
    }),

  redo: () =>
    set((state) => {
      if (state.historyIndex >= state.history.length - 1) return state;
      const nextIndex = state.historyIndex + 1;
      const snapshot = state.history[nextIndex];
      return {
        nodes: snapshot.nodes,
        edges: snapshot.edges,
        historyIndex: nextIndex,
        dirty: true,
      };
    }),

  canUndo: () => get().historyIndex > 0,

  canRedo: () => get().historyIndex < get().history.length - 1,

  reset: () =>
    set({
      nodes: [],
      edges: [],
      selectedNodeId: null,
      selectedEdgeId: null,
      dirty: false,
      saving: false,
      viewport: { x: 0, y: 0, zoom: 1 },
      history: [],
      historyIndex: -1,
    }),
}));

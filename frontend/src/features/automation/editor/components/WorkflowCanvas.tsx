// frontend/src/features/automation/editor/components/WorkflowCanvas.tsx

"use client";

/**
 * The React Flow canvas.
 *
 * Responsibilities
 * ----------------
 *   * Render nodes and edges from the editor store.
 *   * Forward node/edge changes to the store's `onNodesChange` /
 *     `onEdgesChange` handlers, which decide what counts as a
 *     content change (dirty) versus a selection change.
 *   * Wire user actions (connect, select, drag) — not business
 *     logic. Any validation or transformation must happen in the
 *     store or in `lib/`, not here.
 *
 * The component MUST be rendered inside a `<ReactFlowProvider>` so
 * that `useReactFlow()` works in any descendant (e.g. for
 * `screenToFlowPosition` during drag-and-drop in F3).
 */

import {
  Background,
  BackgroundVariant,
  ConnectionLineType,
  Controls,
  MiniMap,
  ReactFlow,
  useReactFlow,
  type Node,
  type NodeMouseHandler,
  type OnConnect,
  type OnEdgesChange,
  type OnNodesChange,
  type ReactFlowInstance,
} from "@xyflow/react";

import "@xyflow/react/dist/style.css";

import { useCallback, useMemo, type DragEvent } from "react";

import { DND_MIME_TYPE } from "../lib/drag-drop";
import { edgeTypes } from "../registry/edge-types";
import { nodeTypes } from "../registry/node-ui-registry";
import { useEditorStore } from "../store/editor-store";
import { useExecutionStore } from "../store/execution-store";
import type { NodeStatus } from "../types";

export interface WorkflowCanvasProps {
  /**
   * Called with the React Flow instance once it is ready. Used by
   * the parent to call imperative methods such as `fitView`.
   */
  onInit?: (instance: ReactFlowInstance) => void;
}

export function WorkflowCanvas({ onInit }: WorkflowCanvasProps) {
  const nodes = useEditorStore((s) => s.nodes);
  const edges = useEditorStore((s) => s.edges);
  const onNodesChange = useEditorStore((s) => s.onNodesChange);
  const onEdgesChange = useEditorStore((s) => s.onEdgesChange);
  const onConnect = useEditorStore((s) => s.onConnect);
  const selectNode = useEditorStore((s) => s.selectNode);
  const selectEdge = useEditorStore((s) => s.selectEdge);
  const addNode = useEditorStore((s) => s.addNode);

  const { screenToFlowPosition } = useReactFlow();

  // ── Execution decorations ─────────────────────────────────────────
  // Both `/test` (sync) and live SSE runs write into the execution
  // store. Derive a decorated node list here so the visual status
  // appears on every node without any per-node component change.
  //
  // The decoration MUST NOT touch the editor store's `nodes` — that
  // would corrupt the persisted graph. We merge into a *derived*
  // array. Position changes triggered by React Flow still apply to
  // the original store nodes via `onNodesChange`, because the store
  // applies changes by node id, not by reference.
  const nodeStates = useExecutionStore((s) => s.nodeStates);

  const decoratedNodes = useMemo(() => {
    if (Object.keys(nodeStates).length === 0) return nodes;

    return nodes.map((node) => {
      const state = nodeStates[node.id];
      if (!state) return node;
      const decoration = decorationFor(state.status);
      if (!decoration) return node;
      return {
        ...node,
        // `outline` rather than `boxShadow`: it does not conflict
        // with a node's own shadow and always paints above siblings.
        style: { ...node.style, ...decoration },
      };
    });
  }, [nodes, nodeStates]);

  /**
   * Accept drops only from our own `NodeLibrary`. Foreign drags
   * (files, links) carry different MIME types and are ignored.
   */
  const handleDragOver = useCallback((event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
  }, []);

  const handleDrop = useCallback(
    (event: DragEvent<HTMLDivElement>) => {
      event.preventDefault();
      const typeId = event.dataTransfer.getData(DND_MIME_TYPE);
      if (!typeId) return;

      // `screenToFlowPosition` accounts for the current pan and
      // zoom, so a drop at screen (x, y) places the node under the
      // cursor regardless of viewport transforms.
      const position = screenToFlowPosition({
        x: event.clientX,
        y: event.clientY,
      });

      // Derive a readable, collision-resistant id: "core_condition_<ts>".
      // The type prefix aids debugging in logs and validation errors.
      const prefix = typeId.replace(/[^a-zA-Z0-9]+/g, "_");
      const id = `${prefix}_${Date.now().toString(36)}`;

      addNode({
        id,
        type: typeId,
        position,
        data: {
          typeId,
          version: 1,
          parameters: {},
          credentialRefs: {},
          retry: null,
          timeoutSeconds: 0,
          disabled: false,
        },
      });
    },
    [addNode, screenToFlowPosition],
  );

  const handleNodeClick = useCallback<NodeMouseHandler<Node>>(
    (_event, node) => {
      selectNode(node.id);
    },
    [selectNode],
  );

  const handlePaneClick = useCallback(() => {
    selectNode(null);
    selectEdge(null);
  }, [selectNode, selectEdge]);

  // React Flow's callback types are identical to what the store
  // expects, so we can hand them over directly. The cast only
  // silences the "readonly array" mismatch between library versions.
  const handleNodesChange: OnNodesChange = (changes) =>
    onNodesChange(changes as Parameters<typeof onNodesChange>[0]);
  const handleEdgesChange: OnEdgesChange = (changes) =>
    onEdgesChange(changes as Parameters<typeof onEdgesChange>[0]);

  const handleConnect: OnConnect = (connection) => onConnect(connection);

  return (
    <div
      className="h-full w-full"
      onDrop={handleDrop}
      onDragOver={handleDragOver}
    >
      <ReactFlow
        nodes={decoratedNodes}
        edges={edges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        onNodesChange={handleNodesChange}
        onEdgesChange={handleEdgesChange}
        onConnect={handleConnect}
        onNodeClick={handleNodeClick}
        onEdgeClick={(_e, edge) => selectEdge(edge.id)}
        onPaneClick={handlePaneClick}
        onInit={onInit}
        connectionLineType={ConnectionLineType.SmoothStep}
        defaultEdgeOptions={{ type: "default" }}
        fitView
        deleteKeyCode={["Backspace", "Delete"]}
        proOptions={{ hideAttribution: true }}
      >
        <Background variant={BackgroundVariant.Dots} gap={16} size={1} />
        <Controls />
        <MiniMap pannable zoomable />
      </ReactFlow>
    </div>
  );
}

/**
 * Visual decoration applied to a React Flow node based on its
 * execution status. `null` means "no decoration" (renders default).
 *
 * Using `outline` instead of `border` keeps the node's own border
 * intact (nodes have their own border styling). Using `outlineOffset`
 * creates a visible gap so the colour reads as a halo, not a frame.
 */
function decorationFor(
  status: NodeStatus,
): React.CSSProperties | null {
  switch (status) {
    case "ready":
      return { outline: "2px solid #3b82f6", outlineOffset: "2px" };
    case "running":
      return {
        outline: "2px solid #3b82f6",
        outlineOffset: "2px",
        opacity: 1,
      };
    case "succeeded":
      return { outline: "2px solid #10b981", outlineOffset: "2px" };
    case "failed":
      return { outline: "2px solid #ef4444", outlineOffset: "2px" };
    case "skipped":
      return { opacity: 0.45 };
    case "pending":
    default:
      return null;
  }
}

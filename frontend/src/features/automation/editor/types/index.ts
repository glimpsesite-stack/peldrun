// frontend/src/features/automation/editor/types/index.ts

/**
 * Barrel export for all editor-related types. Consumers should import
 * from `@/features/automation/editor/types` — never from the
 * individual files directly, so refactoring the internal layout stays
 * a local change.
 */

export type {
  DataType,
  NodeDefinition,
  NodeListResponse,
  PortDefinition,
  PortDirection,
  UISchema,
  UISchemaField,
  UISchemaFieldType,
  UISchemaSelectOption,
} from "./catalog";

export type {
  GraphEdge,
  GraphNode,
  GraphUIMetadata,
  NodePosition,
  WorkflowGraph,
  WorkflowGraphResponse,
} from "./graph";

export type {
  Severity,
  ValidateResponse,
  ValidationFinding,
} from "./validation";

export type {
  EdgeStatus,
  NodeState,
  NodeStatus,
  RunLifecycle,
  RunState,
  SSEEventMap,
  SSEEventNodeStatus,
  SSEEventNotFound,
  SSEEventRunLifecycle,
  SSEEventSnapshot,
  TestResponse,
} from "./execution";

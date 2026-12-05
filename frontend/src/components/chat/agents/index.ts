// frontend/src/components/chat/agents/index.ts
/**
 * Barrel export for the multi-agent UI components.
 *
 * Consumers should import from this folder root rather than from
 * individual files — same convention as the `chat-thread` barrel.
 * This keeps the public surface stable when internal organization
 * changes (e.g. adding a new lane variant or splitting a banner).
 */
export { AgentChip } from "./AgentChip";
export { HandoffBanner } from "./HandoffBanner";
export type { HandoffStatus } from "./HandoffBanner";
export { ActiveAgentsStrip } from "./ActiveAgentsStrip";
export { ChildRunLane } from "./ChildRunLane";

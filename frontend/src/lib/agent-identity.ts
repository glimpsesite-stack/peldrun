// frontend/src/lib/agent-identity.ts
import {
  Bot,
  Code2,
  Search,
  ClipboardList,
  ShieldCheck,
  PenLine,
  BarChart3,
  Palette,
  FlaskConical,
  type LucideIcon,
} from "lucide-react";

/**
 * Visual identity for an agent (name + brand color + icon).
 *
 * Used by `AgentChip`, `HandoffBanner`, and `ActiveAgentsStrip` to
 * render a consistent, recognizable avatar for every agent id —
 * whether it is a built-in Peldrun role or a user-defined specialist.
 *
 * The identity is resolved once per render from the raw id; no global
 * cache is used because lookups are trivially cheap and a cache would
 * need invalidation whenever a user renames a custom agent.
 */
export interface AgentIdentity {
  /** Normalized agent id (lowercased, trimmed). */
  id: string;
  /** Human-readable label. */
  label: string;
  /** CSS color (hex) used for chip background tint and icon stroke. */
  color: string;
  /** Lucide icon component. Never `null` — custom agents fall back to Bot. */
  icon: LucideIcon;
}

/**
 * Built-in agent identities. Keys MUST be lowercase.
 *
 * Order matters only for readability; lookup is O(1). When the backend
 * adds a new built-in agent, add it here so the UI does not fall back
 * to the hash-based color.
 */
const KNOWN: Record<string, Omit<AgentIdentity, "id">> = {
  peldrun: { label: "Coordinator", color: "#6366f1", icon: Bot },
  coder: { label: "Coder", color: "#0ea5e9", icon: Code2 },
  code_architect: { label: "Code Architect", color: "#0ea5e9", icon: Code2 },
  researcher: { label: "Researcher", color: "#10b981", icon: Search },
  deep_researcher: { label: "Deep Researcher", color: "#10b981", icon: Search },
  planner: { label: "Planner", color: "#f59e0b", icon: ClipboardList },
  reviewer: { label: "Reviewer", color: "#ef4444", icon: ShieldCheck },
  writer: { label: "Writer", color: "#ec4899", icon: PenLine },
  analyst: { label: "Analyst", color: "#8b5cf6", icon: BarChart3 },
  data_scientist: { label: "Data Scientist", color: "#8b5cf6", icon: BarChart3 },
  designer: { label: "Designer", color: "#14b8a6", icon: Palette },
  tester: { label: "Tester", color: "#f97316", icon: FlaskConical },
};

const FALLBACK_COLORS = [
  "#0ea5e9",
  "#10b981",
  "#f59e0b",
  "#8b5cf6",
  "#ec4899",
  "#14b8a6",
];

/**
 * Deterministic non-negative hash. `>>> 0` converts the int32 result
 * to uint32 so `% mod` is never negative — a bare `hash % len` would
 * yield negative indices for roughly half of all inputs and silently
 * read `undefined` from the palette.
 */
function hashIndex(value: string, mod: number): number {
  let h = 0;
  for (let i = 0; i < value.length; i++) {
    h = (h * 31 + value.charCodeAt(i)) >>> 0;
  }
  return h % mod;
}

/**
 * Resolve a stable visual identity for any agent id.
 *
 * Resolution order:
 *   1. Exact match in `KNOWN` (after lowercasing and trimming).
 *   2. `prettify(id)` + a color chosen by stable hash + Bot icon.
 *
 * The function is pure and side-effect free; calling it twice for the
 * same id always returns the same visual identity. That stability is
 * what lets React's reconciliation preserve the chip across renders.
 */
export function getAgentIdentity(agentId?: string): AgentIdentity {
  const key = (agentId || "peldrun").toLowerCase().trim();
  const known = KNOWN[key];
  if (known) return { id: key, ...known };

  const pretty = key
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());

  return {
    id: key,
    label: pretty || "Agent",
    color: FALLBACK_COLORS[hashIndex(key, FALLBACK_COLORS.length)],
    icon: Bot,
  };
}

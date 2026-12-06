// frontend/src/lib/delegation/types.ts
/**
 * Delegation config types shared across the composer, menu, and wire payload.
 * Kept in a dedicated module so UI-only fields (`profile`) can be stripped
 * before the config is serialized for the backend.
 */

export type DelegationTier = "economy" | "balanced" | "premium";
export type DelegationProfile = DelegationTier | "custom";

export interface ModelRef {
  provider_id: string;
  model_id: string;
  connection_id?: string;
  reasoning_effort?: string;
}

export interface AgentDelegationPolicy {
  model?: ModelRef;
  tiers?: Partial<Record<DelegationTier, ModelRef>>;
  fallbacks?: ModelRef[];
  max_cost_usd?: number;
}

export interface DelegationConfig {
  version: 1;
  enabled: boolean;
  /** UI-only; stripped before the payload hits the wire. */
  profile: DelegationProfile;
  /** `null` = every eligible specialist is authorized. */
  allowed_agents: string[] | null;
  agents: Record<string, AgentDelegationPolicy>;
  default?: AgentDelegationPolicy;
  smart_routing: boolean;
  default_tier: DelegationTier;
}

/** Mirrors backend `_DELEGATION_LEAD_AGENT_IDS` in peldrun_engine.py. */
export const LEAD_AGENT_IDS = ["peldrun", "lead", "team_lead"] as const;

export const DEFAULT_DELEGATION_CONFIG: DelegationConfig = {
  version: 1,
  enabled: false,
  profile: "custom",
  allowed_agents: null,
  agents: {},
  smart_routing: false,
  default_tier: "balanced",
};

/** Strip UI-only fields before the config goes on the wire. */
export function toWireConfig(cfg: DelegationConfig): Record<string, unknown> {
  const { profile: _profile, ...wire } = cfg;
  return wire;
}

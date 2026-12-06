// frontend/src/lib/delegation/presets.ts
import type { CatalogModel, CatalogProvider } from "./use-model-catalog";
import { blendedPrice } from "./pricing";
import type {
  AgentDelegationPolicy,
  DelegationConfig,
  DelegationTier,
  ModelRef,
} from "./types";

interface PoolEntry {
  provider_id: string;
  model: CatalogModel;
}

// Last-resort name hints, used only when fewer than two models have a
// known price. Once enough priced models exist, tiers follow real cost
// (economy = cheapest, premium = most expensive, balanced = median).
const ECONOMY_HINT = /(mini|flash|haiku|lite|small|nano|\b(?:3|7|8)b\b)/i;
const PREMIUM_HINT = /(opus|ultra|\bpro\b|\bmax\b|large|reasoner|thinking|\b(?:70|405)b\b)/i;

function nameScore(modelId: string): 0 | 1 | 2 {
  if (PREMIUM_HINT.test(modelId)) return 2;
  if (ECONOMY_HINT.test(modelId)) return 0;
  return 1;
}

function buildPool(catalog: CatalogProvider[]): PoolEntry[] {
  const all = catalog.flatMap((p) =>
    p.models.map((model) => ({ provider_id: p.providerId, model })),
  );
  // Delegated specialists rely on tool calling: never auto-pick a
  // model known not to support it. When verified-tool models exist,
  // restrict the pool further so the preset is actually usable.
  const usable = all.filter((e) => e.model.tools !== "unsupported");
  const verified = usable.filter((e) => e.model.tools === "supported");
  return verified.length > 0 ? verified : usable;
}

/**
 * Pick one model per tier. With at least two priced models the tiers
 * follow the real blended price; otherwise the name hints above decide.
 */
export function pickForTier(
  catalog: CatalogProvider[],
  tier: DelegationTier,
): ModelRef | undefined {
  const pool = buildPool(catalog);
  if (pool.length === 0) return undefined;

  const priced = pool
    .map((e) => ({ e, price: blendedPrice(e.model.price) }))
    .filter((x): x is { e: PoolEntry; price: number } => x.price !== null)
    .sort((a, b) => a.price - b.price);

  let chosen: PoolEntry | undefined;
  if (priced.length >= 2) {
    const index =
      tier === "economy"
        ? 0
        : tier === "premium"
          ? priced.length - 1
          : Math.floor((priced.length - 1) / 2);
    chosen = priced[index].e;
  } else {
    const wanted = tier === "economy" ? 0 : tier === "premium" ? 2 : 1;
    chosen = [...pool].sort(
      (a, b) =>
        Math.abs(nameScore(a.model.id) - wanted) -
        Math.abs(nameScore(b.model.id) - wanted),
    )[0];
  }
  return chosen
    ? { provider_id: chosen.provider_id, model_id: chosen.model.id }
    : undefined;
}

/**
 * Apply a named profile to every specialist. The cheaper profile gets
 * the balanced model as a fallback so an outage on the cheapest
 * provider does not stall the whole run.
 */
export function buildPreset(
  profile: DelegationTier,
  catalog: CatalogProvider[],
  agentIds: string[],
  prev: DelegationConfig,
): DelegationConfig {
  const tiers: Partial<Record<DelegationTier, ModelRef>> = {};
  (["economy", "balanced", "premium"] as const).forEach((t) => {
    const ref = pickForTier(catalog, t);
    if (ref) tiers[t] = ref;
  });
  const primary = tiers[profile];
  const fallbacks: ModelRef[] =
    profile === "economy" && tiers.balanced && tiers.balanced.model_id !== primary?.model_id
      ? [tiers.balanced]
      : [];

  const agents: Record<string, AgentDelegationPolicy> = {};
  for (const id of agentIds) {
    agents[id] = { ...(prev.agents[id] ?? {}), model: primary, tiers, fallbacks };
  }
  return { ...prev, profile, agents, default_tier: profile };
}

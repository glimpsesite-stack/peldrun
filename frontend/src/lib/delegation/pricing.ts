// frontend/src/lib/delegation/pricing.ts
/**
 * Client-side mirror of the backend pricing resolution
 * (peldrun/runtime/pricing_store.py). Used only for display and preset
 * selection — the server remains the billing authority.
 */

export interface PricingRule {
  provider: string | null;
  model_pattern: string;
  input_price_usd_per_million: number;
  output_price_usd_per_million: number;
  priority: number;
  active: boolean;
}

export type ModelPrice =
  | { kind: "local" }
  | { kind: "priced"; input: number; output: number }
  | { kind: "unknown" };

export async function fetchPricingRules(): Promise<PricingRule[]> {
  try {
    const res = await fetch("/api/telemetry/pricing");
    if (!res.ok) return [];
    const data = await res.json();
    return Array.isArray(data) ? (data as PricingRule[]) : [];
  } catch {
    return [];
  }
}

function globToRegExp(pattern: string): RegExp {
  const escaped = pattern
    .replace(/[.+^${}()|[\]\\]/g, "\\$&")
    .replace(/\*/g, ".*")
    .replace(/\?/g, ".");
  return new RegExp(`^${escaped}$`, "i");
}

/** Resolve the price of one model using the same tier order as the backend. */
export function resolvePrice(
  rules: PricingRule[],
  providerId: string,
  modelId: string,
  isLocal: boolean,
): ModelPrice {
  // Tier 0: local inference engines are billed at zero.
  if (isLocal) return { kind: "local" };

  const provider = providerId.trim().toLowerCase();
  const model = modelId.trim().toLowerCase();
  const active = rules.filter((r) => r.active);
  const isExact = (r: PricingRule) => r.model_pattern.trim().toLowerCase() === model;
  const matches = (r: PricingRule) => globToRegExp(r.model_pattern).test(modelId);
  const sameProvider = (r: PricingRule) => (r.provider || "").trim().toLowerCase() === provider;
  const isGlobal = (r: PricingRule) => !r.provider;

  const tiers: PricingRule[][] = [
    active.filter((r) => sameProvider(r) && isExact(r)),
    active.filter((r) => sameProvider(r) && !isExact(r) && matches(r)),
    active.filter((r) => isGlobal(r) && isExact(r)),
    active.filter((r) => isGlobal(r) && !isExact(r) && matches(r)),
  ];

  for (const tier of tiers) {
    if (tier.length === 0) continue;
    const best = [...tier].sort((a, b) => b.priority - a.priority)[0];
    return {
      kind: "priced",
      input: best.input_price_usd_per_million,
      output: best.output_price_usd_per_million,
    };
  }
  return { kind: "unknown" };
}

/** Blended price per million tokens (input + output), or null when unknown. */
export function blendedPrice(price: ModelPrice): number | null {
  if (price.kind === "local") return 0;
  if (price.kind === "priced") return price.input + price.output;
  return null;
}

export function formatPrice(price: ModelPrice): string {
  if (price.kind === "local") return "free (local)";
  if (price.kind === "priced") return `$${price.input}/$${price.output} per M`;
  return "no price";
}

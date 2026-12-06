// frontend/src/components/chat/delegation/AgentPolicyEditor.tsx
"use client";

import React from "react";
import { Plus, X } from "lucide-react";
import type { CatalogProvider } from "@/lib/delegation/use-model-catalog";
import { findModel } from "@/lib/delegation/use-model-catalog";
import type {
  AgentDelegationPolicy,
  DelegationTier,
  ModelRef,
} from "@/lib/delegation/types";
import { ModelPicker } from "./ModelPicker";

const TIERS: DelegationTier[] = ["economy", "balanced", "premium"];
const MAX_FALLBACKS = 3;

interface Props {
  agentId: string;
  policy: AgentDelegationPolicy;
  catalog: CatalogProvider[];
  smartRouting: boolean;
  onChange: (next: AgentDelegationPolicy) => void;
}

export function AgentPolicyEditor({
  agentId,
  policy,
  catalog,
  smartRouting,
  onChange,
}: Props) {
  const fallbacks = policy.fallbacks ?? [];

  const setTier = (tier: DelegationTier, ref?: ModelRef) => {
    const tiers = { ...(policy.tiers ?? {}) };
    if (ref) tiers[tier] = ref;
    else delete tiers[tier];
    onChange({ ...policy, tiers });
  };

  // Cap warning: only shown when the user set a cost cap but the
  // selected model either has no matching pricing rule (cap can never
  // trigger) or runs locally (cap has no effect).
  const selectedModel = findModel(catalog, policy.model);
  const capWarning =
    policy.max_cost_usd && selectedModel?.price.kind === "unknown"
      ? "No pricing rule matches this model, so the cost cap can never trigger. Add a rule in the pricing settings."
      : policy.max_cost_usd && selectedModel?.price.kind === "local"
        ? "Local models run at zero cost; the cap has no effect."
        : null;

  return (
    <div className="space-y-2 border-t border-border/50 px-2 py-2">
      {/* Model field lives on the agent row itself (see
          DelegationMenu.tsx). This editor only exposes the ADVANCED
          per-specialist rules: tier overrides, fallback chain, and
          cost cap. */}
      {smartRouting && (
        <div className="space-y-1">
          <span className="text-[10px] font-semibold uppercase text-muted-foreground">
            Tiers
          </span>
          {TIERS.map((tier) => (
            <div
              key={tier}
              className="grid grid-cols-[70px_1fr] items-center gap-2"
            >
              <span className="text-[11px] capitalize text-muted-foreground">
                {tier}
              </span>
              <ModelPicker
                ariaLabel={`${tier} model for ${agentId}`}
                catalog={catalog}
                value={policy.tiers?.[tier]}
                onChange={(ref) => setTier(tier, ref)}
                inheritLabel="Use default model"
              />
            </div>
          ))}
        </div>
      )}

      <div className="space-y-1">
        <span className="text-[10px] font-semibold uppercase text-muted-foreground">
          Fallback chain
        </span>
        {fallbacks.map((fb, i) => (
          <div key={i} className="flex items-center gap-1">
            <ModelPicker
              ariaLabel={`Fallback ${i + 1} for ${agentId}`}
              catalog={catalog}
              value={fb}
              inheritLabel="Remove"
              onChange={(ref) =>
                onChange({
                  ...policy,
                  fallbacks: ref
                    ? fallbacks.map((f, j) => (j === i ? ref : f))
                    : fallbacks.filter((_, j) => j !== i),
                })
              }
            />
            <button
              type="button"
              aria-label="Remove fallback"
              onClick={() =>
                onChange({
                  ...policy,
                  fallbacks: fallbacks.filter((_, j) => j !== i),
                })
              }
              className="text-muted-foreground hover:text-destructive"
            >
              <X size={12} />
            </button>
          </div>
        ))}
        {fallbacks.length < MAX_FALLBACKS && catalog.length > 0 && (
          <button
            type="button"
            onClick={() =>
              onChange({
                ...policy,
                fallbacks: [
                  ...fallbacks,
                  {
                    provider_id: catalog[0].providerId,
                    model_id: catalog[0].models[0].id,
                  },
                ],
              })
            }
            className="inline-flex items-center gap-1 text-[11px] text-primary hover:underline"
          >
            <Plus size={11} /> Add fallback
          </button>
        )}
      </div>

      <label className="flex items-center justify-between gap-2">
        <span className="text-[10px] font-semibold uppercase text-muted-foreground">
          Max cost / run (USD)
        </span>
        <input
          type="number"
          min={0}
          step="0.01"
          value={policy.max_cost_usd ?? ""}
          placeholder="no cap"
          onChange={(e) => {
            const n = parseFloat(e.target.value);
            onChange({
              ...policy,
              max_cost_usd: Number.isFinite(n) && n > 0 ? n : undefined,
            });
          }}
          className="w-24 rounded-sm border border-border bg-background px-2 py-1 text-right text-[11px]"
        />
      </label>
      {capWarning && (
        <p className="text-[10px] text-amber-600">{capWarning}</p>
      )}
    </div>
  );
}

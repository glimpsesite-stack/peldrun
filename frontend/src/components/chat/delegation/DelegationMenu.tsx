// frontend/src/components/chat/delegation/DelegationMenu.tsx
"use client";

import React, { useEffect, useMemo, useState } from "react";
import {
  GitFork,
  Settings2,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { useChatStore } from "@/stores/chat-store";
import { AgentIcon } from "@/app/stores/_components/AgentIcon";
import { Switch } from "@/components/ui/switch";
import { useDelegationConfig } from "@/lib/delegation/use-delegation-config";
import { useModelCatalog } from "@/lib/delegation/use-model-catalog";
import { buildPreset } from "@/lib/delegation/presets";
import {
  LEAD_AGENT_IDS,
  type DelegationProfile,
  type ModelRef,
} from "@/lib/delegation/types";
import { AgentPolicyEditor } from "./AgentPolicyEditor";
import { ModelPicker } from "./ModelPicker";

const PROFILES: {
  id: Exclude<DelegationProfile, "custom">;
  label: string;
}[] = [
  { id: "economy", label: "Economy" },
  { id: "balanced", label: "Balanced" },
  { id: "premium", label: "Max quality" },
];

type AgentRow = {
  id: string;
  name: string;
  icon?: string;
  status?: string;
};

interface Props {
  isTeamLead: boolean;
  disabled?: boolean;
}

/**
 * Side-drawer delegation panel.
 *
 * ## Why a drawer instead of a popover
 *
 * The previous implementation was a small popover anchored to the
 * trigger. It closed itself on `mousedown` outside its own DOM `ref`
 * — but `ModelPicker` renders its dropdown via `createPortal` into
 * `document.body`, so every click on a model option landed OUTSIDE
 * the popover's ref. That closed the popover BEFORE the option's
 * `onClick` could fire, making per-agent model selection impossible.
 *
 * The drawer eliminates the class of bug entirely:
 *   * No document-level mousedown handler.
 *   * Only an explicit overlay click, an explicit close button, or
 *     the Escape key closes it.
 *   * Portal-rendered dropdowns (ModelPicker, AgentPolicyEditor)
 *     live in the same z-index space and can be interacted with
 *     freely.
 *
 * The overlay itself carries `aria-hidden` and only triggers on a
 * real click on the backdrop — clicks on the drawer body never bubble
 * out to it because the drawer is a sibling, not a child of the
 * overlay.
 */
export function DelegationMenu({ isTeamLead, disabled = false }: Props) {
  const { config, update } = useDelegationConfig();
  const { providers: catalog } = useModelCatalog();
  const availableAgentsRaw = useChatStore((s) => s.availableAgents);
  const setAvailableAgents = useChatStore((s) => s.setAvailableAgents);
  const availableAgents = availableAgentsRaw as unknown as
    | AgentRow[]
    | undefined;

  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [fetchingAgents, setFetchingAgents] = useState(false);

  // Populate `availableAgents` when the drawer opens without the
  // AgentSelector having done so first.
  useEffect(() => {
    if (!open) return;
    if (availableAgentsRaw && availableAgentsRaw.length > 0) return;
    if (fetchingAgents) return;

    let cancelled = false;
    setFetchingAgents(true);
    void (async () => {
      try {
        const res = await fetch("/api/store/agents");
        if (!res.ok || cancelled) return;
        const data = await res.json();
        const list = Array.isArray(data?.agents)
          ? data.agents
          : Array.isArray(data)
            ? data
            : [];
        if (cancelled) return;
        setAvailableAgents(list);
      } catch {
        /* non-fatal */
      } finally {
        if (!cancelled) setFetchingAgents(false);
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [open, availableAgentsRaw, setAvailableAgents, fetchingAgents]);

  // Escape closes the drawer. Deliberately NOT listening to
  // document mousedown — see the class docstring.
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open]);

  const specialists = useMemo(
    () =>
      (availableAgents ?? []).filter(
        (a) =>
          !LEAD_AGENT_IDS.includes(a.id.toLowerCase() as never) &&
          a.status !== "disabled",
      ),
    [availableAgents],
  );

  const isAllowed = (id: string) =>
    config.allowed_agents === null ||
    config.allowed_agents.includes(id);
  const allowedCount = specialists.filter((a) => isAllowed(a.id)).length;

  const toggleAgent = (id: string) =>
    update((prev) => {
      const current = prev.allowed_agents ?? specialists.map((a) => a.id);
      const next = current.includes(id)
        ? current.filter((x) => x !== id)
        : [...current, id];
      return { ...prev, profile: "custom", allowed_agents: next };
    });

  const setAgentModel = (id: string, model?: ModelRef) =>
    update((prev) => {
      const existing = prev.agents[id] ?? {};
      return {
        ...prev,
        profile: "custom",
        agents: { ...prev.agents, [id]: { ...existing, model } },
      };
    });

  const setDefaultModel = (model?: ModelRef) =>
    update((prev) => ({
      ...prev,
      profile: "custom",
      default: { ...(prev.default ?? {}), model },
    }));

  const clearAllowlist = () =>
    update((prev) => ({
      ...prev,
      profile: "custom",
      allowed_agents: null,
      agents: {},
    }));

  if (!isTeamLead) {
    return (
      <div
        className="flex cursor-not-allowed select-none items-center gap-1 rounded-md border border-border/40 bg-muted/30 px-2 py-1 text-xs text-muted-foreground/50"
        title="Delegation is restricted to the Team Lead. Specialists cannot delegate."
      >
        <GitFork size={12} />
        <span className="text-[11px]">Solo</span>
      </div>
    );
  }

  return (
    <>
      {/* Trigger */}
      <button
        type="button"
        disabled={disabled}
        onClick={() => setOpen(true)}
        aria-haspopup="dialog"
        aria-expanded={open}
        className={`flex items-center gap-1 rounded-md border px-2 py-1 text-xs font-medium transition-all ${
          config.enabled
            ? "border-primary/40 bg-primary/15 text-primary shadow-xs"
            : "border-border bg-card text-muted-foreground hover:bg-muted"
        } ${disabled ? "cursor-not-allowed opacity-40" : "cursor-pointer"}`}
        title={config.enabled ? "Delegation enabled" : "Delegation disabled"}
      >
        <GitFork
          size={12}
          className={config.enabled ? "text-primary" : "text-muted-foreground"}
        />
        <span className="text-[11px]">Delegation</span>
        {config.enabled && (
          <span className="rounded bg-primary/20 px-1 font-mono text-[10px]">
            {allowedCount}
          </span>
        )}
      </button>

      {/* Drawer + overlay, siblings so their stacking contexts are
          independent. Rendered only when `open` to avoid keeping a
          hidden heavy DOM tree alive. */}
      {open && (
        <>
          {/* Backdrop. The ONLY outside-click close trigger. */}
          <div
            className="fixed inset-0 z-[60] bg-black/40 backdrop-blur-[1px] animate-in fade-in"
            onClick={() => setOpen(false)}
            aria-hidden="true"
          />

          {/* Drawer panel — flex-col so header/footer stay pinned and
              only the body scrolls. */}
          <aside
            role="dialog"
            aria-modal="true"
            aria-label="Multi-agent delegation settings"
            className="fixed inset-y-0 right-0 z-[70] flex h-full w-full max-w-[480px] flex-col border-l border-border bg-card shadow-2xl animate-in slide-in-from-right duration-200"
          >
            {/* Header */}
            <header className="flex items-center justify-between border-b border-border bg-muted/50 px-4 py-3">
              <div className="flex items-center gap-2">
                <GitFork size={16} className="text-primary" />
                <h2 className="text-sm font-semibold text-foreground">
                  Multi-agent delegation
                </h2>
              </div>
              <div className="flex items-center gap-2">
                <Switch
                  checked={config.enabled}
                  onCheckedChange={(next) =>
                    update((prev) => ({ ...prev, enabled: next }))
                  }
                  label="Enable delegation"
                />
                <button
                  type="button"
                  onClick={() => setOpen(false)}
                  className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
                  aria-label="Close delegation settings"
                  title="Close (Esc)"
                >
                  <X size={16} />
                </button>
              </div>
            </header>

            {/* Body */}
            <div className="flex-1 space-y-3 overflow-y-auto p-3">
              {!config.enabled && (
                <p className="rounded-sm border border-border/60 bg-muted/30 px-3 py-2 text-[11px] text-muted-foreground">
                  Enable delegation to authorize specialists and assign
                  per-agent models. When disabled, the lead runs alone.
                </p>
              )}

              {config.enabled && (
                <>
                  {specialists.length === 0 && (
                    <p className="px-2 py-3 text-center text-[11px] text-muted-foreground">
                      {fetchingAgents
                        ? "Loading agents…"
                        : "No eligible specialists found. Make sure at least one non-lead agent is enabled in the Store."}
                    </p>
                  )}

                  {specialists.length > 0 && catalog.length === 0 && (
                    <p className="rounded-sm border border-amber-500/30 bg-amber-500/10 px-2 py-1.5 text-[10px] text-amber-700 dark:text-amber-400">
                      No models available. Configure a provider under{" "}
                      <span className="font-semibold">Settings → Models</span>{" "}
                      to pick per-specialist models.
                    </p>
                  )}

                  {/* Preset profiles */}
                  {specialists.length > 0 && (
                    <div className="space-y-1">
                      <span className="text-[10px] font-semibold uppercase text-muted-foreground">
                        Preset profiles
                      </span>
                      <div className="flex items-center gap-1">
                        {PROFILES.map((p) => (
                          <button
                            key={p.id}
                            type="button"
                            onClick={() =>
                              update((prev) =>
                                buildPreset(
                                  p.id,
                                  catalog,
                                  specialists.map((a) => a.id),
                                  prev,
                                ),
                              )
                            }
                            className={`flex-1 rounded-sm border px-2 py-1.5 text-[11px] ${
                              config.profile === p.id
                                ? "border-primary/40 bg-primary/10 text-primary"
                                : "border-border text-muted-foreground hover:bg-muted"
                            }`}
                          >
                            {p.label}
                          </button>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Default model */}
                  {specialists.length > 0 && (
                    <div className="space-y-1 rounded-sm border border-border/60 bg-muted/20 px-2 py-1.5">
                      <span className="text-[10px] font-semibold uppercase text-muted-foreground">
                        Default model (agents without an entry)
                      </span>
                      <ModelPicker
                        ariaLabel="Default model for specialists without an entry"
                        catalog={catalog}
                        value={config.default?.model}
                        onChange={setDefaultModel}
                      />
                    </div>
                  )}

                  {/* Specialists */}
                  <div className="space-y-1">
                    <div className="flex items-center justify-between">
                      <span className="text-[10px] font-semibold uppercase text-muted-foreground">
                        Specialists ({allowedCount}/{specialists.length})
                      </span>
                      {allowedCount > 0 && (
                        <button
                          type="button"
                          onClick={clearAllowlist}
                          className="inline-flex items-center gap-1 text-[10px] text-muted-foreground hover:text-destructive"
                          title="Reset allowlist and per-agent overrides"
                        >
                          <Trash2 size={10} />
                          Reset
                        </button>
                      )}
                    </div>

                    {specialists.map((agent) => {
                      const allowed = isAllowed(agent.id);
                      const policy = config.agents[agent.id] ?? {};
                      const isExpanded = expanded === agent.id;
                      return (
                        <div
                          key={agent.id}
                          className={`rounded-sm border border-transparent hover:border-border/60 ${
                            allowed ? "" : "opacity-60"
                          }`}
                        >
                          <div className="flex items-center gap-1.5 px-1.5 py-1">
                            <input
                              type="checkbox"
                              checked={allowed}
                              onChange={() => toggleAgent(agent.id)}
                              aria-label={`Authorize ${agent.name}`}
                              className="shrink-0"
                            />
                            <AgentIcon
                              agentId={agent.id}
                              iconName={agent.icon}
                              size={16}
                            />
                            <span
                              className="w-[80px] truncate text-[11px] font-medium"
                              title={agent.name}
                            >
                              {agent.name}
                            </span>
                            <div className="flex-1 min-w-0">
                              <ModelPicker
                                ariaLabel={`Model for ${agent.name}`}
                                catalog={catalog}
                                value={policy.model}
                                onChange={(m) => setAgentModel(agent.id, m)}
                                disabled={!allowed}
                              />
                            </div>
                            <button
                              type="button"
                              disabled={!allowed}
                              onClick={() =>
                                setExpanded(isExpanded ? null : agent.id)
                              }
                              aria-label={`Advanced settings for ${agent.name}`}
                              title="Tiers, fallbacks, cost cap"
                              className={`shrink-0 rounded p-1 transition-colors ${
                                isExpanded
                                  ? "bg-primary/15 text-primary"
                                  : "text-muted-foreground hover:bg-muted hover:text-foreground"
                              } disabled:opacity-30 disabled:cursor-not-allowed`}
                            >
                              <Settings2 size={12} />
                            </button>
                          </div>

                          {isExpanded && allowed && (
                            <AgentPolicyEditor
                              agentId={agent.id}
                              policy={policy}
                              catalog={catalog}
                              smartRouting={config.smart_routing}
                              onChange={(next) =>
                                update((prev) => ({
                                  ...prev,
                                  profile: "custom",
                                  agents: {
                                    ...prev.agents,
                                    [agent.id]: next,
                                  },
                                }))
                              }
                            />
                          )}
                        </div>
                      );
                    })}
                  </div>

                  {/* Smart routing */}
                  {specialists.length > 0 && (
                    <label className="flex items-center justify-between rounded-sm border border-border/60 bg-muted/20 px-2 py-1.5">
                      <span className="flex items-center gap-1 text-[11px] text-muted-foreground">
                        <Sparkles size={12} /> Smart routing (lead picks a tier)
                      </span>
                      <input
                        type="checkbox"
                        checked={config.smart_routing}
                        onChange={(e) =>
                          update((p) => ({
                            ...p,
                            smart_routing: e.target.checked,
                          }))
                        }
                      />
                    </label>
                  )}
                </>
              )}
            </div>

            {/* Footer */}
            <footer className="border-t border-border bg-muted/30 px-4 py-2 text-[10px] text-muted-foreground">
              Saved automatically. Applies to the next run. Press{" "}
              <kbd className="rounded bg-muted px-1 font-mono">Esc</kbd>{" "}
              to close.
            </footer>
          </aside>
        </>
      )}
    </>
  );
}

export default DelegationMenu;

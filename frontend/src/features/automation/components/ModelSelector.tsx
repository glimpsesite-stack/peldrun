// frontend/src/features/automation/components/ModelSelector.tsx

"use client";

/**
 * Provider + model picker with icons and capability badges.
 *
 * Native `<select>` cannot render icons inside its options — the
 * browser paints a fixed list. To match the chat engine selector's
 * visual language (provider icons, model capability badges, model
 * counts) this component uses `@radix-ui/react-popover` triggers
 * styled to look like select boxes.
 *
 * Data source: `useAvailableModels` (see
 * `../lib/use-available-models.ts`). That hook delegates to the
 * same localStorage + HTTP sources as the chat engine selector, so
 * what a user can pick here matches exactly what they can pick as
 * the active chat model.
 *
 * Capability badges (Brain / Eye / Wrench) are inferred from
 * `models_metadata.json` via the shared `inferModelCapabilities`
 * helper. When metadata is missing or the model is unknown, the
 * badges are simply omitted — never fabricated.
 */

import { useEffect, useMemo, useState } from "react";
import {
  RefreshCw,
  Settings,
  ChevronDown,
  Check,
  Brain,
  Eye,
  Wrench,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { Icon } from "@/components/Icon/Icon";
import {
  inferModelCapabilities,
  fetchServerMetadata,
} from "@/lib/modelMetadata";
import {
  useAvailableModels,
  type AvailableProvider,
} from "../lib/use-available-models";

interface Props {
  providerId: string;
  modelId: string;
  onChange: (next: { providerId: string; modelId: string }) => void;
  /**
   * Use smaller text sizes and padding when embedded in narrow
   * layouts (e.g. the automation node config sidebar). Defaults
   * to false to preserve the existing settings-page appearance.
   */
  compact?: boolean;
}

// ---------------------------------------------------------------------------
// Shared helpers
// ---------------------------------------------------------------------------

function ProviderIcon({
  badge,
  size = 14,
}: {
  badge: string | null | undefined;
  size?: number;
}) {
  if (typeof badge === "string" && badge.trim() !== "") {
    return <Icon name={badge.trim()} size={size} />;
  }
  return <Settings size={size} className="text-muted-foreground shrink-0" />;
}

interface Caps {
  isReasoning: boolean;
  isVision: boolean;
  isTools: boolean;
}

function CapabilityBadges({ caps }: { caps: Caps }) {
  if (!caps.isReasoning && !caps.isVision && !caps.isTools) return null;
  return (
    <span className="inline-flex items-center gap-0.5 shrink-0 ml-1">
      {caps.isReasoning && (
        <span
          title="Reasoning"
          className="p-0.5 rounded bg-amber-500/15 text-amber-600 dark:text-amber-400 border border-amber-500/30"
        >
          <Brain size={9} />
        </span>
      )}
      {caps.isVision && (
        <span
          title="Vision"
          className="p-0.5 rounded bg-violet-500/15 text-violet-600 dark:text-violet-400 border border-violet-500/30"
        >
          <Eye size={9} />
        </span>
      )}
      {caps.isTools && (
        <span
          title="Tools"
          className="p-0.5 rounded bg-blue-500/15 text-blue-600 dark:text-blue-400 border border-blue-500/30"
        >
          <Wrench size={9} />
        </span>
      )}
    </span>
  );
}

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export function ModelSelector({
  providerId,
  modelId,
  onChange,
  compact = false,
}: Props) {
  const { byProvider, loading, error, reload } = useAvailableModels();

  const [providerOpen, setProviderOpen] = useState(false);
  const [modelOpen, setModelOpen] = useState(false);

  // Metadata is fetched separately so capability badges stay in sync
  // with Settings -> Models without coupling this component to the
  // `useAvailableModels` hook's internal state.
  const [metadataVault, setMetadataVault] = useState<Record<string, any>>({});
  const [mounted, setMounted] = useState(false);

  useEffect(() => {
    setMounted(true);

    fetchServerMetadata()
      .then((data) => setMetadataVault(data || {}))
      .catch(() => {
        /* non-fatal — badges simply won't render */
      });

    const onMetadataUpdate = (e: Event) => {
      const detail = (e as CustomEvent).detail;
      if (detail && typeof detail === "object") {
        setMetadataVault(detail as Record<string, any>);
      }
    };
    window.addEventListener("omweb:metadata-updated", onMetadataUpdate);
    return () => {
      window.removeEventListener("omweb:metadata-updated", onMetadataUpdate);
    };
  }, []);

  // Resolve the current selection even when the provider / model is no
  // longer in the list (e.g. it was removed from Settings). The select
  // must never silently reset the user's saved choice.
  const selectedProvider = useMemo<AvailableProvider | null>(
    () => byProvider.find((b) => b.providerId === providerId) ?? null,
    [byProvider, providerId],
  );

  const selectedModels = selectedProvider?.models ?? [];

  const providerDisplay = selectedProvider?.providerName ?? providerId ?? "";
  const providerBadge = selectedProvider?.badge ?? null;

  const modelDisplay = modelId
    ? modelId
    : !providerId
      ? "Pick provider first"
      : "Select model";

  // Shared class tokens so every branch respects `compact` without
  // duplicating ternaries at every call site. The non-compact
  // variants must stay byte-for-byte identical to the previous
  // class strings, so the settings-page rendering does not shift.
  const triggerClass = `w-full ${
    compact ? "px-2 py-1.5 text-xs" : "px-2.5 py-1.5 text-sm"
  } bg-background border border-border rounded-md flex items-center justify-between gap-2 hover:border-rb/40 transition-colors`;
  const triggerDisabledClass = `${triggerClass} disabled:opacity-60 disabled:cursor-not-allowed`;
  const fallbackInputClass = `w-full ${
    compact ? "px-2 py-1.5 text-xs" : "px-2.5 py-1.5 text-sm"
  } bg-background border border-border rounded-md`;
  const skeletonClass = `bg-muted rounded-md animate-pulse ${
    compact ? "h-8" : "h-9"
  }`;
  // Popovers are portalled to `document.body`, so their width is
  // independent of the narrow node-config sidebar that hosts the
  // trigger. In compact mode we widen them to give long provider
  // and model ids enough room to render on one line. The
  // non-compact width is preserved exactly for the settings page.
  const providerPopoverClass = `${
    compact ? "w-[380px]" : "w-[400px]"
  } p-1 max-h-[340px] overflow-y-auto`;
  const modelPopoverClass = `${
    compact ? "w-[440px]" : "w-[400px]"
  } p-1 max-h-[340px] overflow-y-auto`;

  // ── Loading skeleton ──
  if (loading) {
    return (
      <div className="grid grid-cols-2 gap-3">
        <div className={skeletonClass} />
        <div className={skeletonClass} />
      </div>
    );
  }

  const totalModels = byProvider.reduce((a, b) => a + b.models.length, 0);

  // ── Fallback: nothing configured ──
  if (totalModels === 0 && !providerId) {
    return (
      <div className="space-y-2">
        <div className="p-3 bg-amber-500/10 border border-amber-500/25 rounded-md text-xs">
          <div className="flex items-start gap-2">
            <Settings size={14} className="text-amber-500 shrink-0 mt-0.5" />
            <div>
              <p className="font-medium text-amber-700 dark:text-amber-300 mb-0.5">
                No saved models detected
              </p>
              <p className="text-muted-foreground">
                Configure a provider in{" "}
                <a
                  href="/settings/models"
                  className="text-primary hover:underline"
                >
                  Settings → Models
                </a>{" "}
                first, or enter the provider and model ids manually
                below.
              </p>
            </div>
          </div>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="block text-xs font-medium mb-1">
              Provider ID *
            </label>
            <input
              type="text"
              value={providerId}
              onChange={(e) =>
                onChange({ providerId: e.target.value, modelId })
              }
              placeholder="e.g. openai"
              className={fallbackInputClass}
            />
          </div>
          <div>
            <label className="block text-xs font-medium mb-1">Model ID *</label>
            <input
              type="text"
              value={modelId}
              onChange={(e) =>
                onChange({ providerId, modelId: e.target.value })
              }
              placeholder="e.g. gpt-4o-mini"
              className={fallbackInputClass}
            />
          </div>
        </div>
        <div className="flex items-center gap-2">
          <Button type="button" variant="ghost" size="sm" onClick={reload}>
            <RefreshCw size={12} className="mr-1" />
            Retry
          </Button>
          {error && <span className="text-xs text-destructive">{error}</span>}
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-2">
      <div className="grid grid-cols-2 gap-3">
        {/* ── Provider picker (with icon) ── */}
        <div>
          <label className="block text-xs font-medium mb-1">Provider *</label>
          <Popover open={providerOpen} onOpenChange={setProviderOpen}>
            <PopoverTrigger asChild>
              <button
                type="button"
                className={triggerClass}
              >
                <span className="flex items-center gap-2 min-w-0">
                  {providerId && (
                    <ProviderIcon badge={providerBadge} size={14} />
                  )}
                  <span
                    className={`truncate ${
                      !providerId ? "text-muted-foreground" : ""
                    }`}
                  >
                    {providerDisplay || "— select provider —"}
                  </span>
                </span>
                <ChevronDown
                  size={12}
                  className={`shrink-0 text-muted-foreground transition-transform ${
                    providerOpen ? "rotate-180" : ""
                  }`}
                />
              </button>
            </PopoverTrigger>
            <PopoverContent
              align="start"
              className={providerPopoverClass}
            >
              {byProvider.length === 0 ? (
                <p className="text-xs text-muted-foreground px-2 py-3 text-center">
                  No providers configured.
                </p>
              ) : (
                <div className="space-y-0.5">
                  {byProvider.map((p) => {
                    const isSelected = p.providerId === providerId;
                    return (
                      <button
                        key={p.providerId}
                        type="button"
                        onClick={() => {
                          onChange({ providerId: p.providerId, modelId: "" });
                          setProviderOpen(false);
                        }}
                        className={`w-full flex items-center gap-2 px-2 py-1.5 rounded text-xs text-left transition-colors ${
                          isSelected
                            ? "bg-primary/10 text-primary font-medium border border-primary/30"
                            : "hover:bg-muted text-foreground"
                        }`}
                      >
                        <ProviderIcon badge={p.badge} size={16} />
                        <span className="flex-1 min-w-0 truncate">
                          {p.providerName}
                        </span>
                        <span className="text-[10px] text-muted-foreground font-mono shrink-0">
                          {p.models.length}
                        </span>
                        {isSelected && (
                          <Check
                            size={12}
                            className="text-primary shrink-0"
                          />
                        )}
                      </button>
                    );
                  })}
                </div>
              )}
            </PopoverContent>
          </Popover>
        </div>

        {/* ── Model picker (with capability badges) ── */}
        <div>
          <label className="block text-xs font-medium mb-1">Model *</label>
          <Popover open={modelOpen} onOpenChange={setModelOpen}>
            <PopoverTrigger asChild>
              <button
                type="button"
                disabled={!providerId || selectedModels.length === 0}
                className={triggerDisabledClass}
              >
                <span
                  className={`truncate ${
                    !modelId ? "text-muted-foreground" : ""
                  }`}
                >
                  {modelDisplay}
                </span>
                <ChevronDown
                  size={12}
                  className={`shrink-0 text-muted-foreground transition-transform ${
                    modelOpen ? "rotate-180" : ""
                  }`}
                />
              </button>
            </PopoverTrigger>
            <PopoverContent
              align="start"
              className={modelPopoverClass}
            >
              {selectedModels.length === 0 ? (
                <p className="text-xs text-muted-foreground px-2 py-3 text-center">
                  No chat-capable models for this provider.
                </p>
              ) : (
                <div className="space-y-0.5">
                  {selectedModels.map((m) => {
                    const isSelected = m.modelId === modelId;
                    const metaEntry =
                      metadataVault[`${m.providerId}::${m.modelId}`] ??
                      metadataVault[m.modelId];
                    const caps: Caps = mounted
                      ? (inferModelCapabilities(
                          m.modelId,
                          metaEntry,
                        ) as Caps)
                      : {
                          isReasoning: false,
                          isVision: false,
                          isTools: false,
                        };
                    return (
                      <button
                        key={m.modelId}
                        type="button"
                        onClick={() => {
                          onChange({ providerId, modelId: m.modelId });
                          setModelOpen(false);
                        }}
                        className={`w-full flex items-center gap-2 px-2 py-1.5 rounded text-xs text-left transition-colors ${
                          isSelected
                            ? "bg-primary/10 text-primary font-medium border border-primary/30"
                            : "hover:bg-muted text-foreground"
                        }`}
                      >
                        <span className="flex-1 min-w-0 truncate font-mono">
                          {m.modelId}
                        </span>
                        <CapabilityBadges caps={caps} />
                        {isSelected && (
                          <Check
                            size={12}
                            className="text-primary shrink-0"
                          />
                        )}
                      </button>
                    );
                  })}
                </div>
              )}
            </PopoverContent>
          </Popover>
        </div>
      </div>

      <div className="flex items-center gap-2">
        <Button type="button" variant="ghost" size="sm" onClick={reload}>
          <RefreshCw size={12} className="mr-1" />
          Refresh
        </Button>
        {error && <span className="text-xs text-destructive">{error}</span>}
      </div>
    </div>
  );
}

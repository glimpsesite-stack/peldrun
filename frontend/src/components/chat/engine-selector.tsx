// frontend/src/components/chat/engine-selector.tsx

"use client";

import React, { useState, useEffect, useLayoutEffect, useRef } from "react";
import Link from "next/link";
import {
  Cloud,
  Terminal,
  Server,
  ChevronDown,
  Check,
  Brain,
  Eye,
  Wrench,
  Package,
} from "lucide-react";
import { Icon } from "@/components/Icon/Icon";
import { inferModelCapabilities, fetchServerMetadata } from "@/lib/modelMetadata";
import { fetchVault } from "@/lib/vault";
import { useAppStorage } from "@/hooks/use-app-storage";
import { storage } from "@/lib/storage";

// Dropdown geometry constants. Kept in sync with Tailwind w-96 /
// max-h-96 so behavior matches the previous visual size on wide
// screens, while allowing dynamic clamping on narrow ones.
const DROPDOWN_WIDTH = 384;
const DROPDOWN_MAX_HEIGHT = 384;
const VIEWPORT_MARGIN = 8;
const TRIGGER_GAP = 6;

// useLayoutEffect runs only on the client. The dropdown starts
// closed, so this hook never executes during SSR in practice;
// falling back to useEffect on the server silences React's SSR
// warning without affecting runtime behavior.
const useIsomorphicLayoutEffect =
  typeof window !== "undefined" ? useLayoutEffect : useEffect;

export interface EngineOption {
  id: string;
  name: string;
  mode: "agent" | "chat";
  description?: string;
  icon?: any;
  [key: string]: any;
}

export interface ProviderPayload {
  model: string;
  provider: string;
  provider_name: string;
  base_url: string;
  api_key: string;
  api_type: string;
}

export interface EngineSelectorProps {
  /**
   * Controls the dropdown orientation.
   *   - "up":   always open upward
   *   - "down": always open downward
   *   - "auto": compute from the trigger's viewport position
   */
  direction?: "up" | "down" | "auto";
}

/**
 * Returns true when a model key represents an embedding model that
 * must NOT be offered as a chat engine in the selector.
 *
 * Rationale
 * ---------
 * Embedding models can only serve `/v1/embeddings` — they cannot
 * answer `/chat/completions`. Listing one as a selectable engine
 * would let the user activate it, then fail on the first message
 * with an opaque provider error. Filtering them here keeps the
 * dropdown limited to chat-capable engines.
 *
 * Detection priority (any match wins):
 *   1. Metadata `capabilities.is_embedding === true` — authoritative
 *      flag written by Scan Models or by a manual user toggle.
 *   2. Metadata `is_embedding === true` — legacy top-level field
 *      retained for entries written before the capability layer.
 *   3. Metadata `type === "embeddings"` — provider-declared type.
 *   4. Model-name pattern match — last-resort fallback for models
 *      whose metadata was never scanned (e.g. a vault synced from
 *      another machine without the metadata cache).
 */
function isEmbeddingModelKey(
  modelKey: string | null | undefined,
  metadataVault: Record<string, any>
): boolean {
  if (!modelKey || typeof modelKey !== "string") return false;

  const entry = metadataVault?.[modelKey];
  if (entry && typeof entry === "object") {
    const caps = entry.capabilities;
    if (caps && typeof caps === "object" && caps.is_embedding === true) {
      return true;
    }
    if (entry.is_embedding === true) return true;
    if (entry.type === "embeddings") return true;
  }

  return /embed/i.test(modelKey);
}

export function EngineSelector({ direction = "auto" }: EngineSelectorProps) {
  const [isOpen, setIsOpen] = useState(false);
  // Initial vertical direction honors an explicit `direction` prop;
  // "auto" resolves at open time based on available viewport space.
  const [openUpward, setOpenUpward] = useState(direction === "up");

  // Geometry computed on open / resize / scroll. `left` is relative
  // to the trigger wrapper (which is `relative` and shares its
  // physical left edge with the button), so a negative value simply
  // shifts the dropdown left of the trigger while keeping it inside
  // the viewport.
  const [dropdownLayout, setDropdownLayout] = useState<{
    left: number;
    width: number;
    maxHeight: number;
  }>({
    left: 0,
    width: DROPDOWN_WIDTH,
    maxHeight: DROPDOWN_MAX_HEIGHT,
  });

  // Both values are sourced from `useAppStorage`, whose schema allows
  // `null` to represent the "no selection" state. Every downstream
  // use must handle null explicitly.
  const [activeModel, setActiveModel] = useAppStorage("active_model");
  const [activeProvider, setActiveProvider] = useAppStorage("active_provider");
  const [, setActiveLlmOverride] = useAppStorage("active_llm_override");

  const [activeCloudProviders, setActiveCloudProviders] = useState<any[]>([]);
  const [activeCustomEndpoints, setActiveCustomEndpoints] = useState<any[]>([]);
  const [activeProviderPackages, setActiveProviderPackages] = useState<
    Array<{
      id: string;
      displayName: string;
      iconName: string;
      models: string[];
    }>
  >([]);
  const [lmStudioItem, setLmStudioItem] = useState<any>(null);
  const [localGPUModels, setLocalGPUModels] = useState<string[]>([]);
  const [ollamaItem, setOllamaItem] = useState<any>(null);
  const [metadataVault, setMetadataVault] = useState<Record<string, any>>({});
  const [mounted, setMounted] = useState(false);

  const dropdownRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);

  // Defer capability-badge rendering until after hydration to avoid
  // SSR/CSR mismatches on the trigger button. `metadataVault` is
  // populated client-side only, so badges must be suppressed during
  // server render.
  useEffect(() => {
    setMounted(true);
  }, []);

  /**
   * Load the local provider snapshots (LM Studio, Ollama), cloud
   * providers, and custom endpoints from localStorage.
   *
   * localStorage is populated by `syncLocalStorage()` inside
   * `lib/vault.ts` on every successful `fetchVault()` / save cycle,
   * so the stored values always mirror `backend/data/models_vault.json`
   * verbatim — including the `badge` field that this component reads
   * to render per-provider icons.
   */
  const loadRealProviders = () => {
    if (typeof window === "undefined") return;

    try {
      const storedLM = JSON.parse(
        localStorage.getItem("omweb_lmstudio_vault") || "null"
      );
      const scanned = JSON.parse(
        localStorage.getItem("omweb_scanned_models") || "[]"
      );
      const baseModel = storedLM?.model || "qwen3-vl-8b-instruct";
      const combined = Array.from(
        new Set([
          baseModel,
          ...(Array.isArray(scanned) ? scanned : []),
          ...(storedLM?.savedModels && Array.isArray(storedLM.savedModels)
            ? storedLM.savedModels
            : []),
        ])
      ).filter(Boolean);

      setLocalGPUModels(combined);
      setLmStudioItem(
        storedLM || {
          baseUrl: "http://127.0.0.1:1234/v1",
          model: baseModel,
          apiKey: "",
        }
      );
    } catch (e) {}

    try {
      const storedOllama = JSON.parse(
        localStorage.getItem("omweb_ollama_vault") || "null"
      );
      if (
        storedOllama &&
        Array.isArray(storedOllama.savedModels) &&
        storedOllama.savedModels.length > 0
      ) {
        setOllamaItem(storedOllama);
      } else {
        setOllamaItem(null);
      }
    } catch (e) {
      setOllamaItem(null);
    }

    try {
      const storedCloud = JSON.parse(
        localStorage.getItem("omweb_cloud_vault") || "[]"
      );
      if (Array.isArray(storedCloud)) {
        // Exclude Ollama (managed separately above) and any provider
        // that has no configured API key — an empty-key entry is a
        // placeholder the user never completed.
        const configuredOnly = storedCloud.filter(
          (cp: any) =>
            cp.id !== "ollama" &&
            typeof cp.apiKey === "string" &&
            cp.apiKey.trim() !== ""
        );
        setActiveCloudProviders(configuredOnly);
      } else {
        setActiveCloudProviders([]);
      }
    } catch (e) {
      setActiveCloudProviders([]);
    }

    try {
      const storedCustom = JSON.parse(
        localStorage.getItem("omweb_custom_endpoints") || "[]"
      );
      if (Array.isArray(storedCustom)) {
        setActiveCustomEndpoints(storedCustom);
      } else {
        setActiveCustomEndpoints([]);
      }
    } catch (e) {
      setActiveCustomEndpoints([]);
    }
  };

  /**
   * Load Provider Packages installed via Store → Providers.
   *
   * Unlike cloud providers, package credentials live in
   * `provider_connections` and are resolved by the backend dispatcher
   * at request time — which is why `base_url` and `api_key` are sent
   * as empty strings when a package model is activated below.
   *
   * A package is exposed in the selector only when ALL hold true:
   *   1. The package is enabled in the registry.
   *   2. It has an active and enabled connection.
   *   3. It has at least one saved model (from a prior Scan Models).
   */
  const loadProviderPackages = async () => {
    if (typeof window === "undefined") return;
    try {
      const [pkgsRes, vaultRes] = await Promise.all([
        fetch("/api/store/providers").then((r) => r.json()),
        fetch("/api/config/vault").then((r) => r.json()),
      ]);

      const providers: any[] = pkgsRes.providers || [];
      const connections: any[] = vaultRes.provider_connections || [];
      const savedByPackage: Record<
        string,
        { savedModels?: string[]; model?: string }
      > = vaultRes.provider_package_models || {};

      const usable = providers
        .filter((p) => p.enabled)
        .map((p) => {
          const conn = connections.find(
            (c) =>
              c.provider_package_id === p.id && c.is_active && c.enabled
          );
          if (!conn) return null;
          const saved = savedByPackage[p.id] || {};
          const models = Array.isArray(saved.savedModels)
            ? saved.savedModels
            : [];
          if (models.length === 0) return null;
          return {
            id: p.id as string,
            displayName: (p.display_name || p.name || p.id) as string,
            // The `badge` field lives on the CONNECTION record, not
            // on the package registry entry from `/api/store/providers`.
            // `save_provider_connection()` in `config_rtr.py` writes it
            // from the manifest icon on every save, so `conn.badge` is
            // the authoritative value. `p.badge` and `p.icon` remain as
            // secondary sources for installs whose connection predates
            // badge auto-fill; `p.id` is a final fallback used only
            // when the backend failed to persist a badge (a bug being
            // tracked separately). Without this fix the icon name
            // collapses to the provider id, which the icon registry
            // may not recognise.
            iconName: (
              (conn as any)?.badge ||
              p.badge ||
              p.icon ||
              p.id
            ) as string,
            models,
          };
        })
        .filter(
          (
            item
          ): item is {
            id: string;
            displayName: string;
            iconName: string;
            models: string[];
          } => item !== null
        );

      setActiveProviderPackages(usable);
    } catch {
      setActiveProviderPackages([]);
    }
  };

  useEffect(() => {
    loadRealProviders();
    void loadProviderPackages();
    fetchVault().then(() => loadRealProviders());
    fetchServerMetadata().then((data) => setMetadataVault(data || {}));

    const onMetadataUpdate = (e: any) => setMetadataVault(e.detail || {});
    window.addEventListener("omweb:metadata-updated", onMetadataUpdate);

    const onVaultUpdate = () => {
      loadRealProviders();
      void loadProviderPackages();
    };
    window.addEventListener("omweb:vault-updated", onVaultUpdate);

    // Broadcast emitted by the Store after install / uninstall /
    // connection changes. Re-fetching here keeps the selector in sync
    // without requiring a page refresh.
    const onPackageUpdate = () => {
      void loadProviderPackages();
    };
    window.addEventListener(
      "omweb:provider-package-updated",
      onPackageUpdate
    );

    const onModelChange = (e: any) => {
      if (e.detail?.model) setActiveModel(e.detail.model);
      if (e.detail?.provider_name) setActiveProvider(e.detail.provider_name);
    };
    window.addEventListener("omweb:model-change", onModelChange);

    return () => {
      window.removeEventListener("omweb:model-change", onModelChange);
      window.removeEventListener("omweb:metadata-updated", onMetadataUpdate);
      window.removeEventListener("omweb:vault-updated", onVaultUpdate);
      window.removeEventListener(
        "omweb:provider-package-updated",
        onPackageUpdate
      );
    };
  }, [setActiveModel, setActiveProvider]);

  useEffect(() => {
    const handleClickOutside = (e: MouseEvent) => {
      if (
        dropdownRef.current &&
        !dropdownRef.current.contains(e.target as Node)
      ) {
        setIsOpen(false);
      }
    };
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, []);

  // Compute dropdown geometry right after DOM mutations, before the
  // browser paints, so the dropdown is never visible at its default
  // position. Recomputes on window resize and on any scroll (capture
  // phase, so nested scroll containers also trigger a re-clamp).
  //
  // Horizontal strategy:
  //   1. Start-align (dropdown's inline-start edge aligned with the
  //      trigger's inline-start edge) — in LTR that means both start
  //      at the same physical left; in RTL both end at the same
  //      physical right. This is the preferred visual anchor.
  //   2. If start-align overflows the right edge, fall back to
  //      end-align.
  //   3. Clamp the resulting absolute left into [margin, vw - margin
  //      - width] so the dropdown never leaves the viewport.
  //
  // Vertical strategy:
  //   1. Explicit `direction="up"` / `"down"` wins.
  //   2. Otherwise prefer the side that fully fits DROPDOWN_MAX_HEIGHT.
  //   3. If neither fits, use the side with more available space.
  //   4. Clamp maxHeight to the available space (min 120px) so the
  //      dropdown scrolls internally instead of overflowing.
  useIsomorphicLayoutEffect(() => {
    if (!isOpen || !buttonRef.current) return;

    const compute = () => {
      const btn = buttonRef.current;
      if (!btn) return;

      const rect = btn.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;

      // Detect text direction from the document root. Computed
      // style is the most reliable source (it reflects applied CSS
      // and inherited attributes), with `dir` as a fallback.
      const htmlEl = document.documentElement;
      const isRtl =
        (typeof window !== "undefined" &&
          window.getComputedStyle &&
          window.getComputedStyle(htmlEl).direction === "rtl") ||
        htmlEl.dir === "rtl";

      // --- Horizontal ---
      const dropdownWidth = Math.min(
        DROPDOWN_WIDTH,
        vw - 2 * VIEWPORT_MARGIN
      );

      // Start-align attempt.
      let absLeft = isRtl ? rect.right - dropdownWidth : rect.left;

      // If start-align overflows the right edge, try end-align.
      if (absLeft + dropdownWidth > vw - VIEWPORT_MARGIN) {
        absLeft = rect.right - dropdownWidth;
      }
      // Final clamp to viewport bounds.
      if (absLeft < VIEWPORT_MARGIN) {
        absLeft = VIEWPORT_MARGIN;
      }
      if (absLeft + dropdownWidth > vw - VIEWPORT_MARGIN) {
        absLeft = vw - VIEWPORT_MARGIN - dropdownWidth;
      }

      // Convert to an offset relative to the trigger wrapper's
      // physical left edge. The wrapper shares its left edge with
      // the button, so this is equivalent to `absLeft - rect.left`.
      const left = absLeft - rect.left;

      // --- Vertical ---
      const spaceBelow = vh - rect.bottom - TRIGGER_GAP - VIEWPORT_MARGIN;
      const spaceAbove = rect.top - TRIGGER_GAP - VIEWPORT_MARGIN;

      let openUp: boolean;
      if (direction === "up") {
        openUp = true;
      } else if (direction === "down") {
        openUp = false;
      } else if (spaceBelow >= DROPDOWN_MAX_HEIGHT) {
        openUp = false;
      } else if (spaceAbove >= DROPDOWN_MAX_HEIGHT) {
        openUp = true;
      } else {
        openUp = spaceAbove > spaceBelow;
      }

      const availableSpace = openUp ? spaceAbove : spaceBelow;
      const maxHeight = Math.min(
        DROPDOWN_MAX_HEIGHT,
        Math.max(120, availableSpace)
      );

      // Bail out when nothing changed to avoid re-renders triggered
      // by scrolls inside the dropdown itself.
      setOpenUpward((prev) => (prev === openUp ? prev : openUp));
      setDropdownLayout((prev) =>
        prev.left === left &&
        prev.width === dropdownWidth &&
        prev.maxHeight === maxHeight
          ? prev
          : { left, width: dropdownWidth, maxHeight }
      );
    };

    compute();

    window.addEventListener("resize", compute);
    // Capture phase so scrolls in nested containers (e.g. a
    // scrollable parent panel) also re-clamp the dropdown.
    window.addEventListener("scroll", compute, true);

    return () => {
      window.removeEventListener("resize", compute);
      window.removeEventListener("scroll", compute, true);
    };
  }, [isOpen, direction]);

  const handleToggle = () => {
    if (!isOpen) {
      // Refresh every data source on open so the dropdown never shows
      // a stale snapshot after an out-of-band vault change. Actual
      // positioning is handled by the layout effect below so that
      // resizes and scrolls always re-clamp the dropdown inside the
      // viewport, regardless of RTL/LTR.
      loadRealProviders();
      void loadProviderPackages();
      fetchVault().then(() => loadRealProviders());
      fetchServerMetadata().then((data) => setMetadataVault(data || {}));
    }
    setIsOpen(!isOpen);
  };

  /**
   * Persist the selected engine and broadcast the change.
   *
   * The base URL is normalised here so downstream consumers — the
   * agent dispatcher in particular — always receive a canonical `/v1`
   * suffix regardless of what shape the provider vault stored.
   */
  const handleSelectEngine = (payload: ProviderPayload) => {
    let cleanBaseUrl = (payload.base_url || "").trim().replace(/\/+$/, "");
    if (cleanBaseUrl.endsWith("/api/v1")) {
      cleanBaseUrl = cleanBaseUrl.slice(0, -7) + "/v1";
    } else if (cleanBaseUrl.endsWith("/api")) {
      cleanBaseUrl = cleanBaseUrl.slice(0, -4) + "/v1";
    }

    const cleanPayload: ProviderPayload = {
      ...payload,
      base_url: cleanBaseUrl,
    };

    const payloadJson = JSON.stringify(cleanPayload);
    setActiveModel(cleanPayload.model);
    setActiveProvider(cleanPayload.provider_name);
    setActiveLlmOverride(payloadJson);

    storage.set("active_model", cleanPayload.model);
    storage.set("active_provider", cleanPayload.provider_name);
    storage.set("active_llm_override", payloadJson);

    if (typeof window !== "undefined") {
      localStorage.setItem("omweb_active_model", cleanPayload.model);
      localStorage.setItem("omweb_active_provider", cleanPayload.provider_name);
      localStorage.setItem("omweb_active_llm_override", payloadJson);
      window.dispatchEvent(
        new CustomEvent("omweb:model-change", { detail: cleanPayload })
      );
    }

    setIsOpen(false);
  };

  /**
   * Render the capability badges (reasoning / vision / tools) for a
   * given model key.
   *
   * Returns null when the model is unselected or has no capability
   * flags so the trigger button remains visually clean. Hydration is
   * guarded by `mounted` because the badge calculation depends on
   * `metadataVault`, which is only populated client-side.
   */
  const renderModelBadges = (modelKey: string | null | undefined) => {
    if (!mounted || !modelKey) return null;
    const caps = inferModelCapabilities(modelKey, metadataVault[modelKey]);
    if (!caps.isReasoning && !caps.isVision && !caps.isTools) return null;

    return (
      <span className="inline-flex items-center gap-1 shrink-0 ml-1 font-sans">
        {caps.isReasoning && (
          <span
            title="Reasoning / Deep Thinking"
            className="flex items-center justify-center p-0.5 rounded bg-amber-500/15 text-amber-600 dark:text-amber-400 border border-amber-500/30"
          >
            <Brain size={10} />
          </span>
        )}
        {caps.isVision && (
          <span
            title="Vision & Multimodal"
            className="flex items-center justify-center p-0.5 rounded bg-violet-500/15 text-violet-600 dark:text-violet-400 border border-violet-500/30"
          >
            <Eye size={10} />
          </span>
        )}
        {caps.isTools && (
          <span
            title="Tools & Function Calling"
            className="flex items-center justify-center p-0.5 rounded bg-blue-500/15 text-blue-600 dark:text-blue-400 border border-blue-500/30"
          >
            <Wrench size={10} />
          </span>
        )}
      </span>
    );
  };

  /**
   * Render a provider icon from the shared icon registry when a badge
   * identifier is available. Falls back to a caller-supplied lucide
   * icon so providers that predate the badge field — or whose manifest
   * does not declare one — still render something meaningful.
   *
   * The `badge` value is the canonical icon name stored on the
   * provider record. For cloud providers it originates from
   * `backend/data/models_vault.json`; for local providers it is
   * sourced from `lmstudio_vault.badge` / `ollama_vault.badge`; for
   * packages it is auto-filled by `config_rtr.save_provider_connection()`
   * from the manifest and written onto the connection record.
   *
   * Reading `badge` from the data (rather than hardcoding an icon
   * name at the call site) keeps the icon in sync with whatever the
   * vault declares — no code change is required when a provider
   * updates its badge identifier.
   */
  const renderProviderIcon = (
    badge: string | null | undefined,
    fallback: React.ReactNode
  ) => {
    if (typeof badge === "string" && badge.trim() !== "") {
      return <Icon name={badge.trim()} size={18} />;
    }
    return fallback;
  };

  /**
   * Return the subset of `modelKeys` that are NOT embedding models.
   *
   * Called at render time — not at state-write time — because the
   * metadata vault resolves asynchronously (`fetchServerMetadata()`),
   * after the synchronous localStorage loaders populate the lists.
   * Filtering at render guarantees the dropdown always reflects the
   * latest metadata without requiring the loaders to re-run.
   */
  const filterEmbeddingModels = (modelKeys: string[]): string[] =>
    modelKeys.filter((m) => !isEmbeddingModelKey(m, metadataVault));

  // Local providers — flatten to the visible subset.
  const visibleLocalGPUModels = filterEmbeddingModels(localGPUModels);
  const visibleOllamaModels = filterEmbeddingModels(
    ollamaItem?.savedModels || []
  );

  // Cloud providers — normalize `savedModels` to the visible subset
  // and drop cards whose entire saved list turned out to be
  // embedding-only (they cannot serve chat completions).
  const visibleCloudProviders = activeCloudProviders
    .map((cp) => ({
      ...cp,
      savedModels:
        cp.savedModels && cp.savedModels.length > 0
          ? filterEmbeddingModels(cp.savedModels)
          : cp.model && !isEmbeddingModelKey(cp.model, metadataVault)
          ? [cp.model]
          : [],
    }))
    .filter((cp) => cp.savedModels.length > 0);

  // Custom endpoints — same normalization as cloud providers, using
  // `defaultModel` as the single-model fallback.
  const visibleCustomEndpoints = activeCustomEndpoints
    .map((ce) => ({
      ...ce,
      savedModels:
        ce.savedModels && ce.savedModels.length > 0
          ? filterEmbeddingModels(ce.savedModels)
          : ce.defaultModel &&
            !isEmbeddingModelKey(ce.defaultModel, metadataVault)
          ? [ce.defaultModel]
          : [],
    }))
    .filter((ce) => ce.savedModels.length > 0);

  // Store provider packages — filter each package's model list and
  // drop packages whose entire list is embedding-only.
  const visibleProviderPackages = activeProviderPackages
    .map((pkg) => ({
      ...pkg,
      models: filterEmbeddingModels(pkg.models),
    }))
    .filter((pkg) => pkg.models.length > 0);

  // Null-safe derived labels for the trigger button.
  const displayProvider = activeProvider || "No provider";
  const displayModel = activeModel || "Not selected";

  return (
    <div className="relative inline-block text-left" ref={dropdownRef}>
      <button
        ref={buttonRef}
        type="button"
        onClick={handleToggle}
        className="inline-flex items-center gap-2 h-7 px-2.5 text-[12px] font-mono rounded-md border border-card bg-card hover:bg-muted text-foreground transition-all shadow-sm hover:shadow-md cursor-pointer"
        title="Select Active AI Provider & Model"
      >
        <span className="relative flex h-2 w-2 shrink-0">
          <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75" />
          <span className="relative inline-flex rounded-full h-2 w-2 bg-emerald-500" />
        </span>
        <span className="font-semibold text-primary truncate max-w-[130px]">
          {displayProvider}:
        </span>
        <span className="text-foreground truncate max-w-[140px]">
          {displayModel}
        </span>
        {renderModelBadges(activeModel)}
        <ChevronDown
          size={11}
          className={`text-muted-foreground transition-transform shrink-0 ${
            isOpen ? "rotate-180" : ""
          }`}
        />
      </button>

      {isOpen && (
        <div
          className={`absolute bg-muted border border-card rounded-lg shadow-md p-2 z-50 space-y-2.5
            overflow-y-auto font-sans animate-in fade-in ${
            openUpward ? "bottom-full mb-1.5" : "top-full mt-1.5"
          }`}
          style={{
            left: dropdownLayout.left,
            width: dropdownLayout.width,
            maxHeight: dropdownLayout.maxHeight,
          }}
        >
          <div className="px-2 py-1 text-[10px] font-semibold text-muted-foreground uppercase tracking-wider border-b border-border/60 flex items-center justify-between">
            <span>Verified AI Providers & Models</span>
            <Server size={11} />
          </div>

          {/* ── LM Studio (local GPU) ───────────────────────────── */}
          <div className="rounded-md bg-card border border-card p-1.5 space-y-1 shadow-sm">
            <div className="flex items-center justify-between px-1 py-0.5 text-[11px] font-semibold text-foreground">
              <span className="flex items-center gap-1.5">
                {renderProviderIcon(
                  lmStudioItem?.badge,
                  <Icon name="lm-studio" size={18} />
                )}
                <span>LM Studio (Local GPU)</span>
              </span>
              <span className="text-[10px] text-muted-foreground font-mono">
                {visibleLocalGPUModels.length}{" "}
                {visibleLocalGPUModels.length === 1 ? "model" : "models"}
              </span>
            </div>

            <div className="space-y-0.5 pl-3">
              {visibleLocalGPUModels.map((m) => {
                // `activeProvider` may be null; `(activeProvider || "")`
                // makes the `.includes()` guard null-safe.
                const isSelected =
                  (activeProvider || "").includes("LM Studio") &&
                  activeModel === m;
                return (
                  <button
                    key={m}
                    type="button"
                    onClick={() =>
                      handleSelectEngine({
                        model: m,
                        provider: "lmstudio",
                        provider_name: "LM Studio (Local)",
                        base_url:
                          lmStudioItem?.baseUrl ||
                          "http://127.0.0.1:1234/v1",
                        api_key: lmStudioItem?.apiKey || "",
                        api_type: "",
                      })
                    }
                    className={`w-full flex items-center justify-between px-2 py-1 rounded text-xs text-left transition-colors cursor-pointer ${
                      isSelected
                        ? "bg-primary/10 text-primary font-medium border border-primary/30"
                        : "hover:bg-muted text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    <div className="flex items-center gap-1.5 truncate flex-1 min-w-0 mr-1.5">
                      <span className="font-mono truncate">{m}</span>
                      {renderModelBadges(m)}
                    </div>
                    {isSelected && (
                      <Check size={12} className="text-primary shrink-0 ml-1" />
                    )}
                  </button>
                );
              })}
            </div>
          </div>

          {/* ── Ollama (local server) ───────────────────────────── */}
          {ollamaItem && visibleOllamaModels.length > 0 && (
              <div className="rounded-md bg-card border border-card p-1.5 space-y-1">
                <div className="flex items-center justify-between px-1 py-0.5 text-[11px] font-semibold text-foreground">
                  <span className="flex items-center gap-1.5">
                    {renderProviderIcon(
                      ollamaItem?.badge,
                      <Icon name="ollama" size={18} />
                    )}
                    <span>Ollama (Local Server)</span>
                  </span>
                  <span className="text-[10px] text-muted-foreground font-mono">
                    {visibleOllamaModels.length}{" "}
                    {visibleOllamaModels.length === 1 ? "model" : "models"}
                  </span>
                </div>

                <div className="space-y-0.5 pl-3">
                  {visibleOllamaModels.map((m: string) => {
                    const isSelected =
                      (activeProvider || "").includes("Ollama") &&
                      activeModel === m;
                    const bUrl = ollamaItem.baseUrl.endsWith("/v1")
                      ? ollamaItem.baseUrl
                      : `${ollamaItem.baseUrl}/v1`;
                    return (
                      <button
                        key={m}
                        type="button"
                        onClick={() =>
                          handleSelectEngine({
                            model: m,
                            provider: "ollama",
                            provider_name: "Ollama (Local)",
                            base_url: bUrl,
                            api_key: "",
                            api_type: "",
                          })
                        }
                        className={`w-full flex items-center justify-between px-2 py-1 rounded text-xs text-left transition-colors cursor-pointer ${
                          isSelected
                            ? "bg-primary/10 text-primary font-medium border border-primary/30"
                            : "hover:bg-muted text-muted-foreground hover:text-foreground"
                        }`}
                      >
                        <div className="flex items-center gap-1.5 truncate flex-1 min-w-0 mr-1.5">
                          <span className="font-mono truncate">{m}</span>
                          {renderModelBadges(m)}
                        </div>
                        {isSelected && (
                          <Check
                            size={12}
                            className="text-primary shrink-0 ml-1"
                          />
                        )}
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

          {/* ── Cloud providers (badge-driven icons) ─────────────── */}
          {visibleCloudProviders.length > 0 && (
            <div className="pt-1 border-t border-border/40 space-y-1.5">
              <span className="text-[9px] font-bold text-muted-foreground uppercase px-2 block mb-1">
                Cloud Providers & Saved Models
              </span>

              {visibleCloudProviders.map((cp) => {
                // `savedModels` was already normalized to the visible
                // subset by `visibleCloudProviders` above.
                const modelsList = cp.savedModels;
                return (
                  <div
                    key={cp.id}
                    className="rounded-md bg-card border border-card p-1.5 space-y-1"
                  >
                    <div className="flex items-center justify-between px-1 py-0.5 text-[11px] font-semibold text-foreground">
                      <span className="flex items-center gap-1.5">
                        {renderProviderIcon(
                          cp.badge,
                          <Cloud size={18} className="text-sky-500" />
                        )}
                        <span>{cp.name}</span>
                      </span>
                      <span className="text-[10px] text-muted-foreground font-mono">
                        {modelsList.length}{" "}
                        {modelsList.length === 1 ? "model" : "models"}
                      </span>
                    </div>

                    <div className="space-y-0.5 pl-3">
                      {modelsList.map((m: string) => {
                        const isSelected =
                          activeProvider === cp.name && activeModel === m;
                        return (
                          <button
                            key={m}
                            type="button"
                            onClick={() =>
                              handleSelectEngine({
                                model: m,
                                provider: cp.id,
                                provider_name: cp.name,
                                base_url: cp.baseUrl,
                                api_key: cp.apiKey,
                                api_type: cp.type || "",
                              })
                            }
                            className={`w-full flex items-center justify-between px-2 py-1 rounded text-xs text-left transition-colors cursor-pointer ${
                              isSelected
                                ? "bg-primary/10 text-primary font-medium border border-primary/30"
                                : "hover:bg-muted text-muted-foreground hover:text-foreground"
                            }`}
                          >
                            <div className="flex items-center gap-1.5 truncate flex-1 min-w-0 mr-1.5">
                              <span className="font-mono truncate">{m}</span>
                              {renderModelBadges(m)}
                            </div>
                            {isSelected && (
                              <Check
                                size={12}
                                className="text-primary shrink-0 ml-1"
                              />
                            )}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {/* ── Custom endpoints ─────────────────────────────────── */}
          {visibleCustomEndpoints.length > 0 && (
            <div className="pt-1 border-t border-border/40 space-y-1.5">
              <span className="text-[9px] font-bold text-muted-foreground uppercase px-2 block mb-1">
                Custom Endpoints
              </span>

              {visibleCustomEndpoints.map((ce) => {
                // `savedModels` was already normalized to the visible
                // subset by `visibleCustomEndpoints` above.
                const modelsList = ce.savedModels;
                return (
                  <div
                    key={ce.id}
                    className="rounded-md bg-card border border-card p-1.5 space-y-1"
                  >
                    <div className="flex items-center justify-between px-1 py-0.5 text-[11px] font-semibold text-foreground">
                      <span className="flex items-center gap-1.5">
                        {renderProviderIcon(
                          ce.badge,
                          <Terminal size={12} className="text-amber-500" />
                        )}
                        <span>{ce.name}</span>
                      </span>
                      <span className="text-[10px] text-muted-foreground font-mono">
                        {modelsList.length}{" "}
                        {modelsList.length === 1 ? "model" : "models"}
                      </span>
                    </div>

                    <div className="space-y-0.5 pl-3">
                      {modelsList.map((m: string) => {
                        const isSelected =
                          activeProvider === ce.name && activeModel === m;
                        return (
                          <button
                            key={m}
                            type="button"
                            onClick={() =>
                              handleSelectEngine({
                                model: m,
                                provider: ce.providerId,
                                provider_name: ce.name,
                                base_url: ce.endpointUrl,
                                api_key: ce.apiKey || "",
                                api_type: "",
                              })
                            }
                            className={`w-full flex items-center justify-between px-2 py-1 rounded text-xs text-left transition-colors cursor-pointer ${
                              isSelected
                                ? "bg-primary/10 text-primary font-medium border border-primary/30"
                                : "hover:bg-muted text-muted-foreground hover:text-foreground"
                            }`}
                          >
                            <div className="flex items-center gap-1.5 truncate flex-1 min-w-0 mr-1.5">
                              <span className="font-mono truncate">{m}</span>
                              {renderModelBadges(m)}
                            </div>
                            {isSelected && (
                              <Check
                                size={12}
                                className="text-primary shrink-0 ml-1"
                              />
                            )}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {/* ── Store provider packages ──────────────────────────── */}
          {visibleProviderPackages.length > 0 && (
            <div className="pt-1 border-t border-border/40 space-y-1.5">
              <span className="text-[9px] font-bold text-muted-foreground uppercase px-2 block mb-1">
                Store Provider Packages
              </span>

              {visibleProviderPackages.map((pkg) => (
                <div
                  key={pkg.id}
                  className="rounded-md bg-card border border-card p-1.5 space-y-1"
                >
                  <div className="flex items-center justify-between px-1 py-0.5 text-[11px] font-semibold text-foreground">
                    <span className="flex items-center gap-1.5">
                      {renderProviderIcon(
                        pkg.iconName,
                        <Package size={12} className="text-purple-500" />
                      )}
                      <span>{pkg.displayName}</span>
                    </span>
                    <span className="text-[10px] text-muted-foreground font-mono">
                      {pkg.models.length}{" "}
                      {pkg.models.length === 1 ? "model" : "models"}
                    </span>
                  </div>

                  <div className="space-y-0.5 pl-3">
                    {pkg.models.map((m) => {
                      const isSelected =
                        activeProvider === pkg.displayName &&
                        activeModel === m;
                      return (
                        <button
                          key={m}
                          type="button"
                          onClick={() =>
                            handleSelectEngine({
                              model: m,
                              provider: pkg.id,
                              provider_name: pkg.displayName,
                              // Intentionally empty: the backend
                              // dispatcher resolves base_url and
                              // api_key from `provider_connections`
                              // at request time.
                              base_url: "",
                              api_key: "",
                              api_type: "",
                            })
                          }
                          className={`w-full flex items-center justify-between px-2 py-1 rounded text-xs text-left transition-colors cursor-pointer ${
                            isSelected
                              ? "bg-primary/10 text-primary font-medium border border-primary/30"
                              : "hover:bg-muted text-muted-foreground hover:text-foreground"
                          }`}
                        >
                          <div className="flex items-center gap-1.5 truncate flex-1 min-w-0 mr-1.5">
                            <span className="font-mono truncate">{m}</span>
                            {renderModelBadges(m)}
                          </div>
                          {isSelected && (
                            <Check
                              size={12}
                              className="text-primary shrink-0 ml-1"
                            />
                          )}
                        </button>
                      );
                    })}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export default EngineSelector;

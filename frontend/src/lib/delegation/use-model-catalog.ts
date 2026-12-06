// frontend/src/lib/delegation/use-model-catalog.ts
"use client";

import { useCallback, useEffect, useState } from "react";
import {
  fetchServerMetadata,
  inferModelCapabilities,
  lookupModelMetadata,
} from "@/lib/modelMetadata";
import { fetchPricingRules, resolvePrice, type ModelPrice } from "./pricing";
import type { ModelRef } from "./types";

export interface CatalogModel {
  id: string;
  tools: "supported" | "unsupported" | "unknown";
  reasoning: boolean;
  vision: boolean;
  maxContext: number | null;
  price: ModelPrice;
}

export interface CatalogProvider {
  providerId: string;
  displayName: string;
  family: "cloud" | "custom" | "lmstudio" | "ollama" | "package";
  /**
   * Icon identifier for the provider card header. Matches the same
   * `badge` field that `EngineSelector` renders via `<Icon name=…/>`.
   */
  badge?: string;
  models: CatalogModel[];
}

// ─────────────────────────────────────────────────────────────────────
// Module-level shared state (singleton)
// ─────────────────────────────────────────────────────────────────────
//
// WHY THIS EXISTS
// ---------------
// The hook was previously a self-contained React state owner that ran
// its own fetch cycle on every mount. Two compounding problems:
//
//   1. `DelegationMenu` renders the hook in BOTH `composer.tsx` (an
//      existing chat) AND `chat-landing.tsx` (the landing screen). If
//      both components are ever mounted simultaneously (e.g. during a
//      session transition), the page runs two independent fetch cycles
//      and doubles every request.
//
//   2. `fetchServerMetadata()` dispatches `omweb:metadata-updated` on
//      success, and the hook listens for that same event as a refresh
//      trigger. The event fired by the hook's OWN fetch re-fired the
//      hook — producing an unbounded retry storm visible in the
//      backend logs as hundreds of `GET /api/config/vault` /
//      `/models-metadata` / `/store/providers` / `/telemetry/pricing`
//      requests per second.
//
// THE FIX
// -------
//  * One module-level store holds the catalog. All hook instances
//    subscribe to it and re-render when it changes, so a single
//    fetch populates every consumer.
//
//  * `inflight` guard: while a fetch is running, subsequent calls
//    share the SAME promise instead of launching a new one.
//
//  * Event cooldown (`_EVENT_COOLDOWN_MS = 500`): events triggered
//    during the "settle" window after a fetch are ignored. This
//    breaks the re-entrancy loop because the event fired by a fetch
//    lands inside the cooldown and is dropped.
//
//  * Manual `refresh()` (user clicking "Scan Models" or a settings
//    save) bypasses the cooldown with `force = true` so the user is
//    never blocked. The inflight guard still prevents duplicate work.
// ─────────────────────────────────────────────────────────────────────

interface CatalogStore {
  providers: CatalogProvider[];
  lastFetchAt: number;
  inflight: Promise<void> | null;
  listeners: Set<() => void>;
}

const _store: CatalogStore = {
  providers: [],
  lastFetchAt: 0,
  inflight: null,
  listeners: new Set(),
};

const _EVENT_COOLDOWN_MS = 500;

function _notify() {
  for (const listener of _store.listeners) {
    try {
      listener();
    } catch {
      /* ignore listener errors — a broken consumer cannot stall others */
    }
  }
}

function readJson<T>(key: string, fallback: T): T {
  try {
    return JSON.parse(localStorage.getItem(key) || "null") ?? fallback;
  } catch {
    return fallback;
  }
}

function isLocalUrl(url: unknown): boolean {
  if (typeof url !== "string" || !url) return false;
  try {
    const host = new URL(url).hostname;
    return (
      host === "localhost" ||
      host.startsWith("127.") ||
      host.startsWith("10.") ||
      host.startsWith("192.168.") ||
      /^172\.(1[6-9]|2\d|3[01])\./.test(host)
    );
  } catch {
    return false;
  }
}

async function _buildCatalog(): Promise<CatalogProvider[]> {
  const [vault, rules] = await Promise.all([
    fetchServerMetadata().catch(() => ({})),
    fetchPricingRules(),
  ]);
  const metadataVault = (vault || {}) as Record<string, any>;

  const describe = (
    providerId: string,
    isLocal: boolean,
    modelId: string,
  ): CatalogModel | null => {
    if (!modelId) return null;
    const { meta } = lookupModelMetadata(metadataVault, providerId, modelId);
    const caps = inferModelCapabilities(modelId, meta, providerId);
    if (caps.isEmbedding || /embed/i.test(modelId)) return null;
    return {
      id: modelId,
      tools: caps.toolsState,
      reasoning: caps.isReasoning,
      // `isVision` is part of `inferModelCapabilities`'s return shape
      // in `engine-selector.tsx`. Defensive cast in case the field is
      // ever renamed.
      vision: (caps as any).isVision === true,
      maxContext: caps.maxContext,
      price: resolvePrice(rules, providerId, modelId, isLocal),
    };
  };

  const build = (
    providerId: string,
    displayName: string,
    family: CatalogProvider["family"],
    modelIds: string[],
    isLocal: boolean,
    badge?: string,
  ): CatalogProvider | null => {
    const models = Array.from(new Set(modelIds))
      .map((m) => describe(providerId, isLocal, m))
      .filter((m): m is CatalogModel => m !== null);
    if (models.length === 0) return null;
    return { providerId, displayName, family, badge, models };
  };

  const out: CatalogProvider[] = [];
  const push = (p: CatalogProvider | null) => p && out.push(p);

  for (const cp of readJson<any[]>("omweb_cloud_vault", [])) {
    if (cp.id === "ollama" || !String(cp.apiKey || "").trim()) continue;
    const ids = cp.savedModels?.length
      ? cp.savedModels
      : cp.model
        ? [cp.model]
        : [];
    push(
      build(
        cp.id,
        cp.name || cp.id,
        "cloud",
        ids,
        isLocalUrl(cp.baseUrl),
        cp.badge || cp.id,
      ),
    );
  }
  for (const ce of readJson<any[]>("omweb_custom_endpoints", [])) {
    const ids = ce.savedModels?.length
      ? ce.savedModels
      : ce.defaultModel
        ? [ce.defaultModel]
        : [];
    push(
      build(
        ce.providerId || ce.id,
        ce.name || ce.id,
        "custom",
        ids,
        isLocalUrl(ce.baseUrl),
        ce.badge || ce.id,
      ),
    );
  }
  const lm = readJson<any>("omweb_lmstudio_vault", null);
  const scanned = readJson<string[]>("omweb_scanned_models", []);
  push(
    build(
      "lmstudio",
      "LM Studio",
      "lmstudio",
      [lm?.model, ...scanned, ...(lm?.savedModels || [])].filter(Boolean),
      true,
      lm?.badge || "lm-studio",
    ),
  );
  const ollama = readJson<any>("omweb_ollama_vault", null);
  push(
    build(
      "ollama",
      "Ollama",
      "ollama",
      ollama?.savedModels || [],
      true,
      ollama?.badge || "ollama",
    ),
  );

  try {
    const [pkgRes, vaultRes] = await Promise.all([
      fetch("/api/store/providers").then((r) => r.json()),
      fetch("/api/config/vault").then((r) => r.json()),
    ]);
    const connections: any[] = vaultRes.provider_connections || [];
    const saved: Record<string, { savedModels?: string[] }> =
      vaultRes.provider_package_models || {};
    for (const p of (pkgRes.providers || []) as any[]) {
      const conn = connections.find(
        (c) =>
          c.provider_package_id === p.id && c.is_active && c.enabled,
      );
      if (p.enabled && conn) {
        push(
          build(
            p.id,
            p.display_name || p.name || p.id,
            "package",
            saved[p.id]?.savedModels || [],
            false,
            (conn as any)?.badge || p.badge || p.icon || p.id,
          ),
        );
      }
    }
  } catch {
    /* provider packages are optional */
  }

  return out;
}

function _scheduleRefresh(force: boolean): Promise<void> {
  if (typeof window === "undefined") {
    return Promise.resolve();
  }

  // Share the in-flight promise — never launch a second fetch while
  // one is already running. This is the primary defence against the
  // event-driven re-entrancy loop.
  if (_store.inflight) {
    return _store.inflight;
  }

  // Cooldown for automatic (event-triggered) refreshes. A user-driven
  // refresh passes `force = true` and skips this gate, so clicking
  // "rescan" is never blocked by the cooldown.
  if (!force) {
    const sinceLast = Date.now() - _store.lastFetchAt;
    if (sinceLast < _EVENT_COOLDOWN_MS) {
      return Promise.resolve();
    }
  }

  _store.inflight = _buildCatalog()
    .then((providers) => {
      _store.providers = providers;
      _store.lastFetchAt = Date.now();
      _notify();
    })
    .catch(() => {
      // A single failed fetch keeps the previous snapshot. This is
      // intentional: the picker stays usable during a transient
      // backend hiccup instead of collapsing to "no models".
    })
    .finally(() => {
      _store.inflight = null;
    });

  return _store.inflight;
}

export function findModel(
  catalog: CatalogProvider[],
  ref?: Pick<ModelRef, "provider_id" | "model_id">,
): CatalogModel | undefined {
  if (!ref) return undefined;
  return catalog
    .find((p) => p.providerId === ref.provider_id)
    ?.models.find((m) => m.id === ref.model_id);
}

export function useModelCatalog() {
  const [providers, setProviders] = useState<CatalogProvider[]>(
    () => _store.providers,
  );

  useEffect(() => {
    // Subscribe to the shared store. Re-render whenever any fetch
    // (from any hook instance) completes.
    const listener = () => setProviders(_store.providers);
    _store.listeners.add(listener);

    // First-ever mount triggers the initial fetch. Subsequent mounts
    // find `providers` already populated and skip the network round-
    // trip — the store notifies them via the listener on mount (the
    // `useState` initializer already captures the latest snapshot, so
    // a synchronous listener call here is not needed).
    if (_store.providers.length === 0) {
      void _scheduleRefresh(true);
    }

    // Each mounted instance adds its own window-event listeners. The
    // store's `inflight` guard and cooldown make these safe to
    // duplicate: the first listener that fires schedules a refresh,
    // the rest are absorbed.
    const onAny = () => {
      void _scheduleRefresh(false);
    };
    window.addEventListener("omweb:vault-updated", onAny);
    window.addEventListener("omweb:provider-package-updated", onAny);
    window.addEventListener("omweb:metadata-updated", onAny);

    return () => {
      _store.listeners.delete(listener);
      window.removeEventListener("omweb:vault-updated", onAny);
      window.removeEventListener(
        "omweb:provider-package-updated",
        onAny,
      );
      window.removeEventListener("omweb:metadata-updated", onAny);
    };
  }, []);

  const refresh = useCallback(() => _scheduleRefresh(true), []);

  return { providers, refresh };
}

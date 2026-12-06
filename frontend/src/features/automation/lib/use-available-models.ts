// frontend/src/features/automation/lib/use-available-models.ts

"use client";

/**
 * Enumerate every model the user can pick, using the SAME data
 * sources as the chat engine selector
 * (`frontend/src/components/chat/engine-selector.tsx`).
 *
 * The project does not have a single canonical "list all models"
 * endpoint. The answer is composed from four sources:
 *
 *   * LM Studio   — localStorage["omweb_lmstudio_vault"]
 *                   + localStorage["omweb_scanned_models"]
 *   * Ollama      — localStorage["omweb_ollama_vault"]
 *   * Cloud       — localStorage["omweb_cloud_vault"]
 *   * Custom      — localStorage["omweb_custom_endpoints"]
 *   * Packages    — `/api/store/providers` + `/api/config/vault`
 *
 * Re-entrancy warning
 * -------------------
 * `fetchVault()` dispatches an `omweb:vault-updated` window event
 * when it completes. Any listener that reacts to that event by
 * calling `fetchVault()` again creates an infinite loop: fetch ->
 * dispatch -> refetch -> dispatch ...
 *
 * The engine selector avoided this because its
 * `omweb:vault-updated` handler only re-read localStorage (which
 * was already synced by the original fetch). This hook copies that
 * pattern verbatim:
 *
 *   1. On mount, call `fetchVault()` ONCE to sync localStorage.
 *   2. Read every provider from localStorage.
 *   3. Fetch packages from the network separately (their own
 *      requests never dispatch `omweb:vault-updated`).
 *   4. On `omweb:vault-updated`, ONLY re-read localStorage. Never
 *      call `fetchVault()` from inside the handler.
 */

import { useCallback, useEffect, useMemo, useState } from "react";

import { fetchVault } from "@/lib/vault";
import { fetchServerMetadata } from "@/lib/modelMetadata";

export type ProviderCategory = "local" | "cloud" | "custom" | "package";

export interface AvailableModel {
  providerId: string;
  providerName: string;
  modelId: string;
  modelLabel: string;
  badge: string | null;
  category: ProviderCategory;
  isEmbedding: boolean;
}

export interface AvailableProvider {
  providerId: string;
  providerName: string;
  badge: string | null;
  category: ProviderCategory;
  models: AvailableModel[];
}

export interface AvailableModelsState {
  models: AvailableModel[];
  byProvider: AvailableProvider[];
  loading: boolean;
  error: string | null;
  reload: () => void;
}

// ---------------------------------------------------------------------------
// localStorage helpers (safe, synchronous, never throw)
// ---------------------------------------------------------------------------

function safeParse<T>(raw: string | null, fallback: T): T {
  if (!raw) return fallback;
  try {
    return JSON.parse(raw) as T;
  } catch {
    return fallback;
  }
}

function isEmbedding(
  modelId: string,
  providerId: string,
  metadataVault: Record<string, unknown>,
): boolean {
  for (const key of [`${providerId}::${modelId}`, modelId]) {
    const entry = metadataVault[key];
    if (entry && typeof entry === "object") {
      const e = entry as Record<string, unknown>;
      const caps = e.capabilities;
      if (
        caps &&
        typeof caps === "object" &&
        (caps as Record<string, unknown>).is_embedding === true
      ) {
        return true;
      }
      if (e.is_embedding === true) return true;
      if (e.type === "embeddings") return true;
    }
  }
  return /embed/i.test(modelId);
}

function buildBucket(
  providerId: string,
  providerName: string,
  badge: string | null,
  category: ProviderCategory,
  modelIds: string[],
  metadataVault: Record<string, unknown>,
): AvailableProvider {
  return {
    providerId,
    providerName,
    badge,
    category,
    models: modelIds.map((m) => ({
      providerId,
      providerName,
      modelId: m,
      modelLabel: m,
      badge,
      category,
      isEmbedding: isEmbedding(m, providerId, metadataVault),
    })),
  };
}

/**
 * Read local providers (LM Studio, Ollama, cloud, custom) purely
 * from localStorage. This function is SYNCHRONOUS and side-effect
 * free — safe to call from event handlers.
 *
 * The values are populated by `syncLocalStorage()` inside
 * `lib/vault.ts` on every `fetchVault()` completion.
 */
function readLocalProviders(
  metadataVault: Record<string, unknown>,
): AvailableProvider[] {
  if (typeof window === "undefined") return [];
  const buckets: AvailableProvider[] = [];

  // ── LM Studio ──
  const lm = safeParse<Record<string, unknown> | null>(
    localStorage.getItem("omweb_lmstudio_vault"),
    null,
  );
  const scanned = safeParse<string[]>(
    localStorage.getItem("omweb_scanned_models"),
    [],
  );
  if (lm || scanned.length > 0) {
    const base =
      typeof lm?.model === "string" ? (lm.model as string) : null;
    const saved =
      lm && Array.isArray(lm.savedModels)
        ? (lm.savedModels as string[])
        : [];
    const all = Array.from(
      new Set(
        [base, ...saved, ...scanned].filter(
          (m): m is string => typeof m === "string" && m.length > 0,
        ),
      ),
    );
    if (all.length > 0) {
      buckets.push(
        buildBucket(
          "lmstudio",
          "LM Studio",
          typeof lm?.badge === "string" ? (lm.badge as string) : "lm-studio",
          "local",
          all,
          metadataVault,
        ),
      );
    }
  }

  // ── Ollama ──
  const ol = safeParse<Record<string, unknown> | null>(
    localStorage.getItem("omweb_ollama_vault"),
    null,
  );
  const olSaved =
    ol && Array.isArray(ol.savedModels) ? (ol.savedModels as string[]) : [];
  if (olSaved.length > 0) {
    buckets.push(
      buildBucket(
        "ollama",
        "Ollama",
        typeof ol?.badge === "string" ? (ol.badge as string) : "ollama",
        "local",
        olSaved,
        metadataVault,
      ),
    );
  }

  // ── Cloud ──
  const cloud = safeParse<Array<Record<string, unknown>>>(
    localStorage.getItem("omweb_cloud_vault"),
    [],
  );
  for (const cp of cloud) {
    if (!cp || typeof cp !== "object") continue;
    if (cp.id === "ollama") continue;
    if (
      typeof cp.apiKey !== "string" ||
      (cp.apiKey as string).trim() === ""
    ) {
      continue;
    }
    const id = typeof cp.id === "string" ? cp.id : null;
    if (!id) continue;
    const name = typeof cp.name === "string" ? cp.name : id;
    const saved = Array.isArray(cp.savedModels)
      ? (cp.savedModels as string[])
      : typeof cp.model === "string"
        ? [cp.model]
        : [];
    if (saved.length === 0) continue;
    buckets.push(
      buildBucket(
        id,
        name,
        typeof cp.badge === "string" ? cp.badge : null,
        "cloud",
        saved,
        metadataVault,
      ),
    );
  }

  // ── Custom endpoints ──
  const custom = safeParse<Array<Record<string, unknown>>>(
    localStorage.getItem("omweb_custom_endpoints"),
    [],
  );
  for (const ce of custom) {
    if (!ce || typeof ce !== "object") continue;
    const id =
      typeof ce.providerId === "string"
        ? ce.providerId
        : typeof ce.id === "string"
          ? ce.id
          : null;
    if (!id) continue;
    const name = typeof ce.name === "string" ? ce.name : id;
    const saved = Array.isArray(ce.savedModels)
      ? (ce.savedModels as string[])
      : typeof ce.defaultModel === "string"
        ? [ce.defaultModel]
        : [];
    if (saved.length === 0) continue;
    buckets.push(
      buildBucket(
        id,
        name,
        typeof ce.badge === "string" ? ce.badge : null,
        "custom",
        saved,
        metadataVault,
      ),
    );
  }

  return buckets;
}

/**
 * Read installed provider packages. This function performs TWO
 * plain HTTP GETs (never `fetchVault`!) so it cannot trigger the
 * `omweb:vault-updated` re-entrancy loop described at the top of
 * the file.
 */
async function readProviderPackages(
  metadataVault: Record<string, unknown>,
): Promise<AvailableProvider[]> {
  let pkgsJson: unknown;
  let vaultJson: unknown;
  try {
    const [pkgsRes, vaultRes] = await Promise.all([
      fetch("/api/store/providers", {
        cache: "no-store",
        headers: { Accept: "application/json" },
      }).then((r) => r.json()),
      fetch("/api/config/vault", {
        cache: "no-store",
        headers: { Accept: "application/json" },
      }).then((r) => r.json()),
    ]);
    pkgsJson = pkgsRes;
    vaultJson = vaultRes;
  } catch {
    return [];
  }

  const providers =
    pkgsJson && typeof pkgsJson === "object" && "providers" in pkgsJson
      ? (pkgsJson as { providers?: unknown }).providers
      : null;
  const connections =
    vaultJson && typeof vaultJson === "object" && "provider_connections" in vaultJson
      ? (vaultJson as { provider_connections?: unknown }).provider_connections
      : null;
  const packageModels =
    vaultJson && typeof vaultJson === "object" && "provider_package_models" in vaultJson
      ? (vaultJson as { provider_package_models?: unknown }).provider_package_models
      : null;

  if (!Array.isArray(providers)) return [];
  const conns = Array.isArray(connections) ? connections : [];
  const modelsMap =
    packageModels && typeof packageModels === "object"
      ? (packageModels as Record<string, unknown>)
      : {};

  const buckets: AvailableProvider[] = [];
  for (const p of providers) {
    if (!p || typeof p !== "object") continue;
    const pp = p as Record<string, unknown>;
    if (pp.enabled !== true) continue;
    const id = typeof pp.id === "string" ? pp.id : null;
    if (!id) continue;

    const conn = conns.find((c) => {
      if (!c || typeof c !== "object") return false;
      const cc = c as Record<string, unknown>;
      return (
        cc.provider_package_id === id &&
        cc.is_active === true &&
        cc.enabled === true
      );
    }) as Record<string, unknown> | undefined;
    if (!conn) continue;

    const pkgEntry =
      id in modelsMap && typeof modelsMap[id] === "object"
        ? (modelsMap[id] as Record<string, unknown>)
        : null;
    const saved =
      pkgEntry && Array.isArray(pkgEntry.savedModels)
        ? (pkgEntry.savedModels as string[])
        : [];
    if (saved.length === 0) continue;

    const displayName =
      typeof pp.display_name === "string"
        ? pp.display_name
        : typeof pp.name === "string"
          ? pp.name
          : id;
    const badge =
      typeof conn.badge === "string"
        ? conn.badge
        : typeof pp.badge === "string"
          ? pp.badge
          : typeof pp.icon === "string"
            ? pp.icon
            : id;

    buckets.push(
      buildBucket(id, displayName, badge, "package", saved, metadataVault),
    );
  }

  return buckets;
}

// ---------------------------------------------------------------------------
// Hook
// ---------------------------------------------------------------------------

export function useAvailableModels(): AvailableModelsState {
  const [localBuckets, setLocalBuckets] = useState<AvailableProvider[]>([]);
  const [packageBuckets, setPackageBuckets] = useState<AvailableProvider[]>(
    [],
  );
  const [metadataVault, setMetadataVault] = useState<Record<string, unknown>>(
    {},
  );
  const [loadingLocal, setLoadingLocal] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);

  const reload = useCallback(() => {
    setNonce((n) => n + 1);
  }, []);

  // ────────────────────────────────────────────────────────────────
  // Mount effect — mirrors `engine-selector.tsx` exactly:
  //   1. fetchVault() ONCE to sync localStorage
  //   2. read local providers (synchronous)
  //   3. fetch packages (separate requests, cannot recurse)
  // ────────────────────────────────────────────────────────────────
  useEffect(() => {
    let cancelled = false;
    setLoadingLocal(true);
    setError(null);

    (async () => {
      // Metadata first — cheap and fast, avoids embedding flicker.
      let metaObj: Record<string, unknown> = {};
      try {
        const meta = await fetchServerMetadata().catch(() => null);
        metaObj =
          meta && typeof meta === "object"
            ? (meta as Record<string, unknown>)
            : {};
      } catch {
        // ignore — non-fatal, filtering just falls back to name patterns
      }
      if (cancelled) return;
      setMetadataVault(metaObj);

      // Sync localStorage from the server. This dispatches
      // `omweb:vault-updated` at the end — our handler ONLY re-reads
      // localStorage, so it cannot cause a loop.
      try {
        await fetchVault();
      } catch {
        // ignore — we still have whatever was in localStorage before
      }
      if (cancelled) return;

      // Local providers are ready now.
      setLocalBuckets(readLocalProviders(metaObj));
      setLoadingLocal(false);

      // Packages in the background — the skeleton is already gone.
      try {
        const packages = await readProviderPackages(metaObj);
        if (cancelled) return;
        setPackageBuckets(packages);
      } catch {
        if (!cancelled) setPackageBuckets([]);
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [nonce]);

  // ────────────────────────────────────────────────────────────────
  // Reactive listeners — mirror `engine-selector.tsx`.
  // CRITICAL: the vault handler MUST NOT call fetchVault() or reload().
  // It only re-reads localStorage, which was already synced by the
  // dispatcher.
  // ────────────────────────────────────────────────────────────────
  useEffect(() => {
    if (typeof window === "undefined") return;

    const onVaultUpdated = () => {
      setLocalBuckets(readLocalProviders(metadataVault));
    };

    const onPackageUpdated = () => {
      void readProviderPackages(metadataVault)
        .then(setPackageBuckets)
        .catch(() => setPackageBuckets([]));
    };

    const onMetadataUpdated = (e: Event) => {
      const detail = (e as CustomEvent).detail;
      if (detail && typeof detail === "object") {
        setMetadataVault(detail as Record<string, unknown>);
      }
    };

    window.addEventListener("omweb:vault-updated", onVaultUpdated);
    window.addEventListener(
      "omweb:provider-package-updated",
      onPackageUpdated,
    );
    window.addEventListener("omweb:metadata-updated", onMetadataUpdated);

    return () => {
      window.removeEventListener("omweb:vault-updated", onVaultUpdated);
      window.removeEventListener(
        "omweb:provider-package-updated",
        onPackageUpdated,
      );
      window.removeEventListener("omweb:metadata-updated", onMetadataUpdated);
    };
  }, [metadataVault]);

  // ────────────────────────────────────────────────────────────────
  // Merge local + packages, filter embeddings
  // ────────────────────────────────────────────────────────────────
  const byProvider = useMemo(() => {
    const merged = [...localBuckets, ...packageBuckets];
    return merged
      .map((b) => ({
        ...b,
        models: b.models.filter((m) => !m.isEmbedding),
      }))
      .filter((b) => b.models.length > 0);
  }, [localBuckets, packageBuckets]);

  const models = useMemo(
    () => byProvider.flatMap((b) => b.models),
    [byProvider],
  );

  return {
    models,
    byProvider,
    loading: loadingLocal,
    error,
    reload,
  };
}

"use client";

import { useCallback, useRef, useState } from "react";
import type { ExtensionDefinition } from "@/lib/types";
import type {
  ExtensionCatalogInstallResult,
  ExtensionCatalogInstallState,
  ExtensionCatalogItem,
  ExtensionCatalogListResponse,
  ExtensionInstallJob,
  ExtensionInstallJobView,
} from "../_types/extensionCatalog";
import { getApiUrl } from "./useStoreData";

/** Structured API error carrying the backend {error, code, details}. */
export class ExtensionCatalogApiError extends Error {
  code: string;
  details: Record<string, unknown>;

  constructor(message: string, code?: string, details?: Record<string, unknown>) {
    super(message);
    this.name = "ExtensionCatalogApiError";
    this.code = code || "UNKNOWN";
    this.details = details || {};
  }
}

/** Interval between install-status polls (ms). */
const POLL_INTERVAL_MS = 1000;
/** Hard cap on poll iterations (~10 min) to avoid an infinite loop. */
const MAX_POLLS = 600;

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

/**
 * Extract a structured error from a non-OK fetch response.
 * The backend uses ``{detail: {error, code, details}}``.
 */
async function toApiError(res: Response): Promise<ExtensionCatalogApiError> {
  const body = await res.json().catch(() => ({}));
  const detail = body?.detail || {};
  return new ExtensionCatalogApiError(
    detail.error || `HTTP ${res.status}`,
    detail.code,
    detail.details,
  );
}

/**
 * Hook owning the Extension Catalog state and the async install flow.
 *
 * Mirrors ``useAgentCatalog`` for catalog browsing, but the install
 * path is job-based: POST install returns a job_id, then this hook
 * polls install-status for real logs until the job terminates. The
 * install modal is a pure view over ``installJob``.
 *
 * @param onReloadExtensions Called after a successful install so the
 *        installed-extensions list (owned by useStoreData) refreshes
 *        and the new server appears in the Installed tab.
 */
export function useExtensionCatalog(onReloadExtensions?: () => void | Promise<void>) {
  // ── Catalog state ─────────────────────────────────────────────
  const [catalogItems, setCatalogItems] = useState<ExtensionCatalogItem[]>([]);
  const [isCatalogLoading, setIsCatalogLoading] = useState(false);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [isCatalogRefreshing, setIsCatalogRefreshing] = useState(false);
  const [catalogEnabled, setCatalogEnabled] = useState(true);

  // ── Install state ─────────────────────────────────────────────
  const [installingCatalogId, setInstallingCatalogId] = useState<string | null>(null);
  const [installJob, setInstallJob] = useState<ExtensionInstallJobView | null>(null);

  // ── Modal state ───────────────────────────────────────────────
  const [detailsItem, setDetailsItem] = useState<ExtensionCatalogItem | null>(null);
  const [installModalItem, setInstallModalItem] = useState<ExtensionCatalogItem | null>(null);

  // Cancellation flag for the polling loop (set on modal close/unmount).
  const cancelPollRef = useRef(false);

  /** Fetch the catalog. Called lazily when the Catalog tab opens. */
  const fetchCatalog = useCallback(async () => {
    setIsCatalogLoading(true);
    setCatalogError(null);
    try {
      const res = await fetch(getApiUrl("/api/store/extensions/catalog"));
      if (!res.ok) throw await toApiError(res);
      const data: ExtensionCatalogListResponse = await res.json();
      setCatalogItems(data.items || []);
      if (data.status_info && typeof data.status_info.enabled === "boolean") {
        setCatalogEnabled(data.status_info.enabled);
      }
    } catch (exc) {
      setCatalogError(exc instanceof Error ? exc.message : "Failed to load extension catalog");
    } finally {
      setIsCatalogLoading(false);
    }
  }, []);

  /** Force-refresh the remote catalog (bypasses the 24h TTL). */
  const refreshCatalog = useCallback(async () => {
    setIsCatalogRefreshing(true);
    setCatalogError(null);
    try {
      const res = await fetch(getApiUrl("/api/store/extensions/catalog/refresh"), {
        method: "POST",
      });
      if (!res.ok) throw await toApiError(res);
      await fetchCatalog();
    } catch (exc) {
      setCatalogError(exc instanceof Error ? exc.message : "Failed to refresh extension catalog");
    } finally {
      setIsCatalogRefreshing(false);
    }
  }, [fetchCatalog]);

  /**
   * Poll a running install job until it terminates. Updates the live
   * logs on every tick and resolves to a terminal result. Honors the
   * cancellation flag so closing the modal stops the loop.
   */
  const pollJob = useCallback(
    async (jobId: string, item: ExtensionCatalogItem): Promise<ExtensionCatalogInstallResult> => {
      for (let i = 0; i < MAX_POLLS; i++) {
        if (cancelPollRef.current) {
          return { success: false, error: "Install cancelled.", code: "CANCELLED" };
        }
        await sleep(POLL_INTERVAL_MS);
        if (cancelPollRef.current) {
          return { success: false, error: "Install cancelled.", code: "CANCELLED" };
        }

        let job: ExtensionInstallJob | null = null;
        try {
          const res = await fetch(
            getApiUrl(`/api/store/extensions/catalog/install-status/${encodeURIComponent(jobId)}`),
          );
          if (!res.ok) continue; // transient; retry next tick
          const data = await res.json();
          job = (data.job || data) as ExtensionInstallJob;
        } catch {
          continue; // network blip; retry next tick
        }
        if (!job) continue;

        const logs = Array.isArray(job.logs) ? job.logs : [];
        setInstallJob((prev) => (prev ? { ...prev, logs } : prev));

        if (job.status === "success") {
          const r = (job.result || {}) as Record<string, any>;
          return {
            success: true,
            extensionId: r.id || item.id,
            version: r.catalog_version || r.version || item.version,
            name: r.name || item.display_name || item.name,
          };
        }
        if (job.status === "failed") {
          const err = job.error;
          const message =
            typeof err === "string"
              ? err
              : err?.error || "Install failed. See the log for details.";
          const code = typeof err === "object" && err ? err.code : undefined;
          return { success: false, error: message, code };
        }
      }
      return {
        success: false,
        error: "Install timed out while waiting for the backend job.",
        code: "EXTENSION_CATALOG_POLL_TIMEOUT",
      };
    },
    [],
  );

  /**
   * Start the install (invoked by the modal's confirmation button).
   * POSTs the install request, then polls the returned job to completion.
   */
  const startInstall = useCallback(
    async (item: ExtensionCatalogItem) => {
      cancelPollRef.current = false;
      setInstallingCatalogId(item.id);
      setInstallJob({
        jobId: null,
        status: "running",
        logs: [`[system] Requesting install of ${item.id} v${item.version}...`],
        result: null,
      });

      let result: ExtensionCatalogInstallResult;
      try {
        const res = await fetch(
          getApiUrl(`/api/store/extensions/catalog/${encodeURIComponent(item.id)}/install`),
          { method: "POST" },
        );
        if (!res.ok) throw await toApiError(res);
        const data = await res.json();
        const jobId: string | undefined = data.job_id;
        if (!jobId) {
          throw new ExtensionCatalogApiError(
            "Backend did not return an install job id.",
            "EXTENSION_CATALOG_NO_JOB_ID",
          );
        }
        setInstallJob((prev) => (prev ? { ...prev, jobId } : prev));
        result = await pollJob(jobId, item);
      } catch (exc) {
        result = {
          success: false,
          error: exc instanceof Error ? exc.message : "Install failed unexpectedly",
          code: exc instanceof ExtensionCatalogApiError ? exc.code : "UNKNOWN",
        };
      }

      setInstallJob((prev) =>
        prev
          ? { ...prev, status: result.success ? "success" : "failed", result }
          : prev,
      );
      setInstallingCatalogId(null);

      if (result.success && onReloadExtensions) {
        await onReloadExtensions();
      }
    },
    [pollJob, onReloadExtensions],
  );

  /** Derive install state by matching against installed extensions. */
  const computeInstallState = useCallback(
    (item: ExtensionCatalogItem, installed: ExtensionDefinition[]): ExtensionCatalogInstallState => {
      const match =
        installed.find((e) => e.id.toLowerCase() === item.id.toLowerCase()) || null;
      return {
        isInstalled: Boolean(match),
        isActive: match?.status === "active",
        installedVersion: match ? ((match as any).version ?? null) : null,
        installedExtension: match,
      };
    },
    [],
  );

  // ── Modal handlers ────────────────────────────────────────────
  const openDetails = useCallback((item: ExtensionCatalogItem) => setDetailsItem(item), []);
  const closeDetails = useCallback(() => setDetailsItem(null), []);

  const openInstallModal = useCallback((item: ExtensionCatalogItem) => {
    cancelPollRef.current = false;
    setInstallModalItem(item);
    setInstallJob(null); // confirmation phase
  }, []);

  const closeInstallModal = useCallback(() => {
    cancelPollRef.current = true; // stop any in-flight polling
    setInstallModalItem(null);
    setInstallJob(null);
  }, []);

  return {
    // Catalog state
    catalogItems,
    isCatalogLoading,
    catalogError,
    isCatalogRefreshing,
    catalogEnabled,
    // Install state
    installingCatalogId,
    installJob,
    // Modal state
    detailsItem,
    installModalItem,
    // Actions
    fetchCatalog,
    refreshCatalog,
    startInstall,
    computeInstallState,
    // Modal handlers
    openDetails,
    closeDetails,
    openInstallModal,
    closeInstallModal,
  };
}

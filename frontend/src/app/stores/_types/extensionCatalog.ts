/**
 * Extension Catalog types (Store → Extensions → Catalog tab).
 *
 * Mirrors the Skill Catalog types in ``store.ts`` but specialized for
 * MCP extensions. Kept in a dedicated module so the large shared
 * ``store.ts`` file does not need to be edited to ship the feature.
 *
 * Backend API contract (Phase 2 router, prefix /api/store/extensions):
 *
 *   GET  /catalog                       → ExtensionCatalogListResponse
 *   GET  /catalog/status                → { status, catalog: {...} }
 *   GET  /catalog/{item_id}             → { status, item }
 *   POST /catalog/refresh               → { status, total, message, status_info }
 *   POST /catalog/{item_id}/install     → 202 { status: "accepted", job_id, message }
 *   GET  /catalog/install-status/{job}  → { status: "ok", job: ExtensionInstallJob }
 *
 * The install is ASYNCHRONOUS (unlike skills/agents): the POST returns
 * immediately with a job_id, and the frontend polls install-status for
 * real progress logs until the job reaches a terminal state. This is
 * required because bundle installs may run pip/npm for several minutes.
 */

import type { ExtensionDefinition } from "@/lib/types";

/**
 * One catalog item describing an installable MCP extension.
 *
 * The identity trio (id / name / version) is always present; every
 * other field is optional because builtin seeds ship preview-only
 * entries and future authors may publish less metadata. Install
 * requires BOTH download_url AND a valid checksum_sha256; missing
 * either makes the item preview-only (Install button disabled).
 */
export interface ExtensionCatalogItem {
  // -- Identity ---------------------------------------------------
  id: string;
  name: string;
  display_name?: string | null;
  description: string;
  version: string;

  // -- Source (the installability gate) ---------------------------
  download_url?: string | null;
  checksum_sha256?: string | null;

  // -- Branding ---------------------------------------------------
  brand_color?: string | null;
  icon?: string | null;
  icon_type?: "name" | "svg";

  // -- Publisher --------------------------------------------------
  author?: string | null;
  author_url?: string | null;
  homepage?: string | null;
  developer?: DeveloperInfo | null;
  repository_url?: string | null;
  license?: string | null;
  docs_url?: string | null;

  // -- Extension-specific -----------------------------------------
  /** UI metadata only; the install pipeline is identical for both. */
  install_kind?: "bundle" | "config";
  transport?: "stdio" | "http" | "sse" | "streamable-http";
  runtime?: "python" | "node" | null;
  auth_strategy?: "none" | "env" | "oauth";
  /** Credential field keys the user must fill AFTER install. */
  required_env_keys?: string[];
  /** Remote endpoint for config-kind servers (shown pre-install). */
  server_url?: string | null;
  /** Local command for stdio servers (shown pre-install). */
  command_preview?: string | null;
  /** Expected tool names, for the details preview. */
  tools_preview?: string[];

  // -- Discovery --------------------------------------------------
  tags: string[];

  // -- Trust & lifecycle ------------------------------------------
  trust: "verified" | "community" | "unverified";
  stability: "experimental" | "beta" | "stable" | "deprecated";
  release_date?: string | null;
  deprecation_message?: string | null;

  // -- Install-time warnings --------------------------------------
  /** Advisory strings shown in the confirmation dialog. */
  install_warnings: string[];

  // -- Computed by backend at load time ---------------------------
  installable: boolean;
  installability_reason: string;

  // -- Optional install-state enrichment (Phase 2 router) ---------
  // The frontend can also derive these client-side by matching the
  // installed extensions array; these fields are used when present.
  is_installed?: boolean;
  is_active?: boolean;
  installed_version?: string | null;
  update_available?: boolean;
  is_builtin?: boolean;
  needs_credentials?: boolean;
}

/** Structured publisher metadata (mirrors the backend DeveloperInfo). */
export interface DeveloperInfo {
  name: string;
  url?: string | null;
  email?: string | null;
  avatar_url?: string | null;
  github_username?: string | null;
  verified?: boolean;
}

/**
 * Derived install state, computed by matching a catalog item against
 * the installed extensions array (catalogItem.id === extension.id).
 * Parallel to SkillCatalogInstallState.
 */
export interface ExtensionCatalogInstallState {
  isInstalled: boolean;
  /** True when the matching server status === "active". */
  isActive: boolean;
  installedVersion: string | null;
  installedExtension: ExtensionDefinition | null;
}

/** Response body of GET /api/store/extensions/catalog. */
export interface ExtensionCatalogListResponse {
  status: string;
  items: ExtensionCatalogItem[];
  total: number;
  status_info?: {
    enabled: boolean;
    item_count: number;
    builtin_count: number;
    custom_count: number;
    remote_count: number;
    remote_url_configured: boolean;
    remote_url_effective: string | null;
    remote_cache_age_seconds: number | null;
    remote_last_error: string | null;
  };
}

/** Terminal result of a catalog install, consumed by the install modal. */
export type ExtensionCatalogInstallResult =
  | {
      success: true;
      extensionId: string;
      version: string;
      name: string;
    }
  | {
      success: false;
      error: string;
      code?: string;
    };

/** Raw job record returned by GET /catalog/install-status/{job_id}. */
export interface ExtensionInstallJob {
  job_id: string;
  status: "running" | "success" | "failed";
  logs: string[];
  result: Record<string, unknown> | null;
  error: { error?: string; code?: string; details?: Record<string, unknown> } | string | null;
  started_at: string | null;
  finished_at: string | null;
}

/**
 * View-model the install modal renders. ``null`` means the modal is
 * in the confirmation phase (install not started yet). Once started,
 * this object carries the live job status, real backend logs, and the
 * terminal result.
 */
export interface ExtensionInstallJobView {
  jobId: string | null;
  status: "running" | "success" | "failed";
  logs: string[];
  result: ExtensionCatalogInstallResult | null;
}

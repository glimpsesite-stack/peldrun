// frontend/src/lib/storage/schema.ts

import { z } from "zod";

/**
 * Storage schema for PELDRUN-Web.
 *
 * Explicitly separates SSR-critical cookies from client-only local
 * storage.
 *
 * Design rule: this schema MUST NOT carry hardcoded defaults for any
 * value whose authoritative source lives on the backend. Doing so
 * silently pins the browser to stale values (a model that was
 * uninstalled, a port that was reassigned, a provider that was
 * replaced). Instead, the corresponding fields are nullable/empty and
 * the application is expected to populate them on first use from the
 * backend configuration endpoint (e.g. `/api/llm/config`) or from the
 * active provider discovery response.
 *
 * Backward compatibility: existing users who already have a concrete
 * value stored in localStorage keep it. Only the *initial* default for
 * new users changes.
 */
export const storageSchema = {
  // ------------------------------------------------------------
  // SSR-critical cookies (layout & rendering preferences)
  // ------------------------------------------------------------
  sidebar_state: {
    tier: "cookie",
    schema: z.enum(["expanded", "collapsed"]),
    defaultValue: "expanded",
  },

  right_panel_open: {
    tier: "cookie",
    schema: z.boolean(),
    defaultValue: false,
  },

  theme: {
    tier: "cookie",
    schema: z.enum(["light", "dark", "system"]),
    defaultValue: "system",
  },

  locale: {
    tier: "cookie",
    schema: z.string().regex(/^[a-z]{2}(?:-[A-Z]{2})?$/),
    defaultValue: "en",
  },

  // ------------------------------------------------------------
  // Client-only configuration (local runtime preferences)
  // ------------------------------------------------------------
  exec_mode: {
    tier: "local",
    schema: z.enum(["agent", "chat"]),
    defaultValue: "agent",
  },

  // Reasoning effort level chosen by the user.
  //
  // This is a FREE STRING, not an enum. Reason:
  //
  //   * The set of valid levels is provider- AND model-specific
  //     (OpenAI o1 rejects "none"; gpt-5 adds "minimal"; Anthropic
  //     maps levels to a token budget; LM Studio reports its own
  //     allowed_options per model).
  //   * The backend exposes the authoritative list via
  //     GET /api/config/reasoning-capabilities. The selector UI
  //     fetches that list and validates the stored value against it
  //     on every model change.
  //
  // Pinning the type to a fixed enum here would silently reject any
  // level a future provider introduces (e.g. "minimal") before it
  // ever reaches the UI. The schema stays permissive; the selector is
  // the validator.
  //
  // Backward compatibility:
  //   * Existing stored values ("none", "low", "medium", "high") are
  //     still valid — nothing is migrated.
  //   * The "none" default is preserved so a first-time user gets the
  //     same initial behavior as before.
  reasoning_effort: {
    tier: "local",
    schema: z.string().min(1).max(32),
    defaultValue: "none",
  },

  // The active model selection. `null` means "not yet selected": the
  // consuming code MUST resolve the effective model from the backend
  // (config.toml / model discovery) instead of assuming any name.
  active_model: {
    tier: "local",
    schema: z.string().max(256).nullable(),
    defaultValue: null,
  },

  // The active provider display label. `null` means "not yet selected":
  // consuming code MUST resolve the effective provider from backend
  // configuration. Do not assume a specific provider is installed.
  active_provider: {
    tier: "local",
    schema: z.string().max(128).nullable(),
    defaultValue: null,
  },

  selected_engine: {
    tier: "local",
    schema: z.string().min(1).max(128),
    defaultValue: "peldrun-agent",
  },

  active_llm_override: {
    tier: "local",
    schema: z.string().max(4096).nullable(),
    defaultValue: null,
  },

  // The LM Studio endpoint override. Empty string means "not
  // overridden": the backend remains the source of truth (see
  // backend/peldrun/llm/providers/lmstudio.py, which honors
  // LMSTUDIO_BASE_URL). Populate this only when the user explicitly
  // chooses to bypass the backend default.
  api_base_url: {
    tier: "local",
    schema: z.string().max(2048),
    defaultValue: "",
  },

  custom_prompt: {
    tier: "local",
    schema: z.string().max(100000),
    defaultValue: "",
  },

  // Multi-agent delegation governance toggle (Phase M3 / PR 6).
  //
  // LEGACY key. Kept only for backward compatibility:
  //   * readers that still consume the boolean directly
  //     (e.g. old `hydrate-child-runs.ts` snapshots), and
  //   * `useDelegationConfig` which mirrors the new config's
  //     `enabled` flag into this key on every save.
  //
  // New code MUST read `peldrun_delegation_config` instead. The
  // boolean is written from `DelegationConfig.enabled` so the two
  // stay in sync; nothing writes to it directly any longer.
  peldrun_delegation_allowed: {
    tier: "local",
    schema: z.boolean(),
    defaultValue: false,
  },

  // Per-run multi-agent delegation policy (Phase M3).
  //
  // Serialized `DelegationConfig` (see `lib/delegation/types.ts`),
  // including:
  //   * `enabled` flag,
  //   * `allowed_agents` allowlist (null = every eligible
  //     specialist is authorized),
  //   * per-specialist `agents` policy (model / tiers / fallbacks /
  //     cost cap),
  //   * optional `default` policy shared by specialists without
  //     an entry,
  //   * `smart_routing` + `default_tier`.
  //
  // Sent to the backend as the `delegation` field of `POST /run`.
  // The backend sanitizes the payload (fail-closed on invalid input),
  // so a corrupted value here can never widen delegation — at worst
  // it silently disables delegation for the next run.
  //
  // Stored as a JSON string (not a parsed object) because:
  //   * `useAppStorage` casts to a single primitive type per key;
  //   * schema evolution is easier — new fields can be added to the
  //     policy without touching this entry, as long as
  //     `useDelegationConfig.parseConfig` defaults them;
  //   * the raw value stays debuggable in DevTools without an
  //     additional serialization pass.
  //
  // Empty string means "no policy persisted yet" — `parseConfig`
  // then migrates from the legacy boolean above.
  peldrun_delegation_config: {
    tier: "local",
    schema: z.string().max(60000),
    defaultValue: "",
  },
} as const;

export type StorageSchema = typeof storageSchema;
export type StorageKey = keyof StorageSchema;
export type StorageTier = StorageSchema[StorageKey]["tier"];
export type StorageValue<K extends StorageKey> = z.infer<StorageSchema[K]["schema"]>;

export type StorageSnapshot = {
  [K in StorageKey]: StorageValue<K>;
};

export function isCookieKey<K extends StorageKey>(key: K): boolean {
  // Defensive guard against undefined access.
  const definition = storageSchema[key];
  return definition?.tier === "cookie";
}

/**
 * Return true when a stored value carries no useful information and
 * the caller should fall back to the backend-provided default.
 *
 * Convenience helper for consuming code so that the migration away
 * from hardcoded defaults stays consistent across call sites:
 *
 *   const model = isUnset(storage.active_model)
 *     ? await fetchBackendDefaultModel()
 *     : storage.active_model;
 */
export function isUnset(value: unknown): boolean {
  return value === null || value === undefined || value === "";
}

// frontend/src/lib/delegation/use-delegation-config.ts
"use client";

import { useCallback, useMemo } from "react";
import { useAppStorage } from "@/hooks/use-app-storage";
import {
  DEFAULT_DELEGATION_CONFIG,
  toWireConfig,
  type DelegationConfig,
} from "./types";

function parseConfig(raw: string, legacyEnabled: boolean): DelegationConfig {
  if (raw) {
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object" && parsed.version === 1) {
        return { ...DEFAULT_DELEGATION_CONFIG, ...parsed };
      }
    } catch {
      /* corrupted value: fall through to defaults */
    }
  }
  // Migration: honor the previous boolean toggle until the user saves a policy.
  return { ...DEFAULT_DELEGATION_CONFIG, enabled: legacyEnabled };
}

export function useDelegationConfig() {
  const [raw, setRaw] = useAppStorage("peldrun_delegation_config");
  const [legacyEnabled, setLegacyEnabled] = useAppStorage("peldrun_delegation_allowed");

  const config = useMemo(
    () => parseConfig(raw, Boolean(legacyEnabled)),
    [raw, legacyEnabled],
  );

  const update = useCallback(
    (next: DelegationConfig | ((prev: DelegationConfig) => DelegationConfig)) => {
      const value = typeof next === "function" ? next(config) : next;
      setRaw(JSON.stringify(value));
      // Keep the legacy key in sync for readers that still use the boolean.
      setLegacyEnabled(value.enabled);
    },
    [config, setRaw, setLegacyEnabled],
  );

  // Always send an explicit policy: an OFF toggle must send {enabled:false},
  // because an absent field means "legacy behavior" on the server.
  const wire = useMemo(
    () => (config.enabled ? toWireConfig(config) : { enabled: false }),
    [config],
  );

  return { config, update, enabled: config.enabled, wire };
}

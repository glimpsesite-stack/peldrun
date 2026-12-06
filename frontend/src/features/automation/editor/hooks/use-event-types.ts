// frontend/src/features/automation/editor/hooks/use-event-types.ts

"use client";

/**
 * Query hook returning the set of known event types.
 *
 * Sources
 * -------
 *   1. **Presets** — curated list of common event types every
 *      deployment should offer. Includes the canonical
 *      `message.received` (the only type the Telegram connector
 *      produces today; verified end-to-end).
 *   2. **History** — unique `event_type` values from the most
 *      recent events in the inbox. This makes the picker
 *      self-updating: as soon as an event of a new type arrives,
 *      it appears in every trigger editor in the same session.
 *
 * The combination means the user does not have to guess whether
 * `telegram.message.received` or `message.received` is correct —
 * they pick from a list that reflects what the backend actually
 * produces.
 */

import { useQuery } from "@tanstack/react-query";

import { automationApi } from "@/features/automation/api/client";

/**
 * Curated preset list. Ordering matters — the first entry is the
 * most common and is what the user is most likely looking for.
 *
 * All entries are BARE, unprefixed event types. Do NOT add vendor
 * prefixes here; the backend strips them at intake, so a trigger
 * that uses `telegram.message.received` will never match.
 */
const EVENT_TYPE_PRESETS: string[] = [
  "message.received",
  "message.sent",
  "message.edited",
  "message.deleted",
  "webhook.received",
];

interface EventLike {
  event_type?: string;
}

export function useEventTypes() {
  return useQuery({
    queryKey: ["automation", "events", "types"] as const,
    queryFn: async ({ signal }): Promise<string[]> => {
      const types = new Set<string>(EVENT_TYPE_PRESETS);

      try {
        // Pull recent events to discover types in active use.
        // 50 is plenty to see every type that has ever fired in
        // a live deployment — the query is cheap and cached.
        const response = await automationApi.events.list(
          { limit: 50 },
          signal,
        );
        const items = (response as { items?: EventLike[] }).items ?? [];
        for (const ev of items) {
          const t = ev.event_type;
          if (typeof t === "string" && t.length > 0) {
            types.add(t);
          }
        }
      } catch {
        // History fetch is best-effort. A failure must NOT
        // prevent the editor from offering its presets.
      }

      return Array.from(types).sort((a, b) => {
        // Presets first (in curated order), then discovered
        // types alphabetically.
        const ai = EVENT_TYPE_PRESETS.indexOf(a);
        const bi = EVENT_TYPE_PRESETS.indexOf(b);
        if (ai !== -1 && bi !== -1) return ai - bi;
        if (ai !== -1) return -1;
        if (bi !== -1) return 1;
        return a.localeCompare(b);
      });
    },
    // Event types rarely change — cache aggressively. A user
    // opening the editor in a new session gets a fresh fetch.
    staleTime: 60_000,
    retry: 1,
  });
}

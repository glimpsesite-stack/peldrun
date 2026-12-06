// frontend/src/features/automation/api/query-keys.ts

/**
 * Centralised React Query key factory.
 *
 * Every query key in the automation feature MUST be produced here.
 * This guarantees:
 *
 *   * Consistent key structure across the app.
 *   * Prefix-based invalidation (`invalidateQueries({ queryKey:
 *     automationKeys.automations.root })` clears every automations
 *     list AND every automations detail in one call).
 *   * Easy refactor: renaming a resource touches exactly one file.
 *
 * The `root` keys are the invalidation anchors. Use them in
 * mutation `onSuccess` hooks; use the narrower keys in `useQuery`.
 */

export const automationKeys = {
  all: ["automation"] as const,

  health: {
    root: ["automation", "health"] as const,
    healthz: () => [...automationKeys.health.root, "healthz"] as const,
    readyz: () => [...automationKeys.health.root, "readyz"] as const,
  },

  automations: {
    root: ["automation", "automations"] as const,
    lists: () => [...automationKeys.automations.root, "list"] as const,
    list: (params: unknown) =>
      [...automationKeys.automations.lists(), params] as const,
    details: () => [...automationKeys.automations.root, "detail"] as const,
    detail: (id: string) =>
      [...automationKeys.automations.details(), id] as const,
  },

  workflows: {
    root: ["automation", "workflows"] as const,
    byAutomation: (automationId: string) =>
      [...automationKeys.workflows.root, "byAutomation", automationId] as const,
    versions: () => [...automationKeys.workflows.root, "version"] as const,
    version: (definitionId: string, version: number) =>
      [...automationKeys.workflows.versions(), definitionId, version] as const,
  },

  triggers: {
    root: ["automation", "triggers"] as const,
    byAutomation: (automationId: string) =>
      [...automationKeys.triggers.root, "byAutomation", automationId] as const,
  },

  schedules: {
    root: ["automation", "schedules"] as const,
    lists: () => [...automationKeys.schedules.root, "list"] as const,
    list: (params: unknown) =>
      [...automationKeys.schedules.lists(), params] as const,
    details: () => [...automationKeys.schedules.root, "detail"] as const,
    detail: (id: string) =>
      [...automationKeys.schedules.details(), id] as const,
    previews: () => [...automationKeys.schedules.root, "preview"] as const,
    preview: (id: string, count: number) =>
      [...automationKeys.schedules.previews(), id, count] as const,
  },

  runs: {
    root: ["automation", "runs"] as const,
    lists: () => [...automationKeys.runs.root, "list"] as const,
    list: (params: unknown) =>
      [...automationKeys.runs.lists(), params] as const,
    details: () => [...automationKeys.runs.root, "detail"] as const,
    detail: (id: string) =>
      [...automationKeys.runs.details(), id] as const,
  },

  events: {
    root: ["automation", "events"] as const,
    lists: () => [...automationKeys.events.root, "list"] as const,
    list: (params: unknown) =>
      [...automationKeys.events.lists(), params] as const,
    details: () => [...automationKeys.events.root, "detail"] as const,
    detail: (id: string) =>
      [...automationKeys.events.details(), id] as const,
  },

  deliveries: {
    root: ["automation", "deliveries"] as const,
    uncertain: (params: unknown) =>
      [...automationKeys.deliveries.root, "uncertain", params] as const,
  },

  approvals: {
    root: ["automation", "approvals"] as const,
    lists: () => [...automationKeys.approvals.root, "list"] as const,
    list: (params: unknown) =>
      [...automationKeys.approvals.lists(), params] as const,
    details: () => [...automationKeys.approvals.root, "detail"] as const,
    detail: (id: string) =>
      [...automationKeys.approvals.details(), id] as const,
  },

  cases: {
    root: ["automation", "cases"] as const,
    lists: () => [...automationKeys.cases.root, "list"] as const,
    list: (params: unknown) =>
      [...automationKeys.cases.lists(), params] as const,
    details: () => [...automationKeys.cases.root, "detail"] as const,
    detail: (id: string) =>
      [...automationKeys.cases.details(), id] as const,
    timelines: () => [...automationKeys.cases.root, "timeline"] as const,
    timeline: (id: string) =>
      [...automationKeys.cases.timelines(), id] as const,
  },

  contacts: {
    root: ["automation", "contacts"] as const,
    lists: () => [...automationKeys.contacts.root, "list"] as const,
    list: (params: unknown) =>
      [...automationKeys.contacts.lists(), params] as const,
    details: () => [...automationKeys.contacts.root, "detail"] as const,
    detail: (id: string) =>
      [...automationKeys.contacts.details(), id] as const,
  },

  connections: {
    root: ["automation", "connections"] as const,
    lists: () => [...automationKeys.connections.root, "list"] as const,
    list: (params: unknown) =>
      [...automationKeys.connections.lists(), params] as const,
    details: () => [...automationKeys.connections.root, "detail"] as const,
    detail: (id: string) =>
      [...automationKeys.connections.details(), id] as const,
  },

  connectors: {
    root: ["automation", "connectors"] as const,
    lists: () => [...automationKeys.connectors.root, "list"] as const,
    list: (params: unknown) =>
      [...automationKeys.connectors.lists(), params] as const,
    details: () => [...automationKeys.connectors.root, "detail"] as const,
    detail: (id: string) =>
      [...automationKeys.connectors.details(), id] as const,
  },
} as const;

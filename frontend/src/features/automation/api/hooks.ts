// frontend/src/features/automation/api/hooks.ts

/**
 * React Query hooks for the automation module.
 *
 * Consumers should NEVER call `automationApi.*` directly for reads —
 * use these hooks so caching, retries, and invalidation behave
 * consistently across the UI.
 *
 * Convention
 * ----------
 *   * Query hooks start with `use` + the resource name, singular
 *     for detail and plural for lists.
 *   * Mutation hooks start with `use` + the verb + the resource,
 *     e.g. `useCreateAutomation`, `useCancelRun`.
 *   * Every mutation invalidates the ROOT key of the affected
 *     resource — so any open list or detail view refreshes
 *     automatically after a write.
 */

"use client";

import {
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import { automationApi, AutomationApiError } from "./client";
import type {
  ApprovalListQuery,
  AutomationListQuery,
  CaseListQuery,
  ConnectionListQuery,
  ConnectorListQuery,
  ContactListQuery,
  DeliveryListQuery,
  EventListQuery,
  RunListQuery,
  ScheduleListQuery,
} from "./client";
import { automationKeys } from "./query-keys";
import type {
  CancelRunRequest,
  CaseTaskRequest,
  CompileWorkflowRequest,
  CreateAutomationRequest,
  CreateConnectionRequest,
  CreateDraftRequest,
  CreateRunRequest,
  CreateScheduleRequest,
  DecideApprovalRequest,
  DryRunRequest,
  EscalateRequest,
  GrantPermissionsRequest,
  PatchScheduleRequest,
  ReconcileRequest,
  ReplayRequest,
  ReplyRequest,
  SetSecretRequest,
  StatusRequest,
  TestConnectionRequest,
  TransitionRequest,
  UpdateAutomationRequest,
  ValidateTriggerRequest,
} from "../types";

// ── Health ──────────────────────────────────────────────────────────

export function useHealthz() {
  return useQuery({
    queryKey: automationKeys.health.healthz(),
    queryFn: ({ signal }) => automationApi.health.healthz(signal),
    refetchInterval: 30_000,
  });
}

export function useReadyz() {
  return useQuery({
    queryKey: automationKeys.health.readyz(),
    queryFn: ({ signal }) => automationApi.health.readyz(signal),
    refetchInterval: 30_000,
  });
}

// ── Automations ─────────────────────────────────────────────────────

export function useAutomations(params: AutomationListQuery = {}) {
  return useQuery({
    queryKey: automationKeys.automations.list(params),
    queryFn: ({ signal }) => automationApi.automations.list(params, signal),
  });
}

export function useAutomation(id: string | undefined) {
  return useQuery({
    queryKey: automationKeys.automations.detail(id ?? ""),
    queryFn: ({ signal }) => automationApi.automations.get(id!, signal),
    enabled: Boolean(id),
  });
}

export function useCreateAutomation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateAutomationRequest) =>
      automationApi.automations.create(body),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: automationKeys.automations.root }),
  });
}

export function useUpdateAutomation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: UpdateAutomationRequest }) =>
      automationApi.automations.update(id, body),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: automationKeys.automations.root }),
  });
}

export function useDeleteAutomation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, expectedRevision }: { id: string; expectedRevision: number }) =>
      automationApi.automations.delete(id, expectedRevision),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: automationKeys.automations.root }),
  });
}

export function useTransitionAutomation(
  transition: "pause" | "resume" | "enable" | "disable",
) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: TransitionRequest }) =>
      automationApi.automations[transition](id, body),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: automationKeys.automations.root }),
  });
}

export function useValidateAutomation() {
  return useMutation({
    mutationFn: (id: string) => automationApi.automations.validate(id),
  });
}

export function useDryRunAutomation() {
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body?: DryRunRequest }) =>
      automationApi.automations.dryRun(id, body),
  });
}

// ── Workflows ───────────────────────────────────────────────────────

export function useWorkflow(automationId: string | undefined) {
  return useQuery({
    queryKey: automationKeys.workflows.byAutomation(automationId ?? ""),
    queryFn: async ({ signal }) => {
      try {
        return await automationApi.workflows.getByAutomation(
          automationId!,
          signal,
        );
      } catch (err) {
        // A freshly created automation has no workflow row yet. The
        // backend correctly returns 404, which is NOT an error from
        // the editor's perspective — it means "show starter steps".
        //
        // Any other status (auth, 500, network) still throws so
        // genuine failures surface in the error box.
        if (err instanceof AutomationApiError && err.status === 404) {
          return null;
        }
        throw err;
      }
    },
    enabled: Boolean(automationId),
    retry: false,
  });
}

export function useWorkflowVersion(
  definitionId: string | undefined,
  version: number | undefined,
) {
  return useQuery({
    queryKey: automationKeys.workflows.version(
      definitionId ?? "",
      version ?? 0,
    ),
    queryFn: ({ signal }) =>
      automationApi.workflows.getVersion(definitionId!, version!, signal),
    enabled: Boolean(definitionId) && typeof version === "number",
  });
}

export function useCreateWorkflow() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      automationId,
      body,
    }: {
      automationId: string;
      body: CompileWorkflowRequest;
    }) => automationApi.workflows.create(automationId, body),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({
        queryKey: automationKeys.workflows.byAutomation(variables.automationId),
      });
      qc.invalidateQueries({
        queryKey: automationKeys.automations.detail(variables.automationId),
      });
    },
  });
}

export function useValidateWorkflow() {
  return useMutation({
    mutationFn: ({
      automationId,
      body,
    }: {
      automationId: string;
      body: CompileWorkflowRequest;
    }) => automationApi.workflows.validate(automationId, body),
  });
}

// ── Triggers ────────────────────────────────────────────────────────

export function useTriggers(automationId: string | undefined) {
  return useQuery({
    queryKey: automationKeys.triggers.byAutomation(automationId ?? ""),
    queryFn: ({ signal }) =>
      automationApi.triggers.listByAutomation(automationId!, signal),
    enabled: Boolean(automationId),
  });
}

export function useValidateTrigger() {
  return useMutation({
    mutationFn: (body: ValidateTriggerRequest) =>
      automationApi.triggers.validate(body),
  });
}

// ── Schedules ───────────────────────────────────────────────────────

export function useSchedules(params: ScheduleListQuery) {
  return useQuery({
    queryKey: automationKeys.schedules.list(params),
    queryFn: ({ signal }) => automationApi.schedules.list(params, signal),
    enabled: Boolean(params.automation_id),
  });
}

export function useSchedule(id: string | undefined) {
  return useQuery({
    queryKey: automationKeys.schedules.detail(id ?? ""),
    queryFn: ({ signal }) => automationApi.schedules.get(id!, signal),
    enabled: Boolean(id),
  });
}

export function useSchedulePreview(
  id: string | undefined,
  count: number = 5,
) {
  return useQuery({
    queryKey: automationKeys.schedules.preview(id ?? "", count),
    queryFn: () => automationApi.schedules.preview(id!, count),
    enabled: Boolean(id),
  });
}

export function useCreateSchedule() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateScheduleRequest) =>
      automationApi.schedules.create(body),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: automationKeys.schedules.root }),
  });
}

export function useUpdateSchedule() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: PatchScheduleRequest }) =>
      automationApi.schedules.update(id, body),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: automationKeys.schedules.root }),
  });
}

export function useDeleteSchedule() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => automationApi.schedules.delete(id),
    onSuccess: () => {
      // Removing a schedule can change the automation's derived
      // state (e.g. an automation whose only trigger was a schedule
      // becomes manual-only). Invalidate both caches so any open
      // detail view refreshes.
      qc.invalidateQueries({ queryKey: automationKeys.schedules.root });
      qc.invalidateQueries({ queryKey: automationKeys.automations.root });
    },
  });
}

export function usePauseSchedule() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => automationApi.schedules.pause(id),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: automationKeys.schedules.root }),
  });
}

export function useResumeSchedule() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => automationApi.schedules.resume(id),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: automationKeys.schedules.root }),
  });
}

// ── Runs ────────────────────────────────────────────────────────────

export function useRuns(params: RunListQuery = {}) {
  return useQuery({
    queryKey: automationKeys.runs.list(params),
    queryFn: ({ signal }) => automationApi.runs.list(params, signal),
    enabled: Boolean(params.automation_id) || Boolean(params.project_id),
  });
}

export function useRun(id: string | undefined) {
  return useQuery({
    queryKey: automationKeys.runs.detail(id ?? ""),
    queryFn: ({ signal }) => automationApi.runs.get(id!, signal),
    enabled: Boolean(id),
    // Poll every 3 s while the run is still active. Stop as soon as
    // it reaches a terminal state — a completed run never changes,
    // so continuing to poll would waste requests.
    refetchInterval: (query) => {
      const data = query.state.data as { status?: string } | undefined;
      const status = data?.status;
      if (!status) return false;
      return [
        "pending",
        "running",
        "waiting_approval",
        "waiting_delay",
      ].includes(status)
        ? 3000
        : false;
    },
  });
}

export function useCreateRun() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateRunRequest) => automationApi.runs.create(body),
    onSuccess: (_data, variables) => {
      // The new run appears in every runs list, and it changes the
      // automation's "last updated" / activity summary.
      qc.invalidateQueries({ queryKey: automationKeys.runs.root });
      qc.invalidateQueries({
        queryKey: automationKeys.automations.detail(variables.automation_id),
      });
    },
  });
}

export function useCancelRun() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: CancelRunRequest }) =>
      automationApi.runs.cancel(id, body),
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: automationKeys.runs.root });
      // `data` is the updated run; if it carries automation_id we
      // can also refresh that automation's detail view (run count /
      // state summary).
      const aid = (data as { automation_id?: string }).automation_id;
      if (aid) {
        qc.invalidateQueries({
          queryKey: automationKeys.automations.detail(aid),
        });
      }
    },
  });
}

// ── Inbox events ────────────────────────────────────────────────────

export function useEvents(
  params: EventListQuery = {},
  options?: { refetchInterval?: number },
) {
  return useQuery({
    queryKey: automationKeys.events.list(params),
    queryFn: ({ signal }) => automationApi.events.list(params, signal),
    refetchInterval: options?.refetchInterval ?? false,
  });
}

export function useEvent(
  id: string | undefined,
  options?: { refetchInterval?: number | false },
) {
  return useQuery({
    queryKey: automationKeys.events.detail(id ?? ""),
    queryFn: ({ signal }) => automationApi.events.get(id!, signal),
    enabled: Boolean(id),
    // Default: poll while the event is pending / processing / dead.
    // Callers can override with an explicit refetchInterval (e.g.
    // to disable polling on the detail page for a terminal event).
    refetchInterval:
      options?.refetchInterval ??
      ((query) => {
        const data = query.state.data as { status?: string } | undefined;
        const status = data?.status;
        if (!status) return false;
        return ["pending", "processing", "dead"].includes(status)
          ? 5000
          : false;
      }),
  });
}

export function useReplayEvent() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: ReplayRequest }) =>
      automationApi.events.replay(id, body),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: automationKeys.events.root }),
  });
}

// ── Deliveries ──────────────────────────────────────────────────────

export function useUncertainDeliveries(params: DeliveryListQuery = {}) {
  return useQuery({
    queryKey: automationKeys.deliveries.uncertain(params),
    queryFn: ({ signal }) =>
      automationApi.deliveries.listUncertain(params, signal),
  });
}

export function useReconcileDelivery() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: ReconcileRequest }) =>
      automationApi.deliveries.reconcile(id, body),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: automationKeys.deliveries.root }),
  });
}

// ── Approvals ───────────────────────────────────────────────────────

export function useApprovals(params: ApprovalListQuery = {}) {
  return useQuery({
    queryKey: automationKeys.approvals.list(params),
    queryFn: ({ signal }) => automationApi.approvals.list(params, signal),
  });
}

export function useApproval(id: string | undefined) {
  return useQuery({
    queryKey: automationKeys.approvals.detail(id ?? ""),
    queryFn: ({ signal }) => automationApi.approvals.get(id!, signal),
    enabled: Boolean(id),
  });
}

export function useDecideApproval() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: DecideApprovalRequest }) =>
      automationApi.approvals.decide(id, body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: automationKeys.approvals.root });
      qc.invalidateQueries({ queryKey: automationKeys.runs.root });
    },
  });
}

// ── Cases ───────────────────────────────────────────────────────────

export function useCases(params: CaseListQuery = {}) {
  return useQuery({
    queryKey: automationKeys.cases.list(params),
    queryFn: ({ signal }) => automationApi.cases.list(params, signal),
  });
}

export function useCase(id: string | undefined) {
  return useQuery({
    queryKey: automationKeys.cases.detail(id ?? ""),
    queryFn: ({ signal }) => automationApi.cases.get(id!, signal),
    enabled: Boolean(id),
    // Poll while the case is active so the header reflects
    // changes from the agent or from other operators:
    //   * handling_mode (bot → human → bot)
    //   * sla_expires_at countdown refresh
    //   * status badge (waiting_customer, etc.)
    //
    // Terminal cases (resolved / closed) never change, so polling
    // stops to save requests and prevent a busy loop on a page
    // left open overnight.
    refetchInterval: (query) => {
      const data = query.state.data as
        | { case?: { status?: string } }
        | undefined;
      const status = data?.case?.status;
      if (!status) return 5_000;
      return ["resolved", "closed"].includes(status)
        ? false
        : 5_000;
    },
  });
}

export function useCaseTimeline(id: string | undefined) {
  return useQuery({
    queryKey: automationKeys.cases.timeline(id ?? ""),
    queryFn: ({ signal }) => automationApi.cases.timeline(id!, signal),
    enabled: Boolean(id),
    // 3 s (down from 10 s) so an agent reply lands on the screen
    // within a couple of seconds of the outbox worker completing
    // the delivery. The 10 s default left operators guessing
    // whether the bot had answered; 3 s closes that gap without
    // meaningful extra load (a single indexed SELECT per case).
    refetchInterval: 3_000,
  });
}

export function useCreateDraft() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: CreateDraftRequest }) =>
      automationApi.cases.createDraft(id, body),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({
        queryKey: automationKeys.cases.detail(variables.id),
      });
      qc.invalidateQueries({
        queryKey: automationKeys.cases.timeline(variables.id),
      });
    },
  });
}

export function useReplyToCase() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      body,
      idempotencyKey,
    }: {
      id: string;
      body: ReplyRequest;
      idempotencyKey: string;
    }) => automationApi.cases.reply(id, body, idempotencyKey),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({
        queryKey: automationKeys.cases.detail(variables.id),
      });
      qc.invalidateQueries({
        queryKey: automationKeys.cases.timeline(variables.id),
      });
    },
  });
}

export function useEscalateCase() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: EscalateRequest }) =>
      automationApi.cases.escalate(id, body),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({
        queryKey: automationKeys.cases.detail(variables.id),
      });
    },
  });
}

export function useSetCaseStatus() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: StatusRequest }) =>
      automationApi.cases.setStatus(id, body),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({
        queryKey: automationKeys.cases.detail(variables.id),
      });
      qc.invalidateQueries({ queryKey: automationKeys.cases.lists() });
    },
  });
}

export function useCreateCaseTask() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: CaseTaskRequest }) =>
      automationApi.cases.createTask(id, body),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({
        queryKey: automationKeys.cases.detail(variables.id),
      });
    },
  });
}

export function useHandbackCase() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      body,
    }: {
      id: string;
      body: { actor: string; reason?: string | null };
    }) => automationApi.cases.handback(id, body),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({
        queryKey: automationKeys.cases.detail(variables.id),
      });
      qc.invalidateQueries({
        queryKey: automationKeys.cases.timeline(variables.id),
      });
      qc.invalidateQueries({ queryKey: automationKeys.cases.lists() });
    },
  });
}

// ── Contacts ────────────────────────────────────────────────────────

export function useContacts(params: ContactListQuery = {}) {
  return useQuery({
    queryKey: automationKeys.contacts.list(params),
    queryFn: ({ signal }) => automationApi.contacts.list(params, signal),
  });
}

export function useContact(id: string | undefined) {
  return useQuery({
    queryKey: automationKeys.contacts.detail(id ?? ""),
    queryFn: ({ signal }) => automationApi.contacts.get(id!, signal),
    enabled: Boolean(id),
  });
}

// ── Connections ─────────────────────────────────────────────────────

export function useConnections(params: ConnectionListQuery = {}) {
  return useQuery({
    queryKey: automationKeys.connections.list(params),
    queryFn: ({ signal }) => automationApi.connections.list(params, signal),
  });
}

export function useConnection(
  id: string | undefined,
  options?: { refetchInterval?: number },
) {
  return useQuery({
    queryKey: automationKeys.connections.detail(id ?? ""),
    queryFn: ({ signal }) => automationApi.connections.get(id!, signal),
    enabled: Boolean(id),
    refetchInterval: options?.refetchInterval ?? false,
  });
}

export function useCreateConnection() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateConnectionRequest) =>
      automationApi.connections.create(body),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: automationKeys.connections.root }),
  });
}

export function useTestConnection() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      body,
    }: {
      id: string;
      body?: TestConnectionRequest;
    }) => automationApi.connections.test(id, body),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({
        queryKey: automationKeys.connections.detail(variables.id),
      });
    },
  });
}

export function useStartConnection() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => automationApi.connections.start(id),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: automationKeys.connections.root }),
  });
}

export function useStopConnection() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => automationApi.connections.stop(id),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: automationKeys.connections.root }),
  });
}

export function useDeleteConnection() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      expectedRevision,
    }: {
      id: string;
      expectedRevision: number;
    }) => automationApi.connections.delete(id, expectedRevision),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: automationKeys.connections.root }),
  });
}

export function useGrantPermissions() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      body,
    }: {
      id: string;
      body: GrantPermissionsRequest;
    }) => automationApi.connections.grantPermissions(id, body),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: automationKeys.connections.root }),
  });
}

export function useSetConnectionSecret() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      secretKey,
      body,
    }: {
      id: string;
      secretKey: string;
      body: SetSecretRequest;
    }) => automationApi.connections.setSecret(id, secretKey, body),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({
        queryKey: automationKeys.connections.detail(variables.id),
      });
    },
  });
}

export function useDeleteConnectionSecret() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, secretKey }: { id: string; secretKey: string }) =>
      automationApi.connections.deleteSecret(id, secretKey),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({
        queryKey: automationKeys.connections.detail(variables.id),
      });
    },
  });
}

// ── Connector packages ──────────────────────────────────────────────

export function useConnectorPackages(params: ConnectorListQuery = {}) {
  return useQuery({
    queryKey: automationKeys.connectors.list(params),
    queryFn: ({ signal }) => automationApi.connectors.list(params, signal),
  });
}

export function useConnectorPackage(id: string | undefined) {
  return useQuery({
    queryKey: automationKeys.connectors.detail(id ?? ""),
    queryFn: ({ signal }) => automationApi.connectors.get(id!, signal),
    enabled: Boolean(id),
  });
}

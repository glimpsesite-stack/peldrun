// frontend/src/features/automation/types.ts

/**
 * Public type aliases for the automation feature.
 *
 * Pages and components import from this module — never directly
 * from `./api/schema`. When the backend changes, regenerate the
 * schema; the aliases here stay stable as long as the OpenAPI
 * component names don't change.
 */

import type { components } from "./api/schema";

type Schemas = components["schemas"];

// ── Automations ─────────────────────────────────────────────────────
export type Automation = Schemas["AutomationResponse"];
export type AutomationList = Schemas["AutomationListResponse"];
export type AutomationStatus = Automation["status"];
export type CreateAutomationRequest = Schemas["CreateAutomationRequest"];
export type UpdateAutomationRequest = Schemas["UpdateAutomationRequest"];
export type TransitionRequest = Schemas["TransitionRequest"];
export type ValidationFinding = Schemas["ValidationFindingResponse"];
export type ValidationResult = Schemas["ValidationResponse"];
export type DryRunRequest = Schemas["DryRunRequest"];
export type DryRunResult = Schemas["DryRunResponse"];
export type DryRunStep = Schemas["DryRunStep"];
export type ModelSelection = Schemas["ModelSelectionPayload"];

// ── Workflows ───────────────────────────────────────────────────────
export type WorkflowDefinition = Schemas["DefinitionResponse"];
export type WorkflowVersion = Schemas["VersionResponse"];
export type WorkflowBundle = Schemas["WorkflowResponse"];
export type StepResponse = Schemas["StepResponse"];
export type StepPayload = Schemas["StepPayload"];
export type CompileWorkflowRequest = Schemas["CompileWorkflowRequest"];
export type ValidateWorkflowResult = Schemas["ValidateResponse"];

// ── Triggers ────────────────────────────────────────────────────────
export type Trigger = Schemas["TriggerResponse"];
export type TriggerList = Schemas["TriggerListResponse"];
export type ValidateTriggerRequest = Schemas["ValidateTriggerRequest"];
export type ValidateTriggerResult = Schemas["ValidateTriggerResponse"];

// ── Schedules ───────────────────────────────────────────────────────
export type Schedule = Schemas["ScheduleResponse"];
export type ScheduleList = Schemas["ScheduleListResponse"];
export type CreateScheduleRequest = Schemas["CreateScheduleRequest"];
export type PatchScheduleRequest = Schemas["PatchScheduleRequest"];
export type SchedulePreview = Schemas["PreviewResponse"];

// ── Runs ────────────────────────────────────────────────────────────
export type Run = Schemas["RunResponse"];
export type RunList = Schemas["RunListResponse"];
export type CreateRunRequest = Schemas["CreateRunRequest"];
export type CancelRunRequest = Schemas["CancelRunRequest"];
export type RunStatus = Run["status"];

// ── Inbox events ────────────────────────────────────────────────────
export type InboxEvent = Schemas["InboxEventResponse"];
export type InboxEventList = Schemas["InboxEventListResponse"];
export type ReplayRequest = Schemas["ReplayRequest"];
export type ReplayResult = Schemas["ReplayResponse"];

// ── Deliveries ──────────────────────────────────────────────────────
export type Delivery = Schemas["DeliveryResponse"];
export type DeliveryList = Schemas["DeliveryListResponse"];
export type ReconcileRequest = Schemas["ReconcileRequest"];
export type ReconcileResult = Schemas["ReconcileResponse"];

// ── Approvals ───────────────────────────────────────────────────────
export type Approval = Schemas["ApprovalResponse"];
export type ApprovalList = Schemas["ApprovalListResponse"];
export type DecideApprovalRequest = Schemas["DecideApprovalRequest"];
export type DecideApprovalResult = Schemas["DecideApprovalResponse"];

// ── Support cases ───────────────────────────────────────────────────
export type Case = Schemas["CaseResponse"];
export type CaseList = Schemas["CaseListResponse"];
export type CaseDetail = Schemas["CaseDetailResponse"];
export type CaseMessage = Schemas["CaseMessageResponse"];
export type CaseStatus = Case["status"];
export type CaseTimeline = Schemas["TimelineResponse"];
export type CaseTimelineEntry = Schemas["TimelineEntry"];
export type CreateDraftRequest = Schemas["CreateDraftRequest"];
export type DraftResult = Schemas["DraftResponse"];
export type ReplyRequest = Schemas["ReplyRequest"];
export type ReplyResult = Schemas["ReplyResponse"];
export type EscalateRequest = Schemas["EscalateRequest"];
export type StatusRequest = Schemas["StatusRequest"];
export type CaseTaskRequest = Schemas["CaseTaskRequest"];
export type CaseTaskResult = Schemas["CaseTaskResponse"];

// ── Contacts ────────────────────────────────────────────────────────
export type Contact = Schemas["ContactResponse"];
export type ContactList = Schemas["ContactListResponse"];
export type ContactIdentity = Schemas["ContactIdentityResponse"];

// ── Connections ─────────────────────────────────────────────────────
export type Connection = Schemas["ConnectionResponse"];
export type ConnectionList = Schemas["ConnectionListResponse"];
export type CreateConnectionRequest = Schemas["CreateConnectionRequest"];
export type TestConnectionRequest =
  Schemas["omweb__automation__api__v1__connections__TestConnectionRequest"];
export type TestConnectionResult = Schemas["TestConnectionResponse"];
export type StartConnectionResult = Schemas["StartConnectionResponse"];
export type StopConnectionResult = Schemas["StopConnectionResponse"];
export type GrantPermissionsRequest = Schemas["GrantPermissionsRequest"];
export type GrantPermissionsResult = Schemas["GrantPermissionsResponse"];
export type SetSecretRequest = Schemas["SetSecretRequest"];
export type SetSecretResult = Schemas["SetSecretResponse"];
export type DeleteSecretResult = Schemas["DeleteSecretResponse"];

// ── Connector packages ──────────────────────────────────────────────
export type ConnectorPackage = Schemas["PackageResponse"];
export type ConnectorPackageList = Schemas["PackageListResponse"];

// ── Framework errors ────────────────────────────────────────────────
export type ValidationError = Schemas["ValidationError"];
export type HTTPValidationError = Schemas["HTTPValidationError"];

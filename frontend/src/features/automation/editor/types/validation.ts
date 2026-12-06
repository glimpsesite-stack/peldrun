// frontend/src/features/automation/editor/types/validation.ts

/**
 * Graph validation findings — shared by the `validate` and `save`
 * endpoints. The `code` field is stable and intended for programmatic
 * handling; `message` is for display only and may change.
 */

export type Severity = "error" | "warning" | "info";

export interface ValidationFinding {
  /** Stable machine-readable code, e.g. `missing_trigger`. */
  code: string;
  severity: Severity;
  /** Human-readable description (English, shown as-is). */
  message: string;
  /** Node id the finding refers to, if applicable. */
  node_id: string | null;
  /** Edge id the finding refers to, if applicable. */
  edge_id: string | null;
}

export interface ValidateResponse {
  /** False if any finding has severity `error`. */
  valid: boolean;
  findings: ValidationFinding[];
}

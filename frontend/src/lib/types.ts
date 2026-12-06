// frontend/src/lib/types.ts
export type ServerEventName =
  | "status"
  | "run_accepted"
  | "run_started"
  | "step_start"
  | "thought"
  | "chunk"
  | "tool_call"
  | "tool_called"
  | "tool_retry"
  | "tool_output"
  | "tool_progress"
  | "observation"
  | "step_end"
  | "ask_human"
  | "artifact_created"
  | "artifact_updated"
  | "artifact_deleted"
  | "artifact_moved"
  | "image_results"
  // Phase 6 — MODEL-GENERATED image output.
  //
  // Distinct from "image_results" (SEARCH results — external URLs
  // rendered via /api/search/image-proxy) and from "artifact_created"
  // (workspace files the agent wrote). This event describes a NEW
  // image the MODEL produced during this response.
  //
  // Delivered on the SSE stream BEFORE the FINAL event, so the
  // frontend renders each image the moment it is available — not at
  // the end of the run.
  //
  // Payload shape (see ``ImageOutputPayload`` in the backend):
  //   image_id, file_id, artifact_id, mime_type, width, height,
  //   size_bytes, sha256, position, url, provider, model,
  //   inline, data_base64, metadata
  | "image_output"
  | "delegation_requested"
  | "approval_required"
  | "approval_resolved"
  | "child_run_started"
  | "child_run_step"
  | "child_run_completed"
  | "child_run_failed"
  | "child_run_cancelled"
  // Emitted by the coordinator when a child run falls back to the next
  // model in the operator's chain after a provider-side failure
  // (429 / overload / timeout / 5xx / connection reset / quota).
  // Carries `from_model`, `model`, `provider`, and a short `reason`.
  | "child_run_model_switched"
  | "final"
  | "error"
  | "cancelled"
  | "done"
  | "ping";

export type RunStatus =
  | "pending"
  | "queued"
  | "starting"
  | "running"
  | "waiting_for_input"
  | "retrying"
  | "paused"
  | "cancelling"
  | "cancelled"
  | "completed"
  | "failed"
  // `interrupted` — the backend promoted a session from a non-
  // terminal state to this value on startup because a previous
  // process died while the run was still executing (see
  // backend/omweb/services/recovery.py). It is a **terminal** state
  // with a neutral UI indicator. `registerRun` is the only method
  // that may exit a terminal state (it represents a fresh run on
  // the same session).
  //
  // See docs/state-contracts.md §3.3 and §4.
  | "interrupted";

export interface Step {
  id: string;
  step_number: number;
  type: string;
  content: string;
  timestamp: string;
  tool_name?: string;
  tool_args?: Record<string, any>;
  attempt?: number;
  status?: string;
}

// ===========================================================================
// Image Search Results
// ===========================================================================
//
// Mirrors the payload emitted by the "image_results" SSE event. All
// image_url and thumbnail_url values are already proxied through
// /api/search/image-proxy, so they can be used directly in <img src>.

export interface ImageResultItem {
  title: string;
  image_url: string;
  thumbnail_url?: string | null;
  source_url?: string | null;
  width?: number | null;
  height?: number | null;
  source?: string | null;
}

export interface ImageResultsPayload {
  query: string;
  provider: string;
  images: ImageResultItem[];
  count: number;
  latency_ms: number;
  estimated_cost_usd: number;
}

// ===========================================================================
// Generated Images (Phase 6 — MODEL OUTPUT)
// ===========================================================================
//
// One entry per image the model produced. Populated from TWO sources:
//
//   1. The "image_output" SSE event, AS IT ARRIVES during the run —
//      the image renders live in the active turn.
//
//   2. The "generated_images" field on a persisted turn inside
//      session.json (loaded by ChatContainer when restoring history) —
//      the image re-renders after a page refresh.
//
// Both sources use the SAME shape. The backend guarantees they agree
// (chat_dispatch.py / agent_post_run.py populate session.json from the
// same LLMOutputPart that fed the SSE event).
//
// Rendering rules (see GeneratedImageCard.tsx):
//   * Always prefer `file_id` for the source URL: derive
//     `/api/generated-media/{file_id}` when `url` is absent. This
//     makes the image survive an endpoint rollout where the backend
//     emits the URL but the route is not yet mounted.
//   * When `inline === true` and `data_base64` is present, use the
//     data URI directly. Such images live for the CURRENT tab only —
//     they have no `file_id`, so a refresh loses them.
//   * `image_id` is the stable React key; `file_id` is the disk
//     lookup key. Today they are equal, but the split is intentional:
//     a future dedup layer may key `image_id` by sha256 and let
//     multiple files share the same content hash.
export interface GeneratedImage {
  /** Stable identifier — safe as a React key. */
  image_id: string;
  /** Disk-lookup key — used to build the /api/generated-media/{file_id} URL. */
  file_id: string;
  /** Optional artifact system id (Project mode only). */
  artifact_id?: string | null;

  /** Authoritative MIME type (from magic bytes, not provider claim). */
  mime_type: string;

  /** Pixel dimensions, when known. Used to reserve layout space. */
  width?: number | null;
  height?: number | null;

  /** Persisted file size, when available. Displayed in the lightbox. */
  size_bytes?: number | null;

  /** Content hash. Used for deduplication across SSE replays. */
  sha256?: string | null;

  /** 1-based ordinal within the response ("image 1 of N"). */
  position?: number | null;

  /** Internal URL when the backend emitted one (defaults to derived path). */
  url?: string | null;

  /** Provider that produced the image. Diagnostic and UI hints. */
  provider?: string | null;
  /** Model that produced the image. Diagnostic and UI hints. */
  model?: string | null;

  /**
   * True when the image could not be persisted (SQLite lock, disk
   * full, permission error). In this case `data_base64` carries the
   * bytes and the image is only visible in the CURRENT tab — a page
   * refresh will not restore it. See the degradation note on
   * `ImageOutputPayload` in the backend.
   */
  inline?: boolean;

  /**
   * Base64-encoded bytes. Populated ONLY when `inline === true` AND
   * the backend managed to encode them. Consumers MUST treat this as
   * a data URI payload, not as a file path.
   */
  data_base64?: string | null;

  /** Free-form provider metadata. Never binary. */
  metadata?: Record<string, unknown>;
}

/**
 * Structured progress snapshot published via `TOOL_PROGRESS` events.
 *
 * Rendered as a progress bar in the tool card, NOT appended to the
 * text area. `message` mirrors the wire-level `chunk` field so callers
 * can render a status line without inspecting `phase` / `current`.
 */
export interface ToolProgress {
  current?: number;
  total?: number;
  phase?: string;
  message?: string;
}

export interface ToolPair {
  kind: "tool";
  id: string;
  tool: string;
  args: Record<string, unknown>;
  startedAt: number;
  output: string | null;
  durationMs: number | null;
  attempt?: number;
  maxAttempts?: number;
  isError?: boolean;
  status?: "running" | "retrying" | "completed" | "failed" | "waiting_for_input";
  error?: string | null;
  retryDelay?: number;
  requiresInput?: boolean;
  requestId?: string;

  // -----------------------------------------------------------------
  // Tool Output Streaming (opt-in, gated by
  // PELDRUN_ENABLE_TOOL_OUTPUT_STREAMING on the backend).
  //
  // These fields are populated ONLY when the backend feature flag is
  // enabled and the tool opted into the streaming contract. When the
  // feature is off (the default), every field below remains
  // `undefined` and the tool card renders exactly as before.
  //
  // The final tool result still arrives via the `output` field above
  // (from the OBSERVATION event). `liveOutput` is a SEPARATE record of
  // what the user watched stream in; per the streaming contract, it
  // is NEVER cleared when the observation arrives.
  // -----------------------------------------------------------------

  /**
   * Accumulated raw stdout + stderr chunks, in arrival order.
   * Kept even after the observation arrives, as the historical
   * record of what the user saw during execution.
   */
  liveOutput?: string;

  /**
   * Per-channel views of `liveOutput`. Useful for rendering stdout
   * and stderr with different visual styling (e.g. red for stderr).
   * `stdout` and `stderr` are independent accumulators; they do NOT
   * necessarily sum to `liveOutput` when the two channels interleave.
   *
   * The `output` channel mirrors the third value of the backend's
   * `Literal["stdout", "stderr", "output"]` in
   * `ToolExecutionContext.emit_output`. It exists for tools whose
   * output has no process-stream semantics (e.g. an HTTP fetch
   * emitting a response body). Rendering can treat it like `stdout`
   * — it is kept separate so callers who care about the distinction
   * can honor it.
   *
   * The explicit three-key shape (rather than `Record<string, string>`)
   * is deliberate: it gives the reducer exhaustive type safety on
   * the stream discriminator and prevents typo-driven silent drops
   * (e.g. `"stderror"`).
   */
  liveStreams?: {
    stdout?: string;
    stderr?: string;
    output?: string;
  };

  /**
   * Highest `sequence` processed for this tool call. Used by the
   * reducer to reject duplicate or stale chunks after an SSE
   * reconnect: any chunk whose `sequence` is <= this value is
   * silently dropped.
   */
  outputSequence?: number;

  /**
   * Highest `attempt` processed for this tool call. When a tool
   * retries, the new attempt's `sequence` counter restarts at 1; the
   * reducer compares `attempt` first so that retry output does not
   * blend with the failed attempt's visible text.
   */
  lastAttempt?: number;

  /**
   * Latest structured progress update (from `TOOL_PROGRESS` events).
   * Undefined until the first progress chunk arrives.
   */
  progress?: ToolProgress;
}

export interface ThoughtItem {
  kind: "thought";
  id: string;
  text: string;
  at: number;
}

export interface HumanInputItem {
  kind: "human_input";
  id: string;
  requestId: string;
  question: string;
  options: string[];
  inputType: string;
  status: "pending" | "answered" | "cancelled";
  answer?: string | null;
  at: number;
}

export interface ArtifactItem {
  kind: "artifact";
  id: string;
  name: string;
  path: string;
  operation: "created" | "updated" | "deleted" | "moved";
  sizeBytes?: number;
  revision?: number;
  at: number;
}

export type StepItem = ThoughtItem | ToolPair | HumanInputItem | ArtifactItem;

export interface StepGroup {
  id: string;
  step: number;
  step_id?: string;
  startedAt: number | null;
  finishedAt: number | null;
  durationMs: number | null;
  items: StepItem[];
}

// ==========================================
// Multi-Agent Domain Contracts (Phase M3)
// ==========================================

/**
 * Fine-grained activity event emitted INSIDE a delegated child run.
 *
 * Reduced from the raw SSE stream by `applyChildEvent`
 * (`lib/child-run-reducer.ts`) and rendered by `ChildRunLane`.
 * These events are NEVER mixed into the parent timeline — that
 * separation is the whole point: a delegated specialist's thoughts
 * and tool calls must not pollute the coordinator's step trace.
 *
 * `text` is used by `thought`, `chunk`, `step`, and `error` kinds.
 * `toolCallId` / `toolName` / `args` / `liveOutput` / `output` are
 * used by the `tool` kind only.
 */
export type ChildEventKind = "step" | "thought" | "chunk" | "tool" | "error";

export interface ChildEvent {
  /** Stable identifier — safe as a React key. */
  id: string;
  kind: ChildEventKind;
  /** 1-based step number inside the child's own timeline. */
  step: number;
  /** Arrival timestamp (ms since epoch). */
  at: number;
  /** Text payload for thought / chunk / step / error kinds. */
  text?: string;
  /** Tool invocation correlation id (`tool_call_id`). */
  toolCallId?: string;
  /** Tool name as reported by the backend (e.g. `str_replace_editor`). */
  toolName?: string;
  /** Parsed tool arguments. */
  args?: Record<string, unknown>;
  /** Lifecycle status for the `tool` kind. */
  status?: "running" | "completed" | "failed";
  /**
   * Accumulated raw output (stdout + stderr + output) streamed WHILE
   * the tool executes. Capped at `MAX_LIVE_OUTPUT_CHARS` by the
   * reducer so a runaway tool cannot exhaust memory.
   */
  liveOutput?: string;
  /**
   * Authoritative tool result from the `observation` event. Truncated
   * to `MAX_OBSERVATION_CHARS` by the reducer.
   */
  output?: string;
}

export interface ChildRunState {
  childRunId: string;
  parentRunId: string;
  taskId: string;
  targetAgentId: string;
  instruction: string;
  status: "pending" | "running" | "completed" | "failed" | "cancelled";
  startedAt: number;
  finishedAt?: number | null;
  durationSeconds?: number;
  steps: StepGroup[];
  deliverables: string[];

  // -----------------------------------------------------------------
  // Model attribution (set by the coordinator's CHILD_RUN_STARTED
  // event and updated by CHILD_RUN_MODEL_SWITCHED).
  //
  // `model` and `provider` reflect the CURRENT model the child is
  // running on. When a fallback fires, they update to the new values
  // and the switch is appended to `modelSwitches` below.
  //
  // `undefined` for historical runs that predate this feature and
  // for children that inherit the parent's model without an override
  // (the backend still sends the resolved name, but a legacy session
  // loaded from `session.json` may not carry it).
  // -----------------------------------------------------------------
  model?: string;
  provider?: string;

  tokensUsed?: number;
  costNanoUsd?: number;
  error?: string | null;

  // -----------------------------------------------------------------
  // Ordered list of model fallbacks that fired during this child run,
  // oldest first. Populated from CHILD_RUN_MODEL_SWITCHED events.
  //
  // Each entry carries the model the child was on (`from`), the model
  // it switched TO (`to`), and a short human-readable `reason`
  // excerpted from the failed provider error. `from` is optional
  // because a provider that fails so hard the child never even gets
  // a model name assigned can still produce a switch event.
  // -----------------------------------------------------------------
  modelSwitches?: {
    from?: string;
    to: string;
    reason: string;
  }[];

  // -----------------------------------------------------------------
  // Live child timeline (populated by `applyChildEvent`).
  //
  // The three fields below are OPTIONAL on purpose: historical runs
  // loaded from `session.json` may only carry `steps` (the coarse
  // StepGroup array) and never had fine-grained events persisted.
  // Consumers MUST treat `undefined` as an empty timeline.
  // -----------------------------------------------------------------

  /**
   * Ordered activity events inside this child run. Appended by the
   * reducer in arrival order; consecutive `thought` / `chunk` events
   * on the same step are merged to keep the array compact.
   */
  events?: ChildEvent[];

  /**
   * One-line description of what the child is currently doing
   * (e.g. `"Thinking"`, `"Running str_replace_editor"`). Rendered by
   * `ActiveAgentsStrip`. `undefined` until the first event arrives.
   */
  activity?: string;

  /**
   * Timestamp of the last event applied to this child. The UI uses it
   * to detect a stuck child (no events for N seconds). `undefined`
   * until the first event arrives.
   */
  lastEventAt?: number;
}

export interface DelegationApprovalRequest {
  approvalRequestId: string;
  taskId: string;
  parentRunId: string;
  targetAgentId: string;
  instruction: string;
  status: "pending" | "resolved";
  timeoutSeconds: number;
  createdAt: number;
  decision?: string;
  editedInstruction?: string;
}

export interface RunState {
  jobId: string;
  prompt: string;
  status: RunStatus;
  startedAt: number;
  steps: StepGroup[];
  childRuns?: Record<string, ChildRunState>;
  pendingApprovals?: Record<string, DelegationApprovalRequest>;
  finalAnswer: string | null;
  error: string | null;
  lastEventAt: number;
  droppedEvents: number;
  lastSequence: number;
  seenEventIds: string[];
  /**
   * MODEL-GENERATED images emitted by this run (Phase 6).
   *
   * Populated incrementally as "image_output" SSE events arrive.
   * Preserved across retries — a retry does NOT clear this list
   * (contrast with `finalAnswer`, which IS cleared on a retry reset
   * because it represents the current attempt's streamed text; the
   * image list is the run's cumulative output).
   *
   * Ordering: entries are appended in arrival order. The backend
   * emits one IMAGE_OUTPUT per image, in position order, so arrival
   * order matches "image 1, image 2, ...". The `position` field on
   * each entry is a belt-and-suspenders hint for consumers that
   * reorder by intent.
   *
   * Deduplication: the reducer MUST dedupe by `image_id` — SSE can
   * replay events after a reconnect.
   */
  generatedImages: GeneratedImage[];
}

export interface SSEEnvelope {
  jobId?: string;
  runId?: string;
  id?: string;
  event_id?: string;
  type: ServerEventName;
  step: number;
  step_id?: string;
  seq?: number;
  sequence?: number;
  data: Record<string, any>;
  metadata?: Record<string, any>;
}

// ==========================================
// Sovereign Store & Agent Manifest Contracts
// ==========================================
export interface AgentManifest {
  id: string;
  name: string;
  role?: string;
  icon?: string;
  core_color?: string;
  description?: string;
  system_prompt: string;
  tools: string[];
  /**
   * Raw MCP servers declared in the agent's manifest baseline.
   * NEVER mutated by user actions — user overrides live in
   * ``agent_settings.json`` and are surfaced via
   * ``effective_mcp_servers`` below.
   */
  mcp_servers?: string[];
  /**
   * Effective MCP servers after applying the user's
   * ``disabled_mcp_servers`` / ``extra_mcp_servers`` overrides.
   * This is the field the Store UI (AgentCard, AgentMcpModal)
   * MUST read — it is the backend's source of truth for what the
   * runtime will actually attach to the agent.
   */
  effective_mcp_servers?: string[];
  max_steps: number;
  is_builtin?: boolean;
  created_at?: string;
  updated_at?: string;
  status?: "active" | "disabled" | string;
  settings?: {
    enabled?: boolean;
    tools_editable?: boolean;
    schema?: {
      type?: string;
      properties?: Record<string, unknown>;
      additionalProperties?: boolean;
    };
    required?: string[];
  };
}

export interface ToolDefinition {
  id: string;
  name: string;
  description?: string;
  category?: string;
  safety_level?: string;
  is_builtin?: boolean;
  is_enabled?: boolean;
  status?: "active" | "disabled" | string;
  parameters?: Record<string, any>;
}

export interface ExtensionDefinition {
  id: string;
  name: string;
  type: string;
  status: string;
  command?: string;
  description: string;
}

export interface AgentUpsertPayload {
  name: string;
  role?: string;
  icon?: string;
  core_color?: string;
  description?: string;
  system_prompt: string;
  tools: string[];
  /**
   * MCP server IDs to bind to this agent. Persisted in the agent
   * manifest under ``mcp_servers`` and merged with the user's
   * ``disabled_mcp_servers`` / ``extra_mcp_servers`` overrides at
   * runtime to produce ``effective_mcp_servers``.
   *
   * Always send ``[]`` (never ``undefined``) so a save that
   * intentionally clears MCP servers is distinguishable from a
   * save that simply never touched the field.
   */
  mcp_servers?: string[];
  max_steps?: number;
}

// ==========================================
// Model Metadata Interfaces
// ==========================================
export interface ModelQuantization {
  name: string | null;
  bits_per_weight: number | null;
}

export interface ModelInstanceConfig {
  context_length: number;
  eval_batch_size?: number;
  flash_attention?: boolean;
  num_experts?: number;
  offload_kv_cache_to_gpu?: boolean;
}

export interface ModelCapabilities {
  vision: boolean;
  trained_for_tool_use: boolean;
  reasoning?: boolean;
  /**
   * Manual "memory" designation — set exclusively by the user via
   * the Memory toggle button (`ModelItemCard`) or the discovery
   * modal. Never auto-inferred from name patterns or provider
   * payloads; the backend stores it with
   * `capability_sources.memory = "manual"` and preserves it across
   * rescans via `_merge_metadata_entries` rule 2.
   *
   * Optional (like `reasoning`) because the field did not exist in
   * older metadata entries and remains absent until the user
   * explicitly marks a model as a memory model.
   */
  memory?: boolean;
}

export interface ModelMetadata {
  type: string;
  publisher?: string | null;
  key: string;
  display_name?: string | null;
  architecture?: string | null;
  quantization?: ModelQuantization | null;
  size_bytes?: number | null;
  params_string?: string | null;
  loaded_instances?: Array<{ id: string; config: ModelInstanceConfig }>;
  max_context_length?: number | null;
  format?: string | null;
  capabilities?: ModelCapabilities | null;
  description?: string | null;
}

// ==========================================
// Token Accounting & Telemetry Domain Models (P1-03)
// ==========================================
export type TokenUsageSource = "provider" | "estimated" | "unknown";

export interface TokenUsageInfo {
  input_tokens?: number | null;
  output_tokens?: number | null;
  total_tokens?: number | null;
  cached_input_tokens?: number | null;
  reasoning_output_tokens?: number | null;
  source?: TokenUsageSource;
  estimated?: boolean;
  tokenizer_id?: string | null;
  tokenizer_version?: string | null;
  estimation_method?: string | null;
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
}

export interface TurnUsage {
  turn_id: string;
  timestamp: number;
  usage?: TokenUsageInfo;
  cost_usd?: number | null;
  cost_nano_usd?: number | null;
  latency_ms?: number | null;
  ttft_ms?: number | null;
  tokens_per_second?: number | null;
  model?: string | null;
  provider?: string | null;
}

export interface ChatUsageSummary {
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  cached_input_tokens?: number;
  reasoning_output_tokens?: number;
  estimated_tokens?: number;
  total_cost_usd: number;
  cost_nano_usd?: number;
  llm_call_count?: number;
  turn_count?: number;
}

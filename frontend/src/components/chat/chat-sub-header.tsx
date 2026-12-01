"use client";

// Path: components/chat/chat-sub-header.tsx

import React, { useState } from "react";
import Link from "next/link";
import {
  Plus,
  History,
  Square,
  PanelRightClose,
  PanelRightOpen,
  PanelTopOpen,
  PanelTopClose,
  GitBranch,
  Brain,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { EngineOption, EngineSelector } from "./engine-selector";
import { UsageBadgeGroup } from "@/components/chat/UsageBadges";
import type { ChatUsageSummary } from "@/lib/types";
import { ModeBadge } from "@/features/memory/components/ModeBadge";
import { ExtractFromChatButton } from "@/features/memory/components/ExtractFromChatButton";

interface ChatSubHeaderProps {
  isFreshSession: boolean;
  submittedPrompt: string;
  activeChatId: string | null;
  activeJobId: string | null;
  historyTurnsCount: number;
  tokensUsed: { input: number; output: number; total: number };
  currentStepNum: number;
  maxSteps?: number;
  execMode: "agent" | "chat";
  selectedEngineId?: string;
  onSelectEngine?: (engine: EngineOption) => void;
  onNewSession: () => void;
  onStopTask: () => void;
  showRightPanel: boolean;
  onToggleRightPanel: () => void;
  /**
   * Whether the Source Control side panel is currently visible.
   *
   * Optional so that layouts which do not use the Source Control
   * side panel are not forced to thread this prop through. When
   * omitted, the Source Control button is not rendered.
   */
  showSourceControlPanel?: boolean;
  /**
   * Toggle handler for the Source Control side panel. Required
   * when `showSourceControlPanel` is provided; omitted otherwise.
   */
  onToggleSourceControlPanel?: () => void;

  // Canonical status union — mirrors SessionStatus in
  // docs/state-contracts.md §3. The previous narrower union
  // ("idle" | "running" | "ready" | "completed" | "error") could
  // not represent `cancelling`, `cancelled`, `paused`,
  // `waiting_for_input`, or `failed`, forcing callers to pass
  // values through `as any`. Keeping the union complete makes the
  // badge logic below exhaustive and lets ChatContainer drop those
  // casts in a future cleanup.
  status?:
    | "idle"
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
    | "interrupted"
    | "error"
    | "ready";
  sessionTitle?: string;
  stepCount?: number;

  // Optional telemetry overrides
  usageSummary?: ChatUsageSummary | null;
  activeProvider?: string | null;
  activeModel?: string | null;
  totalCostUsd?: number | null;
}

export function ChatSubHeader({
  isFreshSession,
  historyTurnsCount,
  tokensUsed,
  currentStepNum,
  maxSteps = 30,
  execMode,
  onNewSession,
  onStopTask,
  showRightPanel,
  onToggleRightPanel,
  showSourceControlPanel,
  onToggleSourceControlPanel,
  status = "idle",
  stepCount,
  usageSummary,
  activeProvider,
  activeModel,
  totalCostUsd,
  activeChatId,
}: ChatSubHeaderProps) {
  // Controls the memory popover that groups ModeBadge and
  // ExtractFromChatButton. Closed by default; auto-closes after
  // a queued extraction to give the user visual feedback.
  const [memoryOpen, setMemoryOpen] = useState(false);
  const closeMemory = () => setMemoryOpen(false);

  // The middle strip (session info, chat telemetry, and stop
  // control) is hidden by default to keep the header minimal. It
  // is toggled by a dedicated button placed alongside the
  // side-panel toggles in Zone 3.
  const [showMiddleInfo, setShowMiddleInfo] = useState(false);

  // Status-driven indicator color for the middle-strip toggle
  // button. This lets the operator notice active, failed, or
  // awaiting-input states at a glance even while the strip is
  // collapsed. Neutral states (idle, cancelled, completed with no
  // follow-up) return null so no dot is rendered.
  const middleStatusColor: string | null =
    status === "running" || status === "paused" || status === "retrying"
      ? "bg-amber-500 animate-pulse"
      : status === "failed" || status === "cancelling"
        ? "bg-rose-500"
        : status === "waiting_for_input"
          ? "bg-violet-500 animate-pulse"
          : status === "completed"
            ? "bg-emerald-500"
            : null;

  // Safe aggregation: fallback gracefully to tokensUsed if usageSummary is absent
  // Note: `usageSummary` is forwarded directly to `UsageBadgeGroup`
  // (see render below). We intentionally do NOT synthesize a fallback
  // summary from `tokensUsed` because:
  //   1. `ChatUsageSummary.total_cost_usd` is strictly typed as
  //      `number`, so a `null` fallback would break the type.
  //   2. A synthesized summary would carry `0` for the cost, and
  //      `UsageBadgeGroup` would render a misleading "$0.00" when
  //      the real cost is simply unknown.
  // When `usageSummary` is absent, the badge group falls back to the
  // `tokensUsed` / `costUsd` props we pass alongside it.

  return (
    <div className="h-12 flex items-center gap-3 px-5 bg-transparent backdrop-blur-sm shrink-0 font-sans">
      {/*
        Three-zone header layout (DOM order respects RTL):
          - Zone 1 (DOM first → visual RIGHT in RTL): New Session
            button or Engine selector for a fresh session.
          - Zone 2 (flex-1, centered): session info and chat
            telemetry — memory popover, usage badges, step counter,
            turn counter, status badge, and stop button.
          - Zone 3 (DOM last → visual LEFT in RTL): side-panel
            toggles (right workspace panel, source control panel).
            Note: these toggles control panels that themselves
            appear on the RIGHT edge of the screen; only the
            buttons live on the left of the header.
      */}

      {/* ── Zone 1: New Session / Engine selector (visual RIGHT in RTL) ── */}
      <div className="flex items-center gap-2.5 shrink-0">
        {isFreshSession ? (
          <EngineSelector />
        ) : (
          <button
            type="button"
            onClick={onNewSession}
            className="inline-flex items-center gap-1.5 h-7 px-2.5 text-xs font-medium rounded-md border border-border bg-card hover:bg-muted text-foreground transition-all shadow-peldrun-xs cursor-pointer"
            title="Start a fresh autonomous session"
          >
            <Plus size={13} />
            <span>New Session</span>
          </button>
        )}
      </div>

      {/* ── Zone 2: Session info and chat telemetry (visual CENTER) ──
          Always present in the DOM so it reserves the flex space
          that keeps the outer zones pinned to their edges. The
          content itself is conditionally rendered based on
          `showMiddleInfo`; when collapsed the strip is empty and
          the header shows only the New Session button on one side
          and the toggle cluster on the other. */}
      <div
        id="chat-session-info-strip"
        className="flex-1 flex items-center justify-center gap-2.5 min-w-0"
      >
        {showMiddleInfo && (
          <>
        {/* Memory popover: groups ModeBadge and ExtractFromChatButton.
            Opens downward to stay anchored to the header. The emerald
            dot signals that an extractable chat is currently active. */}
        <Popover open={memoryOpen} onOpenChange={setMemoryOpen}>
          <PopoverTrigger asChild>
            <button
              type="button"
              className={`relative p-1.5 rounded-md transition-all cursor-pointer shrink-0 ${
                memoryOpen
                  ? "text-primary bg-primary/10"
                  : "text-muted-foreground hover:bg-muted hover:text-foreground"
              }`}
              title="Memory options"
              aria-label="Open memory options"
            >
              <Brain size={16} />
              {activeChatId && (
                <span
                  className="absolute top-0.5 right-0.5 w-1.5 h-1.5 rounded-full bg-emerald-500"
                  aria-hidden="true"
                />
              )}
            </button>
          </PopoverTrigger>

          <PopoverContent
            side="bottom"
            align="end"
            sideOffset={6}
            className="w-72 p-0 overflow-hidden"
          >
            {/* Popover header */}
            <div className="flex items-center gap-2 px-3 py-2 border-b border-border bg-muted/40">
              <Brain size={13} className="text-primary" />
              <span className="text-xs font-semibold text-foreground">
                Memory
              </span>
            </div>

            {/* Memory mode row */}
            <div className="flex items-center justify-between gap-3 px-3 py-2.5 border-b border-border/60">
              <div className="flex flex-col min-w-0">
                <span className="text-[11px] font-medium text-foreground">
                  Mode
                </span>
                <span className="text-[10px] text-muted-foreground">
                  Current memory behavior
                </span>
              </div>
              <Link
                href="/memory/settings"
                onClick={closeMemory}
                className="rounded-full shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2 focus-visible:ring-offset-background"
                aria-label="Open memory settings"
                title="Open memory settings"
              >
                <ModeBadge size="sm" />
              </Link>
            </div>

            {/* Extract-from-chat row -- only when a chat is active.
                In a fresh session there is nothing to extract, so we
                render a hint instead of a disabled button. */}
            {activeChatId ? (
              <div className="flex flex-col items-center justify-between gap-3 px-3 py-2.5 text-center">
                <div className="flex flex-col min-w-0">
                  <span className="text-[11px] font-medium text-foreground">
                    Extract from chat
                  </span>
                  <span className="text-[10px] text-muted-foreground">
                    Queue this conversation for extraction
                  </span>
                </div>
                <ExtractFromChatButton
                  chatId={activeChatId}
                  onQueued={(job) => {
                    console.log("queued:", job.job_id);
                    closeMemory();
                  }}
                  onNoop={(msg) => {
                    console.log("noop:", msg);
                  }}
                />
              </div>
            ) : (
              <div className="px-3 py-2.5 text-[10px] text-muted-foreground italic">
                Start a conversation to enable memory extraction.
              </div>
            )}
          </PopoverContent>
        </Popover>

        {/* Token & Telemetry Badges Cluster.
            Passes the raw sources so `UsageBadgeGroup` can resolve
            each field independently:
              - `summary` carries `cached_input_tokens` and
                `reasoning_output_tokens` when the backend provides
                a full session aggregate.
              - `tokensUsed` is the flat aggregate fallback.
              - `costUsd` is passed as-is (may be null) so the
                CostBadge hides itself instead of rendering a fake
                "$0.00".
            `UsageBadgeGroup` internally returns `null` when none of
            tokens / cost / latency are present. */}
        <UsageBadgeGroup
          tokensUsed={tokensUsed}
          summary={usageSummary}
          costUsd={totalCostUsd}
          provider={activeProvider}
          model={activeModel}
          variant="compact"
          showBreakdown={true}
        />

        {/* STEP COUNTER: Strict isolation - visible ONLY when execMode === 'agent' */}
        {execMode === "agent" && (status === "running" || currentStepNum > 0) && (
          <span className="text-[10px] font-mono text-foreground font-semibold px-2 py-0.5 border border-border/60 animate-in fade-in shrink-0">
            Step {currentStepNum} / {maxSteps}
          </span>
        )}

        {historyTurnsCount > 0 && (
          <span className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-mono border border-border text-muted-foreground shrink-0">
            <History size={10} />
            <span>Turn {historyTurnsCount + 1}</span>
          </span>
        )}

        {/* ─── Status badge ────────────────────────────────────────
            One badge, chosen by the current status. Each status uses
            a distinct color so the operator can recognize the state
            at a glance:

              running             → amber, pulsing (active work)
              cancelling          → rose, pulsing (stop in flight)
              cancelled           → slate (user chose to stop)
              failed              → rose (error)
              completed           → emerald (success)
              paused              → blue (operator suspended)
              waiting_for_input   → violet (HITL or approval)
              retrying            → amber (transient retry)
              interrupted         → orange (server restart / crash)

            See docs/state-contracts.md §3.3 for terminal vs non-
            terminal classification. */}
        {(() => {
          switch (status) {
            case "running":
              return (
                <div className="hidden sm:flex items-center gap-1.5 shrink-0">
                  <span className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-sm text-[11px] font-mono font-medium bg-amber-500/15 text-amber-500 border border-amber-500/30">
                    <span className="w-1.5 h-1.5 rounded-full bg-amber-500 animate-pulse" />
                    <span>RUNNING</span>
                  </span>
                  {typeof stepCount === "number" && (
                    <span className="text-[11px] font-mono text-muted-foreground px-1.5 py-0.5 rounded-sm bg-background border border-border">
                      Step {stepCount}
                    </span>
                  )}
                </div>
              );

            case "cancelling":
              return (
                <span className="hidden sm:inline-flex items-center gap-1.5 px-2 py-0.5 rounded-sm text-[11px] font-mono font-medium bg-rose-500/15 text-rose-500 border border-rose-500/30 shrink-0">
                  <span className="w-1.5 h-1.5 rounded-full bg-rose-500 animate-pulse" />
                  <span>STOPPING…</span>
                </span>
              );

            case "cancelled":
              return (
                <span className="hidden sm:inline-flex items-center gap-1.5 px-2 py-0.5 rounded-sm text-[11px] font-mono font-medium bg-slate-500/15 text-slate-500 dark:text-slate-300 border border-slate-500/30 shrink-0">
                  <span className="w-1.5 h-1.5 rounded-full bg-slate-400" />
                  <span>CANCELLED</span>
                </span>
              );

            case "failed":
              return (
                <span className="hidden sm:inline-flex items-center gap-1.5 px-2 py-0.5 rounded-sm text-[11px] font-mono font-medium bg-rose-500/15 text-rose-500 border border-rose-500/30 shrink-0">
                  <span className="w-1.5 h-1.5 rounded-full bg-rose-500" />
                  <span>FAILED</span>
                </span>
              );

            case "completed":
              return (
                <span className="hidden sm:inline-flex items-center gap-1.5 px-2 py-0.5 rounded-sm text-[11px] font-mono font-medium bg-emerald-500/15 text-emerald-500 border border-emerald-500/30 shrink-0">
                  <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
                  <span>COMPLETED</span>
                </span>
              );

            case "paused":
              return (
                <span className="hidden sm:inline-flex items-center gap-1.5 px-2 py-0.5 rounded-sm text-[11px] font-mono font-medium bg-blue-500/15 text-blue-500 border border-blue-500/30 shrink-0">
                  <span className="w-1.5 h-1.5 rounded-full bg-blue-500" />
                  <span>PAUSED</span>
                </span>
              );

            case "waiting_for_input":
              return (
                <span className="hidden sm:inline-flex items-center gap-1.5 px-2 py-0.5 rounded-sm text-[11px] font-mono font-medium bg-violet-500/15 text-violet-500 border border-violet-500/30 shrink-0">
                  <span className="w-1.5 h-1.5 rounded-full bg-violet-500 animate-pulse" />
                  <span>AWAITING INPUT</span>
                </span>
              );

            case "retrying":
              return (
                <span className="hidden sm:inline-flex items-center gap-1.5 px-2 py-0.5 rounded-sm text-[11px] font-mono font-medium bg-amber-500/15 text-amber-500 border border-amber-500/30 shrink-0">
                  <span className="w-1.5 h-1.5 rounded-full bg-amber-500 animate-pulse" />
                  <span>RETRYING</span>
                </span>
              );

            case "interrupted":
              return (
                <span className="hidden sm:inline-flex items-center gap-1.5 px-2 py-0.5 rounded-sm text-[11px] font-mono font-medium bg-orange-500/15 text-orange-500 border border-orange-500/30 shrink-0">
                  <span className="w-1.5 h-1.5 rounded-full bg-orange-500" />
                  <span>INTERRUPTED</span>
                </span>
              );

            default:
              return null;
          }
        })()}

        {/* Stop button — visible during `running` OR `paused`, hidden
            during `cancelling` to prevent double-click. The rose
            theme (vs destructive) makes it visually consistent with
            the "STOPPING…" badge above. */}
        {(status === "running" || status === "paused") && (
          <Button
            variant="destructive"
            size="sm"
            onClick={onStopTask}
            className="active:bg-red-800 bg-red-600 hover:bg-red-700 text-white h-7 px-2.5 text-xs font-sans rounded-md cursor-pointer shadow-sm transition-colors shrink-0"
          >
            <Square size={11} className="fill-current mr-1" />
            <span>Stop</span>
          </Button>
        )}
          </>
        )}
      </div>

      {/* ── Zone 3: Side-panel toggles (visual LEFT in RTL) ──
          These buttons control panels that appear on the RIGHT edge
          of the screen; only the toggles live here. The middle-strip
          toggle sits alongside them so all visibility controls are
          grouped in one place. */}
      <div className="flex items-center gap-2.5 shrink-0">
        {/* Middle-strip toggle: reveals or hides the session info
            and telemetry cluster in Zone 2. Uses the same
            open/close icon pattern as the adjacent panel toggles
            for visual consistency. A colored indicator dot
            surfaces the current status while the strip is
            collapsed, so active, failed, or waiting states remain
            visible at a glance. */}
        <button
          type="button"
          onClick={() => setShowMiddleInfo((v) => !v)}
          className={`relative p-1.5 rounded-md transition-all cursor-pointer ${
            showMiddleInfo
              ? "text-primary bg-primary/10"
              : "text-muted-foreground hover:bg-muted hover:text-foreground"
          }`}
          title={showMiddleInfo ? "Hide session info" : "Show session info"}
          aria-label={showMiddleInfo ? "Hide session info" : "Show session info"}
          aria-pressed={showMiddleInfo}
          aria-controls="chat-session-info-strip"
        >
          {showMiddleInfo ? (
            <PanelTopClose size={16} />
          ) : (
            <PanelTopOpen size={16} />
          )}
          {!showMiddleInfo && middleStatusColor && (
            <span
              className={`absolute top-0.5 right-0.5 w-1.5 h-1.5 rounded-full ${middleStatusColor}`}
              aria-hidden="true"
            />
          )}
        </button>

        <button
          type="button"
          onClick={onToggleRightPanel}
          className="p-1.5 rounded-md text-muted-foreground hover:bg-muted hover:text-foreground transition-all cursor-pointer"
          title={showRightPanel ? "Hide Right Workspace Panel" : "Show Right Workspace Panel"}
        >
          {showRightPanel ? <PanelRightClose size={16} /> : <PanelRightOpen size={16} />}
        </button>

        {/* Source Control side panel toggle.
            Rendered only when the caller opts in via
            `onToggleSourceControlPanel`, so existing layouts that do
            not use the Source Control panel keep their current header
            width without change. */}
        {onToggleSourceControlPanel && (
          <button
            type="button"
            onClick={onToggleSourceControlPanel}
            className={`p-1.5 rounded-md transition-all cursor-pointer ${
              showSourceControlPanel
                ? "text-primary bg-primary/10"
                : "text-muted-foreground hover:bg-muted hover:text-foreground"
            }`}
            title={
              showSourceControlPanel
                ? "Hide Source Control panel"
                : "Show Source Control panel"
            }
          >
            <GitBranch size={16} />
          </button>
        )}
      </div>
    </div>
  );
}

export default ChatSubHeader;

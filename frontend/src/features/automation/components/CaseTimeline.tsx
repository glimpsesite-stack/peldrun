// frontend/src/features/automation/components/CaseTimeline.tsx

"use client";

import { AlertCircle, Loader2 } from "lucide-react";
import { useCaseTimeline } from "../api/hooks";
import { formatDateTime, formatRelativeTime } from "../lib/format";
import type { CaseTimelineEntry } from "../types";

interface Props {
  caseId: string;
}

export function CaseTimeline({ caseId }: Props) {
  const { data, isLoading, error, refetch } = useCaseTimeline(caseId);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center h-full text-xs text-muted-foreground p-3">
        <Loader2 size={16} className="animate-spin mr-2" />
        Loading conversation…
      </div>
    );
  }

  if (error) {
    return (
      <div className="m-4 p-3 bg-destructive/10 border border-destructive/30 rounded-md text-xs flex items-start gap-2">
        <AlertCircle size={14} className="text-destructive shrink-0 mt-0.5" />
        <div className="flex-1 min-w-0">
          <p className="text-destructive font-medium">Failed to load timeline.</p>
          <p className="text-muted-foreground mt-0.5">
            {error instanceof Error ? error.message : "Unknown error"}
          </p>
          <button
            type="button"
            onClick={() => refetch()}
            className="text-primary hover:underline mt-1 font-medium"
          >
            Retry
          </button>
        </div>
      </div>
    );
  }

  const entries = data?.entries ?? [];

  if (entries.length === 0) {
    return (
      <div className="text-center py-12 text-xs text-muted-foreground">
        No messages yet. Start the conversation.
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-4 p-4">
      {entries.map((entry) => {
        const isInbound = entry.kind === "inbound";
        const isSystem = entry.kind === "system_event" || entry.kind === "internal_note";
        const isDraft = entry.kind === "draft";

        // 1. System Events & Internal Notes (Centered)
        if (isSystem) {
          const isNote = entry.kind === "internal_note";
          return (
            <div key={entry.message_id} className="flex justify-center my-2">
              <div
                className={`text-[10px] px-3 py-1.5 rounded-full border flex flex-col items-center gap-1 max-w-[80%] ${
                  isNote
                    ? "bg-violet-50 text-violet-700 border-violet-200"
                    : "bg-gray-100 text-gray-600 border-gray-200"
                }`}
              >
                <div className="flex items-center gap-2">
                  <span className="font-semibold uppercase tracking-wider">
                    {isNote ? "Internal Note" : "System"}
                  </span>
                  <span>· {entry.actor}</span>
                  <span>· {formatRelativeTime(entry.at)}</span>
                </div>
                <span className="text-center">{entry.text}</span>
              </div>
            </div>
          );
        }

        // 2. Determine Chat Bubble Styles based on Role
        let alignClass = "";
        let bubbleClass = "";
        let textClass = "";

        const actorLower = entry.actor.toLowerCase();
        const isBotOrAgent = actorLower.includes("bot") || actorLower.includes("ai") || actorLower.includes("agent");

        if (isInbound) {
          // Customer (Inbound) -> Left, Soft Blue
          alignClass = "self-start items-start";
          bubbleClass = "bg-blue-50 border border-blue-200 rounded-tl-sm";
          textClass = "text-black";
        } else if (isDraft) {
          // Draft -> Right, Amber Dashed
          alignClass = "self-end items-end";
          bubbleClass = "bg-amber-50 border border-dashed border-amber-100 rounded-tr-sm";
          textClass = "text-black";
        } else if (isBotOrAgent) {
          // Bot / Agent -> Right, Emerald Green
          alignClass = "self-end items-end";
          bubbleClass = "bg-emerald-100/30 border border-emerald-100 rounded-tr-sm shadow-sm";
          textClass = "text-black";
        } else {
          // Human Operator -> Right, Indigo/Purple (Distinct from Agent)
          alignClass = "self-end items-end";
          bubbleClass = "bg-indigo-100/30 border border-indigo-100 rounded-tr-sm shadow-sm";
          textClass = "text-black";
        }

        return (
          <div
            key={entry.message_id}
            className={`flex flex-col max-w-[85%] ${alignClass}`}
          >
            {/* Header (Actor & Time) - Removed any borders/lines */}
            <div className="flex items-center gap-2 mb-1 px-1">
              <span className={`text-[11px] font-bold uppercase ${isInbound ? 'text-blue-700' : isBotOrAgent ? 'text-emerald-700' : 'text-indigo-700'}`}>
                {entry.actor}
              </span>
              <span
                className="text-[10px] text-gray-500"
                title={formatDateTime(entry.at)}
              >
                {formatRelativeTime(entry.at)}
              </span>
            </div>

            {/* Message Bubble */}
            <div
              className={`px-4 py-2.5 text-sm whitespace-pre-wrap break-words ${bubbleClass} ${textClass}`}
              dir="auto" // Ensures Arabic and English text align correctly inside the bubble
            >
              {entry.text}
            </div>

            {/* Footer (Delivery status) */}
            {entry.delivery_status && (
              <div className="mt-1 px-1 text-[10px] text-gray-400 flex items-center gap-1">
                <span className="w-1.5 h-1.5 rounded-full bg-current opacity-50" />
                {entry.delivery_status}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

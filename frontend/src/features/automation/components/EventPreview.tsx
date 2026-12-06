// frontend/src/features/automation/components/EventPreview.tsx

"use client";

/**
 * Renders an inbox event's `payload` in a human-readable form.
 *
 * The backend stores the connector's raw message dict verbatim in
 * `payload` (see `connector_poller._insert_messages`). The shape is
 * connector-specific, but the bundled Telegram and Email connectors
 * share a common contract described in `07-connectors.md` §5.5:
 *
 *     {
 *       external_message_id: string,
 *       sender_external_id: string,
 *       sender_display_name: string | null,
 *       content: string,
 *       received_at: string (ISO),
 *       thread_key: string | null,
 *       attachments: Array<...>,
 *     }
 *
 * This component reads the canonical fields, falls back to `payload.text`
 * (Email connector uses `text` for the body), and finally to the raw
 * external id. It never throws on malformed payloads — a corrupt event
 * still renders as something rather than crashing the whole list.
 *
 * The component is presentational: no fetching, no state. Parents
 * embed it wherever they need a consistent "what did the customer
 * say?" rendering.
 */

import {
  MessageSquare,
  Mail,
  Paperclip,
} from "lucide-react";
import type { InboxEvent } from "../types";
import { formatDateTime, formatRelativeTime } from "../lib/format";

interface Props {
  event: InboxEvent;
  /** Compact view drops the timestamp and shows a single line. */
  compact?: boolean;
}

interface ParsedPayload {
  sender: string | null;
  content: string | null;
  receivedAt: string | null;
  attachmentsCount: number;
  channel: "telegram" | "email" | "unknown";
}

function parsePayload(payload: unknown): ParsedPayload {
  if (!payload || typeof payload !== "object") {
    return {
      sender: null,
      content: null,
      receivedAt: null,
      attachmentsCount: 0,
      channel: "unknown",
    };
  }
  const p = payload as Record<string, unknown>;

  const senderRaw =
    (typeof p.sender_display_name === "string" && p.sender_display_name) ||
    (typeof p.sender_external_id === "string" && p.sender_external_id) ||
    null;

  // Telegram uses `content`; Email uses `text` (see parsing.py
  // `ParsedEmail.body_text`). Try both, then fall back.
  const contentRaw =
    (typeof p.content === "string" && p.content) ||
    (typeof p.text === "string" && p.text) ||
    null;

  const receivedAtRaw =
    typeof p.received_at === "string" ? p.received_at : null;

  const attachmentsCount = Array.isArray(p.attachments)
    ? (p.attachments as unknown[]).length
    : 0;

  // Detect channel from payload fields. Telegram has `raw_payload`
  // with a `chat` key; email has `subject` or `thread_key` starting
  // with `<`.
  let channel: "telegram" | "email" | "unknown" = "unknown";
  if (p.raw_payload && typeof p.raw_payload === "object") {
    channel = "telegram";
  } else if (
    typeof p.thread_key === "string" &&
    p.thread_key.startsWith("<")
  ) {
    channel = "email";
  }

  return {
    sender: senderRaw,
    content: contentRaw,
    receivedAt: receivedAtRaw,
    attachmentsCount,
    channel,
  };
}

export function EventPreview({ event, compact = false }: Props) {
  const parsed = parsePayload(event.payload);
  const ChannelIcon = parsed.channel === "email" ? Mail : MessageSquare;

  const displayTime = parsed.receivedAt ?? event.created_at;

  if (compact) {
    return (
      <div className="flex items-center gap-2 min-w-0">
        <ChannelIcon
          size={11}
          className="text-muted-foreground shrink-0"
        />
        {parsed.sender && (
          <span className="text-xs font-medium shrink-0">
            {parsed.sender}
          </span>
        )}
        <span className="text-xs text-muted-foreground truncate">
          {parsed.content ?? "(no content)"}
        </span>
      </div>
    );
  }

  return (
    <div className="space-y-1">
      <div className="flex items-center gap-2 text-xs text-muted-foreground flex-wrap">
        <ChannelIcon size={11} className="shrink-0" />
        {parsed.sender && (
          <span className="font-medium text-foreground">
            {parsed.sender}
          </span>
        )}
        <span>·</span>
        <span title={formatDateTime(displayTime)}>
          {formatRelativeTime(displayTime)}
        </span>
        {parsed.attachmentsCount > 0 && (
          <>
            <span>·</span>
            <span className="inline-flex items-center gap-1">
              <Paperclip size={10} />
              {parsed.attachmentsCount}
            </span>
          </>
        )}
      </div>
      <p className="text-sm whitespace-pre-wrap break-words line-clamp-3">
        {parsed.content ?? (
          <span className="italic text-muted-foreground">
            (no textual content)
          </span>
        )}
      </p>
    </div>
  );
}

/**
 * Extract the event's primary content string for use in badges,
 * aria-labels, and one-line summaries. Exported separately so
 * callers don't need to know the payload shape.
 */
export function getEventPreviewText(event: InboxEvent): string {
  const parsed = parsePayload(event.payload);
  if (parsed.content) {
    return parsed.sender
      ? `${parsed.sender}: ${parsed.content}`
      : parsed.content;
  }
  return event.event_type;
}

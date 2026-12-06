// frontend/src/features/automation/components/ReplyComposer.tsx

"use client";

/**
 * Draft + send editor for a support case.
 *
 * Two operations:
 *   * "Save draft"  — persists the draft on the case timeline
 *                     without sending. It can be edited later, and
 *                     `POST /cases/{id}/reply` with the returned
 *                     `message_id` will promote it.
 *   * "Send reply"  — queues an outbox item. This is the only way an
 *                     operator message reaches the customer.
 *
 * The `Idempotency-Key` header is generated per send attempt
 * (crypto.randomUUID()). If the user clicks Send twice due to a
 * dropped response, the backend deduplicates on the key and returns
 * the same outbox item — no double message.
 *
 * The composer refuses to send on a closed / resolved case. The
 * backend would also refuse, but failing locally is faster and gives
 * a clearer error.
 */

import { useState } from "react";
import { Send, FileText, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { showToast } from "@/components/ui/ToastNotification";
import {
  useCreateDraft,
  useReplyToCase,
} from "../api/hooks";

interface Props {
  caseId: string;
  caseStatus: string;
  sender?: string;
}

const TERMINAL = new Set(["resolved", "closed"]);

export function ReplyComposer({
  caseId,
  caseStatus,
  sender = "operator",
}: Props) {
  const [text, setText] = useState("");
  const createDraft = useCreateDraft();
  const reply = useReplyToCase();

  const disabled = TERMINAL.has(caseStatus);
  const busy = createDraft.isPending || reply.isPending;
  const canSubmit = !disabled && !busy && text.trim().length > 0;

  const handleSaveDraft = async () => {
    if (!canSubmit) return;
    try {
      await createDraft.mutateAsync({
        id: caseId,
        body: { content_text: text.trim(), sender },
      });
      showToast.success("Draft saved", "You can edit it before sending.");
      setText("");
    } catch (err) {
      showToast.error(
        "Failed to save draft",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleSend = async () => {
    if (!canSubmit) return;
    const idempotencyKey =
      typeof crypto !== "undefined" && "randomUUID" in crypto
        ? crypto.randomUUID()
        : `reply-${Date.now()}-${Math.random().toString(36).slice(2)}`;

    try {
      const result = await reply.mutateAsync({
        id: caseId,
        body: {
          sender,
          content_text: text.trim(),
          mark_waiting_customer: true,
        },
        idempotencyKey,
      });
      showToast.success(
        "Reply queued",
        `outbox ${result.outbox_item_id.slice(0, 8)}…`,
      );
      setText("");
    } catch (err) {
      showToast.error(
        "Failed to send",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  return (
    <div className="border border-border rounded-lg bg-card">
      <div className="px-3 py-2 border-b border-border flex items-center justify-between gap-2">
        <span className="text-xs font-semibold text-muted-foreground uppercase tracking-wider">
          Compose reply
        </span>
        {disabled && (
          <span className="text-[10px] text-muted-foreground italic">
            Case is {caseStatus} — replies disabled
          </span>
        )}
      </div>

      <div className="p-3 space-y-2">
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          disabled={disabled || busy}
          rows={5}
          placeholder={
            disabled
              ? `Cannot reply to a ${caseStatus} case.`
              : "Type your reply to the customer…"
          }
          className="w-full px-2.5 py-2 bg-background border border-border rounded-md text-sm disabled:opacity-60 resize-y"
        />

        <div className="flex items-center justify-between gap-2">
          <span className="text-[10px] text-muted-foreground">
            {text.length} char{text.length === 1 ? "" : "s"}
          </span>
          <div className="flex items-center gap-1">
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={handleSaveDraft}
              disabled={!canSubmit}
              className="gap-1.5"
            >
              {createDraft.isPending ? (
                <Loader2 size={11} className="animate-spin" />
              ) : (
                <FileText size={11} />
              )}
              Save draft
            </Button>
            <Button
              type="button"
              size="sm"
              onClick={handleSend}
              disabled={!canSubmit}
              className="gap-1.5"
            >
              {reply.isPending ? (
                <Loader2 size={11} className="animate-spin" />
              ) : (
                <Send size={11} />
              )}
              Send reply
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}

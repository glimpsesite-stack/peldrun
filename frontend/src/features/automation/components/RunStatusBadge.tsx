// frontend/src/features/automation/components/RunStatusBadge.tsx

"use client";

import { Badge } from "@/components/ui/badge";

type BadgeVariant =
  | "success"
  | "warning"
  | "neutral"
  | "danger"
  | "running"
  | "thought";

const VARIANT: Record<string, BadgeVariant> = {
  pending: "neutral",
  running: "running",
  waiting_approval: "warning",
  waiting_delay: "warning",
  succeeded: "success",
  failed: "danger",
  cancelled: "neutral",
};

const LABEL: Record<string, string> = {
  pending: "Pending",
  running: "Running",
  waiting_approval: "Waiting approval",
  waiting_delay: "Waiting delay",
  succeeded: "Succeeded",
  failed: "Failed",
  cancelled: "Cancelled",
};

export function RunStatusBadge({ status }: { status: string }) {
  return (
    <Badge variant={VARIANT[status] ?? "neutral"}>
      {LABEL[status] ?? status}
    </Badge>
  );
}

// frontend/src/features/automation/components/AutomationStatusBadge.tsx

"use client";

import { Badge } from "@/components/ui/badge";

type BadgeVariant = "success" | "warning" | "neutral" | "danger" | "running" | "thought";

const VARIANT: Record<string, BadgeVariant> = {
  enabled: "success",
  paused: "warning",
  disabled: "neutral",
};

const LABEL: Record<string, string> = {
  enabled: "Enabled",
  paused: "Paused",
  disabled: "Disabled",
};

export function AutomationStatusBadge({ status }: { status: string }) {
  const variant = VARIANT[status] ?? "neutral";
  const label = LABEL[status] ?? status;
  return <Badge variant={variant}>{label}</Badge>;
}

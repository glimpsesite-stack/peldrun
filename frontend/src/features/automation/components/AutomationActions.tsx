// frontend/src/features/automation/components/AutomationActions.tsx

"use client";

/**
 * Context-aware pause / resume / enable / disable buttons.
 *
 * Which buttons render is decided by the automation's own
 * `allowed_transitions` array (returned by the backend) — NOT by the
 * current status. That keeps the UI aligned with the state machine
 * even if the backend adds or removes transitions in the future.
 *
 * Buttons are hidden (not disabled) when a transition is illegal, so
 * the toolbar never shows a dead control.
 */

import { Pause, Play, Power, PowerOff } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { Automation } from "../types";

interface Props {
  automation: Automation;
  onPause: () => void;
  onResume: () => void;
  onEnable: () => void;
  onDisable: () => void;
  disabled?: boolean;
}

export function AutomationActions({
  automation,
  onPause,
  onResume,
  onEnable,
  onDisable,
  disabled,
}: Props) {
  const allowed = new Set(automation.allowed_transitions ?? []);

  return (
    <div className="flex items-center gap-1">
      {allowed.has("enabled") && automation.status !== "enabled" && (
        <Button
          size="sm"
          variant="ghost"
          onClick={onResume}
          disabled={disabled}
          title="Resume"
        >
          <Play size={13} className="mr-1" />
          {automation.status === "paused" ? "Resume" : "Enable"}
        </Button>
      )}

      {allowed.has("paused") && automation.status === "enabled" && (
        <Button
          size="sm"
          variant="ghost"
          onClick={onPause}
          disabled={disabled}
          title="Pause"
        >
          <Pause size={13} className="mr-1" />
          Pause
        </Button>
      )}

      {allowed.has("disabled") && automation.status !== "disabled" && (
        <Button
          size="sm"
          variant="ghost"
          onClick={onDisable}
          disabled={disabled}
          className="text-destructive hover:text-destructive"
          title="Disable"
        >
          <PowerOff size={13} className="mr-1" />
          Disable
        </Button>
      )}

      {/* Edge case: automation is disabled but the transition list has
          "enabled" — the button above already handles it. We keep this
          branch empty for readability. */}
      {allowed.has("disabled") && automation.status === "disabled" && (
        <span className="text-xs text-muted-foreground flex items-center gap-1 px-2">
          <Power size={11} />
          Disabled
        </span>
      )}
    </div>
  );
}

// frontend/src/features/automation/components/TriggerEditor.tsx

"use client";

/**
 * Trigger list editor for the automation form.
 *
 * The backend accepts triggers as opaque `Record<string, unknown>`
 * objects and validates them on save (and again via
 * `POST /triggers/validate`). We model the four trigger kinds the
 * platform supports and translate each into the corresponding
 * payload shape. Any extra fields the backend later adds remain
 * pass-through: the user's raw trigger object is preserved when
 * they edit an existing automation.
 */

import { AlertTriangle, Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useConnections } from "@/features/automation/api/hooks";
import { useEventTypes } from "@/features/automation/editor/hooks/use-event-types";

export type TriggerType = "manual" | "schedule" | "event" | "condition";

export interface ManualTrigger {
  type: "manual";
}

export interface ScheduleTrigger {
  type: "schedule";
  kind: "cron" | "interval" | "one_time";
  expression?: string;
  timezone?: string;
  interval_seconds?: number;
  one_shot_at?: string;
  misfire_policy?: "skip" | "run_once" | "catch_up";
  max_catch_up?: number;
}

export interface EventTrigger {
  type: "event";
  event_type: string;
  connection_id?: string | null;
}

export interface ConditionTrigger {
  type: "condition";
  expression: string;
  condition: string;
  timezone?: string;
}

export type Trigger =
  | ManualTrigger
  | ScheduleTrigger
  | EventTrigger
  | ConditionTrigger;

const TRIGGER_LABELS: Record<TriggerType, string> = {
  manual: "Manual",
  schedule: "Schedule",
  event: "Event",
  condition: "Condition",
};

function makeTrigger(type: TriggerType): Trigger {
  switch (type) {
    case "manual":
      return { type: "manual" };
    case "schedule":
      return {
        type: "schedule",
        kind: "cron",
        expression: "",
        timezone: "UTC",
        misfire_policy: "skip",
        max_catch_up: 10,
      };
    case "event":
      return { type: "event", event_type: "" };
    case "condition":
      return { type: "condition", expression: "", condition: "", timezone: "UTC" };
  }
}

interface Props {
  triggers: Trigger[];
  onChange: (next: Trigger[]) => void;
}

export function TriggerEditor({ triggers, onChange }: Props) {
  // Event types come from presets + inbox history; connections are
  // the project's saved connections. Both queries are cached by
  // React Query and shared across every trigger in the list.
  const eventTypesQuery = useEventTypes();
  const connectionsQuery = useConnections();

  const eventTypes = eventTypesQuery.data ?? [];
  const connections = connectionsQuery.data?.items ?? [];

  const update = (index: number, patch: Partial<Trigger>) => {
    const next = triggers.slice();
    next[index] = { ...next[index], ...patch } as Trigger;
    onChange(next);
  };

  const remove = (index: number) => {
    onChange(triggers.filter((_, i) => i !== index));
  };

  const add = (type: TriggerType) => {
    onChange([...triggers, makeTrigger(type)]);
  };

  return (
    <div className="space-y-2">
      {/* Shared datalist for every event trigger in this list. Each
          <input list="peldrun-event-types"> reads from this single
          source — no need to duplicate the options per trigger. */}
      <datalist id="peldrun-event-types">
        {eventTypes.map((t) => (
          <option key={t} value={t} />
        ))}
      </datalist>

      {triggers.length === 0 && (
        <p className="text-xs text-muted-foreground italic">
          No triggers yet. Add at least one.
        </p>
      )}

      {triggers.map((trigger, index) => (
        <div
          key={index}
          className="border border-border rounded-md p-3 bg-muted/30 space-y-2"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
              {TRIGGER_LABELS[trigger.type] ?? trigger.type}
            </span>
            <button
              type="button"
              onClick={() => remove(index)}
              className="text-muted-foreground hover:text-destructive p-1 rounded"
              title="Remove trigger"
            >
              <Trash2 size={13} />
            </button>
          </div>

          {trigger.type === "manual" && (
            <p className="text-xs text-muted-foreground">
              Runs only when triggered manually from the UI or API.
            </p>
          )}

          {trigger.type === "schedule" && (
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className="block text-xs font-medium mb-1">Kind</label>
                <select
                  value={trigger.kind}
                  onChange={(e) =>
                    update(index, {
                      kind: e.target.value as ScheduleTrigger["kind"],
                    })
                  }
                  className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm"
                >
                  <option value="cron">Cron</option>
                  <option value="interval">Interval</option>
                  <option value="one_time">One time</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-medium mb-1">
                  Timezone
                </label>
                <input
                  type="text"
                  value={trigger.timezone ?? "UTC"}
                  onChange={(e) =>
                    update(index, { timezone: e.target.value })
                  }
                  className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm"
                />
              </div>

              {trigger.kind === "cron" && (
                <div className="col-span-2">
                  <label className="block text-xs font-medium mb-1">
                    Cron expression *
                  </label>
                  <input
                    type="text"
                    value={trigger.expression ?? ""}
                    onChange={(e) =>
                      update(index, { expression: e.target.value })
                    }
                    placeholder="0 9 * * MON-FRI"
                    className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm font-mono"
                  />
                </div>
              )}

              {trigger.kind === "interval" && (
                <div className="col-span-2">
                  <label className="block text-xs font-medium mb-1">
                    Interval (seconds) *
                  </label>
                  <input
                    type="number"
                    min={1}
                    value={trigger.interval_seconds ?? 60}
                    onChange={(e) =>
                      update(index, {
                        interval_seconds: Number(e.target.value),
                      })
                    }
                    className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm"
                  />
                </div>
              )}

              {trigger.kind === "one_time" && (
                <div className="col-span-2">
                  <label className="block text-xs font-medium mb-1">
                    Fire at (ISO UTC) *
                  </label>
                  <input
                    type="text"
                    value={trigger.one_shot_at ?? ""}
                    onChange={(e) =>
                      update(index, { one_shot_at: e.target.value })
                    }
                    placeholder="2026-01-15T09:00:00Z"
                    className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm font-mono"
                  />
                </div>
              )}

              <div>
                <label className="block text-xs font-medium mb-1">
                  Misfire policy
                </label>
                <select
                  value={trigger.misfire_policy ?? "skip"}
                  onChange={(e) =>
                    update(index, {
                      misfire_policy: e.target
                        .value as ScheduleTrigger["misfire_policy"],
                    })
                  }
                  className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm"
                >
                  <option value="skip">Skip</option>
                  <option value="run_once">Run once</option>
                  <option value="catch_up">Catch up</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-medium mb-1">
                  Max catch up
                </label>
                <input
                  type="number"
                  min={0}
                  value={trigger.max_catch_up ?? 10}
                  onChange={(e) =>
                    update(index, { max_catch_up: Number(e.target.value) })
                  }
                  className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm"
                />
              </div>
            </div>
          )}

          {trigger.type === "event" && (
            <div className="grid grid-cols-2 gap-2">
              <div>
                <label className="block text-xs font-medium mb-1">
                  Event type *
                </label>
                {/* Combobox: choose from known types OR type a new
                    one. Datalist keeps the input fully editable —
                    unlike a <select>, it does not lock the user out
                    of future event types. */}
                <input
                  type="text"
                  list="peldrun-event-types"
                  value={trigger.event_type}
                  onChange={(e) =>
                    update(index, { event_type: e.target.value })
                  }
                  placeholder="message.received"
                  className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm font-mono"
                />
                <EventTypeHint value={trigger.event_type} />
              </div>
              <div>
                <label className="block text-xs font-medium mb-1">
                  Connection ID (optional)
                </label>
                {/* Select is the right widget here — a connection
                    id must exist in the project's connections, so
                    a free-text field is only a source of typos. */}
                <select
                  value={trigger.connection_id ?? ""}
                  onChange={(e) =>
                    update(index, {
                      connection_id: e.target.value || null,
                    })
                  }
                  className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm"
                >
                  <option value="">Any connection</option>
                  {connections.map((c) => (
                    <option
                      key={c.connection_id}
                      value={c.connection_id}
                    >
                      {c.name} · {c.package_id}
                    </option>
                  ))}
                </select>
                <p className="text-[10px] text-muted-foreground mt-1 leading-tight">
                  Restrict this trigger to a single connection, or
                  leave empty to accept events from any matching
                  connection.
                </p>
              </div>
            </div>
          )}

          {trigger.type === "condition" && (
            <div className="space-y-2">
              <div>
                <label className="block text-xs font-medium mb-1">
                  Expression *
                </label>
                <input
                  type="text"
                  value={trigger.expression}
                  onChange={(e) =>
                    update(index, { expression: e.target.value })
                  }
                  className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm font-mono"
                />
              </div>
              <div>
                <label className="block text-xs font-medium mb-1">
                  Condition *
                </label>
                <input
                  type="text"
                  value={trigger.condition}
                  onChange={(e) =>
                    update(index, { condition: e.target.value })
                  }
                  className="w-full px-2 py-1 bg-background border border-border rounded-md text-sm font-mono"
                />
              </div>
            </div>
          )}
        </div>
      ))}

      <div className="flex items-center gap-1 flex-wrap pt-1">
        <span className="text-xs text-muted-foreground mr-1">Add:</span>
        {(Object.keys(TRIGGER_LABELS) as TriggerType[]).map((type) => (
          <Button
            key={type}
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => add(type)}
          >
            <Plus size={11} className="mr-1" />
            {TRIGGER_LABELS[type]}
          </Button>
        ))}
      </div>
    </div>
  );
}

/**
 * Inline hint below the event-type input.
 *
 * Two cases produce a hint:
 *   1. A vendor prefix is present (e.g. `telegram.message.received`).
 *      The backend strips it at intake, so a trigger with the prefix
 *      will never match — warn explicitly.
 *   2. The field is empty. Show a muted hint pointing to the correct
 *      default.
 *
 * Otherwise the input is considered valid and the hint is silent.
 */
function EventTypeHint({ value }: { value: string }) {
  if (!value) {
    return (
      <p className="text-[10px] text-muted-foreground mt-1 leading-tight">
        Suggested: <code className="font-mono">message.received</code>
      </p>
    );
  }

  // Detect a vendor prefix by looking for a dot in the first
  // segment (e.g. `telegram.` in `telegram.message.received`).
  // The backend never emits prefixed types, so any dot before the
  // first underscore-style "namespace" is a warning sign.
  const VENDOR_PREFIXES = ["telegram.", "email.", "http.", "webhook."];
  const matched = VENDOR_PREFIXES.find((p) => value.startsWith(p));
  if (matched) {
    const suggestion = value.slice(matched.length);
    return (
      <div className="mt-1 flex items-start gap-1 text-[10px] text-amber-600 dark:text-amber-400 leading-tight">
        <AlertTriangle size={10} className="mt-0.5 shrink-0" />
        <div>
          Vendor prefix is stripped by the backend — use{" "}
          <code className="font-mono">{suggestion || "message.received"}</code>{" "}
          instead.
        </div>
      </div>
    );
  }

  return null;
}

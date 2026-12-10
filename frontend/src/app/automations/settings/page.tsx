// frontend/src/app/automations/settings/page.tsx

"use client";

import { useEffect, useState } from "react";
import { Save, RefreshCw, Settings2, AlertTriangle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { showToast } from "@/components/ui/ToastNotification";

interface Settings {
  inbox_batch_size: number;
  inbox_worker_idle_sleep_seconds: number;
  inbox_retry_after_seconds: number;
  run_lease_duration_seconds: number;
  run_recover_interval_seconds: number;
  run_idle_sleep_seconds: number;
  outbox_lease_duration_seconds: number;
  connector_poll_interval_seconds: number;
  case_human_sla_hours: number;
  case_default_status: string;
  case_auto_archive_enabled: boolean;
  case_auto_archive_after_hours: number;
}

interface FieldSpec {
  key: keyof Settings;
  label: string;
  description: string;
  group: string;
  type: "int" | "float" | "select" | "bool";
  min?: number;
  max?: number;
  step?: number;
  options?: string[];
}

const FIELDS: FieldSpec[] = [
  {
    key: "inbox_batch_size",
    label: "Inbox batch size",
    description: "Events processed per pass.",
    group: "Inbox worker",
    type: "int",
    min: 1,
    max: 100,
  },
  {
    key: "inbox_worker_idle_sleep_seconds",
    label: "Inbox idle sleep (s)",
    description: "Sleep between empty inbox passes.",
    group: "Inbox worker",
    type: "float",
    min: 0.1,
    max: 10.0,
    step: 0.1,
  },
  {
    key: "inbox_retry_after_seconds",
    label: "Inbox retry after (s)",
    description: "Delay before re-trying a failed event claim.",
    group: "Inbox worker",
    type: "int",
    min: 1,
    max: 600,
  },
  {
    key: "run_lease_duration_seconds",
    label: "Run lease duration (s)",
    description: "How long a worker holds a run before reclaim.",
    group: "Run worker",
    type: "int",
    min: 30,
    max: 3600,
    step: 30,
  },
  {
    key: "run_recover_interval_seconds",
    label: "Run recover interval (s)",
    description: "How often to scan for expired leases.",
    group: "Run worker",
    type: "int",
    min: 5,
    max: 600,
    step: 5,
  },
  {
    key: "run_idle_sleep_seconds",
    label: "Run idle sleep (s)",
    description: "Sleep between empty lease attempts.",
    group: "Run worker",
    type: "float",
    min: 0.1,
    max: 10.0,
    step: 0.1,
  },
  {
    key: "outbox_lease_duration_seconds",
    label: "Outbox lease duration (s)",
    description: "How long a delivery holds the row.",
    group: "Outbox worker",
    type: "int",
    min: 30,
    max: 3600,
    step: 30,
  },
  {
    key: "connector_poll_interval_seconds",
    label: "Connector poll interval (s)",
    description: "How often active connections are polled.",
    group: "Connector poller",
    type: "float",
    min: 1.0,
    max: 60.0,
    step: 1.0,
  },
  {
    key: "case_human_sla_hours",
    label: "Human SLA (hours)",
    description:
      "How long a human operator keeps sole control of a case before the bot resumes automatically. Lower = faster handback.",
    group: "Support cases",
    type: "int",
    min: 1,
    max: 168,
  },
  {
    key: "case_default_status",
    label: "New case default status",
    description:
      "Status a NEW case starts in. 'open' needs operator review; 'waiting_customer' assumes the bot already replied.",
    group: "Support cases",
    type: "select",
    options: ["open", "waiting_customer"],
  },
  {
    key: "case_auto_archive_enabled",
    label: "Auto-archive idle cases",
    description:
      "When enabled, stale cases are moved out of the active view after the hours below.",
    group: "Support cases",
    type: "bool",
  },
  {
    key: "case_auto_archive_after_hours",
    label: "Archive after (hours)",
    description:
      "Age after which an idle case becomes eligible for archiving. Only used when auto-archive is enabled.",
    group: "Support cases",
    type: "int",
    min: 1,
    max: 720,
  },
];

function groupFields(fields: FieldSpec[]): Map<string, FieldSpec[]> {
  const groups = new Map<string, FieldSpec[]>();
  for (const f of fields) {
    if (!groups.has(f.group)) groups.set(f.group, []);
    groups.get(f.group)!.push(f);
  }
  return groups;
}

export default function AutomationSettingsPage() {
  const [data, setData] = useState<Settings | null>(null);
  const [draft, setDraft] = useState<Settings | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(
        "/api/automation/v1/automation-settings"
      );
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = (await res.json()) as Settings;
      setData(json);
      setDraft(json);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Unknown error"
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
  }, []);

  const dirty =
    data !== null &&
    draft !== null &&
    JSON.stringify(data) !== JSON.stringify(draft);

  const save = async () => {
    if (!draft) return;
    setSaving(true);
    try {
      const res = await fetch(
        "/api/automation/v1/automation-settings",
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(draft),
        }
      );
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(
          body?.detail?.message ??
            body?.detail ??
            `HTTP ${res.status}`
        );
      }
      const json = (await res.json()) as Settings;
      setData(json);
      setDraft(json);
      showToast.success(
        "Settings saved",
        "Changes take effect on the next backend restart."
      );
    } catch (err) {
      showToast.error(
        "Save failed",
        err instanceof Error ? err.message : "Unknown error"
      );
    } finally {
      setSaving(false);
    }
  };

  const reset = () => {
    if (data) setDraft(data);
  };

  if (loading) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-3xl space-y-3">
        <Skeleton className="h-6 w-48" />
        <Skeleton className="h-32 w-full" />
      </div>
    );
  }

  if (error) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-3xl">
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">
            Failed to load settings.
          </strong>
          <p className="text-muted-foreground mt-1">{error}</p>
          <Button
            size="sm"
            variant="outline"
            onClick={load}
            className="mt-2"
          >
            <RefreshCw size={12} className="mr-1.5" /> Retry
          </Button>
        </div>
      </div>
    );
  }

  if (!draft) return null;

  const groups = groupFields(FIELDS);

  return (
    <div className="container mx-auto px-4 py-8 max-w-3xl">
      <div className="mb-6">
        <h1 className="text-2xl font-bold flex items-center gap-2">
          <Settings2 className="text-primary" size={22} />
          Automation Settings
        </h1>
        <p className="text-muted-foreground text-sm mt-1">
          Tune the background workers for your deployment.
        </p>
      </div>

      <div className="mb-4 p-3 bg-amber-500/10 border border-amber-500/30 rounded-md flex items-start gap-2">
        <AlertTriangle
          size={16}
          className="text-amber-600 shrink-0 mt-0.5"
        />
        <div className="text-sm">
          <p className="font-medium text-amber-800 dark:text-amber-200">
            Restart required
          </p>
          <p className="text-amber-700/80 dark:text-amber-400/80 mt-0.5">
            Settings are saved to disk, but running workers keep
            their construction-time values. Restart the backend
            to apply.
          </p>
        </div>
      </div>

      {Array.from(groups.entries()).map(([group, fields]) => (
        <section
          key={group}
          className="mb-6 border border-border rounded-lg p-4 bg-card"
        >
          <h2 className="text-sm font-semibold mb-3">{group}</h2>
          <div className="space-y-4">
            {fields.map((f) => (
              <div key={f.key}>
                <label className="block text-sm font-medium mb-1">
                  {f.label}
                  {f.min !== undefined && f.max !== undefined && (
                    <span className="text-xs text-muted-foreground ml-2">
                      {f.min}–{f.max}
                    </span>
                  )}
                </label>
                {f.type === "select" && f.options ? (
                  <select
                    value={draft[f.key] as string}
                    onChange={(e) =>
                      setDraft({ ...draft, [f.key]: e.target.value })
                    }
                    className="w-full px-3 py-1.5 text-sm border border-border rounded-md bg-background"
                  >
                    {f.options.map((opt) => (
                      <option key={opt} value={opt}>
                        {opt}
                      </option>
                    ))}
                  </select>
                ) : f.type === "bool" ? (
                  <label className="inline-flex items-center gap-2 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={draft[f.key] as boolean}
                      onChange={(e) =>
                        setDraft({
                          ...draft,
                          [f.key]: e.target.checked,
                        })
                      }
                      className="h-4 w-4"
                    />
                    <span className="text-sm">
                      {draft[f.key] ? "Enabled" : "Disabled"}
                    </span>
                  </label>
                ) : (
                  <input
                    type="number"
                    min={f.min}
                    max={f.max}
                    step={
                      f.step ?? (f.type === "int" ? 1 : 0.1)
                    }
                    value={draft[f.key] as number}
                    onChange={(e) => {
                      const v = e.target.value;
                      const num =
                        f.type === "int"
                          ? parseInt(v || "0", 10)
                          : parseFloat(v || "0");
                      setDraft({ ...draft, [f.key]: num });
                    }}
                    className="w-full px-3 py-1.5 text-sm border border-border rounded-md bg-background"
                  />
                )}
                <p className="text-xs text-muted-foreground mt-1">
                  {f.description}
                </p>
              </div>
            ))}
          </div>
        </section>
      ))}

      <div className="flex items-center gap-2">
        <Button onClick={save} disabled={!dirty || saving}>
          <Save size={14} className="mr-1.5" />
          {saving ? "Saving…" : "Save changes"}
        </Button>
        <Button
          variant="outline"
          onClick={reset}
          disabled={!dirty || saving}
        >
          Reset
        </Button>
        <Button variant="ghost" onClick={load} disabled={saving}>
          <RefreshCw size={14} className="mr-1.5" /> Reload
        </Button>
        {dirty && (
          <Badge variant="neutral" className="border-amber-500 text-amber-700">
            unsaved changes
          </Badge>
        )}
      </div>
    </div>
  );
}

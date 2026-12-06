// frontend/src/app/projects/[projectId]/automation/settings/page.tsx

"use client";

/**
 * Project automation settings.
 *
 * This page is read-only for now: the backend does not yet expose
 * per-project automation settings (default model, default connection,
 * retention overrides). It surfaces the diagnostics an operator
 * needs on day one:
 *
 *   * The project's canonical id and name.
 *   * Backend service status (healthz + readyz with raw payloads).
 *   * Direct links to the two places where actual configuration
 *     lives: the global Models settings and this project's
 *     automations list.
 *
 * When the backend grows a `PUT /projects/{id}/automation/settings`
 * endpoint, replace the "Read-only" note with a real form. Do not
 * invent client-side settings storage — a fresh install would lose
 * them on the next reload.
 */

import Link from "next/link";
import { useParams } from "next/navigation";
import {
  Settings,
  ExternalLink,
  Cpu,
  AlertCircle,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { useProjectStore } from "@/stores/project-store";
import { ServiceStatus } from "@/features/automation/components/ServiceStatus";
import { formatDateTime, truncateId } from "@/features/automation/lib/format";

export default function ProjectAutomationSettingsPage() {
  const params = useParams();
  const projectId = params.projectId as string;

  const project = useProjectStore((s) => s.projectsById[projectId]);

  return (
    <div className="container mx-auto px-4 py-8 max-w-3xl">
      <div className="mb-6">
        <h1 className="text-2xl font-bold flex items-center gap-2">
          <Settings className="text-primary" size={22} />
          Automation settings
        </h1>
        <p className="text-muted-foreground text-sm mt-1">
          Project-scoped configuration and service health.
        </p>
      </div>

      {/* Read-only notice */}
      <div className="mb-4 p-3 border border-amber-500/30 bg-amber-500/5 rounded-md text-xs flex items-start gap-2">
        <AlertCircle size={13} className="text-amber-500 shrink-0 mt-0.5" />
        <div>
          <p className="font-medium text-amber-700 dark:text-amber-300">
            Read-only on this build
          </p>
          <p className="text-muted-foreground mt-0.5">
            Per-project automation settings are not yet configurable.
            The project&apos;s defaults inherit from the global{" "}
            <Link
              href="/settings/models"
              className="text-primary hover:underline"
            >
              Settings → Models
            </Link>{" "}
            page.
          </p>
        </div>
      </div>

      {/* Identity */}
      <section className="mb-6">
        <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider mb-2">
          Identity
        </h2>
        <div className="grid grid-cols-2 gap-2 text-sm">
          <Field label="Name" value={project?.name ?? "—"} />
          <Field
            label="Project ID"
            value={
              <span className="font-mono text-xs">
                {truncateId(projectId, 12)}
              </span>
            }
          />
          <Field
            label="Created"
            value={
              project?.created_at ? formatDateTime(project.created_at) : "—"
            }
          />
          <Field
            label="Workspace type"
            value={project?.workspace_type ?? "internal"}
          />
        </div>
      </section>

      {/* Service health */}
      <section className="mb-6">
        <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider mb-2">
          Service health
        </h2>
        <ServiceStatus verbose />
      </section>

      {/* Links */}
      <section>
        <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider mb-2">
          Configure elsewhere
        </h2>
        <div className="space-y-1.5">
          <Link
            href="/settings/models"
            className="flex items-center justify-between p-2.5 border border-border rounded-md bg-card hover:border-rb/40 transition-colors text-sm"
          >
            <span className="flex items-center gap-2">
              <Cpu size={13} className="text-muted-foreground" />
              Models &amp; providers
            </span>
            <ExternalLink size={12} className="text-muted-foreground" />
          </Link>
          <Link
            href={`/projects/${projectId}/automation`}
            className="flex items-center justify-between p-2.5 border border-border rounded-md bg-card hover:border-rb/40 transition-colors text-sm"
          >
            <span>Project automations</span>
            <ExternalLink size={12} className="text-muted-foreground" />
          </Link>
          <Link
            href="/automations/connections"
            className="flex items-center justify-between p-2.5 border border-border rounded-md bg-card hover:border-rb/40 transition-colors text-sm"
          >
            <span>Connections</span>
            <ExternalLink size={12} className="text-muted-foreground" />
          </Link>
        </div>
      </section>
    </div>
  );
}

function Field({
  label,
  value,
}: {
  label: string;
  value: React.ReactNode;
}) {
  return (
    <div className="border border-border rounded-md p-3 bg-card">
      <div className="text-xs text-muted-foreground mb-1">{label}</div>
      <div className="font-medium text-sm">{value}</div>
    </div>
  );
}

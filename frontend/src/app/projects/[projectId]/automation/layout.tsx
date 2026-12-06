// frontend/src/app/projects/[projectId]/automation/layout.tsx

"use client";

/**
 * Sub-shell for `/projects/[projectId]/automation/*`.
 *
 * Six project-scoped tabs plus three quick links:
 *
 *   Project tabs (scoped by project_id in the URL):
 *     Automations · Executions · Cases · Connections · Contacts · Settings
 *
 *   Quick links (jump to the equivalent GLOBAL view):
 *     Schedules · Approvals · Inbox
 *
 * The separation is deliberate and mirrors backend capabilities:
 * `list_runs`/`list_connections`/`list_contacts` accept a
 * `project_id` filter, but `list_schedules`/`list_approvals`/
 * `list_events` do not. Showing those three here would require N+1
 * queries (one per automation) and would break down on projects
 * with dozens of automations. The banner explains this to users.
 */

import React from "react";
import Link from "next/link";
import { useParams, usePathname } from "next/navigation";
import {
  Bot,
  Activity,
  LifeBuoy,
  Plug,
  Users,
  Settings as SettingsIcon,
  CalendarClock,
  ShieldCheck,
  Inbox,
} from "lucide-react";

import { ProjectScopeBanner } from "@/features/automation/components/ProjectScopeBanner";
import { useProjectStore } from "@/stores/project-store";

interface Tab {
  segment: string;
  label: string;
  icon: React.ComponentType<{ size?: number }>;
}

interface QuickLink {
  href: string;
  label: string;
  icon: React.ComponentType<{ size?: number }>;
}

const TABS: Tab[] = [
  { segment: "", label: "Automations", icon: Bot },
  { segment: "executions", label: "Executions", icon: Activity },
  { segment: "cases", label: "Cases", icon: LifeBuoy },
  { segment: "connections", label: "Connections", icon: Plug },
  { segment: "contacts", label: "Contacts", icon: Users },
  { segment: "settings", label: "Settings", icon: SettingsIcon },
];

const QUICK_LINKS: QuickLink[] = [
  { href: "/automations/schedules", label: "Schedules", icon: CalendarClock },
  { href: "/automations/approvals", label: "Approvals", icon: ShieldCheck },
  { href: "/automations/events", label: "Inbox", icon: Inbox },
];

export default function ProjectAutomationLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const params = useParams();
  const pathname = usePathname();
  const projectId = params.projectId as string;

  const projectName = useProjectStore((s) => s.projectsById[projectId]?.name);

  const base = `/projects/${projectId}/automation`;

  return (
    <div className="flex flex-col h-full">
      <ProjectScopeBanner projectName={projectName} />

      <nav className="border-b border-border bg-custom px-4 flex items-center gap-0.5 shrink-0 overflow-x-auto">
        {TABS.map(({ segment, label, icon: Icon }) => {
          const href = segment ? `${base}/${segment}` : base;
          const active = segment
            ? pathname === href || pathname.startsWith(`${href}/`)
            : pathname === href;
          return (
            <Link
              key={segment || "index"}
              href={href}
              className={`flex items-center gap-1.5 px-3 py-2 text-xs border-b-2 transition-colors whitespace-nowrap shrink-0 ${
                active
                  ? "border-primary text-foreground font-medium"
                  : "border-transparent text-muted-foreground hover:text-foreground"
              }`}
            >
              <Icon size={13} />
              <span>{label}</span>
            </Link>
          );
        })}

        {/* Visual separator between project tabs and global quick links */}
        <div className="mx-1.5 h-4 border-l border-border shrink-0" />

        {QUICK_LINKS.map(({ href, label, icon: Icon }) => (
          <Link
            key={href}
            href={href}
            className="flex items-center gap-1.5 px-2.5 py-2 text-xs text-muted-foreground/70 hover:text-foreground transition-colors whitespace-nowrap shrink-0"
            title={`${label} (global view)`}
          >
            <Icon size={11} />
            <span>{label}</span>
          </Link>
        ))}
      </nav>

      <div className="flex-1 overflow-auto min-h-0">{children}</div>
    </div>
  );
}

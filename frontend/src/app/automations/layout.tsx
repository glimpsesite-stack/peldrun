// frontend/src/app/automations/layout.tsx

"use client";

/**
 * Shared shell for every /automations/* route.
 *
 * Provides:
 *   * the left navigation rail (project-agnostic global nav),
 *   * a live service-health indicator at the bottom of the rail.
 *
 * The health indicator reuses `ServiceStatus` (which polls
 * `/healthz` and `/readyz` every 30 s via `useHealthz` / `useReadyz`)
 * but is collapsed by default — an expanded card would eat the rail's
 * small vertical budget. Hovering shows the detail tooltip.
 */

import React from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Bot,
  Activity,
  CalendarClock,
  ShieldCheck,
  Inbox,
  Plug,
  Package,
  Users,
 Settings,
} from "lucide-react";

import { ServiceStatus } from "@/features/automation/components/ServiceStatus";

interface NavItem {
  href: string;
  label: string;
  icon: React.ComponentType<{ size?: number }>;
  exact?: boolean;
}

const NAV: NavItem[] = [
  { href: "/automations", label: "Automations", icon: Bot, exact: true },
  { href: "/automations/executions", label: "Executions", icon: Activity },
  { href: "/automations/schedules", label: "Schedules", icon: CalendarClock },
  { href: "/automations/approvals", label: "Approvals", icon: ShieldCheck },
  { href: "/automations/events", label: "Inbox", icon: Inbox },
  { href: "/automations/connections", label: "Connections", icon: Plug },
  { href: "/automations/connectors", label: "Connectors", icon: Package },
  { href: "/automations/contacts", label: "Contacts", icon: Users },
  { href: "/automations/settings", label: "Settings", icon: Settings },
];

export default function AutomationsLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const pathname = usePathname();

  return (
    <div className="flex h-screen w-full bg-muted">
      <aside className="w-56 border-r border-border bg-custom flex flex-col shrink-0">
        <div className="p-4 border-b border-border">
          <h2 className="text-sm font-semibold">Automation</h2>
        </div>
        <nav className="flex-1 p-2 space-y-0.5 overflow-y-auto">
          {NAV.map(({ href, label, icon: Icon, exact }) => {
            const active = exact
              ? pathname === href
              : pathname === href || pathname.startsWith(`${href}/`);
            return (
              <Link
                key={href}
                href={href}
                className={`flex items-center gap-2 px-2.5 py-1.5 rounded-md text-sm transition-colors ${
                  active
                    ? "bg-card text-foreground font-medium"
                    : "text-muted-foreground hover:text-foreground hover:bg-muted"
                }`}
              >
                <Icon size={14} />
                <span>{label}</span>
              </Link>
            );
          })}
        </nav>
        <div className="p-2 border-t border-border">
          <ServiceStatus />
        </div>
      </aside>
      <main className="flex-1 overflow-auto min-w-0">{children}</main>
    </div>
  );
}

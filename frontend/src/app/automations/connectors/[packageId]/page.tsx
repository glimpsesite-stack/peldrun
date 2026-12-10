// frontend/src/app/automations/connectors/[packageId]/page.tsx

"use client";

/**
 * Connector package detail page.
 *
 * Read-only view of one installed package: identity, version,
 * status, manifest summary (`ConnectorManifestCard`), and quick
 * actions (create a connection, jump to existing connections).
 *
 * The backend does not expose a delete route for connector
 * packages on this build, so the page offers no uninstall button —
 * uninstalling goes through the operator's package tooling, not
 * the UI.
 */

import { useParams } from "next/navigation";
import Link from "next/link";
import {
  ArrowLeft,
  Package,
  CheckCircle2,
  Plug,
  Plus,
  Hash,
  FileCode2,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { useConnectorPackage } from "@/features/automation/api/hooks";
import { ConnectorManifestCard } from "@/features/automation/components/ConnectorManifestCard";
import { getNodeIcon } from "@/features/automation/editor/registry/node-icons";

export default function ConnectorPackageDetailPage() {
  const params = useParams();
  const packageId = params.packageId as string;

  const { data: pkg, isLoading, error, refetch } = useConnectorPackage(packageId);

  if (isLoading) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-3xl space-y-3">
        <Skeleton className="h-6 w-40" />
        <Skeleton className="h-20 w-full" />
        <Skeleton className="h-40 w-full" />
      </div>
    );
  }

  if (error || !pkg) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-3xl">
        <Link
          href="/automations/connectors"
          className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
        >
          <ArrowLeft size={12} /> Back to connectors
        </Link>
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">
            Failed to load package.
          </strong>
          <p className="text-muted-foreground mt-1">
            {error instanceof Error ? error.message : "Not found"}
          </p>
          <Button
            size="sm"
            variant="outline"
            onClick={() => refetch()}
            className="mt-2"
          >
            Retry
          </Button>
        </div>
      </div>
    );
  }

  return (
    <div className="container mx-auto px-4 py-8 max-w-3xl">
      <Link
        href="/automations/connectors"
        className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
      >
        <ArrowLeft size={12} /> Back to connectors
      </Link>

      <div className="flex items-start justify-between gap-3 mb-6 flex-wrap">
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 mb-1 flex-wrap">
            {/* Dynamically resolve icon from package_key (e.g. "telegram") */}
            {(() => {
              const iconName = pkg.package_key.split(".").pop() || "package";
              const Icon = getNodeIcon(undefined, iconName);
              return <Icon size={20} className="text-primary shrink-0" />;
            })()}
            <h1 className="text-2xl font-bold truncate">{pkg.name}</h1>
            <Badge variant={pkg.status === "active" ? "success" : "neutral"}>
              {pkg.status}
            </Badge>
            {pkg.status === "active" && (
              <CheckCircle2 size={14} className="text-emerald-500" />
            )}
          </div>
          <p className="text-sm text-muted-foreground font-mono">
            {pkg.package_key}@{pkg.version}
          </p>
        </div>
        <div className="flex items-center gap-1 shrink-0">
          <Link href="/automations/connections">
            <Button variant="outline" size="sm" className="gap-1.5">
              <Plug size={12} /> Connections
            </Button>
          </Link>
          <Link href="/automations/connections">
            <Button size="sm" className="gap-1.5">
              <Plus size={12} /> New connection
            </Button>
          </Link>
        </div>
      </div>

      <div className="grid grid-cols-2 gap-3 mb-6 text-sm">
        <InfoCard
          icon={<Hash size={13} />}
          label="Package ID"
          value={
            <span className="font-mono text-xs break-all">
              {pkg.package_id}
            </span>
          }
        />
        <InfoCard
          icon={<FileCode2 size={13} />}
          label="Source"
          value={
            <span className="font-mono text-xs">
              {pkg.source}
              {pkg.source_hash && (
                <span className="text-muted-foreground">
                  {" "}
                  · {pkg.source_hash.slice(0, 8)}…
                </span>
              )}
            </span>
          }
        />
      </div>

      {pkg.approved_permissions &&
        Object.keys(pkg.approved_permissions).length > 0 && (
          <div className="mb-6 border border-border rounded-lg p-3 bg-card">
            <h3 className="text-xs font-semibold text-muted-foreground uppercase tracking-wider mb-2">
              Approved permissions
            </h3>
            <ul className="text-xs space-y-1">
              {Object.entries(pkg.approved_permissions).map(([k, v]) => (
                <li key={k} className="flex items-center justify-between">
                  <span className="font-mono">{k}</span>
                  <span className={v ? "text-emerald-600" : "text-muted-foreground"}>
                    {v ? "granted" : "not granted"}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}

      <section>
        <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider mb-2">
          Manifest
        </h2>
        <ConnectorManifestCard manifest={pkg.manifest} />
      </section>
    </div>
  );
}

function InfoCard({
  icon,
  label,
  value,
}: {
  icon: React.ReactNode;
  label: string;
  value: React.ReactNode;
}) {
  return (
    <div className="border border-border rounded-md p-3 bg-card">
      <div className="flex items-center gap-1.5 text-xs text-muted-foreground mb-1">
        {icon}
        <span>{label}</span>
      </div>
      <div className="text-sm">{value}</div>
    </div>
  );
}

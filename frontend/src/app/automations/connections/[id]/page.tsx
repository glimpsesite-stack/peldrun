// frontend/src/app/automations/connections/[id]/page.tsx

"use client";

/**
 * Connection detail page.
 *
 * Layout:
 *   1. Header: name, status, health, actions (Test / Start / Stop / Grant).
 *   2. Recent inbound events (inline — proves the connection works).
 *   3. Configuration (read-only JSON, editable via ConnectionForm when
 *      the backend gains `PATCH /connections`).
 *   4. Secrets (managed per-key via ConnectionSecretsPanel).
 *
 * Health refreshes automatically (30s) so a "Test" click or a
 * successful message exchange updates the badge without a manual
 * reload.
 *
 * Config edit is disabled with a tooltip explaining why — the
 * backend does not expose PATCH /connections on this build.
 */

import { useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import {
  ArrowLeft,
  Plug,
  Play,
  Square,
  Beaker,
  ShieldCheck,
  ChevronDown,
  ChevronUp,
  Lock,
  Activity,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { showToast } from "@/components/ui/ToastNotification";
import {
  useConnection,
  useConnectorPackage,
  useTestConnection,
  useStartConnection,
  useStopConnection,
  useGrantPermissions,
} from "@/features/automation/api/hooks";
import { ConnectionSecretsPanel } from "@/features/automation/components/ConnectionSecretsPanel";
import { ConnectionEventsSummary } from "@/features/automation/components/ConnectionEventsSummary";
import { MaxCertificateBanner } from "@/features/automation/components/MaxCertificateBanner";
import {
  formatDateTime,
  formatRelativeTime,
} from "@/features/automation/lib/format";
import { getNodeIcon } from "@/features/automation/editor/registry/node-icons";

export default function ConnectionDetailPage() {
  const params = useParams();
  const connectionId = params.id as string;

  // Refetch every 30 s so `health` / `last_tested_at` reflect the
  // latest Test or automatic poller interaction.
  const { data: conn, isLoading, error, refetch } = useConnection(connectionId, {
    refetchInterval: 30_000,
  });
  const { data: pkg } = useConnectorPackage(conn?.package_id);

  // Resolve icon from package_key (e.g. "telegram")
  const iconName = pkg?.package_key
    ? pkg.package_key.split(".").pop() || "package"
    : undefined;
  const Icon = getNodeIcon(undefined, iconName);

  const test = useTestConnection();
  const start = useStartConnection();
  const stop = useStopConnection();
  const grant = useGrantPermissions();

  const [showTestResult, setShowTestResult] = useState(false);

  if (isLoading) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-3xl space-y-3">
        <Skeleton className="h-6 w-40" />
        <Skeleton className="h-40 w-full" />
      </div>
    );
  }

  if (error || !conn) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-3xl">
        <Link
          href="/automations/connections"
          className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
        >
          <ArrowLeft size={12} /> Back to connections
        </Link>
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">
            Failed to load connection.
          </strong>
          <p className="text-muted-foreground mt-1">
            {error instanceof Error ? error.message : "Not found"}
          </p>
        </div>
      </div>
    );
  }

  const handleTest = async () => {
    try {
      const r = await test.mutateAsync({ id: connectionId });
      setShowTestResult(true);
      if (r.ok) {
        showToast.success("Connection OK");
      } else {
        showToast.error(
          "Connection failed",
          r.error_message ?? "Unknown error",
        );
      }
      // Force a refetch so health / last_tested_at update now.
      await refetch();
    } catch (err) {
      showToast.error(
        "Test failed",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleStart = async () => {
    try {
      const r = await start.mutateAsync(connectionId);
      showToast.success(
        r.already_running ? "Already running" : "Started",
        r.package_key,
      );
      await refetch();
    } catch (err) {
      showToast.error(
        "Failed to start",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleStop = async () => {
    try {
      const r = await stop.mutateAsync(connectionId);
      showToast.success(
        r.was_running ? "Stopped" : "Was not running",
        r.package_key,
      );
      await refetch();
    } catch (err) {
      showToast.error(
        "Failed to stop",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const handleGrant = async () => {
    try {
      await grant.mutateAsync({
        id: connectionId,
        body: { network: true, filesystem: false },
      });
      showToast.success("Permissions granted", connectionId.slice(0, 8));
    } catch (err) {
      showToast.error(
        "Failed",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  const busy =
    test.isPending ||
    start.isPending ||
    stop.isPending ||
    grant.isPending;

  const healthVariant =
    conn.health === "healthy"
      ? "success"
      : conn.health === "degraded"
        ? "warning"
        : conn.health === "unhealthy"
          ? "danger"
          : "neutral";

  return (
    <div className="container mx-auto px-4 py-8 max-w-3xl">
      <Link
        href="/automations/connections"
        className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
      >
        <ArrowLeft size={12} /> Back to connections
      </Link>

      {/* Header */}
      <div className="flex items-start justify-between gap-3 mb-6 flex-wrap">
        <div>
          <h1 className="text-xl font-bold flex items-center gap-2">
            <Icon className="text-primary" size={20} />
            {conn.name}
            <Badge variant={conn.status === "active" ? "success" : "neutral"}>
              {conn.status}
            </Badge>
            <Badge variant={healthVariant}>{conn.health}</Badge>
          </h1>
          <p className="text-xs text-muted-foreground font-mono mt-1">
            id: {conn.connection_id}
          </p>
        </div>
        <div className="flex items-center gap-1 flex-wrap">
          <Button
            size="sm"
            variant="outline"
            onClick={handleTest}
            disabled={busy}
            className="gap-1.5"
          >
            <Beaker size={12} /> Test
          </Button>
          <Button
            size="sm"
            variant="outline"
            onClick={handleStart}
            disabled={busy}
            className="gap-1.5"
          >
            <Play size={12} /> Start
          </Button>
          <Button
            size="sm"
            variant="outline"
            onClick={handleStop}
            disabled={busy}
            className="gap-1.5"
          >
            <Square size={12} /> Stop
          </Button>
          <Button
            size="sm"
            variant="ghost"
            onClick={handleGrant}
            disabled={busy}
            className="gap-1.5"
          >
            <ShieldCheck size={12} /> Grant perms
          </Button>
        </div>
      </div>

      {pkg?.package_key === "max" && (
        <div className="mb-6">
          <MaxCertificateBanner />
        </div>
      )}

      {/* Status cards */}
      <div className="grid grid-cols-3 gap-3 mb-6 text-sm">
        <InfoCard
          label="Health"
          value={
            <Badge variant={healthVariant} className="text-xs">
              {conn.health}
            </Badge>
          }
        />
        <InfoCard
          label="Last tested"
          value={
            <span title={formatDateTime(conn.last_tested_at)}>
              {conn.last_tested_at
                ? formatRelativeTime(conn.last_tested_at)
                : "Never"}
            </span>
          }
        />
        <InfoCard
          label="Revision"
          value={<span className="font-mono">{conn.revision}</span>}
        />
      </div>

      {showTestResult && conn.last_tested_result && (
        <div className="mb-6 border border-border rounded-md bg-card">
          <button
            type="button"
            onClick={() => setShowTestResult((v) => !v)}
            className="w-full flex items-center justify-between px-3 py-2 text-xs font-medium"
          >
            <span>Last test result</span>
            {showTestResult ? (
              <ChevronUp size={12} />
            ) : (
              <ChevronDown size={12} />
            )}
          </button>
          {showTestResult && (
            <pre className="px-3 pb-3 text-[10px] overflow-x-auto">
              {JSON.stringify(conn.last_tested_result, null, 2)}
            </pre>
          )}
        </div>
      )}

      {/* Recent events */}
      <div className="mb-6">
        <ConnectionEventsSummary connectionId={connectionId} limit={5} />
      </div>

      {/* Config (read-only) */}
      <section className="mb-6 border border-border rounded-lg p-4">
        <div className="flex items-center justify-between mb-2">
          <h2 className="text-sm font-semibold">Configuration</h2>
          <span
            className="text-[10px] text-muted-foreground italic"
            title="The backend does not expose PATCH /connections on this build."
          >
            Read-only (edit not supported yet)
          </span>
        </div>
        <pre className="p-2 bg-muted/30 border border-border rounded text-xs overflow-x-auto max-h-60">
          {JSON.stringify(conn.config ?? {}, null, 2)}
        </pre>
      </section>

      {/* Secrets */}
      <ConnectionSecretsPanel
        connectionId={connectionId}
        manifest={pkg?.manifest}
      />
    </div>
  );
}

function InfoCard({
  label,
  value,
}: {
  label: string;
  value: React.ReactNode;
}) {
  return (
    <div className="border border-border rounded-md p-3">
      <div className="text-xs text-muted-foreground mb-1">{label}</div>
      <div className="font-medium">{value}</div>
    </div>
  );
}

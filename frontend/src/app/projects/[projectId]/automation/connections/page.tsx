// frontend/src/app/projects/[projectId]/automation/connections/page.tsx

"use client";

/**
 * Project-scoped connections.
 *
 * Lists connection rows where `scope_type = "project"` AND
 * `project_id = <current>`. Global connections (which every
 * automation in the project can still use as `connection_id`) are
 * managed from `/automations/connections` and never appear here.
 *
 * Creating a new connection from this page forces
 * `scope_type = "project"` and pre-fills `project_id` — the two
 * fields the backend treats as immutable after creation.
 */

import { useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import {
  Plug,
  ChevronRight,
  Plus,
  Globe,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { showToast } from "@/components/ui/ToastNotification";
import {
  useConnections,
  useConnectorPackages,
  useCreateConnection,
} from "@/features/automation/api/hooks";
import { getNodeIcon } from "@/features/automation/editor/registry/node-icons";

export default function ProjectConnectionsPage() {
  const params = useParams();
  const projectId = params.projectId as string;

  const [showCreate, setShowCreate] = useState(false);
  const [name, setName] = useState("");
  const [packageId, setPackageId] = useState("");

  const { data, isLoading, error, refetch } = useConnections({
    scope_type: "project",
    project_id: projectId,
    status: "all",
  });
  const { data: packagesData } = useConnectorPackages({ status: "active" });
  const createMutation = useCreateConnection();

  const connections = data?.items ?? [];
  const packages = packagesData?.items ?? [];

  const handleCreate = async () => {
    if (!name.trim() || !packageId) {
      showToast.warning("Missing fields", "Name and package are required.");
      return;
    }
    try {
      await createMutation.mutateAsync({
        name: name.trim(),
        package_id: packageId,
        scope_type: "project",
        project_id: projectId,
        config: {},
      });
      showToast.success("Connection created", name);
      setShowCreate(false);
      setName("");
      setPackageId("");
      refetch();
    } catch (err) {
      showToast.error(
        "Failed to create",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  return (
    <div className="container mx-auto px-4 py-6 max-w-5xl">
      <div className="flex items-center justify-between mb-6 flex-wrap gap-2">
        <div>
          <h1 className="text-xl font-bold flex items-center gap-2">
            <Plug className="text-primary" size={20} />
            Connections
          </h1>
          <p className="text-muted-foreground text-sm mt-1">
            Connections defined for this project. Global connections
            stay available for any automation here.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Link href="/automations/connections">
            <Button variant="ghost" size="sm" className="gap-1.5">
              <Globe size={12} />
              Global connections
            </Button>
          </Link>
          <Button
            onClick={() => setShowCreate(!showCreate)}
            disabled={packages.length === 0}
            className="gap-2"
            title={
              packages.length === 0
                ? "Install a connector package first"
                : "Create a project connection"
            }
          >
            <Plus size={14} /> New connection
          </Button>
        </div>
      </div>

      {showCreate && (
        <div className="border border-border rounded-lg p-4 mb-4 bg-card space-y-3">
          <h2 className="text-sm font-semibold">New project connection</h2>
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-xs font-medium mb-1">Name *</label>
              <input
                type="text"
                value={name}
                onChange={(e) => setName(e.target.value)}
                className="w-full px-2 py-1.5 bg-background border border-border rounded-md text-sm"
              />
            </div>
            <div>
              <label className="block text-xs font-medium mb-1">
                Package *
              </label>
              <select
                value={packageId}
                onChange={(e) => setPackageId(e.target.value)}
                className="w-full px-2 py-1.5 bg-background border border-border rounded-md text-sm"
              >
                <option value="">— select package —</option>
                {packages.map((p) => (
                  <option key={p.package_id} value={p.package_id}>
                    {p.name} ({p.package_key})
                  </option>
                ))}
              </select>
            </div>
          </div>
          <div className="flex items-center gap-2 pt-2 border-t border-border">
            <Button
              size="sm"
              onClick={handleCreate}
              disabled={createMutation.isPending}
            >
              {createMutation.isPending ? "Creating…" : "Create"}
            </Button>
            <Button
              size="sm"
              variant="outline"
              onClick={() => setShowCreate(false)}
            >
              Cancel
            </Button>
          </div>
        </div>
      )}

      {isLoading && (
        <div className="space-y-2">
          {Array.from({ length: 3 }).map((_, i) => (
            <Skeleton key={i} className="h-20 w-full" />
          ))}
        </div>
      )}

      {error && (
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">
            Failed to load connections.
          </strong>
          <p className="text-muted-foreground mt-1">
            {error instanceof Error ? error.message : "Unknown error"}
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
      )}

      {!isLoading && !error && connections.length === 0 && (
        <div className="text-center py-16 bg-muted/30 border border-border rounded-lg">
          <Plug
            size={40}
            className="mx-auto text-muted-foreground mb-3 opacity-50"
          />
          <h3 className="text-lg font-semibold mb-1">
            No project connections
          </h3>
          <p className="text-sm text-muted-foreground mb-4 max-w-md mx-auto">
            {packages.length === 0
              ? "Install a connector package from /automations/connectors first."
              : "Create one, or use an existing global connection from the Automations menu."}
          </p>
          {packages.length > 0 && (
            <Button onClick={() => setShowCreate(true)} className="gap-2">
              <Plus size={14} /> Create first project connection
            </Button>
          )}
        </div>
      )}

      {!isLoading && !error && connections.length > 0 && (
        <div className="space-y-2">
          {connections.map((c) => {
            // Resolve the package icon dynamically
            const pkg = packages.find((p) => p.package_id === c.package_id);
            const iconName = pkg
              ? pkg.package_key.split(".").pop() || "package"
              : "package";
            const Icon = getNodeIcon(undefined, iconName);

            return (
              <div
                key={c.connection_id}
                className="border border-border rounded-lg p-3 bg-card hover:border-rb/40 transition-colors"
              >
                <div className="flex items-center gap-3">
                  {/* Dynamic Icon Container */}
                  <div className="shrink-0 flex items-center justify-center w-9 h-9 rounded-lg bg-muted/50 border border-border">
                    <Icon size={18} className="text-foreground" />
                  </div>

                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2 mb-1 flex-wrap">
                      <span className="font-semibold text-sm">{c.name}</span>
                    <Badge
                      variant={c.status === "active" ? "success" : "neutral"}
                    >
                      {c.status}
                    </Badge>
                    <Badge
                      variant={
                        c.health === "healthy"
                          ? "success"
                          : c.health === "degraded"
                            ? "warning"
                            : "neutral"
                      }
                    >
                      {c.health}
                    </Badge>
                  </div>
                  <div className="text-xs text-muted-foreground font-mono">
                    id: {c.connection_id.slice(0, 12)}…
                  </div>
                </div>
                  <Link
                    href={`/automations/connections/${c.connection_id}`}
                    className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
                  >
                    Details <ChevronRight size={12} />
                  </Link>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

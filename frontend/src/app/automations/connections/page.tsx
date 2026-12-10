// frontend/src/app/automations/connections/page.tsx

"use client";

/**
 * Connections list + guided create flow.
 *
 * Creation is a two-stage form:
 *
 *   Stage 1 — Basics: name, package, scope.
 *   Stage 2 — Configuration: rendered dynamically from the selected
 *             package's manifest (auth + config fields).
 *
 * Secrets are NOT submitted inline with the connection. The backend
 * requires `POST /connections/{id}/secrets/{key}` per secret, and
 * that route needs the connection_id — so secrets are posted
 * immediately after the connection is created, in the same handler.
 * If any single secret fails, the connection still exists (its
 * config is valid); the page reports the failure as a warning and
 * the user can retry the missing secrets from the detail page.
 */

import { useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import {
  Plug,
  ChevronRight,
  Plus,
  Globe,
  FolderKanban,
  ArrowLeft,
  Loader2,
  Play,
  Square,
  Beaker,
  Trash2,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { showToast } from "@/components/ui/ToastNotification";
import {
  useConnection,
  useConnections,
  useConnectorPackage,
  useConnectorPackages,
  useCreateConnection,
  useSetConnectionSecret,
  useStartConnection,
  useStopConnection,
  useTestConnection,
  useDeleteConnection,
} from "@/features/automation/api/hooks";
import { useProjectOptions } from "@/features/automation/lib/use-project-options";
import { ConnectionForm } from "@/features/automation/components/ConnectionForm";
import type { ConnectionListQuery } from "@/features/automation/api/client";
import { getNodeIcon } from "@/features/automation/editor/registry/node-icons";

type StatusFilter = ConnectionListQuery["status"];
type Stage = "basics" | "config";

export default function ConnectionsPage() {
  const router = useRouter();

  const [status, setStatus] = useState<StatusFilter>("active");
  const [showCreate, setShowCreate] = useState(false);
  const [stage, setStage] = useState<Stage>("basics");

  // Stage 1 state
  const [name, setName] = useState("");
  const [packageId, setPackageId] = useState("");
  const [scopeType, setScopeType] = useState<"global" | "project">("global");
  const [projectId, setProjectId] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);

  const { data, isLoading, error, refetch } = useConnections({ status });
  const { data: packagesData } = useConnectorPackages({ status: "active" });
  const { data: selectedPackage, isLoading: loadingPackage } =
    useConnectorPackage(packageId || undefined);
  const createMutation = useCreateConnection();
  const setSecretMutation = useSetConnectionSecret();
  const startMutation = useStartConnection();
  const stopMutation = useStopConnection();
  const testMutation = useTestConnection();
  const deleteMutation = useDeleteConnection();
  const projects = useProjectOptions();

  const connections = data?.items ?? [];
  const packages = packagesData?.items ?? [];

  const canAdvance =
    name.trim().length > 0 &&
    packageId.length > 0 &&
    (scopeType === "global" || Boolean(projectId));

  const handleCreate = async (
    config: Record<string, unknown>,
    secrets: Record<string, string>,
  ) => {
    setCreating(true);
    try {
      const created = await createMutation.mutateAsync({
        name: name.trim(),
        package_id: packageId,
        scope_type: scopeType,
        project_id: scopeType === "project" ? projectId : null,
        config,
      });

      // Set secrets sequentially. A single failure must not lose the
      // already-created connection — we report it and route to the
      // detail page where the user can retry.
      const failures: string[] = [];
      for (const [key, value] of Object.entries(secrets)) {
        try {
          await setSecretMutation.mutateAsync({
            id: created.connection_id,
            secretKey: key,
            body: { plaintext: value },
          });
        } catch (err) {
          failures.push(
            `${key}: ${err instanceof Error ? err.message : "Unknown"}`,
          );
        }
      }

      if (failures.length > 0) {
        showToast.warning(
          "Connection created; some secrets failed",
          `${failures.length} secret(s) not set — retry from the detail page.`,
        );
      } else {
        showToast.success("Connection created", created.name);
      }

      // Reset + navigate
      setShowCreate(false);
      setStage("basics");
      setName("");
      setPackageId("");
      setScopeType("global");
      setProjectId(null);
      router.push(`/automations/connections/${created.connection_id}`);
    } catch (err) {
      showToast.error(
        "Failed to create connection",
        err instanceof Error ? err.message : "Unknown error",
      );
    } finally {
      setCreating(false);
    }
  };

  const handleCardStart = (
    id: string,
    e: React.MouseEvent,
  ) => {
    e.preventDefault();
    e.stopPropagation();
    startMutation.mutate(id, {
      onSuccess: () =>
        showToast.success("Connection started"),
      onError: (err) =>
        showToast.error(
          "Failed to start",
          err instanceof Error ? err.message : "Unknown error",
        ),
    });
  };

  const handleCardStop = (
    id: string,
    e: React.MouseEvent,
  ) => {
    e.preventDefault();
    e.stopPropagation();
    stopMutation.mutate(id, {
      onSuccess: () =>
        showToast.success("Connection stopped"),
      onError: (err) =>
        showToast.error(
          "Failed to stop",
          err instanceof Error ? err.message : "Unknown error",
        ),
    });
  };

  const handleCardTest = (
    id: string,
    e: React.MouseEvent,
  ) => {
    e.preventDefault();
    e.stopPropagation();
    testMutation.mutate(
      { id },
      {
        onSuccess: (r) =>
          r.ok
            ? showToast.success("Connection OK")
            : showToast.error(
                "Connection failed",
                r.error_message ?? "Unknown error",
              ),
        onError: (err) =>
          showToast.error(
            "Test failed",
            err instanceof Error ? err.message : "Unknown error",
          ),
      },
    );
  };

  const handleCardDelete = (
    id: string,
    revision: number,
    e: React.MouseEvent,
  ) => {
    e.preventDefault();
    e.stopPropagation();
    if (
      !window.confirm(
        "Delete this connection? This will stop the connector and remove it from the list. This cannot be undone."
      )
    ) {
      return;
    }
    deleteMutation.mutate(
      { id, expectedRevision: revision },
      {
        onSuccess: () =>
          showToast.success("Connection deleted"),
        onError: (err) =>
          showToast.error(
            "Failed to delete",
            err instanceof Error ? err.message : "Unknown error",
          ),
      },
    );
  };

  const packageSummary = useMemo(() => {
    if (!selectedPackage) return null;
    const manifest = selectedPackage.manifest as
      | Record<string, unknown>
      | undefined;
    const fieldsCount =
      manifest && typeof manifest === "object"
        ? countManifestFields(manifest)
        : 0;
    return { fieldsCount };
  }, [selectedPackage]);

  return (
    <div className="container mx-auto px-4 py-8 max-w-5xl">
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-2xl font-bold flex items-center gap-2">
            <Plug className="text-primary" size={22} />
            Connections
          </h1>
          <p className="text-muted-foreground text-sm mt-1">
            Configured connector instances (Telegram, email, webhook…).
          </p>
        </div>
        <Button
          onClick={() => {
            setShowCreate((v) => !v);
            setStage("basics");
          }}
          className="gap-2"
          disabled={packages.length === 0}
          title={
            packages.length === 0
              ? "Install a connector package first"
              : "Create a new connection"
          }
        >
          <Plus size={16} /> New connection
        </Button>
      </div>

      {showCreate && (
        <div className="border border-border rounded-lg p-4 mb-4 bg-card">
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-sm font-semibold">
              {stage === "basics" ? "Step 1 of 2 — Basics" : "Step 2 of 2 — Configuration"}
            </h2>
            {stage === "config" && (
              <Button
                size="sm"
                variant="ghost"
                onClick={() => setStage("basics")}
                className="gap-1.5"
              >
                <ArrowLeft size={12} /> Back
              </Button>
            )}
          </div>

          {stage === "basics" && (
            <div className="space-y-3">
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs font-medium mb-1">
                    Name *
                  </label>
                  <input
                    type="text"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="e.g. Support Bot"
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

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs font-medium mb-1">
                    Scope
                  </label>
                  <select
                    value={scopeType}
                    onChange={(e) =>
                      setScopeType(e.target.value as "global" | "project")
                    }
                    className="w-full px-2 py-1.5 bg-background border border-border rounded-md text-sm"
                  >
                    <option value="global">Global</option>
                    <option value="project">Project</option>
                  </select>
                </div>
                {scopeType === "project" && (
                  <div>
                    <label className="block text-xs font-medium mb-1">
                      Project
                    </label>
                    <select
                      value={projectId ?? ""}
                      onChange={(e) => setProjectId(e.target.value || null)}
                      className="w-full px-2 py-1.5 bg-background border border-border rounded-md text-sm"
                    >
                      <option value="">— select project —</option>
                      {projects.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.name}
                        </option>
                      ))}
                    </select>
                  </div>
                )}
              </div>

              {loadingPackage && (
                <div className="text-xs text-muted-foreground flex items-center gap-1.5">
                  <Loader2 size={11} className="animate-spin" />
                  Loading package manifest…
                </div>
              )}

              {packageSummary && (
                <p className="text-xs text-muted-foreground">
                  This package declares{" "}
                  <strong>{packageSummary.fieldsCount}</strong> configuration
                  field{packageSummary.fieldsCount === 1 ? "" : "s"}.
                  You will fill them in the next step.
                </p>
              )}

              <div className="flex items-center gap-2 pt-2 border-t border-border">
                <Button
                  size="sm"
                  onClick={() => setStage("config")}
                  disabled={!canAdvance || loadingPackage}
                >
                  Continue
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    setShowCreate(false);
                    setStage("basics");
                  }}
                >
                  Cancel
                </Button>
              </div>
            </div>
          )}

          {stage === "config" && (
            <ConnectionForm
              key={`${packageId}-form`}
              manifest={selectedPackage?.manifest}
              packageKey={selectedPackage?.package_key}
              submitting={creating}
              submitLabel="Create connection"
              onSubmit={handleCreate}
              onCancel={() => {
                setShowCreate(false);
                setStage("basics");
              }}
            />
          )}
        </div>
      )}

      <div className="flex items-center gap-2 mb-4">
        <select
          value={status}
          onChange={(e) => setStatus(e.target.value as StatusFilter)}
          className="h-8 px-2 bg-background border border-border rounded-md text-sm"
        >
          <option value="active">Active</option>
          <option value="disabled">Disabled</option>
          <option value="all">All</option>
        </select>
        <div className="ml-auto text-xs text-muted-foreground">
          {connections.length} connection{connections.length === 1 ? "" : "s"}
        </div>
      </div>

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
          <h3 className="text-lg font-semibold mb-1">No connections yet</h3>
          <p className="text-sm text-muted-foreground mb-4 max-w-md mx-auto">
            {packages.length === 0
              ? "Install a connector package first, then create a connection."
              : "Create a connection to start receiving events."}
          </p>
          {packages.length > 0 && (
            <Button onClick={() => setShowCreate(true)} className="gap-2">
              <Plus size={16} /> Create first connection
            </Button>
          )}
        </div>
      )}

      {!isLoading && !error && connections.length > 0 && (
        <div className="space-y-2">
          {connections.map((c) => {
            const isRunning =
              (c as unknown as { is_running?: boolean })
                .is_running === true;
            const isActive = c.status === "active";

            // Find the package key to resolve the icon
            const pkg = packages.find((p) => p.package_id === c.package_id);
            const iconName = pkg ? pkg.package_key.split(".").pop() || "package" : "package";
            const Icon = getNodeIcon(undefined, iconName);

            return (
              <div
                key={c.connection_id}
                className="border border-card rounded-sm bg-card hover:border-rb/40 transition-colors shadow-sm"
              >
                <Link
                  href={`/automations/connections/${c.connection_id}`}
                  className="block p-3"
                >
                  <div className="flex items-center gap-3">
                    <div className="flex-1 min-w-0">
                      <div className="flex items-center gap-2 mb-1 flex-wrap">
                        <Icon size={16} className="text-muted-foreground shrink-0" />
                        <span className="font-semibold text-sm">
                          {c.name}
                        </span>
                        {isRunning ? (
                          <Badge variant="success">Running</Badge>
                        ) : isActive ? (
                          <Badge variant="warning">Stopped</Badge>
                        ) : (
                          <Badge variant="neutral">Disabled</Badge>
                        )}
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
                        <span className="text-xs text-muted-foreground flex items-center gap-1">
                          {c.scope_type === "project" ? (
                            <FolderKanban size={10} />
                          ) : (
                            <Globe size={10} />
                          )}
                          {c.scope_type}
                        </span>
                      </div>
                      <div className="text-xs text-muted-foreground font-mono">
                        id: {c.connection_id.slice(0, 12)}…
                      </div>
                    </div>
                  </div>
                </Link>

                {/* Card-level controls — live OUTSIDE the Link so
                    clicks don't navigate. Buttons use
                    stopPropagation as a belt-and-braces guard. */}
                <div className="flex items-center gap-1 px-3 pb-2">
                  {isRunning ? (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={(e) =>
                        handleCardStop(c.connection_id, e)
                      }
                      disabled={stopMutation.isPending}
                      className="gap-1.5"
                    >
                      <Square size={11} /> Stop
                    </Button>
                  ) : (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={(e) =>
                        handleCardStart(c.connection_id, e)
                      }
                      disabled={
                        !isActive || startMutation.isPending
                      }
                      title={
                        !isActive
                          ? "Enable this connection first"
                          : "Start the connector process"
                      }
                      className="gap-1.5"
                    >
                      <Play size={11} /> Start
                    </Button>
                  )}
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={(e) =>
                      handleCardTest(c.connection_id, e)
                    }
                    disabled={testMutation.isPending}
                    className="gap-1.5"
                  >
                    <Beaker size={11} /> Test
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={(e) =>
                      handleCardDelete(
                        c.connection_id,
                        c.revision,
                        e,
                      )
                    }
                    disabled={deleteMutation.isPending}
                    className="gap-1.5 ml-auto text-muted-foreground hover:text-destructive hover:bg-destructive/10"
                    title="Delete this connection"
                  >
                    <Trash2 size={11} /> Delete
                  </Button>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

function countManifestFields(manifest: Record<string, unknown>): number {
  const candidates = [
    (manifest.auth as Record<string, unknown> | undefined)?.fields,
    (manifest.config as Record<string, unknown> | undefined)?.fields,
    manifest.fields,
  ];
  for (const candidate of candidates) {
    if (Array.isArray(candidate)) return candidate.length;
    if (candidate && typeof candidate === "object") {
      return Object.keys(candidate).length;
    }
  }
  return 0;
}


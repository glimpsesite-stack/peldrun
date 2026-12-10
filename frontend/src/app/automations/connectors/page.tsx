// frontend/src/app/automations/connectors/page.tsx

"use client";

/**
 * Connector store.
 *
 * Lists installed connector packages. Each card is a clickable link
 * to the package's detail page (`ConnectorManifestCard` +
 * quick actions). Upload is feature-detected: the backend's
 * `POST /connectors/install` route is not present on every build, so
 * a 404/405 surfaces as a clear "not yet supported" message rather
 * than a cryptic error.
 *
 * Bundled connectors (telegram, email) are installed by the backend
 * at bootstrap and appear in the list without any user action.
 */

import { useRef, useState } from "react";
import Link from "next/link";
import {
  Package,
  Upload,
  CheckCircle2,
  AlertCircle,
  Loader2,
  ChevronRight,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { showToast } from "@/components/ui/ToastNotification";
import { useConnectorPackages } from "@/features/automation/api/hooks";
import { getNodeIcon } from "@/features/automation/editor/registry/node-icons";

type UploadState = "idle" | "uploading" | "unsupported";

export default function ConnectorsPage() {
  const { data, isLoading, error, refetch } = useConnectorPackages({
    status: "all",
  });
  const [uploadState, setUploadState] = useState<UploadState>("idle");
  const [file, setFile] = useState<File | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const packages = data?.items ?? [];

  const handleUpload = async () => {
    if (!file) {
      showToast.warning("No file", "Choose a .zip to upload.");
      return;
    }
    setUploadState("uploading");
    try {
      const form = new FormData();
      form.append("file", file);

      // Direct fetch (not automationApi) because the install endpoint
      // is not yet in the generated schema. A plain fetch lets this
      // page work the moment the backend adds the route.
      const res = await fetch("/api/automation/v1/connectors/install", {
        method: "POST",
        body: form,
      });

      if (res.status === 404 || res.status === 405) {
        setUploadState("unsupported");
        showToast.warning(
          "Upload not available",
          "This backend build does not expose the install endpoint yet.",
        );
        return;
      }

      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(
          body?.detail?.message ??
            body?.detail ??
            `Upload failed (HTTP ${res.status})`,
        );
      }

      showToast.success("Connector installed", file.name);
      setFile(null);
      setUploadState("idle");
      if (inputRef.current) inputRef.current.value = "";
      refetch();
    } catch (err) {
      setUploadState("idle");
      showToast.error(
        "Upload failed",
        err instanceof Error ? err.message : "Unknown error",
      );
    }
  };

  return (
    <div className="container mx-auto px-4 py-8 max-w-4xl">
      <div className="mb-6">
        <h1 className="text-2xl font-bold flex items-center gap-2">
          <Package className="text-primary" size={22} />
          Connectors
        </h1>
        <p className="text-muted-foreground text-sm mt-1">
          Installed connector packages. Each package provides one or
          more channels (Telegram, email, webhook).
        </p>
      </div>

      <section className="border border-dashed border-card rounded-sm p-4 mb-9 bg-custom">
        <h2 className="text-sm font-semibold mb-3 flex items-center gap-1.5">
          <Upload size={13} /> Install package
        </h2>

        {uploadState === "unsupported" && (
          <div className="mb-3 p-2.5 bg-amber-500/10 border border-amber-500/25 rounded-md text-xs flex items-start gap-2">
            <AlertCircle
              size={12}
              className="text-amber-500 shrink-0 mt-0.5"
            />
            <div>
              <p className="font-medium text-amber-700 dark:text-amber-300">
                Upload endpoint not yet available
              </p>
              <p className="text-muted-foreground mt-0.5">
                Bundled connectors (Telegram, email) are installed
                automatically. Custom packages can be installed via
                the backend API directly until this UI ships.
              </p>
            </div>
          </div>
        )}

        <div className="flex items-center gap-2 flex-wrap">
          <input
            ref={inputRef}
            type="file"
            accept=".zip"
            onChange={(e) => {
              setFile(e.target.files?.[0] ?? null);
              setUploadState("idle");
            }}
            disabled={uploadState === "uploading"}
            className="text-xs file:mr-2 file:px-2 file:py-1 file:rounded file:border file:border-border file:bg-muted file:text-xs file:cursor-pointer disabled:opacity-50"
          />
          <Button
            size="sm"
            onClick={handleUpload}
            disabled={
              !file ||
              uploadState === "uploading" ||
              uploadState === "unsupported"
            }
            className="gap-1.5"
          >
            {uploadState === "uploading" ? (
              <Loader2 size={12} className="animate-spin" />
            ) : (
              <Upload size={12} />
            )}
            {uploadState === "uploading" ? "Uploading…" : "Upload"}
          </Button>
          {file && (
            <span className="text-xs text-muted-foreground">
              {file.name} · {(file.size / 1024).toFixed(1)} KB
            </span>
          )}
        </div>
      </section>

      {isLoading && (
        <div className="space-y-2">
          {Array.from({ length: 2 }).map((_, i) => (
            <Skeleton key={i} className="h-16 w-full" />
          ))}
        </div>
      )}

      {error && (
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">
            Failed to load packages.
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

      {!isLoading && !error && packages.length === 0 && (
        <div className="text-center py-16 bg-muted/30 border border-border rounded-lg">
          <Package
            size={40}
            className="mx-auto text-muted-foreground mb-3 opacity-50"
          />
          <h3 className="text-lg font-semibold mb-1">No packages installed</h3>
          <p className="text-sm text-muted-foreground">
            Bundled connectors should appear here after the backend
            bootstraps. If this list is empty on a running backend,
            check the server logs.
          </p>
        </div>
      )}

      {!isLoading && !error && packages.length > 0 && (
        <div className="space-y-2">
          {packages.map((p) => {
            // Derive icon name from package_key (e.g. "telegram" from "telegram" or "omweb.telegram")
            const iconName = p.package_key.split(".").pop() || "package";
            const Icon = getNodeIcon(undefined, iconName);

            return (
              <Link
                key={p.package_id}
                href={`/automations/connectors/${p.package_id}`}
                className="block border border-card rounded-sm shadow-sm p-3 bg-card hover:border-rb/40 transition-colors"
              >
                <div className="flex items-center gap-3">
                  <div className="shrink-0 flex items-center justify-center">
                    <Icon size={40} className="text-foreground" />
                  </div>
                  <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-2 mb-1 flex-wrap">
                    <span className="font-semibold text-sm">{p.name}</span>
                    <Badge
                      variant={p.status === "active" ? "success" : "neutral"}
                    >
                      {p.status}
                    </Badge>
                    <span className="text-xs font-mono text-muted-foreground">
                      {p.package_key}@{p.version}
                    </span>
                  </div>
                  <div className="text-xs text-muted-foreground">
                    source: {p.source} · id: {p.package_id.slice(0, 12)}…
                  </div>
                </div>
                {p.status === "active" && (
                  <CheckCircle2
                    size={16}
                    className="text-emerald-500 shrink-0"
                  />
                )}
                <ChevronRight
                  size={14}
                  className="text-muted-foreground shrink-0"
                />
              </div>
            </Link>
            );
          })}
        </div>
      )}
    </div>
  );
}

"use client";

import React, { useEffect, useMemo, useState } from "react";
import { AlertTriangle, Loader2, Puzzle, RefreshCw, Upload, AlertCircle } from "lucide-react";
import type { ExtensionDefinition } from "@/lib/types";
import { ExtensionCard } from "../_components/ExtensionCard";
import { CatalogExtensionCard } from "../_components/CatalogExtensionCard";
import type { SectionHeaderConfig } from "../_config/sections";
import type { McpTestResultMap } from "../_types/store";
import type {
  ExtensionCatalogInstallState,
  ExtensionCatalogItem,
} from "../_types/extensionCatalog";

/** Active tab. Local to the section; resets to "installed" on unmount. */
type TabId = "installed" | "catalog";

export interface ExtensionsSectionProps {
  // ── Installed extensions (unchanged) ─────────────────────────
  extensions: ExtensionDefinition[];
  searchQuery: string;
  togglingExtId: string | null;
  testingExtId: string | null;
  deletingExtId?: string | null;
  testResults: McpTestResultMap;
  onToggleExtension: (extId: string) => void;
  onTestExtension: (extId: string) => void;
  onConfigureExtension?: (extension: ExtensionDefinition) => void;
  onManageToolsExtension?: (extension: ExtensionDefinition) => void;
  onOpenDetailsExtension: (extension: ExtensionDefinition) => void;
  onDeleteExtension?: (extId: string) => void;
  isMcpGloballyDisabled?: boolean;

  // ── Catalog (optional; absent → renders exactly as before) ───
  catalogItems?: ExtensionCatalogItem[];
  isCatalogLoading?: boolean;
  isCatalogRefreshing?: boolean;
  catalogError?: string | null;
  catalogEnabled?: boolean;
  installingCatalogId?: string | null;
  onLoadCatalog?: () => Promise<void>;
  onRefreshCatalog?: () => Promise<void>;
  onInstallFromCatalog?: (item: ExtensionCatalogItem) => void;
  onOpenCatalogDetails?: (item: ExtensionCatalogItem) => void;
}

/** Header config unchanged: the primary action still opens manual upload. */
export function getExtensionsHeaderConfig(ctx: { onUploadMCP: () => void }): SectionHeaderConfig {
  return {
    title: "Extensions & MCP",
    subtitle: "MCP protocol servers and extensions",
    badge: "MCP",
    actions: [
      { id: "upload-mcp", label: "Upload MCP (.json / .zip)", icon: Upload, variant: "primary", onClick: ctx.onUploadMCP },
    ],
  };
}

export function ExtensionsSection({
  extensions,
  searchQuery,
  togglingExtId,
  testingExtId,
  deletingExtId,
  testResults,
  onToggleExtension,
  onTestExtension,
  onConfigureExtension,
  onManageToolsExtension,
  onOpenDetailsExtension,
  onDeleteExtension,
  isMcpGloballyDisabled = false,
  catalogItems = [],
  isCatalogLoading = false,
  isCatalogRefreshing = false,
  catalogError = null,
  catalogEnabled = false,
  installingCatalogId = null,
  onLoadCatalog,
  onRefreshCatalog,
  onInstallFromCatalog,
  onOpenCatalogDetails,
}: ExtensionsSectionProps) {
  const [activeTab, setActiveTab] = useState<TabId>("installed");
  const catalogAvailable = catalogEnabled && Boolean(onLoadCatalog);

  // Lazy-load the catalog the first time the tab is opened.
  useEffect(() => {
    if (activeTab === "catalog" && catalogAvailable && catalogItems.length === 0 && !isCatalogLoading) {
      void onLoadCatalog?.();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeTab]);

  const filteredExtensions = useMemo(() => {
    const q = searchQuery.toLowerCase().trim();
    return extensions.filter(
      (ex) => !q || ex.name.toLowerCase().includes(q) || (ex.description || "").toLowerCase().includes(q),
    );
  }, [extensions, searchQuery]);

  const filteredCatalog = useMemo(() => {
    const q = searchQuery.toLowerCase().trim();
    if (!q) return catalogItems;
    return catalogItems.filter(
      (c) =>
        c.id.toLowerCase().includes(q) ||
        (c.name || "").toLowerCase().includes(q) ||
        (c.display_name || "").toLowerCase().includes(q) ||
        (c.description || "").toLowerCase().includes(q) ||
        (c.tags || []).some((t) => t.toLowerCase().includes(q)),
    );
  }, [catalogItems, searchQuery]);

  // Installed index for O(1) install-state lookup per catalog card.
  const installedById = useMemo(() => {
    const map = new Map<string, ExtensionDefinition>();
    for (const e of extensions) map.set(e.id.toLowerCase(), e);
    return map;
  }, [extensions]);

  const computeInstallState = (item: ExtensionCatalogItem): ExtensionCatalogInstallState => {
    const installed = installedById.get(item.id.toLowerCase()) ?? null;
    return {
      isInstalled: Boolean(installed),
      isActive: installed?.status === "active",
      installedVersion: installed ? ((installed as any).version ?? null) : null,
      installedExtension: installed,
    };
  };

  // ── Tab bar (hidden when the catalog feature is off) ─────────
  const tabBar = catalogAvailable ? (
    <div className="flex items-center justify-between gap-2 border-b mb-3">
      <div className="flex items-center gap-1">
        <button
          type="button"
          onClick={() => setActiveTab("installed")}
          className={["relative -mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors", activeTab === "installed" ? "border-primary text-foreground" : "border-transparent text-muted-foreground hover:text-foreground"].join(" ")}
        >
          Installed
          <span className="inline-flex items-center rounded-full px-1.5 py-0.5 text-[10px] font-semibold bg-muted text-muted-foreground">{extensions.length}</span>
        </button>
        <button
          type="button"
          onClick={() => setActiveTab("catalog")}
          className={["relative -mb-px inline-flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-medium transition-colors", activeTab === "catalog" ? "border-primary text-foreground" : "border-transparent text-muted-foreground hover:text-foreground"].join(" ")}
        >
          Catalog
          {isCatalogLoading ? <Loader2 className="h-3 w-3 animate-spin" /> : (
            <span className="inline-flex items-center rounded-full px-1.5 py-0.5 text-[10px] font-semibold bg-muted text-muted-foreground">{catalogItems.length}</span>
          )}
        </button>
      </div>
      {activeTab === "catalog" && (
        <button
          type="button"
          onClick={() => void onRefreshCatalog?.()}
          disabled={isCatalogRefreshing || isCatalogLoading}
          className={["mb-1 inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium transition-colors", isCatalogRefreshing || isCatalogLoading ? "cursor-wait opacity-60" : "hover:bg-muted hover:border-primary/40"].join(" ")}
        >
          <RefreshCw className={["h-3 w-3", isCatalogRefreshing ? "animate-spin" : ""].join(" ")} />
          {isCatalogRefreshing ? "Refreshing…" : "Refresh"}
        </button>
      )}
    </div>
  ) : null;

  // ── Catalog tab ──────────────────────────────────────────────
  if (activeTab === "catalog" && catalogAvailable) {
    if (isCatalogLoading && catalogItems.length === 0) {
      return (
        <div>
          {tabBar}
          <div className="flex flex-col items-center justify-center gap-2 py-12">
            <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
            <p className="text-xs text-muted-foreground">Loading catalog…</p>
          </div>
        </div>
      );
    }
    if (catalogError && catalogItems.length === 0) {
      return (
        <div>
          {tabBar}
          <div className="flex flex-col items-center justify-center gap-2 p-12 text-center rounded-2xl border border-dashed border-destructive/30 bg-destructive/5">
            <AlertCircle className="h-8 w-8 text-destructive" />
            <p className="text-sm font-medium text-destructive">Failed to load catalog</p>
            <p className="max-w-md text-xs text-muted-foreground">{catalogError}</p>
          </div>
        </div>
      );
    }
    if (filteredCatalog.length === 0) {
      return (
        <div>
          {tabBar}
          <div className="flex flex-col items-center justify-center gap-2 p-12 text-center rounded-2xl border border-dashed border-border bg-card/40">
            <Puzzle className="h-10 w-10 text-muted-foreground/50" />
            <p className="text-sm font-semibold text-foreground">{searchQuery.trim() ? "No matching catalog items" : "Catalog is empty"}</p>
            <p className="max-w-md text-xs text-muted-foreground">
              {searchQuery.trim() ? "Try adjusting your search." : "No extensions are published in the catalog yet. You can still upload a .json or .zip manually."}
            </p>
          </div>
        </div>
      );
    }
    return (
      <div>
        {tabBar}
        <div className="flex flex-col gap-3">
          {filteredCatalog.map((item) => {
            const installed = installedById.get(item.id.toLowerCase());
            return (
              <CatalogExtensionCard
                key={item.id}
                item={item}
                installState={computeInstallState(item)}
                installing={installingCatalogId === item.id}
                onInstall={() => onInstallFromCatalog?.(item)}
                onOpenDetails={() => onOpenCatalogDetails?.(item)}
                onOpenInstalled={installed ? () => onOpenDetailsExtension(installed) : undefined}
              />
            );
          })}
        </div>
      </div>
    );
  }

  // ── Installed tab (existing behavior) ────────────────────────
  if (filteredExtensions.length === 0) {
    return (
      <div>
        {tabBar}
        <div className="flex flex-col items-center justify-center p-12 text-center rounded-2xl border border-dashed border-border bg-card/40">
          <Puzzle className="h-10 w-10 text-muted-foreground mb-3" />
          <h3 className="text-sm font-semibold text-foreground">No extensions found</h3>
          <p className="text-xs text-muted-foreground mt-1">Upload an MCP server manifest (.json) or bundle (.zip) to connect external tool protocols.</p>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {tabBar}
      {isMcpGloballyDisabled && (
        <div className="p-4 rounded-s-sm border border-destructive/30 bg-destructive/10 flex items-start gap-3">
          <AlertTriangle className="h-5 w-5 text-destructive shrink-0" />
          <div>
            <h4 className="text-sm font-bold text-destructive">MCP Subsystem is Disabled Globally</h4>
            <p className="text-xs text-destructive/80 mt-1">
              All MCP servers are currently paused. You cannot activate servers or test connections until you re-enable the subsystem from <strong>Settings → MCP</strong>.
            </p>
          </div>
        </div>
      )}
      <div className="flex flex-col gap-3">
        {filteredExtensions.map((ex) => (
          <ExtensionCard
            key={ex.id}
            extension={ex}
            isToggling={togglingExtId === ex.id}
            isTesting={testingExtId === ex.id}
            isDeleting={deletingExtId === ex.id}
            testResult={testResults[ex.id]}
            onToggle={onToggleExtension}
            onTest={onTestExtension}
            onConfigure={onConfigureExtension}
            onManageTools={onManageToolsExtension}
            onOpenDetails={onOpenDetailsExtension}
            onDelete={onDeleteExtension}
            isGloballyDisabled={isMcpGloballyDisabled}
          />
        ))}
      </div>
    </div>
  );
}

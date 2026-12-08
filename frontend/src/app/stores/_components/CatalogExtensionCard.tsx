"use client";

import React from "react";
import {
  AlertCircle,
  CheckCircle2,
  Download,
  Eye,
  Globe,
  KeyRound,
  Loader2,
  Puzzle,
  ShieldCheck,
  Tag,
  Terminal,
} from "lucide-react";
import type {
  ExtensionCatalogInstallState,
  ExtensionCatalogItem,
} from "../_types/extensionCatalog";

import { Icon } from '@/components/Icon/Icon';

// ---------------------------------------------------------------------------
// Inline SVG sanitizer (defense-in-depth, mirrors CatalogSkillCard).
// Strips the specific vectors that make SVG dangerous in an HTML context.
// ---------------------------------------------------------------------------
function sanitizeSvg(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed.includes("<svg")) return null;
  return trimmed
    .replace(/<script[\s\S]*?<\/script>/gi, "")
    .replace(/<foreignObject[\s\S]*?<\/foreignObject>/gi, "")
    .replace(/\son\w+\s*=\s*(".*?"|'.*?'|[^\s>]+)/gi, "")
    .replace(
      /(href|xlink:href|src)\s*=\s*("javascript:[^"]*"|'javascript:[^']*'|"data:[^"]*"|'data:[^']*')/gi,
      "",
    )
    .replace(/@import\s+url\s*\([^)]*\)/gi, "");
}

/**
 * Icon renderer. The project does not ship a central name-based Icon
 * component, so name icons fall back to Puzzle (the Extensions glyph).
 * Inline SVG is sanitized before rendering.
 */
function CatalogExtensionIcon({ item, size = 45 }: { item: ExtensionCatalogItem; size?: number }) {
  const brand = item.brand_color || "currentColor";
  const iconValue = (item.icon || "").trim();
  const iconType = item.icon_type || "name";

  if (iconValue && iconType === "svg") {
    const safe = sanitizeSvg(iconValue);
    if (safe) {
      return (
        <span
          style={{ color: brand, display: "inline-flex", width: size, height: size, alignItems: "center", justifyContent: "center" }}
          aria-hidden="true"
          dangerouslySetInnerHTML={{ __html: safe }}
        />
      );
    }
  }

  if (iconValue && iconType === "name") {
    return (
      <span style={{ color: brand, display: "inline-flex", alignItems: "center", justifyContent: "center" }} aria-hidden="true">
        <Icon name={iconValue} size={size} />
      </span>
    );
  }

  return (
    <span style={{ color: brand }} aria-hidden="true">
      <Puzzle size={size} />
    </span>
  );
}

export interface CatalogExtensionCardProps {
  item: ExtensionCatalogItem;
  installState: ExtensionCatalogInstallState;
  installing: boolean;
  onInstall: () => void;
  onOpenDetails: () => void;
  onOpenInstalled?: () => void;
}

/**
 * Catalog card for an MCP extension. Visual pattern mirrors
 * CatalogSkillCard; adds transport / runtime / auth badges so the user
 * understands the server's requirements before installing.
 */
export function CatalogExtensionCard({
  item,
  installState,
  installing,
  onInstall,
  onOpenDetails,
  onOpenInstalled,
}: CatalogExtensionCardProps) {
  const displayName = item.display_name || item.name || item.id;
  const isPreviewOnly = !item.installable;
  const hasVersionMismatch =
    installState.isInstalled &&
    installState.installedVersion !== null &&
    installState.installedVersion !== item.version;
  const brandColor = item.brand_color || null;
  const isRemote = item.transport === "http" || item.transport === "sse" || item.transport === "streamable-http";

  return (
    <article
      className={[
        "group relative flex flex-col sm:flex-row sm:items-center gap-4",
        "p-4 rounded-sm border transition-all hover:shadow-md",
        "border-card border-l-[5px] bg-card",
      ].join(" ")}
      style={{ borderLeftColor: brandColor || undefined }}
    >
      <div className="flex items-center gap-3 sm:gap-4 flex-1 min-w-0">
        <div className="shrink-0 flex h-full w-[50px] items-center justify-center">
          <CatalogExtensionIcon item={item} size={45} />
        </div>

        <div className="min-w-0 flex-1">
          {/* Title row */}
          <div className="flex items-center gap-1.5 flex-wrap mb-1">
            <h3 className="truncate text-sm font-semibold text-foreground font-mono" title={displayName}>
              {displayName}
            </h3>
            <span className="inline-flex items-center rounded-md bg-muted px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
              v{item.version}
            </span>
            {item.trust === "verified" && (
              <ShieldCheck size={13} className="text-emerald-500" aria-label="Verified publisher" />
            )}
            {isPreviewOnly && (
              <span className="inline-flex items-center rounded-full border border-muted-foreground/20 bg-muted px-2 py-0.5 text-[11px] font-medium text-muted-foreground">
                Preview only
              </span>
            )}
            {installState.isInstalled && (
              <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/20 bg-emerald-500/10 px-2 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-300">
                <CheckCircle2 className="h-2.5 w-2.5" />
                Installed
              </span>
            )}
            {hasVersionMismatch && (
              <span className="inline-flex items-center gap-1 rounded-full border border-blue-500/20 bg-blue-500/10 px-2 py-0.5 text-[11px] font-medium text-blue-700 dark:text-blue-300">
                Update available
              </span>
            )}
            {item.stability === "deprecated" && (
              <span className="inline-flex items-center rounded-full border border-amber-500/20 bg-amber-500/10 px-2 py-0.5 text-[11px] font-medium text-amber-700 dark:text-amber-300">
                Deprecated
              </span>
            )}
          </div>

          {/* Description */}
          <p className="line-clamp-2 text-xs leading-relaxed text-muted-foreground" title={item.description}>
            {item.description?.trim() || "No description provided."}
          </p>

          {/* Requirement badges: transport / runtime / auth */}
          <div className="mt-2 flex flex-wrap gap-1.5">
            <span className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-mono text-muted-foreground bg-muted border border-border">
              {isRemote ? <Globe size={9} className="opacity-60" /> : <Terminal size={9} className="opacity-60" />}
              {(item.transport || "stdio").toUpperCase()}
            </span>
            {item.runtime && (
              <span className="inline-flex items-center rounded px-1.5 py-0.5 text-[10px] font-mono text-muted-foreground bg-muted border border-border">
                {item.runtime === "node" ? "Node.js" : "Python"}
              </span>
            )}
            {item.auth_strategy === "oauth" && (
              <span className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-medium text-amber-700 dark:text-amber-300 bg-amber-500/10 border border-amber-500/20">
                <KeyRound size={9} /> OAuth
              </span>
            )}
            {item.auth_strategy === "env" && (
              <span className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground bg-muted border border-border">
                <KeyRound size={9} /> API key
              </span>
            )}
            {(item.tags || []).slice(0, 4).map((tag, i) => (
              <span key={`${tag}-${i}`} className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[10px] font-mono text-muted-foreground bg-muted border border-border">
                <Tag size={9} className="opacity-60" />
                {tag}
              </span>
            ))}
          </div>

          {/* First install warning + count */}
          {(item.install_warnings || []).length > 0 && (
            <div className="mt-2 flex items-start gap-1.5 rounded-md border border-amber-500/20 bg-amber-500/5 px-2 py-1.5">
              <AlertCircle className="mt-0.5 h-3 w-3 shrink-0 text-amber-600 dark:text-amber-400" />
              <p className="text-[10px] leading-relaxed text-amber-900/80 dark:text-amber-200/70">
                {item.install_warnings[0]}
                {item.install_warnings.length > 1 && (
                  <span className="ml-1 font-medium">+{item.install_warnings.length - 1} more</span>
                )}
              </p>
            </div>
          )}
        </div>
      </div>

      {/* Actions */}
      <div className="flex items-center gap-1.5 flex-wrap sm:flex-nowrap shrink-0 sm:self-center">
        <button
          type="button"
          onClick={onOpenDetails}
          disabled={installing}
          className="inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium border border-border text-foreground hover:bg-muted transition-colors disabled:opacity-50 cursor-pointer"
        >
          <Eye className="h-3.5 w-3.5" />
          Details
        </button>

        {installState.isInstalled ? (
          hasVersionMismatch ? (
            <button
              type="button"
              onClick={onInstall}
              disabled={!item.installable || installing}
              className={[
                "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium transition-colors",
                item.installable && !installing
                  ? "bg-primary text-primary-foreground hover:bg-primary/90 cursor-pointer"
                  : "cursor-not-allowed border bg-muted text-muted-foreground",
              ].join(" ")}
            >
              {installing ? (<><Loader2 className="h-3.5 w-3.5 animate-spin" /> Updating…</>) : (<><Download className="h-3.5 w-3.5" /> Update</>)}
            </button>
          ) : onOpenInstalled ? (
            <button
              type="button"
              onClick={onOpenInstalled}
              className="inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium border border-emerald-500/30 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/10 transition-colors cursor-pointer"
            >
              <CheckCircle2 className="h-3.5 w-3.5" />
              View Installed
            </button>
          ) : null
        ) : (
          <button
            type="button"
            onClick={onInstall}
            disabled={!item.installable || installing}
            title={item.installability_reason}
            className={[
              "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium transition-colors",
              item.installable && !installing
                ? "bg-primary text-primary-foreground hover:bg-primary/90 cursor-pointer"
                : "cursor-not-allowed border bg-muted text-muted-foreground",
            ].join(" ")}
          >
            {installing ? (<><Loader2 className="h-3.5 w-3.5 animate-spin" /> Installing…</>) : item.installable ? (<><Download className="h-3.5 w-3.5" /> Install</>) : (<><Eye className="h-3.5 w-3.5" /> Preview</>)}
          </button>
        )}
      </div>
    </article>
  );
}

export default CatalogExtensionCard;

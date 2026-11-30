// frontend/src/app/stores/_components/CatalogAgentCard.tsx
"use client";

import React from "react";
import {
  AlertTriangle,
  ArrowRight,
  Bot,
  Brain,
  Check,
  Code2,
  Compass,
  Cpu,
  Eye,
  FlaskConical,
  GitBranch,
  Globe,
  GraduationCap,
  Info,
  Loader2,
  MessageSquare,
  Microscope,
  Palette,
  PenTool,
  Rocket,
  Scale,
  Search,
  ShieldCheck,
  Sparkles,
  Terminal,
  Wrench,
  Zap,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { AgentCatalogItem, AgentCatalogInstallState } from "../_types/store";

export interface CatalogAgentCardProps {
  item: AgentCatalogItem;
  installState: AgentCatalogInstallState;
  onInstall: () => void;
  onOpenDetails: () => void;
  onOpenInstalled?: () => void;
  isInstalling?: boolean;
}

/* ----------------------------------------------------------------
   Visual constants -- mirrored from AgentCard for a unified look
   ---------------------------------------------------------------- */

const ICON_SLOT_SIZE = 66;
const ICON_SIZE = 66;

/* ----------------------------------------------------------------
   Inline SVG sanitizer (defense-in-depth, same rules as
   CatalogAgentDetailsModal.sanitizeSvg / backend _sanitize_svg)
   ---------------------------------------------------------------- */

function sanitizeSvg(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed.toLowerCase().includes("<svg")) return null;
  return trimmed
    .replace(/<script[\s\S]*?<\/script>/gi, "")
    .replace(/<foreignObject[\s\S]*?<\/foreignObject>/gi, "")
    .replace(/\son\w+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi, "")
    .replace(
      /(href|xlink:href|src)\s*=\s*("javascript:[^"]*"|'javascript:[^']*'|"data:[^"]*"|'data:[^']*')/gi,
      "",
    )
    .replace(/@import\s+url\s*\([^)]*\)/gi, "");
}

/* ----------------------------------------------------------------
   Icon renderer
   ----------------------------------------------------------------
   Catalog items declare either an inline SVG (icon_type === "svg")
   or a Lucide icon base name (icon_type === "name"). A curated map
   resolves names without importing the full lucide icon namespace;
   unknown names fall back to Bot, matching the details modal.
   ---------------------------------------------------------------- */

const LUCIDE_BY_NAME: Record<string, LucideIcon> = {
  bot: Bot,
  brain: Brain,
  code2: Code2,
  compass: Compass,
  cpu: Cpu,
  flaskconical: FlaskConical,
  globe: Globe,
  graduationcap: GraduationCap,
  messagesquare: MessageSquare,
  microscope: Microscope,
  palette: Palette,
  pentool: PenTool,
  rocket: Rocket,
  search: Search,
  shieldcheck: ShieldCheck,
  sparkles: Sparkles,
  terminal: Terminal,
  wrench: Wrench,
  zap: Zap,
};

function resolveLucideIcon(name: string): LucideIcon {
  // Normalize so "Code2", "code-2" and "code_2" all resolve.
  const key = name.toLowerCase().replace(/[^a-z0-9]/g, "");
  return LUCIDE_BY_NAME[key] || Bot;
}

function CatalogAgentIcon({
  item,
  size,
}: {
  item: AgentCatalogItem;
  size: number;
}) {
  const brand = item.brand_color?.trim() || undefined;
  const iconValue = (item.icon || "").trim();
  const iconType = item.icon_type ?? "name";

  // Case 1: sanitized inline SVG, tinted via currentColor.
  if (iconValue && iconType === "svg") {
    const safe = sanitizeSvg(iconValue);
    if (safe) {
      return (
        <span
          style={{ color: brand, width: size, height: size }}
          className="inline-flex items-center justify-center [&>svg]:h-full [&>svg]:w-full [&>svg]:max-h-full [&>svg]:max-w-full"
          aria-hidden="true"
          dangerouslySetInnerHTML={{ __html: safe }}
        />
      );
    }
  }

  // Case 2: Lucide name (or Bot fallback). With no brand color the
  // icon inherits text color so it flips white on the hover flood,
  // exactly like AgentIcon inside AgentCard.
  const Icon =
    iconValue && iconType === "name" ? resolveLucideIcon(iconValue) : Bot;
  return (
    <span
      style={{ color: brand }}
      className="inline-flex items-center justify-center"
      aria-hidden="true"
    >
      <Icon size={Math.round(size * 0.62)} strokeWidth={1.6} />
    </span>
  );
}

/* ----------------------------------------------------------------
   Component
   ---------------------------------------------------------------- */

/**
 * A single catalog agent card, visually unified with AgentCard:
 * brand-colored top border, hover color flood, mono badges, chip
 * list, and an icon-button + primary-CTA footer. The props contract
 * and the Preview / Installed / Update / Install decision tree are
 * unchanged from the previous implementation.
 */
export function CatalogAgentCard({
  item,
  installState,
  onInstall,
  onOpenDetails,
  onOpenInstalled,
  isInstalling = false,
}: CatalogAgentCardProps) {
  const displayName = item.display_name || item.name || item.id;
  const publisher = item.developer?.name || item.author || null;
  const isInstalled = installState.isInstalled;
  const hasUpdate = isInstalled && item.version !== installState.installedVersion;
  const isDisabled = !item.installable || isInstalling;
  const previewOnly = !item.installable;

  const brandColor = item.brand_color?.trim() || undefined;
  // The flood overlay only exists when a brand color is declared and
  // the item is installable -- same rule as AgentCard's coreColor.
  const hasFlood = !previewOnly && !!brandColor;

  // Primary action button label and handler (contract unchanged).
  const getPrimaryAction = () => {
    if (!item.installable) {
      return {
        label: "Preview",
        icon: Eye,
        onClick: onOpenDetails,
        disabled: false,
        slide: false,
      };
    }
    if (isInstalled && !hasUpdate) {
      return {
        label: "Installed",
        icon: Check,
        onClick: onOpenInstalled || onOpenDetails,
        disabled: false,
        slide: false,
      };
    }
    if (hasUpdate) {
      return {
        label: "Update",
        icon: ArrowRight,
        onClick: onInstall,
        disabled: isDisabled,
        slide: true,
      };
    }
    return {
      label: "Install",
      icon: ArrowRight,
      onClick: onInstall,
      disabled: isDisabled,
      slide: true,
    };
  };

  const primaryAction = getPrimaryAction();

  // Trust badge -- occupies the BUILT-IN / CUSTOM slot of AgentCard.
  const trustBadge =
    item.trust === "verified"
      ? {
          label: "VERIFIED",
          className:
            "bg-card border border-sky-500/30 text-sky-700 dark:text-sky-300",
        }
      : item.trust === "community"
      ? {
          label: "COMMUNITY",
          className: "bg-card border border-primary/30 text-primary",
        }
      : {
          label: "UNVERIFIED",
          className: "bg-muted text-muted-foreground border border-border",
        };

  // Availability badge -- occupies the ACTIVE / DISABLED slot.
  const stateBadge = previewOnly
    ? {
        label: "PREVIEW",
        className: "bg-muted text-muted-foreground border border-border",
      }
    : hasUpdate
    ? {
        label: "UPDATE",
        className:
          "bg-card border border-amber-500/30 text-amber-600 dark:text-amber-400",
      }
    : isInstalled
    ? {
        label: "INSTALLED",
        className:
          "bg-card border border-emerald-500/30 text-emerald-600 dark:text-emerald-400",
      }
    : {
        label: "AVAILABLE",
        className:
          "bg-card border border-emerald-500/30 text-emerald-600 dark:text-emerald-400",
      };

  const badgeBase =
    "px-2 py-0.5 rounded-sm text-[10px] font-mono uppercase font-semibold";

  // Root classes mirror AgentCard. Contrast guard: white hover text
  // is only applied when a readable dark backdrop exists (brand
  // flood, or the dimmed preview branch's black hover background).
  const rootClasses = [
    "group relative text-black flex flex-col justify-between p-5 rounded-sm border border-t-[2px] transition-all duration-200 shadow-md hover:shadow-sm overflow-hidden",
    previewOnly
      ? "bg-muted/30 border-border/60 opacity-80 hover:bg-black/25 hover:text-[#fff] !border-t-black"
      : hasFlood
      ? "bg-card hover:border-card/50 hover:text-[#fff]"
      : "bg-card hover:border-card/50 hover:bg-muted/40",
  ].join(" ");

  return (
    <div className={rootClasses} style={{ borderTopColor: brandColor }}>
      {/* Hover color flood -- identical mechanism to AgentCard. */}
      {hasFlood && (
        <div
          className="absolute border-t-[5px] inset-0 pointer-events-none opacity-[0] group-hover:opacity-[0.6] transition-opacity"
          style={{ backgroundColor: brandColor, borderColor: brandColor }}
          aria-hidden="true"
        />
      )}

      <div className="relative">
        {/* Header row */}
        <div className="flex items-start justify-between mb-3.5">
          <div className="flex items-center gap-3 min-w-0 text-inherit">
            <div
              className="shrink-0 flex items-center justify-center text-inherit group-hover:scale-105 transition-transform"
              style={{ width: ICON_SLOT_SIZE, height: ICON_SLOT_SIZE }}
            >
              <CatalogAgentIcon item={item} size={ICON_SIZE} />
            </div>
            <div className="min-w-0">
              <h3 className="text-md font-extrabold uppercase text-inherit group-hover:text-inherit transition-colors truncate">
                {displayName}
              </h3>
              <span className="text-[11px] font-mono text-inherit truncate block">
                v{item.version}
                {publisher ? ` · ${publisher}` : ""}
              </span>
            </div>
          </div>
          {item.trust === "verified" && (
            <span
              className="shrink-0 mt-0.5 text-emerald-600 dark:text-emerald-400"
              title="Verified publisher"
              aria-label="Verified publisher"
            >
              <ShieldCheck size={16} />
            </span>
          )}
        </div>

        {/* Badges */}
        <div className="flex items-center gap-2 mb-3">
          <span className={`${badgeBase} ${trustBadge.className}`}>
            {trustBadge.label}
          </span>
          <span className={`${badgeBase} ${stateBadge.className}`}>
            {stateBadge.label}
          </span>
        </div>

        {/* Description */}
        <p className="text-xs text-inherit line-clamp-2 mb-4 leading-relaxed">
          {item.description || "No description available."}
        </p>

        {/* First install warning, compact strip. The full list lives
            in the details modal; the card only surfaces the headline. */}
        {item.install_warnings && item.install_warnings.length > 0 && (
          <div
            className="flex items-center gap-1.5 mb-3 text-[10px] font-medium text-amber-700 dark:text-amber-300"
            title={item.install_warnings.join("\n")}
          >
            <AlertTriangle size={11} className="shrink-0" />
            <span className="truncate">{item.install_warnings[0]}</span>
          </div>
        )}

        {/* Tags + meta counts -- mirrors the Scoped Tools block. */}
        <div className="mb-4">
          <div className="flex items-center justify-between mb-1.5">
            <span className="text-[10px] uppercase font-semibold text-inherit tracking-wider block">
              Tags ({item.tags?.length || 0})
            </span>
            <div className="flex items-center gap-2">
              {item.stability && item.stability !== "stable" && (
                <span
                  className={`text-[10px] font-mono flex items-center gap-1 font-semibold ${
                    item.stability === "deprecated"
                      ? "text-destructive"
                      : "text-primary"
                  }`}
                  title={`Stability: ${item.stability}`}
                >
                  <FlaskConical size={10} />
                  {item.stability.toUpperCase()}
                </span>
              )}
              {item.license && (
                <span
                  className="text-[10px] font-mono text-primary flex items-center gap-1 font-semibold"
                  title={`License: ${item.license}`}
                >
                  <Scale size={10} />
                  {item.license}
                </span>
              )}
            </div>
          </div>
          <div className="flex flex-wrap gap-1.5 max-h-16 overflow-y-auto scrollbar-none">
            {item.tags && item.tags.length > 0 ? (
              item.tags.map((tag) => (
                <span
                  key={tag}
                  className="px-2 py-0.5 rounded-sm bg-card text-[10px] text-muted-foreground font-mono shadow-sm"
                >
                  {tag}
                </span>
              ))
            ) : (
              <span className="text-[11px] text-muted-foreground italic">
                No tags declared
              </span>
            )}
          </div>
        </div>

        {/* Install state line */}
        {isInstalled && (
          <div className="flex items-center gap-1.5 text-[10px] font-mono text-inherit">
            <Check
              size={11}
              className="shrink-0 text-emerald-600 dark:text-emerald-400"
            />
            <span className="truncate">
              Installed
              {installState.installedVersion
                ? ` v${installState.installedVersion}`
                : ""}
              {hasUpdate && ` -> v${item.version}`}
            </span>
          </div>
        )}

        {/* Installability reason (preview-only items) */}
        {previewOnly && item.installability_reason && (
          <p
            className="text-[10px] italic text-inherit truncate"
            title={item.installability_reason}
          >
            {item.installability_reason}
          </p>
        )}
      </div>

      {/* Footer actions -- mirrors AgentCard's footer. */}
      <div className="relative pt-3.5 border-t border-border flex items-center justify-between">
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={onOpenDetails}
            className="p-1.5 rounded-lg hover:bg-muted text-inherit hover:text-primary transition cursor-pointer"
            title="View details"
            aria-label="View catalog agent details"
          >
            <Info size={13} />
          </button>
          {item.homepage && (
            <a
              href={item.homepage}
              target="_blank"
              rel="noopener noreferrer"
              className="p-1.5 rounded-lg hover:bg-muted text-inherit hover:text-primary transition cursor-pointer"
              title="Visit homepage"
              aria-label="Visit homepage"
            >
              <Globe size={13} />
            </a>
          )}
          {item.repository_url && (
            <a
              href={item.repository_url}
              target="_blank"
              rel="noopener noreferrer"
              className="p-1.5 rounded-lg hover:bg-muted text-inherit hover:text-primary transition cursor-pointer"
              title="View source repository"
              aria-label="View source repository"
            >
              <GitBranch size={13} />
            </a>
          )}
        </div>
        <Button
          size="sm"
          disabled={primaryAction.disabled}
          onClick={primaryAction.onClick}
          variant="primary"
          className="hover:text-primary-foreground text-card text-xs px-3.5 h-8 font-medium shadow-xs transition group/btn cursor-pointer disabled:opacity-40"
        >
          {isInstalling ? (
            <>
              <Loader2 size={12} className="mr-1 animate-spin" />
              <span>Installing…</span>
            </>
          ) : (
            <>
              <span>{primaryAction.label}</span>
              <primaryAction.icon
                size={12}
                className={`ml-1 transition-transform ${
                  primaryAction.slide ? "group-hover/btn:translate-x-0.5" : ""
                }`}
              />
            </>
          )}
        </Button>
      </div>
    </div>
  );
}

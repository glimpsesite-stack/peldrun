"use client";

import React, { useEffect } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  ExternalLink,
  Eye,
  Globe,
  KeyRound,
  Loader2,
  Puzzle,
  ShieldCheck,
  Tag,
  Terminal,
  Wrench,
  X,
} from "lucide-react";
import type {
  ExtensionCatalogInstallState,
  ExtensionCatalogItem,
} from "../_types/extensionCatalog";

/**
 * Presentation-only details modal for a catalog extension. Renders all
 * data directly from the item (no fetch). The install action closes
 * this modal and opens the install modal (caller's responsibility),
 * mirroring CatalogSkillDetailsModal.
 */
export interface CatalogExtensionDetailsModalProps {
  open: boolean;
  item: ExtensionCatalogItem | null;
  installState: ExtensionCatalogInstallState;
  installing: boolean;
  onInstall: () => void;
  onClose: () => void;
}

export function CatalogExtensionDetailsModal({
  open,
  item,
  installState,
  installing,
  onInstall,
  onClose,
}: CatalogExtensionDetailsModalProps) {
  useEffect(() => {
    if (!open) return;
    const handler = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !installing) onClose();
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [open, installing, onClose]);

  if (!open || !item) return null;

  const displayName = item.display_name || item.name || item.id;
  const isPreviewOnly = !item.installable;
  const hasVersionMismatch =
    installState.isInstalled &&
    installState.installedVersion !== null &&
    installState.installedVersion !== item.version;
  const isRemote = item.transport === "http" || item.transport === "sse" || item.transport === "streamable-http";

  const canInstall =
    item.installable && !installing && !(installState.isInstalled && !hasVersionMismatch);

  const installButton = installing ? (
    <><Loader2 size={13} className="animate-spin" /> Installing…</>
  ) : installState.isInstalled ? (
    hasVersionMismatch ? (<><Download size={13} /> Update to latest</>) : (<><CheckCircle2 size={13} /> Already installed</>)
  ) : !item.installable ? (
    <><Eye size={13} /> Preview only</>
  ) : (
    <><Download size={13} /> Install Extension</>
  );

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-background/70 backdrop-blur-sm p-4"
      onClick={(e) => {
        if (e.target === e.currentTarget && !installing) onClose();
      }}
    >
      <div className="bg-card rounded-md shadow-2xl w-full max-w-2xl max-h-[90vh] flex flex-col border border-border">
        {/* Header */}
        <div className="px-6 py-4 border-b border-border flex items-center justify-between shrink-0 bg-muted/40">
          <div className="flex items-center gap-3 min-w-0">
            <div className="p-1.5 rounded-lg bg-primary/10 text-primary shrink-0">
              <Puzzle size={16} />
            </div>
            <div className="min-w-0">
              <h2 className="text-base font-bold text-foreground truncate" title={displayName}>{displayName}</h2>
              <p className="text-xs text-muted-foreground font-mono">{item.id} · v{item.version}</p>
            </div>
          </div>
          <button type="button" onClick={onClose} disabled={installing} className="p-1.5 rounded text-muted-foreground hover:text-foreground disabled:opacity-50 cursor-pointer" aria-label="Close">
            <X size={18} />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto px-6 py-5 scrollbar-thin space-y-5">
          <section>
            <h3 className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground mb-2">Description</h3>
            <p className="text-sm text-foreground leading-relaxed whitespace-pre-wrap">{item.description?.trim() || "No description provided."}</p>
          </section>

          {/* Status badges */}
          <div className="flex flex-wrap items-center gap-1.5">
            {item.trust === "verified" && (
              <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/10 border border-emerald-500/30 px-2 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-300"><ShieldCheck size={11} /> Verified</span>
            )}
            {item.stability !== "stable" && (
              <span className="inline-flex items-center rounded-full bg-amber-500/10 border border-amber-500/20 px-2 py-0.5 text-[11px] font-medium text-amber-700 dark:text-amber-300">{item.stability}</span>
            )}
            {isPreviewOnly && (
              <span className="inline-flex items-center rounded-full bg-muted border border-border px-2 py-0.5 text-[11px] font-medium text-muted-foreground">Preview only</span>
            )}
            {installState.isInstalled && (
              <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/10 border border-emerald-500/30 px-2 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-300"><CheckCircle2 size={11} /> Installed v{installState.installedVersion}</span>
            )}
            {hasVersionMismatch && (
              <span className="inline-flex items-center rounded-full bg-blue-500/10 border border-blue-500/20 px-2 py-0.5 text-[11px] font-medium text-blue-700 dark:text-blue-300">Update available</span>
            )}
          </div>

          {/* Connection disclosure */}
          <section>
            <h3 className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground mb-2">Connection</h3>
            <div className="flex items-start gap-2 p-2.5 rounded-md border border-border bg-muted/30">
              {isRemote ? <Globe size={13} className="text-primary shrink-0 mt-0.5" /> : <Terminal size={13} className="text-primary shrink-0 mt-0.5" />}
              <div className="min-w-0">
                <p className="text-[11px] font-medium text-foreground">{isRemote ? "Remote service" : "Local process"} · {(item.transport || "stdio").toUpperCase()}</p>
                <p className="mt-0.5 break-all font-mono text-[11px] text-muted-foreground">
                  {item.server_url || item.command_preview || "Declared in the bundle manifest."}
                </p>
              </div>
            </div>
          </section>

          {/* Requirements */}
          {(item.runtime || (item.required_env_keys || []).length > 0 || item.auth_strategy === "oauth") && (
            <section>
              <h3 className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground mb-2">Requirements</h3>
              <div className="flex flex-wrap gap-1.5">
                {item.runtime && (
                  <span className="inline-flex items-center rounded px-2 py-0.5 text-[11px] font-mono text-muted-foreground bg-muted border border-border">{item.runtime === "node" ? "Node.js" : "Python"}</span>
                )}
                {item.auth_strategy === "oauth" && (
                  <span className="inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11px] font-medium text-amber-700 dark:text-amber-300 bg-amber-500/10 border border-amber-500/20"><KeyRound size={10} /> OAuth authorization</span>
                )}
                {(item.required_env_keys || []).map((k) => (
                  <span key={k} className="inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11px] font-mono text-muted-foreground bg-muted border border-border"><KeyRound size={10} /> {k}</span>
                ))}
              </div>
            </section>
          )}

          {/* Tools preview */}
          {(item.tools_preview || []).length > 0 && (
            <section>
              <h3 className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground mb-2">Expected tools</h3>
              <div className="flex flex-wrap gap-1.5">
                {(item.tools_preview || []).map((t) => (
                  <span key={t} className="inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11px] font-mono text-muted-foreground bg-muted border border-border"><Wrench size={9} /> {t}</span>
                ))}
              </div>
            </section>
          )}

          {/* Install warnings (all) */}
          {(item.install_warnings || []).length > 0 && (
            <section>
              <h3 className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground mb-2">Install warnings</h3>
              <div className="space-y-1.5">
                {item.install_warnings.map((w, i) => (
                  <div key={i} className="flex items-start gap-2 p-2.5 rounded-md border border-amber-500/30 bg-amber-500/5">
                    <AlertTriangle size={12} className="text-amber-600 dark:text-amber-400 shrink-0 mt-0.5" />
                    <p className="text-[11px] text-amber-900 dark:text-amber-200 leading-relaxed">{w}</p>
                  </div>
                ))}
              </div>
            </section>
          )}

          {/* Tags */}
          {(item.tags || []).length > 0 && (
            <section>
              <h3 className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground mb-2">Tags</h3>
              <div className="flex flex-wrap gap-1.5">
                {item.tags.map((tag, i) => (
                  <span key={`${tag}-${i}`} className="inline-flex items-center gap-1 rounded px-2 py-0.5 text-[11px] font-mono text-muted-foreground bg-muted border border-border"><Tag size={9} /> {tag}</span>
                ))}
              </div>
            </section>
          )}

          {/* Publisher */}
          {(item.developer?.name || item.author) && (
            <section>
              <h3 className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground mb-2">Publisher</h3>
              <p className="text-xs text-foreground inline-flex items-center gap-1">
                {item.developer?.name || item.author}
                {item.developer?.verified && <ShieldCheck size={11} className="text-emerald-500" aria-label="Verified publisher" />}
              </p>
            </section>
          )}

          {/* Links */}
          {(item.homepage || item.docs_url || item.repository_url) && (
            <section>
              <h3 className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground mb-2">Links</h3>
              <div className="flex flex-col gap-1.5">
                {item.homepage && (<a href={item.homepage} target="_blank" rel="noreferrer noopener" className="text-xs text-primary hover:underline inline-flex items-center gap-1">Homepage <ExternalLink size={11} /></a>)}
                {item.docs_url && (<a href={item.docs_url} target="_blank" rel="noreferrer noopener" className="text-xs text-primary hover:underline inline-flex items-center gap-1">Documentation <ExternalLink size={11} /></a>)}
                {item.repository_url && (<a href={item.repository_url} target="_blank" rel="noreferrer noopener" className="text-xs text-primary hover:underline inline-flex items-center gap-1">Source repository <ExternalLink size={11} /></a>)}
              </div>
            </section>
          )}

          <section>
            <h3 className="text-[11px] font-bold uppercase tracking-wider text-muted-foreground mb-2">Install status</h3>
            <p className="text-xs text-muted-foreground">{item.installability_reason}</p>
          </section>
        </div>

        {/* Footer */}
        <div className="px-6 py-3 border-t border-border flex items-center justify-between gap-2 shrink-0 bg-muted/20">
          <span className="text-[10px] text-muted-foreground font-mono">{item.license || "No license declared"}</span>
          <div className="flex items-center gap-2">
            <button type="button" onClick={onClose} disabled={installing} className="px-3 py-1.5 text-xs text-muted-foreground hover:text-foreground disabled:opacity-50 cursor-pointer">Close</button>
            <button
              type="button"
              onClick={onInstall}
              disabled={!canInstall}
              title={item.installability_reason}
              className={[
                "inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-colors",
                canInstall ? "bg-primary text-primary-foreground hover:bg-primary/90 cursor-pointer" : "cursor-not-allowed bg-muted text-muted-foreground",
              ].join(" ")}
            >
              {installButton}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

export default CatalogExtensionDetailsModal;

"use client";

import React, { useEffect, useRef } from "react";
import {
  AlertCircle,
  CheckCircle2,
  Globe,
  KeyRound,
  Loader2,
  Puzzle,
  Settings,
  Terminal,
  X,
  XCircle,
} from "lucide-react";
import type {
  ExtensionCatalogItem,
  ExtensionInstallJobView,
} from "../_types/extensionCatalog";

/**
 * Install modal for a catalog extension.
 *
 * Unlike the skill install modal (synchronous, simulated phases), this
 * modal drives an ASYNCHRONOUS backend job and renders REAL progress
 * logs streamed via polling. It has three phases:
 *
 *   1. Confirmation (job === null): disclose what will run / connect,
 *      list install warnings and required credentials, ask to proceed.
 *   2. Running (job.status === "running"): live log console + progress.
 *   3. Terminal (success / failed): real banner; on success offers a
 *      "Configure & Activate" CTA that opens the MCP settings modal.
 *
 * The modal is a pure view: it never calls the API. The caller
 * (useExtensionCatalog) owns the fetch, polling, and job state.
 */
export interface CatalogExtensionInstallModalProps {
  open: boolean;
  item: ExtensionCatalogItem | null;
  /** null = confirmation phase; otherwise the live job view. */
  job: ExtensionInstallJobView | null;
  onClose: () => void;
  /** Starts the install (confirmation button). */
  onConfirm: () => void;
  /** Success CTA: open the MCP settings modal for the new server. */
  onConfigure?: (extensionId: string) => void;
}

const STAGES = ["Download & verify", "Install & register"] as const;

export function CatalogExtensionInstallModal({
  open,
  item,
  job,
  onClose,
  onConfirm,
  onConfigure,
}: CatalogExtensionInstallModalProps) {
  const logsEndRef = useRef<HTMLDivElement>(null);

  const isConfirm = open && job === null;
  const isRunning = job?.status === "running";
  const isSuccess = job?.status === "success";
  const isFailed = job?.status === "failed";
  const logs = job?.logs || [];

  // Auto-scroll the log console as new lines arrive.
  useEffect(() => {
    logsEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [logs.length]);

  // Escape closes only when not running.
  useEffect(() => {
    if (!open) return;
    const handler = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !isRunning) onClose();
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [open, isRunning, onClose]);

  if (!open || !item) return null;

  const displayName = item.display_name || item.name || item.id;
  const isRemote = item.transport === "http" || item.transport === "sse" || item.transport === "streamable-http";

  // Coarse progress derived from REAL log milestones (not a timer).
  const reachedInstall = logs.some((l) => l.includes("Installing bundle"));
  const stageIndex = isSuccess ? 2 : reachedInstall ? 1 : 0;
  const progressPct = isSuccess ? 100 : isFailed ? (reachedInstall ? 60 : 25) : reachedInstall ? 60 : 25;

  const headerTitle = isSuccess
    ? `Installed ${displayName}`
    : isFailed
    ? `Failed to install ${displayName}`
    : isRunning
    ? `Installing ${displayName} v${item.version}`
    : `Install ${displayName} v${item.version}`;

  const headerSubtitle = isSuccess
    ? "The server is registered. Configure credentials and activate it."
    : isFailed
    ? "The install failed. See the log for details."
    : isRunning
    ? "Downloading and installing. Dependency setup may take a few minutes."
    : "Review what this extension will do before installing.";

  return (
    <div role="dialog" aria-modal="true" aria-labelledby="ext-install-title" className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        type="button"
        aria-label="Close install modal"
        onClick={() => { if (!isRunning) onClose(); }}
        className="absolute inset-0 cursor-default bg-black/60 backdrop-blur-sm"
        tabIndex={-1}
      />
      <div className="relative z-10 flex w-full max-w-3xl flex-col overflow-hidden rounded-xl border bg-card shadow-2xl max-h-[90vh]">
        {/* Header */}
        <div className="flex items-start justify-between gap-4 border-b px-5 py-4">
          <div className="flex items-start gap-3">
            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary ring-1 ring-primary/20" aria-hidden="true">
              <Puzzle className="h-5 w-5" />
            </div>
            <div className="min-w-0">
              <h2 id="ext-install-title" className="text-sm font-semibold text-foreground">{headerTitle}</h2>
              <p className="mt-0.5 text-[11px] text-muted-foreground">{headerSubtitle}</p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={isRunning}
            aria-label="Close"
            className={["rounded-md p-1 text-muted-foreground transition-colors", isRunning ? "cursor-not-allowed opacity-40" : "hover:bg-muted hover:text-foreground"].join(" ")}
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto scrollbar-thin px-5 py-4 space-y-4">
          {/* ── Confirmation phase ─────────────────────────────── */}
          {isConfirm && (
            <>
              <div className="flex items-start gap-2 rounded-md border border-border bg-muted/30 p-3">
                {isRemote ? <Globe className="mt-0.5 h-4 w-4 shrink-0 text-primary" /> : <Terminal className="mt-0.5 h-4 w-4 shrink-0 text-primary" />}
                <div className="min-w-0">
                  <p className="text-[11px] font-semibold text-foreground">{isRemote ? "Connects to a remote service" : "Runs a local process"}</p>
                  <p className="mt-0.5 break-all font-mono text-[11px] text-muted-foreground">
                    {item.server_url || item.command_preview || "Declared in the bundle manifest."}
                  </p>
                </div>
              </div>

              {(item.required_env_keys || []).length > 0 && (
                <div className="flex items-start gap-2 rounded-md border border-border bg-muted/30 p-3">
                  <KeyRound className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
                  <div className="min-w-0">
                    <p className="text-[11px] font-semibold text-foreground">Credentials required after install</p>
                    <p className="mt-0.5 font-mono text-[11px] text-muted-foreground">{(item.required_env_keys || []).join(", ")}</p>
                  </div>
                </div>
              )}

              {(item.install_warnings || []).map((w, i) => (
                <div key={i} className="flex items-start gap-2 rounded-md border border-amber-500/20 bg-amber-500/5 p-3">
                  <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
                  <p className="text-[11px] leading-relaxed text-amber-900/80 dark:text-amber-200/70">{w}</p>
                </div>
              ))}

              <div className="flex items-start gap-2 rounded-md border border-amber-500/20 bg-amber-500/5 p-3">
                <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
                <p className="text-[11px] leading-relaxed text-amber-900/80 dark:text-amber-200/70">
                  Only install extensions from publishers you trust. The package is SHA-256 verified against the catalog, but installation still copies files to disk{item.install_kind === "bundle" ? " and runs dependency installers (pip/npm)" : ""}.
                </p>
              </div>
            </>
          )}

          {/* ── Running / terminal: progress + live logs ───────── */}
          {!isConfirm && (
            <>
              <div>
                <div className="mb-2 flex items-center justify-between text-xs">
                  <span className="font-medium text-foreground">
                    {isSuccess ? "Installation complete" : isFailed ? "Installation failed" : STAGES[Math.min(stageIndex, 1)]}
                  </span>
                  <span className="font-mono text-muted-foreground">{progressPct}%</span>
                </div>
                <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
                  <div
                    className={["h-full transition-all duration-500", isFailed ? "bg-destructive" : isSuccess ? "bg-emerald-500" : "bg-primary"].join(" ")}
                    style={{ width: `${progressPct}%` }}
                  />
                </div>
                <div className="mt-2 flex flex-wrap gap-1">
                  {STAGES.map((label, idx) => {
                    const done = idx < stageIndex || isSuccess;
                    const active = idx === stageIndex && isRunning;
                    return (
                      <span
                        key={label}
                        className={[
                          "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium",
                          done ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300" : active ? "bg-primary/10 text-primary" : "bg-muted text-muted-foreground",
                        ].join(" ")}
                      >
                        {done && <CheckCircle2 className="h-2.5 w-2.5" />}
                        {active && <Loader2 className="h-2.5 w-2.5 animate-spin" />}
                        {label}
                      </span>
                    );
                  })}
                </div>
              </div>

              {/* Live log console (real backend output). */}
              <div>
                <div className="mb-1 flex items-center justify-between">
                  <span className="text-[11px] font-semibold text-foreground">Install log</span>
                  <span className="text-[10px] text-muted-foreground">{logs.length} line{logs.length === 1 ? "" : "s"}</span>
                </div>
                <div className="max-h-64 overflow-y-auto rounded-md border bg-muted/30 p-2 font-mono text-[10px] leading-relaxed scrollbar-thin">
                  {logs.length === 0 && <p className="italic text-muted-foreground">Waiting for output...</p>}
                  {logs.map((line, idx) => (
                    <div key={idx} className={line.startsWith("[error]") ? "text-destructive" : "text-foreground"}>{line}</div>
                  ))}
                  <div ref={logsEndRef} />
                </div>
              </div>

              {isSuccess && job?.result?.success === true && (
                <div className="flex items-start gap-2 rounded-md border border-emerald-500/30 bg-emerald-500/5 p-3">
                  <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" />
                  <div className="min-w-0 flex-1">
                    <p className="text-[11px] font-semibold text-emerald-900 dark:text-emerald-200">{displayName} v{job.result.version}</p>
                    <p className="mt-0.5 text-[10px] text-emerald-900/70 dark:text-emerald-200/70">
                      Registered as “ready”. Configure credentials (if any) and activate it to expose its tools.
                    </p>
                  </div>
                </div>
              )}

              {isFailed && job?.result?.success === false && (
                <div className="flex items-start gap-2 rounded-md border border-destructive/30 bg-destructive/5 p-3">
                  <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-destructive" />
                  <div className="min-w-0 flex-1">
                    <p className="text-[11px] font-semibold text-destructive">{job.result.error}</p>
                    {job.result.code && <p className="mt-0.5 font-mono text-[10px] text-destructive/80">{job.result.code}</p>}
                  </div>
                </div>
              )}
            </>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between gap-2 border-t px-5 py-3">
          <div className="text-[10px] text-muted-foreground">
            {isConfirm
              ? "The install runs in the background; you can watch progress here."
              : isSuccess
              ? "Next: configure credentials and activate the server."
              : isFailed
              ? "Review the log above, then close to retry."
              : "Do not close this window while the install is running."}
          </div>
          <div className="flex items-center gap-2">
            {isSuccess && onConfigure && job?.result?.success === true && (
              <button
                type="button"
                onClick={() => onConfigure(job.result!.success === true ? job.result!.extensionId : item.id)}
                className="inline-flex items-center gap-1.5 rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground hover:bg-primary/90 transition-colors"
              >
                <Settings className="h-3.5 w-3.5" />
                Configure & Activate
              </button>
            )}
            <button
              type="button"
              onClick={isConfirm ? onConfirm : onClose}
              disabled={isRunning}
              className={[
                "rounded-md px-3 py-1.5 text-xs font-medium transition-colors",
                isRunning
                  ? "cursor-not-allowed border opacity-50"
                  : isConfirm
                  ? "bg-primary text-primary-foreground hover:bg-primary/90"
                  : isSuccess
                  ? "border bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-500/15"
                  : "border hover:bg-muted",
              ].join(" ")}
            >
              {isConfirm ? "Install" : isRunning ? "Installing..." : isSuccess ? "Done" : "Close"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

export default CatalogExtensionInstallModal;

// frontend/src/components/project/knowledge-base-panel.tsx

"use client";

/**
 * Knowledge Base panel for a single project.
 *
 * Talks to:
 *   GET    /api/projects/{id}/knowledge/files
 *   POST   /api/projects/{id}/knowledge/files          (multipart)
 *   DELETE /api/projects/{id}/knowledge/files?name=...
 *
 * The backend stores files under `<workspace>/.peldrun/knowledge/`,
 * which the agent reads with its file tools when the user asks
 * about them. Changes here apply on the next agent run — no
 * restart is needed.
 *
 * UI contract:
 *   - Provides a built-in drop zone (drag & drop + click-to-browse).
 *   - Exposes `uploadFiles()` / `refresh()` via forwardRef so the
 *     parent page can drive uploads from a full-page drop overlay.
 *   - The list refreshes after every successful upload / delete.
 *   - Upload skips with a per-file toast instead of failing the
 *     whole batch (matches the backend's `skipped` response).
 *   - Delete requires a confirm dialog, matching the settings
 *     page's existing UX.
 *   - All drag events on the panel's drop zone call
 *     `stopPropagation()` so the page-level overlay in
 *     `page.tsx` does not double-count the same drag.
 */

import React, {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  File as FileIcon,
  FileCode,
  FileImage,
  FileSpreadsheet,
  FileText,
  Loader2,
  Trash2,
  UploadCloud,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { useConfirmModal } from "@/components/ui/ConfirmModal";
import { showToast } from "@/components/ui/ToastNotification";

interface KnowledgeFile {
  name: string;
  path: string;
  size: number;
}

export interface KnowledgeBasePanelHandle {
  /** Programmatically upload a set of files (used by the page-level drop overlay). */
  uploadFiles: (files: File[]) => Promise<void>;
  /** Re-fetch the file list from the server. */
  refresh: () => Promise<void>;
}

const SKIP_REASONS: Record<string, string> = {
  exists: "already exists",
  too_large: "larger than 20 MB",
  limit_reached: "file limit reached",
  invalid_name: "invalid name",
};

/* ───────── File-kind classification (icon + tint) ───────── */

type FileKind = "text" | "code" | "image" | "sheet" | "other";

function getFileKind(name: string): FileKind {
  const ext = name.split(".").pop()?.toLowerCase() ?? "";
  if (["png", "jpg", "jpeg", "gif", "webp", "svg", "bmp"].includes(ext))
    return "image";
  if (
    [
      "json", "yaml", "yml", "toml", "xml",
      "js", "ts", "tsx", "jsx",
      "py", "go", "rs", "sh", "sql",
    ].includes(ext)
  )
    return "code";
  if (["csv", "xlsx", "xls", "tsv"].includes(ext)) return "sheet";
  if (["md", "txt", "rtf", "log"].includes(ext)) return "text";
  return "other";
}

const KIND_META: Record<
  FileKind,
  { Icon: LucideIcon; className: string; label: string }
> = {
  text: {
    Icon: FileText,
    className: "text-slate-500 dark:text-slate-300",
    label: "Text",
  },
  code: {
    Icon: FileCode,
    className: "text-blue-500 dark:text-blue-400",
    label: "Code",
  },
  image: {
    Icon: FileImage,
    className: "text-pink-500 dark:text-pink-400",
    label: "Image",
  },
  sheet: {
    Icon: FileSpreadsheet,
    className: "text-emerald-500 dark:text-emerald-400",
    label: "Sheet",
  },
  other: {
    Icon: FileIcon,
    className: "text-muted-foreground",
    label: "File",
  },
};

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/* ───────── Component ───────── */

export const KnowledgeBasePanel = forwardRef<
  KnowledgeBasePanelHandle,
  { projectId: string }
>(function KnowledgeBasePanel({ projectId }, ref) {
  const base = `/api/projects/${encodeURIComponent(projectId)}/knowledge/files`;
  const { confirm, ConfirmDialog } = useConfirmModal();
  const inputRef = useRef<HTMLInputElement>(null);
  const uploadingRef = useRef(false);

  const [files, setFiles] = useState<KnowledgeFile[]>([]);
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  const dragCounter = useRef(0);

  /* ── Data fetching ── */

  const refresh = useCallback(async () => {
    try {
      const res = await fetch(base, { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      setFiles(Array.isArray(data.files) ? data.files : []);
    } catch (err: any) {
      showToast.error("Could not load files", err?.message || "Unknown error");
    } finally {
      setLoading(false);
    }
  }, [base]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  /* ── Upload ── */

  const uploadFiles = useCallback(
    async (incoming: File[]) => {
      if (!incoming.length) return;
      if (uploadingRef.current) {
        showToast.error(
          "Upload in progress",
          "Please wait for the current upload to finish.",
        );
        return;
      }
      uploadingRef.current = true;
      setUploading(true);
      try {
        const form = new FormData();
        incoming.forEach((f) => form.append("files", f));
        const res = await fetch(base, { method: "POST", body: form });
        if (!res.ok) {
          const body = await res.json().catch(() => ({}));
          throw new Error(body.detail || `HTTP ${res.status}`);
        }
        const data = await res.json();
        const skipped: { name: string; reason: string }[] = data.skipped || [];
        if (data.files?.length) {
          showToast.success(
            "Files added",
            `${data.files.length} file(s) added to the knowledge base.`,
          );
        }
        if (skipped.length) {
          showToast.error(
            "Some files were skipped",
            skipped
              .map((s) => `${s.name}: ${SKIP_REASONS[s.reason] || s.reason}`)
              .join(", "),
          );
        }
        await refresh();
      } catch (err: any) {
        showToast.error(
          "Upload failed",
          err?.message || "Could not upload files.",
        );
      } finally {
        uploadingRef.current = false;
        setUploading(false);
        if (inputRef.current) inputRef.current.value = "";
      }
    },
    [base, refresh],
  );

  useImperativeHandle(
    ref,
    () => ({ uploadFiles, refresh }),
    [uploadFiles, refresh],
  );

  /* ── Delete ── */

  const handleDelete = async (file: KnowledgeFile) => {
    const ok = await confirm({
      title: "Remove file",
      description: `Remove ${file.name} from the knowledge base? The agent will no longer see it.`,
      variant: "danger",
      confirmText: "Remove",
    });
    if (!ok) return;
    try {
      const res = await fetch(
        `${base}?name=${encodeURIComponent(file.name)}`,
        { method: "DELETE" },
      );
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      await refresh();
    } catch (err: any) {
      showToast.error(
        "Delete failed",
        err?.message || "Could not remove the file.",
      );
    }
  };

  /* ── Drop-zone drag handling ──
   * stopPropagation() on all four events prevents the page-level
   * overlay (which also listens for drag events) from reacting to
   * drags that are clearly targeting this panel.
   */

  const handleDragEnter = (e: React.DragEvent) => {
    if (!e.dataTransfer.types.includes("Files")) return;
    e.preventDefault();
    e.stopPropagation();
    dragCounter.current += 1;
    setIsDragging(true);
  };

  const handleDragLeave = (e: React.DragEvent) => {
    if (!e.dataTransfer.types.includes("Files")) return;
    e.preventDefault();
    e.stopPropagation();
    dragCounter.current -= 1;
    if (dragCounter.current <= 0) {
      dragCounter.current = 0;
      setIsDragging(false);
    }
  };

  const handleDragOver = (e: React.DragEvent) => {
    if (!e.dataTransfer.types.includes("Files")) return;
    e.preventDefault();
    e.stopPropagation();
    e.dataTransfer.dropEffect = "copy";
  };

  const handleDrop = async (e: React.DragEvent) => {
    if (!e.dataTransfer.types.includes("Files")) return;
    e.preventDefault();
    e.stopPropagation();
    dragCounter.current = 0;
    setIsDragging(false);
    const dropped = Array.from(e.dataTransfer.files);
    if (dropped.length) await uploadFiles(dropped);
  };

  /* ── Derived values ── */

  const sortedFiles = useMemo(
    () =>
      [...files].sort((a, b) =>
        a.name.toLowerCase().localeCompare(b.name.toLowerCase()),
      ),
    [files],
  );
  const totalSize = useMemo(
    () => files.reduce((sum, f) => sum + (f.size || 0), 0),
    [files],
  );

  return (
    <div className="space-y-4">
      <input
        ref={inputRef}
        type="file"
        multiple
        className="hidden"
        onChange={(e) => {
          if (e.target.files) uploadFiles(Array.from(e.target.files));
        }}
      />

      {/* Drop zone */}
      <div
        onDragEnter={handleDragEnter}
        onDragLeave={handleDragLeave}
        onDragOver={handleDragOver}
        onDrop={handleDrop}
        onClick={() => !uploading && inputRef.current?.click()}
        role="button"
        tabIndex={0}
        aria-label="Upload files to knowledge base"
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            if (!uploading) inputRef.current?.click();
          }
        }}
        className={[
          "group relative flex flex-col items-center justify-center gap-2 bg-blue-50/60",
          "rounded-lg border-2 border-dashed px-6 py-8 cursor-pointer",
          "transition-all duration-200 focus:outline-none",
          "focus-visible:ring-2 focus-visible:ring-accent/40",
          isDragging
            ? "border-rb bg-accent/10 scale-[1.01]"
            : "border-muted hover:border-rb/60 hover:bg-blue-50/40",
          uploading ? "opacity-60 pointer-events-none" : "",
        ].join(" ")}
      >
        <div
          className={[
            "flex h-11 w-11 items-center justify-center rounded-full transition-colors",
            isDragging
              ? "bg-accent/20 text-accent"
              : "bg-muted text-muted-foreground group-hover:text-accent",
          ].join(" ")}
        >
          {uploading ? (
            <Loader2 size={20} className="animate-spin" />
          ) : (
            <UploadCloud size={20} />
          )}
        </div>
        <div className="text-center">
          <p className="text-sm font-medium">
            {uploading
              ? "Uploading…"
              : isDragging
                ? "Release to add files"
                : "Drag & drop files here"}
          </p>
          <p className="text-xs text-muted-foreground mt-0.5">
            or{" "}
            <span className="underline underline-offset-2 decoration-muted-foreground/50">
              click to browse
            </span>{" "}
            · Up to 20 MB per file
          </p>
        </div>
      </div>

      {/* List header */}
      <div className="flex items-center gap-2 text-xs text-muted-foreground">
        <span className="font-medium text-foreground">
          {files.length} file{files.length === 1 ? "" : "s"}
        </span>
        {files.length > 0 && (
          <>
            <span className="w-1 h-1 rounded-full bg-muted-foreground/40" />
            <span>{formatSize(totalSize)} total</span>
          </>
        )}
      </div>

      {/* File list */}
      {loading ? (
        <div className="flex items-center gap-2 px-1 text-sm text-muted-foreground">
          <Loader2 size={14} className="animate-spin" />
          Loading files…
        </div>
      ) : sortedFiles.length === 0 ? (
        <div className="rounded-lg border border-dashed border-muted px-4 py-6 text-center">
          <p className="text-sm text-muted-foreground">
            No files yet. Add specs, guidelines, or reference documents the
            agent should know about.
          </p>
        </div>
      ) : (
        <ul className="divide-y divide-border/60 overflow-hidden rounded-md border border-card bg-card shadow-sm">
          {sortedFiles.map((file) => {
            const kind = getFileKind(file.name);
            const { Icon, className: iconClass, label } = KIND_META[kind];
            return (
              <li
                key={file.path}
                className="group flex items-center gap-3 px-3.5 py-2.5 bg-custom transition-colors hover:bg-muted/40"
              >
                <div
                  className={[
                    "flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-muted/60",
                    iconClass,
                  ].join(" ")}
                >
                  <Icon size={15} />
                </div>
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm" title={file.path}>
                    {file.name}
                  </p>
                  <p className="text-[11px] text-muted-foreground">
                    {label} · {formatSize(file.size)}
                  </p>
                </div>
                <button
                  type="button"
                  aria-label={`Remove ${file.name}`}
                  onClick={() => handleDelete(file)}
                  className="rounded-md p-1.5 text-muted-foreground opacity-70 transition-all hover:bg-destructive/10 hover:text-destructive hover:opacity-100"
                >
                  <Trash2 size={15} />
                </button>
              </li>
            );
          })}
        </ul>
      )}

      <ConfirmDialog />
    </div>
  );
});

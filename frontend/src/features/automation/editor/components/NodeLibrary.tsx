// frontend/src/features/automation/editor/components/NodeLibrary.tsx

"use client";

/**
 * Sidebar listing every node type available in the catalog.
 *
 * Features
 * --------
 *   * Grouped by category, sorted by the category's `order`.
 *   * Live search over name, type id, category, and description.
 *   * Every item is draggable — dragging sets the node `type_id` on
 *     `dataTransfer` with the shared MIME type. The canvas reads it
 *     back in `onDrop` and creates a node at the cursor position.
 *
 * The component renders bare content; the enclosing layout is
 * responsible for the sidebar shell. This keeps it reusable in
 * tests and alternate layouts without a wrapper assumption.
 */

import {
  AlertCircle,
  Loader2,
  Search,
} from "lucide-react";
import { useMemo, useState, type DragEvent } from "react";

import { useNodeCatalog } from "../hooks/use-node-catalog";
import { DND_MIME_TYPE } from "../lib/drag-drop";
import {
  categoryColorClasses,
  getCategoryMeta,
} from "../registry/node-categories";
import { getNodeIcon } from "../registry/node-icons";
import type { NodeDefinition } from "../types";

export function NodeLibrary() {
  const { nodes, isLoading, isError, error, refetch } = useNodeCatalog();
  const [query, setQuery] = useState("");

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return nodes;
    return nodes.filter(
      (node) =>
        node.name.toLowerCase().includes(q) ||
        node.type_id.toLowerCase().includes(q) ||
        node.category.toLowerCase().includes(q) ||
        node.description.toLowerCase().includes(q),
    );
  }, [nodes, query]);

  const grouped = useMemo(() => {
    const map = new Map<string, NodeDefinition[]>();
    for (const node of filtered) {
      const list = map.get(node.category) ?? [];
      list.push(node);
      map.set(node.category, list);
    }
    return Array.from(map.entries()).sort(
      ([a], [b]) => getCategoryMeta(a).order - getCategoryMeta(b).order,
    );
  }, [filtered]);

  const handleDragStart = (event: DragEvent<HTMLDivElement>, typeId: string) => {
    event.dataTransfer.setData(DND_MIME_TYPE, typeId);
    event.dataTransfer.effectAllowed = "move";
  };

  if (isLoading) {
    return (
      <div className="flex items-center gap-2 text-xs text-muted-foreground px-1 py-2">
        <Loader2 size={12} className="animate-spin" />
        Loading catalog…
      </div>
    );
  }

  if (isError) {
    return (
      <div className="rounded-md border border-destructive/30 bg-destructive/5 p-2 space-y-2">
        <div className="flex items-start gap-1.5 text-xs text-destructive">
          <AlertCircle size={12} className="mt-0.5 shrink-0" />
          <span>Failed to load nodes.</span>
        </div>
        <button
          type="button"
          onClick={() => refetch()}
          className="text-[11px] underline text-muted-foreground hover:text-foreground"
        >
          Retry
        </button>
        {error && (
          <div className="text-[10px] text-muted-foreground leading-tight">
            {error.message}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="flex flex-col h-full min-h-0">
      <div className="shrink-0 space-y-2 mb-3">
        <div className="flex items-center justify-between">
          <div className="font-semibold text-foreground text-sm">Nodes</div>
          <span className="text-[10px] text-muted-foreground">
            {nodes.length} total
          </span>
        </div>
        <div className="relative">
          <Search
            size={12}
            className="absolute left-2 top-1/2 -translate-y-1/2 text-muted-foreground pointer-events-none"
          />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search nodes…"
            className="w-full pl-7 pr-2 py-1.5 bg-background border border-border rounded-md text-xs placeholder:text-muted-foreground focus:outline-none focus:ring-1 focus:ring-primary/40"
          />
        </div>
      </div>

      <div className="flex-1 min-h-0 overflow-y-auto -mr-1 pr-1 space-y-4">
        {grouped.length === 0 ? (
          <div className="text-xs text-muted-foreground text-center py-6">
            {query.trim()
              ? "No nodes match your search."
              : "No nodes registered in the catalog."}
          </div>
        ) : (
          grouped.map(([category, items]) => {
            const meta = getCategoryMeta(category);
            const colors = categoryColorClasses[meta.color];
            const Icon = meta.icon;
            return (
              <div key={category}>
                <div className="flex items-center gap-1.5 mb-1.5">
                  <Icon size={11} className={colors.text} />
                  <span
                    className={`text-[10px] uppercase tracking-wide font-semibold ${colors.text}`}
                  >
                    {meta.label}
                  </span>
                </div>
                <div className="space-y-1">
                  {items.map((node) => {
                    const NodeIcon = getNodeIcon(
                      node.type_id,
                      node.icon_name,
                      node.brand_color,
                    );
                    return (
                      <div
                        key={node.type_id}
                        draggable
                        onDragStart={(e) => handleDragStart(e, node.type_id)}
                        title={node.description}
                        className="group flex items-start gap-2 px-2 py-1.5 rounded-md border border-transparent hover:border-border hover:bg-muted/40 cursor-grab active:cursor-grabbing transition-colors"
                      >
                        <NodeIcon
                          size={13}
                          className="text-muted-foreground shrink-0 mt-0.5"
                        />
                        <div className="flex-1 min-w-0">
                          <div className="text-xs font-medium text-foreground truncate">
                            {node.name}
                          </div>
                          <div className="text-[10px] text-muted-foreground font-mono truncate">
                            {node.type_id}
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}

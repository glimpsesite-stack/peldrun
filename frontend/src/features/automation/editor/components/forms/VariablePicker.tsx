// frontend/src/features/automation/editor/components/forms/VariablePicker.tsx

"use client";

/**
 * Variable picker content — rendered inside a Radix Popover.
 *
 * This file is intentionally NOT responsible for:
 *   - positioning (Radix Popover.Content handles it)
 *   - outside-click handling (Radix Popover.Root handles it)
 *   - Escape-to-close (Radix handles it)
 *   - focus trapping (Radix handles it)
 *
 * Its only job is to list variables and report a selection.
 * Keeping it positioning-free is what lets us swap the popover
 * implementation later without touching this file.
 *
 * Search
 * ------
 * A single search box filters across all groups by field name,
 * description, or node label. Empty query shows everything grouped
 * by source node.
 */

import {
  ChevronRight,
  Search,
  Variable as VariableIcon,
} from "lucide-react";

import { useEffect, useMemo, useRef, useState } from "react";

import { useUpstreamVariables } from "../../hooks/use-upstream-variables";
import type { VariableGroup } from "../../lib/upstream-variables";

export interface VariablePickerContentProps {
  nodeId: string;
  onInsert: (template: string) => void;
}

export function VariablePickerContent({
  nodeId,
  onInsert,
}: VariablePickerContentProps) {
  const groups = useUpstreamVariables(nodeId);
  const [query, setQuery] = useState("");
  const [expandedNodeIds, setExpandedNodeIds] = useState<Set<string>>(
    () => {
      // Expand by default when there are only 1-2 groups.
      const init = new Set<string>();
      if (groups.length <= 2) {
        for (const g of groups) init.add(g.nodeId);
      }
      return init;
    },
  );
  const searchRef = useRef<HTMLInputElement>(null);

  // Focus the search box when the picker mounts. The parent
  // Popover.Content prevents Radix's own auto-focus, so we control
  // where focus lands.
  useEffect(() => {
    searchRef.current?.focus();
  }, []);

  const filteredGroups = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return groups;
    return groups
      .map((group) => ({
        ...group,
        fields: group.fields.filter(
          (f) =>
            f.name.toLowerCase().includes(q) ||
            (f.description ?? "").toLowerCase().includes(q) ||
            group.label.toLowerCase().includes(q),
        ),
      }))
      .filter((g) => g.fields.length > 0);
  }, [groups, query]);

  const toggleGroup = (id: string) => {
    setExpandedNodeIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  return (
    <div className="flex flex-col overflow-hidden">
      <div className="shrink-0 p-2 border-b border-border">
        <div className="relative">
          <Search
            size={12}
            className="absolute left-2 top-1/2 -translate-y-1/2 text-muted-foreground pointer-events-none"
          />
          <input
            ref={searchRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search variables…"
            className="w-full pl-7 pr-2 py-1.5 bg-background border border-border rounded text-xs focus:outline-none focus:ring-1 focus:ring-primary/40"
          />
        </div>
      </div>

      <div className="flex-1 overflow-y-auto py-1">
        {filteredGroups.length === 0 ? (
          <div className="px-3 py-6 text-center text-xs text-muted-foreground">
            {groups.length === 0
              ? "No upstream nodes yet. Connect a node to this one first."
              : "No variables match your search."}
          </div>
        ) : (
          filteredGroups.map((group) => (
            <VariableGroupSection
              key={group.nodeId}
              group={group}
              expanded={
                query.trim() !== "" ||
                expandedNodeIds.has(group.nodeId)
              }
              onToggle={() => toggleGroup(group.nodeId)}
              onInsert={onInsert}
            />
          ))
        )}
      </div>

      <div className="shrink-0 px-2 py-1.5 border-t border-border text-[10px] text-muted-foreground">
        Variables come from nodes that feed into this one.
      </div>
    </div>
  );
}

function VariableGroupSection({
  group,
  expanded,
  onToggle,
  onInsert,
}: {
  group: VariableGroup;
  expanded: boolean;
  onToggle: () => void;
  onInsert: (template: string) => void;
}) {
  return (
    <div>
      <button
        type="button"
        onClick={onToggle}
        className="w-full flex items-center gap-1.5 px-2 py-1.5 hover:bg-muted/50 text-left"
      >
        <ChevronRight
          size={11}
          className={`shrink-0 text-muted-foreground transition-transform ${
            expanded ? "rotate-90" : ""
          }`}
        />
        <span className="text-xs font-medium text-foreground truncate">
          {group.isTrigger ? "Trigger" : group.label}
        </span>
        <span className="text-[10px] text-muted-foreground font-mono truncate">
          {group.isTrigger ? "{{trigger}}" : `#${group.nodeId}`}
        </span>
        <span className="flex-1" />
        <span className="text-[10px] text-muted-foreground shrink-0">
          {group.fields.length}
        </span>
      </button>
      {expanded && (
        <div className="ml-4 border-l border-border/60">
          {group.fields.map((field) => (
            <button
              key={field.name}
              type="button"
              onClick={() => onInsert(field.template)}
              className="w-full text-left px-2 py-1.5 hover:bg-muted/50"
              title={field.description}
            >
              <div className="flex items-center gap-1.5">
                <VariableIcon
                  size={10}
                  className={`shrink-0 ${
                    field.warning
                      ? "text-amber-500"
                      : "text-muted-foreground"
                  }`}
                />
                <span
                  className={`text-xs font-mono truncate ${
                    field.warning
                      ? "text-amber-700 dark:text-amber-300"
                      : "text-foreground"
                  }`}
                >
                  {field.name}
                </span>
                {field.type && (
                  <span className="text-[9px] text-muted-foreground">
                    {field.type}
                  </span>
                )}
              </div>
              {field.description && (
                <div
                  className={`text-[10px] ml-4 leading-tight ${
                    field.warning
                      ? "text-amber-600 dark:text-amber-400"
                      : "text-muted-foreground"
                  }`}
                >
                  {field.description}
                </div>
              )}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

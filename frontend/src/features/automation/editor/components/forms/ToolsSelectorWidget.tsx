// frontend/src/features/automation/editor/components/forms/ToolsSelectorWidget.tsx

"use client";

/**
 * Widget for `array` fields on `agent.run`.
 *
 * The widget is parameterized by a `source` so the same component
 * services all three list-shaped parameters the executor exposes:
 *
 *   * `tools`       — `allowed_tools`. Supports the `__all__`
 *                     sentinel, which the executor expands to
 *                     every enabled tool at run time.
 *   * `skills`      — `skills`. No sentinel; ids are literal.
 *   * `mcp_servers` — `mcp_servers`. No sentinel; ids are literal.
 *
 * All three accept a free-form entry for ids that exist in the
 * backend registry but are not yet in the catalog. The selected
 * value is always a flat `string[]`, matching the executor's
 * `_extract_string_list` contract.
 */

import { Plus, Wrench, X } from "lucide-react";
import { useMemo, useState } from "react";

import {
  useAvailableMcpServers,
  useAvailableSkills,
  useAvailableTools,
  type AvailableItem,
} from "../../hooks/use-available-tools";

export type ArraySource = "tools" | "skills" | "mcp_servers";

export interface ToolsSelectorWidgetProps {
  value: unknown;
  onChange: (value: unknown) => void;
  placeholder?: string;
  /** Which parameter this field drives. Defaults to `"tools"`. */
  source?: ArraySource;
}

const ALL_SENTINEL = "__all__";

const SOURCE_LABELS: Record<
  ArraySource,
  {
    noun: string;
    emptyHint: string;
    customPlaceholder: string;
    allowAll: boolean;
  }
> = {
  tools: {
    noun: "tool",
    emptyHint:
      "No tool nodes are registered in the catalog yet. Add tool ids manually below.",
    customPlaceholder: "Add tool id (e.g. web.search)",
    allowAll: true,
  },
  skills: {
    noun: "skill",
    emptyHint:
      "No skill nodes are registered in the catalog yet. Add skill ids manually below.",
    customPlaceholder: "Add skill id (e.g. skill.example)",
    allowAll: false,
  },
  mcp_servers: {
    noun: "MCP server",
    emptyHint:
      "No MCP server nodes are registered in the catalog yet. Add server ids manually below.",
    customPlaceholder: "Add MCP server id (e.g. mcp.example)",
    allowAll: false,
  },
};

function readSelection(value: unknown): string[] {
  if (Array.isArray(value)) {
    return value.filter((v): v is string => typeof v === "string");
  }
  return [];
}

export function ToolsSelectorWidget({
  value,
  onChange,
  placeholder,
  source = "tools",
}: ToolsSelectorWidgetProps) {
  const { tools, isLoading: loadingTools, isError: errorTools } =
    useAvailableTools();
  const { skills, isLoading: loadingSkills, isError: errorSkills } =
    useAvailableSkills();
  const { servers, isLoading: loadingMcp, isError: errorMcp } =
    useAvailableMcpServers();

  const { items, isLoading, isError } = useMemo<{
    items: AvailableItem[];
    isLoading: boolean;
    isError: boolean;
  }>(() => {
    switch (source) {
      case "skills":
        return {
          items: skills,
          isLoading: loadingSkills,
          isError: errorSkills,
        };
      case "mcp_servers":
        return { items: servers, isLoading: loadingMcp, isError: errorMcp };
      case "tools":
      default:
        return {
          items: tools,
          isLoading: loadingTools,
          isError: errorTools,
        };
    }
  }, [
    source,
    tools,
    skills,
    servers,
    loadingTools,
    loadingSkills,
    loadingMcp,
    errorTools,
    errorSkills,
    errorMcp,
  ]);

  const cfg = SOURCE_LABELS[source];
  const selected = readSelection(value);
  const [custom, setCustom] = useState("");

  const isAll = cfg.allowAll && selected.includes(ALL_SENTINEL);
  const selectedSet = useMemo(() => new Set(selected), [selected]);

  const toggleAll = (next: boolean) => {
    if (!cfg.allowAll) return;
    onChange(next ? [ALL_SENTINEL] : []);
  };

  const toggleItem = (id: string) => {
    if (isAll) return;
    if (selectedSet.has(id)) {
      onChange(selected.filter((t) => t !== id));
    } else {
      onChange([...selected, id]);
    }
  };

  const removeItem = (id: string) => {
    onChange(selected.filter((t) => t !== id));
  };

  const addCustom = () => {
    const id = custom.trim();
    if (!id || isAll || selectedSet.has(id)) {
      setCustom("");
      return;
    }
    onChange([...selected, id]);
    setCustom("");
  };

  return (
    <div className="space-y-2">
      {cfg.allowAll && (
        <label className="flex items-center gap-2 text-xs cursor-pointer select-none">
          <input
            type="checkbox"
            checked={isAll}
            onChange={(e) => toggleAll(e.target.checked)}
            className="rounded border-border"
          />
          <span className="text-muted-foreground">
            Allow all enabled tools
            <span className="ml-1 text-[10px] italic">
              (expands to every tool at run time)
            </span>
          </span>
        </label>
      )}

      {!isAll && (
        <>
          {selected.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {selected.map((id) => (
                <span
                  key={id}
                  className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-muted text-[10px] font-mono text-foreground"
                >
                  <Wrench size={9} className="text-muted-foreground" />
                  <span className="truncate max-w-[180px]">{id}</span>
                  <button
                    type="button"
                    onClick={() => removeItem(id)}
                    className="text-muted-foreground hover:text-destructive"
                    aria-label={`Remove ${id}`}
                  >
                    <X size={9} />
                  </button>
                </span>
              ))}
            </div>
          )}

          {isLoading ? (
            <div className="text-[10px] text-muted-foreground">
              Loading {cfg.noun} list…
            </div>
          ) : isError ? (
            <div className="text-[10px] text-amber-700 dark:text-amber-300 italic">
              Could not load {cfg.noun} list from catalog. Use the field
              below to add ids manually.
            </div>
          ) : items.length === 0 ? (
            <div className="text-[10px] text-muted-foreground italic leading-tight">
              {cfg.emptyHint}
            </div>
          ) : (
            <div className="max-h-40 overflow-y-auto border border-border rounded-md p-1.5 space-y-0.5">
              {items.map((item) => {
                const isSelected = selectedSet.has(item.id);
                return (
                  <label
                    key={item.id}
                    className="flex items-start gap-2 text-xs cursor-pointer hover:bg-muted/40 px-1 py-0.5 rounded"
                    title={item.description ?? undefined}
                  >
                    <input
                      type="checkbox"
                      checked={isSelected}
                      onChange={() => toggleItem(item.id)}
                      className="rounded border-border mt-0.5"
                    />
                    <span className="flex-1 min-w-0">
                      <span className="block truncate">{item.label}</span>
                      <span className="block text-[9px] text-muted-foreground font-mono truncate">
                        {item.id}
                      </span>
                    </span>
                  </label>
                );
              })}
            </div>
          )}

          <div className="flex items-center gap-1">
            <input
              type="text"
              value={custom}
              onChange={(e) => setCustom(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  addCustom();
                }
              }}
              placeholder={placeholder ?? cfg.customPlaceholder}
              className="flex-1 px-2 py-1.5 bg-background border border-border rounded-md text-xs font-mono placeholder:text-muted-foreground focus:outline-none focus:ring-1 focus:ring-primary/40"
            />
            <button
              type="button"
              onClick={addCustom}
              disabled={!custom.trim()}
              className="shrink-0 p-1.5 rounded border border-border text-muted-foreground hover:text-foreground hover:bg-muted/50 disabled:opacity-40 disabled:cursor-not-allowed"
              aria-label={`Add ${cfg.noun} id`}
            >
              <Plus size={12} />
            </button>
          </div>
        </>
      )}
    </div>
  );
}

// frontend/src/features/automation/editor/hooks/use-available-tools.ts

"use client";

/**
 * Hooks enumerating the runtime resources consumed by `agent.run`:
 *
 *   * tools       → tool_registry ids  (GET /api/store/tools)
 *   * mcp_servers → MCP extension ids  (GET /api/store/extensions)
 *   * skills      → skill_manager ids  (GET /api/skills)
 *
 * Why NOT useNodeCatalog
 * ----------------------
 * The node catalog and these runtime registries use disjoint id
 * namespaces (`web.search` vs `web_search`). `agent.run`'s
 * `allowed_tools` / `skills` / `mcp_servers` are consumed directly
 * by the backend executors against these registries, so the picker
 * MUST surface the runtime ids — otherwise every selection would
 * fail at run time with "not found".
 *
 * Endpoints (see `backend/omweb/routers/store_rtr.py` +
 * `backend/omweb/routers/skills.py`):
 *
 *   GET /api/store/tools       → { status, tools: [...] }
 *   GET /api/store/extensions  → { status, extensions: [...] }
 *   GET /api/skills            → SkillSummary[]
 *
 * Each hook degrades gracefully to an empty list on network failure
 * or 404 (older deployments), so the widget can always fall back to
 * free-form entry.
 */

import { useCallback, useEffect, useState } from "react";

export interface AvailableItem {
  id: string;
  label: string;
  description: string | null;
}

interface BaseState {
  items: AvailableItem[];
  isLoading: boolean;
  isError: boolean;
  reload: () => void;
}

async function fetchJson(url: string): Promise<unknown> {
  try {
    const res = await fetch(url, {
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

function useRemoteList(
  url: string,
  parser: (json: unknown) => AvailableItem[],
): BaseState {
  const [items, setItems] = useState<AvailableItem[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [isError, setIsError] = useState(false);
  const [nonce, setNonce] = useState(0);

  const reload = useCallback(() => setNonce((n) => n + 1), []);

  useEffect(() => {
    let cancelled = false;
    setIsLoading(true);
    setIsError(false);
    (async () => {
      const json = await fetchJson(url);
      if (cancelled) return;
      if (json === null) {
        setIsError(true);
        setItems([]);
      } else {
        try {
          setItems(parser(json));
        } catch {
          setIsError(true);
          setItems([]);
        }
      }
      setIsLoading(false);
    })();
    return () => {
      cancelled = true;
    };
  }, [url, nonce, parser]);

  return { items, isLoading, isError, reload };
}

// ── Parsers ──────────────────────────────────────────────────────────

function parseTools(json: unknown): AvailableItem[] {
  // Shape: { status: "ok", tools: [...] }
  const tools =
    json && typeof json === "object" && "tools" in json
      ? (json as { tools?: unknown }).tools
      : null;
  if (!Array.isArray(tools)) return [];
  const out: AvailableItem[] = [];
  for (const t of tools) {
    if (!t || typeof t !== "object") continue;
    const r = t as Record<string, unknown>;
    if (r.is_enabled === false) continue;
    if (typeof r.id !== "string" || !r.id) continue;
    out.push({
      id: r.id,
      label: typeof r.name === "string" && r.name ? r.name : r.id,
      description:
        typeof r.description === "string" && r.description
          ? r.description
          : null,
    });
  }
  return out.sort((a, b) => a.label.localeCompare(b.label));
}

function parseMcpServers(json: unknown): AvailableItem[] {
  // Shape: { status: "ok", extensions: [...] }
  // `extension_registry.list_extensions()` may include non-MCP
  // entries. MCP servers are identified by the presence of a
  // `transport` field (stdio/http/sse/streamable-http) or an
  // explicit `is_mcp` / `type` marker. Anything else is skipped.
  const exts =
    json && typeof json === "object" && "extensions" in json
      ? (json as { extensions?: unknown }).extensions
      : null;
  if (!Array.isArray(exts)) return [];
  const out: AvailableItem[] = [];
  for (const e of exts) {
    if (!e || typeof e !== "object") continue;
    const r = e as Record<string, unknown>;
    if (typeof r.id !== "string" || !r.id) continue;
    const kind =
      typeof r.type === "string" ? r.type.toLowerCase() : "";
    const looksLikeMcp =
      kind === "mcp" ||
      kind === "mcp_server" ||
      kind === "mcp-server" ||
      r.is_mcp === true ||
      typeof r.transport === "string";
    if (!looksLikeMcp) continue;
    out.push({
      id: r.id,
      label: typeof r.name === "string" && r.name ? r.name : r.id,
      description:
        typeof r.description === "string" && r.description
          ? r.description
          : null,
    });
  }
  return out.sort((a, b) => a.label.localeCompare(b.label));
}

function parseSkills(json: unknown): AvailableItem[] {
  // Shape: SkillSummary[] (bare array — see store.ts contract).
  // Accepts a `{skills: [...]}` wrapper too, so a future router
  // refactor does not break this hook.
  const skills = Array.isArray(json)
    ? json
    : json && typeof json === "object" && "skills" in json
      ? (json as { skills?: unknown }).skills
      : null;
  if (!Array.isArray(skills)) return [];
  const out: AvailableItem[] = [];
  for (const s of skills) {
    if (!s || typeof s !== "object") continue;
    const r = s as Record<string, unknown>;
    if (typeof r.id !== "string" || !r.id) continue;
    // Exclude skills that cannot be assigned to an agent:
    //   * disabled          → not runnable
    //   * deprecated        → discouraged
    //   * agent_assignable === false → chat-only skill
    if (r.enabled === false) continue;
    if (r.is_deprecated === true) continue;
    if (r.agent_assignable === false) continue;
    out.push({
      id: r.id,
      label: typeof r.name === "string" && r.name ? r.name : r.id,
      description:
        typeof r.description === "string" && r.description
          ? r.description
          : null,
    });
  }
  return out.sort((a, b) => a.label.localeCompare(b.label));
}

// ── Public hooks ─────────────────────────────────────────────────────

export function useAvailableTools(): BaseState & {
  tools: AvailableItem[];
} {
  const { items, ...rest } = useRemoteList("/api/store/tools", parseTools);
  return { ...rest, items, tools: items };
}

export function useAvailableMcpServers(): BaseState & {
  servers: AvailableItem[];
} {
  const { items, ...rest } = useRemoteList(
    "/api/store/extensions",
    parseMcpServers,
  );
  return { ...rest, items, servers: items };
}

export function useAvailableSkills(): BaseState & {
  skills: AvailableItem[];
} {
  const { items, ...rest } = useRemoteList("/api/skills", parseSkills);
  return { ...rest, items, skills: items };
}

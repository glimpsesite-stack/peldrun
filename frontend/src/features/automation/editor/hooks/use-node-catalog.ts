// frontend/src/features/automation/editor/hooks/use-node-catalog.ts

"use client";

/**
 * Fetches the node catalog from `GET /api/automation/v2/nodes` and
 * exposes convenient lookup helpers.
 *
 * Caching strategy
 * ----------------
 * `staleTime: Infinity` because the catalog is fixed for the life
 * of a deployment — it changes only when the backend is redeployed
 * with new node definitions. Refetching on every mount wastes
 * requests and introduces flicker in the library panel.
 *
 * Returned shape
 * --------------
 *   * `nodes`         — flat list (stable reference while cached).
 *   * `categories`    — the backend's category list (may be empty).
 *   * `nodesByTypeId` — Map for O(1) lookup in adapters and UI.
 *   * `getNode(id)`   — memoized accessor; safe to put in `useEffect`
 *                       dependency arrays without causing re-renders.
 */

import { useQuery } from "@tanstack/react-query";

import { useMemo } from "react";

import { nodeCatalogApi } from "../api/client";
import { editorKeys } from "../api/query-keys";
import type { NodeDefinition } from "../types";

export interface UseNodeCatalogResult {
  nodes: NodeDefinition[];
  categories: string[];
  nodesByTypeId: Map<string, NodeDefinition>;
  getNode: (typeId: string) => NodeDefinition | null;
  isLoading: boolean;
  isError: boolean;
  error: Error | null;
  refetch: () => void;
}

export function useNodeCatalog(): UseNodeCatalogResult {
  const query = useQuery({
    queryKey: editorKeys.nodes.list(),
    queryFn: ({ signal }) => nodeCatalogApi.list({}, signal),
    staleTime: Infinity,
    gcTime: Infinity,
  });

  const nodesByTypeId = useMemo(() => {
    const map = new Map<string, NodeDefinition>();
    if (query.data?.nodes) {
      for (const node of query.data.nodes) {
        map.set(node.type_id, node);
      }
    }
    return map;
  }, [query.data]);

  const getNode = useMemo(
    () => (typeId: string) => nodesByTypeId.get(typeId) ?? null,
    [nodesByTypeId],
  );

  return {
    nodes: query.data?.nodes ?? [],
    categories: query.data?.categories ?? [],
    nodesByTypeId,
    getNode,
    isLoading: query.isLoading,
    isError: query.isError,
    error: query.error as Error | null,
    refetch: query.refetch,
  };
}

// frontend/src/app/automations/contacts/page.tsx

"use client";

/**
 * Contacts list.
 *
 * Every contact the platform has resolved from an inbound message.
 * Contacts may be merged (one contact absorbing another); merged
 * targets are visible in the detail view via the "merged into"
 * field. This list is read-only — contacts are created by the
 * backend when a connector receives a message.
 */

import { useState } from "react";
import Link from "next/link";
import { Users, ChevronRight, Search, Filter } from "lucide-react";
import { getNodeIcon } from "@/features/automation/editor/registry/node-icons";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { useContacts } from "@/features/automation/api/hooks";
import type { ContactListQuery } from "@/features/automation/api/client";
import {
  formatRelativeTime,
  truncateId,
} from "@/features/automation/lib/format";

type ContactQuery = ContactListQuery;

export default function ContactsPage() {
  const [includeMerged, setIncludeMerged] = useState(false);
  const [search, setSearch] = useState("");
  const [identityFilter, setIdentityFilter] = useState("all");

  const query: ContactQuery = {
    include_merged: includeMerged,
    limit: 100,
  };

  const { data, isLoading, error, refetch } = useContacts(query);

  const items = data?.items ?? [];

  const filteredItems = items.filter((c) => {
    // 1. Search by name or ID
    const q = search.toLowerCase();
    const matchesSearch =
      (c.display_name?.toLowerCase() || "").includes(q) ||
      c.contact_id.toLowerCase().includes(q) ||
      c.identities.some((id) => id.value.toLowerCase().includes(q));

    if (!matchesSearch) return false;

    // 2. Filter by identity kind (e.g., telegram, email)
    if (identityFilter !== "all") {
      if (!c.identities.some((id) => id.kind === identityFilter)) {
        return false;
      }
    }

    return true;
  });

  const uniqueKinds = Array.from(
    new Set(items.flatMap((c) => c.identities.map((id) => id.kind)))
  );

  return (
    <div className="container mx-auto px-4 py-8 max-w-5xl">
      <div className="mb-6">
        <h1 className="text-2xl font-bold flex items-center gap-2">
          <Users className="text-primary" size={22} />
          Contacts
        </h1>
        <p className="text-muted-foreground text-sm mt-1">
          People the platform has resolved from inbound messages.
        </p>
      </div>

      <div className="flex flex-wrap items-center gap-3 mb-4 bg-muted/30 p-2 rounded-lg border border-border">
        <div className="relative flex-1 min-w-[200px]">
          <Search size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground" />
          <input
            type="text"
            placeholder="Search name, ID, or identity..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="w-full pl-8 pr-3 py-1.5 bg-background border border-border rounded-md text-sm focus:outline-none focus:ring-1 focus:ring-primary/40"
          />
        </div>

        <div className="flex items-center gap-1.5">
          <Filter size={12} className="text-muted-foreground" />
          <select
            value={identityFilter}
            onChange={(e) => setIdentityFilter(e.target.value)}
            className="h-8 px-2 bg-background border border-border rounded-md text-sm"
          >
            <option value="all">All Identities</option>
            {uniqueKinds.map((k) => (
              <option key={k} value={k}>{k}</option>
            ))}
          </select>
        </div>

        <label className="flex items-center gap-1.5 text-xs cursor-pointer select-none bg-background px-2 py-1.5 rounded-md border border-border">
          <input
            type="checkbox"
            checked={includeMerged}
            onChange={(e) => setIncludeMerged(e.target.checked)}
          />
          Include merged
        </label>

        <div className="ml-auto text-xs text-muted-foreground">
          {filteredItems.length} contact{filteredItems.length === 1 ? "" : "s"}
        </div>
      </div>

      {isLoading && (
        <div className="space-y-2">
          {Array.from({ length: 3 }).map((_, i) => (
            <Skeleton key={i} className="h-16 w-full" />
          ))}
        </div>
      )}

      {error && (
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">Failed to load contacts.</strong>
          <p className="text-muted-foreground mt-1">
            {error instanceof Error ? error.message : "Unknown error"}
          </p>
          <Button
            size="sm"
            variant="outline"
            onClick={() => refetch()}
            className="mt-2"
          >
            Retry
          </Button>
        </div>
      )}

      {!isLoading && !error && items.length === 0 && (
        <div className="text-center py-16 bg-muted/30 border border-border rounded-lg">
          <Users
            size={40}
            className="mx-auto text-muted-foreground mb-3 opacity-50"
          />
          <h3 className="text-lg font-semibold mb-1">No contacts yet</h3>
          <p className="text-sm text-muted-foreground">
            Contacts appear here when a connector receives a message
            from a sender the platform has not seen before.
          </p>
        </div>
      )}

      {!isLoading && !error && filteredItems.length === 0 && (
        <div className="text-center py-16 bg-muted/30 border border-border rounded-lg">
          <Search size={40} className="mx-auto text-muted-foreground mb-3 opacity-50" />
          <h3 className="text-lg font-semibold mb-1">No contacts match</h3>
          <p className="text-sm text-muted-foreground">Try adjusting your search or filters.</p>
        </div>
      )}

      {!isLoading && !error && filteredItems.length > 0 && (
        <div className="border border-border rounded-lg divide-y divide-border">
          {filteredItems.map((c) => (
            <Link
              key={c.contact_id}
              href={`/automations/contacts/${c.contact_id}`}
              className="flex items-center gap-3 px-3 py-2.5 hover:bg-muted/30 transition-colors"
            >
              <div className="flex-1 min-w-0">
                <div className="flex items-center gap-2 mb-0.5 flex-wrap">
                  <span className="font-medium text-sm">
                    {c.display_name ?? "(unnamed)"}
                  </span>
                  {c.merged_into && (
                    <Badge variant="warning">merged</Badge>
                  )}
                </div>
                <div className="text-xs text-muted-foreground space-x-3">
                  <span className="font-mono">
                    {truncateId(c.contact_id, 8)}
                  </span>
                  <span>
                    created {formatRelativeTime(c.created_at)}
                  </span>
                  {c.identities.length > 0 && (
                    <span>
                      {c.identities.length}{" "}
                      {c.identities.length === 1
                        ? "identity"
                        : "identities"}
                    </span>
                  )}
                </div>
                {c.identities.length > 0 && (
                  <div className="flex items-center gap-2 mt-1 text-xs text-muted-foreground">
                    {c.identities.slice(0, 2).map((id, i) => {
                      const IdentityIcon = getNodeIcon(undefined, id.kind);
                      return (
                        <span
                          key={`${id.kind}-${i}`}
                          className="inline-flex items-center gap-1"
                        >
                          <IdentityIcon size={12} className="text-muted-foreground" />
                          {id.kind}: {id.value.slice(0, 24)}
                        </span>
                      );
                    })}
                    {c.identities.length > 2 && (
                      <span>+{c.identities.length - 2} more</span>
                    )}
                  </div>
                )}
              </div>
              <ChevronRight
                size={14}
                className="text-muted-foreground shrink-0"
              />
            </Link>
          ))}
        </div>
      )}
    </div>
  );
}

// frontend/src/app/projects/[projectId]/automation/contacts/page.tsx

"use client";

/**
 * Project-scoped contacts list.
 *
 * Filters `list_contacts?project_id=<current>`. Every contact the
 * project's automations have resolved appears here (typically the
 * senders of inbound messages). The detail view lives at
 * `/automations/contacts/[contactId]` — the contact record itself
 * is global; only the association with this project is scoped.
 */

import { useState } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import {
  Users,
  ChevronRight,
  Mail,
  MessageCircle,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { useContacts } from "@/features/automation/api/hooks";
import {
  formatRelativeTime,
  truncateId,
} from "@/features/automation/lib/format";

export default function ProjectContactsPage() {
  const params = useParams();
  const projectId = params.projectId as string;

  const [includeMerged, setIncludeMerged] = useState(false);

  const { data, isLoading, error, refetch } = useContacts({
    project_id: projectId,
    include_merged: includeMerged,
    limit: 100,
  });

  const items = data?.items ?? [];

  return (
    <div className="container mx-auto px-4 py-6 max-w-5xl">
      <div className="mb-6">
        <h1 className="text-xl font-bold flex items-center gap-2">
          <Users className="text-primary" size={20} />
          Contacts
        </h1>
        <p className="text-muted-foreground text-sm mt-1">
          People this project has resolved from inbound messages.
        </p>
      </div>

      <div className="flex items-center gap-2 mb-4">
        <label className="flex items-center gap-1.5 text-xs cursor-pointer select-none">
          <input
            type="checkbox"
            checked={includeMerged}
            onChange={(e) => setIncludeMerged(e.target.checked)}
          />
          Include merged stubs
        </label>
        <div className="ml-auto text-xs text-muted-foreground">
          {items.length} contact{items.length === 1 ? "" : "s"}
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
          <p className="text-sm text-muted-foreground max-w-md mx-auto">
            Contacts appear when this project&apos;s automations receive
            messages from senders the platform has not seen before.
          </p>
        </div>
      )}

      {!isLoading && !error && items.length > 0 && (
        <div className="border border-border rounded-lg divide-y divide-border">
          {items.map((c) => (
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
                  {c.merged_into && <Badge variant="warning">merged</Badge>}
                </div>
                <div className="text-xs text-muted-foreground space-x-3">
                  <span className="font-mono">
                    {truncateId(c.contact_id, 8)}
                  </span>
                  <span>created {formatRelativeTime(c.created_at)}</span>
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
                    {c.identities.slice(0, 2).map((id, i) => (
                      <span
                        key={`${id.kind}-${i}`}
                        className="inline-flex items-center gap-1"
                      >
                        {id.kind === "email" ? (
                          <Mail size={10} />
                        ) : (
                          <MessageCircle size={10} />
                        )}
                        {id.kind}: {id.value.slice(0, 24)}
                      </span>
                    ))}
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

// frontend/src/app/automations/contacts/[contactId]/page.tsx

"use client";

/**
 * Contact detail page.
 *
 * Read-only. Shows the contact's display name, the resolved channel
 * identities, and (when present) the "merged into" link. Merged
 * targets are also reachable from here so operators can trace
 * where a legacy identity now points.
 */

import { useParams } from "next/navigation";
import Link from "next/link";
import {
  ArrowLeft,
  User,
  Mail,
  MessageCircle,
  GitMerge,
  Clock,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useContact } from "@/features/automation/api/hooks";
import { getNodeIcon } from "@/features/automation/editor/registry/node-icons";
import {
  formatDateTime,
  formatRelativeTime,
  truncateId,
} from "@/features/automation/lib/format";
import type { ContactIdentity } from "@/features/automation/types";

function IdentityIcon({ kind }: { kind: string }) {
  // Attempt to load custom brand icon (e.g. telegram.svg).
  // Falls back to the generic Cog icon if not found.
  const DynamicIcon = getNodeIcon(undefined, kind);
  return <DynamicIcon size={14} className="text-muted-foreground" />;
}

function IdentityRow({ identity }: { identity: ContactIdentity }) {
  return (
    <div className="flex items-center gap-2 px-3 py-2 border border-border rounded-md bg-card">
      <span className="text-muted-foreground shrink-0">
        <IdentityIcon kind={identity.kind} />
      </span>
      <span className="text-xs font-mono text-muted-foreground uppercase shrink-0">
        {identity.kind}
      </span>
      <span className="flex-1 min-w-0 font-mono text-xs truncate">
        {identity.value}
      </span>
      {identity.verified && (
        <span className="text-[10px] text-emerald-600 dark:text-emerald-400 shrink-0">
          verified
        </span>
      )}
      {identity.disabled && (
        <span className="text-[10px] text-muted-foreground shrink-0">
          disabled
        </span>
      )}
    </div>
  );
}

export default function ContactDetailPage() {
  const params = useParams();
  const contactId = params.contactId as string;

  const { data: contact, isLoading, error, refetch } = useContact(contactId);

  if (isLoading) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-2xl space-y-3">
        <Skeleton className="h-6 w-40" />
        <Skeleton className="h-20 w-full" />
      </div>
    );
  }

  if (error || !contact) {
    return (
      <div className="container mx-auto px-4 py-8 max-w-2xl">
        <Link
          href="/automations/contacts"
          className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
        >
          <ArrowLeft size={12} /> Back to contacts
        </Link>
        <div className="p-4 bg-destructive/10 border border-destructive/30 rounded-lg text-sm">
          <strong className="text-destructive">Failed to load contact.</strong>
          <p className="text-muted-foreground mt-1">
            {error instanceof Error ? error.message : "Not found"}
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
      </div>
    );
  }

  return (
    <div className="container mx-auto px-4 py-8 max-w-2xl">
      <Link
        href="/automations/contacts"
        className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1 mb-4"
      >
        <ArrowLeft size={12} /> Back to contacts
      </Link>

      <div className="mb-6">
        <div className="flex items-center gap-2 mb-1">
          <User size={18} className="text-primary" />
          <h1 className="text-xl font-bold">
            {contact.display_name ?? "(unnamed)"}
          </h1>
        </div>
        <div className="text-xs text-muted-foreground font-mono">
          {contact.contact_id}
        </div>
      </div>

      {/* Merge link */}
      {contact.merged_into && (
        <div className="mb-4 p-3 border border-amber-500/30 bg-amber-500/5 rounded-md text-sm flex items-start gap-2">
          <GitMerge
            size={14}
            className="text-amber-500 shrink-0 mt-0.5"
          />
          <div>
            <p className="font-medium text-amber-700 dark:text-amber-300">
              This contact was merged
            </p>
            <p className="text-muted-foreground text-xs mt-0.5">
              Its identities now point to{" "}
              <Link
                href={`/automations/contacts/${contact.merged_into}`}
                className="text-primary hover:underline font-mono"
              >
                {truncateId(contact.merged_into, 10)}
              </Link>
              .
            </p>
          </div>
        </div>
      )}

      {/* Identities */}
      <section className="mb-6">
        <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider mb-2">
          Identities
        </h2>
        {contact.identities.length === 0 ? (
          <p className="text-xs text-muted-foreground italic">
            No channel identities recorded.
          </p>
        ) : (
          <div className="space-y-1.5">
            {contact.identities.map((identity, i) => (
              <IdentityRow
                key={`${identity.kind}-${i}`}
                identity={identity}
              />
            ))}
          </div>
        )}
      </section>

      {/* Metadata */}
      <section className="mb-6">
        <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider mb-2">
          Metadata
        </h2>
        <div className="grid grid-cols-2 gap-2 text-sm">
          <div className="border border-border rounded-md p-3">
            <div className="text-xs text-muted-foreground mb-1">
              Consent state
            </div>
            <div className="font-medium">
              {contact.consent_state ?? "—"}
            </div>
          </div>
          <div className="border border-border rounded-md p-3">
            <div className="text-xs text-muted-foreground mb-1">
              Project
            </div>
            <div className="font-medium">
              {contact.project_id ? (
                <Link
                  href={`/projects/${contact.project_id}/automation`}
                  className="hover:underline font-mono text-xs"
                >
                  {truncateId(contact.project_id, 10)}
                </Link>
              ) : (
                "—"
              )}
            </div>
          </div>
          <div className="border border-border rounded-md p-3">
            <div className="text-xs text-muted-foreground mb-1 flex items-center gap-1">
              <Clock size={10} /> Created
            </div>
            <div
              className="font-medium text-xs"
              title={formatDateTime(contact.created_at)}
            >
              {formatRelativeTime(contact.created_at)}
            </div>
          </div>
          <div className="border border-border rounded-md p-3">
            <div className="text-xs text-muted-foreground mb-1 flex items-center gap-1">
              <Clock size={10} /> Updated
            </div>
            <div
              className="font-medium text-xs"
              title={formatDateTime(contact.updated_at)}
            >
              {formatRelativeTime(contact.updated_at)}
            </div>
          </div>
        </div>
      </section>

      {Object.keys(contact.metadata ?? {}).length > 0 && (
        <section>
          <h2 className="text-sm font-semibold text-muted-foreground uppercase tracking-wider mb-2">
            Extra metadata
          </h2>
          <pre className="p-3 bg-muted/30 border border-border rounded-md text-xs overflow-x-auto">
            {JSON.stringify(contact.metadata, null, 2)}
          </pre>
        </section>
      )}
    </div>
  );
}

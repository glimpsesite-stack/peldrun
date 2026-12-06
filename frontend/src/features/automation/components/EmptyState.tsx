// frontend/src/features/automation/components/EmptyState.tsx

"use client";

/**
 * Canonical empty-state block used across the automation UI.
 *
 * Before this component existed, every list page hand-rolled its
 * own "no data" panel — same shape, slightly different spacing and
 * typography. Centralizing it here keeps the visual rhythm
 * consistent and reduces the surface area of future tweaks.
 *
 * Props
 * -----
 *   icon        — Lucide icon component (rendered large, muted).
 *   title       — one-line headline.
 *   description — optional secondary text (wraps, constrained width).
 *   action      — optional CTA button/link.
 *   compact     — reduce vertical padding for use inside denser
 *                 containers (e.g. a tab panel inside a detail page).
 */

import React from "react";

interface Props {
  icon: React.ComponentType<{ size?: number; className?: string }>;
  title: string;
  description?: React.ReactNode;
  action?: React.ReactNode;
  compact?: boolean;
  className?: string;
}

export function EmptyState({
  icon: Icon,
  title,
  description,
  action,
  compact = false,
  className,
}: Props) {
  return (
    <div
      className={`text-center ${
        compact ? "py-8" : "py-16"
      } bg-muted/30 border border-border rounded-lg ${
        className ?? ""
      }`}
    >
      <Icon
        size={compact ? 28 : 40}
        className="mx-auto text-muted-foreground mb-3 opacity-50"
      />
      <h3
        className={`${
          compact ? "text-base" : "text-lg"
        } font-semibold mb-1`}
      >
        {title}
      </h3>
      {description && (
        <p
          className={`text-sm text-muted-foreground ${
            compact ? "max-w-sm" : "max-w-md"
          } mx-auto ${action ? "mb-4" : ""}`}
        >
          {description}
        </p>
      )}
      {action}
    </div>
  );
}

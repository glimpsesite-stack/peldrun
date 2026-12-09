// frontend/src/features/automation/editor/registry/node-categories.ts

/**
 * Visual metadata for each node category.
 *
 * The backend exposes `NodeDefinition.category` as a free-form string
 * (currently `"core"`; future values will be `"communication"`,
 * `"integration"`, `"ai"`, `"advanced"`). This map defines how each
 * category is labelled, coloured, and iconified in the UI.
 *
 * Unknown categories fall back to a neutral slate + Cog combination
 * via `getCategoryMeta`, so adding a category server-side never breaks
 * the library panel.
 */

import {
  Cog,
  Globe,
  MessageSquare,
  Play,
  Sparkles,
  Wrench,
  Zap,
  type LucideIcon,
} from "lucide-react";

export interface NodeCategoryMeta {
  /** Human-readable label used in section headers. */
  label: string;
  /**
   * Semantic colour token. Mapped to real Tailwind classes by the
   * consumer; kept as a name here so theming can change independently.
   */
  color: "slate" | "blue" | "green" | "purple" | "pink" | "orange";
  icon: LucideIcon;
  /** Sort order in the sidebar. Lower numbers appear first. */
  order: number;
}

export const nodeCategories: Record<string, NodeCategoryMeta> = {
  trigger: {
    label: "Trigger",
    color: "green",
    icon: Play,
    order: 5,
  },
  core: {
    label: "Core",
    color: "blue",
    icon: Cog,
    order: 10,
  },
  integration: {
    label: "Integration",
    color: "purple",
    icon: Globe,
    order: 20,
  },
  communication: {
    label: "Communication",
    color: "green",
    icon: MessageSquare,
    order: 30,
  },
  ai: {
    label: "AI",
    color: "pink",
    icon: Sparkles,
    order: 40,
  },
  tools: {
    label: "Tools",
    color: "orange",
    icon: Wrench,
    order: 50,
  },
  advanced: {
    label: "Advanced",
    color: "orange",
    icon: Zap,
    order: 90,
  },
};

const FALLBACK: NodeCategoryMeta = {
  label: "Other",
  color: "slate",
  icon: Cog,
  order: 999,
};

/**
 * Returns category metadata, or a neutral fallback for unregistered
 * categories. Never throws.
 */
export function getCategoryMeta(category: string | undefined): NodeCategoryMeta {
  if (!category) return FALLBACK;
  return nodeCategories[category] ?? { ...FALLBACK, label: category };
}

/**
 * Tailwind class fragments keyed by category colour. Consumers use
 * these to style badges, dots, and backgrounds. Kept here — not in
 * component files — so palette changes are one edit.
 */
export const categoryColorClasses: Record<
  NodeCategoryMeta["color"],
  { bg: string; text: string; border: string; ring: string }
> = {
  slate: {
    bg: "bg-slate-500/10",
    text: "text-slate-600 dark:text-slate-300",
    border: "border-slate-500/30",
    ring: "ring-slate-500/40",
  },
  blue: {
    bg: "bg-blue-500/10",
    text: "text-blue-600 dark:text-blue-300",
    border: "border-blue-500/30",
    ring: "ring-blue-500/40",
  },
  green: {
    bg: "bg-emerald-500/10",
    text: "text-emerald-600 dark:text-emerald-300",
    border: "border-emerald-500/30",
    ring: "ring-emerald-500/40",
  },
  purple: {
    bg: "bg-purple-500/10",
    text: "text-purple-600 dark:text-purple-300",
    border: "border-purple-500/30",
    ring: "ring-purple-500/40",
  },
  pink: {
    bg: "bg-pink-500/10",
    text: "text-pink-600 dark:text-pink-300",
    border: "border-pink-500/30",
    ring: "ring-pink-500/40",
  },
  orange: {
    bg: "bg-orange-500/10",
    text: "text-orange-600 dark:text-orange-300",
    border: "border-orange-500/30",
    ring: "ring-orange-500/40",
  },
};

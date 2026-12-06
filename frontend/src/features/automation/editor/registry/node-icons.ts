// frontend/src/features/automation/editor/registry/node-icons.ts

/**
 * Mapping from `type_id` to a Lucide icon component.
 *
 * The map is consulted by `NodeShell` (rendering the node header) and
 * by `NodeLibrary` (rendering the sidebar entries). Unknown `type_id`s
 * fall back to `Cog` so that a newly published backend node still
 * renders — it just loses its custom icon until the map is updated.
 *
 * Icons are intentionally grouped by domain (Core / Communication /
 * Integration / AI / Advanced) so that adding a new integration is a
 * one-line edit in the relevant block, not a search through the file.
 */

import {
  Clock,
  Cog,
  GitBranch,
  GitMerge,
  Globe,
  Mail,
  Play,
  Repeat,
  Send,
  Sparkles,
  Square,
  UserCheck,
  Wand2,
  type LucideIcon,
} from "lucide-react";

const DEFAULT_ICON: LucideIcon = Cog;

export const nodeIcons: Record<string, LucideIcon> = {
  // ── Core ──────────────────────────────────────────────────────────
  "core.trigger.start": Play,
  "core.condition": GitBranch,
  "core.transform": Wand2,
  "core.delay": Clock,
  "core.approval": UserCheck,
  "core.merge": GitMerge,
  "core.loop": Repeat,
  "core.end": Square,

  // ── Integration ───────────────────────────────────────────────────
  "http.request": Globe,

  // ── Communication ─────────────────────────────────────────────────
  "telegram.sendMessage": Send,
  "email.send": Mail,

  // ── AI ────────────────────────────────────────────────────────────
  "ai.task": Sparkles,
};

/**
 * Returns the icon for a `type_id`, or `Cog` when the type is not
 * registered yet. Never throws — unknown types must still render.
 */
export function getNodeIcon(typeId: string | undefined): LucideIcon {
  if (!typeId) return DEFAULT_ICON;
  return nodeIcons[typeId] ?? DEFAULT_ICON;
}

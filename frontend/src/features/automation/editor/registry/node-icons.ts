// frontend/src/features/automation/editor/registry/node-icons.tsx

import {
  BookOpen,
  Bot,
  Clock,
  Cog,
  GitBranch,
  GitMerge,
  Globe,
  Mail,
  Play,
  Repeat,
  Search,
  Send,
  Server,
  Sparkles,
  Square,
  UserCheck,
  Wand2,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import * as React from "react";

import { Icon } from "@/components/Icon/Icon";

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
  "agent.run": Bot,

  // ── Tools ─────────────────────────────────────────────────────────
  "web.search": Search,
  "tools.provider": Wrench,
  "skills.provider": BookOpen,
  "mcp.provider": Server,
};

export interface NodeIconProps {
  size?: number | string;
  className?: string;
  style?: React.CSSProperties;
}

export type NodeIconComponent = React.FC<NodeIconProps>;

/**
 * Returns the icon for a `type_id`, or a custom brand icon when
 * `iconName` is provided by the backend definition.
 */
export function getNodeIcon(
  typeId: string | undefined,
  iconName?: string,
  brandColor?: string,
): NodeIconComponent {
  // Create style object only if brandColor is provided
  const colorStyle = brandColor ? { color: brandColor } : undefined;

  // Custom brand icon path: delegate to the shared <Icon> component.
  if (iconName) {
    const CustomNodeIcon: NodeIconComponent = ({ size, className, style }) => {
      // Use React.createElement to avoid JSX parsing issues in .ts files
      return React.createElement(Icon, {
        name: iconName,
        size: size,
        className: className,
        style: { ...style, ...colorStyle },
      });
    };
    return CustomNodeIcon;
  }

  // Fallback path: local Lucide icon registry.
  const LucideIconComponent =
    (typeId ? nodeIcons[typeId] : null) ?? DEFAULT_ICON;

  const FallbackNodeIcon: NodeIconComponent = ({ size, className, style }) => {
    return React.createElement(LucideIconComponent, {
      size: size,
      className: className,
      style: { ...style, ...colorStyle },
    });
  };

  return FallbackNodeIcon;
}

// frontend/src/components/chat/delegation/ModelBadges.tsx
"use client";

import React from "react";
import { Brain, Eye, Wrench } from "lucide-react";
import type { CatalogModel } from "@/lib/delegation/use-model-catalog";

interface ModelBadgesProps {
  vision?: boolean;
  reasoning?: boolean;
  tools?: CatalogModel["tools"];
  size?: number;
}

/**
 * Capability chips that mirror `engine-selector.tsx`'s
 * `renderModelBadges`. Extracted into a shared component so the
 * delegation picker and any future consumer stay visually identical
 * without duplicating the badge classes.
 *
 * The `tools` chip is shown ONLY when the capability is positively
 * reported as supported — a model with `unsupported` or `unknown` is
 * already denoted by the ABSENCE of the blue wrench, which is the
 * correct affordance for "no tool calling".
 */
export function ModelBadges({
  vision,
  reasoning,
  tools,
  size = 9,
}: ModelBadgesProps) {
  const showReasoning = reasoning === true;
  const showVision = vision === true;
  const showTools = tools === "supported";

  if (!showReasoning && !showVision && !showTools) return null;

  return (
    <span className="inline-flex items-center gap-0.5 shrink-0">
      {showReasoning && (
        <span
          title="Reasoning / Deep Thinking"
          className="flex items-center justify-center rounded bg-amber-500/15 text-amber-600 dark:text-amber-400 border border-amber-500/30 p-[1px]"
        >
          <Brain size={size} />
        </span>
      )}
      {showVision && (
        <span
          title="Vision & Multimodal"
          className="flex items-center justify-center rounded bg-violet-500/15 text-violet-600 dark:text-violet-400 border border-violet-500/30 p-[1px]"
        >
          <Eye size={size} />
        </span>
      )}
      {showTools && (
        <span
          title="Tools & Function Calling"
          className="flex items-center justify-center rounded bg-blue-500/15 text-blue-600 dark:text-blue-400 border border-blue-500/30 p-[1px]"
        >
          <Wrench size={size} />
        </span>
      )}
    </span>
  );
}

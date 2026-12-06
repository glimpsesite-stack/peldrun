// frontend/src/features/automation/components/AutomationCard.tsx

"use client";

import Link from "next/link";
import { motion } from "motion/react";
import {
  Bot,
  ChevronRight,
  Globe,
  FolderKanban,
  Clock,
  Pencil,
} from "lucide-react";
import { AutomationStatusBadge } from "./AutomationStatusBadge";
import { AutomationActions } from "./AutomationActions";
import { formatRelativeTime, truncateId } from "../lib/format";
import { useProjectStore } from "@/stores/project-store";
import type { Automation } from "../types";

type CardContext = "global" | "project";

interface Props {
  automation: Automation;
  context?: CardContext;
  onPause: () => void;
  onResume: () => void;
  onEnable: () => void;
  onDisable: () => void;
  actionsDisabled?: boolean;
}

export function AutomationCard({
  automation,
  context = "global",
  onPause,
  onResume,
  onEnable,
  onDisable,
  actionsDisabled,
}: Props) {
  const isProject = automation.scope_type === "project";
  const projectId = automation.project_id ?? undefined;

  // Best-effort project label. The store may not be hydrated yet
  // (e.g. the user landed directly on /automations); we fall back to
  // a truncated id so the link is always meaningful.
  const projectName = useProjectStore((state) =>
    projectId ? state.getProject(projectId)?.name ?? null : null,
  );

  return (
    <motion.div
      whileHover={{ y: -2, transition: { duration: 0.15 } }}
      className="group bg-card border border-border rounded-lg p-4 hover:border-rb/40 hover:shadow-sm transition-colors"
    >
      <div className="flex items-start gap-3">
        <div className="shrink-0 p-2 bg-muted rounded-md">
          <Bot size={16} className="text-muted-foreground" />
        </div>

        <div className="flex-1 min-w-0">
          <div className="flex items-start justify-between gap-2 mb-1">
            <Link
              href={`/automations/${automation.automation_id}`}
              className="flex-1 min-w-0 hover:underline"
            >
              <h3 className="font-semibold text-sm truncate">
                {automation.name}
              </h3>
            </Link>
            <AutomationStatusBadge status={automation.status} />
          </div>

          {automation.description && (
            <p className="text-xs text-muted-foreground line-clamp-2 mb-2">
              {automation.description}
            </p>
          )}

          <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground">
            {isProject && projectId ? (
              context === "global" ? (
                <Link
                  href={`/projects/${projectId}/automation`}
                  className="flex items-center gap-1 hover:text-foreground hover:underline"
                >
                  <FolderKanban size={11} />
                  <span>{projectName ?? truncateId(projectId)}</span>
                </Link>
              ) : (
                <div className="flex items-center gap-1">
                  <FolderKanban size={11} />
                  <span>Project scoped</span>
                </div>
              )
            ) : (
              <div className="flex items-center gap-1">
                <Globe size={11} />
                <span>Global</span>
              </div>
            )}
            <div className="flex items-center gap-1">
              <Clock size={11} />
              <span>{formatRelativeTime(automation.updated_at)}</span>
            </div>
            <div className="font-mono text-[10px]">
              v{automation.workflow_version}
            </div>
            <div className="font-mono text-[10px]">rev {automation.revision}</div>
          </div>
        </div>
      </div>

      <div className="flex items-center justify-between mt-3 pt-3 border-t border-border">
        <AutomationActions
          automation={automation}
          onPause={onPause}
          onResume={onResume}
          onEnable={onEnable}
          onDisable={onDisable}
          disabled={actionsDisabled}
        />
        <div className="flex items-center gap-2">
          <Link
            href={`/automations/${automation.automation_id}/edit`}
            className="text-xs text-muted-foreground hover:text-foreground flex items-center gap-1"
          >
            <Pencil size={11} /> Edit
          </Link>
          <span className="text-muted-foreground/40">·</span>
          <Link
            href={`/automations/${automation.automation_id}`}
            className="text-xs text-muted-foreground hover:text-foreground flex items-center gap-1"
          >
            Details <ChevronRight size={12} />
          </Link>
        </div>
      </div>
    </motion.div>
  );
}

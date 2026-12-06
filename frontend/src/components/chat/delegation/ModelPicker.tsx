// frontend/src/components/chat/delegation/ModelPicker.tsx
"use client";

import React, { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Check, ChevronDown } from "lucide-react";
import { Icon } from "@/components/Icon/Icon";
import type {
  CatalogModel,
  CatalogProvider,
} from "@/lib/delegation/use-model-catalog";
import { findModel } from "@/lib/delegation/use-model-catalog";
import type { ModelRef } from "@/lib/delegation/types";
import { ModelBadges } from "./ModelBadges";

const POPOVER_WIDTH = 340;
const POPOVER_MAX_HEIGHT = 360;
const VIEWPORT_MARGIN = 8;
const TRIGGER_GAP = 4;

interface ModelPickerProps {
  catalog: CatalogProvider[];
  value?: ModelRef;
  onChange: (next: ModelRef | undefined) => void;
  inheritLabel?: string;
  disabled?: boolean;
  ariaLabel: string;
}

/**
 * Provider/model picker that mirrors `EngineSelector`'s visual language:
 *   * one card per provider, with the provider's `badge` icon rendered
 *     from the shared icon registry (same as the EngineSelector),
 *   * a button per model with capability chips (Brain/Eye/Wrench) and
 *     a checkmark on the current selection,
 *   * a top-level "Inherit" option to clear the selection.
 *
 * Rendered in a `createPortal` at document body so an ancestor's
 * `overflow-hidden` / `overflow-y-auto` container (e.g. the
 * DelegationMenu popover) cannot clip the picker. The position is
 * recomputed on open from the trigger's bounding rect — no global CSS
 * layout dependency.
 */
export function ModelPicker({
  catalog,
  value,
  onChange,
  inheritLabel = "Inherit lead's model",
  disabled,
  ariaLabel,
}: ModelPickerProps) {
  const [open, setOpen] = useState(false);
  const [layout, setLayout] = useState<
    | { left: number; top: number; maxHeight: number }
    | { left: number; bottom: number; maxHeight: number }
    | null
  >(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);

  const isBrowser = typeof window !== "undefined";
  const currentModel = findModel(catalog, value);
  const known = !!currentModel;
  const currentProvider = catalog.find((p) => p.providerId === value?.provider_id);

  const displayLabel = currentModel
    ? currentModel.id
    : value
      ? `${value.provider_id} / ${value.model_id}`
      : inheritLabel;

  const selectedKey = value ? `${value.provider_id}::${value.model_id}` : "";

  // Outside-click + Escape close.
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (triggerRef.current?.contains(e.target as Node)) return;
      if (popoverRef.current?.contains(e.target as Node)) return;
      setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  // Recompute position on open, and close on outer scroll (a portal
  // picker inside a scrolling parent would drift otherwise; closing is
  // the cheapest correct behavior — see the component docstring).
  useEffect(() => {
    if (!open || !triggerRef.current || !isBrowser) return;

    const compute = () => {
      const btn = triggerRef.current;
      if (!btn) return;
      const r = btn.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;

      let left = r.left;
      if (left + POPOVER_WIDTH > vw - VIEWPORT_MARGIN) {
        left = vw - VIEWPORT_MARGIN - POPOVER_WIDTH;
      }
      if (left < VIEWPORT_MARGIN) left = VIEWPORT_MARGIN;

      const spaceBelow = vh - r.bottom - TRIGGER_GAP - VIEWPORT_MARGIN;
      const spaceAbove = r.top - TRIGGER_GAP - VIEWPORT_MARGIN;
      const openUp =
        spaceBelow < POPOVER_MAX_HEIGHT && spaceAbove > spaceBelow;
      const maxHeight = Math.max(
        120,
        Math.min(POPOVER_MAX_HEIGHT, openUp ? spaceAbove : spaceBelow),
      );

      if (openUp) {
        setLayout({
          left,
          bottom: vh - r.top + TRIGGER_GAP,
          maxHeight,
        });
      } else {
        setLayout({
          left,
          top: r.bottom + TRIGGER_GAP,
          maxHeight,
        });
      }
    };

    compute();
    window.addEventListener("resize", compute);

    const onScroll = (e: Event) => {
      if (popoverRef.current?.contains(e.target as Node)) return;
      setOpen(false);
    };
    window.addEventListener("scroll", onScroll, true);

    return () => {
      window.removeEventListener("resize", compute);
      window.removeEventListener("scroll", onScroll, true);
    };
  }, [open, isBrowser]);

  const close = () => setOpen(false);

  return (
    <>
      <button
        type="button"
        ref={triggerRef}
        onClick={() => setOpen((v) => !v)}
        disabled={disabled}
        aria-label={ariaLabel}
        aria-expanded={open}
        className={`w-full flex items-center gap-1.5 rounded-sm border border-border bg-background px-1.5 py-1 text-[11px] font-mono text-foreground transition-colors ${
          disabled
            ? "opacity-50 cursor-not-allowed"
            : "hover:bg-muted cursor-pointer"
        }`}
        title={displayLabel}
      >
        {currentProvider?.badge && (
          <Icon name={currentProvider.badge} size={12} />
        )}
        <span className="truncate flex-1 text-left min-w-0">{displayLabel}</span>
        {currentModel && (
          <ModelBadges
            vision={currentModel.vision}
            reasoning={currentModel.reasoning}
            tools={currentModel.tools}
            size={9}
          />
        )}
        <ChevronDown
          size={11}
          className={`shrink-0 text-muted-foreground transition-transform ${
            open ? "rotate-180" : ""
          }`}
        />
      </button>

      {open &&
        layout &&
        isBrowser &&
        createPortal(
          <div
            ref={popoverRef}
            style={{
              position: "fixed",
              left: layout.left,
              width: POPOVER_WIDTH,
              maxHeight: layout.maxHeight,
              ...("top" in layout
                ? { top: layout.top }
                : { bottom: layout.bottom }),
            }}
            className="z-[9999] overflow-y-auto rounded-md border border-border bg-card p-1.5 shadow-xl animate-in fade-in"
            role="listbox"
            aria-label={ariaLabel}
          >
            {/* ── Inherit / None ─────────────────────────────── */}
            <button
              type="button"
              onClick={() => {
                onChange(undefined);
                close();
              }}
              className={`w-full flex items-center justify-between px-2 py-1.5 rounded text-[11px] mb-1 ${
                !value
                  ? "bg-primary/10 text-primary font-semibold"
                  : "hover:bg-muted text-muted-foreground"
              }`}
            >
              <span className="truncate">{inheritLabel}</span>
              {!value && <Check size={11} className="shrink-0" />}
            </button>

            {/* ── Stale/unavailable value ────────────────────── */}
            {value && !known && (
              <div className="mb-1 rounded border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-[10px] text-amber-700 dark:text-amber-400">
                {value.provider_id} / {value.model_id} (unavailable)
              </div>
            )}

            {/* ── Empty catalog ─────────────────────────────── */}
            {catalog.length === 0 && (
              <p className="px-2 py-3 text-center text-[11px] text-muted-foreground">
                No models configured. Open Settings → Models.
              </p>
            )}

            {/* ── Provider cards ────────────────────────────── */}
            {catalog.map((p) => (
              <div
                key={p.providerId}
                className="mb-1 rounded border border-border/60 bg-background/50"
              >
                <div className="flex items-center justify-between px-2 py-1 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
                  <span className="flex items-center gap-1.5 min-w-0">
                    {p.badge && <Icon name={p.badge} size={14} />}
                    <span className="truncate">{p.displayName}</span>
                  </span>
                  <span className="shrink-0 font-mono text-[9px]">
                    {p.models.length}{" "}
                    {p.models.length === 1 ? "model" : "models"}
                  </span>
                </div>
                <div className="space-y-0.5 pb-1">
                  {p.models.map((m) => {
                    const isSel =
                      selectedKey === `${p.providerId}::${m.id}`;
                    return (
                      <button
                        key={m.id}
                        type="button"
                        onClick={() => {
                          onChange({
                            provider_id: p.providerId,
                            model_id: m.id,
                          });
                          close();
                        }}
                        className={`w-full flex items-center gap-1.5 px-2 py-1 rounded text-[11px] text-left transition-colors ${
                          isSel
                            ? "bg-primary/10 text-primary font-medium"
                            : "hover:bg-muted text-foreground"
                        }`}
                      >
                        <span className="font-mono truncate flex-1 min-w-0">
                          {m.id}
                        </span>
                        <ModelBadges
                          vision={m.vision}
                          reasoning={m.reasoning}
                          tools={m.tools}
                          size={9}
                        />
                        {isSel && (
                          <Check
                            size={11}
                            className="text-primary shrink-0"
                          />
                        )}
                      </button>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>,
          document.body,
        )}
    </>
  );
}

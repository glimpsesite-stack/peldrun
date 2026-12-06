// frontend/src/features/automation/editor/components/forms/TemplatedInput.tsx

"use client";

/**
 * Text input with a variable picker popover.
 *
 * Radix Popover was chosen over a custom dropdown because:
 *   * It renders through a Portal at document.body level, so the
 *     surrounding `<aside overflow-hidden>` cannot clip it.
 *   * It automatically flips above/below depending on available
 *     space and respects viewport bounds (collisionPadding).
 *   * Outside-click and Escape-to-close behaviour are handled by
 *     Radix, so this component only owns the business logic.
 *
 * Cursor handling
 * ---------------
 * When the picker opens, the input may lose focus. We capture the
 * selection range on pointerDown (before focus moves) into a ref,
 * then use it during insertion. This lets the user click the button
 * mid-sentence and have the variable land at the cursor — not at
 * the end of the input.
 */

import * as Popover from "@radix-ui/react-popover";
import { Plus, Variable as VariableIcon } from "lucide-react";

import {
  useCallback,
  useRef,
  useState,
  type ChangeEvent,
} from "react";

import { VariablePickerContent } from "./VariablePicker";

export interface TemplatedInputProps {
  nodeId: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  multiline?: boolean;
  rows?: number;
  monospace?: boolean;
  className?: string;
}

export function TemplatedInput({
  nodeId,
  value,
  onChange,
  placeholder,
  multiline = false,
  rows = 3,
  monospace = true,
  className,
}: TemplatedInputProps) {
  const inputRef = useRef<
    HTMLInputElement | HTMLTextAreaElement | null
  >(null);
  const cursorRef = useRef<{ start: number; end: number } | null>(
    null,
  );
  const [pickerOpen, setPickerOpen] = useState(false);

  // Capture the caret position BEFORE Radix moves focus into the
  // popover content. pointerDown fires before the trigger receives
  // focus, so the input still has its selection intact.
  const handleTriggerPointerDown = useCallback(() => {
    const el = inputRef.current;
    if (!el) return;
    el.focus();
    cursorRef.current = {
      start: el.selectionStart ?? el.value.length,
      end: el.selectionEnd ?? el.value.length,
    };
  }, []);

  const handleInsert = useCallback(
    (template: string) => {
      const cursor =
        cursorRef.current ?? { start: value.length, end: value.length };
      const next =
        value.slice(0, cursor.start) +
        template +
        value.slice(cursor.end);
      onChange(next);
      setPickerOpen(false);

      // Restore focus and place caret just after the inserted
      // template so the user can keep typing.
      requestAnimationFrame(() => {
        const el = inputRef.current;
        if (!el) return;
        el.focus();
        const caret = cursor.start + template.length;
        try {
          el.setSelectionRange(caret, caret);
        } catch {
          // Some browsers throw on detached nodes — safe to ignore.
        }
      });
    },
    [onChange, value],
  );

  const handleChange = (
    e: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>,
  ) => onChange(e.target.value);

  const baseClass =
    "w-full px-2 py-1.5 bg-background border border-border rounded-md text-xs " +
    "placeholder:text-muted-foreground focus:outline-none focus:ring-1 focus:ring-primary/40 " +
    (monospace ? "font-mono " : "") +
    (className ?? "");

  return (
    <Popover.Root
      open={pickerOpen}
      onOpenChange={(open) => {
        setPickerOpen(open);
        // When the popover closes for any reason (insert, Escape,
        // outside click), return focus to the input so typing can
        // resume without an extra click.
        if (!open) {
          requestAnimationFrame(() => inputRef.current?.focus());
        }
      }}
    >
      <div className="flex items-start gap-1">
        <Popover.Anchor asChild>
          {multiline ? (
            <textarea
              ref={(el) => {
                inputRef.current = el;
              }}
              value={value}
              onChange={handleChange}
              placeholder={placeholder ?? ""}
              rows={rows}
              className={`${baseClass} resize-y`}
            />
          ) : (
            <input
              ref={(el) => {
                inputRef.current = el;
              }}
              type="text"
              value={value}
              onChange={handleChange}
              placeholder={placeholder ?? ""}
              className={baseClass}
            />
          )}
        </Popover.Anchor>

        <Popover.Trigger asChild>
          <button
            type="button"
            onPointerDown={handleTriggerPointerDown}
            title="Insert variable from a previous node"
            aria-label="Insert variable"
            className="shrink-0 mt-1 p-1 rounded text-muted-foreground hover:text-foreground hover:bg-muted/50 transition-colors"
          >
            {pickerOpen ? (
              <VariableIcon size={13} className="text-primary" />
            ) : (
              <Plus size={13} />
            )}
          </button>
        </Popover.Trigger>
      </div>

      <Popover.Portal>
        <Popover.Content
          side="bottom"
          align="start"
          sideOffset={4}
          collisionPadding={8}
          className="w-[340px] max-h-[440px] flex flex-col rounded-md border border-border bg-background shadow-lg z-[100] focus:outline-none"
          onOpenAutoFocus={(e) => e.preventDefault()}
        >
          <VariablePickerContent
            nodeId={nodeId}
            onInsert={handleInsert}
          />
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}
